import { chooseSelectValue } from "./select-interaction";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useState } from "react";
import type { CreationTaskMontageClip, CreationTaskWorkspace } from "@/lib/types";
import { createVideoClipDraft, VideoClipInspector, VideoClipQuickEditor } from "@/components/VideoEditor";
import { ASSISTANT_LOCATE_REFERENCE_EVENT } from "@/lib/assistant-reference";

const clip = {
  id: "clip-1", asset_id: "asset-1", source_reference: "workspace://clip.mp4",
  source_start_seconds: 1, source_end_seconds: 4, timeline_start_seconds: 0, timeline_end_seconds: 3,
  match_score: .9, role: "b_roll", locked: false, needs_confirmation: false,
} as CreationTaskMontageClip;

it("keeps a clip draft across categories and applies trimming only on confirmation", () => {
  const onPreview = vi.fn();
  const onOpenDetails = vi.fn();
  const onCutSource = vi.fn();
  const onDraftChange = vi.fn();
  function Harness() {
    const [draft, setDraft] = useState(createVideoClipDraft(clip));
    return <VideoClipQuickEditor clip={clip} index={0} busy={false} draft={draft} onDraftStateChange={setDraft} onDraftChange={onDraftChange} onPreview={onPreview} onOpenDetails={onOpenDetails} sourceCutControl={{ onClick: onCutSource }} />;
  }
  render(<Harness />);
  fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
  expect(onCutSource).toHaveBeenCalledOnce();
  expect(onPreview).not.toHaveBeenCalled();
  const trimStart = screen.getByRole("spinbutton", { name:"镜头 1 快速裁剪起点" });
  fireEvent.change(trimStart, { target:{ value:"" } });
  fireEvent.blur(trimStart);
  expect(screen.getByRole("button", { name:"应用裁剪" })).toBeDisabled();
  expect(onPreview).not.toHaveBeenCalled();
  fireEvent.change(trimStart, { target:{ value:"1.5" } });
  expect(onPreview).not.toHaveBeenCalled();
  fireEvent.blur(trimStart);
  expect(onPreview).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name:"应用裁剪" }));
  expect(onPreview).toHaveBeenCalledWith({ operation_type:"TrimClip", clip_id:"clip-1", source_start_seconds:1.5 });
  fireEvent.click(screen.getByRole("button", { name:"画面" }));
  const cropX = screen.getByRole("slider", { name:"镜头 1 快速裁切水平位置" });
  fireEvent.change(cropX, { target:{ value:"0.7" } });
  expect(screen.getByRole("slider", { name:"镜头 1 快速裁切水平位置" })).toHaveValue("0.7");
  expect(onPreview).toHaveBeenCalledTimes(1);
  fireEvent.pointerUp(cropX);
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"ChangeCrop", clip_id:"clip-1", fit_mode:"fill", crop_x:.7, crop_y:.5 });
  fireEvent.click(screen.getByRole("button", { name:"镜头 1 快速画面方式" }));
  fireEvent.click(screen.getByRole("option", { name:"完整显示" }));
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"ChangeCrop", clip_id:"clip-1", fit_mode:"fit", crop_x:.7, crop_y:.5 });
  fireEvent.click(screen.getByRole("button", { name:"裁剪" }));
  expect(screen.getByRole("spinbutton", { name:"镜头 1 快速裁剪起点" })).toHaveValue(1.5);
  fireEvent.click(screen.getByRole("button", { name:"换素材" }));
  fireEvent.click(screen.getByRole("button", { name:"打开镜头详情" }));
  expect(onOpenDetails).toHaveBeenCalledTimes(1);
  expect(onPreview).toHaveBeenCalledTimes(3);
  expect(onDraftChange).toHaveBeenCalledTimes(4);
});

