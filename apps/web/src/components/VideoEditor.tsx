"use client";
import { createPortal } from "react-dom";
import { useActiveEditorDock, useEditorDockHost } from "./workbench/EditorDock";
import { WorkspacePanelContext } from "./workbench/context";
import { IconButton } from "./ui/icon-button";
import { Tooltip } from "./ui/tooltip";
import { Button } from "./ui/button";
import { SubtitleTimelineTrack } from "./SubtitleTimelineTrack";
import { PictureMonitor, type PicturePlayback } from "./creation-task/PictureMonitor";
import { SpeechDocument, speechRanges, type SpeechCut } from "./creation-task/SpeechDocument";
import { VideoTrackEditor, VideoTrackTools } from "./VideoTrackEditor";
import { TimelineViewport, TimelineWindowContext, type TimelineWindow } from "./TimelineViewport";
import { OverlayTimeline } from "./creation-task/OverlayTimeline";
import { WorkspaceVideo, WorkspaceAudio } from "./workbench/WorkspaceMedia";
import { MediaVisibilityContext } from "./ui/media-visibility";
import { SOURCE_RANGE_OPENER, useWorkspaceViewState, useWorkspacePage } from "./workbench/context";

import { AppSelect, AppSelectOption } from "@/components/AppSelect";
import { GraphicOverlayEditor } from "./GraphicOverlayEditor";
import { VisualEffectsInspector } from "./VisualEffectsInspector";

import { useContext, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type RefObject, type ReactNode, type KeyboardEvent, type ComponentProps } from "react";
import { ArrowLeft, ArrowRight, Check, Lock, Unlock, Maximize, Pause, Play, Plus, Replace, Volume2, VolumeX, ListVideo, SlidersHorizontal, ChevronDown, SkipBack, SkipForward } from "lucide-react";
import { apiUrl, listenCreationTaskAudio, resolveCreationTaskMediaResponse, cancelCreationTaskMediaJob, taskMediaJobLabel, TaskMediaJobError } from "@/lib/api";
import { authorizedFetch } from "@/lib/api/transport";
import { locateAssistantReference } from "@/lib/assistant-reference";
import type { CreationTaskMontageClip, CreationTaskExactEditInput, CreationTaskMontage, CreationTaskSubtitleTrack, CreationTaskPersonRender, CreationTaskPersonRenderCapability, GraphicOverlay, MontageClipCandidate, TaskMediaJob } from "@/lib/types";
import ui from "./VideoEditor.module.css";
import quickUi from "./VideoClipQuickEditor.module.css";
import mediaUi from "./VideoEditorMedia.module.css";
import { CardSelect } from "./HomeCardDialog";
import { NarrationWaveformTrack } from "./NarrationWaveformTrack";

export function editorTime(seconds: number) {
  const tenths = Math.round(seconds * 10);
  const minutes = Math.floor(tenths / 600).toString().padStart(2, "0");
  const remainder = (tenths % 600 / 10).toFixed(1).padStart(4, "0");
  return `${minutes}:${remainder}`;
}
export type VideoClipDraft = { start: number; mode: "fill" | "fit"; x: number; y: number };
export function createVideoClipDraft(clip: CreationTaskMontageClip): VideoClipDraft {
  return { start: clip.source_start_seconds, mode: clip.fit_mode ?? "fill", x: clip.crop_x ?? .5, y: clip.crop_y ?? .5 };
}

export function hasPendingClipTrim(
  taskId: string,
  clips: readonly CreationTaskMontageClip[],
  drafts: Readonly<Partial<Record<string, VideoClipDraft>>>,
): boolean {
  return clips.some(clip => {
    const draft = drafts[`${taskId}:${clip.id}`];
    return draft !== undefined && draft.start !== clip.source_start_seconds;
  });
}

const sourceUrl = (clip: CreationTaskMontageClip, taskId: string) => apiUrl(clip.person_render_id
  ? `/api/creation-tasks/${encodeURIComponent(taskId)}/person-renders/${encodeURIComponent(clip.person_render_id)}/media`
  : `/api/production/materials/${encodeURIComponent(clip.asset_id)}/media`);
const clipMediaKey = (clip: CreationTaskMontageClip, taskId: string) => JSON.stringify([taskId, clip.id, sourceUrl(clip, taskId), clip.source_reference, clip.source_start_seconds, clip.source_end_seconds]);

type ThumbnailRead = { start: () => void; queued: boolean };
const thumbnailReads: ThumbnailRead[] = [];
let activeThumbnailRead: ThumbnailRead | null = null;
function advanceThumbnailRead() {
  if (activeThumbnailRead) return;
  const next = thumbnailReads.shift();
  if (!next) return;
  next.queued = false;
  activeThumbnailRead = next;
  next.start();
}
function scheduleThumbnailRead(start: () => void) {
  const read: ThumbnailRead = {start, queued: true};
  thumbnailReads.push(read);
  let released = false;
  const release = () => {
    if (released) return;
    released = true;
    if (read.queued) thumbnailReads.splice(thumbnailReads.indexOf(read), 1);
    else if (activeThumbnailRead === read) activeThumbnailRead = null;
    queueMicrotask(advanceThumbnailRead);
  };
  return {start: advanceThumbnailRead, release};
}

const thumbnailSourceChecks = new Map<string, Promise<boolean>>();
function thumbnailSourceMissing(url: string): Promise<boolean> {
  const pending = thumbnailSourceChecks.get(url);
  if (pending) return pending;
  const check = authorizedFetch(url, { headers: { Range: "bytes=0-0" } })
    .then(async response => {
      await response.body?.cancel();
      return response.status === 404;
    })
    .catch(() => false)
    .finally(() => thumbnailSourceChecks.delete(url));
  thumbnailSourceChecks.set(url, check);
  return check;
}

type ThumbnailProps = { clip: CreationTaskMontageClip; taskId: string; className?: string; statusId?: string };

function TimelineThumbnail(props: ThumbnailProps) {
  const strip = useContext(TimelineWindowContext);
  return strip && <ClipThumbnail {...props} strip={strip} />;
}

export function ClipThumbnail({strip, ...props}: ThumbnailProps & {strip?: TimelineWindow}) {
  const {clip, taskId} = props;
  const key = clipMediaKey(clip, taskId);
  if (!strip) return <StaticClipThumbnail key={key} {...props} />;
  const start = clip.timeline_start_seconds * strip.pixelsPerSecond;
  const width = (clip.timeline_end_seconds - clip.timeline_start_seconds) * strip.pixelsPerSecond;
  if (width <= 0 || strip.right <= start || strip.left >= start + width) return null;
  // Anchor batches to the clip so scrolling retains overlapping frames and cancels obsolete reads.
  const cells = Math.max(1, Math.round(width / 80));
  const batch = 4;
  const first = Math.max(0, Math.floor((strip.left - start) / width * cells / batch) * batch);
  const last = Math.min(cells, Math.ceil((strip.right - start) / width * cells));
  const groups = [];
  for (let from = first; from < last; from += batch) {
    groups.push(<StaticClipThumbnail key={`${key}:${cells}:${from}`} {...props}
      from={from} count={Math.min(batch, cells - from)} cells={cells} />);
  }
  return <span className={mediaUi.strip}>{groups}</span>;
}

function StaticClipThumbnail({ clip, taskId, className, statusId, from = 0, count = 1, cells }: ThumbnailProps & {
  from?: number; count?: number; cells?: number;
}) {
  const viewActive = useWorkspacePage()?.active ?? true;
  const frames = useRef<HTMLSpanElement>(null);
  const completed = useRef(false);
  const [state, setState] = useState<"loading" | "ready" | "error" | "missing">("loading");
  const missing = !clip.person_render_id && !clip.asset_id;
  const url = sourceUrl(clip, taskId);
  useEffect(() => {
    if (!viewActive || missing || completed.current) return;
    let video: HTMLVideoElement | null = null;
    let disposed = false;
    let active = true;
    const destroyVideo = () => {
      if (!video) return;
      video.onloadedmetadata = null; video.onloadeddata = null; video.onseeked = null; video.oncanplay = null; video.onerror = null;
      video.pause();
      video.removeAttribute("src");
      video.load();
      video = null;
    };
    const finish = (next: "ready" | "error") => {
      if (disposed) return;
      disposed = true;
      destroyVideo();
      completed.current = next === "ready";
      setState(next);
      scheduled.release();
    };
    const scheduled = scheduleThumbnailRead(() => {
      if (disposed) return;
      video = document.createElement("video");
      video.muted = true; video.playsInline = true; video.preload = "auto";
      let index = 0;
      const sample = () => clip.source_start_seconds + (cells ? (from + index + .5) / cells
        * (clip.source_end_seconds - clip.source_start_seconds) : 0);
      const seekFrame = () => {
        if (!video || disposed) return;
        const target = sample();
        if (!Number.isFinite(target) || target < 0 || target >= video.duration) { finish("error"); return; }
        video.currentTime = target;
      };
      const frameReady = () => {
        const current = video;
        if (disposed || !current || current.readyState < 2 || current.seeking
          || Math.abs(current.currentTime - sample()) > .05) return;
        const canvas = frames.current?.children[index] as HTMLCanvasElement | undefined;
        if (!canvas || current.videoWidth <= 0 || current.videoHeight <= 0) { finish("error"); return; }
        const scale = Math.min(1, 256 / Math.max(current.videoWidth, current.videoHeight));
        canvas.width = Math.max(1, Math.round(current.videoWidth * scale));
        canvas.height = Math.max(1, Math.round(current.videoHeight * scale));
        try {
          const context = canvas.getContext("2d");
          if (!context) { finish("error"); return; }
          context.drawImage(current, 0, 0, canvas.width, canvas.height);
        }
        catch { finish("error"); return; }
        index += 1;
        if (index === count) finish("ready");
        else seekFrame();
      };
      video.onloadedmetadata = seekFrame;
      video.onloadeddata = frameReady; video.onseeked = frameReady; video.oncanplay = frameReady;
      video.onerror = () => {
        finish("error");
        if (clip.person_render_id) return;
        void thumbnailSourceMissing(url).then(sourceMissing => {
          if (active && sourceMissing) setState("missing");
        });
      };
      video.src = url;
      video.load();
    });
    scheduled.start();
    return () => { active = false; disposed = true; destroyVideo(); scheduled.release(); };
  }, [viewActive, missing, url, clip.source_start_seconds, clip.source_end_seconds, clip.person_render_id, cells, count, from]);
  const message = missing ? "未关联媒体" : state === "missing" ? "找不到源素材" : state === "loading" ? "读取缩略图…" : state === "error" ? "缩略图读取失败" : "缩略图已定位";
  return <span ref={frames} className={`${mediaUi.thumbnail} ${className ?? mediaUi.thumbnailFill}`}
    style={cells ? {left: `${from / cells * 100}%`, width: `${count / cells * 100}%`} : undefined}
    data-media-state={missing ? "missing" : state}>
    {Array.from({length: count}, (_, i) => <canvas key={i} width={1} height={1} aria-hidden="true" />)}
    <span id={statusId} className={state === "ready" && !missing ? mediaUi.srOnly : mediaUi.thumbnailState} aria-live="off">{message}</span>
  </span>;
}

