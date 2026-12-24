import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createRef, useState, type ComponentProps } from "react";
import { WorkspacePageContext, type WorkspacePageSlot } from "../workbench/context";
import { MediaVisibility } from "../ui/media-visibility";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CreationTaskMontageClip, CreationTaskWorkspace } from "@/lib/types";
import { ASSISTANT_LOCATE_REFERENCE_EVENT } from "@/lib/assistant-reference";
import { ClipThumbnail, VideoClipInspector, VideoClipQuickEditor, VideoEditingStage, createVideoClipDraft, hasPendingClipTrim } from "../VideoEditor";
import { PictureBox } from "../creation-task/PictureLayout";

vi.mock("../NarrationWaveformTrack", () => ({ NarrationWaveformTrack: ({ clips, onSelect }: { clips: CreationTaskMontageClip[]; onSelect: (id: string) => void }) =>
  <div>配音{clips.map(item => <button key={item.id} onClick={() => onSelect(item.id)}>定位配音：{item.id}</button>)}</div> }));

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
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({drawImage,clearRect:vi.fn(),save:vi.fn(),restore:vi.fn()} as unknown as CanvasRenderingContext2D);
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

describe("montage workbench", () => {
  const selectSubtitle = vi.fn();
  beforeEach(() => { selectSubtitle.mockClear(); });
  function Workbench({ rendered = true, hideChinese = false, seekRequest, gap, save }: {
    save?: (input: import("@/lib/types").CreationTaskExactEditInput) => Promise<boolean>;
    gap?: boolean;
    rendered?: boolean; hideChinese?: boolean; seekRequest?: { seconds: number };
  }) {
    const [mode, setMode] = useState<"simple" | "pro">("simple");
    const data = workspace(clip, rendered ? "/output.mp4" : null);
    const cue = { id: "a", text: "第一句。", start_seconds: 0, end_seconds: 1, speaker: null,
      line_breaks: [], emphasis: [], source_cue_id: null };
    const track: CreationTaskWorkspace["subtitle_tracks"][number] = {
      id: "zh", language: "zh-CN", status: "valid", timeline_version_id: "timeline-1", workspace_id: "local", task_id: data.task.id,
      generation_method: "timeline", source_language: null, model_id: null, artifact_ref: null, transform_id: null,
      failure_reason: null, impact: null, repair_action: null, created_at: "2026-12-23", updated_at: "2026-12-23",
      style: { name: "default", font_family: "Noto Sans", font_size: 40, primary_color: "#FFFFFF", emphasis_color: "#FFD54F",
        position: "bottom", bilingual_order: "source_then_translation", enabled: true },
      cues: [cue, { ...cue, id: "b", text: "再看这里。", start_seconds: 1.5, end_seconds: 3 }] };
    data.subtitle_tracks = [{ ...track, id: "old", timeline_version_id: "older", cues: [{ ...cue, text: "上一版。" }] }, track,
      { ...track, id: "en", language: "en-US", source_language: "zh-CN", generation_method: "translation",
        cues: [{ ...cue, id: "e2", source_cue_id: "b", text: "Look here.", start_seconds: 1.5, end_seconds: 3, needs_review: true }] }];
    if (!rendered) {
      data.montage!.duration_seconds = 6;
      data.montage!.clips.push({ ...clip, id: "clip-2", asset_id: "second", timeline_start_seconds: 3,
        timeline_end_seconds: 6, source_start_seconds: 10, source_end_seconds: 13 });
    }
    if (gap) data.montage!.clips[0] = {...clip, timeline_start_seconds: .5, source_start_seconds: 2.5};
    if (hideChinese) track.style.enabled = false;
    if (save) {
      data.montage!.picture_spans = [{start_frame:0,end_frame:180,clip_ids:[]}];
      data.montage!.foreground = {version_id:"timeline-1",width:1080,height:1920,layers:[]};
    }
    return <VideoEditingStage {...stage(data).props} mode={mode} onModeChange={setMode} onSelectSubtitle={selectSubtitle} seekRequest={seekRequest} onPreview={save} />;
  }
  it("rehearses speech cuts, restores one sentence and applies only the confirmed intervals", async () => {
    const save = vi.fn().mockResolvedValue(true);
    render(<Workbench rendered={false} save={save}/>);
    const script = within(screen.getByRole("region", { name: "口播文稿" }));
    const button = (name:string) => script.getByRole("button", {name});
    fireEvent.click(button("跳过当前句"));
    expect(button("第一句。").closest("s")).not.toBeNull();
    fireEvent.click(screen.getByRole("button",{name:"播放画面"}));
    expect(screen.getByLabelText("多轨播放位置")).toHaveValue("1");
    fireEvent.click(screen.getByRole("button",{name:"暂停画面"}));
    fireEvent.click(button("第一句。"));
    fireEvent.click(button("恢复当前句"));
    expect(button("第一句。").closest("s")).toBeNull();
    fireEvent.click(button("跳过间隔 0.5 秒"));
    fireEvent.click(button("再看这里。"));
    fireEvent.click(button("跳过当前句"));
    fireEvent.click(screen.getByRole("button", {name:"专业模式"}));
    fireEvent.click(screen.getByRole("button", {name:"极简模式"}));
    fireEvent.click(button("采用剪辑"));
    const decision = await screen.findByRole("alertdialog", { name: "采用文稿剪辑？" });
    expect(decision).toHaveTextContent(/剪掉 2 秒，剩余 4 秒/);
    fireEvent.click(await screen.findByRole("button", { name:"返回核对" }));
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(button("采用剪辑"));
    fireEvent.click(await screen.findByRole("button", { name:"确认剪掉" }));
    expect(save).toHaveBeenCalledExactlyOnceWith({operation_type:"RemoveTimelineRanges",
      range_edit:{removed_ranges_ms:[[1000,3000]], reason:expect.any(String)}});
  });

  it("auditions a marked gap without restoring it or playing the following sentence", () => {
    vi.useFakeTimers();
    try {
      const save = vi.fn();
      render(<Workbench rendered={false} save={save}/>);
      const script = within(screen.getByRole("region", { name: "口播文稿" }));
      fireEvent.click(script.getByRole("button", {name:"跳过间隔 0.5 秒"}));
      fireEvent.click(script.getByRole("button", {name:"试听间隔 0.5 秒"}));
      const slider = screen.getByLabelText("多轨播放位置") as HTMLInputElement;
      expect(slider.valueAsNumber).toBe(1);
      act(()=>vi.advanceTimersByTime(250));
      expect(slider.valueAsNumber).toBeCloseTo(1.25,1);
      act(()=>vi.advanceTimersByTime(400));
      expect(slider.valueAsNumber).toBe(1.5);
      expect(screen.getByRole("button",{name:"播放画面"})).toBeEnabled();
      expect(script.getByRole("button", {name:"恢复间隔 0.5 秒"})).toHaveAttribute("aria-pressed", "true");
      expect(save).not.toHaveBeenCalled();
    } finally { vi.useRealTimers(); }
  });

  it("plays a skipped sentence on its original clock and stops at its end", () => {
    vi.useFakeTimers();
    try {
      render(<Workbench rendered={false} save={vi.fn()}/>);
      fireEvent.click(screen.getByRole("button",{name:"跳过当前句"}));
      fireEvent.click(screen.getByRole("button",{name:"试听当前句"}));
      act(()=>vi.advanceTimersByTime(500));
      const slider = screen.getByLabelText("多轨播放位置") as HTMLInputElement;
      expect(slider.valueAsNumber).toBeCloseTo(.5,1);
      act(()=>vi.advanceTimersByTime(800));
      expect(slider.valueAsNumber).toBe(1);
      expect(screen.getByRole("button",{name:"播放画面"})).toBeEnabled();
    } finally { vi.useRealTimers(); }
  });

  it("keeps the edited playhead on the shorter clock when narration skips a removed interval", async () => {
    const data = workspace();
    const part = { source_ref:"voice",source_start_ms:0,source_end_ms:1000,timeline_start_ms:0,
      gain_db:0,fade_in_ms:0,fade_out_ms:0,denoise_db:0,gain_points:[] };
    data.montage!.audio_timeline = { tracks:[{id:"voice",role:"narration",gain_db:0,clips:[part,
      {...part,timeline_start_ms:1000,source_start_ms:2000,source_end_ms:4000}]}] } as unknown as NonNullable<typeof data.montage>["audio_timeline"];
    data.montage!.picture_spans = [{start_frame:0,end_frame:90,clip_ids:[]}];
    const voice = document.createElement("audio");
    vi.spyOn(window,"Audio").mockImplementation(function(){return voice;});
    vi.spyOn(voice,"play").mockResolvedValue(undefined);
    vi.useFakeTimers();
    try {
      render(<VideoEditingStage {...stage(data).props} mode="simple" narrationReference="voice"/>);
      await act(async()=>fireEvent.click(screen.getByRole("button",{name:"播放画面"})));
      expect(voice.play).toHaveBeenCalledOnce();
      voice.currentTime=1;
      act(()=>vi.advanceTimersByTime(20));
      expect(voice.currentTime).toBe(2);
      voice.currentTime=2.2;
      act(()=>vi.advanceTimersByTime(20));
      expect((screen.getByLabelText("多轨播放位置") as HTMLInputElement).valueAsNumber).toBeCloseTo(1.2);
    } finally {vi.useRealTimers();}
  });

  it("uses the listening service when a copied narration tail follows the end of its recording", async () => {
    const data = workspace();
    const part = { source_ref:"voice",source_start_ms:0,source_end_ms:2000,timeline_start_ms:0,
      gain_db:0,fade_in_ms:0,fade_out_ms:0,denoise_db:0,gain_points:[] };
    data.montage!.audio_timeline = { tracks:[{id:"voice",role:"narration",gain_db:0,clips:[part,
      {...part,timeline_start_ms:2000,source_start_ms:1000}]}] } as unknown as NonNullable<typeof data.montage>["audio_timeline"];
    data.montage!.picture_spans = [{start_frame:0,end_frame:90,clip_ids:[]}];
    const listen = vi.spyOn(await import("@/lib/api"),"listenCreationTaskAudio").mockRejectedValue(new Error("unavailable"));
    const play = vi.spyOn(HTMLMediaElement.prototype,"play").mockResolvedValue(undefined);
    render(<VideoEditingStage {...stage(data).props} mode="simple" narrationReference="voice"/>);
    await act(async()=>fireEvent.click(screen.getByRole("button",{name:"播放画面"})));
    expect(listen).toHaveBeenCalledWith(expect.any(String),expect.objectContaining({base_version_id:"timeline-1",start_seconds:0,end_seconds:3}));
    expect(play).not.toHaveBeenCalled();
  });

  it("keeps independent subtitles selectable in a picture gap", () => {
    render(<Workbench rendered={false} gap />);
    fireEvent.click(screen.getByRole("button", {name:"定位字幕：第一句。"}));
    expect(screen.getByText("此处暂无画面")).toBeVisible();
  });

  it("adds and removes only empty lanes and splits at the playhead", () => {
    const data = workspace();
    data.montage!.video_tracks = [1,2].map(i => ({id:`v${i}`,name:`视频 ${i}`,locked:false,visible:true}));
    const save = vi.fn();
    render(<VideoEditingStage {...stage(data).props} initialTime={1.2} mode="pro" onPreview={save} />);
    const press = (name:string) => fireEvent.click(screen.getByRole("button", {name}));
    press("添加视频轨");
    expect(save).toHaveBeenLastCalledWith({operation_type:"EditVideoTrack",video_track_edit:{action:"add",track_id:"v3"}});
    press("在播放头切开镜头");
    expect(save).toHaveBeenLastCalledWith({operation_type:"SplitClip",clip_id:clip.id,split_time_seconds:1.2});
    press("视频 2轨道设置");
    press("删除空视频轨");
    expect(save).toHaveBeenLastCalledWith({operation_type:"EditVideoTrack",video_track_edit:{action:"remove",track_id:"v2"}});
    press("视频 1轨道设置");
    expect(screen.queryByRole("button",{name:"删除空视频轨"})).toBeNull();
  });

  it("preserves a pending track move through a layout-only version change", () => {
    const data=workspace();
    data.montage!.duration_seconds=6;
    data.montage!.video_tracks=[{id:"v1",name:"视频 1",visible:true,locked:false}];
    const props={...stage(data).props,mode:"pro" as const,onPreview:vi.fn()};
    const view=render(<VideoEditingStage {...props}/>);
    fireEvent.click(screen.getByRole("button",{name:"视频 1轨道设置"}));
    const field=()=>screen.getByRole("spinbutton",{name:"镜头起点（秒）"});
    fireEvent.change(field(),{target:{value:"0.5"}});
    view.rerender(<VideoEditingStage {...props} versionId="timeline-2" montage={{...data.montage!,clips:[{...clip,
      layout:{x:.65,y:.49,width:.3,height:.3,opacity:1},compositing:"overlay"}]}}/>);
    expect(field()).toHaveValue(.5);
  });

  it("returns from the multi-track clock to the source at the current time", () => {
    const data=workspace();
    data.montage!.duration_seconds=6;
    data.montage!.clips.push({...clip,id:"second",asset_id:"second",timeline_start_seconds:3,timeline_end_seconds:6,source_start_seconds:7,source_end_seconds:10});
    data.montage!.picture_spans=[{start_frame:0,end_frame:90,clip_ids:[clip.id]},{start_frame:90,end_frame:180,clip_ids:["second"]}];
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({clearRect:vi.fn(),drawImage} as unknown as CanvasRenderingContext2D);
    render(<VideoEditingStage {...stage(data).props} mode="pro" onModeChange={vi.fn()}/>);
    fireEvent.click(screen.getByRole("button",{name:/^定位镜头 1/}));
    fireEvent.change(screen.getByRole("slider",{name:"多轨播放位置"}),{target:{value:"4"}});
    fireEvent.click(screen.getByRole("button",{name:"查看镜头原片"}));
    expect(screen.getByRole("slider",{name:"原片播放位置"})).toHaveValue("8");
  });

  it("outlines the first resize without drawing an unapproved background", () => {
    const canvas = document.createElement("canvas");
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue(new DOMRect(0,0,400,300));
    const preview = vi.fn(), save = vi.fn();
    render(<PictureBox clip={{...clip, compositing:"replace", video_track_id:"v2"}} index={1}
      canvas={{current:canvas}} selected disabled={false} select={()=>true} save={save} snap preview={preview}/>);
    const corner = screen.getByLabelText("缩放镜头右下角");
    corner.setPointerCapture = vi.fn();
    const pointer = (type:string,x:number,y:number) => fireEvent(corner,new MouseEvent(type,{bubbles:true,clientX:x,clientY:y}));
    pointer("pointerdown",400,300);
    pointer("pointermove",200,150);
    expect(preview).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent(/松开/);
    expect(save).not.toHaveBeenCalled();
    pointer("pointerup",200,150);
    expect(save).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({video_track_edit:expect.objectContaining({
      compositing:"overlay",layout:{x:0,y:0,width:.5,height:.5,opacity:1}})}));
  });

  it("loads only current-version pictures, releases failed images and retries from the monitor", () => {
    const data = workspace();
    const montage = data.montage!;
    montage.picture_spans = [{start_frame:0,end_frame:90,clip_ids:[]}];
    montage.graphic_overlays = [{kind:"image",id:"logo/a&b",name:"标志",source_ref:"workspace://private.png",
      start_seconds:0,end_seconds:1,x:.5,y:.5,width:.2,opacity:.6}];
    montage.foreground = {version_id:"timeline-1",width:1080,height:1920,
      layers:[{start_frame:0,end_frame:30,graphic_id:"logo/a&b"}]};
    const images = vi.spyOn(HTMLImageElement.prototype,"src","set");
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({clearRect:vi.fn(),save:vi.fn(),
      restore:vi.fn(),scale:vi.fn(),drawImage} as unknown as CanvasRenderingContext2D);
    const props = {...stage(data).props,mode:"pro" as const,onModeChange:vi.fn()};
    const view = render(<VideoEditingStage {...props}/>);
    const url = "/api/creation-tasks/task-1/picture-image?overlay_id=logo%2Fa%26b&expected_version_id=timeline-1";
    expect(images).toHaveBeenCalledWith(expect.stringContaining(url));
    const first = images.mock.contexts.at(-1) as HTMLImageElement;
    fireEvent.error(first);
    expect(first.hasAttribute("src")).toBe(false);
    fireEvent.click(screen.getByRole("button",{name:"重新读取"}));
    const second = images.mock.contexts.at(-1) as HTMLImageElement;
    expect(second).not.toBe(first);
    Object.defineProperties(second,{naturalWidth:{value:80},naturalHeight:{value:40},complete:{value:true}});
    fireEvent.load(second);
    expect(drawImage).toHaveBeenCalledWith(second,432,906,216,108);
    images.mockClear();
    view.rerender(<VideoEditingStage {...props} versionId="timeline-2"/>);
    expect(second.hasAttribute("src")).toBe(false);
    expect(images).not.toHaveBeenCalled();
    expect(screen.getByRole("button",{name:"查看镜头原片"})).toHaveTextContent("仅看布局");
  });

  it("uses the versioned picture stack and saves a canvas move once, with cancellation", () => {
    const data = workspace({...clip, video_track_id:"v2", compositing:"overlay",
      layout:{x:.1,y:.2,width:.3,height:.3,opacity:.8}});
    data.montage!.picture_spans = [{start_frame:0,end_frame:90,clip_ids:[clip.id]}];
    data.montage!.video_tracks = [{id:"v2",name:"视频 2",visible:true,locked:false}];
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({clearRect:vi.fn(),drawImage} as unknown as CanvasRenderingContext2D);
    const save = vi.fn();
    const props = {...stage(data).props,mode:"pro" as const,onPreview:save};
    const view = render(<VideoEditingStage {...props}/>);
    const canvas = screen.getByLabelText("多轨画面预览");
    expect(createdVideos.some(item=>item.src.includes("/picture/clip-1?expected_version_id=timeline-1"))).toBe(true);
    const box = screen.getByRole("button",{name:"移动镜头 1"});
    vi.spyOn(canvas,"getBoundingClientRect").mockReturnValue(new DOMRect(0,0,400,300));
    box.setPointerCapture = vi.fn();
    const pointer = (type:string,x:number) => fireEvent(box,new MouseEvent(type,{bubbles:true,clientX:x,clientY:90}));
    pointer("pointerdown",60); pointer("pointermove",100); fireEvent.keyDown(window,{key:"Escape"}); pointer("pointerup",100);
    pointer("pointerdown",60); pointer("pointermove",100);
    expect(save).not.toHaveBeenCalled();
    pointer("pointerup",100);
    expect(save).toHaveBeenCalledExactlyOnceWith({operation_type:"EditVideoTrack",video_track_edit:{
      action:"layout",track_id:"v2",clip_id:clip.id,compositing:"overlay",layout:{x:.2,y:.2,width:.3,height:.3,opacity:.8}}});
    view.rerender(<VideoEditingStage {...props} draftPending/>);
    expect(screen.getByRole("button",{name:"移动镜头 1"})).toBeDisabled();
    const decoder = createdVideos.find(item=>item.src.includes("/picture/clip-1?"))!;
    act(()=>window.dispatchEvent(new Event("ai-video-diary:local-member-token-changed")));
    expect(decoder.hasAttribute("src")).toBe(false);
    expect(screen.queryByLabelText("多轨画面预览")).toBeNull();
  });

  it("previews edge drags locally, snaps to the playhead and commits only on release", () => {
    const data = workspace();
    data.montage!.duration_seconds = 6;
    data.montage!.video_tracks = [{id:"v1",name:"视频 1",locked:false,visible:true}];
    const save = vi.fn();
    render(<VideoEditingStage {...stage(data).props} initialTime={1.2} mode="pro" onPreview={save} />);
    const button = screen.getByRole("button",{name:/^定位镜头 1/});
    vi.spyOn(button.parentElement!,"getBoundingClientRect").mockReturnValue(new DOMRect(0,0,600,40));
    vi.spyOn(button,"getBoundingClientRect").mockReturnValue(new DOMRect(0,0,300,40));
    button.setPointerCapture = vi.fn();
    const pointer = (type:string,x:number) => fireEvent(button,new MouseEvent(type,{bubbles:true,clientX:x,clientY:20}));
    const vertical = (type:string,y:number) => fireEvent(button,new MouseEvent(type,{bubbles:true,clientX:298,clientY:y}));
    fireEvent.change(screen.getByRole("slider",{name:"原片播放位置"}),{target:{value:"4.94"}});
    vertical("pointerdown",20); vertical("pointermove",32); vertical("pointerup",32);
    expect(save).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("slider",{name:"原片播放位置"}),{target:{value:"3.2"}});
    pointer("pointerdown",298); pointer("pointermove",119); pointer("pointercancel",119);
    expect(save).not.toHaveBeenCalled();
    pointer("pointerdown",298); pointer("pointermove",119);
    expect(save).not.toHaveBeenCalled();
    pointer("pointerup",119);
    expect(save).toHaveBeenCalledExactlyOnceWith({operation_type:"EditVideoTrack",video_track_edit:{
      action:"trim", track_id:"v1",clip_id:clip.id,start_ms:0,end_ms:1200}});
    fireEvent.click(screen.getByRole("button",{name:"自动吸附"}));
    pointer("pointerdown",298); pointer("pointermove",119); pointer("pointerup",119);
    expect(save).toHaveBeenLastCalledWith({operation_type:"EditVideoTrack",video_track_edit:expect.objectContaining({end_ms:1210})});
  });

  it("keeps Chinese speech navigable when only English subtitles are shown", () => {
    render(<Workbench hideChinese />);
    const script = within(screen.getByRole("region", { name: "口播文稿" }));
    fireEvent.click(script.getByRole("button", { name: "再看这里。" }));
    expect(screen.getByLabelText("剪辑成片预览")).toHaveProperty("currentTime", 1.5);
    expect(script.queryByText("Look here.")).toBeNull();
  });
  it("replaces an earlier source seek when another object requests a different time", () => {
    const view = render(<Workbench rendered={false} />);
    const video = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    fireEvent.loadedMetadata(video);
    fireEvent.click(within(screen.getByRole("region", { name: "口播文稿" })).getByText("再看这里。"));
    view.rerender(<Workbench rendered={false} seekRequest={{ seconds: .25 }} />);
    expect(screen.getByLabelText("源素材预览")).toHaveProperty("currentTime", 2.25);
    expect(screen.getByRole("slider", { name: "原片播放位置" })).toHaveValue("2.25");
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuetext", "00:00.3");
  });
  it("resets the same original on reselect and maps the final paused frame", () => {
    render(<Workbench rendered={false} />);
    const video = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    fireEvent.loadedMetadata(video);
    fireEvent.click(within(screen.getByRole("region", { name: "口播文稿" })).getByText("再看这里。"));
    expect(video.currentTime).toBe(3.5);
    fireEvent.click(screen.getByRole("button", { name: /^定位镜头 1/ }));
    expect(video.currentTime).toBe(2);
    fireEvent.click(within(screen.getByRole("region", { name: "口播文稿" })).getByText("再看这里。"));
    fireEvent.click(screen.getByRole("button", { name: "展开镜头列表" }));
    fireEvent.click(screen.getByRole("button", { name: "选择镜头 1" }));
    expect(video.currentTime).toBe(2);
    fireEvent.play(video);
    video.currentTime = 2.8;
    fireEvent.pause(video);
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuetext", "00:00.8");
  });
  it("does not reuse an earlier seek when the same version finishes rendering", () => {
    const seekRequest = { seconds: .25 };
    const view = render(<Workbench rendered={false} seekRequest={seekRequest} />);
    fireEvent.click(within(screen.getByRole("region", { name: "口播文稿" })).getByText("再看这里。"));
    view.rerender(<Workbench seekRequest={seekRequest} />);
    const video = screen.getByLabelText("剪辑成片预览") as HTMLVideoElement;
    fireEvent.loadedMetadata(video);
    expect(video.currentTime).toBe(1.5);
  });
  it("plays the selected original with the workbench controls and stops at the shot boundary", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    render(<Workbench rendered={false} />);
    const video = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    fireEvent.loadedMetadata(video);
    mediaState(video, 4);
    fireEvent.canPlay(video);
    expect(video.controls).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "播放原片" }));
    expect(play).toHaveBeenCalled();
    fireEvent.play(video);
    Object.defineProperty(video, "paused", { configurable: true, value: false });
    video.currentTime = 3.25;
    fireEvent.timeUpdate(video);
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuenow", "1.25");
    pause.mockClear();
    video.currentTime = 5.1;
    fireEvent.timeUpdate(video);
    expect(pause).toHaveBeenCalled();
    expect(video.currentTime).toBe(5);
  });
  it("follows and seeks speech without changing selection or replacing the player and timeline", () => {
    render(<Workbench />);
    const video = screen.getByLabelText("剪辑成片预览") as HTMLVideoElement;
    const slider = screen.getByRole("slider", { name: "时间线播放位置" });
    const script = within(screen.getByRole("region", { name: "口播文稿" }));
    expect(script.queryByText("上一版。")).toBeNull();
    video.currentTime = 1.1;
    fireEvent.timeUpdate(video);
    expect(script.queryByRole("button", { current: "time" })).toBeNull();
    fireEvent.click(script.getByRole("button", { name: "再看这里。" }));
    expect(video.currentTime).toBe(1.5);
    video.currentTime = 1.499999;
    fireEvent.timeUpdate(video);
    expect(script.getByRole("button", { current: "time" })).toHaveTextContent("再看这里。");
    fireEvent.click(screen.getByRole("button", { name: "专业模式" }));
    expect(screen.queryByRole("region", { name: "口播文稿" })).toBeNull();
    expect(screen.getByLabelText("剪辑成片预览")).toBe(video);
    video.currentTime = 2;
    fireEvent.timeUpdate(video);
    fireEvent.click(screen.getByRole("button", { name: "极简模式" }));
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toBe(slider);
    expect(slider).toHaveAttribute("aria-valuetext", "00:02.0");
    expect(script.getByRole("button", { current: "time" })).toHaveTextContent("再看这里。");
    expect(selectSubtitle).not.toHaveBeenCalled();
  });
  it("refines the focused sentence without moving playback just from focus", () => {
    render(<Workbench />);
    const speech = within(screen.getByRole("region", { name: "口播文稿" }));
    const video = screen.getByLabelText("剪辑成片预览");
    fireEvent.focus(speech.getByRole("button", { name: "再看这里。" }));
    expect(video).toHaveProperty("currentTime", 0);
    fireEvent.click(speech.getByRole("button", { name: "精修本句" }));
    expect(selectSubtitle).toHaveBeenCalledWith("b", "zh");
    expect(video).toHaveProperty("currentTime", 1.5);
    expect(screen.getByRole("button", { name: "专业模式" })).toHaveAttribute("aria-pressed", "true");
  });
  it("expands English above video without changing the subtitle display setting", () => {
    render(<Workbench />);
    expect(screen.queryByText("Look here.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /展开英文字幕/ }));
    const english = screen.getByRole("button", { name: /定位字幕：Look here.*待核对/ });
    expect(english.compareDocumentPosition(screen.getByRole("button", { name: /^定位镜头 1/ })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(english);
    expect(selectSubtitle).toHaveBeenCalledWith("e2", "en");
    fireEvent.click(screen.getByRole("button", { name: "专业模式" }));
    expect(screen.getByRole("button", { name: /收起英文字幕/ })).toHaveAttribute("aria-expanded", "true");
  });
  it("keeps the user-adjusted timeline height in both modes", () => {
    render(<Workbench />);
    const handle = screen.getByRole("separator", { name: "时间线高度" });
    const before = Number(handle.getAttribute("aria-valuenow"));
    fireEvent.keyDown(handle, { key: "ArrowUp" });
    fireEvent.click(screen.getByRole("button", { name: "专业模式" }));
    expect(Number(screen.getByRole("separator", { name: "时间线高度" }).getAttribute("aria-valuenow"))).toBeGreaterThan(before);
    fireEvent.keyDown(handle, { key: "End" });
    expect(handle.getAttribute("aria-valuenow")).toBe(handle.getAttribute("aria-valuemax"));
  });
  it.each([0, 1.5])("maps the playhead at %s to the source when a save invalidates the output", seconds => {
    const data = workspace(clip, "/output.mp4");
    data.montage!.duration_seconds = 6;
    data.montage!.clips.push({ ...clip, id: "later", timeline_start_seconds: 3, timeline_end_seconds: 6,
      source_start_seconds: 10, source_end_seconds: 13 });
    const props = { ...stage(data).props, selectedId: "later", initialTime: 4 };
    const view = render(<VideoEditingStage {...props} mode="simple" />);
    fireEvent.change(screen.getByRole("slider", { name: "成片播放位置" }), { target: { value: String(seconds) } });
    view.rerender(<VideoEditingStage {...props} montage={{ ...data.montage!, output_url: null }} versionId="timeline-2" mode="simple" />);
    const video = screen.getByLabelText("源素材预览");
    fireEvent.loadedMetadata(video);
    expect(video).toHaveProperty("currentTime", 2 + seconds);
  });
  it("moves from speech to another source when selecting the narration waveform", () => {
    render(<Workbench rendered={false} />);
    fireEvent.click(within(screen.getByRole("region", { name: "口播文稿" })).getByText("再看这里。"));
    const original = screen.getByLabelText("源素材预览");
    fireEvent.click(screen.getByRole("button", { name: "定位配音：clip-2" }));
    const current = screen.getByLabelText("源素材预览");
    expect(current).not.toBe(original);
    fireEvent.loadedMetadata(current);
    expect(current).toHaveProperty("currentTime", 11.5);
    fireEvent.timeUpdate(original);
    expect(screen.getByRole("slider", { name: "时间线播放位置" })).toHaveAttribute("aria-valuetext", "00:04.5");
  });
  it("maps a sentence to the trimmed source when there is no output", () => {
    render(<Workbench rendered={false} />);
    const video = screen.getByLabelText("源素材预览") as HTMLVideoElement;
    fireEvent.loadedMetadata(video);
    fireEvent.click(within(screen.getByRole("region", { name: "口播文稿" })).getByText("再看这里。"));
    expect(video.currentTime).toBe(3.5);
    expect(screen.queryByLabelText("剪辑成片预览")).toBeNull();
  });
});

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

  it("samples a timeline strip across the trimmed source with one decoder and cancels offscreen reads", async () => {
    const shot = {...clip, source_end_seconds: 8, playback_rate: 2};
    const strip = (left: number) => <ClipThumbnail clip={shot} taskId="task-1" strip={{left, right:left+320, pixelsPerSecond:100}} />;
    const view = render(strip(0));
    const video = thumbnailVideo();
    fireEvent.loadedMetadata(video);
    mediaState(video, 2);
    const samples: number[] = [];
    while (video.hasAttribute("src") && samples.length < 10) {
      samples.push(video.currentTime);
      fireEvent.seeked(video);
    }
    expect(samples.length).toBeGreaterThanOrEqual(3);
    expect(samples[0]).toBeGreaterThanOrEqual(2);
    expect(samples.at(-1)).toBeGreaterThan(6);
    expect(samples.at(-1)).toBeLessThan(8);
    expect(samples.every((time, i) => !i || time > samples[i-1])).toBe(true);
    expect(drawImage).toHaveBeenCalledTimes(samples.length);
    expect(createdVideos).toHaveLength(1);
    expect(video).not.toHaveAttribute("src");
    view.rerender(<ClipThumbnail clip={{...shot, timeline_end_seconds:3000, source_end_seconds:6002}} taskId="task-1"
      strip={{left:150000, right:150320, pixelsPerSecond:100}} />);
    await act(async () => { await Promise.resolve(); });
    const next = thumbnailVideo();
    fireEvent.loadedMetadata(next);
    expect(next.currentTime).toBeGreaterThan(2990);
    expect(view.container.querySelectorAll("canvas").length).toBeLessThan(20);
    view.rerender(strip(500));
    expect(next).not.toHaveAttribute("src");
    expect(view.container.querySelector("canvas")).toBeNull();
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
