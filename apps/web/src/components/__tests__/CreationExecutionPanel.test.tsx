import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CreationExecutionPreview, CreationExecutionStatus } from "@/lib/types";
import type { VideoTemplateSettings } from "@/lib/types/templates";
import { CreationExecutionPanel } from "../creation-task/CreationExecutionPanel";
afterEach(() => vi.unstubAllGlobals());

const waitingReason = "故事板仍有镜头等待确认；确认后点击继续制作。";
const internal = "PRIVATE_FIXTURE_92";
type JobStatus = NonNullable<CreationExecutionStatus["job"]>["status"];

function execution(status: JobStatus, failureReason: string): CreationExecutionStatus {
  return {
    task_id: "task-1",
    job: {
      id: `job-${internal}`, kind: "creation_task_execution", status, progress: 66,
      failure_reason: failureReason, impact: "当前制作未完成，上游产物保留。", repair_action: `后台原文 ${internal}`,
    },
    stages: [
      { stage: "narration", status: "reused", reason: `/tmp/${internal}.wav`, at: "2026-10-18T06:55:13Z" },
      { stage: `future_${internal}`, status: "unrecognized", reason: `unexpected ${internal}`, at: "2026-10-18T06:56:13Z" },
    ], current_stage: "montage_plan",
    waiting_reason: status === "queued" ? waitingReason : null,
    status_updated_at: "2026-10-18T06:57:13Z",
    video_ready: false, cover_status: "pending", cover_message: null,
  };
}

function panel(compact: boolean, status: JobStatus, failureReason: string) {
  return <CreationExecutionPanel taskStage="narration" taskReason={null}
    voice={null} availableVoices={[]} preview={null} execution={execution(status, failureReason)}
    busy={false} compact={compact} onStart={vi.fn()} onResume={vi.fn()}
    onCancel={vi.fn()} onOpenMontage={vi.fn()} />;
}

it("shows the verified subtitle preparation in the tray and production details", async () => {
  const user = userEvent.setup();
  const waiting: CreationExecutionStatus = { ...execution("interrupted", "当前作品需要准备 1 层图文与字幕，准备好后可继续制作。"),
    current_stage: "render" };
  const preview: CreationExecutionPreview = {
    task_id: "task-1", script_id: "script-1", script_title: "已确认文案",
    script_updated_at: "2026-10-26T00:00:00Z", script_sections_total_count: 0, script_sections_loaded: false,
    plan_id: "plan-1", narration_source: null, input_digest: "digest-1",
    render_specification: { width_px: 1920, height_px: 1080, profile: { status: "unknown" } },
    picture_preparation: { timeline_version_id: `timeline-${internal}`, overlay_count: 1 },
    requirements: { aspect_ratio: "16:9", duration_target_seconds: 30, presenter_share_target: 0,
      lipsync_quality: "fast", selected_voice: null, can_continue: true, continuation_blocker: null, template_settings: {} },
  };
  const view = (status: CreationExecutionStatus) => <CreationExecutionPanel taskStage="montage" taskReason={null}
    voice={null} availableVoices={[]} preview={preview} execution={status} busy={false} compact
    onStart={vi.fn()} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />;
  const { rerender } = render(view(waiting));
  const summary = screen.getByRole("region", { name: "制作状态" });
  expect(summary).toHaveTextContent("等待设备准备");
  expect(summary).toHaveTextContent("请先完成 1 层图文与字幕的设备准备，再继续制作。");
  await user.click(within(summary).getByRole("button", { name: "查看制作详情" }));
  const details = await screen.findByRole("dialog", { name: "制作文案与要求" });
  expect(within(details).getByRole("link", { name: "查看设备准备" }))
    .toHaveAttribute("href", "/settings?section=runtime&task_id=task-1");
  await user.click(within(details).getByText("步骤与后台记录"));
  const queue = within(details).getByLabelText("制作安排状态");
  expect(queue).toHaveTextContent("请先完成 1 层图文与字幕的设备准备，再继续制作。");
  expect(details).not.toHaveTextContent("暂未提供等待原因");
  expect(document.body).not.toHaveTextContent(internal);
  expect(document.body).not.toHaveTextContent(waiting.job!.failure_reason!);

  rerender(view({ ...waiting, waiting_reason: "当前任务授权已变化，请核对权限。" }));
  expect(queue).toHaveTextContent("当前任务授权已变化，请核对权限。");
  expect(queue).not.toHaveTextContent("图文与字幕");
});

it("uses the saved edit length with the pinned template in finished work without an execution preview", () => {
  const settings: VideoTemplateSettings = {
    kind: "composition", language: "en-US", aspect_ratio: "16:9", duration_target_seconds: 6, voice: null,
    style_instruction: "", fit_mode: "fit", subtitle_style: {},
    composition_timing: {
      duration_frames: 120, cut_frames: [30, 78], sound_cues: [{ role: "effect", start_ms: 1300, duration_ms: 300 }],
    },
  };
  const completed = { ...execution("succeeded", ""), video_ready: true };
  function review(templateSettings: VideoTemplateSettings, durationSeconds?: number) {
    return <CreationExecutionPanel taskStage="review" taskReason={null} voice={null} availableVoices={[]}
      template={{ template_id: "fixed-template", template_version: 1, template_settings: templateSettings }}
      compositionDurationSeconds={durationSeconds} preview={null} execution={completed} busy={false}
      onStart={vi.fn()} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />;
  }
  const view = render(review(settings, 3));
  const timing = within(screen.getByRole("region", { name: "模板来源 · 第1版参考节奏" }));
  expect(timing.getByText("4.000 秒 · 120 帧")).toBeVisible();
  expect(timing.getByText("3.000 秒 · 90 帧")).toBeVisible();
  expect(timing.getByText("0.767 秒 · 第 23 帧")).toBeVisible();
  expect(timing.getByText("音效 0.967–1.200 秒")).toBeVisible();
  view.rerender(review(settings));
  expect(timing.getByText("1.000 秒 · 第 30 帧")).toBeVisible();
  expect(timing.getByText("2.600 秒 · 第 78 帧")).toBeVisible();
  expect(timing.getByText("音效 1.300–1.600 秒")).toBeVisible();
  expect(timing.getByText(/切开镜头.*导入音频/)).toBeVisible();
  view.rerender(review({ ...settings, composition_timing: undefined }));
  expect(screen.queryByRole("region", { name: /参考节奏/ })).not.toBeInTheDocument();
  expect(screen.getByText("成片已生成，等待检查")).toBeVisible();
});