function ClipMedia({ clip, taskId, className, statusId, preview = false, bounded = false, onPlaybackChange, sourceSeek, onSourceTime, transport, muted, onMute }: {
  transport?: HTMLDivElement | null;
  muted?: boolean;
  onMute?: () => void;
  sourceSeek?: { seconds: number }; onSourceTime?: (seconds: number) => void;
  clip: CreationTaskMontageClip; taskId: string; className?: string; statusId?: string; preview?: boolean; bounded?: boolean;
  onPlaybackChange?: (playing: boolean) => void;
}) {
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [dimensions, setDimensions] = useState<{ width: number; height: number } | null>(null);
  const [retry, setRetry] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [sourceTime, setSourceTime] = useState(clip.source_start_seconds);
  const inline = transport !== undefined;
  function playback(active: boolean) {
    setPlaying(active);
    onPlaybackChange?.(active);
  }
  const positioned = useRef(false);
  const seekTarget = useRef(clip.source_start_seconds);
  useLayoutEffect(() => {
    if (!sourceSeek || !videoRef.current) return;
    seekTarget.current = sourceSeek.seconds;
    videoRef.current.currentTime = sourceSeek.seconds;
    setSourceTime(sourceSeek.seconds);
  }, [sourceSeek]);
  const missing = !clip.person_render_id && !clip.asset_id;
  const identity = clip.person_render_id ? (bounded ? "镜头人物口型预览" : "人物口型预览") : (bounded ? "镜头源素材预览" : "源素材预览");
  function frameReady(video: HTMLVideoElement) {
    if (video !== videoRef.current || video.readyState < 2 || video.seeking) return;
    if (!positioned.current && Math.abs(video.currentTime - seekTarget.current) > .05) return;
    positioned.current = true;
    setState("ready");
  }
  const video = missing ? null : <WorkspaceVideo key={retry} ref={videoRef} className={bounded ? mediaUi.sourceVideo : undefined} style={bounded && dimensions ? { aspectRatio: `${dimensions.width} / ${dimensions.height}` } : undefined} aria-hidden={preview ? undefined : true} aria-label={preview ? identity : undefined} positionKey={inline ? "" : `${identity}:${clipMediaKey(clip, taskId)}`}
    controls={preview && !inline} muted={!preview || Boolean(muted)} playsInline preload="metadata" src={sourceUrl(clip, taskId)}
    onLoadedMetadata={event => {
      const current = event.currentTarget;
      if (current !== videoRef.current) return;
      if (bounded && current.videoWidth > 0 && current.videoHeight > 0) setDimensions({ width: current.videoWidth, height: current.videoHeight });
      if (!inline) seekTarget.current = sourceSeek?.seconds ?? clip.source_start_seconds;
      current.currentTime = seekTarget.current;
    }}
    onTimeUpdate={event => {
      const current = event.currentTarget;
      if (current !== videoRef.current || current.seeking) return;
      if (!inline) {
        if (!current.paused && current.currentTime >= clip.source_start_seconds && current.currentTime <= clip.source_end_seconds) onSourceTime?.(current.currentTime);
        return;
      }
      const seconds = Math.min(current.currentTime, clip.source_end_seconds);
      seekTarget.current = seconds;
      setSourceTime(seconds);
      if (current.paused || seconds < clip.source_start_seconds) return;
      if (current.currentTime >= clip.source_end_seconds) {
        current.pause();
        current.currentTime = seconds;
      }
      onSourceTime?.(seconds);
    }}
    onSeeking={event => { if (event.currentTarget === videoRef.current) seekTarget.current = event.currentTarget.currentTime; }}
    onPlay={() => playback(true)} onPause={event => {
      const current = event.currentTarget;
      if (current !== videoRef.current) return;
      playback(false);
      if (!inline || current.seeking || current.currentTime < clip.source_start_seconds) return;
      const seconds = Math.min(current.currentTime, clip.source_end_seconds);
      seekTarget.current = seconds;
      setSourceTime(seconds);
      onSourceTime?.(seconds);
    }} onEnded={() => playback(false)}
    onLoadedData={event => frameReady(event.currentTarget)} onSeeked={event => frameReady(event.currentTarget)} onCanPlay={event => frameReady(event.currentTarget)}
    onError={event => { if (event.currentTarget === videoRef.current) { playback(false); setState("error"); } }} />;
  const message = missing ? "未关联媒体" : state === "loading" ? (preview ? "正在读取原片…" : "读取缩略图…") : state === "error" ? (preview ? "原片暂时无法读取" : "缩略图读取失败") : "缩略图已定位";
  function seekOriginal(seconds: number) {
    if (!videoRef.current) return;
    seekTarget.current = seconds;
    videoRef.current.currentTime = seconds;
    setSourceTime(seconds);
    onSourceTime?.(seconds);
  }
  function toggleOriginal() {
    const current = videoRef.current;
    if (!current) return;
    if (!current.paused) { current.pause(); return; }
    if (current.currentTime >= clip.source_end_seconds || current.ended) seekOriginal(clip.source_start_seconds);
    void current.play().catch(error => {
      if (videoRef.current !== current || error.name === "AbortError") return;
      playback(false);
      setState("error");
    });
  }
  const previewContent = <>{video}
    {transport && !missing && createPortal(<div className={ui.transport} data-editor-transport role="group" aria-label="原片播放控制">
      <time className={ui.monitorTime}>{editorTime(sourceTime - clip.source_start_seconds)} <span>/ {editorTime(clip.source_end_seconds - clip.source_start_seconds)}</span></time>
      <IconButton label="回到原片片段开头" disabled={state !== "ready"} onClick={() => seekOriginal(clip.source_start_seconds)}><SkipBack /></IconButton>
      <IconButton className={ui.playButton} label={playing ? "暂停原片" : "播放原片"} disabled={state !== "ready"} onClick={toggleOriginal}>{playing ? <Pause /> : <Play />}</IconButton>
      <IconButton label="跳到原片片段结尾" disabled={state !== "ready"} onClick={() => { videoRef.current?.pause(); seekOriginal(clip.source_end_seconds); }}><SkipForward /></IconButton>
      <input type="range" aria-label="原片播放位置" min={clip.source_start_seconds} max={clip.source_end_seconds} step={.01}
        disabled={state !== "ready"} value={sourceTime} aria-valuetext={editorTime(sourceTime - clip.source_start_seconds)} onChange={event => seekOriginal(Number(event.target.value))} />
      <IconButton label={muted ? "取消静音" : "静音"} onClick={onMute}>{muted ? <VolumeX /> : <Volume2 />}</IconButton>
      <IconButton label="全屏查看原片" disabled={state !== "ready"} onClick={() => void videoRef.current?.requestFullscreen?.()}><Maximize /></IconButton>
    </div>, transport)}
    {!inline && <span className={ui.playerBadge}>{clip.person_render_id ? "人物口型 · 非成片" : "源素材 · 原始画面，非成片"}</span>}
    {missing || state !== "ready" ? <div className={mediaUi.playerState} role={state === "error" ? "alert" : "status"}>
      <span>{message}</span>{state === "error" && !missing ? <button className={ui.button} type="button" onClick={() => { positioned.current = false; setDimensions(null); setState("loading"); setRetry(value => value + 1); }}>重新读取原片</button> : null}
    </div> : null}</>;
  if (preview) return bounded ? <div className={`${mediaUi.sourcePreview} ${className ?? ""}`} data-media-state={missing ? "missing" : state}>{previewContent}</div> : previewContent;
  return <span className={`${mediaUi.thumbnail} ${className ?? mediaUi.thumbnailFill}`} data-media-state={missing ? "missing" : state}>
    {video}<span id={statusId} className={state === "ready" && !missing ? mediaUi.srOnly : mediaUi.thumbnailState} aria-live="off">{message}</span>
  </span>;
}

type CanvasRatio = NonNullable<CreationTaskMontage["aspect_ratio"]>;
type CanvasFit = "" | "fill" | "fit";
type CanvasEdit = Extract<CreationTaskExactEditInput, { operation_type: "ChangeCanvas" }>;
type CanvasDraft = { baseVersionId: string | null; ratio: CanvasRatio; fit: CanvasFit };

type VideoStageMontage = Pick<CreationTaskMontage, "picture_spans" | "foreground" | "clips" | "cues" | "duration_seconds" | "output_url" | "low_confidence_clip_count" | "aspect_ratio" | "graphic_overlays" | "video_tracks" | "audio_timeline">;
export type TitleReplayRequest = { turnId: string; versionId: string; isCurrent: () => boolean };
type ScrubControl = "monitor" | "timeline";

export type CaptureReplayPermission = () => (() => boolean) | undefined;

function sourceAt(montage: VideoStageMontage, seconds: number) {
  const tracks = montage.video_tracks ?? [{ id: "v1", visible: true }, { id: "v2", visible: true }];
  for (const track of tracks.slice().reverse()) {
    if (!track.visible) continue;
    const shot = montage.clips.find(clip => (clip.video_track_id ?? "v1") === track.id
      && clip.timeline_start_seconds <= seconds && seconds < clip.timeline_end_seconds);
    if (shot) return shot;
  }
}

