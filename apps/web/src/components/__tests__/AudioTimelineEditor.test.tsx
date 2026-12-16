import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import type { CreationTaskWorkspace, TaskMediaJob, TimelineAudioTrack } from "@/lib/types";
import { cancelCreationTaskMediaJob, listenCreationTaskAudio, getCreationTaskMediaJob } from "@/lib/api";
import { AudioLevelMeter, AudioTimelineInspector, AudioTimelineTracks } from "../AudioTimelineEditor";
import { WorkspacePageContext, type WorkspacePageSlot } from "../workbench/context";

vi.mock("@/lib/api", async importOriginal => ({ ...(await importOriginal<typeof import("@/lib/api")>()), apiUrl:(value:string)=>value, importCreationTaskAudio:vi.fn(),listenCreationTaskAudio:vi.fn(),getCreationTaskMediaJob:vi.fn(), cancelCreationTaskMediaJob:vi.fn() }));
afterEach(()=>vi.unstubAllGlobals());
const track: TimelineAudioTrack={ id:"music",name:"音乐",role:"music",gain_db:0,muted:false,locked:false,duck_under_voice:true,
  clips:[{id:"clip",name:"背景音乐",source_ref:"artifacts/music",source_start_ms:1000,source_end_ms:3000,timeline_start_ms:4000,
    gain_db:0,muted:false,locked:false,fade_in_ms:0,fade_out_ms:0,denoise_db:0,gain_points:[],envelope_offset_ms:0,envelope_duration_ms:null}] };

it("measures real samples only while the audio element is playing", () => {
  class FakeAudioContext {
    destination = {};
    createAnalyser() {
      return { fftSize: 256, connect: vi.fn(), getByteTimeDomainData: (samples: Uint8Array) => samples.fill(255) };
    }
    createMediaElementSource() { return { connect: vi.fn() }; }
    resume() { return Promise.resolve(); }
  }
  const frames = new Map<number, FrameRequestCallback>();
  let nextFrame = 0;
  vi.stubGlobal("AudioContext", FakeAudioContext);
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { frames.set(++nextFrame, callback); return nextFrame; });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
  const audio = document.createElement("audio");
  let paused = true;
  Object.defineProperty(audio, "paused", { get: () => paused });
  render(<AudioLevelMeter audio={audio} />);
  expect(frames.size).toBe(0);
  paused = false;
  fireEvent.playing(audio);
  act(() => {
    const callback = frames.get(1);
    frames.delete(1);
    callback?.(0);
  });
  const meter = screen.getByRole("meter", { name: "试听音量表" });
  expect(meter).toHaveAttribute("aria-valuenow", "1");
  expect(frames.size).toBe(1);
  paused = true;
  fireEvent.pause(audio);
  expect(meter).toHaveAttribute("aria-valuenow", "0");
  expect(frames.size).toBe(0);
});

it("selects an actual audio range and keeps solo in listening requests",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>new Response(JSON.stringify({peaks:[.1,.5,.8,.4],seconds_per_peak:1}))));
  vi.mocked(listenCreationTaskAudio).mockResolvedValue({audio_url:"/preview.wav"});
  const workspace={task:{id:"task",current_timeline_version_id:"version"},montage:{duration_seconds:10,audio_timeline:{format_version:1,tracks:[track]}}} as unknown as CreationTaskWorkspace;
  const select=vi.fn(),preview=vi.fn(),position=vi.fn();
  render(<AudioTimelineTracks taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} audioTimeline={workspace.montage!.audio_timeline!} durationSeconds={workspace.montage!.duration_seconds} selectedId={null} onSelect={select} onListenPosition={position} onPreview={preview} busy={false} />);
  fireEvent.click(screen.getByRole("button",{name:"选择音频：背景音乐"}));
  expect(select).toHaveBeenCalledWith("clip",4);
  fireEvent.click(screen.getByRole("button",{name:"独听音乐"}));
  fireEvent.click(screen.getByRole("button",{name:"音频工具"}));
  fireEvent.click(screen.getByRole("button",{name:"试听独听轨道"}));
  await waitFor(()=>expect(listenCreationTaskAudio).toHaveBeenCalledWith("task",{base_version_id:"version",start_seconds:4,end_seconds:6,solo_track_ids:["music"]}));
  expect(preview).not.toHaveBeenCalled();
  expect(screen.getByLabelText("选区音频试听")).toHaveAttribute("src","/preview.wav");
  fireEvent.timeUpdate(screen.getByLabelText("选区音频试听"),{target:{currentTime:.5}});
  expect(position).toHaveBeenCalledWith(4.5);
});