it("opens the full editor with the same crop draft", () => {
  const initialDraft = { ...createVideoClipDraft(clip), start: 1.5, mode:"fit" as const };
  const onDraftStateChange = vi.fn();
  const workspace = { task:{ id:"task-1" }, montage:{ clips:[clip], duration_seconds:3, graphic_overlays:[] }, subtitle_tracks:[], person_renders:[], person_render_capability:{ available:false, message:"", repair_action:null } } as unknown as CreationTaskWorkspace;
  render(<VideoClipInspector clip={clip} index={0} count={1} taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} subtitleTracks={workspace.subtitle_tracks} personRender={workspace.person_renders.find(item => item.id === clip.person_render_id)} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={workspace.montage!.clips.map(item => item.id)} hasOutput={Boolean(workspace.montage!.output_url)} busy={false} initialDraft={initialDraft} onDraftStateChange={onDraftStateChange} onPreview={vi.fn()} onDraftChange={vi.fn()} onReplace={vi.fn()} candidates={[]} replacing={false} onPerson={vi.fn()} />);
  expect(screen.getByRole("spinbutton", { name:"镜头 1 裁剪起点" })).toHaveValue(1.5);
  expect(screen.getByRole("combobox", { name:"画面显示方式" })).toHaveAttribute("data-selected-value", "fit");
  fireEvent.change(screen.getByRole("spinbutton", { name:"镜头 1 裁剪起点" }), { target:{ value:"2" } });
  expect(onDraftStateChange).toHaveBeenLastCalledWith({ start:2, mode:"fit", x:.5, y:.5 });
});

it("submits split and copy directly while keeping deletion explicitly confirmable", () => {
  const onPreview = vi.fn();
  const workspace = { task:{ id:"task-1" }, montage:{ clips:[clip, { ...clip, id:"clip-2", timeline_start_seconds:3, timeline_end_seconds:6 }], duration_seconds:6, graphic_overlays:[] }, subtitle_tracks:[], person_renders:[], person_render_capability:{ available:false, message:"", repair_action:null } } as unknown as CreationTaskWorkspace;
  render(<VideoClipInspector clip={clip} index={0} count={2} taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} subtitleTracks={workspace.subtitle_tracks} personRender={workspace.person_renders.find(item => item.id === clip.person_render_id)} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={workspace.montage!.clips.map(item => item.id)} hasOutput={Boolean(workspace.montage!.output_url)} busy={false} onPreview={onPreview} onDraftChange={() => {}} onReplace={() => {}} candidates={[]} replacing={false} onPerson={() => {}} />);
  fireEvent.click(screen.getByText("更多剪辑"));
  fireEvent.click(screen.getByRole("button", { name:"复制镜头" }));
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"DuplicateClip", clip_id:"clip-1" });
  fireEvent.change(screen.getByRole("spinbutton", { name:"镜头分割位置" }), { target:{ value:"1.5" } });
  fireEvent.click(screen.getByRole("button", { name:"切开镜头" }));
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"SplitClip", clip_id:"clip-1", split_time_seconds:1.5 });
  expect(screen.getByRole("button", { name:"删除镜头…" })).toBeInTheDocument();
  expect(onPreview).toHaveBeenCalledTimes(2);
});

it("labels the float card draft state honestly and never fakes a replacement preview", () => {
  const onPreview = vi.fn();
  const onOpenDetails = vi.fn();
  function Harness() {
    const [draft, setDraft] = useState(createVideoClipDraft(clip));
    return <VideoClipQuickEditor clip={clip} index={0} busy={false} draft={draft} onDraftStateChange={setDraft} onDraftChange={() => {}} onPreview={onPreview} onOpenDetails={onOpenDetails} />;
  }
  render(<Harness />);
  // 裁剪 tab 未改：已保存
  expect(screen.getByText("已保存")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("spinbutton", { name:"镜头 1 快速裁剪起点" }), { target:{ value:"1.5" } });
  expect(screen.getByRole("button", { name:"应用裁剪" })).toBeEnabled();
  expect(screen.queryByText("已保存")).not.toBeInTheDocument();
  // 换素材 tab：诚实委托详情，不伪造“预览修改”
  fireEvent.click(screen.getByRole("button", { name:"换素材" }));
  expect(screen.getByText("在镜头详情中选择已审核候选并预览替换。")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name:"预览修改" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name:"打开镜头详情" }));
  expect(onOpenDetails).toHaveBeenCalledTimes(1);
  expect(onPreview).not.toHaveBeenCalled();
});