export function VideoEditingStage({ mode, onModeChange, narrationReference, speechDraft, draftPending, taskId, versionId, narrationCacheKey, montage, planAspectRatio, subtitleTracks, selectedId, onSelect, onPosition, videoRef, initialTime, renderAction, timelineActions, audioTracks, busy = false, onPreview, onDraftChange = () => {}, selectedOverlayId, onSelectOverlay,
  canvasOpen = false, onCanvasOpenChange, canvasMemberScope, canvasSaveBlocked, canvasSaveError,
  canvasPending, appliedCanvas, onApplyCanvas, onReadCanvas, selectedSubtitle, onSelectSubtitle, onEditSubtitle, seekRequest, audioSelection, titleReplay, replayRequest, replayPermissionRef, replayStatus, onReplayInterruption }:  {
  narrationReference?: string;
  speechDraft?: {cuts:SpeechCut[];change:(next:SpeechCut[])=>void;blocked:boolean};
  mode?: "simple" | "pro"; onModeChange?: (mode: "simple" | "pro") => void; draftPending?: boolean;
  canvasOpen?: boolean; onCanvasOpenChange?: (open: boolean) => void;
  canvasMemberScope?: string | null; canvasSaveBlocked?: boolean; canvasSaveError?: string; canvasPending?: boolean;
  appliedCanvas?: { baseVersionId: string; resultVersionId: string } | null; onReadCanvas?: () => void;
  onApplyCanvas?: (input: CanvasEdit, baseVersionId: string) => Promise<boolean>;
  onEditSubtitle?: (cueId: string, trackId: string) => void;
  selectedSubtitle?: { cueId: string; trackId: string };
  onSelectSubtitle: (cueId: string, trackId: string) => boolean | void;
  seekRequest?: { seconds: number };
  titleReplay?: { startSeconds: number; endSeconds: number; mediaReady: boolean };
  replayRequest?: TitleReplayRequest | null;
  replayPermissionRef?: RefObject<CaptureReplayPermission | null>;
  replayStatus?: string;
  onReplayInterruption?: () => void;
  audioSelection?: { id: string; seconds?: number };
  selectedOverlayId?: string|null; onSelectOverlay?: (id:string)=>void;
  taskId: string; versionId: string | null; narrationCacheKey: string | null; montage: VideoStageMontage;
  planAspectRatio: NonNullable<CreationTaskMontage["aspect_ratio"]>; subtitleTracks: CreationTaskSubtitleTrack[];
  selectedId: string | null; onSelect: (id: string, movePlayhead?: boolean) => boolean | void;
  onPosition: (seconds: number) => void; videoRef: RefObject<HTMLVideoElement | null>;
  initialTime: number; renderAction: ReactNode; timelineActions?: ReactNode; audioTracks?: (solo: string[], setSolo: (ids:string[])=>void) => ReactNode; busy?: boolean; onDraftChange?:()=>void; onPreview?: (input:CreationTaskExactEditInput)=>Promise<boolean>;
}) {
  const viewActive = useWorkspacePage()?.active ?? true;
  const mediaVisible = useContext(MediaVisibilityContext);
  const mediaActive = viewActive && mediaVisible;
  const toolbarHost = useActiveEditorDock("tools");
  const auxiliaryRef = useEditorDockHost("auxiliary");
  const panel = useContext(WorkspacePanelContext);
  const [time, setTime] = useWorkspaceViewState("video.time", initialTime);
  const [snapping, setSnapping] = useWorkspaceViewState("timeline.snapping", true);
  const positionRef = useRef(time);
  const boundedReplay = useRef<{ identity: string; endSeconds: number } | null>(null);
  const replayFrame = useRef<number | null>(null);
  const interactionRevision = useRef(0);
  const scrubbing = useRef<ScrubControl | null>(null);
  const sourcePlaying = useRef(false);
  const attemptedReplay = useRef(new Set<string>());
  const [blockedReplay, setBlockedReplay] = useState<string | null>(null);
  const [sourcePosition, setSourcePosition] = useState<{ seconds: number; versionId: string | null; clipId?: string }>();
  const previousMedia = useRef<{ versionId: typeof versionId; output: typeof montage.output_url; request?: typeof seekRequest }>({ versionId, output: montage.output_url });
  useLayoutEffect(() => {
    const prior = previousMedia.current;
    previousMedia.current = { versionId, output: montage.output_url, request: seekRequest };
    if (!seekRequest || (prior.request === seekRequest && prior.versionId === versionId)) {
      if (!montage.output_url && (prior.output || prior.versionId !== versionId || positionRef.current > 0)) {
        setSourcePosition({ seconds: positionRef.current, versionId });
      }
      return;
    }
    interactionRevision.current += 1;
    boundedReplay.current = null;
    positionRef.current = seekRequest.seconds;
    setTime(seekRequest.seconds);
    setSourcePosition({ seconds: seekRequest.seconds, versionId });
    if (videoRef.current) videoRef.current.currentTime = seekRequest.seconds;
  }, [seekRequest, setTime, versionId, videoRef, montage.output_url]);
  const [playing, setPlaying] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const fullscreenButton = useRef<HTMLButtonElement>(null);
  const continuePlayback = useRef(false);
  const [muted, setMuted] = useWorkspaceViewState("video.muted", false);
  const outputIdentity = JSON.stringify([taskId, versionId, montage.output_url]);
  useLayoutEffect(() => () => {
    if (replayFrame.current !== null) cancelAnimationFrame(replayFrame.current);
    replayFrame.current = null;
  }, [outputIdentity, mediaActive]);
  useLayoutEffect(() => {
    if (!scrubbing.current) return;
    // Removing the monitor slider can leave its drag without a pointerup.
    if (scrubbing.current === "monitor" && !montage.output_url) scrubbing.current = null;
    // A version that arrives during a drag must load at the user's position and stay paused,
    // even if the user releases the playhead before the new metadata is ready.
    boundedReplay.current = null;
    continuePlayback.current = false;
    setPlaying(false);
  }, [montage.output_url, outputIdentity]);
  const [outputState, setOutputState] = useState<{ identity: string; state: "loading" | "ready" | "error" }>({ identity: outputIdentity, state: "loading" });
  const playbackState = outputState.identity === outputIdentity ? outputState.state : "loading";
  const [outputRetry, setOutputRetry] = useState(0);
  const storyboardId = useId();
  const [storyboardOpen, setStoryboardOpen] = useWorkspaceViewState("video.storyboard-open", false);
  useLayoutEffect(() => {
    if (!mediaActive || !montage.output_url) {
      // Hidden media drops its source and can suppress the native pause event.
      boundedReplay.current = null;
      continuePlayback.current = false;
      setPlaying(false);
    }
  }, [mediaActive, montage.output_url]);
  useEffect(() => {
    let fullscreenVideo: HTMLVideoElement | null = null;
    const syncFullscreen = () => {
      const element = document.fullscreenElement;
      const video = videoRef.current;
      const previousVideo = fullscreenVideo;
      fullscreenVideo = video && element === video ? video : null;
      setIsFullscreen(fullscreenVideo !== null);
      // Native video controls can leave focus on the document or their video host when fullscreen closes.
      if (previousVideo && !element && viewActive
        && (document.activeElement === document.body || document.activeElement === previousVideo)) {
        fullscreenButton.current?.focus({ preventScroll: true });
      }
    };
    document.addEventListener("fullscreenchange", syncFullscreen);
    syncFullscreen();
    return () => document.removeEventListener("fullscreenchange", syncFullscreen);
  }, [videoRef, viewActive]);
  useEffect(() => {
    if (!viewActive && document.fullscreenElement === videoRef.current && document.exitFullscreen) {
      void document.exitFullscreen();
    }
  }, [viewActive, videoRef]);
  useLayoutEffect(() => {
    if (!mediaActive) {
      interactionRevision.current += 1;
      scrubbing.current = null;
    }
  }, [mediaActive]);
  useImperativeHandle(replayPermissionRef, () => () => {
    if (!mediaActive || scrubbing.current || sourcePlaying.current || continuePlayback.current || videoRef.current?.paused === false) return;
    const revision = interactionRevision.current;
    return () => revision === interactionRevision.current && !scrubbing.current && !sourcePlaying.current
      && !continuePlayback.current && videoRef.current?.paused !== false;
  }, [mediaActive, videoRef]);
  const aspectRatio = montage.aspect_ratio ?? planAspectRatio;
  const currentCanvasFit = montage.clips.length > 0 && montage.clips.every(clip => clip.fit_mode === "fit")
    ? "fit" : montage.clips.length > 0 && montage.clips.every(clip => clip.fit_mode === "fill") ? "fill" : "";
  const [canvasDraft, setCanvasDraft] = useWorkspaceViewState<CanvasDraft | null>(
    `canvas:${taskId}:${canvasMemberScope ?? ""}`, null);
  const canvasTrigger = useRef<HTMLButtonElement>(null);
  const canvasControlsId = useId();
  const handledCanvasResult = useRef<string | null>(null);
  const canvasIsOpen = canvasOpen && viewActive;
  const canvasCurrent = !canvasDraft || canvasDraft.baseVersionId === versionId;
  const canvasRatio = canvasDraft?.ratio ?? aspectRatio;
  const canvasFit = canvasDraft?.fit ?? currentCanvasFit;
  const canvasChanged = canvasRatio !== aspectRatio || Boolean(canvasFit && canvasFit !== currentCanvasFit);
  const lockedShots = montage.clips.flatMap((clip, index) => clip.locked ? [index + 1] : []);
  const renderCanvasTrial = canvasIsOpen && canvasCurrent && canvasChanged;
  const previewAspect = renderCanvasTrial ? canvasRatio : aspectRatio;
  const previewRatio = previewAspect === "16:9" ? 16 / 9 : previewAspect === "1:1" ? 1 : 9 / 16;

  useEffect(() => {
    if (!appliedCanvas || handledCanvasResult.current === appliedCanvas.resultVersionId) return;
    handledCanvasResult.current = appliedCanvas.resultVersionId;
    if (canvasDraft?.baseVersionId === appliedCanvas.baseVersionId) {
      setCanvasDraft(null);
      if (canvasIsOpen) {
        onCanvasOpenChange?.(false);
        canvasTrigger.current?.focus({ preventScroll: true });
      }
    }
  }, [appliedCanvas, canvasDraft, canvasIsOpen, onCanvasOpenChange, setCanvasDraft]);

  const closeCanvas = () => {
    onCanvasOpenChange?.(false);
    canvasTrigger.current?.focus({ preventScroll: true });
  };
  const canvasEscape = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    closeCanvas();
  };
  const updateCanvas = (ratio: CanvasRatio, fit: CanvasFit) => {
    onDraftChange();
    setCanvasDraft({ baseVersionId: versionId, ratio, fit });
  };
  const applyCanvas = () => {
    if (busy || canvasSaveBlocked || !canvasChanged || !canvasCurrent || !versionId || !montage.clips.length || lockedShots.length) return;
    void onApplyCanvas?.({ operation_type: "ChangeCanvas", aspect_ratio: canvasRatio, ...(canvasFit ? { fit_mode: canvasFit } : {}) }, versionId);
  };
  const playerViewport = useRef<HTMLDivElement>(null);
  const [solo, setSolo] = useWorkspaceViewState<string[]>(`video.solo:${taskId}:${versionId}`, []);
  const [monitor, setMonitor] = useWorkspaceViewState<"picture"|"original"|null>(`video.monitor:${taskId}:${versionId}`, null);
  const picturePlayback = useRef<PicturePlayback>(null);
  const speechKey = JSON.stringify([canvasMemberScope,taskId,versionId]);
  const [localCuts, setLocalCuts] = useWorkspaceViewState<SpeechCut[]>(`video.localSpeech:${speechKey}`, []);
  const speechCuts = speechDraft?.cuts ?? localCuts;
  const setSpeechCuts = speechDraft?.change ?? setLocalCuts;
  const cuts = useMemo(()=>speechRanges(speechCuts), [speechCuts]);
  const canCompose = Boolean(mode && versionId && montage.picture_spans?.length);
  const compose = canCompose && !renderCanvasTrial && (monitor ? monitor === "picture" : !montage.output_url);
  const previewLabel = useMemo(() => {
    if (montage.foreground?.version_id !== versionId) return "多轨画面 · 仅看布局";
    if (draftPending && !cuts.length) return "多轨预览 · 仅含已保存内容";
    const templates = montage.graphic_overlays?.some(item => item.kind === "template");
    const effects = montage.clips.some(clip => clip.transition_in_seconds ||
      Object.entries(clip.visual_effects ?? {}).some(([key,value]) =>
        value !== (["zoom","contrast","saturation"].includes(key) ? 1 : 0)));
    if (templates || effects) return `多轨预览 · 不含${templates && effects ? "模板和特效" : templates ? "动态模板" : "画面特效"}`;
    return cuts.length ? `多轨预览 · 跳过 ${cuts.length} 段` : "多轨预览";
  }, [cuts, montage.foreground, montage.graphic_overlays, montage.clips, versionId, draftPending]);
  const [sourceTransport, setSourceTransport] = useState<HTMLDivElement | null>(null);
  const [playerSize, setPlayerSize] = useState<{ width: number; height: number } | null>(null);
  const selected = montage.clips.find(clip => clip.id === selectedId);
  const validTracks = subtitleTracks.filter(track => track.timeline_version_id === versionId && track.status === "valid");
  const visibleSubtitleTracks = validTracks.filter(track => track.style.enabled !== false);
  const speechTrack = validTracks.find(track => track.language === "zh-CN") ?? validTracks.find(track => !track.source_language);
  const canCut = Boolean(speechTrack && !speechTrack.source_language && canCompose && !renderCanvasTrial
    && montage.foreground?.version_id === versionId && onPreview);
  const timelineSubtitleTrack = visibleSubtitleTracks.find(track => track.language === "zh-CN") ?? visibleSubtitleTracks[0];
  const englishTrack = timelineSubtitleTrack?.language === "zh-CN" ? visibleSubtitleTracks.find(track => track.language === "en-US") : undefined;
  const [englishOpen, setEnglishOpen] = useWorkspaceViewState(`video.englishOpen:${taskId}`, false);
  const selectedTrack = validTracks.find(track => track.id === selectedSubtitle?.trackId);
  const timelineCue = selectedTrack?.cues.find(cue => cue.id === selectedSubtitle?.cueId);
  const sourceTarget = !montage.output_url && sourcePosition?.versionId === versionId ? sourcePosition : undefined;
  // Direct selection previews that shot, even when a higher track covers it.
  const sourceClip = sourceTarget?.clipId ? montage.clips.find(clip => clip.id === sourceTarget.clipId)
    : sourceTarget ? sourceAt(montage, sourceTarget.seconds) : selected ?? (timelineCue ? sourceAt(montage, timelineCue.start_seconds) : undefined);
  const sourceSeek = useMemo(() => {
    if (!sourceTarget || !sourceClip) return;
    const fraction = (sourceTarget.seconds - sourceClip.timeline_start_seconds) / (sourceClip.timeline_end_seconds - sourceClip.timeline_start_seconds);
    return { seconds: sourceClip.source_start_seconds + fraction * (sourceClip.source_end_seconds - sourceClip.source_start_seconds) };
  }, [sourceTarget, sourceClip]);
  useLayoutEffect(() => {
    sourcePlaying.current = false;
  }, [sourceClip?.id, montage.output_url, mediaActive]);
  useEffect(() => {
    if (!viewActive) return;
    const viewport = playerViewport.current;
    if (!viewport) return;
    const resize = () => {
      const { width: boxWidth, height: boxHeight } = viewport.getBoundingClientRect();
      const style = getComputedStyle(viewport);
      const width = Math.max(0, boxWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0));
      const height = Math.max(0, boxHeight - (parseFloat(style.paddingTop) || 0) - (parseFloat(style.paddingBottom) || 0));
      const fittedWidth = Math.min(width, height * previewRatio);
      const next = { width: fittedWidth, height: fittedWidth / previewRatio };
      setPlayerSize(previous => previous && Math.abs(previous.width - next.width) < .5 && Math.abs(previous.height - next.height) < .5 ? previous : next);
    };
    const observer = new ResizeObserver(resize);
    observer.observe(viewport);
    resize();
    return () => observer.disconnect();
  }, [viewActive, previewRatio]);
  function position(seconds: number) {
    positionRef.current = seconds;
    setTime(seconds);
    onPosition(seconds);
  }
  function seek(value: number, clipId?: string) {
    interactionRevision.current += 1;
    boundedReplay.current = null;
    setSourcePosition(!montage.output_url ? { seconds: value, versionId, clipId } : undefined);
    if (videoRef.current) videoRef.current.currentTime = value;
    position(value);
  }
  function selectShot(clip: CreationTaskMontageClip) {
    if (onSelect(clip.id, false) !== false) seek(clip.timeline_start_seconds, clip.id);
  }
  function seekSpeech(seconds: number) {
    onReplayInterruption?.();
    seek(seconds);
  }
  function outputEvent(video: HTMLVideoElement, state: "loading" | "ready" | "error") {
    if (video === videoRef.current) setOutputState({ identity: outputIdentity, state });
  }
  function startPlayback(video: HTMLVideoElement, onBlocked?: () => void) {
    void video.play().catch(error => {
      if (video !== videoRef.current || error.name === "AbortError") return;
      boundedReplay.current = null;
      continuePlayback.current = false;
      setPlaying(false);
      if (error.name === "NotAllowedError") onBlocked?.();
      else outputEvent(video, "error");
    });
  }
  function togglePlayback() {
    const video = videoRef.current;
    if (!video) return;
    onReplayInterruption?.();
    interactionRevision.current += 1;
    if (video.paused) startPlayback(video);
    else video.pause();
  }
  const titleMediaReady = Boolean(titleReplay?.mediaReady && montage.output_url);
  const outputUrl = compose ? null : montage.output_url && versionId
    ? `${montage.output_url}${montage.output_url.includes("?") ? "&" : "?"}expected_version_id=${encodeURIComponent(versionId)}`
    : montage.output_url;
  function setScrubbing(control: ScrubControl, active: boolean) {
    if (active) {
      onReplayInterruption?.();
      interactionRevision.current += 1;
      scrubbing.current = control;
    } else if (scrubbing.current === control) {
      scrubbing.current = null;
    }
  }
  function stopReplayAtEnd(video: HTMLVideoElement, endSeconds: number) {
    if (video.currentTime < endSeconds) return false;
    boundedReplay.current = null;
    continuePlayback.current = false;
    video.pause();
    video.currentTime = endSeconds;
    return true;
  }
  function replayTitleEdit(turnId?: string) {
    const video = videoRef.current;
    if (!video || !titleReplay || !titleMediaReady || playbackState !== "ready" || !mediaActive) return;
    playRange(video, titleReplay.startSeconds, titleReplay.endSeconds, turnId);
  }
  function playRange(video: HTMLVideoElement, startSeconds: number, endSeconds: number, turnId?: string) {
    const previous = video.currentTime;
    setBlockedReplay(null);
    seek(startSeconds);
    const revision = interactionRevision.current;
    const replay = { identity: outputIdentity, endSeconds };
    boundedReplay.current = replay;
    startPlayback(video, turnId ? () => {
      if (revision === interactionRevision.current) seek(previous);
      setBlockedReplay(turnId);
    } : undefined);
    // Media timeupdate can arrive several frames after the replay boundary.
    const checkEnd = () => {
      replayFrame.current = null;
      if (video !== videoRef.current || boundedReplay.current !== replay) return;
      if (!stopReplayAtEnd(video, replay.endSeconds)) replayFrame.current = requestAnimationFrame(checkEnd);
    };
    if (replayFrame.current !== null) cancelAnimationFrame(replayFrame.current);
    replayFrame.current = requestAnimationFrame(checkEnd);
  }
  const playRequestedReplay = useRef(replayTitleEdit);
  playRequestedReplay.current = replayTitleEdit;
  useEffect(() => {
    if (!replayRequest || attemptedReplay.current.has(replayRequest.turnId)) return;
    const canPlay = mediaActive && versionId === replayRequest.versionId && titleMediaReady && replayRequest.isCurrent();
    if (canPlay && playbackState === "loading") return;
    attemptedReplay.current.add(replayRequest.turnId);
    if (canPlay && playbackState === "ready") playRequestedReplay.current(replayRequest.turnId);
  }, [playbackState, replayRequest, titleMediaReady, versionId, mediaActive]);
  function subtitleLane(track?: CreationTaskSubtitleTrack, toggle?: ReactNode) {
    return <SubtitleTimelineTrack showSelection={mode !== "pro"} track={track} montage={montage} toggle={toggle}
      selectedCueId={track && track.id === selectedTrack?.id ? timelineCue?.id ?? null : null}
      onSelect={(id, seconds) => {
        if (!track) return;
        if (onSelectSubtitle(id, track.id) !== false) seekSpeech(seconds);
      }} onEdit={onEditSubtitle && track ? id => onEditSubtitle(id, track.id) : undefined} />;
  }
  const englishReview = englishTrack?.cues.filter(cue => cue.needs_review === true).length;
  const subtitleTrack = <>
    {subtitleLane(timelineSubtitleTrack, englishTrack && <button type="button" aria-expanded={englishOpen}
      aria-label={`${englishOpen ? "收起" : "展开"}英文字幕${englishReview ? `，${englishReview} 句待核对` : ""}`}
      className={ui.englishToggle} data-review={Boolean(englishReview)} onClick={() => setEnglishOpen(!englishOpen)}>EN{englishReview ? ` · ${englishReview}` : ""}</button>)}
    {englishOpen && englishTrack && subtitleLane(englishTrack)}
  </>;
  const previewTools = <div className={ui.monitorTools} role="group" aria-label="预览工具">
    <IconButton label={storyboardOpen ? "收起镜头列表" : "展开镜头列表"} aria-expanded={storyboardOpen} onClick={() => setStoryboardOpen(open => !open)}><ListVideo /></IconButton>
    {panel.openQuickInspector ? <IconButton label="编辑镜头参数" onClick={event => panel.openQuickInspector?.(event.currentTarget)}><SlidersHorizontal /></IconButton> : null}
    {onApplyCanvas ? <Tooltip label="画幅设置"><Button ref={canvasTrigger} variant="ghost" type="button"
      aria-label={canvasDraft && (canvasChanged || !canvasCurrent) ? "画幅设置 · 草稿" : "画幅设置"}
      aria-expanded={canvasIsOpen} aria-controls={canvasControlsId} onKeyDown={canvasIsOpen ? canvasEscape : undefined}
      onClick={() => canvasIsOpen ? closeCanvas() : onCanvasOpenChange?.(true)}>
      <span>{renderCanvasTrial ? `试调 ${previewAspect}` : aspectRatio}</span><ChevronDown size={13}/>
    </Button></Tooltip> : null}
    {outputUrl ? <IconButton ref={fullscreenButton} className={ui.iconButton} label={isFullscreen ? "退出全屏预览" : "全屏预览"} aria-pressed={isFullscreen}
      onClick={() => { if (isFullscreen) void document.exitFullscreen?.(); else void videoRef.current?.requestFullscreen?.(); }} type="button"><Maximize size={16} /></IconButton> : null}
    {!toolbarHost ? renderAction : null}
  </div>;
  const [timelineHeight, setTimelineHeight] = useWorkspaceViewState(`video.timelineHeight:${taskId}`, 37);
  function resizeTimeline(percent: number) {
    setTimelineHeight(Math.min(55, Math.max(30, Math.round(percent))));
  }
  return <div className={ui.stage} style={{ "--timeline-height": `${timelineHeight}%` } as React.CSSProperties}>
    {toolbarHost && renderAction ? createPortal(renderAction, toolbarHost) : null}
    <div className={ui.previewSurface} data-mode={mode}>
    {mode && <SpeechDocument key={speechKey} hidden={mode !== "simple" || panel.inspectorOpen} track={speechTrack}
      narration={montage.foreground ? [] : montage.cues} time={time} formatTime={editorTime}
      onSeek={seconds=>{picturePlayback.current?.pause();seekSpeech(seconds);}}
      edit={canCut ? {cuts:speechCuts, duration:montage.duration_seconds, saving:Boolean(busy || canvasSaveBlocked),
        blocked:Boolean(busy || (speechDraft?.blocked ?? draftPending) || canvasIsOpen),
        pause:()=>{picturePlayback.current?.pause();videoRef.current?.pause();},
        change:next=>{
          picturePlayback.current?.pause();videoRef.current?.pause();
          setMonitor("picture");setSpeechCuts(next);onDraftChange();
        },
        apply:ranges=>{
          seekSpeech(Math.min(ranges[0][0], Math.round(montage.duration_seconds*1000) - ranges.reduce((n,[a,b])=>n+b-a,0))/1000);
          void onPreview?.({operation_type:"RemoveTimelineRanges",range_edit:{removed_ranges_ms:ranges,
            reason:"按文稿选定的句子或间隔剪掉对应时段，保留其他内容。"}});
        }} : undefined}
      onListen={compose ? cue=>picturePlayback.current?.listen(cue.start_seconds,cue.end_seconds) : outputUrl && playbackState === "ready" ? cue => {
        onReplayInterruption?.();
        if (videoRef.current) playRange(videoRef.current, cue.start_seconds, cue.end_seconds);
      } : undefined}
      onRefine={speechTrack && !cuts.length && !draftPending && onModeChange ? cue => {
        seekSpeech(cue.start_seconds);
        onSelectSubtitle(cue.id, speechTrack.id);
        onModeChange("pro");
      } : undefined} />}
    <div className={ui.editorAuxiliary} ref={auxiliaryRef} data-editor-auxiliary />
    <section className={ui.monitor} aria-label="视频预览">
    {mode && onModeChange && <header className={ui.modeBar}>
      {canCompose && !renderCanvasTrial ? <button type="button" className={ui.previewChoice}
        aria-label={compose ? montage.output_url ? "查看当前成片" : "查看镜头原片" : "查看多轨画面"}
        onClick={()=>{
          onReplayInterruption?.();
          setPlaying(false);
          if (compose && !montage.output_url) {
            const seconds = positionRef.current;
            const pinned = selected && selected.timeline_start_seconds <= seconds && seconds < selected.timeline_end_seconds
              && montage.video_tracks?.some(track => track.visible && track.id === (selected.video_track_id ?? "v1"));
            setSourcePosition({seconds,versionId,clipId:pinned ? selected.id : undefined});
          }
          setMonitor(compose?"original":"picture");
        }}>
        {compose ? previewLabel : outputUrl ? draftPending ? "上次成片 · 未含当前修改" : "当前版本成片" : "当前草稿 · 原片预览"}
        <Replace size={13}/></button> : <span>{outputUrl ? draftPending || renderCanvasTrial ? "上次成片 · 未含当前修改" : "当前版本成片" : "当前草稿 · 原片预览"}</span>}
      <div role="group" aria-label="剪辑模式">
        <button type="button" aria-pressed={mode === "simple"} onClick={() => onModeChange("simple")}>极简模式</button>
        <button type="button" aria-pressed={mode === "pro"} onClick={() => onModeChange("pro")}>专业模式</button>
      </div>
    </header>}
    <div className={ui.playerViewport} ref={playerViewport}>
    <div className={ui.player} data-editor-player data-editor-aspect-ratio={previewAspect} data-canvas-preview-fit={renderCanvasTrial && canvasFit ? canvasFit : undefined} style={{ aspectRatio: previewRatio, ...(playerSize ?? {}) }}>
      {compose && versionId ? <PictureMonitor key={speechKey} playback={picturePlayback} cuts={cuts} taskId={taskId} version={versionId} onPlaying={setPlaying}
        montage={montage} time={time} ratio={previewRatio} muted={muted} toggleMute={()=>setMuted(!muted)}
        position={position} active={mediaActive} narration={narrationReference} solo={solo} format={editorTime}
        selected={audioSelection || selectedSubtitle || selectedOverlayId ? null : selectedId} transport={sourceTransport}
        editable={mode==="pro" && Boolean(onPreview)} snap={snapping} blocked={Boolean(busy || draftPending || canvasIsOpen)}
        interrupt={()=>{interactionRevision.current++;onReplayInterruption?.();}}
        select={id=>onSelect(id,false)!==false} save={input=>void onPreview?.(input)}/> : outputUrl ? <WorkspaceVideo key={`${outputIdentity}:${outputRetry}`} aria-label="剪辑成片预览" positionKey="" ref={videoRef} playsInline preload="metadata" src={apiUrl(outputUrl)} muted={muted}
        onLoadedMetadata={event => {
          const video = event.currentTarget;
          if (video !== videoRef.current) return;
          video.currentTime = Math.min(positionRef.current, Number.isFinite(video.duration) ? video.duration : montage.duration_seconds);
          if (boundedReplay.current && boundedReplay.current.identity !== outputIdentity) {
            boundedReplay.current = null;
            continuePlayback.current = false;
            setPlaying(false);
          }
          if (continuePlayback.current) startPlayback(video);
        }}
        onLoadedData={event => { if (event.currentTarget.readyState >= 2) outputEvent(event.currentTarget, "ready"); }} onCanPlay={event => outputEvent(event.currentTarget, "ready")}
        onTimeUpdate={event => {
          const video = event.currentTarget;
          if (video !== videoRef.current) return;
          const replay = boundedReplay.current;
          if (replay?.identity === outputIdentity) stopReplayAtEnd(video, replay.endSeconds);
          if (!scrubbing.current) position(video.currentTime);
        }}
        onSeeked={event => {
          if (event.currentTarget === videoRef.current && !scrubbing.current) position(event.currentTarget.currentTime);
        }}
        onPlay={event => { if (event.currentTarget === videoRef.current) { interactionRevision.current += 1; continuePlayback.current = true; setPlaying(true); } }}
        onPause={event => { if (event.currentTarget === videoRef.current) {
          boundedReplay.current = null;
          continuePlayback.current = false;
          setPlaying(false);
          if (!scrubbing.current) position(event.currentTarget.currentTime);
        } }}
        onEnded={event => { if (event.currentTarget === videoRef.current) { boundedReplay.current = null; continuePlayback.current = false; setPlaying(false); } }}
        onError={event => {
          if (event.currentTarget !== videoRef.current) return;
          boundedReplay.current = null;
          continuePlayback.current = false;
          setPlaying(false);
          outputEvent(event.currentTarget, "error");
        }} />
        : sourceClip ? <ClipMedia key={clipMediaKey(sourceClip, taskId)} clip={sourceClip} taskId={taskId} preview sourceSeek={sourceSeek}
          transport={mode ? sourceTransport : undefined} muted={mode ? muted : undefined} onMute={() => setMuted(!muted)}
          onSourceTime={sourceClip.source_end_seconds > sourceClip.source_start_seconds ? seconds => {
            const fraction = (seconds - sourceClip.source_start_seconds) / (sourceClip.source_end_seconds - sourceClip.source_start_seconds);
            position(sourceClip.timeline_start_seconds + fraction * (sourceClip.timeline_end_seconds - sourceClip.timeline_start_seconds));
          } : undefined}
          onPlaybackChange={active => {
            sourcePlaying.current = active;
            if (active) {
              interactionRevision.current += 1;
              onReplayInterruption?.();
            }
          }} />
          : <p>{sourceTarget ? "此处暂无画面" : montage.clips.length ? "从时间线选择镜头" : "时间线还没有镜头"}</p>}
      {outputUrl && playbackState !== "ready" ? <div className={mediaUi.playerState} role={playbackState === "error" ? "alert" : "status"}>
        <span>{playbackState === "error" ? "成片暂时无法播放" : "正在读取成片…"}</span>
        {playbackState === "error" ? <button className={ui.button} type="button" onClick={() => { setOutputState({ identity: outputIdentity, state: "loading" }); setPlaying(false); setOutputRetry(value => value + 1); }}>重新读取成片</button> : null}
      </div> : null}
    </div>
    </div>
    <div className={ui.monitorBar}>
      {outputUrl ? <div className={ui.transport} data-editor-transport role="group" aria-label="作品播放控制">
        <div className={ui.monitorReadout}>
          {!mode && <span className={ui.monitorMode}>合成预览</span>}
          <time className={ui.monitorTime}>{editorTime(time)} <span>/ {editorTime(montage.duration_seconds)}</span></time>
        </div>
        <IconButton className={ui.iconButton} label="跳到开头" onClick={() => { onReplayInterruption?.(); seek(0); }}><SkipBack /></IconButton>
        <IconButton className={`${ui.iconButton} ${ui.playButton}`} label={playing && playbackState === "ready" ? "暂停成片" : "播放成片"} onClick={togglePlayback}>{playing && playbackState === "ready" ? <Pause /> : <Play />}</IconButton>
        <IconButton className={ui.iconButton} label="跳到结尾" onClick={() => { onReplayInterruption?.(); seek(montage.duration_seconds); }}><SkipForward /></IconButton>
        <input aria-label="成片播放位置" aria-valuetext={editorTime(time)} type="range" min={0} max={montage.duration_seconds} step={0.01} value={Math.min(time, montage.duration_seconds)}
          onPointerDown={() => setScrubbing("monitor", true)}
          onPointerUp={() => setScrubbing("monitor", false)}
          onPointerCancel={() => setScrubbing("monitor", false)}
          onLostPointerCapture={() => setScrubbing("monitor", false)}
          onChange={event => { onReplayInterruption?.(); seek(Number(event.target.value)); }} />
        <IconButton className={ui.iconButton} label={muted ? "取消静音" : "静音"} onClick={() => setMuted(!muted)}>{muted ? <VolumeX /> : <Volume2 />}</IconButton>
      </div> : compose || mode && sourceClip && (sourceClip.asset_id || sourceClip.person_render_id)
        ? <div className={ui.sourceTransport} ref={setSourceTransport} />
        : <span className={ui.monitorMode}>当前剪辑尚未合成</span>}
      {titleReplay && titleMediaReady
        ? <Button variant="outline" type="button" disabled={playbackState !== "ready"} onClick={() => replayTitleEdit()}>回放刚才的修改</Button>
        : titleReplay && !replayStatus ? <span role="status">本次标题修改已保存，当前版本待合成。</span> : null}
      {replayStatus ? <span role="status">{replayStatus}</span> : null}
      {titleMediaReady && blockedReplay && blockedReplay === replayRequest?.turnId
        ? <span role="status">浏览器需要你点击回放按钮。</span> : null}
      {montage.low_confidence_clip_count > 0 ? <span className={ui.monitorWarning}>{montage.low_confidence_clip_count} 个镜头待查看</span> : null}
      {previewTools}
    </div>
    {onApplyCanvas ? <section id={canvasControlsId} className={ui.canvasFields} hidden={!canvasIsOpen}
      aria-label="画幅试调" onKeyDown={canvasEscape}>
      <div className={ui.canvasGrid}>
        <label className={ui.field}>画幅<CardSelect label="成片画幅" disabled={busy || canvasPending || !canvasCurrent}
          value={canvasRatio} onChange={value => updateCanvas(value as CanvasRatio, canvasFit)}
          options={[{ value: "9:16", label: "9:16 竖屏" }, { value: "16:9", label: "16:9 横屏" }, { value: "1:1", label: "1:1 方形" }]} /></label>
        <label className={ui.field}>画面<CardSelect label="整片画面适配" disabled={busy || canvasPending || !canvasCurrent}
          value={canvasFit} onChange={value => updateCanvas(canvasRatio, value as CanvasFit)}
          options={[{ value: "", label: "各镜头原样" }, { value: "fit", label: "完整画面" }, { value: "fill", label: "填满画面" }]} /></label>
      </div>
      <div className={ui.canvasActions}>
        <Button variant="ghost" type="button" disabled={busy || canvasPending}
          onClick={() => { setCanvasDraft(null); closeCanvas(); }}>取消试调</Button>
        {canvasPending ? <Button variant="outline" type="button" disabled={busy}
          onClick={onReadCanvas}>查询原画幅保存</Button> :
          <Button type="button" disabled={busy || canvasSaveBlocked || !canvasChanged || !canvasCurrent || !versionId || !montage.clips.length || lockedShots.length > 0}
            onClick={applyCanvas}>应用画幅</Button>}
      </div>
      <p>{renderCanvasTrial ? "构图示意。字幕以新成片为准。" : "调整画幅或画面适配后可试看构图。"}
        {" "}应用将生成新版本，成片和封面需要重新制作。</p>
      {!!lockedShots.length && <p role="status">先解锁镜头 {lockedShots.join("、")}，再应用画幅。</p>}
      {!canvasCurrent && <p role="status">版本已变化。取消旧试调后可按当前版本重新调整。</p>}
      {canvasSaveError && <p role="alert">{canvasSaveError}</p>}
    </section> : null}
    </section>
    </div>
    {storyboardOpen ? <div className={ui.storyboard} data-workspace-scroll="storyboard" aria-label="镜头故事板">{montage.clips.map((clip, index) => <button key={clip.id} type="button" aria-label={`选择镜头 ${index + 1}`} aria-describedby={`${storyboardId}-thumbnail-${index}`} aria-pressed={selectedId === clip.id} className={ui.shot} onClick={() => { if (outputUrl) onSelect(clip.id); else selectShot(clip); }}>
      <span className={ui.shotImage}><ClipThumbnail clip={clip} taskId={taskId} statusId={`${storyboardId}-thumbnail-${index}`} />{clip.locked ? <Lock size={13} /> : clip.needs_confirmation ? <span className={ui.reviewDot} title="待确认" /> : null}</span>
      <span className={ui.shotLabel}><strong>镜头 {String(index + 1).padStart(2, "0")}</strong><small>{editorTime(clip.timeline_start_seconds)}–{editorTime(clip.timeline_end_seconds)}</small></span>
    </button>)}</div> : null}
    {mode && <div role="separator" aria-label="时间线高度" aria-orientation="horizontal" tabIndex={0}
      aria-valuenow={timelineHeight} aria-valuemin={30} aria-valuemax={55} aria-valuetext={`${timelineHeight}%`}
      className={ui.timelineResize} onPointerDown={event => {
        if (event.button === 0) event.currentTarget.setPointerCapture(event.pointerId);
      }} onPointerMove={event => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        const stage = event.currentTarget.parentElement!.getBoundingClientRect();
        resizeTimeline((stage.bottom - event.clientY) * 100 / stage.height);
      }} onDoubleClick={() => resizeTimeline(37)} onKeyDown={event => {
        const next = { ArrowUp: timelineHeight + 2, ArrowDown: timelineHeight - 2, Home: 30, End: 55 }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        resizeTimeline(next);
      }} />}
    <TimelineViewport actions={<>{timelineActions}{mode && <VideoTrackTools montage={montage} playhead={time} snapping={snapping}
      toggleSnap={() => setSnapping(!snapping)} versionId={versionId} busy={busy} draftPending={draftPending}
      selectedClipId={audioSelection ? null : selectedId} onPreview={onPreview} />}</>} duration={montage.duration_seconds} time={time} playing={playing} selectedTime={audioSelection?.seconds ?? timelineCue?.start_seconds ?? selected?.timeline_start_seconds} selectionKey={audioSelection?.id ?? timelineCue?.id ?? selectedId} formatTime={editorTime} onScrubChange={active => setScrubbing("timeline", active)} onSeek={value => { onReplayInterruption?.(); seek(value); }}>
      {onSelectOverlay && montage.graphic_overlays?.length ? <OverlayTimeline formatTime={editorTime} items={montage.graphic_overlays} duration={montage.duration_seconds} selectedId={selectedOverlayId} disabled={busy} onSelect={onSelectOverlay}/> : null}
      {subtitleTrack}
      <VideoTrackEditor playhead={time} snapping={snapping} draftPending={draftPending} montage={montage} versionId={versionId} busy={busy} selectedClipId={audioSelection ? null : selectedId}
        onSelectClip={selectShot}
        renderThumbnail={clip => <TimelineThumbnail clip={clip} taskId={taskId} />} formatTime={editorTime}
        onPreview={onPreview} onDraftChange={onDraftChange} />
      {audioTracks ? audioTracks(solo, setSolo) : <NarrationWaveformTrack versionId={versionId} durationSeconds={montage.duration_seconds} taskId={taskId} narrationCacheKey={narrationCacheKey} clips={montage.clips} cues={montage.cues} selectedId={selectedId}
        onSelect={id => {
          const shot = montage.clips.find(clip => clip.id === id);
          if (!shot) return;
          if (onSelect(id, false) !== false) seek((shot.timeline_start_seconds + shot.timeline_end_seconds) / 2, id);
        }} />}
    </TimelineViewport>
  </div>;
}

