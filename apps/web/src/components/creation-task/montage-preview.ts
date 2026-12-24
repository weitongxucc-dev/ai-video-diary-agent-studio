import type { CreationTaskMontageClip } from "../../lib/types/timeline";
import { createForeground, type Foreground } from "./picture-foreground";

export type PreviewLayout = import("../../lib/types/timeline").PictureLayout;
export type PreviewClip = CreationTaskMontageClip & {
  compositing: "replace" | "overlay";
  layout: PreviewLayout | null;
};
export type PreviewSpan = import("../../lib/types/timeline").PictureSpan;

type Options = {
  canvas: HTMLCanvasElement;
  clips: readonly PreviewClip[];
  spans: readonly PreviewSpan[];
  foreground?: Foreground;
  sourceUrl: (clip: PreviewClip) => string | null;
  onStatus: (state: "loading" | "ready" | "error", message: string) => void;
};
type Draft = { clipId: string; layout: PreviewLayout };
type Layer = { clip: PreviewClip; layout: PreviewLayout; url: string };
export const full = { x: 0, y: 0, width: 1, height: 1, opacity: 1 };
const fps = 30;
const unavailable = "无法预览这段画面。请检查原片是否可用，再重新打开预览。";

// Match picture_frame's ties-to-even rounding at clip boundaries.
function startFrame(seconds: number) {
  const frames = seconds * fps;
  const floor = Math.floor(frames);
  const tie = Math.abs(frames - floor - .5) <= Number.EPSILON * frames;
  return tie ? floor + floor % 2 : Math.round(frames);
}

function draw(context: CanvasRenderingContext2D, video: HTMLVideoElement, { clip, layout }: Layer) {
  const { width, height } = context.canvas;
  const x = layout.x * width, y = layout.y * height;
  const w = layout.width * width, h = layout.height * height;
  const sw = video.videoWidth, sh = video.videoHeight;
  context.globalAlpha = layout.opacity;
  if (clip.fit_mode === "fit") {
    const scale = Math.min(w / sw, h / sh);
    const dx = (w - sw * scale) / 2, dy = (h - sh * scale) / 2;
    // Paint only the letterbox, so a translucent inset blends just once.
    context.fillStyle = "black";
    if (dx > 0) {
      context.fillRect(x, y, dx, h);
      context.fillRect(x + w - dx, y, dx, h);
    }
    if (dy > 0) {
      context.fillRect(x, y, w, dy);
      context.fillRect(x, y + h - dy, w, dy);
    }
    context.drawImage(video, 0, 0, sw, sh, x + dx, y + dy, sw * scale, sh * scale);
  } else {
    const scale = Math.max(w / sw, h / sh);
    const cw = w / scale, ch = h / scale;
    context.drawImage(video, (sw - cw) * (clip.crop_x ?? .5), (sh - ch) * (clip.crop_y ?? .5),
      cw, ch, x, y, w, h);
  }
}

function decoder(url: string, update: () => void, fail: () => void) {
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.preload = "auto";
  const events = ["loadedmetadata", "loadeddata", "canplay", "seeked"];
  for (const event of events) video.addEventListener(event, update);
  video.addEventListener("error", fail);
  video.src = url;
  let playRequest = 0;
  return {
    video, url,
    sync(clip: PreviewClip, frame: number, playing: boolean) {
      const offset = frame - startFrame(clip.timeline_start_seconds);
      const duration = clip.timeline_end_seconds - clip.timeline_start_seconds;
      // Absolute frame boundaries can add one output frame. Match the renderer's
      // tail padding without seeking to (or playing past) the exclusive source end.
      const rate = (clip.source_end_seconds - clip.source_start_seconds) / duration;
      const sample = (n: number) => clip.source_start_seconds + n * rate / fps;
      const hold = offset / fps >= duration || sample(offset) >= clip.source_end_seconds;
      const run = playing && !hold && sample(offset + 1) < clip.source_end_seconds;
      if (!run && !video.paused) {
        playRequest++;
        video.pause();
      }
      if (video.readyState < 1 || video.seeking) return false;
      const time = sample(hold ? offset - 1 : offset);
      if (!(rate > 0 && time >= clip.source_start_seconds && time >= 0 && time < video.duration && time < clip.source_end_seconds)) {
        throw new RangeError("Invalid source interval");
      }
      // Let the browser run between ticks. Re-seeking on every tick starves decoding.
      const tolerance = run && !video.paused ? 2 * rate / fps : .0001;
      const current = video.currentTime;
      const seek = current < clip.source_start_seconds || current >= clip.source_end_seconds
        || Math.abs(current - time) > tolerance;
      if (seek) {
        // Chromium truncates some decimal seeks to the preceding microsecond.
        // Seek just inside the clip on retry. Never draw a pre-cut sample.
        const truncatedStart = time === clip.source_start_seconds && current < time && time - current < .000002;
        video.currentTime = truncatedStart ? Math.min(time + .000001, (time + clip.source_end_seconds) / 2) : time;
      }
      // Queue playback even during the first seek. Slow seeks must not perpetually
      // chase a moving clock while the decoder is still paused.
      if (run && video.paused) {
        video.playbackRate = rate;
        const request = ++playRequest;
        video.play().catch(() => { if (request === playRequest) fail(); });
      }
      return !seek && video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0;
    },
    release() {
      playRequest++;
      for (const event of events) video.removeEventListener(event, update);
      video.removeEventListener("error", fail);
      video.pause();
      video.removeAttribute("src");
      video.load();
    },
  };
}