it("disables every fine-edit control for a locked clip", () => {
  const lockedClip = { ...clip, locked: true };
  function Harness() {
    const [draft, setDraft] = useState(createVideoClipDraft(lockedClip));
    return <VideoClipQuickEditor clip={lockedClip} index={0} busy={false} draft={draft} onDraftStateChange={setDraft} onDraftChange={() => {}} onPreview={vi.fn()} onOpenDetails={vi.fn()} />;
  }
  render(<Harness />);
  expect(screen.getByText("镜头已锁定")).toBeInTheDocument();
  expect(screen.getByRole("spinbutton", { name:"镜头 1 快速裁剪起点" })).toBeDisabled();
  expect(screen.getByRole("spinbutton", { name:"镜头 1 快速裁剪起点" })).toBeDisabled();
});

it("confirms inspector trimming with Enter and keeps the other direct edits", async () => {
  const onPreview = vi.fn();
  const workspace = { task:{ id:"task-1" }, montage:{ clips:[clip], duration_seconds:3, graphic_overlays:[] }, subtitle_tracks:[], person_renders:[], person_render_capability:{ available:false, message:"", repair_action:null } } as unknown as CreationTaskWorkspace;
  render(<VideoClipInspector clip={clip} index={1} count={2} taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} subtitleTracks={workspace.subtitle_tracks} personRender={workspace.person_renders.find(item => item.id === clip.person_render_id)} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={workspace.montage!.clips.map(item => item.id)} hasOutput={Boolean(workspace.montage!.output_url)} busy={false} onPreview={onPreview} onDraftChange={() => {}} onReplace={() => {}} candidates={[]} replacing={false} onPerson={() => {}} />);
  const trim = screen.getByRole("spinbutton", { name:"镜头 2 裁剪起点" });
  fireEvent.change(trim, { target:{ value:"1.5" } });
  fireEvent.blur(trim);
  expect(onPreview).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name:"应用裁剪" })).toBeEnabled();
  fireEvent.keyDown(trim, { key:"Enter", isComposing:true });
  expect(onPreview).not.toHaveBeenCalled();
  fireEvent.keyDown(trim, { key:"Enter" });
  expect(onPreview).toHaveBeenCalledOnce();
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"TrimClip", clip_id:"clip-1", source_start_seconds:1.5 });
  expect(screen.queryByRole("button", { name:"预览裁剪" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("更多剪辑"));
  const rate = screen.getByRole("spinbutton", { name:"画面倍速" });
  fireEvent.change(rate, { target:{ value:"2" } });
  fireEvent.blur(rate);
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"ChangeClipSpeed", clip_id:"clip-1", playback_rate:2 });
  const linkedRate = screen.getByRole("spinbutton", { name:"关联倍速" });
  fireEvent.change(linkedRate, { target:{ value:"0.5" } });
  fireEvent.blur(linkedRate);
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"ChangeLinkedSpeed", clip_id:"clip-1", playback_rate:.5 });
  await chooseSelectValue(screen.getByRole("combobox", { name:"画面显示方式" }), "fit");
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"ChangeCrop", clip_id:"clip-1", fit_mode:"fit", crop_x:.5, crop_y:.5 });
  await chooseSelectValue(screen.getByRole("combobox", { name:"画面显示方式" }), "fill");
  fireEvent.click(screen.getByText("裁切位置"));
  const cropX = screen.getByRole("slider", { name:"裁切水平位置" });
  fireEvent.change(cropX, { target:{ value:"0.7" } });
  fireEvent.pointerUp(cropX);
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"ChangeCrop", clip_id:"clip-1", fit_mode:"fill", crop_x:.7, crop_y:.5 });
  fireEvent.click(screen.getByText("镜头过渡"));
  const transition = screen.getByRole("spinbutton", { name:"叠化时长（秒）" });
  fireEvent.change(transition, { target:{ value:"0.4" } });
  fireEvent.blur(transition);
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"SetClipTransition", clip_id:"clip-1", transition_seconds:.4 });
  expect(screen.queryByRole("button", { name:"预览速度" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name:"预览变速" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name:"预览画面" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name:"删除镜头…" })).toBeInTheDocument();
});