export function ClipTimelineAudioPreview({ taskId, versionId, start, end, busy }: {
  taskId: string; versionId: string | null; start: number; end: number; busy: boolean;
}) {
  const context = JSON.stringify([taskId, versionId, start, end]);
  const currentContext = useRef({ value: context, revision: 0 });
  if (currentContext.current.value !== context) currentContext.current = { value: context, revision: currentContext.current.revision + 1 };
  const [audio, setAudio] = useState<{ context: string; url: string } | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<{ context: string; message: string } | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const [job, setJob] = useState<{ context: string; value: TaskMediaJob } | null>(null);
  useEffect(() => { setWorking(false); return () => controllerRef.current?.abort(); }, [context]);
  async function listen() {
    const snapshot = currentContext.current;
    const controller = new AbortController();
    controllerRef.current?.abort(); controllerRef.current = controller;
    setWorking(true); setError(null); setAudio(null); setJob(null);
    try {
      const response = await listenCreationTaskAudio(taskId, { base_version_id: versionId,
        start_seconds: start, end_seconds: end, solo_track_ids: [] });
      const result = await resolveCreationTaskMediaResponse(taskId, response, "audio_listen", {
        signal: controller.signal, baseVersionId: versionId,
        onUpdate: value => { if (!controller.signal.aborted && currentContext.current === snapshot) setJob({ context, value }); },
      });
      if (!controller.signal.aborted && currentContext.current === snapshot) setAudio({ context, url: result.audio_url });
    } catch (cause) {
      if (!controller.signal.aborted && currentContext.current === snapshot && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError({ context, message: cause instanceof Error ? cause.message : "镜头混音试听失败" });
    } finally { if (controllerRef.current === controller && !controller.signal.aborted) setWorking(false); }
  }
  async function cancelListen() {
    if (!job || job.context !== context) return;
    const snapshot = currentContext.current;
    try {
      const result = await cancelCreationTaskMediaJob(taskId, job.value.job_id);
      if (currentContext.current !== snapshot) return;
      setJob({ context, value: result });
      if (result.status === "cancelled") { controllerRef.current?.abort(); setWorking(false); }
    } catch (cause) { if (currentContext.current === snapshot) setError({ context, message: cause instanceof Error ? cause.message : "试听取消未完成" }); }
  }
  return <>
    {audio?.context === context ? <WorkspaceAudio aria-label="当前镜头混音" controls preload="metadata" src={apiUrl(audio.url)} />
      : <button className={ui.button} type="button" disabled={busy || working} onClick={() => void listen()}>{working ? "生成试听…" : "试听声音"}</button>}
    {job?.context === context && job.value.status !== "succeeded" ? <p role="status">{taskMediaJobLabel(job.value)}{["queued", "running", "interrupted"].includes(job.value.status) ? <button className={ui.button} type="button" onClick={() => void cancelListen()}>取消试听</button> : null}</p> : null}
    {error?.context === context ? <p role="alert">{error.message}</p> : null}
  </>;
}

type SourceCutControl = Pick<ComponentProps<"button">, "onClick" | "onKeyDown" | "aria-controls" | "aria-expanded">;

export function VideoClipQuickEditor({ clip, index, busy, draft, onDraftStateChange, onDraftChange, onPreview, onOpenDetails, sourceCutControl }: {
  clip: CreationTaskMontageClip; index: number; busy: boolean; draft: VideoClipDraft;
  onDraftStateChange: (draft: VideoClipDraft) => void; onDraftChange: () => void;
  onPreview: (input: CreationTaskExactEditInput) => void; onOpenDetails: () => void; sourceCutControl?: SourceCutControl;
}) {
  const [tab, setTab] = useWorkspaceViewState<"trim" | "frame" | "replace">("video.tab", "trim");
  const latestDraft = useRef(draft);
  const lastApplied = useRef<string | null>(null);
  useEffect(() => { if (!busy) lastApplied.current = null; }, [busy]);
  latestDraft.current = draft;
  const trimChanged = draft.start !== clip.source_start_seconds;
  const canTrim = !busy && !clip.locked && trimChanged && Number.isFinite(draft.start) && draft.start >= 0;
  const frameChanged = draft.mode !== (clip.fit_mode ?? "fill") || draft.x !== (clip.crop_x ?? .5) || draft.y !== (clip.crop_y ?? .5);
  function update(next: VideoClipDraft) { latestDraft.current = next; lastApplied.current = null; onDraftStateChange(next); onDraftChange(); }
  function applyTrim() {
    const next = latestDraft.current;
    const submission = { operation_type: "TrimClip", clip_id: clip.id, source_start_seconds: next.start } as const;
    const key = JSON.stringify(submission);
    if (!busy && !clip.locked && Number.isFinite(next.start) && next.start >= 0 && next.start !== clip.source_start_seconds && lastApplied.current !== key) {
      lastApplied.current = key;
      onPreview(submission);
    }
  }
  function applyFrame() {
    const next = latestDraft.current;
    const validCrop = Number.isFinite(next.x) && Number.isFinite(next.y) && next.x >= 0 && next.x <= 1 && next.y >= 0 && next.y <= 1;
    const changed = next.mode !== (clip.fit_mode ?? "fill") || next.x !== (clip.crop_x ?? .5) || next.y !== (clip.crop_y ?? .5);
    const submission = { operation_type: "ChangeCrop", clip_id: clip.id, fit_mode: next.mode, crop_x: next.x, crop_y: next.y } as const;
    const key = JSON.stringify(submission);
    if (!busy && !clip.locked && validCrop && changed && lastApplied.current !== key) {
      lastApplied.current = key;
      onPreview(submission);
    }
  }
  return <div className={quickUi.editor} aria-label={`镜头 ${index + 1} 快速编辑`}>
    <div className={quickUi.summary}><strong>镜头 {String(index + 1).padStart(2, "0")}</strong><span>成片 {editorTime(clip.timeline_start_seconds)}–{editorTime(clip.timeline_end_seconds)}</span></div>
    <nav className={quickUi.tabs} aria-label="快速编辑类别">
      <button aria-pressed={tab === "trim"} onClick={() => setTab("trim")} type="button">裁剪</button>
      <button aria-pressed={tab === "frame"} onClick={() => setTab("frame")} type="button">画面</button>
      <button aria-pressed={tab === "replace"} onClick={() => setTab("replace")} type="button">换素材</button>
    </nav>
    <div className={quickUi.body}>
      {tab === "trim" ? <section className={quickUi.controlGroup}>
        <h3>裁剪源画面</h3>
        <label>起点（秒）<input aria-label={`镜头 ${index + 1} 快速裁剪起点`} type="number" min={0} step={.1} value={Number.isFinite(draft.start) ? draft.start : ""} disabled={busy || clip.locked} onChange={event => update({ ...latestDraft.current, start: event.target.value === "" ? Number.NaN : Number(event.target.value) })} onKeyDown={event => { if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); applyTrim(); } }} /></label>
        <div className={quickUi.valueRow}><span>源区间</span><output>{Number.isFinite(draft.start) ? `${editorTime(draft.start)}–${editorTime(draft.start + clip.source_end_seconds - clip.source_start_seconds)}` : "请输入有效秒数"}</output></div>
        {trimChanged ? <button className={ui.button} type="button" disabled={!canTrim} onClick={applyTrim}>应用裁剪</button> : null}
      </section> : tab === "frame" ? <section className={quickUi.controlGroup}>
        <h3>画面适配</h3>
        <label>显示方式<CardSelect label={`镜头 ${index + 1} 快速画面方式`} value={draft.mode} disabled={busy || clip.locked} onChange={value => { update({ ...latestDraft.current, mode: value as "fill" | "fit" }); applyFrame(); }} options={[{value:"fill",label:"填满画面"},{value:"fit",label:"完整显示"}]} /></label>
        {draft.mode === "fill" ? <div className={quickUi.cropControls}>
          <label>水平位置 <output>{Math.round(draft.x * 100)}%</output><input aria-label={`镜头 ${index + 1} 快速裁切水平位置`} type="range" min={0} max={1} step={.05} value={draft.x} disabled={busy || clip.locked} onChange={event => update({ ...latestDraft.current, x: Number(event.target.value) })} onPointerUp={applyFrame} onKeyUp={applyFrame} onBlur={applyFrame} /></label>
          <label>垂直位置 <output>{Math.round(draft.y * 100)}%</output><input aria-label={`镜头 ${index + 1} 快速裁切垂直位置`} type="range" min={0} max={1} step={.05} value={draft.y} disabled={busy || clip.locked} onChange={event => update({ ...latestDraft.current, y: Number(event.target.value) })} onPointerUp={applyFrame} onKeyUp={applyFrame} onBlur={applyFrame} /></label>
        </div> : null}
      </section> : <section className={quickUi.controlGroup}>
        <h3>替换镜头素材</h3>
        <p>在镜头详情中选择已审核候选并预览替换。</p>
      </section>}
    </div>
    <footer className={quickUi.footer}>
      <small>{clip.locked ? "镜头已锁定" : tab === "trim" && trimChanged || tab === "replace" ? "" : tab === "frame" && frameChanged ? "结束拖动后应用" : "已保存"}</small>
      {tab === "trim" && sourceCutControl ? <button type="button" disabled={busy} {...sourceCutControl}>截取并保存</button> : null}
      {tab === "replace" ? <button onClick={onOpenDetails} type="button">打开镜头详情</button> : null}
    </footer>
  </div>;
}