it("clears audition on close and when a cached workspace becomes inactive", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ peaks: [.2, .7], seconds_per_peak: 1 }))));
  let resolveListen!: (result: { audio_url: string }) => void;
  vi.mocked(listenCreationTaskAudio).mockImplementationOnce(() => new Promise(resolve => { resolveListen = resolve; }));
  const view: WorkspacePageSlot = { id: "task", href: "/tasks/task", active: true, updateShell: vi.fn(), viewState: new Map() };
  const display = (active: boolean) => <WorkspacePageContext.Provider value={{ ...view, active }}>
    <AudioTimelineTracks taskId="task" versionId="version" audioTimeline={{ format_version: 1, tracks: [track] }}
      durationSeconds={10} selectedId={null} onSelect={vi.fn()} onPreview={vi.fn()} busy={false} />
  </WorkspacePageContext.Provider>;
  const { rerender } = render(display(true));
  const solo = screen.getByRole("button", { name: "独听音乐" });
  const tools = screen.getByRole("button", { name: "音频工具" });
  fireEvent.click(solo);
  fireEvent.click(tools);
  fireEvent.click(screen.getByRole("button", { name: "试听独听轨道" }));
  fireEvent.keyDown(document, { key: "Escape" });
  expect(solo).toHaveAttribute("aria-pressed", "false");
  await act(async () => resolveListen({ audio_url: "/late.wav" }));
  fireEvent.click(tools);
  expect(screen.getByRole("button", { name: "试听混音" })).toBeEnabled();
  expect(screen.queryByLabelText("选区音频试听")).not.toBeInTheDocument();

  fireEvent.click(solo);
  rerender(display(false));
  rerender(display(true));
  expect(solo).toHaveAttribute("aria-pressed", "false");
  expect(screen.queryByRole("dialog", { name: "音频工具" })).not.toBeInTheDocument();
});

it("does not apply a previous audition cancellation to a newly opened audition", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ peaks: [.2, .7], seconds_per_peak: 1 }))));
  const original = { job_id: "first", result_kind: "audio_listen", base_version_id: "version", status: "running" } as TaskMediaJob;
  let finishCancel!: (result: TaskMediaJob) => void;
  let finishListen!: (result: { audio_url: string }) => void;
  vi.mocked(cancelCreationTaskMediaJob).mockImplementationOnce(() => new Promise(resolve => { finishCancel = resolve; }));
  vi.mocked(listenCreationTaskAudio).mockResolvedValueOnce(original)
    .mockImplementationOnce(() => new Promise(resolve => { finishListen = resolve; }));
  render(<AudioTimelineTracks taskId="task" versionId="version" audioTimeline={{ format_version: 1, tracks: [track] }}
    durationSeconds={10} selectedId={null} onSelect={vi.fn()} onPreview={vi.fn()} busy={false} />);
  const tools = screen.getByRole("button", { name: "音频工具" });
  fireEvent.click(tools);
  fireEvent.click(screen.getByRole("button", { name: "试听混音" }));
  fireEvent.click(await screen.findByRole("button", { name: "取消试听" }));
  expect(cancelCreationTaskMediaJob).toHaveBeenCalledWith("task", "first");
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.click(tools);
  fireEvent.click(screen.getByRole("button", { name: "试听混音" }));
  await act(async () => finishCancel({ ...original, status: "cancelled" }));
  await act(async () => finishListen({ audio_url: "/current.wav" }));
  expect(await screen.findByLabelText("选区音频试听")).toHaveAttribute("src", "/current.wav");
});

