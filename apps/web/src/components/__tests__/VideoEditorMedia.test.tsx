import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef, type ComponentProps } from "react";
import { WorkspacePageContext, type WorkspacePageSlot } from "../workbench/context";
import { MediaVisibility } from "../ui/media-visibility";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CreationTaskMontageClip, CreationTaskWorkspace } from "@/lib/types";
import { ASSISTANT_LOCATE_REFERENCE_EVENT } from "@/lib/assistant-reference";
import { ClipThumbnail, VideoClipInspector, VideoClipQuickEditor, VideoEditingStage, createVideoClipDraft, hasPendingClipTrim } from "../VideoEditor";

vi.mock("../NarrationWaveformTrack", () => ({ NarrationWaveformTrack: () => <div>配音</div> }));

let createdVideos: HTMLVideoElement[];
const drawImage = vi.fn();
beforeEach(() => {
  createdVideos = [];
  drawImage.mockReset();
  const create = document.createElement.bind(document);
  vi.spyOn(document, "createElement").mockImplementation((tag, options) => {
    const element = create(tag, options);
    if (tag === "video") createdVideos.push(element as HTMLVideoElement);
    return element;
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({drawImage} as unknown as CanvasRenderingContext2D);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const thumbnailVideo = () => createdVideos.filter(video => !video.isConnected).at(-1)!;

const clip: CreationTaskMontageClip = {
  id: "clip-1", asset_id: "asset-1", source_reference: "workspace://synthetic.mp4",
  source_start_seconds: 2, source_end_seconds: 5, timeline_start_seconds: 0, timeline_end_seconds: 3,
  match_score: .9, role: "b_roll", locked: false, needs_confirmation: false,
} as CreationTaskMontageClip;

it("keeps an unapplied trim visible to a work-wide check after selecting another clip", () => {
  const other = { ...clip, id: "clip-2" };
  const saved = createVideoClipDraft(clip);
  const drafts = {
    "work-a:clip-1": { ...saved, start: 2.5 },
    "work-a:clip-2": createVideoClipDraft(other),
  };

  expect(hasPendingClipTrim("work-a", [other, clip], drafts)).toBe(true);
  expect(hasPendingClipTrim("work-a", [other, clip], {
    ...drafts, "work-a:clip-1": { ...saved, start: Number.NaN },
  })).toBe(true);
  expect(hasPendingClipTrim("work-b", [other, clip], drafts)).toBe(false);
  expect(hasPendingClipTrim("work-a", [other], drafts)).toBe(false);
  expect(hasPendingClipTrim("work-a", [other, clip], { ...drafts, "work-a:clip-1": saved })).toBe(false);
});

function mediaState(video: HTMLVideoElement, readyState: number, seeking = false) {
  Object.defineProperty(video, "readyState", { configurable: true, value: readyState });
  Object.defineProperty(video, "seeking", { configurable: true, value: seeking });
  if (!video.videoWidth) {
    Object.defineProperty(video, "videoWidth", {configurable: true, value: 1920});
    Object.defineProperty(video, "videoHeight", {configurable: true, value: 1080});
  }
}
function workspace(selected = clip, output: string | null = null, version = "timeline-1", ratio = "9:16"): CreationTaskWorkspace {
  return { task: { id: "task-1", current_timeline_version_id: version, narration_cache_key: null }, plan: { aspect_ratio: ratio },
    montage: { clips: [selected], cues: [], duration_seconds: 3, aspect_ratio: ratio, output_url: output, low_confidence_clip_count: 0 },
    subtitle_tracks: [] } as unknown as CreationTaskWorkspace;
}
function stage(data = workspace(), ref = createRef<HTMLVideoElement>(), titleReplay?: ComponentProps<typeof VideoEditingStage>["titleReplay"],
  replayRequest?: ComponentProps<typeof VideoEditingStage>["replayRequest"]) {
  return <VideoEditingStage taskId={data.task.id} versionId={data.task.current_timeline_version_id} narrationCacheKey={data.task.narration_cache_key} montage={data.montage!} planAspectRatio={data.plan.aspect_ratio} subtitleTracks={data.subtitle_tracks} selectedId={clip.id} onSelect={vi.fn()} onSelectSubtitle={vi.fn()} onPosition={vi.fn()} videoRef={ref} initialTime={0} renderAction={null} titleReplay={titleReplay} replayRequest={replayRequest} />;
}

it("uses the saved plan ratio when an older montage has no canvas ratio",()=>{
  const data=workspace();data.montage!.aspect_ratio=undefined;data.plan={aspect_ratio:"16:9"} as CreationTaskWorkspace["plan"];
  const view=render(stage(data));
  expect(view.container.querySelector('[data-editor-player]')).toHaveAttribute("data-editor-aspect-ratio","16:9");
});

describe("clip thumbnail media facts", () => {
  it("waits for a decoded frame at the actual source start rather than metadata alone", () => {
    const view = render(<ClipThumbnail clip={clip} taskId="task-1" />);
    const video = thumbnailVideo();
    expect(screen.getByText("读取缩略图…")).toBeInTheDocument();
    fireEvent.loadedMetadata(video);
    expect(video.currentTime).toBe(2);
    mediaState(video, 1);
    fireEvent.loadedData(video);
    expect(screen.getByText("读取缩略图…")).toBeInTheDocument();
    mediaState(video, 2, true);
    fireEvent.canPlay(video);
    expect(screen.getByText("读取缩略图…")).toBeInTheDocument();
    mediaState(video, 2);
    video.currentTime = 0;
    fireEvent.seeked(video);
    expect(screen.getByText("读取缩略图…")).toBeInTheDocument();
    video.currentTime = 2;
    fireEvent.seeked(video);
    expect(view.container.querySelector('[data-media-state="ready"]')).toBeInTheDocument();
    const canvas = view.container.querySelector("canvas")!;
    expect(canvas).toHaveAttribute("aria-hidden", "true");
    expect(canvas).toHaveAttribute("width", "256");
    expect(canvas).toHaveAttribute("height", "144");
    expect(drawImage).toHaveBeenCalledWith(video, 0, 0, 256, 144);
    expect(video).not.toHaveAttribute("src");
    expect(video.pause).toHaveBeenCalledOnce();
    expect(video.load).toHaveBeenCalledTimes(2); // Load source, then clear the native decoder.
    expect(view.container.querySelector("video")).toBeNull();
    expect(video).not.toHaveAttribute("autoplay");
  });

  it("shows an event-backed failure without guessing missing files, keys or permissions", () => {
    const view = render(<ClipThumbnail clip={clip} taskId="task-1" />);
    const video = thumbnailVideo();
    fireEvent.error(video);
    expect(view.container.querySelector('[data-media-state="error"]')).toBeInTheDocument();
    expect(screen.getByText("缩略图读取失败")).toBeInTheDocument();
    expect(screen.queryByText(/缺素材|丢失|权限|密钥|Key/)).not.toBeInTheDocument();
    expect(view.container.querySelector("button")).toBeNull();
    expect(video).not.toHaveAttribute("src");
  });

  it.each([[404, "missing", "找不到源素材"], [503, "error", "缩略图读取失败"]])(
    "uses media HTTP %s to distinguish missing source from an unsuccessful read", async (status, state, label) => {
      const read = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status }));
      const view = render(<ClipThumbnail clip={clip} taskId="task-1" />);
      await act(async () => { fireEvent.error(thumbnailVideo()); });
      expect(read).toHaveBeenCalledWith("/api/production/materials/asset-1/media",
        expect.objectContaining({ headers: expect.objectContaining({ Range: "bytes=0-0" }) }));
      expect(view.container.querySelector(`[data-media-state="${state}"]`)).toHaveTextContent(label);
    },
  );

  it.each(["start", "end", "reference", "asset", "person", "task"])("resets on %s identity changes and ignores old media events", change => {
    const view = render(<ClipThumbnail clip={clip} taskId="task-1" />);
    const oldVideo = thumbnailVideo();
    const oldFrameCallback = oldVideo.onseeked!;
    fireEvent.error(oldVideo);
    const updated = { ...clip, ...(change === "start" ? { source_start_seconds: 3 } : change === "end" ? { source_end_seconds: 6 } : change === "reference" ? { source_reference: "workspace://updated.mp4" } : change === "asset" ? { asset_id: "asset-2" } : change === "person" ? { person_render_id: "person-render-2" } : {}) };
    view.rerender(<ClipThumbnail clip={updated} taskId={change === "task" ? "task-2" : "task-1"} />);
    const video = thumbnailVideo();
    expect(video).not.toBe(oldVideo);
    expect(screen.getByText("读取缩略图…")).toBeInTheDocument();
    fireEvent.error(oldVideo);
    fireEvent.loadedMetadata(oldVideo);
    oldFrameCallback.call(oldVideo, new Event("seeked"));
    expect(drawImage).not.toHaveBeenCalled();
    expect(screen.queryByText("缩略图读取失败")).not.toBeInTheDocument();
    fireEvent.loadedMetadata(video);
    expect(video.currentTime).toBe(updated.source_start_seconds);
    if (change === "person") expect(video.getAttribute("src")).toContain("person-renders/person-render-2/media");
    mediaState(video, 2);
    fireEvent.seeked(video);
    expect(view.container.querySelector('[data-media-state="ready"]')).toBeInTheDocument();
    expect(video).not.toHaveAttribute("src");
  });

  it("reads a 21-shot storyboard with one active decoder and keeps only bounded static frames", async () => {
    const clips = Array.from({length: 21}, (_, index) => ({...clip, id: `shot-${index}`, source_start_seconds: index,
      source_end_seconds: index + 1}));
    const view = render(<>{clips.map(item => <ClipThumbnail key={item.id} clip={item} taskId="task-1"/>)}</>);
    expect(createdVideos).toHaveLength(1);
    expect(view.container.querySelectorAll("video")).toHaveLength(0);
    for (let index = 0; index < clips.length; index += 1) {
      const active = createdVideos.filter(video => video.hasAttribute("src"));
      expect(active).toHaveLength(1);
      const video = active[0];
      expect(createdVideos).toHaveLength(index + 1);
      fireEvent.loadedMetadata(video);
      expect(video.currentTime).toBe(index);
      mediaState(video, 2);
      fireEvent.seeked(video);
      expect(video).not.toHaveAttribute("src");
      await act(async () => { await Promise.resolve(); });
    }
    expect(createdVideos.filter(video => video.hasAttribute("src"))).toHaveLength(0);
    expect(view.container.querySelectorAll('[data-media-state="ready"]')).toHaveLength(21);
    expect(drawImage).toHaveBeenCalledTimes(21);
    expect([...view.container.querySelectorAll("canvas")].every(canvas => Math.max(canvas.width, canvas.height) <= 256)).toBe(true);
  });

  it("releases the loading decoder and cancels queued reads when the storyboard unmounts", async () => {
    const view = render(<>{[1, 2, 3].map(index => <ClipThumbnail key={index} clip={{...clip, id: `shot-${index}`}} taskId="task-1"/>)}</>);
    const video = thumbnailVideo();
    expect(createdVideos).toHaveLength(1);
    view.unmount();
    await act(async () => { await Promise.resolve(); });
    expect(video).not.toHaveAttribute("src");
    expect(video.pause).toHaveBeenCalledOnce();
    expect(video.load).toHaveBeenCalledTimes(2);
    expect(createdVideos).toHaveLength(1);
    fireEvent.loadedData(video);
    expect(drawImage).not.toHaveBeenCalled();
  });

  it.each(["missing_canvas_context", "frame_capture_failed"])("releases an actual %s boundary failure and starts the next read without live-video fallback", async failure => {
    const view = render(<><ClipThumbnail clip={clip} taskId="task-1"/>
      <ClipThumbnail clip={{...clip, id: "next-shot"}} taskId="task-1"/></>);
    if (failure === "missing_canvas_context") vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValueOnce(null);
    else drawImage.mockImplementationOnce(() => { throw new Error("frame capture unavailable"); });
    const first = thumbnailVideo();
    fireEvent.loadedMetadata(first);
    mediaState(first, 2);
    fireEvent.seeked(first);
    expect(screen.getByText("缩略图读取失败")).toBeInTheDocument();
    expect(first).not.toHaveAttribute("src");
    await act(async () => { await Promise.resolve(); });
    expect(createdVideos).toHaveLength(2);
    expect(thumbnailVideo()).toHaveAttribute("src");
    expect(view.container.querySelector("video")).toBeNull();
  });

  it("only calls the reference missing when neither material nor person render is referenced", () => {
    const view = render(<ClipThumbnail clip={{ ...clip, asset_id: "" }} taskId="task-1" />);
    expect(screen.getByText("未关联媒体")).toBeInTheDocument();
    expect(view.container.querySelector("video")).toBeNull();
  });
});

describe("source and output playback identity", () => {
  it("labels the source, responds to actual errors and retries without a nested storyboard button", () => {
    const view = render(stage());
    const video = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    expect(screen.getByText("源素材 · 原始画面，非成片")).toBeInTheDocument();
    expect(screen.getByText("当前剪辑尚未合成")).toBeInTheDocument();
    fireEvent.error(video);
    expect(screen.getByRole("alert")).toHaveTextContent("原片暂时无法读取");
    fireEvent.click(screen.getByRole("button", { name: "重新读取原片" }));
    const retried = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    expect(retried).not.toBe(video);
    fireEvent.error(video);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.loadedMetadata(retried);
    mediaState(retried, 2);
    fireEvent.seeked(retried);
    expect(screen.queryByText("正在读取原片…")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name:"展开镜头列表"}));
    expect(screen.getByRole("button", { name: "选择镜头 1" })).toHaveAccessibleDescription("读取缩略图…");
    expect(view.container.querySelector("button button")).toBeNull();
    expect(view.container.querySelector('[data-editor-player]')).toHaveAttribute("data-editor-aspect-ratio", "9:16");
    expect(screen.getByRole("button", {name: /^定位镜头 1/}).closest("[data-video-track]")).toHaveAttribute("data-video-track", "v1");
    expect(view.container.querySelector('[data-video-track="v2"]')).toBeInTheDocument();
    expect(screen.getByText("配音")).toBeInTheDocument();
    expect(screen.getByText("字幕")).toBeInTheDocument();
  });

  it("moves the actual composition playhead using the monitor controls", () => {
    render(stage(workspace(clip, "/output.mp4")));
    const video = screen.getByLabelText("剪辑成片预览") as HTMLVideoElement;
    const ruler = screen.getByRole("slider", { name: "时间线播放位置" });
    expect(screen.getByText("合成预览")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "跳到结尾" }));
    expect(video.currentTime).toBe(3);
    expect(ruler).toHaveAttribute("aria-valuetext", "00:03.0");
    fireEvent.click(screen.getByRole("button", { name: "跳到开头" }));
    expect(video.currentTime).toBe(0);
    expect(ruler).toHaveAttribute("aria-valuetext", "00:00.0");
  });

  it("reports fullscreen state and restores focus to the composition fullscreen control", () => {
    const fullscreenProperty = Object.getOwnPropertyDescriptor(document, "fullscreenElement");
    const exitFullscreenProperty = Object.getOwnPropertyDescriptor(document, "exitFullscreen");
    let fullscreen: Element | null = null;
    Object.defineProperty(document, "fullscreenElement", { configurable: true, get: () => fullscreen });
    try {
      const requestFullscreen = vi.fn().mockResolvedValue(undefined);
      const exitFullscreen = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(document, "exitFullscreen", { configurable: true, value: exitFullscreen });
      const view = render(stage(workspace(clip, "/output.mp4")));
      const video = screen.getByLabelText("剪辑成片预览") as HTMLVideoElement & { requestFullscreen?: () => Promise<void> };
      video.requestFullscreen = requestFullscreen;
      const enter = screen.getByRole("button", { name: "全屏预览" });
      expect(enter).toHaveAttribute("aria-pressed", "false");
      act(() => enter.focus());
      fireEvent.click(enter);
      expect(requestFullscreen).toHaveBeenCalledOnce();
      fullscreen = video;
      fireEvent(document, new Event("fullscreenchange"));
      const exit = screen.getByRole("button", { name: "退出全屏预览" });
      expect(exit).toHaveAttribute("aria-pressed", "true");
      fireEvent.click(exit);
      expect(exitFullscreen).toHaveBeenCalledOnce();
      act(() => exit.blur());
      expect(document.body).toHaveFocus();
      fullscreen = null;
      fireEvent(document, new Event("fullscreenchange"));
      expect(screen.getByRole("button", { name: "全屏预览" })).toHaveFocus();

      fullscreen = video;
      fireEvent(document, new Event("fullscreenchange"));
      const otherControl = screen.getByRole("button", { name: "跳到开头" });
      act(() => otherControl.focus());
      fullscreen = null;
      fireEvent(document, new Event("fullscreenchange"));
      expect(otherControl).toHaveFocus();
      view.unmount();
    } finally {
      if (fullscreenProperty) Object.defineProperty(document, "fullscreenElement", fullscreenProperty);
      else Reflect.deleteProperty(document, "fullscreenElement");
      if (exitFullscreenProperty) Object.defineProperty(document, "exitFullscreen", exitFullscreenProperty);
      else Reflect.deleteProperty(document, "exitFullscreen");
      vi.unstubAllGlobals();
    }
  });

  it("keeps user-started playback across a playable swap and only keeps position across a draft", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const view = render(stage(workspace(clip, "/output.mp4")));
    const player = () => screen.getByLabelText("剪辑成片预览") as HTMLVideoElement;
    fireEvent.click(screen.getByRole("button", { name: "播放成片" }));
    fireEvent.play(player());
    player().currentTime = 1.7;
    fireEvent.timeUpdate(player());

    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-2")));
    fireEvent.loadedMetadata(player());
    expect(player().currentTime).toBe(1.7);
    expect(play).toHaveBeenCalledTimes(2);

    view.rerender(stage(workspace(clip, null, "timeline-3")));
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuetext", "00:01.7");
    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-4")));
    fireEvent.loadedMetadata(player());
    expect(player().currentTime).toBe(1.7);
    expect(play).toHaveBeenCalledTimes(2);
  });

  it("keeps a manual drag and focus when a new playable version arrives during playback", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const ref = createRef<HTMLVideoElement>();
    const view = render(stage(workspace(clip, "/output.mp4"), ref));
    const ruler = screen.getByRole("slider", { name: "时间线播放位置" });
    vi.spyOn(ruler, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 300, 24));
    ruler.setPointerCapture = vi.fn();
    const move = (type: string, clientX: number) =>
      fireEvent(ruler, new MouseEvent(type, { bubbles: true, clientX }));

    fireEvent.click(screen.getByRole("button", { name: "播放成片" }));
    fireEvent.play(ref.current!);
    act(() => ruler.focus());
    move("pointerdown", 150);
    move("pointermove", 200);
    ref.current!.currentTime = 2.15;
    fireEvent.timeUpdate(ref.current!);
    expect(ruler).toHaveAttribute("aria-valuenow", "2");

    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-2"), ref));
    move("pointermove", 240);
    fireEvent.pointerUp(ruler);
    fireEvent.loadedMetadata(ref.current!);
    fireEvent.canPlay(ref.current!);

    expect(ruler).toHaveFocus();
    expect(ruler).toHaveAttribute("aria-valuetext", "00:02.4");
    expect(ref.current!.currentTime).toBeCloseTo(2.4);
    expect(play).toHaveBeenCalledOnce();
  });

  it("releases a removed preview slider so the playhead follows the next manual playback", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const ref = createRef<HTMLVideoElement>();
    const view = render(stage(workspace(clip, "/output.mp4"), ref));
    const slider = screen.getByRole("slider", { name: "成片播放位置" });
    fireEvent.pointerDown(slider);
    fireEvent.change(slider, { target: { value: 1.2 } });

    view.rerender(stage(workspace(clip, null, "timeline-2"), ref));
    expect(slider).not.toBeInTheDocument();
    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-3"), ref));
    const player = ref.current!;
    fireEvent.loadedMetadata(player);
    expect(player.currentTime).toBe(1.2);
    expect(play).not.toHaveBeenCalled();

    fireEvent.canPlay(player);
    fireEvent.click(screen.getByRole("button", { name: "播放成片" }));
    fireEvent.play(player);
    player.currentTime = 1.8;
    fireEvent.timeUpdate(player);

    expect(play).toHaveBeenCalledOnce();
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuetext", "00:01.8");
    expect(screen.getByRole("slider", { name: "成片播放位置" })).toHaveValue("1.8");
  });

  it("preserves a timeline ruler drag through a draft with no preview slider", () => {
    const ref = createRef<HTMLVideoElement>();
    const view = render(stage(workspace(clip, "/output.mp4"), ref));
    const ruler = screen.getByRole("slider", { name: "时间线播放位置" });
    vi.spyOn(ruler, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 300, 24));
    ruler.setPointerCapture = vi.fn();
    const move = (type: string, clientX: number) =>
      fireEvent(ruler, new MouseEvent(type, { bubbles: true, clientX }));

    act(() => ruler.focus());
    move("pointerdown", 150);
    view.rerender(stage(workspace(clip, null, "timeline-2"), ref));
    move("pointermove", 200);
    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-3"), ref));
    const player = ref.current!;
    fireEvent.loadedMetadata(player);
    expect(player.currentTime).toBe(2);
    player.currentTime = 2.15;
    fireEvent.timeUpdate(player);
    expect(ruler).toHaveAttribute("aria-valuenow", "2");

    move("pointermove", 240);
    fireEvent.pointerUp(ruler);
    expect(ruler).toHaveFocus();
    expect(player.currentTime).toBeCloseTo(2.4);
    expect(ruler).toHaveAttribute("aria-valuetext", "00:02.4");
  });

  it("replays a saved title range only on request and from the current ready version", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const ref = createRef<HTMLVideoElement>();
    const range = { startSeconds: .5, endSeconds: 2.7, mediaReady: false };
    const name = "回放刚才的修改";
    const { rerender } = render(stage(workspace(clip, "/output.mp4", "timeline-3"), ref));
    ref.current!.currentTime = 2.3;
    fireEvent.timeUpdate(ref.current!);

    rerender(stage(workspace(clip, null, "timeline-4"), ref, range));
    expect(screen.getByText("本次标题修改已保存，当前版本待合成。")).toBeVisible();
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuetext", "00:02.3");

    rerender(stage(workspace(clip, "/output.mp4", "timeline-4"), ref, { ...range, mediaReady: true }));
    const player = ref.current!;
    fireEvent.loadedMetadata(player);
    expect(player.currentTime).toBe(2.3);
    expect(player).toHaveAttribute("src", expect.stringContaining("expected_version_id=timeline-4"));
    expect(screen.getByRole("button", { name })).toBeDisabled();
    fireEvent.canPlay(player);
    expect(play).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name }));
    expect(player.currentTime).toBe(.5);
    expect(player.muted).toBe(false);
    expect(play).toHaveBeenCalledTimes(1);
    fireEvent.play(player);
    const pauses = vi.mocked(player.pause).mock.calls.length;
    player.currentTime = 2.8;
    fireEvent.timeUpdate(player);
    expect(player.currentTime).toBe(2.7);
    expect(player.pause).toHaveBeenCalledTimes(pauses + 1);

    fireEvent.click(screen.getByRole("button", { name }));
    fireEvent.play(player);
    rerender(stage(workspace(clip, "/output.mp4", "timeline-5"), ref));
    fireEvent.loadedMetadata(ref.current!);
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(play).toHaveBeenCalledTimes(2);
  });

  it("stops bounded replay between media updates and cancels the frame check on a version change", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    let checkEnd: FrameRequestCallback | undefined;
    const request = vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
      checkEnd = callback;
      return 41;
    });
    const cancel = vi.spyOn(window, "cancelAnimationFrame");
    const ref = createRef<HTMLVideoElement>();
    const range = { startSeconds: .5, endSeconds: 2.7, mediaReady: true };
    const view = render(stage(workspace(clip, "/output.mp4"), ref, range));
    const player = ref.current!;
    fireEvent.canPlay(player);
    fireEvent.click(screen.getByRole("button", { name: "回放刚才的修改" }));
    fireEvent.play(player);

    expect(request).toHaveBeenCalledOnce();
    const pauses = vi.mocked(player.pause).mock.calls.length;
    player.currentTime = 2.65;
    act(() => checkEnd!(0));
    expect(player.pause).toHaveBeenCalledTimes(pauses);
    expect(request).toHaveBeenCalledTimes(2);
    player.currentTime = 2.71;
    act(() => checkEnd!(16));
    expect(player.currentTime).toBe(2.7);
    expect(player.pause).toHaveBeenCalledTimes(pauses + 1);
    expect(request).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole("button", { name: "回放刚才的修改" }));
    fireEvent.play(player);
    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-2"), ref));
    expect(cancel).toHaveBeenCalledWith(41);
    fireEvent.loadedMetadata(ref.current!);
    expect(play).toHaveBeenCalledTimes(2);
  });

  it("ends replay when comparison hides the kept-mounted editor and restores only its position", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    let checkEnd: FrameRequestCallback | undefined;
    const request = vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
      checkEnd = callback;
      return 47;
    });
    const cancel = vi.spyOn(window, "cancelAnimationFrame");
    const ref = createRef<HTMLVideoElement>();
    const data = workspace(clip, "/output.mp4");
    const range = { startSeconds: .5, endSeconds: 2.7, mediaReady: true };
    const viewFor = (visible: boolean) => <MediaVisibility visible={visible}>{stage(data, ref, range)}</MediaVisibility>;
    const view = render(viewFor(true));
    const player = ref.current!;
    fireEvent.canPlay(player);
    fireEvent.click(screen.getByRole("button", { name: "回放刚才的修改" }));
    fireEvent.play(player);
    player.currentTime = 1.2;
    fireEvent.timeUpdate(player);

    view.rerender(viewFor(false));
    expect(ref.current).toBe(player);
    expect(player).not.toHaveAttribute("src");
    fireEvent.pause(player);
    expect(cancel).toHaveBeenCalledWith(47);
    act(() => checkEnd!(16));
    expect(request).toHaveBeenCalledOnce();

    view.rerender(viewFor(true));
    fireEvent.loadedMetadata(player);
    fireEvent.canPlay(player);
    expect(player.currentTime).toBe(1.2);
    expect(play).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "回放刚才的修改" })).toBeEnabled();
  });

  it("consumes a replay input once and keeps manual replay when the browser requires a click", async () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play")
      .mockRejectedValueOnce(new DOMException("User activation required", "NotAllowedError")).mockResolvedValue();
    const data = workspace(clip, "/output.mp4", "timeline-4");
    const ref = createRef<HTMLVideoElement>();
    const range = { startSeconds: .5, endSeconds: 2.7, mediaReady: true };
    const request = { turnId: "replay-turn", versionId: "timeline-4", isCurrent: () => true };
    const view = render(stage(data, ref, range));
    const player = ref.current!;
    fireEvent.canPlay(player);
    player.currentTime = 2.3;
    fireEvent.timeUpdate(player);
    view.rerender(stage(data, ref, range, request));
    expect(await screen.findByText("浏览器需要你点击回放按钮。")).toBeVisible();
    expect(player.currentTime).toBe(2.3);

    view.rerender(stage(data, ref, range, { ...request }));
    expect(play).toHaveBeenCalledOnce();
    view.rerender(stage(data, ref, range, { ...request, turnId: "stale", versionId: "timeline-3" }));
    view.rerender(stage(data, ref, range, request));
    expect(play).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "回放刚才的修改" }));
    expect(player.currentTime).toBe(.5);
    expect(play).toHaveBeenCalledTimes(2);
  });

  it("repositions the same source after a trim and separates person render identity", () => {
    const view = render(stage());
    const oldVideo = screen.getByLabelText("源素材预览");
    fireEvent.error(oldVideo);
    view.rerender(stage(workspace({ ...clip, source_start_seconds: 3 })));
    const updated = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    expect(updated).not.toBe(oldVideo);
    fireEvent.loadedMetadata(updated);
    expect(updated.currentTime).toBe(3);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.error(oldVideo);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    view.rerender(stage(workspace({ ...clip, person_render_id: "person-1" })));
    expect(screen.getByLabelText("人物口型预览").getAttribute("src")).toContain("person-renders/person-1/media");
    expect(screen.getByText("人物口型 · 非成片")).toBeInTheDocument();
  });

  it("clears output errors on version replacement, ignores old errors and retries the same output", () => {
    const view = render(stage(workspace(clip, "/output.mp4")));
    const oldVideo = screen.getByLabelText("剪辑成片预览");
    fireEvent.error(oldVideo);
    expect(screen.getByRole("alert")).toHaveTextContent("成片暂时无法播放");
    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-2", "1:1")));
    const newVideo = screen.getByLabelText("剪辑成片预览") as HTMLVideoElement;
    expect(newVideo).not.toBe(oldVideo);
    expect(newVideo.getAttribute("src")).toContain("expected_version_id=timeline-2");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.error(oldVideo);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.loadedMetadata(newVideo);
    expect(screen.getByText("正在读取成片…")).toBeInTheDocument();
    mediaState(newVideo, 2);
    fireEvent.loadedData(newVideo);
    expect(screen.queryByText("正在读取成片…")).not.toBeInTheDocument();
    fireEvent.error(newVideo);
    fireEvent.click(screen.getByRole("button", { name: "重新读取成片" }));
    expect(screen.getByLabelText("剪辑成片预览")).not.toBe(newVideo);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(view.container.querySelector('[data-editor-player]')).toHaveAttribute("data-editor-aspect-ratio", "1:1");
    view.rerender(stage(workspace()));
    expect(screen.queryByText("成片暂时无法播放")).not.toBeInTheDocument();
    expect(screen.getByLabelText("源素材预览")).toBeInTheDocument();
  });

  it("does not carry an old rejected play promise into a new output version", async () => {
    const ref = createRef<HTMLVideoElement>();
    const view = render(stage(workspace(clip, "/output.mp4"), ref));
    let reject!: (error: Error) => void;
    vi.spyOn(ref.current!, "play").mockReturnValue(new Promise((_resolve, fail) => { reject = fail; }));
    fireEvent.click(screen.getByRole("button", { name: "播放成片" }));
    view.rerender(stage(workspace(clip, "/output.mp4", "timeline-2"), ref));
    await act(async () => reject(new Error("controlled media rejection")));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("正在读取成片…")).toBeInTheDocument();
  });
});