it("keeps the video ready while details distinguish pending background records from production", async () => {
  const user = userEvent.setup();
  const completed = {
    ...execution("succeeded", ""), current_stage: null, video_ready: true,
    media_queue: {
      status: "pending" as const, pending_count: 2, pending_operations: ["audio_waveform"],
      pending_with_device_request_count: 1, pending_without_device_request_count: 1,
    },
  };
  render(<CreationExecutionPanel taskStage="review" taskReason={null} voice={null} availableVoices={[]}
    preview={null} execution={completed} busy={false} compact onStart={vi.fn()} onResume={vi.fn()}
    onCancel={vi.fn()} onOpenMontage={vi.fn()} />);

  await user.click(screen.getByRole("button", { name: "查看制作详情" }));
  const dialog = await screen.findByRole("dialog", { name: "制作文案与要求" });
  const detail = within(dialog).getByText("音频波形尚未准备好。");
  expect(detail).not.toBeVisible();
  expect(dialog).not.toHaveTextContent(/待结清|设备请求|audio_waveform/);
  await user.click(within(dialog).getByText("步骤与后台记录"));
  expect(detail).toBeVisible();
  expect(dialog).not.toHaveTextContent(/待结清|设备请求|audio_waveform/);
  expect(within(dialog).getByText("成片已生成，等待检查")).toBeVisible();
  expect(within(dialog).queryByText(/后台制作中|成片产物需要检查/)).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "停止制作" })).not.toBeInTheDocument();
});

it.each([true, false])("uses original-media requirements with no script or voice, can_continue=%s", async canContinue => {
  const onStart = vi.fn();
  const source = { asset_id: "source", asset_updated_at: "2026-11-09", source_ref: "workspace://source.mp4",
    source_start_seconds: 0, source_end_seconds: 16.5, aspect_ratio: "16:9" as const, preserve_audio: true,
    source_windows: [{ start_ms: 0, end_ms: 4000 }, { start_ms: 12000, end_ms: 16500 }],
    file_signature: { size_bytes: "100", mtime_ns: "1", ctime_ns: "1", inode: "1" } };
  const preview: CreationExecutionPreview = { task_id: "source-task", script_id: null, script_title: "",
    script_updated_at: null, script_sections_total_count: 0, script_sections_loaded: false, plan_id: "source-plan",
    narration_source: null, input_digest: "source-digest", requirements: { aspect_ratio: "16:9",
      duration_target_seconds: 8.5, presenter_share_target: 0, lipsync_quality: "fast", selected_voice: null,
      can_continue: canContinue, continuation_blocker: canContinue ? null : `未识别的阻断 ${internal}`, template_settings: {} } };
  render(<CreationExecutionPanel taskStage="montage" taskReason={null} sourceMedia={source}
    voice={null} availableVoices={[]} preview={preview} execution={null} busy={false}
    onStart={onStart} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />);
  expect(screen.getByText("保留原声")).toBeVisible();
  expect(screen.getByText("沿用原片 0–4 秒、12–16.5 秒的当前剪辑。")).toBeVisible();
  expect(screen.queryByText(/这次使用的文案|声音：尚未选择/)).not.toBeInTheDocument();
  const start = screen.getByRole("button", { name: canContinue ? "生成当前剪辑成片" : "暂不能开始制作" });
  if (canContinue) { await userEvent.click(start); expect(onStart).toHaveBeenCalledOnce(); }
  else {
    expect(start).toBeDisabled();
    expect(screen.getByText("暂不能开始制作，请重新核对原片和制作要求。")).toBeVisible();
    expect(document.body).not.toHaveTextContent(internal);
    expect(onStart).not.toHaveBeenCalled();
  }
});

type RenderProfile = NonNullable<CreationExecutionPreview["render_specification"]>["profile"];

const renderProfileCases: Array<[RenderProfile, string, string | null, number?]> = [
  [{ status: "verified", max_width_px: 1280, max_height_px: 720 },
    "目标画幅超出已保存的设备档上限。", "长边 1280、短边 720"],
  [{ status: "verified", max_width_px: 1920, max_height_px: 1080 },
    "目标画幅在已保存的设备档上限内。", "长边 1920、短边 1080"],
  [{ status: "verified", max_width_px: 1080, max_height_px: 1920 },
    "目标画幅在已保存的设备档上限内。", "长边 1920、短边 1080"],
  [{ status: "verified", max_width_px: 720, max_height_px: 1920 },
    "目标画幅超出已保存的设备档上限。", "长边 1920、短边 720"],
  [{ status: "verified", max_width_px: 1080, max_height_px: 1920 },
    "目标画幅超出已保存的设备档上限。", "宽 1080、高 1920", 20],
  [{ status: "missing" }, "这台设备尚未保存准备档。", null],
  [{ status: "stale" }, "已保存设备档与当前设备或画面工具不再匹配，或工具暂不可核对。", null],
  [{ status: "unknown" }, "暂不能核实适用于这次制作的画幅上限。", null],
];