it("shows source and timeline ranges and routes playhead edits", async () => {
  const onPreview = vi.fn();
  const candidate = {
    asset_id: "asset-2",
    segment_id: "segment-2",
    file_name: "候选片段",
    description: "同源片段",
    start_seconds: 5,
    end_seconds: 8,
    score: .8,
    reasons: [],
  };
  const workspace = { task:{ id:"task-1", current_timeline_version_id:"timeline-v1" }, montage:{ clips:[clip], duration_seconds:3, graphic_overlays:[] }, subtitle_tracks:[], person_renders:[], person_render_capability:{ available:false, message:"", repair_action:null } } as unknown as CreationTaskWorkspace;
  const onDraftChange = vi.fn();
  let playhead = 1.25;
  const inspector = (inserting = false) => <VideoClipInspector clip={clip} index={0} count={1} taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} subtitleTracks={workspace.subtitle_tracks} personRender={workspace.person_renders.find(item => item.id === clip.person_render_id)} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={workspace.montage!.clips.map(item => item.id)} hasOutput={Boolean(workspace.montage!.output_url)} busy={false} getPlayhead={() => playhead} onPreview={onPreview} onDraftChange={onDraftChange} onReplace={() => {}} candidates={[candidate]} replacing={false} onPerson={() => {}} onAddSegment={() => {}} inserting={inserting} />;
  const view = render(inspector());

  fireEvent.click(screen.getByRole("button", { name:"来源" }));
  expect(screen.getByText("原片起点").parentElement).toHaveTextContent("00:01.0");
  expect(screen.getByText("原片终点").parentElement).toHaveTextContent("00:04.0");
  expect(screen.getByText("成片区间").parentElement).toHaveTextContent("00:00.0 – 00:03.0");
  expect(screen.getByLabelText("镜头源素材预览").closest("[data-timeline-version]")).toHaveAttribute("data-timeline-version", "timeline-v1");
  expect(screen.getByText("当前播放头").parentElement).toHaveTextContent("00:01.3");

  fireEvent.click(screen.getByRole("button", { name:"属性" }));
  expect(screen.getByText(/当前播放头 00:01.3/)).toHaveTextContent(/锁定.*位置.*撤销/);
  expect(screen.queryByText(/服务端/)).toBeNull();
  expect(screen.getByRole("button", { name:"插入到播放头" })).toBeEnabled();
  expect(screen.getByRole("button", { name:"覆盖到播放头" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name:"插入到播放头" }));
  view.rerender(inspector(true));
  await chooseSelectValue(screen.getByRole("combobox", { name:"插入到播放头" }), "asset-2:segment-2");
  expect(onPreview).not.toHaveBeenCalled();
  playhead = 2.5;
  const startInput = screen.getByRole("spinbutton", { name:"源入点（秒）" });
  const endInput = screen.getByRole("spinbutton", { name:"源出点（秒）" });
  const apply = screen.getByRole("button", { name:"应用插入" });
  fireEvent.change(startInput, { target:{ value:"4.9" } });
  expect(apply).toBeDisabled();
  fireEvent.change(startInput, { target:{ value:"6.125" } });
  fireEvent.change(endInput, { target:{ value:"6.14" } });
  expect(apply).toBeDisabled();
  fireEvent.change(endInput, { target:{ value:"7.25" } });
  expect(onDraftChange).toHaveBeenCalledWith(true);
  fireEvent.click(screen.getByRole("button", { name:"来源" }));
  fireEvent.click(screen.getByRole("button", { name:"属性" }));
  expect(screen.getByRole("spinbutton", { name:"源入点（秒）" })).toHaveValue(6.125);
  fireEvent.click(screen.getByRole("button", { name:"应用插入" }));
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"InsertClipAtPlayhead", asset_id:"asset-2", segment_id:"segment-2", source_start_seconds:6.125, source_end_seconds:7.25, playhead_seconds:1.25 });
  fireEvent.click(screen.getByRole("button", { name:"添加片段" }));
  view.rerender(inspector(true));
  await chooseSelectValue(screen.getByRole("combobox", { name:"插在当前镜头之后" }), "asset-2:segment-2");
  expect(screen.getAllByText(/候选片段 · 同源片段 · 源 00:05\.0–00:08\.0/)).not.toHaveLength(0);
  expect(onPreview).toHaveBeenCalledWith({ operation_type:"InsertClip", clip_id:"clip-1", asset_id:"asset-2", segment_id:"segment-2", source_start_seconds:5 });
});