/** The caller owns the narration clock and disposes on workspace, permission or version changes. */
export function createMontagePreview({ canvas, clips, spans, sourceUrl, onStatus, foreground }: Options) {
  const context = canvas.getContext("2d");
  const front = foreground && createForeground(foreground, canvas, refresh, foregroundError);
  let failedForeground = false;
  let waitingForImage = false;
  function foregroundError(message = "无法显示字幕或图文。请检查内容和图片来源后重新读取。") {
    if (disposed || failedForeground) return;
    failedForeground = true;
    blocked(message);
  }
  const byId = new Map(clips.map(clip => [clip.id, clip]));
  const active = new Map<string, ReturnType<typeof decoder>>();
  let disposed = false;
  let frame = -1;
  let playing = false;
  let draft: Draft | undefined;
  let lastStatus = "";
  let failedSources: Map<string, string> | undefined;
  let timeout: ReturnType<typeof setTimeout> | undefined;

  function status(state: Parameters<Options["onStatus"]>[0], message: string) {
    if (state !== "loading") {
      clearTimeout(timeout);
      timeout = undefined;
    } else if (timeout === undefined) {
      timeout = setTimeout(() => waitingForImage ? foregroundError() : fail(), 15000);
    }
    if (lastStatus === state + message) return;
    lastStatus = state + message;
    onStatus(state, message);
  }
  function clear() {
    context?.clearRect(0, 0, canvas.width, canvas.height);
  }
  function reset() {
    clearTimeout(timeout);
    timeout = undefined;
    for (const item of active.values()) item.release();
    active.clear();
    front?.reset();
    clear();
  }
  function currentSpan() {
    return spans.find(span => span.start_frame <= frame && frame < span.end_frame);
  }
  function fail() {
    if (disposed) return;
    failedSources = active.size ? new Map(Array.from(active, ([id, item]) => [id, item.url])) : undefined;
    reset();
    status("error", unavailable);
  }
  function blocked(message: string) {
    failedSources = undefined;
    reset();
    status("error", message);
  }
  function refresh() {
    if (disposed || frame < 0) return;
    if (document.hidden) {
      reset();
      return;
    }
    const span = currentSpan();
    if (!context) return blocked("当前设备无法显示预览。请重新打开作品后再试。");
    if (failedForeground) return;
    let overlay: HTMLCanvasElement | null | undefined;
    const layers: Layer[] = [];
    let ready = true;
    try {
      const ids = span?.clip_ids ?? [];
      for (let i = ids.length - 1; i >= 0; i--) {
        const clip = byId.get(ids[i]);
        if (!clip) return blocked(unavailable);
        const layout = draft?.clipId === clip.id ? draft.layout : clip.layout ?? full;
        if (layout.opacity > 0) {
          const url = sourceUrl(clip);
          if (!url) return blocked("无法读取这段原片。请确认查看权限后重新打开预览。");
          layers.unshift({ clip, layout, url });
        }
        if (clip.compositing === "replace") break;
      }
      // Don't reopen failed decoders at clock frequency. A replacement URL or
      // a change of visible layers can recover without rebuilding the player.
      if (failedSources?.size === layers.length &&
          layers.every(({ clip, url }) => failedSources?.get(clip.id) === url)) return;
      failedSources = undefined;
      try {
        overlay = front ? front.at(frame) : null;
      } catch (error) {
        return foregroundError(error instanceof RangeError ? "图文超出画幅。请缩小图文或调整位置。" : undefined);
      }
      waitingForImage = overlay === undefined;
      ready = !waitingForImage;
      for (const [id, item] of active) {
        if (!layers.some(layer => layer.clip.id === id && layer.url === item.url)) {
          item.release();
          active.delete(id);
        }
      }
      for (const { clip, url } of layers) {
        let item = active.get(clip.id);
        if (!item) {
          clearTimeout(timeout);
          timeout = undefined;
          item = decoder(url, refresh, fail);
          active.set(clip.id, item);
        }
        if (!item.sync(clip, frame, playing)) ready = false;
      }
      clear();
      if (ready) {
        context.save();
        try {
          for (const layer of layers) draw(context, active.get(layer.clip.id)!.video, layer);
          if (overlay) {
            context.globalAlpha = 1;
            context.drawImage(overlay, 0, 0);
          }
        } finally {
          context.restore();
        }
      }
    } catch {
      return fail();
    }
    if (ready) status("ready", layers.length || overlay ? "" : "此处没有画面。");
    else status("loading", "正在准备预览画面…");
  }
  document.addEventListener("visibilitychange", refresh);
  return {
    render(seconds: number, isPlaying: boolean, transform?: Draft) {
      const end = spans.at(-1)?.end_frame ?? 0;
      frame = Math.max(0, Math.floor(seconds * fps + 1e-8));
      if (end > 0 && frame === end && !isPlaying && seconds * fps <= end + .5) frame--;
      playing = isPlaying;
      draft = transform;
      refresh();
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      document.removeEventListener("visibilitychange", refresh);
      reset();
    },
  };
}