it.each(renderProfileCases)("shows production canvas facts for saved profile %j", async (profile, message, limit, presenterShare = 0) => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const onStart = vi.fn();
  const preview: CreationExecutionPreview = {
    task_id: "task-1", script_id: "script-1", script_title: "已确认文案",
    script_updated_at: "2026-11-09", script_sections_total_count: 1, script_sections_loaded: false,
    plan_id: "plan-1", narration_source: null, input_digest: "digest-1",
    render_specification: { width_px: 1920, height_px: 1080, profile },
    requirements: { aspect_ratio: "16:9", duration_target_seconds: 2, presenter_share_target: presenterShare,
      lipsync_quality: "fast", selected_voice: "voice-1", can_continue: true,
      continuation_blocker: null, template_settings: {} },
  };
  render(<CreationExecutionPanel taskStage="montage" taskReason={null} voice={null}
    availableVoices={[]} preview={preview} execution={null} busy={false} compact
    onStart={onStart} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />);

  await userEvent.click(screen.getByRole("button", { name: "核对制作要求" }));
  const dialog = within(screen.getByRole("dialog", { name: "制作文案与要求" }));
  expect(dialog.getByText("目标成片画幅 1920 × 1080 像素")).toBeVisible();
  expect(dialog.getByText(text => text.startsWith(message))).toBeVisible();
  if (limit) {
    expect(dialog.getByText(`已核对的画幅上限 ${limit} 像素`)).toBeVisible();
    expect(dialog.getByText(/制作仍需核对其他资源与执行条件/)).toBeVisible();
  } else {
    expect(dialog.queryByText(/已核对的画幅上限/)).not.toBeInTheDocument();
  }
  expect(dialog.getByRole("link", { name: "查看设备准备" })).toHaveAttribute("href", "/settings?section=runtime&task_id=task-1");
  expect(dialog.getByRole("button", { name: "确认以上文案和要求，开始制作" })).toBeEnabled();
  expect(fetch).not.toHaveBeenCalled();
  expect(onStart).not.toHaveBeenCalled();
});

it("shows only the matched voice version and readable template settings", async () => {
  const profileId = `voice-${internal}`, version = `v-${internal}`;
  const voice = { profile_id: profileId, version } as NonNullable<Parameters<typeof CreationExecutionPanel>[0]["voice"]>;
  const option = { profile_id: profileId, version, person_display_name: "演示旁白", language: "zh" as const,
    model_id: `model-${internal}`, runnable: true, runnable_reason: null };
  const preview: CreationExecutionPreview = {
    task_id: "task-1", script_id: "script-1", script_title: "确认文案", script_updated_at: "2026-11-09",
    script_sections_total_count: 1, script_sections_loaded: false, plan_id: "plan-1", narration_source: null, input_digest: "digest-1",
    requirements: { aspect_ratio: "16:9", duration_target_seconds: 2, presenter_share_target: 0, lipsync_quality: "fast",
      selected_voice: profileId, can_continue: true, continuation_blocker: null,
      template_settings: { fit_mode: "fit", subtitle_style: { position: "top", font_size: 36, internal }, [internal]: internal } },
  };
  const props = { taskStage: "montage" as const, taskReason: null, voice, preview, execution: null, busy: false,
    onStart: vi.fn(), onResume: vi.fn(), onCancel: vi.fn(), onOpenMontage: vi.fn() };
  const view = render(<CreationExecutionPanel {...props} availableVoices={[option]} />);
  expect(screen.getByText(/声音：演示旁白 · 已核对固定版本/)).toBeVisible();
  expect(document.body).not.toHaveTextContent(internal);
  await userEvent.click(screen.getByText("查看模板中的具体设置"));
  expect(screen.getByText("完整显示")).toBeVisible();
  expect(screen.getByText("居上 · 字号 36")).toBeVisible();
  expect(document.body).not.toHaveTextContent(internal);
  view.rerender(<CreationExecutionPanel {...props} availableVoices={[{ ...option, version: "different" }]} />);
  expect(screen.getByText(/声音：已选择声音参考/)).toBeVisible();
  expect(screen.queryByText(/演示旁白|已核对固定版本/)).not.toBeInTheDocument();
  expect(document.body).not.toHaveTextContent(internal);
});

type SourceAudioInput = NonNullable<CreationExecutionPreview["source_audio_input"]>;

const sourceInputCases: Array<[SourceAudioInput, string]> = [
  [{ status: "verified", source_bytes: 25_290_553, input_count: 2, max_input_bytes: 23_171_072, max_input_count: 2 }, "缩短所选区间仍按整文件计量"],
  [{ status: "verified", source_bytes: 1_162_731, input_count: 2, max_input_bytes: 23_171_072, max_input_count: 2 }, "原声输入大小和路数在已核实的上限内"],
  [{ status: "verified", source_bytes: 1_162_731, input_count: 3, max_input_bytes: 23_171_072, max_input_count: 1 }, "原声路数超出上限"],
  [{ status: "verified", source_bytes: 25_165_824, input_count: 3, peak_batch_bytes: 16_777_216, max_input_bytes: 23_171_072, max_input_count: 2 }, "原声输入大小和路数在已核实的上限内"],
  [{ status: "verified", source_bytes: 1_162_731, input_count: 1, max_input_bytes: 23_171_072, max_input_count: 2,
    source_duration_seconds: 120.033, max_source_duration_seconds: 120 }, "原声原片超出设备已准备的时长"],
  [{ status: "verified", source_bytes: 1_162_731, input_count: 1, max_input_bytes: 23_171_072, max_input_count: 2,
    source_duration_seconds: 120.033, max_source_duration_seconds: 121 }, "设备已验证的原声原片时长上限为 121 秒"],
  [{ status: "unknown", source_duration_seconds: 120.033 }, "暂不能确认原声原片时长是否在设备上限内"],
  [{ status: "unknown", source_bytes: 26_907_181 }, "已核实原声输入 26,907,181 字节"],
  [{ status: "unknown" }, "暂不能核实原声完整源文件的大小或当前音频输入上限"],
];

