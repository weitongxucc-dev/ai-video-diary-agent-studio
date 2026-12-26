import { webcrypto } from "node:crypto";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CreationPlanApiError } from "@/lib/api";
import type { CreationTaskSubtitleSaveInput, CreationTaskWorkspace as WorkspaceState } from "@/lib/types";
import { CreationTaskWorkspace } from "../CreationTaskWorkspace";
import { WorkspacePageContext } from "../workbench/context";
import {
  baseTask, clickAndSettle, getWorkspaceViewControl, openStoryboardClip,
  renderTaskSubject, subtitleCoverWorkspace, workspace,
} from "./creation-task-workspace.fixtures";

const mocks = vi.hoisted(() => ({
  memberId: "member-1",
  showQuickInspector: false,
  openQuickDetails: vi.fn(),
  exactEdit: vi.fn(),
  exactPreview: vi.fn(),
  readEditRequest: vi.fn(),
  getWorkspace: vi.fn(),
  undoTimeline: vi.fn(),
}));

vi.mock("next/navigation", () => {
  const router = { push: vi.fn(), back: vi.fn(), replace: vi.fn() };
  return { usePathname: () => "/tasks/task-1", useRouter: () => router, useSearchParams: () => new URLSearchParams() };
});
vi.mock("@/lib/auth/routing", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/auth/routing")>(),
  isLocalAuthMode: () => true,
}));
vi.mock("@/lib/local-member-auth", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/local-member-auth")>(),
  ensureLocalMemberIdentity: async () => ({ member_id: mocks.memberId, role: "owner", member_token: "fixture-token" }),
}));
vi.mock("@/hooks/useLocalMemberIdentity", () => ({
  useLocalMemberIdentity: () => ({ role: "owner", token: mocks.memberId, ready: true }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ toolbar, toolbarActions, conversation, children, quickInspector, quickInspectorLabel,
    inspector, inspectorTitle = "任务详情", inspectorConfirmation }: import("../AppShell").AppShellProps) => <>
    <header>{toolbar}{toolbarActions}</header>
    <section>{conversation}</section>
    <main>{children}</main>
    {mocks.showQuickInspector && quickInspector &&
      <section aria-label={quickInspectorLabel}>{quickInspector(mocks.openQuickDetails)}</section>}
    {inspector && <aside aria-label={inspectorTitle}>{inspector}</aside>}
    {inspectorConfirmation}
  </>,
}));
vi.mock("@/lib/api/assistant-context", () => ({
  getContextCapacity: vi.fn().mockResolvedValue({ usage: null, busy: false, can_compact: false, compaction: null }),
  getLatestContextCompaction: vi.fn().mockResolvedValue(null),
}));
vi.mock("@/lib/api/task-media", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api/task-media")>(),
  readCreationTaskSegments: vi.fn(() => new Promise(() => {})),
  readCreationTaskBudget: vi.fn(() => new Promise(() => {})),
  readCreationTaskNativeOperations: vi.fn(() => new Promise(() => {})),
}));
vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  apiUrl: (path: string) => path,
  applyCreationTaskExactEdit: mocks.exactEdit,
  previewCreationTaskExactEdit: mocks.exactPreview,
  getCreationTaskEditRequest: mocks.readEditRequest,
  getCreationTaskWorkspace: mocks.getWorkspace,
  undoCreationTaskTimeline: mocks.undoTimeline,
  readCreationTaskTimelineRestore: vi.fn(async (taskId: string, requestId: string) => ({
    task_id: taskId, request_id: requestId, action: "undo", status: "applied",
    operation_id: "restored", result_version_id: "timeline-version-1", failure: null,
  })),
  getCreationTaskMontageClipCandidates: vi.fn().mockResolvedValue([]),
  getCreationTaskGraphicSources: vi.fn().mockResolvedValue([]),
  getCreationPlan: vi.fn().mockRejectedValue(new Error("no plan loaded in this test")),
  getProductionMaterials: vi.fn().mockResolvedValue({ assets: [], total_count: 0, limit: 100, offset: 0, has_more: false }),
  getAssistantCapabilities: vi.fn().mockResolvedValue({
    application_commands: [], prompt_templates: { available: false, items: [] },
    skills: { available: false, items: [], errors: [] }, business_tools: {},
  }),
  getProductionFoundation: vi.fn().mockResolvedValue({ profile: { workspace_id: "local" } }),
  getCreationTaskQualityCheck: vi.fn().mockResolvedValue({ check_state: "none", result_status: null,
    stale: false, timeline_version_id: null, findings: [], unavailable: [] }),
  getCreationExecution: vi.fn().mockResolvedValue({ task_id: "task-1", job: null, stages: [],
    video_ready: false, cover_status: "pending", cover_message: null }),
  getTaskJobProgress: vi.fn().mockResolvedValue({ task_id: "task-1", current: null, items: [], total_count: 0 }),
  previewCreationExecution: vi.fn().mockResolvedValue(null),
  listCreationTaskMediaJobs: vi.fn().mockResolvedValue({ items: [], total_count: 0, has_more: false, limit: 50, offset: 0 }),
  listCreationTaskRecordings: vi.fn().mockResolvedValue({ items: [] }),
  getRuntimeSettings: vi.fn().mockResolvedValue({ status: { llm: { configured: true, provider: "minimax", model: "MiniMax-M3" } } }),
  getCurrentAssistantConversation: vi.fn(async (scope: { scope_kind: string; scope_id: string }) => ({
    id: `conversation-${scope.scope_kind}-${scope.scope_id}`, workspace_id: "local", ...scope,
    title: "新对话", draft_text: "", draft_version: 0, created_at: baseTask.created_at, updated_at: baseTask.updated_at, turns: [],
  })),
  listAssistantConversations: vi.fn().mockResolvedValue({ items: [] }),
  getAssistantConversationReference: vi.fn().mockResolvedValue({ selected_reference: null, reference_version: 0, status: "ready", reason: null }),
  getCreationTaskAssistantHistory: vi.fn().mockResolvedValue({ items: [] }),
}));

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("unexpected fetch")));
  mocks.memberId = "member-1";
  mocks.showQuickInspector = false;
  mocks.readEditRequest.mockImplementation(async (taskId, requestId) => ({
    task_id: taskId, request_id: requestId, phase: "apply", input_digest: "fixture", status: "unknown",
    submitted_input: mocks.exactEdit.mock.calls.find(([, input]) => input.request_id === requestId)?.[1],
    result_status_code: null, result: null,
  }));
});