it("rereads the selected source range from the current timeline version", () => {
  const onPreview = vi.fn();
  const workspace = { task:{ id:"task-1", current_timeline_version_id:"timeline-v1" }, montage:{ clips:[clip], duration_seconds:3, graphic_overlays:[] }, subtitle_tracks:[], person_renders:[], person_render_capability:{ available:false, message:"", repair_action:null } } as unknown as CreationTaskWorkspace;
  const renderInspector = (value: CreationTaskMontageClip, versionId: string) => <VideoClipInspector clip={value} index={0} count={1} taskId={workspace.task.id} versionId={versionId} subtitleTracks={workspace.subtitle_tracks} personRender={undefined} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={[value.id]} hasOutput={false} busy={false} onPreview={onPreview} onDraftChange={vi.fn()} onReplace={vi.fn()} candidates={[]} replacing={false} onPerson={vi.fn()} />;
  const view = render(renderInspector(clip, "timeline-v1"));
  fireEvent.click(screen.getByRole("button", { name:"来源" }));
  expect(screen.getByLabelText("镜头源素材预览").closest("[data-timeline-version]")).toHaveAttribute("data-timeline-version", "timeline-v1");
  expect(screen.getByText("原片起点").parentElement).toHaveTextContent("00:01.0");
  const located = vi.fn();
  window.addEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, located);
  try {
    fireEvent.click(screen.getByRole("button", { name:"查看素材" }));
    const nextClip = { ...clip, source_start_seconds: 1.5, source_end_seconds: 4.25, timeline_end_seconds: 2.75 };
    view.rerender(renderInspector(nextClip, "timeline-v2"));
    fireEvent.click(screen.getByRole("button", { name:"查看素材" }));
  } finally {
    window.removeEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, located);
  }
  expect(located.mock.calls.map(([event]) => event.detail)).toEqual([
    { kind:"material", label:"镜头 1 的原片", selection:{ scope:"asset", asset_id:clip.asset_id },
      source_window:{ start_ms:1000, end_ms:4000, preserve_audio:true } },
    { kind:"material", label:"镜头 1 的原片", selection:{ scope:"asset", asset_id:clip.asset_id },
      source_window:{ start_ms:1500, end_ms:4250, preserve_audio:true } },
  ]);
  expect(onPreview).not.toHaveBeenCalled();
  expect(screen.getByLabelText("镜头源素材预览").closest("[data-timeline-version]")).toHaveAttribute("data-timeline-version", "timeline-v2");
  expect(screen.getByText("原片起点").parentElement).toHaveTextContent("00:01.5");
  expect(screen.getByText("原片终点").parentElement).toHaveTextContent("00:04.3");
  expect(screen.getByText("成片区间").parentElement).toHaveTextContent("00:00.0 – 00:02.8");
});