it.each(sourceInputCases)("shows the original audio input in production details %j", async (input, message) => {
  const onStart = vi.fn();
  const source = { asset_id: "source", asset_updated_at: "2026-11-09", source_ref: "workspace://source.mp4",
    source_start_seconds: 0, source_end_seconds: 6, aspect_ratio: "9:16" as const, preserve_audio: true,
    file_signature: { size_bytes: "100", mtime_ns: "1", ctime_ns: "1", inode: "1" } };
  const preview: CreationExecutionPreview = {
    task_id: "source-task", script_id: null, script_title: "", script_updated_at: null,
    script_sections_total_count: 0, script_sections_loaded: false, plan_id: "source-plan",
    narration_source: null, input_digest: "source-digest",
    render_specification: { width_px: 1080, height_px: 1920, profile: { status: "unknown" } },
    source_audio_input: input,
    requirements: { aspect_ratio: "9:16", duration_target_seconds: 6, presenter_share_target: 0,
      lipsync_quality: "fast", selected_voice: null, can_continue: true, continuation_blocker: null, template_settings: {} },
  };
  render(<CreationExecutionPanel taskStage="montage" taskReason={null} sourceMedia={source}
    voice={null} availableVoices={[]} preview={preview} execution={null} busy={false} compact
    onStart={onStart} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />);

  await userEvent.click(screen.getByRole("button", { name: "核对制作要求" }));
  const dialogue = within(screen.getByRole("dialog", { name: "原片制作要求" }));
  expect(dialogue.getByText("沿用原片 0–6 秒的当前剪辑。")).toBeVisible();
  expect(dialogue.getByText(text => text.includes(message))).toBeVisible();
  if (input.source_duration_seconds != null) {
    expect(dialogue.getByText(`最长原声原片 ${input.source_duration_seconds} 秒。`)).toBeVisible();
  }
  if (input.max_source_duration_seconds == null) {
    expect(dialogue.getByText("暂不能确认原声原片时长是否在设备上限内。")).toBeVisible();
  }
  if (input.max_source_duration_seconds === 120) {
    expect(dialogue.getByText("设备已验证的原声原片时长上限为 120 秒。")).toBeVisible();
    expect(dialogue.queryByText(/在已核实的上限内/)).not.toBeInTheDocument();
  }
  if (input.status === "verified") {
    expect(dialogue.getByText(`原声输入 ${input.input_count} 路，共 ${input.source_bytes.toLocaleString("zh-CN")} 字节 · 已核实上限 ${input.max_input_count} 路，23,171,072 字节`)).toBeVisible();
  } else {
    expect(dialogue.queryByText(/已核实上限 .* 路/)).not.toBeInTheDocument();
  }
  expect(dialogue.getByRole("link", { name: "查看设备准备" })).toHaveAttribute("href", "/settings?section=runtime&task_id=source-task");
  expect(dialogue.getByRole("button", { name: "生成当前剪辑成片" })).toBeEnabled();
  expect(onStart).not.toHaveBeenCalled();
});

it("opens device preparation for the original work even when it has no original audio", async () => {
  const preview: CreationExecutionPreview = {
    task_id: "silent-work", script_id: null, script_title: "", script_updated_at: null,
    script_sections_total_count: 0, script_sections_loaded: false, plan_id: "source-plan",
    narration_source: null, input_digest: "source-digest",
    render_specification: { width_px: 1080, height_px: 1920, profile: { status: "unknown" } },
    requirements: { aspect_ratio: "9:16", duration_target_seconds: 6, presenter_share_target: 0,
      lipsync_quality: "fast", selected_voice: null, can_continue: true, continuation_blocker: null, template_settings: {} },
  };
  render(<CreationExecutionPanel taskStage="montage" taskReason={null} sourceMedia={{
      asset_id: "source", asset_updated_at: "2026-11-09", source_ref: "workspace://source.mp4",
      source_start_seconds: 0, source_end_seconds: 6, aspect_ratio: "9:16", preserve_audio: false,
      file_signature: { size_bytes: "100", mtime_ns: "1", ctime_ns: "1", inode: "1" },
    }} voice={null} availableVoices={[]} preview={preview} execution={null} busy={false} compact
    onStart={vi.fn()} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />);
  await userEvent.click(screen.getByRole("button", { name: "核对制作要求" }));
  const dialog = within(screen.getByRole("dialog", { name: "原片制作要求" }));
  expect(dialog.getByRole("link", { name: "查看设备准备" })).toHaveAttribute("href", "/settings?section=runtime&task_id=silent-work");
});

it("keeps the next action for a verified production limit without showing its internal fields", () => {
  render(panel(false, "failed", `固定输入超出当前执行档：${internal} 12 > 10`));
  expect(screen.getByText("本次制作超出设备已准备的范围。请调整制作要求或重新准备设备后再核对。")).toBeVisible();
  expect(document.body).not.toHaveTextContent(internal);
});