afterEach(() => {
  const network = vi.mocked(fetch);
  vi.unstubAllGlobals();
  expect(network).not.toHaveBeenCalled();
  vi.clearAllMocks();
  mocks.getWorkspace.mockReset();
  mocks.readEditRequest.mockReset();
  mocks.exactEdit.mockReset();
  mocks.undoTimeline.mockReset();
});

function openTask(initial: WorkspaceState) {
  mocks.getWorkspace.mockResolvedValue(initial);
  return renderTaskSubject(<CreationTaskWorkspace initialTasks={[]} initialTopics={null} initialWorkspace={initial} />);
}

function firstCueEditor() {
  return within(screen.getByLabelText("字幕 1 文本").closest("article")!);
}

// Limit role/name computation to the matching timeline lane.
function timelineButton(name: string | RegExp) {
  const lane = screen.getByLabelText(name, { selector: "button" }).parentElement!;
  return within(lane).getByRole("button", { name });
}

describe("professional subtitle drafts", () => {
  function modeButton(name: string) {
    return within(screen.getByLabelText("剪辑模式")).getByRole("button", { name });
  }

  async function editFirstSubtitle() {
    const initial = subtitleCoverWorkspace();
    const zh = initial.subtitle_tracks[0];
    zh.cues.push({ ...zh.cues[0], id: "another", text: "下一条字幕", start_seconds: 3.2, end_seconds: 4 });
    initial.montage!.clips = [{
      id: "clip-1", cue_id: "cue-1", asset_id: "asset-1", segment_id: "segment-1",
      source_reference: "workspace://clip.mp4", source_start_seconds: 0, source_end_seconds: 4,
      timeline_start_seconds: 0, timeline_end_seconds: 4, match_score: .9,
      match_reasons: [], needs_confirmation: false, role: "b_roll", locked: false, manually_selected: false,
    }];
    mocks.getWorkspace.mockResolvedValue(initial);
    render(<WorkspacePageContext.Provider value={{
      id: "/tasks/task-1", href: "/tasks/task-1", active: true, updateShell: vi.fn(), viewState: new Map(),
    }}><CreationTaskWorkspace initialTasks={[]} initialTopics={null} initialWorkspace={initial} /></WorkspacePageContext.Provider>);
    await clickAndSettle(getWorkspaceViewControl(/^视频剪辑：/));
    await clickAndSettle(modeButton("专业模式"));
    await clickAndSettle(timelineButton("定位字幕：真实运行不是口号"));
    const text = screen.getByLabelText("字幕 1 文本");
    fireEvent.change(text, { target: { value: "保留修改中的字幕" } });
    return { initial, text };
  }

  it("keeps unsaved text when switching to simple mode and back", async () => {
    const { text } = await editFirstSubtitle();
    const simple = modeButton("极简模式");
    fireEvent.blur(text, { relatedTarget: simple });
    await clickAndSettle(simple);
    expect(mocks.exactEdit).not.toHaveBeenCalled();
    await clickAndSettle(modeButton("专业模式"));
    expect(screen.getByLabelText("字幕 1 文本")).toHaveValue("保留修改中的字幕");
    expect(mocks.exactEdit).not.toHaveBeenCalled();
  });

  it("blocks switching cues until the unsaved subtitle is restored", async () => {
    const { initial } = await editFirstSubtitle();
    await clickAndSettle(timelineButton("定位字幕：下一条字幕"));
    expect(screen.getByLabelText("字幕 1 文本")).toHaveValue("保留修改中的字幕");
    expect(screen.getByRole("status", { name: "修改尚未应用" })).toBeVisible();
    await clickAndSettle(firstCueEditor().getByRole("button", { name: "编辑字幕" }));
    expect(firstCueEditor().getByRole("button", { name: "还原本句" })).toBeVisible();
    fireEvent.change(screen.getByLabelText("字幕 1 文本"), { target: { value: "真实运行不是口号" } });
    expect(screen.queryByRole("button", { name: "还原本句" })).toBeNull();
    fireEvent.change(screen.getByLabelText("字幕 1 出现时间"), { target: { value: "" } });
    await clickAndSettle(firstCueEditor().getByRole("button", { name: "还原本句" }));
    expect(screen.getByLabelText("字幕 1 出现时间")).toHaveValue(initial.subtitle_tracks[0].cues[0].start_seconds);
    await clickAndSettle(timelineButton("定位字幕：下一条字幕"));
    expect(screen.getByLabelText("字幕 2 文本")).toHaveValue("下一条字幕");
    expect(mocks.exactEdit).not.toHaveBeenCalled();
  });
});