it("saves track mute through the existing versioned edit and respects track locks", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ peaks: [.2, .7], seconds_per_peak: 1 }))));
  const onPreview = vi.fn();
  const display = (target: TimelineAudioTrack) => <AudioTimelineTracks taskId="task" versionId="version"
    audioTimeline={{ format_version: 1, tracks: [target] }} durationSeconds={10}
    selectedId={null} onSelect={vi.fn()} onPreview={onPreview} busy={false} />;
  const { rerender } = render(display(track));
  const mute = screen.getByRole("button", { name: "静音音乐" });
  expect(mute).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(mute);
  expect(onPreview).toHaveBeenCalledWith({ base_version_id: "version", action: "track", target_id: "music", values: { muted: true } });
  rerender(display({ ...track, muted: true, locked: true }));
  expect(mute).toHaveAttribute("aria-pressed", "true");
  expect(mute).toBeDisabled();
  await waitFor(() => expect(screen.getByRole("button", { name: "选择音频：背景音乐" }).querySelector("svg")).not.toBeNull());
});

it("sends an exact gain submission without changing the source range",()=>{
  const preview=vi.fn();
  render(<AudioTimelineInspector track={track} clip={track.clips[0]} versionId="version" playhead={5} busy={false} onPreview={preview} onDraftChange={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("音量（dB）"),{target:{value:"-12"}});
  fireEvent.click(screen.getByRole("button",{name:"保存音频草稿"}));
  expect(preview).toHaveBeenCalledWith({base_version_id:"version",target_id:"clip",action:"update",values:{gain_db:-12}});
  expect(track.clips[0].source_start_ms).toBe(1000);
});

it("reads the saved rate and submits an absolute speed for just the selected clip", () => {
  const preview = vi.fn();
  const clip = { ...track.clips[0], playback_rate: 1.25 };
  const { rerender } = render(<AudioTimelineInspector track={track} clip={clip} versionId="version" playhead={4}
    busy={false} onPreview={preview} onDraftChange={vi.fn()} />);
  const speed = screen.getByRole<HTMLInputElement>("spinbutton", { name: "倍速（相对原音频）" });
  expect(speed).toHaveValue(1.25);
  fireEvent.change(speed, { target: { value: "5" } });
  fireEvent.blur(speed);
  expect(preview).not.toHaveBeenCalled();
  fireEvent.change(speed, { target: { value: "2" } });
  fireEvent.blur(speed);
  expect(preview).toHaveBeenCalledExactlyOnceWith({
    base_version_id: "version", target_id: "clip", action: "update", values: { playback_rate: 2 },
  });
  rerender(<AudioTimelineInspector track={track} clip={{ ...clip, playback_rate: 2, source_end_ms: 3001 }} versionId="new-version"
    playhead={4} busy={false} onPreview={preview} onDraftChange={vi.fn()} />);
  expect(screen.getByText("4.000–5.000 秒 · 音乐")).toBeVisible();
  expect(screen.getByRole("spinbutton", { name: "倍速（相对原音频）" })).toHaveValue(2);
  fireEvent.click(screen.getByRole("button", { name: "复制到后方" }));
  expect(preview).toHaveBeenLastCalledWith({
    base_version_id: "new-version", target_id: "clip", action: "duplicate", values: { timeline_start_ms: 5000 },
  });
});

it.each([
  ["时间线起点（秒）", "0.967", "timeline_start_ms", 967],
  ["源音频终点（秒）", "0.233", "source_end_ms", 233],
  ["源音频起点（秒）", "1.001", "source_start_ms", 1001],
])("submits %s in integer milliseconds", (label, seconds, key, milliseconds) => {
  const preview = vi.fn();
  const clip = { ...track.clips[0], source_start_ms: 0, source_end_ms: 3000, timeline_start_ms: 960 };
  render(<AudioTimelineInspector track={track} clip={clip} versionId="version" playhead={0}
    busy={false} onPreview={preview} onDraftChange={vi.fn()} />);
  expect(screen.getByText("0.960–3.960 秒 · 音乐")).toBeVisible();
  const input = screen.getByRole<HTMLInputElement>("spinbutton", { name: label });
  input.focus();
  fireEvent.change(input, { target: { value: seconds } });
  expect(input.checkValidity()).toBe(true);
  fireEvent.blur(input);
  expect(preview).toHaveBeenCalledExactlyOnceWith({
    base_version_id: "version", target_id: "clip", action: "update", values: { [key]: milliseconds },
  });
});

it.each(["clip", "track"])("keeps %s gain controls synchronized and submits only after leaving the slider", async target => {
  const preview = vi.fn();
  const user = userEvent.setup();
  render(<AudioTimelineInspector track={track} clip={target === "clip" ? track.clips[0] : null} versionId="version" playhead={5} busy={false} onPreview={preview} onDraftChange={vi.fn()} />);
  const slider = screen.getByRole("slider", { name: "音量调节（dB）" });
  const precise = screen.getByRole("spinbutton", { name: "音量（dB）" });
  await user.tab();
  expect(slider).toHaveFocus();
  for (const gain of [-20, -18, -12]) fireEvent.change(slider, { target: { value: String(gain) } });
  expect(precise).toHaveValue(-12);
  expect(slider).toHaveAttribute("aria-valuetext", "-12 dB");
  expect(preview).not.toHaveBeenCalled();
  await user.tab();
  expect(precise).toHaveFocus();
  expect(preview).toHaveBeenCalledExactlyOnceWith({ base_version_id: "version", target_id: target === "clip" ? "clip" : "music", action: target === "clip" ? "update" : "track", values: { gain_db: -12 } });
  fireEvent.change(precise, { target: { value: "-6" } });
  expect(slider).toHaveValue("-6");
});

it.each(["busy", "track-locked", "clip-locked"])("disables both gain controls and pending blur submission when %s", state => {
  const preview = vi.fn();
  const props = { track, clip: track.clips[0], versionId: "version", playhead: 5, busy: false, onPreview: preview, onDraftChange: vi.fn() };
  const { rerender } = render(<AudioTimelineInspector {...props} />);
  const slider = screen.getByRole("slider", { name: "音量调节（dB）" });
  fireEvent.change(slider, { target: { value: "-9" } });
  rerender(<AudioTimelineInspector {...props} busy={state === "busy"} track={{ ...track, locked: state === "track-locked" }} clip={{ ...track.clips[0], locked: state === "clip-locked" }} />);
  expect(slider).toBeDisabled();
  expect(screen.getByRole("spinbutton", { name: "音量（dB）" })).toBeDisabled();
  fireEvent.blur(slider);
  expect(preview).not.toHaveBeenCalled();
});

it("does not present a late mix after the selected audio changes", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ peaks: [.1, .5], seconds_per_peak: 1 }))));
  let finish!: (value: { audio_url: string }) => void;
  vi.mocked(listenCreationTaskAudio).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  const workspace = { task: { id: "task", current_timeline_version_id: "version" }, montage: { duration_seconds: 10, audio_timeline: { format_version: 1, tracks: [track] } } } as unknown as CreationTaskWorkspace;
  const props = { taskId: workspace.task.id, versionId: workspace.task.current_timeline_version_id, audioTimeline: workspace.montage!.audio_timeline!, durationSeconds: workspace.montage!.duration_seconds, onSelect: vi.fn(), onPreview: vi.fn(), busy: false };
  const { rerender } = render(<AudioTimelineTracks {...props} selectedId="clip" />);
  fireEvent.click(screen.getByRole("button", { name: "音频工具" }));
  fireEvent.click(screen.getByRole("button", { name: "试听混音" }));
  rerender(<AudioTimelineTracks {...props} selectedId="music" />);
  await act(async () => finish({ audio_url: "/old-mix.wav" }));
  expect(screen.queryByLabelText("选区音频试听")).not.toBeInTheDocument();
});