describe.each([false, true])("CreationExecutionPanel compact=%s", compact => {
  it("shows storyboard confirmation without reporting narration failure from the old task stage", async () => {
    render(panel(compact, "queued", "waiting_for_user"));
    const visible = screen.getByRole("region", { name: compact ? "制作状态" : "连续制作" });
    expect(within(visible).getByText(waitingReason, { selector: "p" })).toBeVisible();
    expect(screen.queryByText("配音没有完成")).not.toBeInTheDocument();
    expect(screen.queryByText("原始原因：waiting_for_user")).not.toBeInTheDocument();

    if (compact) {
      await userEvent.click(screen.getByRole("button", { name: "查看制作详情" }));
      const details = await screen.findByRole("dialog", { name: "制作文案与要求" });
      expect(within(details).getByText(waitingReason, { selector: "p" })).toBeVisible();
      expect(within(details).queryByText("配音没有完成")).not.toBeInTheDocument();
      expect(within(details).queryByText("原始原因：waiting_for_user")).not.toBeInTheDocument();
    }
  });

  it.each([
    ["failed", "这一步未完成，请核对制作要求和上次处理结果。"],
    ["interrupted", "制作中断，请核对上次处理结果。"],
    ["cancelled", "制作已停止。"],
  ] as const)("shows the %s outcome, impact and steps without exposing raw diagnostics", async (status, message) => {
    render(panel(compact, status, "narration_source_unavailable"));
    const visible = screen.getByRole("region", { name: compact ? "制作状态" : "连续制作" });
    expect(within(visible).getByText(message)).toBeVisible();
    expect(document.body).not.toHaveTextContent(new RegExp(`${internal}|narration_source_unavailable|后台处理原文`));
    if (compact) await userEvent.click(screen.getByRole("button", { name: "查看制作详情" }));
    const details = compact ? screen.getByRole("dialog", { name: "制作文案与要求" }) : visible;
    expect(within(details).getByText(message)).toBeVisible();
    expect(within(details).getByText("此前已完成的结果仍保留。")).toBeVisible();
    expect(document.body).not.toHaveTextContent(new RegExp(`${internal}|narration_source_unavailable|后台处理原文`));
    await userEvent.click(within(details).getByText("步骤与后台记录"));
    expect(within(details).getByText("生成配音：沿用有效结果")).toBeVisible();
    expect(within(details).getByText("其他制作步骤：状态待核对")).toBeVisible();
    expect(details.querySelector("time")).toHaveAttribute("datetime", "2026-10-18T06:57:13Z");
    expect(document.body).not.toHaveTextContent(new RegExp(`${internal}|narration_source_unavailable|后台处理原文`));
  });

  it("resumes only the original user-waiting job after confirmation and an allowed preview", async () => {
    const onResume = vi.fn();
    const onOpenMontage = vi.fn();
    const waiting = execution("queued", "waiting_for_user");
    const preview: CreationExecutionPreview = {
      task_id: "task-1", script_id: "script-1", script_title: "已确认文案", script_updated_at: "2026-10-26T00:00:00Z", script_sections_total_count: 0, script_sections_loaded: false,
      plan_id: "plan-1", narration_source: { source_kind: "generated", source_artifact_ref: "voice-1", duration_seconds: 25.2 },
      requirements: { aspect_ratio: "16:9", duration_target_seconds: 30, presenter_share_target: 0,
        lipsync_quality: "fast", selected_voice: "voice-1", can_continue: true,
        continuation_blocker: null, template_settings: {} },
      input_digest: "digest-1",
    };
    const view = (status: CreationExecutionStatus, currentPreview: CreationExecutionPreview | null) =>
      <CreationExecutionPanel taskStage="montage" taskReason={null} voice={null} availableVoices={[]}
        preview={currentPreview} execution={status} busy={false} compact={compact}
        onStart={vi.fn()} onResume={onResume} onCancel={vi.fn()} onOpenMontage={onOpenMontage} />;
    const { rerender } = render(view(waiting, preview));
    const resumeName = compact ? "继续制作" : "确认以上文案和要求，继续制作";
    expect(screen.queryByRole("button", { name: resumeName })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "审核镜头" }));
    expect(onOpenMontage).toHaveBeenCalledOnce();
    expect(onResume).not.toHaveBeenCalled();

    const ready = { ...waiting, current_stage: null, waiting_reason: null };
    rerender(view(ready, null));
    expect(screen.queryByRole("button", { name: resumeName })).not.toBeInTheDocument();
    rerender(view(ready, { ...preview, requirements: { ...preview.requirements,
      can_continue: false, continuation_blocker: "请先选择已授权声音，或保存并明确采用本人录音；本人录音仅支持纯素材成片。" } }));
    if (!compact) expect(screen.getByText("请先选择已授权声音，或保存并明确采用本人录音；本人录音仅支持纯素材成片。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: resumeName })).not.toBeInTheDocument();

    rerender(view(ready, preview));
    expect(onResume).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: resumeName }));
    expect(onResume).toHaveBeenCalledOnce();
    if (compact) {
      await userEvent.click(screen.getByRole("button", { name: "查看制作详情" }));
      const details = await screen.findByRole("dialog", { name: "制作文案与要求" });
      await userEvent.click(within(details).getByRole("button", { name: "确认以上文案和要求，继续制作" }));
      expect(onResume).toHaveBeenCalledTimes(2);
      await userEvent.click(within(details).getByRole("button", { name: "收起制作详情" }));
    }

    rerender(view(execution("queued", "resource_busy"), preview));
    expect(screen.queryByRole("button", { name: resumeName })).not.toBeInTheDocument();
  });
});

function visualDecision(adopted = false): Extract<import('@/lib/types/creation-tasks').SegmentVisualDecision, { decision_digest: string }> {
  return { task_id: 'task-1', job_id: 'job-1', section_id: 'section-1', decision_digest: 'a'.repeat(64),
    status: adopted ? 'adopted' : 'waiting_for_user', adopted, audio: { persisted: true, artifact_reference: 'narration://original' },
    usage: { settled: true, used_seconds: 1, used_output_bytes: 24000 },
    candidate_clips: [{ id: 'clip-original', label: '实际段落的原画面', preview_url: '/api/production/materials/original/media#t=0,2',
      needs_confirmation: true, source_start_seconds: 0, source_end_seconds: 2, timeline_start_seconds: 0, timeline_end_seconds: 2 }],
    candidate_total_count: 1, candidate_offset: 0, next_offset: null, required_confirmation_ids: ['clip-original'],
    confirmed_clip_ids: adopted ? ['clip-original'] : [], device_request_id: adopted ? 'video-request-original' : null };
}