describe("subtitle save recovery", () => {
  const storageKey = `subtitle-save:${baseTask.workspace_id}:task-1:member-1`;

  async function loseResponseOnMemberSwitch() {
    const initial = subtitleCoverWorkspace();
    let rejectPost!: (cause: Error) => void;
    mocks.exactEdit.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectPost = reject; }));
    const first = openTask(initial);
    const text = screen.getByLabelText("字幕 1 文本");
    fireEvent.change(text, { target: { value: "原请求字幕" } });
    fireEvent.blur(text);
    await clickAndSettle(firstCueEditor().getByRole("button", { name: "保存字幕草稿" }));
    expect(mocks.exactEdit).toHaveBeenCalledOnce();
    const original: CreationTaskSubtitleSaveInput = mocks.exactEdit.mock.calls[0][1];
    expect(original).toMatchObject({ text: "原请求字幕", track_id: "subtitle-track-zh",
      expected_timeline_version_id: "timeline-version-6", expected_timeline_sequence: 6 });
    expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toMatchObject({ memberId: "member-1", input: original });
    mocks.memberId = "member-other";
    await act(async () => { first.rerender(<CreationTaskWorkspace initialTasks={[]} initialTopics={null} initialWorkspace={initial} />); });
    expect(screen.queryByRole("button", { name: "查询原保存结果" })).not.toBeInTheDocument();
    await act(async () => { rejectPost(new Error("response lost")); });
    expect(screen.queryByRole("button", { name: "查询原保存结果" })).not.toBeInTheDocument();
    expect(screen.queryByText(/response lost/)).not.toBeInTheDocument();
    expect(JSON.parse(sessionStorage.getItem(storageKey)!).submissionError.message).toBe("response lost");
    expect(mocks.readEditRequest).not.toHaveBeenCalled();
    expect(screen.getByLabelText("字幕 1 文本")).toBeEnabled();
    first.unmount();
    return { initial, original };
  }

  function failFirstRefresh() {
    const saved = subtitleCoverWorkspace();
    saved.task = { ...saved.task, current_timeline_version_id: "timeline-version-7", timeline_sequence: 7 };
    saved.subtitle_tracks = [{ ...saved.subtitle_tracks[0], timeline_version_id: "timeline-version-7",
      cues: [{ ...saved.subtitle_tracks[0].cues[0], text: "原请求字幕" }] }];
    mocks.readEditRequest.mockImplementation(async () => {
      const original: CreationTaskSubtitleSaveInput = mocks.exactEdit.mock.calls[0][1];
      return {
        task_id: saved.task.id, request_id: original.request_id, phase: "apply", status: "recorded",
        input_digest: "fixture", submitted_input: original, result_status_code: 200,
        result: { operation: { id: "saved-subtitle", operation_type: "UpdateSubtitleCue", status: "applied",
          task_id: saved.task.id, workspace_id: saved.task.workspace_id,
          base_version_id: original.expected_timeline_version_id, result_version_id: saved.task.current_timeline_version_id } },
      };
    });
    mocks.getWorkspace.mockRejectedValueOnce(new CreationPlanApiError(500, null, "Internal Server Error")).mockResolvedValue(saved);
    return saved;
  }

  it.each([
    { scope: "another task", memberId: "member-1", taskId: "task-other" },
    { scope: "another member", memberId: "member-other", taskId: "task-1" },
  ])("keeps a lost subtitle write isolated from $scope on reopen", async ({ memberId, taskId }) => {
    const { initial } = await loseResponseOnMemberSwitch();
    mocks.memberId = memberId;
    const other = { ...initial, task: { ...initial.task, id: taskId } };
    const reopened = openTask(other);
    await act(async () => {});
    expect(screen.queryByRole("button", { name: "查询原保存结果" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("字幕 1 文本")).toBeEnabled();
    expect(sessionStorage.getItem(storageKey)).not.toBeNull();
    expect(mocks.readEditRequest).not.toHaveBeenCalled();
    expect(mocks.exactEdit).toHaveBeenCalledOnce();
    reopened.unmount();
  });

  it("locks the returning member's subtitle through unknown, missing and saved but unrefreshed receipts", async () => {
    const { initial, original } = await loseResponseOnMemberSwitch();
    mocks.memberId = "member-1";
    const reopened = openTask(initial);
    await waitFor(() => expect(screen.getByLabelText("字幕 1 文本")).toBeDisabled());
    const queryReceipt = screen.getByRole("button", { name: "查询原保存结果" });
    await clickAndSettle(queryReceipt);
    expect(mocks.readEditRequest).toHaveBeenCalledOnce();
    expect(queryReceipt).toBeEnabled();
    mocks.readEditRequest.mockRejectedValueOnce(new CreationPlanApiError(404, null, "receipt not found"));
    await clickAndSettle(queryReceipt);
    expect(screen.getByRole("alert")).toHaveTextContent(/暂时无法查询.*保存结果/);
    expect(document.body).not.toHaveTextContent(/response lost|receipt not found/);
    expect(queryReceipt).toBeEnabled();
    expect(screen.getByLabelText("字幕 1 文本")).toBeDisabled();
    failFirstRefresh();
    await clickAndSettle(queryReceipt);
    expect(document.body).toHaveTextContent(/已保存.*尚未刷新/);
    expect(document.body).not.toHaveTextContent(/Internal Server Error|500|结果待核对|是否已保存还不能确定/);
    expect(queryReceipt).toBeEnabled();
    expect(screen.getByLabelText("字幕 1 文本")).toBeDisabled();
    expect(mocks.exactEdit).toHaveBeenCalledOnce();
    expect(mocks.readEditRequest).toHaveBeenCalledTimes(3);
    for (const call of mocks.readEditRequest.mock.calls) expect(call).toEqual([initial.task.id, original.request_id]);
    expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toMatchObject({ input: original, awaitingRefresh: true });
    reopened.unmount();
  });

  it("keeps the saved state across a failed read on reopen and clears only after refresh", async () => {
    const initial = subtitleCoverWorkspace();
    const first = openTask(initial);
    const text = screen.getByLabelText("字幕 1 文本");
    fireEvent.change(text, { target: { value: "原请求字幕" } });
    fireEvent.blur(text);
    const save = firstCueEditor().getByRole("button", { name: "保存字幕草稿" });
    const saved = failFirstRefresh();
    mocks.exactEdit.mockRejectedValueOnce(new Error("response lost"));
    await clickAndSettle(save);
    const original = mocks.exactEdit.mock.calls[0][1];
    expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toMatchObject({ input: original, awaitingRefresh: true });
    first.unmount();

    const afterFailure = openTask(initial);
    const status = await screen.findByText(/已保存.*尚未刷新/, { selector: '[role="status"]' });
    const retry = within(status).getByRole("button", { name: "查询原保存结果" });
    expect(document.body).toHaveTextContent(/已保存.*尚未刷新/);
    expect(document.body).not.toHaveTextContent(/结果待核对/);
    mocks.readEditRequest.mockRejectedValueOnce(new Error("read unavailable"));
    await clickAndSettle(retry);
    expect(document.body).toHaveTextContent(/已保存.*尚未刷新/);
    expect(document.body).not.toHaveTextContent(/read unavailable|结果待核对|保存结果尚未核实/);
    expect(retry).toBeEnabled();
    expect(JSON.parse(sessionStorage.getItem(storageKey)!)).toMatchObject({ input: original, awaitingRefresh: true });
    mocks.getWorkspace.mockResolvedValue(saved);
    await clickAndSettle(retry);
    expect(screen.queryByRole("button", { name: "查询原保存结果" })).not.toBeInTheDocument();
    expect(mocks.readEditRequest).toHaveBeenLastCalledWith("task-1", original.request_id);
    expect(mocks.exactEdit).toHaveBeenCalledOnce();
    expect(screen.getByLabelText("字幕 1 文本")).toHaveValue("原请求字幕");
    expect(sessionStorage.getItem(storageKey)).toBeNull();
    afterFailure.unmount();
  });
});