it("clears the old waveform while a changed source is being read", async () => {
  const fetchWave = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ peaks: [.1, .5], seconds_per_peak: 1 }))).mockReturnValueOnce(new Promise(() => {}));
  vi.stubGlobal("fetch", fetchWave);
  const workspace = { task: { id: "task", current_timeline_version_id: "version" }, montage: { duration_seconds: 10, audio_timeline: { format_version: 1, tracks: [track] } } } as unknown as CreationTaskWorkspace;
  const props = { onSelect: vi.fn(), onPreview: vi.fn(), busy: false, selectedId: "clip" };
  const { rerender } = render(<AudioTimelineTracks {...props} taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} audioTimeline={workspace.montage!.audio_timeline!} durationSeconds={workspace.montage!.duration_seconds} />);
  await waitFor(() => expect(screen.getByRole("button", { name: "选择音频：背景音乐" }).querySelector("svg")).not.toBeNull());
  const changed = { ...workspace, montage: { ...workspace.montage!, audio_timeline: { format_version: 1 as const, tracks: [{ ...track, clips: [{ ...track.clips[0], source_ref: "artifacts/new-music" }] }] } } };
  rerender(<AudioTimelineTracks {...props} taskId={changed.task.id} versionId={changed.task.current_timeline_version_id} audioTimeline={changed.montage.audio_timeline} durationSeconds={changed.montage.duration_seconds} />);
  expect(screen.getByText("读取波形…")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "选择音频：背景音乐" }).querySelector("svg")).toBeNull();
});