it('shows concrete candidates and requires a visible choice before confirming the original job', async () => {
  const user = userEvent.setup();
  const adopt = vi.fn(); const resume = vi.fn(); const read = vi.fn();
  const state = execution('queued', 'waiting_for_visual_decision');
  state.visual_decisions = { items: [{ job_id: 'job-1', section_id: 'section-1', section_title: '第一段', adopted: false,
    phase: 'segment_video', decision_digest: 'a'.repeat(64), detail_url: '/original/decision' }], total_count: 1, truncated: false };
  const props = { taskStage: 'montage' as const, taskReason: null, voice: null, availableVoices: [], preview: null,
    execution: state, busy: false, onStart: vi.fn(), onResume: resume, onCancel: vi.fn(), onOpenMontage: vi.fn(),
    visualDecision: visualDecision(), onAdoptVisualDecision: adopt, onReadVisualDecision: read, onCloseVisualDecision: vi.fn() };
  const { rerender } = render(<CreationExecutionPanel {...props} />);
  const confirm = screen.getByRole('button', { name: '确认画面并继续原作业' });
  expect(confirm).toBeDisabled();
  expect(screen.getByText('实际段落的原画面')).toBeVisible();
  expect(screen.getByLabelText('画面 1 预览')).toHaveAttribute('src', '/api/production/materials/original/media#t=0,2');
  expect(adopt).not.toHaveBeenCalled();
  await user.click(screen.getByRole('checkbox', { name: '明确采用画面 1' }));
  await user.click(confirm);
  expect(adopt).toHaveBeenCalledWith(['clip-original']);
  expect(resume).not.toHaveBeenCalled();
  rerender(<CreationExecutionPanel {...props} visualDecision={visualDecision(true)} />);
  expect(screen.getByRole('button', { name: '确认画面并继续原作业' })).toBeDisabled();
  expect(screen.getByText('画面采用已保存；沿原作业查看排队与完成状态。')).toBeVisible();
});

it('keeps stale decisions non-adoptable and exposes only original-receipt readback after an unknown queue result', async () => {
  const user = userEvent.setup(); const adopt = vi.fn(); const read = vi.fn();
  const decision = { ...visualDecision(), status: 'stale' as const };
  render(<CreationExecutionPanel taskStage="montage" taskReason={null} voice={null} availableVoices={[]} preview={null}
    execution={execution('queued', 'waiting_for_visual_decision')} busy={false} onStart={vi.fn()} onResume={vi.fn()}
    onCancel={vi.fn()} onOpenMontage={vi.fn()} visualDecision={decision} visualError={`未知返回 ${internal}`} visualReadRequired
    onReadVisualDecision={read} onAdoptVisualDecision={adopt} onCloseVisualDecision={vi.fn()} />);
  expect(screen.getByRole('checkbox')).toBeDisabled();
  expect(screen.getByRole('button', { name: '确认画面并继续原作业' })).toBeDisabled();
  expect(screen.getByText("暂时无法确认画面处理结果，请回查原决定。")).toBeVisible();
  expect(document.body).not.toHaveTextContent(internal);
  await user.click(screen.getByRole('button', { name: '回查原决定' }));
  expect(read).toHaveBeenCalledWith(decision);
  expect(adopt).not.toHaveBeenCalled();
});

it('continues a saved adoption only after a user action using the recorded original choices', async () => {
  const user=userEvent.setup(); const adopt=vi.fn();
  const decision={...visualDecision(true),device_request_id:null};
  render(<CreationExecutionPanel taskStage="montage" taskReason={null} voice={null} availableVoices={[]} preview={null}
    execution={execution('queued','')} busy={false} onStart={vi.fn()} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()}
    visualDecision={decision} onAdoptVisualDecision={adopt} onReadVisualDecision={vi.fn()} onCloseVisualDecision={vi.fn()} />);
  expect(adopt).not.toHaveBeenCalled();
  expect(screen.getByRole('button',{name:'确认画面并继续原作业'})).toBeDisabled();
  await user.click(screen.getByRole('button',{name:'继续已采用的原作业'}));
  expect(adopt).toHaveBeenCalledWith(['clip-original']);
});

it.each([{compact:false,status:'running'},{compact:true,status:'queued'},{compact:false,status:'interrupted'}] as const)(
  'does not expose initial-job controls for a revision ($compact, $status)', ({compact,status}) => {
    const state=execution(status,status==='queued'?'waiting_for_user':'');
    state.job!.kind='creation_task_segment_revision';
    render(<CreationExecutionPanel taskStage="montage" taskReason={null} voice={null} availableVoices={[]} preview={null}
      execution={state} busy={false} compact={compact} onStart={vi.fn()} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />);
    expect(screen.queryByRole('button',{name:'停止制作'})).not.toBeInTheDocument();
    expect(screen.queryByRole('button',{name:/继续制作/})).not.toBeInTheDocument();
  });