describe("quick clip drafts", () => {
  async function editQuickStart() {
    mocks.showQuickInspector = true;
    const task = {
      ...baseTask, stage: "montage" as const, stage_status: "waiting_for_user" as const,
      status: "waiting_for_user" as const, current_timeline_version_id: "timeline-version-2", timeline_sequence: 2,
      can_undo: true,
    };
    const clip = {
      id: "clip-1", cue_id: "cue-1", asset_id: "asset-1", segment_id: "segment-1",
      source_reference: "workspace://clip.mp4", source_start_seconds: 1, source_end_seconds: 4,
      timeline_start_seconds: 0, timeline_end_seconds: 3, match_score: .9,
      match_reasons: ["已审核"], needs_confirmation: false, role: "b_roll" as const,
      locked: false, manually_selected: false,
    };
    const montage = {
      id: "montage-1", task_id: task.id, script_id: "script-1", script_title: "故事板",
      status: "ready" as const, cues: [],
      video_tracks: [{id:"v1",name:"视频 1",visible:true,locked:false}],
      clips: [clip, { ...clip, id: "clip-2", timeline_start_seconds: 3, timeline_end_seconds: 6 }],
      duration_seconds: 6, low_confidence_clip_count: 0,
      narration_reference: "narration://artifact/audio-1", output_url: null, subtitle_url: null,
      message: "可以渲染", created_at: task.created_at, updated_at: task.updated_at,
    };
    const initial = workspace(task, montage);
    openTask(initial);
    fireEvent.click(openStoryboardClip(1));
    const quick = screen.getByRole("region", { name: "镜头 01 快速编辑" });
    const quickStart = within(quick).getByLabelText("镜头 1 快速裁剪起点");
    const user = userEvent.setup();
    await user.click(quickStart);
    fireEvent.change(quickStart, { target: { value: "1.5" } });
    expect(screen.getByText("未应用")).toBeInTheDocument();
    expect(screen.queryByText(/版本 2$/)).not.toBeVisible();
    return { user, task, montage, clip, quickStart };
  }

  it("retains independent clip drafts through selection and preparation view changes", async () => {
    const { user } = await editQuickStart();
    await user.click(openStoryboardClip(2));
    expect(mocks.exactEdit).not.toHaveBeenCalled();
    expect(screen.getByLabelText("镜头 2 快速裁剪起点")).toHaveValue(1);
    expect(within(screen.getByLabelText("镜头剪辑")).getByRole("button", { name: "添加视频轨" })).toBeDisabled();
    expect(timelineButton(/^定位镜头 2/)).toHaveAttribute("data-editable", "false");
    await user.click(openStoryboardClip(1));
    const returned = screen.getByLabelText("镜头 1 快速裁剪起点");
    expect(returned).toHaveValue(1.5);
    await user.click(returned);
    await user.click(getWorkspaceViewControl(/^资料准备：/));
    expect(document.querySelector("[data-active-view=prepare]")).toBeInTheDocument();
    expect(mocks.exactEdit).not.toHaveBeenCalled();
    await user.click(getWorkspaceViewControl(/^视频剪辑：/));
    await user.click(openStoryboardClip(1));
    const restored = screen.getByLabelText("镜头 1 快速裁剪起点");
    expect(restored).toHaveValue(1.5);
    expect(mocks.exactEdit).not.toHaveBeenCalled();
  });

  it("locks an unverified Enter trim until a recorded rejection allows undo", async () => {
    const { user, task, montage, clip, quickStart } = await editQuickStart();
    mocks.exactEdit.mockRejectedValueOnce(new Error("草稿暂不可用"));
    await user.type(quickStart, "{Enter}");
    await waitFor(() => expect(mocks.exactEdit).toHaveBeenCalledWith(task.id, {
      operation_type: "TrimClip", clip_id: "clip-1", source_start_seconds: 1.5,
      request_id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i), expected_timeline_version_id: task.current_timeline_version_id, expected_timeline_sequence: 2,
    }));
    expect(mocks.exactEdit).toHaveBeenCalledOnce();
    expect(mocks.exactPreview).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(/保存结果尚未核实/);
    expect(within(screen.getByLabelText("时间线编辑工具")).getByRole("button", { name: "撤销" })).toBeDisabled();
    fireEvent.click(openStoryboardClip(2));
    expect(screen.getByLabelText("镜头 2 快速裁剪起点")).toHaveValue(1);
    fireEvent.click(openStoryboardClip(1));
    expect(screen.getByLabelText("镜头 1 快速裁剪起点")).toHaveValue(1.5);
    expect(screen.getByLabelText("镜头 1 裁剪起点")).toHaveValue(1.5);
    await waitFor(() => expect(screen.getByLabelText("镜头 1 快速裁剪起点")).toHaveValue(1.5));
    const restoredQuick = within(screen.getByRole("region", { name: "镜头 01 快速编辑" }));
    fireEvent.click(restoredQuick.getByRole("button", { name: "换素材" }));
    fireEvent.click(restoredQuick.getByRole("button", { name: "打开镜头详情" }));
    expect(mocks.openQuickDetails).toHaveBeenCalledOnce();
    mocks.readEditRequest.mockImplementationOnce(async (taskId, requestId) => ({
      task_id: taskId, request_id: requestId, phase: "apply", status: "recorded",
      submitted_input: mocks.exactEdit.mock.calls[0][1], result_status_code: 409,
      result: { detail: { error: "source_revision_recovery_required", submission_effect: "not_submitted" } },
    }));
    await clickAndSettle(screen.getByRole("button", { name: "查询原保存结果" }));
    expect(mocks.exactEdit).toHaveBeenCalledOnce();
    expect(mocks.readEditRequest).toHaveBeenLastCalledWith(task.id, mocks.exactEdit.mock.calls[0][1].request_id);
    const undo = within(screen.getByLabelText("时间线编辑工具")).getByRole("button", { name: "撤销" });
    expect(undo).toBeEnabled();
    mocks.undoTimeline.mockResolvedValue({});
    mocks.getWorkspace.mockResolvedValue(workspace(
      { ...task, current_timeline_version_id: "timeline-version-1", timeline_sequence: 1 },
      { ...montage, clips: [{ ...clip, source_start_seconds: 2 }, montage.clips[1]] },
    ));
    fireEvent.click(undo);
    await waitFor(() => expect(screen.getByLabelText("镜头 1 裁剪起点")).toHaveValue(2));
    expect(mocks.undoTimeline).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem(`timeline-restore:${task.workspace_id}:${task.id}:member-1`)).toBeNull();
  });
});