it("keeps one audio controller when shared tracks place the subtitle before import and listening tools", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ peaks: [.1, .5], seconds_per_peak: 1 }))));
  vi.mocked(listenCreationTaskAudio).mockResolvedValue({ audio_url: "/shared-preview.wav" });
  const workspace = { task: { id: "task", current_timeline_version_id: "version" }, montage: { duration_seconds: 10,
    audio_timeline: { format_version: 1, tracks: [track] } } } as unknown as CreationTaskWorkspace;
  render(<AudioTimelineTracks taskId={workspace.task.id} versionId={workspace.task.current_timeline_version_id} audioTimeline={workspace.montage!.audio_timeline!} durationSeconds={workspace.montage!.duration_seconds} selectedId={null} onSelect={vi.fn()} onPreview={vi.fn()} busy={false}
    sharedTimeScale subtitleTrack={<button type="button" aria-label="定位测试字幕">测试字幕</button>} />);

  const audioClip = screen.getByRole("button", { name: "选择音频：背景音乐" });
  const subtitle = screen.getByRole("button", { name: "定位测试字幕" });
  expect(screen.queryByRole("group", { name: "音频导入与试听" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "音频工具" }));
  const tools = screen.getByRole("group", { name: "音频导入与试听" });
  expect(audioClip.compareDocumentPosition(subtitle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await waitFor(() => expect(tools).toBeVisible());
  expect(screen.getAllByLabelText("试听起点")).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "导入音频" })).toHaveLength(1);

  fireEvent.click(audioClip);
  fireEvent.click(screen.getByRole("button", { name: "独听音乐" }));
  fireEvent.click(screen.getByRole("button", { name: "音频工具" }));
  fireEvent.change(screen.getByLabelText("试听起点"), { target: { value: "4.5" } });
  fireEvent.click(subtitle);
  fireEvent.click(screen.getByRole("button", { name: "音频工具" }));
  expect(screen.getByLabelText("试听起点")).toHaveValue(4.5);
  fireEvent.click(screen.getByRole("button", { name: "试听混音" }));
  await waitFor(() => expect(listenCreationTaskAudio).toHaveBeenLastCalledWith("task", {
    base_version_id: "version", start_seconds: 4.5, end_seconds: 6, solo_track_ids: [],
  }));
  expect(await screen.findByLabelText("选区音频试听")).toHaveAttribute("src", "/shared-preview.wav");
});

it("uses an existing import track and requires a new choice when that track disappears",()=>{
  const original={...track,id:"field-recording",name:"现场原声",role:"original" as const,clips:[]};
  const props={taskId:"task",versionId:"version",durationSeconds:5,selectedId:null,onSelect:vi.fn(),onPreview:vi.fn(),busy:false};
  const view=render(<AudioTimelineTracks {...props} audioTimeline={{format_version:1,tracks:[original]}}/>);
  fireEvent.click(screen.getByRole("button",{name:"音频工具"}));
  expect(screen.getByRole("combobox",{name:"音频导入轨道"})).toHaveTextContent("现场原声");
  expect(screen.getByRole("button",{name:"导入音频"})).toBeEnabled();
  view.rerender(<AudioTimelineTracks {...props} audioTimeline={{format_version:1,tracks:[{...original,id:"new-recording"}]}}/>);
  expect(screen.getByRole("combobox",{name:"音频导入轨道"})).toHaveTextContent("选择导入轨道");
  expect(screen.getByRole("button",{name:"导入音频"})).toBeDisabled();
});