type PlayheadOperation = "insert" | "overwrite";
type PlayheadTarget = { operation: PlayheadOperation; seconds: number };
type CandidateRange = { candidateKey: string; start: string; end: string };

export type InsertDraft = { target: PlayheadTarget | null; range: CandidateRange | null; overwriteEnd: string };

function InsertCandidateEditor({ draft, update, candidates, clip, duration, busy, onPreview, onDraftChange }: {
  draft: InsertDraft; update: (draft: InsertDraft) => void; candidates: MontageClipCandidate[]; clip: CreationTaskMontageClip;
  duration: number; busy: boolean; onPreview: (input: CreationTaskExactEditInput) => void;
  onDraftChange: (changed: boolean) => void;
}) {
  const { target, range, overwriteEnd } = draft;
  const keyOf = (item: MontageClipCandidate) => `${item.asset_id}:${item.segment_id}`;
  const candidate = candidates.find(item => keyOf(item) === range?.candidateKey);
  const overwrite = target?.operation === "overwrite";
  const label = target ? overwrite ? "覆盖播放头区间" : "插入到播放头" : "插在当前镜头之后";
  const start = Number(range?.start), end = Number(range?.end);
  const sourceValid = Boolean(candidate && range?.start && range.end && start >= candidate.start_seconds
    && end <= candidate.end_seconds && Math.round((end - start) * 1000) >= 40);
  const targetEnd = Number(overwriteEnd);
  const targetValid = target && target.seconds >= 0 && target.seconds <= duration
    && (!overwrite || (overwriteEnd !== "" && Math.round(targetEnd * 1000) > Math.round(target.seconds * 1000) && targetEnd <= duration));
  function select(value: string) {
    const item = candidates.find(option => keyOf(option) === value);
    if (!item) return;
    update({ ...draft, range: { candidateKey: value, start: String(item.start_seconds), end: String(item.end_seconds) } });
    if (target) onDraftChange(true);
    else onPreview({ operation_type: "InsertClip", clip_id: clip.id, asset_id: item.asset_id, segment_id: item.segment_id, source_start_seconds: item.start_seconds });
  }
  function apply() {
    if (busy || clip.locked || !candidate || !sourceValid || !targetValid) return;
    const source = { asset_id: candidate.asset_id, segment_id: candidate.segment_id, source_start_seconds: start,
      source_end_seconds: end, playhead_seconds: target.seconds };
    onPreview(overwrite ? { operation_type: "OverwriteClipAtPlayhead", ...source, overwrite_end_seconds: targetEnd }
      : { operation_type: "InsertClipAtPlayhead", ...source });
  }
  return <section className={ui.propertySection}>
    <label className={ui.field}>{label}<AppSelect aria-label={label} disabled={busy || Boolean(target && clip.locked)}
      value={candidate ? keyOf(candidate) : ""} onValueChange={select}>
      <AppSelectOption value="" disabled>选择候选片段</AppSelectOption>
      {candidates.map(item => <AppSelectOption key={keyOf(item)} value={keyOf(item)}>{item.file_name} · {item.description} · 源 {editorTime(item.start_seconds)}–{editorTime(item.end_seconds)}</AppSelectOption>)}
    </AppSelect></label>
    {target && range && candidate && <>
      <p>播放头 {target.seconds} 秒 · 可用源区间 {candidate.start_seconds}–{candidate.end_seconds} 秒</p>
      <div className={ui.twoFields}>{(["start", "end"] as const).map(field => <label key={field}>
        {field === "start" ? "源入点（秒）" : "源出点（秒）"}<input type="number" min={candidate.start_seconds}
          max={candidate.end_seconds} step="0.001" value={range[field]} disabled={busy || clip.locked}
          onChange={event => { update({ ...draft, range: { ...range, [field]: event.target.value } }); onDraftChange(true); }} />
      </label>)}</div>
      {!sourceValid && <small>请选择候选范围内至少 0.04 秒的素材。</small>}
      {overwrite && <label className={ui.field}>覆盖结束（秒）<input type="number" min={target.seconds} max={duration}
        step="0.001" value={overwriteEnd} disabled={busy || clip.locked}
        onChange={event => { update({ ...draft, overwriteEnd: event.target.value }); onDraftChange(true); }} /></label>}
      {overwrite && <small>覆盖结束后的内容随新旧片段的时长差移动。</small>}
      <button className={ui.button} type="button" disabled={busy || clip.locked || !sourceValid || !targetValid}
        onClick={apply}>{overwrite ? "应用覆盖" : "应用插入"}</button>
    </>}
  </section>;
}