it('requires original-result readback before either visual submission button can be used again', async () => {
  const user=userEvent.setup(); const adopt=vi.fn();
  const props={taskStage:'montage' as const,taskReason:null,voice:null,availableVoices:[],preview:null,
    execution:execution('queued','waiting_for_user'),busy:false,onStart:vi.fn(),onResume:vi.fn(),onCancel:vi.fn(),onOpenMontage:vi.fn(),
    onReadVisualDecision:vi.fn(),onAdoptVisualDecision:adopt,onCloseVisualDecision:vi.fn()};
  const {rerender}=render(<CreationExecutionPanel {...props} visualDecision={visualDecision()} />);
  await user.click(screen.getByRole('checkbox'));
  rerender(<CreationExecutionPanel {...props} visualDecision={visualDecision()} visualReadRequired />);
  expect(screen.getByRole('button',{name:'确认画面并继续原作业'})).toBeDisabled();
  rerender(<CreationExecutionPanel {...props} visualDecision={{...visualDecision(true),device_request_id:null}} visualReadRequired />);
  expect(screen.getByRole('button',{name:'继续已采用的原作业'})).toBeDisabled();
  expect(screen.getByRole('button',{name:'回查原决定'})).toBeEnabled();
  expect(adopt).not.toHaveBeenCalled();
});

it.each([false, true])("exposes explicit keep-voice storyboard action and unknown-result recovery in compact=%s", async compact => {
  const regenerate = vi.fn(), read = vi.fn();
  const props = { taskStage: "montage" as const, taskReason: null, voice: null, availableVoices: [], preview: null,
    execution: null, busy: false, compact, onStart: vi.fn(), onResume: vi.fn(), onCancel: vi.fn(), onOpenMontage: vi.fn(),
    onRegenerateStoryboard: regenerate, onReadStoryboard: read };
  const storyboard = { busy: false, canSubmit: true, refreshPending: false, requestId: null as string | null, receipt: null, error: null };
  const { rerender } = render(<CreationExecutionPanel {...props} storyboard={storyboard} />);
  if (compact) {
    expect(screen.queryByRole("button", { name: "重新安排画面，保留配音" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "核对制作要求" }));
  }
  await userEvent.click(screen.getByRole("button", { name: "重新安排画面，保留配音" }));
  expect(regenerate).toHaveBeenCalledTimes(1);
  expect(props.onStart).not.toHaveBeenCalled();
  expect(props.onResume).not.toHaveBeenCalled();
  expect(props.onCancel).not.toHaveBeenCalled();
  rerender(<CreationExecutionPanel {...props} storyboard={{ ...storyboard, canSubmit: false, requestId: "original-request" }} />);
  expect(screen.getByRole("button", { name: "重新安排画面，保留配音" })).toBeDisabled();
  expect(screen.getByText("上次操作结果尚未核实，请先检查结果；不会重复提交。")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "检查上次操作结果" }));
  expect(read).toHaveBeenCalledTimes(1);
  rerender(<CreationExecutionPanel {...props} storyboard={{ ...storyboard, busy: true, canSubmit: false, requestId: "original-request" }} />);
  expect(screen.getByRole("button", { name: "检查上次操作结果" })).toBeDisabled();
  const receipt = { request_id: "original-request", task_id: "task-a", job_id: "storyboard-job", status: "succeeded" as const,
    stage: "montage_plan" as const, script_id: "script-a", narration_cache_key: "original-voice", base_timeline_version_id: "version-1",
    base_timeline_sequence: 1, result: null, failure_reason: null, result_url: "/original-result" };
  rerender(<CreationExecutionPanel {...props} storyboard={{ ...storyboard, requestId: "original-request", receipt }} />);
  expect(screen.getByText("画面编排已更新，请检查候选后重新输出。")).toBeVisible();
  rerender(<CreationExecutionPanel {...props} storyboard={{ ...storyboard, requestId: "original-request", error: internal,
    receipt: { ...receipt, status: "failed", failure_reason: internal } }} />);
  expect(screen.getByText("画面重排未完成，请检查上次操作结果。")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("暂时无法确认上次画面重排结果");
  expect(document.body).not.toHaveTextContent(internal);
  expect(props.onResume).not.toHaveBeenCalled();
  expect(props.onStart).not.toHaveBeenCalled();
});

it("shows a real planning conflict and preserved audio without candidate selection or adoption", async () => {
  const read = vi.fn(), adopt = vi.fn();
  const conflict: import('@/lib/types/creation-tasks').SegmentVisualPlanningConflict = {
    task_id: "task-a", job_id: "job-1", section_id: "section-1", status: "planning_conflict", can_adopt: false,
    reason: `当前合法素材无法满足目标时长 ${internal}`, decision_digest: null, adopted: false,
    audio: { artifact_reference: "narration:original-audio", persisted: true },
    usage: { settled: true, used_seconds: 4, used_output_bytes: 1024 },
    candidate_clips: [], candidate_total_count: 0, candidate_offset: 0, next_offset: null,
    required_confirmation_ids: [], confirmed_clip_ids: [], device_request_id: null,
    recovery: { action: "resume_original", requires_revalidation: true, detail: `请处理时长或合法素材冲突 ${internal}` },
  };
  const props = {taskStage:"montage" as const,taskReason:null,voice:null,availableVoices:[],preview:null,execution:null,busy:false,onReadVisualDecision:read,onAdoptVisualDecision:adopt,onStart:vi.fn(),onResume:vi.fn(),onCancel:vi.fn(),onOpenMontage:vi.fn()};
  const {rerender} = render(<CreationExecutionPanel taskStage="montage" taskReason={null} voice={null} availableVoices={[]} preview={null}
    execution={null} busy={false} visualDecision={conflict} onReadVisualDecision={read} onAdoptVisualDecision={adopt}
    onStart={vi.fn()} onResume={vi.fn()} onCancel={vi.fn()} onOpenMontage={vi.fn()} />);
  expect(screen.getByRole("alert")).toHaveTextContent("画面安排未完成，请核对本段时长和可用素材，再回查原决定。");
  expect(screen.getByText("原配音已保留，不会重新生成已就绪配音。")).toBeVisible();
  expect(document.body).not.toHaveTextContent(internal);
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "确认画面并继续原作业" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "查看更多原候选" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "回查原决定" }));
  expect(read).toHaveBeenCalledWith(conflict);
  expect(adopt).not.toHaveBeenCalled();
  const recovered: import('@/lib/types/creation-tasks').SegmentVisualPlanningRecovery = {
    ...conflict, status:"adopted",adopted:true,reason:"合法画面已准备，原请求继续执行",
  };
  rerender(<CreationExecutionPanel {...props} visualDecision={recovered}/>);
  expect(screen.getByRole("dialog", {name:"原画面准备记录"})).toBeVisible();
  expect(screen.getByText("所需画面已准备，原制作可以继续。")).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name:"确认画面并继续原作业"})).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name:"继续已采用的原作业"})).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", {name:"回查原决定"}));
  expect(read).toHaveBeenLastCalledWith(recovered);
  expect(adopt).not.toHaveBeenCalled();
});