describe("complete source in clip details and replacement", () => {
  function inspector(selected = clip, onPreview = vi.fn()) {
    const data = workspace(selected, null, "timeline-1", "9:16");
    data.person_renders = [];
    data.person_render_capability = { available: false } as CreationTaskWorkspace["person_render_capability"];
    return <VideoClipInspector clip={selected} index={0} count={1} taskId={data.task.id} versionId={data.task.current_timeline_version_id} subtitleTracks={data.subtitle_tracks} personRender={data.person_renders.find(item => item.id === selected.person_render_id)} personRenderCapability={data.person_render_capability} portraitAvailable={data.portrait_available} graphicOverlays={data.montage!.graphic_overlays} durationSeconds={data.montage!.duration_seconds} allClipIds={data.montage!.clips.map(item => item.id)} hasOutput={Boolean(data.montage!.output_url)} busy={false}
      onPreview={onPreview} onDraftChange={vi.fn()} onReplace={vi.fn()} candidates={[]} replacing onPerson={vi.fn()} />;
  }
  function dimensions(video: HTMLVideoElement, width: number, height: number) {
    Object.defineProperty(video, "videoWidth", { configurable: true, value: width });
    Object.defineProperty(video, "videoHeight", { configurable: true, value: height });
    fireEvent.loadedMetadata(video);
  }
  function openSource() {
    const source = screen.getByRole("button", { name: "来源" });
    fireEvent.click(source);
    expect(source).toHaveAttribute("aria-pressed", "true");
    return screen.getByLabelText<HTMLVideoElement>("镜头源素材预览");
  }

  it("opens each selected clip's original range for playback or source lookup without editing", () => {
    const onPreview = vi.fn();
    const located = vi.fn();
    window.addEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, located);
    try {
      const view = render(inspector(clip, onPreview));
      fireEvent.click(screen.getByRole("button", { name: "打开原片试听" }));
      openSource();
      fireEvent.click(screen.getByRole("button", { name: "查看素材" }));
      expect(screen.getByLabelText("已选镜头详情")).not.toHaveTextContent("timeline-1");
      view.rerender(inspector({ ...clip, id: "clip-2", source_start_seconds: 6.5, source_end_seconds: 9 }, onPreview));
      fireEvent.click(screen.getByRole("button", { name: "查看素材" }));
      expect(located.mock.calls.map(([event]) => event.detail)).toEqual([
        { kind: "material", label: "镜头 1 的原片", selection: { scope: "asset", asset_id: clip.asset_id },
          source_window: { start_ms: 2000, end_ms: 5000, preserve_audio: true } },
        { kind: "material", label: "镜头 1 的原片", selection: { scope: "asset", asset_id: clip.asset_id },
          source_window: { start_ms: 2000, end_ms: 5000, preserve_audio: true } },
        { kind: "material", label: "镜头 1 的原片", selection: { scope: "asset", asset_id: clip.asset_id },
          source_window: { start_ms: 6500, end_ms: 9000, preserve_audio: true } },
      ]);
      expect(onPreview).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, located);
    }
  });

  it("isolates same-source clip positions and resumes each preview role on its decoded seek target", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype,"play").mockResolvedValue();
    const first = { ...clip, id:"clip-first", source_start_seconds:22.422, source_end_seconds:28.422 };
    const second = { ...clip, id:"clip-second", source_start_seconds:12, source_end_seconds:18 };
    const slot: WorkspacePageSlot = { id:"/tasks/task-1", href:"/tasks/task-1", active:true, updateShell:vi.fn(), viewState:new Map() };
    const videoRef = createRef<HTMLVideoElement>();
    const content = (selected: CreationTaskMontageClip, active=true) => {
      const data = workspace(selected, null);
      data.montage!.clips = [first, second];
      return <WorkspacePageContext.Provider value={{...slot,active}}>
        <VideoEditingStage taskId={data.task.id} versionId={data.task.current_timeline_version_id} narrationCacheKey={data.task.narration_cache_key}
          montage={data.montage!} planAspectRatio={data.plan.aspect_ratio} subtitleTracks={data.subtitle_tracks} selectedId={selected.id}
          onSelect={vi.fn()} onSelectSubtitle={vi.fn()} onPosition={vi.fn()} videoRef={videoRef} initialTime={0} busy={false} renderAction={null}/>
        {inspector(selected)}
      </WorkspacePageContext.Provider>;
    };
    const preview = (label:string) => screen.getByLabelText(label) as HTMLVideoElement;
    const decodedSeek = (video:HTMLVideoElement) => {
      mediaState(video,2,true); fireEvent.seeking(video);
      mediaState(video,2,false); fireEvent.seeked(video);
    };
    const view = render(content(first));
    const firstMain = preview("源素材预览"), firstDetails = openSource();
    for (const video of [firstMain,firstDetails]) { dimensions(video,1920,1080); decodedSeek(video); }
    firstMain.currentTime=23.422; fireEvent.timeUpdate(firstMain);
    firstDetails.currentTime=24.422; fireEvent.timeUpdate(firstDetails);
    const src = firstMain.getAttribute("src");
    expect(src).toBe("/api/production/materials/asset-1/media");

    view.rerender(content(second));
    const secondMain = preview("源素材预览"), secondDetails = preview("镜头源素材预览");
    expect(secondMain).not.toBe(firstMain); expect(secondDetails).not.toBe(firstDetails);
    for (const video of [secondMain,secondDetails]) {
      expect(video).toHaveAttribute("src",src); dimensions(video,1920,1080);
      expect(video.currentTime).toBe(12); decodedSeek(video);
    }
    expect(screen.queryAllByText("正在读取原片…")).toHaveLength(0);
    expect(secondMain).not.toHaveAttribute("positionkey");
    secondMain.currentTime=13; fireEvent.timeUpdate(secondMain);
    secondDetails.currentTime=14; fireEvent.timeUpdate(secondDetails);

    view.rerender(content(first));
    const resumedMain = preview("源素材预览"), resumedDetails = preview("镜头源素材预览");
    dimensions(resumedMain,1920,1080); dimensions(resumedDetails,1920,1080);
    expect(resumedMain.currentTime).toBe(23.422); expect(resumedDetails.currentTime).toBe(24.422);
    decodedSeek(resumedMain); decodedSeek(resumedDetails);
    expect(screen.queryAllByText("正在读取原片…")).toHaveLength(0);

    view.rerender(content(first,false));
    expect(resumedDetails).not.toHaveAttribute("src");
    view.rerender(content(first));
    const visibleMain = preview("源素材预览"), visibleDetails = preview("镜头源素材预览");
    dimensions(visibleMain,1920,1080); dimensions(visibleDetails,1920,1080);
    expect(visibleMain.currentTime).toBe(23.422); expect(visibleDetails.currentTime).toBe(24.422);
    decodedSeek(visibleMain); decodedSeek(visibleDetails);
    expect(screen.queryAllByText("正在读取原片…")).toHaveLength(0);
    expect(play).not.toHaveBeenCalled();
    play.mockRestore();
  });

  it("shows the real source span after linked speed and retains it for a trim draft", () => {
    const sped = { ...clip, source_start_seconds: 0, source_end_seconds: 6, timeline_start_seconds: 1, timeline_end_seconds: 4 };
    const view = render(inspector(sped));
    expect(screen.getByText("终点（秒）").querySelector("output")).toHaveTextContent("6.0");
    fireEvent.change(screen.getByLabelText("镜头 1 裁剪起点"), { target: { value: "1" } });
    expect(screen.getByText("终点（秒）").querySelector("output")).toHaveTextContent("7.0");
    view.unmount();
    const props = { clip: sped, index: 0, busy: false, draft: { start: 0, mode: "fill" as const, x: .5, y: .5 }, onDraftStateChange: vi.fn(), onDraftChange: vi.fn(), onPreview: vi.fn(), onOpenDetails: vi.fn() };
    const quick = render(<VideoClipQuickEditor {...props} />);
    expect(screen.getByText("源区间").parentElement).toHaveTextContent("00:00.0–00:06.0");
    quick.rerender(<VideoClipQuickEditor {...props} draft={{ ...props.draft, start: 1 }} />);
    expect(screen.getByText("源区间").parentElement).toHaveTextContent("00:01.0–00:07.0");
  });

  it.each([[1920, 1080], [1080, 1920], [1080, 1080]])("uses the actual %sx%s source independently of the output canvas and crop settings", (width, height) => {
    const onPreview = vi.fn();
    const selected = { ...clip, fit_mode: "fill" as const, crop_x: .1, crop_y: .9 };
    render(inspector(selected, onPreview));
    expect(screen.getByRole("button", { name: "换素材" })).toBeEnabled();
    expect(screen.getByText("没有满足时长的其他可用镜头，请补充素材。")).toBeInTheDocument();
    expect(screen.queryByLabelText("镜头源素材预览")).not.toBeInTheDocument();
    const video = openSource();
    expect(video).toHaveAttribute("src", "/api/production/materials/asset-1/media");
    expect(video.style.aspectRatio).toBe("");
    dimensions(video, width, height);
    expect(video.style.aspectRatio).toBe(`${width} / ${height}`);
    expect(video.currentTime).toBe(selected.source_start_seconds);
    expect(video).toHaveAttribute("controls");
    mediaState(video, 2);
    fireEvent.seeked(video);
    expect(screen.queryByText("正在读取原片…")).not.toBeInTheDocument();
    expect(screen.getByText("源素材 · 原始画面，非成片")).toBeInTheDocument();
    const located = vi.fn();
    const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Unexpected request from source locator"));
    window.addEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, located);
    try {
      fireEvent.click(screen.getByRole("button", { name: "查看素材" }));
    } finally {
      window.removeEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, located);
    }
    expect(located).toHaveBeenCalledTimes(1);
    expect(located.mock.calls[0][0].detail).toEqual({
      kind: "material",
      label: "镜头 1 的原片",
      selection: { scope: "asset", asset_id: selected.asset_id },
      source_window: { start_ms: 2000, end_ms: 5000, preserve_audio: true },
    });
    expect(fetch).not.toHaveBeenCalled();
    expect(onPreview).not.toHaveBeenCalled();
    expect(selected).toMatchObject({ fit_mode: "fill", crop_x: .1, crop_y: .9 });
  });

  it("resets dimensions on failed retry and changed source, ignoring metadata from the previous video", () => {
    const view = render(inspector());
    const oldVideo = openSource();
    dimensions(oldVideo, 1080, 1920);
    fireEvent.error(oldVideo);
    expect(screen.getByRole("alert")).toHaveTextContent("原片暂时无法读取");
    fireEvent.click(screen.getByRole("button", { name: "重新读取原片" }));
    const retried = screen.getByLabelText("镜头源素材预览") as HTMLVideoElement;
    expect(retried.style.aspectRatio).toBe("");
    dimensions(oldVideo, 4000, 1000);
    expect(retried.style.aspectRatio).toBe("");
    dimensions(retried, 1920, 1080);
    expect(retried.style.aspectRatio).toBe("1920 / 1080");
    view.rerender(inspector({ ...clip, asset_id: "asset-2" }));
    const changed = screen.getByLabelText("镜头源素材预览") as HTMLVideoElement;
    expect(changed).toHaveAttribute("src", "/api/production/materials/asset-2/media");
    expect(changed.style.aspectRatio).toBe("");
    dimensions(retried, 1080, 1920);
    expect(changed.style.aspectRatio).toBe("");
    dimensions(changed, 1080, 1080);
    expect(changed.style.aspectRatio).toBe("1080 / 1080");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