it("separates the source name from waveform failure and rereads only the original job", async () => {
  const rawFailure = "TRACE_WAVEFORM_JOB_PRIVATE";
  const failed = { job_id:"wave-original", result_kind:"waveform", base_version_id:"version", status:"failed", result:null, failure_reason:rawFailure, repair_action:null } as import("@/lib/types").TaskMediaJob;
  const fetcher=vi.fn(async()=>new Response(JSON.stringify(failed)));
  vi.stubGlobal("fetch",fetcher);
  vi.mocked(getCreationTaskMediaJob).mockResolvedValue({...failed,status:"succeeded",result:{peaks:[.1,.5],seconds_per_peak:1}});
  const onSelect = vi.fn();
  const props = { taskId:"task", versionId:"version", durationSeconds:10, onSelect, onPreview:vi.fn(), busy:false,
    audioTimeline:{format_version:1 as const,tracks:[{...track,clips:[{...track.clips[0],name:"当前配音"}]}]} };
  const { rerender } = render(<AudioTimelineTracks {...props} selectedId={null}/>);
  expect(await screen.findByRole("status",{name:"波形不可用"})).toHaveTextContent("波形不可用");
  expect(screen.queryByTitle(rawFailure)).not.toBeInTheDocument();
  const selection=screen.getByRole("button",{name:"选择音频：当前配音"});
  expect(selection).toHaveTextContent("当前配音");
  expect(screen.queryByRole("button",{name:"查看波形问题：当前配音"})).not.toBeInTheDocument();
  fireEvent.click(selection);
  expect(onSelect).toHaveBeenCalledWith("clip",4);
  rerender(<AudioTimelineTracks {...props} selectedId="clip"/>);
  const problem=screen.getByRole("button",{name:"查看波形问题：当前配音"});
  expect(selection.contains(problem)).toBe(false);
  fireEvent.click(problem);
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取波形，当前音轨仍保留。");
  expect(screen.queryByText(rawFailure)).not.toBeInTheDocument();
  expect(onSelect).toHaveBeenCalledTimes(1);
  rerender(<AudioTimelineTracks {...props} selectedId="music"/>);
  expect(screen.queryByRole("dialog",{name:"波形未加载"})).not.toBeInTheDocument();
  rerender(<AudioTimelineTracks {...props} selectedId="clip"/>);
  expect(screen.queryByRole("dialog",{name:"波形未加载"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button",{name:"查看波形问题：当前配音"}));
  fireEvent.click(screen.getByRole("button",{name:"重新读取波形"}));
  await waitFor(()=>expect(selection.querySelector("svg")).not.toBeNull());
  expect(getCreationTaskMediaJob).toHaveBeenCalledWith("task","wave-original",expect.any(AbortSignal));
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button",{name:"查看波形问题：当前配音"})).not.toBeInTheDocument();
});

it("shows a safe waveform read failure without offering an unbound resubmission", async () => {
  const rawFailure = "TRACE_WAVEFORM_READ_PRIVATE";
  vi.stubGlobal("fetch",vi.fn(async()=>new Response(JSON.stringify({detail:rawFailure}), {status:503})));
  render(<AudioTimelineTracks taskId="task" versionId="version" durationSeconds={10} audioTimeline={{format_version:1,tracks:[track]}} selectedId="clip" onSelect={vi.fn()} onPreview={vi.fn()} busy={false}/>);
  fireEvent.click(await screen.findByRole("button",{name:"查看波形问题：背景音乐"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取波形，当前音轨仍保留。");
  expect(screen.getByRole("status",{name:"波形不可用"})).toHaveTextContent("波形不可用");
  expect(screen.queryByText(rawFailure)).not.toBeInTheDocument();
  expect(screen.queryByTitle(rawFailure)).not.toBeInTheDocument();
  expect(screen.queryByRole("button",{name:"重新读取波形"})).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "检查本机媒体准备" })).toHaveAttribute("href", "/settings");
});