it("requires an explicit overwrite end before submitting a playhead overwrite", async () => {
  const onPreview = vi.fn();
  const candidate = {
    asset_id: "asset-2", segment_id: "segment-2", file_name: "候选片段",
    description: "同源片段", start_seconds: 5, end_seconds: 8, score: .8, reasons: [],
  };
  const workspace = { task:{ id:"task-1" }, montage:{ clips:[clip], duration_seconds:3, graphic_overlays:[] }, subtitle_tracks:[], person_renders:[], person_render_capability:{ available:false, message:"", repair_action:null } } as unknown as CreationTaskWorkspace;
  const inspector = (inserting = false) => <VideoClipInspector clip={clip} index={0} count={1} taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} subtitleTracks={workspace.subtitle_tracks} personRender={workspace.person_renders.find(item => item.id === clip.person_render_id)} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={workspace.montage!.clips.map(item => item.id)} hasOutput={Boolean(workspace.montage!.output_url)} busy={false} getPlayhead={() => 1.25} onPreview={onPreview} onDraftChange={() => {}} onReplace={() => {}} candidates={[candidate]} replacing={false} onPerson={() => {}} onAddSegment={() => {}} inserting={inserting} />;
  const view = render(inspector());
  fireEvent.click(screen.getByRole("button", { name:"覆盖到播放头" }));
  view.rerender(inspector(true));
  await chooseSelectValue(screen.getByRole("combobox", { name:"覆盖播放头区间" }), "asset-2:segment-2");
  const apply = screen.getByRole("button", { name:"应用覆盖" });
  expect(apply).toBeDisabled();
  fireEvent.change(screen.getByRole("spinbutton", { name:"源出点（秒）" }), { target:{ value:"6.5" } });
  fireEvent.change(screen.getByRole("spinbutton", { name:"覆盖结束（秒）" }), { target:{ value:"3.1" } });
  expect(apply).toBeDisabled();
  fireEvent.change(screen.getByRole("spinbutton", { name:"覆盖结束（秒）" }), { target:{ value:"2.75" } });
  expect(apply).toBeEnabled();
  fireEvent.click(apply);
  expect(onPreview).toHaveBeenCalledWith({ operation_type:"OverwriteClipAtPlayhead", asset_id:"asset-2", segment_id:"segment-2", source_start_seconds:5, source_end_seconds:6.5, playhead_seconds:1.25, overwrite_end_seconds:2.75 });
});

it("allows the same QuickEditor value to retry after its busy callback completes", () => {
  const onPreview = vi.fn();
  function Harness() {
    const [draft, setDraft] = useState(createVideoClipDraft(clip));
    const [busy, setBusy] = useState(false);
    return <><VideoClipQuickEditor clip={clip} index={0} busy={busy} draft={{ ...draft, start:1.5 }} onDraftStateChange={setDraft} onDraftChange={() => {}} onPreview={input => { onPreview(input); setBusy(true); }} onOpenDetails={() => {}} /><button type="button" onClick={() => setBusy(false)}>完成尝试</button></>;
  }
  render(<Harness />);
  const trim = screen.getByRole("spinbutton", { name:"镜头 1 快速裁剪起点" });
  const apply = screen.getByRole("button", { name:"应用裁剪" });
  fireEvent.blur(trim);
  expect(onPreview).not.toHaveBeenCalled();
  fireEvent.click(apply);
  expect(apply).toBeDisabled();
  fireEvent.click(apply);
  expect(onPreview).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name:"完成尝试" }));
  fireEvent.blur(trim);
  expect(onPreview).toHaveBeenCalledTimes(1);
  expect(apply).toBeEnabled();
  fireEvent.click(apply);
  expect(onPreview).toHaveBeenCalledTimes(2);
  expect(onPreview).toHaveBeenLastCalledWith({ operation_type:"TrimClip", clip_id:"clip-1", source_start_seconds:1.5 });
});