it("bounded execution preview reads 45 sections by version and refreshes the parent after a stale page", async () => {
  const user = userEvent.setup();
  let changed = false;
  let unavailable = true;
  const requests: URL[] = [];
  const version = "2026-10-26T00:00:00Z", nextVersion = "2026-10-26T00:00:01Z";
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const request = new URL(url, "http://local");
    if (request.pathname === "/api/device/resource-preparations") {
      return new Response(JSON.stringify({ platform: "darwin", actor_scope: "a".repeat(64), revision: 1,
        cpu_preparation_supported: true, preparation_configured: true, profile_status: "available",
        available_operations: ["cpu_render"] }));
    }
    requests.push(request);
    expect(request.pathname).toBe("/api/creation-tasks/task-1/scripts/script-1/sections");
    const expected = request.searchParams.get("expected_updated_at");
    if (unavailable) return new Response(JSON.stringify({ detail: `读取失败 ${internal}` }), { status: 503 });
    if (changed && expected === version) return new Response(JSON.stringify({ detail: "文案版本冲突" }), { status: 409 });
    const after = Number(request.searchParams.get("after_ordinal"));
    const end = Math.min(after + 20, 45);
    const items = Array.from({ length: end - after }, (_, index) => {
      const ordinal = after + index + 1;
      return { ordinal, digest: `d${ordinal}`, section: { id: `s${ordinal}`, title: `标题${ordinal}`,
        content: `正式正文${ordinal}`, visual_prompt: "画面", evidence_reference_ids: [] } };
    });
    return new Response(JSON.stringify({ task_id: "task-1", script_id: "script-1", title: "45段已确认稿",
      updated_at: changed ? nextVersion : version, language: "zh-CN", selection_status: "confirmed",
      total_count: 45, items, next_after_ordinal: end < 45 ? end : null, truncated: end < 45 }));
  }));
  const onStart = vi.fn(), onRefreshPreview = vi.fn();
  const preview: CreationExecutionPreview = {
    task_id: "task-1", script_id: "script-1", script_title: "45段已确认稿", script_updated_at: version,
    script_sections_total_count: 45, script_sections_loaded: false, plan_id: "plan-1", narration_source: null,
    input_digest: "old-digest", requirements: { aspect_ratio: "16:9", duration_target_seconds: 300,
      presenter_share_target: 0, lipsync_quality: "fast", selected_voice: "voice", can_continue: true,
      continuation_blocker: null, template_settings: {} },
  };
  const props = { taskStage: "narration" as const, taskReason: null, voice: null, availableVoices: [],
    preview, execution: null, busy: false, onStart, onResume: vi.fn(), onCancel: vi.fn(), onOpenMontage: vi.fn(), onRefreshPreview };
  const view = render(<CreationExecutionPanel {...props}/>);
  expect(requests).toHaveLength(0);
  expect(screen.getByText("共 45 段")).toBeVisible();
  expect(screen.getByRole("button", { name: "确认以上文案和要求，开始制作" })).toBeEnabled();
  await user.click(screen.getByText(/这次使用的文案：45段已确认稿/));
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取已确认文案，请重试读取原版本。");
  expect(document.body).not.toHaveTextContent(internal);
  unavailable = false;
  await user.click(screen.getByRole("button", { name: "重试读取原版本文案" }));
  await screen.findByText("第 20 段 · 标题20：正式正文20");
  await user.click(screen.getByRole("button", { name: "下一页已确认文案" }));
  await screen.findByText("第 40 段 · 标题40：正式正文40");
  expect(screen.queryByText("第 20 段 · 标题20：正式正文20")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "下一页已确认文案" }));
  await screen.findByText("第 45 段 · 标题45：正式正文45");
  expect(screen.queryByText("第 40 段 · 标题40：正式正文40")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "下一页已确认文案" })).toBeDisabled();
  changed = true;
  await user.click(screen.getByRole("button", { name: "上一页已确认文案" }));
  await screen.findByText(/文案版本已变化，旧页已清除/);
  expect(screen.queryByText("第 45 段 · 标题45：正式正文45")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认以上文案和要求，开始制作" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "重新核对文案和制作要求" }));
  expect(onRefreshPreview).toHaveBeenCalledOnce();
  expect(onStart).not.toHaveBeenCalled();
  view.rerender(<CreationExecutionPanel {...props} preview={{ ...preview, input_digest: "new-digest", script_updated_at: nextVersion }}/>);
  await user.click(screen.getByText(/这次使用的文案：45段已确认稿/));
  await screen.findByText("第 1 段 · 标题1：正式正文1");
  await waitFor(() => expect(screen.getByRole("button", { name: "确认以上文案和要求，开始制作" })).toBeEnabled());
  expect(requests.map(request => request.searchParams.get("after_ordinal"))).toEqual(["0", "0", "20", "40", "20", "0"]);
  expect(requests.map(request => request.searchParams.get("expected_updated_at"))).toEqual([version, version, version, version, version, nextVersion]);
});