export function VideoClipInspector({ layoutControls, activeRangeDraft, onRangeDraft, canStartInsert, activeSplitDraft, splitDraftReady = true, onSplitDraftChange, clip, index, count, taskId, versionId, subtitleTracks, personRender, personRenderCapability, portraitAvailable, graphicOverlays, durationSeconds, allClipIds, hasOutput, busy, initialDraft, onDraftStateChange, onPreview, onDraftChange, onReplace, candidates, replacing, onAddSegment, inserting, onPerson, onAddOriginal, onVisualSave, onVisualPreview, getPlayhead, onSelectOverlay, onTemplatePreview, sourceCutControl }: {
  layoutControls?: ReactNode;
  activeRangeDraft?: InsertDraft;
  onRangeDraft?: (input: InsertDraft, candidateName: string) => void;
  canStartInsert?: () => boolean;
  activeSplitDraft?: string;
  splitDraftReady?: boolean;
  onSplitDraftChange?: (seconds: string) => void;
  clip: CreationTaskMontageClip; index: number; count: number; taskId: string; versionId: string | null; subtitleTracks: CreationTaskSubtitleTrack[];
  personRender: CreationTaskPersonRender | undefined; personRenderCapability: CreationTaskPersonRenderCapability; portraitAvailable: boolean | undefined;
  graphicOverlays: GraphicOverlay[] | undefined; durationSeconds: number; allClipIds: string[]; hasOutput: boolean; busy: boolean;
  initialDraft?: VideoClipDraft; onDraftStateChange?: (draft: VideoClipDraft) => void;
  getPlayhead?: () => number | null;
  sourceCutControl?: SourceCutControl;
  onSelectOverlay?: (id:string|null)=>void;
  onPreview: (input: CreationTaskExactEditInput) => void; onTemplatePreview?: (input: CreationTaskExactEditInput) => void; onDraftChange: (changed: boolean) => void; onReplace: () => void;
  candidates: MontageClipCandidate[]; replacing: boolean; onAddSegment?: (atPlayhead?: boolean) => void; inserting?: boolean; onPerson: (command: string) => void; onAddOriginal?: () => void;
  onVisualSave?: (input: import("@/lib/types").VisualEditInput) => void; onVisualPreview?: (input: CreationTaskExactEditInput) => void;
}) {
  const page = useWorkspacePage();
  const [tab, setTab] = useWorkspaceViewState("video.inspector-tab", "properties");
  const [start, setStart] = useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".start", initialDraft?.start ?? clip.source_start_seconds);
  const [transitionSeconds,setTransitionSeconds]=useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".transitionSeconds", clip.transition_in_seconds ?? 0);
  const [linkedRate, setLinkedRate] = useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".linkedRate", 1);
  const [rate, setRate] = useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".rate", Number(((clip.source_end_seconds - clip.source_start_seconds) / (clip.timeline_end_seconds - clip.timeline_start_seconds)).toFixed(3)));
  const [splitInput, setSplitInput] = useWorkspaceViewState(`clip:${clip.id}:${versionId}.splitAt`,
    String(Number(((clip.timeline_start_seconds + clip.timeline_end_seconds) / 2).toFixed(3))));
  const splitPosition = activeSplitDraft ?? splitInput;
  const splitAt = splitPosition.trim() ? Number(splitPosition) : Number.NaN;
  function updateSplitPosition(seconds: string) {
    if (onSplitDraftChange) {
      onSplitDraftChange(seconds);
    } else {
      setSplitInput(seconds);
      onDraftChange(true);
    }
  }
  const [mode, setMode] = useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".mode", initialDraft?.mode ?? clip.fit_mode ?? "fill");
  const [x, setX] = useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".x", initialDraft?.x ?? clip.crop_x ?? .5);
  const [y, setY] = useWorkspaceViewState(`clip:${clip.id}:${versionId}`+".y", initialDraft?.y ?? clip.crop_y ?? .5);
  const [localInsertDraft, setInsertDraft] = useWorkspaceViewState<InsertDraft | null>(
    `clip:${taskId}:${versionId}:${clip.id}.insertTarget`, null);
  const insertDraft = activeRangeDraft ?? localInsertDraft;
  function updateInsertDraft(input: InsertDraft) {
    if (input.target && input.range && onRangeDraft) {
      const candidate = candidates.find(item => `${item.asset_id}:${item.segment_id}` === input.range?.candidateKey);
      if (candidate) onRangeDraft(input, candidate.file_name);
    } else {
      setInsertDraft(input);
    }
  }
  function beginPlayheadEdit(operation: PlayheadOperation) {
    if (canStartInsert && !canStartInsert()) return;
    const seconds = getPlayhead?.();
    if (seconds == null) return;
    setInsertDraft({ target: { operation, seconds }, range: null, overwriteEnd: "" });
    onAddSegment?.(true);
  }

  const captionTrack = subtitleTracks.find(item => item.language === "zh-CN" && item.status === "valid")
    ?? subtitleTracks.find(item => item.status === "valid");
  const captions = captionTrack?.cues.filter(item => item.start_seconds < clip.timeline_end_seconds && item.end_seconds > clip.timeline_start_seconds) ?? [];
  const audioTimingDirty = start !== clip.source_start_seconds || linkedRate !== 1 || rate !== Number(((clip.source_end_seconds - clip.source_start_seconds) / (clip.timeline_end_seconds - clip.timeline_start_seconds)).toFixed(3));
  const framingChanged = mode !== (clip.fit_mode ?? "fill") || x !== (clip.crop_x ?? .5) || y !== (clip.crop_y ?? .5);
  const currentPlayhead = getPlayhead?.() ?? null;
  const trimChanged = start !== clip.source_start_seconds;
  const canTrim = !busy && !clip.locked && trimChanged && Number.isFinite(start) && start >= 0;
  function applyTrim() {
    if (canTrim) onPreview({ operation_type: "TrimClip", clip_id: clip.id, source_start_seconds: start });
  }
  function applyFrame(nextMode = mode, nextX = x, nextY = y) {
    const valid = Number.isFinite(nextX) && Number.isFinite(nextY) && nextX >= 0 && nextX <= 1 && nextY >= 0 && nextY <= 1;
    const changed = nextMode !== (clip.fit_mode ?? "fill") || nextX !== (clip.crop_x ?? .5) || nextY !== (clip.crop_y ?? .5);
    if (!busy && !clip.locked && valid && changed) onPreview({ operation_type: "ChangeCrop", clip_id: clip.id, fit_mode: nextMode, crop_x: nextX, crop_y: nextY });
  }
  function applyRate(value: number, linked = false) {
    if (!busy && !clip.locked && Number.isFinite(value) && value >= .25 && value <= 4 && (linked ? value !== 1 : value !== Number(((clip.source_end_seconds - clip.source_start_seconds) / (clip.timeline_end_seconds - clip.timeline_start_seconds)).toFixed(3)))) {
      onPreview(linked
        ? { operation_type: "ChangeLinkedSpeed", clip_id: clip.id, playback_rate: value }
        : { operation_type: "ChangeClipSpeed", clip_id: clip.id, playback_rate: value });
    }
  }
  const sourceLabel = `镜头 ${index + 1} 的原片`;
  const sourceStartMs = Math.round(clip.source_start_seconds * 1000);
  const sourceEndMs = Math.round(clip.source_end_seconds * 1000);
  const canLocateSource = !clip.person_render_id && Boolean(clip.asset_id)
    && Number.isSafeInteger(sourceStartMs) && Number.isSafeInteger(sourceEndMs)
    && sourceStartMs >= 0 && sourceEndMs > sourceStartMs;
  const sourceDetailsTrigger = `${clip.id}:source`;
  const sourceAudioTrigger = `${clip.id}:audio`;
  function openSourceRange(trigger: string) {
    if (!canLocateSource) return;
    page?.viewState.set(SOURCE_RANGE_OPENER, trigger);
    locateAssistantReference({
      kind: "material", label: sourceLabel, selection: { scope: "asset", asset_id: clip.asset_id },
      source_window: { start_ms: sourceStartMs, end_ms: sourceEndMs, preserve_audio: true },
    });
  }
  return <div className={ui.inspector} aria-label="已选镜头详情">
    <nav className={ui.inspectorTabs} aria-label="镜头详情视图"><button aria-pressed={tab === "properties"} onClick={() => setTab("properties")} type="button">属性</button><button aria-pressed={tab === "source"} onClick={() => setTab("source")} type="button">来源</button></nav>
    {tab === "source" ? <div className={ui.source} data-timeline-version={versionId ?? "uninitialized"}><ClipMedia key={clipMediaKey(clip, taskId)} clip={clip} taskId={taskId} preview bounded className={ui.inspectorImage} /><strong>{clip.person_render_id ? "当前人物口型" : sourceLabel}</strong><dl className={ui.properties}><div><dt>原片起点</dt><dd>{editorTime(clip.source_start_seconds)}</dd></div><div><dt>原片终点</dt><dd>{editorTime(clip.source_end_seconds)}</dd></div><div><dt>成片区间</dt><dd>{editorTime(clip.timeline_start_seconds)} – {editorTime(clip.timeline_end_seconds)}</dd></div>{getPlayhead ? <div><dt>当前播放头</dt><dd>{currentPlayhead === null ? "未定位" : editorTime(currentPlayhead)}</dd></div> : null}</dl>{clip.person_render_id ? <span>根据当前任务配音制作</span> : canLocateSource ? <button className={ui.button} type="button" data-source-range-trigger={sourceDetailsTrigger} onClick={() => openSourceRange(sourceDetailsTrigger)}>查看素材</button> : null}{sourceCutControl ? <button className={ui.button} type="button" disabled={busy} {...sourceCutControl}>截取并保存</button> : null}<h3>选片依据</h3><ul>{clip.match_reasons?.map(reason => <li key={reason}>{reason}</li>)}</ul><span>匹配程度 {clip.match_score.toFixed(2)}</span></div> : <>
      {layoutControls}
      <dl className={ui.properties}><div><dt>画面用途</dt><dd>{clip.person_render_id ? "人物口型" : clip.role === "a_roll" ? "人物主镜头" : "补充画面"}</dd></div><div><dt>成片位置</dt><dd>{editorTime(clip.timeline_start_seconds)} – {editorTime(clip.timeline_end_seconds)}</dd></div></dl>
      <section className={ui.propertySection}><h3>裁剪</h3><div className={ui.twoFields}><label>起点（秒）<input aria-label={`镜头 ${index + 1} 裁剪起点`} type="number" min={0} step={.1} value={Number.isFinite(start) ? start : ""} disabled={busy || clip.locked} onChange={event => { const value = event.target.value === "" ? Number.NaN : Number(event.target.value); onDraftChange(value !== clip.source_start_seconds || framingChanged); setStart(value); onDraftStateChange?.({ start: value, mode, x, y }); }} onKeyDown={event => { if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); applyTrim(); } }} /></label><label>终点（秒）<output>{Number.isFinite(start) ? (start + clip.source_end_seconds - clip.source_start_seconds).toFixed(1) : "—"}</output></label></div>
        {trimChanged ? <button className={ui.button} type="button" disabled={!canTrim} onClick={applyTrim}>应用裁剪</button> : null}
      </section>
      <details className={ui.advancedGroup}><summary>更多剪辑</summary><div className={ui.advancedContent}>
      {clip.role !== "a_roll" && !clip.person_render_id ? <section className={ui.propertySection}><h3>画面速度</h3><label className={ui.field}>倍速<input aria-label="画面倍速" type="number" min={.25} max={4} step={.25} value={Number.isFinite(rate) ? rate : ""} disabled={busy || clip.locked} onChange={event => { const value = event.target.value === "" ? Number.NaN : Number(event.target.value); setRate(value); onDraftChange(true); }} onBlur={() => applyRate(rate)} onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); applyRate(rate); } }} /></label><p>保持成片时长、声音和字幕；加速需要更多源素材。</p></section> : null}
      <section className={ui.propertySection}><h3>一起变速</h3><label className={ui.field}>倍速<input aria-label="关联倍速" type="number" min={.25} max={4} step={.25} value={Number.isFinite(linkedRate) ? linkedRate : ""} disabled={busy || clip.locked} onChange={event => { const value = event.target.value === "" ? Number.NaN : Number(event.target.value); setLinkedRate(value); onDraftChange(true); }} onBlur={() => applyRate(linkedRate, true)} onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); applyRate(linkedRate, true); } }} /></label><p>声音和字幕一起变速，改变成片时长；后续内容同步移动。</p></section>
      <section className={ui.propertySection}><h3>复制或删</h3><div className={ui.actions}><button className={ui.button} type="button" disabled={busy || clip.locked} onClick={() => onPreview({ operation_type: "DuplicateClip", clip_id: clip.id })}>复制镜头</button><button className={ui.button} type="button" disabled={busy || clip.locked || allClipIds.length < 2} onClick={() => onPreview({ operation_type: "DeleteClip", clip_id: clip.id })}>删除镜头…</button></div><p>同时处理这段时间内的声音和字幕，后续内容同步移动。</p></section>
      <section className={ui.propertySection}><h3>切开镜头</h3>
        <label className={ui.field}>切开位置<input aria-label="镜头分割位置" type="number" min={clip.timeline_start_seconds + .04}
          max={clip.timeline_end_seconds - .04} step={.04} value={splitPosition} disabled={busy || clip.locked || !splitDraftReady}
          onChange={event => updateSplitPosition(event.target.value)} /></label>
        <div className={ui.actions}>
          {getPlayhead ? <button className={ui.button} type="button" disabled={busy || clip.locked || !splitDraftReady || !hasOutput}
            onClick={() => { const time = getPlayhead(); if (time !== null) updateSplitPosition(String(Number(time.toFixed(3)))); }}>取播放点</button> : null}
          <button className={ui.button} type="button"
            disabled={busy || clip.locked || !splitDraftReady || !Number.isFinite(splitAt) || splitAt - clip.timeline_start_seconds < .04 || clip.timeline_end_seconds - splitAt < .04}
            onClick={() => onPreview({ operation_type: "SplitClip", clip_id: clip.id, split_time_seconds: splitAt })}>切开镜头</button>
        </div>
        <p>保留总时长、配音和字幕。</p>
      </section>
      </div></details>
      <section className={ui.propertySection}><h3>画面适配</h3><label className={ui.field}>显示方式<AppSelect aria-label="画面显示方式" value={mode} disabled={busy || clip.locked} onValueChange={newValue => { const nextMode = newValue as "fill" | "fit"; onDraftChange(start !== clip.source_start_seconds || nextMode !== (clip.fit_mode ?? "fill") || x !== (clip.crop_x ?? .5) || y !== (clip.crop_y ?? .5)); setMode(nextMode); onDraftStateChange?.({ start, mode: nextMode, x, y }); applyFrame(nextMode); }}><AppSelectOption value="fill">填满画面</AppSelectOption><AppSelectOption value="fit">完整显示</AppSelectOption></AppSelect></label>{mode === "fill" ? <details><summary>裁切位置</summary><div className={ui.cropFields}><label>水平位置 <span>{Math.round(x * 100)}%</span><input aria-label="裁切水平位置" type="range" min={0} max={1} step={.05} value={x} disabled={busy || clip.locked} onChange={event => { const nextX = Number(event.target.value); onDraftChange(start !== clip.source_start_seconds || mode !== (clip.fit_mode ?? "fill") || nextX !== (clip.crop_x ?? .5) || y !== (clip.crop_y ?? .5)); setX(nextX); onDraftStateChange?.({ start, mode, x: nextX, y }); }} onPointerUp={event => applyFrame(mode, Number(event.currentTarget.value), y)} onKeyUp={event => applyFrame(mode, Number(event.currentTarget.value), y)} /></label><label>垂直位置 <span>{Math.round(y * 100)}%</span><input aria-label="裁切垂直位置" type="range" min={0} max={1} step={.05} value={y} disabled={busy || clip.locked} onChange={event => { const nextY = Number(event.target.value); onDraftChange(start !== clip.source_start_seconds || mode !== (clip.fit_mode ?? "fill") || x !== (clip.crop_x ?? .5) || nextY !== (clip.crop_y ?? .5)); setY(nextY); onDraftStateChange?.({ start, mode, x, y: nextY }); }} onPointerUp={event => applyFrame(mode, x, Number(event.currentTarget.value))} onKeyUp={event => applyFrame(mode, x, Number(event.currentTarget.value))} /></label></div></details> : null}</section>
      <section className={ui.propertySection}><div className={ui.actionRow}><span>锁定镜头</span><button className={ui.iconButton} aria-label={clip.locked ? "解锁镜头" : "锁定镜头"} aria-pressed={clip.locked} disabled={busy} onClick={() => onPreview({ operation_type: "SetClipLock", clip_id: clip.id, locked: !clip.locked })} type="button">{clip.locked ? <Lock size={16} /> : <Unlock size={16} />}</button></div><div className={ui.actions}><button className={ui.button} aria-label="向前移动" disabled={busy || clip.locked || index === 0} onClick={() => onPreview({ operation_type: "ReorderClip", clip_id: clip.id, position: index - 1 })} type="button"><ArrowLeft size={14} />前移</button><button className={ui.button} aria-label="向后移动" disabled={busy || clip.locked || index === count - 1} onClick={() => onPreview({ operation_type: "ReorderClip", clip_id: clip.id, position: index + 1 })} type="button">后移<ArrowRight size={14} /></button><button className={ui.button} disabled={busy || clip.locked} onClick={onReplace} type="button"><Replace size={14} />换素材</button>{onAddSegment ? <button className={ui.button} disabled={busy} onClick={() => { if (canStartInsert && !canStartInsert()) return; setInsertDraft({ target: null, range: null, overwriteEnd: "" }); onAddSegment(); }} type="button"><Plus size={14} />添加片段</button> : null}</div>
      {onAddSegment && inserting && insertDraft ? candidates.length ? <InsertCandidateEditor
        draft={insertDraft} update={updateInsertDraft}
        candidates={candidates} clip={clip} duration={durationSeconds} busy={busy}
        onPreview={onPreview} onDraftChange={onDraftChange} />
        : <p role="status">没有可插入的已审核镜头，请补充素材。</p> : null}
      {onAddSegment ? <section className={ui.propertySection}><h3>播放头操作</h3><p>当前播放头 {currentPlayhead === null ? "未定位" : editorTime(currentPlayhead)}。选择操作后会锁定这个位置，保存后可以撤销。</p><div className={ui.actions}><button className={ui.button} type="button" disabled={busy || clip.locked || currentPlayhead === null} onClick={() => beginPlayheadEdit("insert")}>插入到播放头</button><button className={ui.button} type="button" disabled={busy || clip.locked || currentPlayhead === null} onClick={() => beginPlayheadEdit("overwrite")}>覆盖到播放头</button></div><p id="playhead-edit-capability-note">{currentPlayhead === null ? "请先在时间线中定位播放头。" : "覆盖时，请填写要替换到哪个时间点。"}</p></section> : null}
      {replacing ? candidates.length ? <label className={ui.field}>替换为已审核镜头<AppSelect aria-label="替换为已审核镜头" disabled={busy} value="" onValueChange={newValue => { const candidate = candidates.find(item => `${item.asset_id}:${item.segment_id}` === newValue); if (candidate) onPreview({ operation_type: "ReplaceClip", clip_id: clip.id, asset_id: candidate.asset_id, segment_id: candidate.segment_id, source_start_seconds: candidate.start_seconds }); }}><AppSelectOption value="" disabled>选择候选，应用到草稿</AppSelectOption>{candidates.map(item => <AppSelectOption key={`${item.asset_id}:${item.segment_id}`} value={`${item.asset_id}:${item.segment_id}`}>{item.file_name} · {item.description}</AppSelectOption>)}</AppSelect></label> : <p role="status">没有满足时长的其他可用镜头，请补充素材。</p> : null}
      {clip.needs_confirmation ? <button className={ui.button} disabled={busy} onClick={() => onPreview({ operation_type: "ConfirmClip", clip_id: clip.id })} type="button"><Check size={14} />确认镜头</button> : null}</section>
      {index>0 ? <details className={ui.propertySection}><summary>镜头过渡</summary>
        <label className={ui.field}>过渡秒数<input aria-label="叠化时长（秒）" type="number" min="0" max="2" step="0.1" value={Number.isFinite(transitionSeconds) ? transitionSeconds : ""} disabled={busy||clip.locked} onChange={event=>{onDraftChange(true);setTransitionSeconds(event.target.value === "" ? Number.NaN : Number(event.target.value));}} onBlur={() => { if (Number.isFinite(transitionSeconds) && transitionSeconds >= 0 && transitionSeconds <= 2 && !busy && !clip.locked && transitionSeconds !== (clip.transition_in_seconds ?? 0)) onPreview({operation_type:"SetClipTransition",clip_id:clip.id,transition_seconds:transitionSeconds}); }} onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); if (Number.isFinite(transitionSeconds) && transitionSeconds >= 0 && transitionSeconds <= 2 && !busy && !clip.locked && transitionSeconds !== (clip.transition_in_seconds ?? 0)) onPreview({operation_type:"SetClipTransition",clip_id:clip.id,transition_seconds:transitionSeconds}); } }} /></label>
        <p>0 为硬切；从切点开始混合两段画面，需要前镜头的结尾素材余量。声音与字幕不移动。</p>
      </details>:null}
      <GraphicOverlayEditor onMediaPreview={onTemplatePreview} versionId={versionId} onSelect={onSelectOverlay} taskId={taskId} items={graphicOverlays ?? []} duration={durationSeconds} busy={busy} onPreview={onPreview} onDraftChange={()=>onDraftChange(true)}/>
      {onVisualSave ? <VisualEffectsInspector portraitAvailable={portraitAvailable} clip={clip} allClipIds={allClipIds}
        versionId={versionId} busy={busy} onSave={onVisualSave} onDraftChange={() => onDraftChange(true)}
        onPreview={onVisualPreview ? ({clip_ids, effects}) => onVisualPreview({operation_type:"AdjustVisualEffects",clip_ids,effects}) : undefined} /> : null}
      {onAddOriginal && !clip.person_render_id ? <button className={ui.button} type="button" disabled={busy || clip.locked || audioTimingDirty} title={audioTimingDirty ? "请先确认裁切或变速修改" : undefined} onClick={onAddOriginal}>添加镜头原声</button> : null}
      <section className={ui.propertySection}><h3>这段声音</h3>{canLocateSource ? <button className={ui.button} type="button" data-source-range-trigger={sourceAudioTrigger} onClick={() => openSourceRange(sourceAudioTrigger)}>打开原片试听</button> : null}{captions.length ? <p>{captions.map(cue => cue.text).join(" ")}</p> : null}<ClipTimelineAudioPreview key={`${versionId}:${clip.id}`} taskId={taskId} versionId={versionId} start={clip.timeline_start_seconds} end={clip.timeline_end_seconds} busy={busy} /></section>
      <details className={ui.propertySection}><summary>人物口型</summary>{personRender ? <dl className={ui.properties}><div><dt>人物版本</dt><dd>{personRender.person_profile_id} · {personRender.person_version}</dd></div><div><dt>声音版本</dt><dd>{personRender.voice_profile_id} · {personRender.voice_version}</dd></div><div><dt>当前模型</dt><dd>{personRender.model_id}</dd></div></dl> : null}{!personRenderCapability.available ? <p aria-label="人物口型不可用原因">{personRenderCapability.message} {personRenderCapability.repair_action}</p> : null}<button className={ui.button} disabled={busy || clip.locked || !personRenderCapability.available} onClick={() => onPerson(clip.person_render_id ? "这里只重做口型，其他都不要动" : "这一段换成当前人物出镜")} type="button">{clip.person_render_id ? "重新对口型" : "换成当前人物出镜"}</button></details>
    </>}
  </div>;
}
