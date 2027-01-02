import conversationReplay from "../../../../../docs/reference/openfilm-chat/replay-fixture.json";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AssistantConversationPanel } from "../AssistantConversationPanel";
import { AssistantUsageSettings } from "../AssistantUsageSettings";
import { originalProductionJob, originalProductionJobForDiagnostics } from "../creation-task/assistant-result-location";
import { ConversationMessage } from "../ui/conversation-message";
import { ReferenceChips } from "../ui/reference-chips";
import { referenceAssistantKnowledge, referenceAssistantMaterial, referenceAssistantProfile, referenceAssistantSelection } from "@/lib/assistant-reference";
import { AssistantConversationProvider } from "../AssistantConversationProvider";
import { useAssistantConversation, assistantTaskTurnResult, assistantTurnHasUnknownRequest, assistantTurnNeedsResultRefresh } from "../useAssistantConversation";
import { CreationPlanApiError } from "@/lib/api";
import { getAssistantCapabilities } from "@/lib/api/assistant";
import { storeLocalMemberToken } from "@/lib/local-member-auth";
import type { AssistantInputReceipt, AssistantScriptWindowRequest } from "@/lib/types/assistant";
import type { AssistantConversation, AssistantConversationTurn, AssistantStreamEvent, ResourceAdmissionReceipt } from "@/lib/types";
import type { AssistantStoryboardRegeneration } from "@/lib/types/assistant";

const api = vi.hoisted(() => ({
  enqueueAssistantInput: vi.fn(),
  readWindow: vi.fn(),
  withdrawAssistantInput: vi.fn(),
  getAssistantCapabilities: vi.fn(),
  getAssistantTurnTrace: vi.fn(),
  getTaskJobTiming: vi.fn(),
  getCreationTaskTopics: vi.fn(),
  confirmCreationTaskTopic: vi.fn(),
  getCurrentAssistantConversation: vi.fn(),
  listAssistantConversations: vi.fn(),
  listCreationTasks: vi.fn(),
  updateAssistantConversation: vi.fn(),
  createAssistantConversation: vi.fn(),
  resumeAssistantConversation: vi.fn(),
  getAssistantConversation: vi.fn(),
  restoreUnpersistedAssistantTurnDraft: vi.fn(),
  stopAssistantConversationTurn: vi.fn(),
  getAssistantConversationReference: vi.fn(),
  saveAssistantConversationReference: vi.fn(),
  getAgentRunTrajectory: vi.fn(),
  referenceSaved:new Map<string, import("@/lib/types").AssistantConversationReferenceState>(),
}));
vi.mock("@/lib/api", async importOriginal => ({
  ...api,
  CreationPlanApiError: (await importOriginal<typeof import("@/lib/api")>()).CreationPlanApiError,
  taskMediaJobLabel: (await importOriginal<typeof import("@/lib/api")>()).taskMediaJobLabel,
  taskMediaResourceCheckLabel: (await importOriginal<typeof import("@/lib/api")>()).taskMediaResourceCheckLabel,
  getAssistantCapabilities: api.getAssistantCapabilities.mockResolvedValue({
    application_commands: ["/new", "/name <名称>", "/resume <会话ID>", "/help"],
    runtime: { owner: "pi-coding-agent-sdk", version: "1.3.0", status: "ready", reason: "已就绪" },
    pi_tui_commands: { available: false, reason: "不接通", commands: [] },
    extension_commands: { available: false, reason: "当前不可用" },
    skills: { available: true, names: ["source-speech","narration-materials","local-edit"], reason: "按需加载" },
    prompt_templates: { available: true, names: ["review-result"], reason: "按需回读" },
    business_tools: { home: ["read_workspace_context"] },
  }),
  getAgentRunTrajectory: api.getAgentRunTrajectory,
}));

vi.mock("@/lib/api/assistant", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api/assistant")>(),
  enqueueAssistantInput: api.enqueueAssistantInput, withdrawAssistantInput: api.withdrawAssistantInput,
}));

vi.mock("next/navigation", () => ({useRouter: () => ({push: vi.fn()})}));

vi.mock("@/hooks/useLocalMemberIdentity", () => ({ useLocalMemberIdentity: () => ({ token: "trusted-member" }) }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  api.getAssistantConversation.mockReset();
  api.getAssistantTurnTrace.mockReset();
});

vi.mock("@/lib/api/creation-tasks", async original => ({
  ...await original<typeof import("@/lib/api/creation-tasks")>(),
  getCreationTaskScriptWindowRequest: api.readWindow, getTaskJobTiming: api.getTaskJobTiming,
  getCreationTaskTopics: api.getCreationTaskTopics, confirmCreationTaskTopic: api.confirmCreationTaskTopic,
}));

beforeEach(() => {
  localStorage.clear();
  api.getAgentRunTrajectory.mockReset();
  api.readWindow.mockReset();
  api.getTaskJobTiming.mockReset();
  api.referenceSaved.clear();
  api.getAssistantConversationReference.mockImplementation(async (id:string) => api.referenceSaved.get(id) ?? {selected_reference:null,reference_version:0,status:"ready",reason:null});
  api.saveAssistantConversationReference.mockImplementation(async (id:string,reference:import("@/lib/types").AssistantSavedReference|null,version:number) => {
    const value={selected_reference:reference,reference_version:version+1,status:"ready" as const,reason:null};
    api.referenceSaved.set(id,value);return value;
  });
  api.updateAssistantConversation.mockImplementation(async (id: string, update: { draft_text?: string; expected_draft_version?: number; title?: string }) => ({
    ...conversation(), id, title: update.title ?? "新对话", draft_text: update.draft_text ?? "",
    draft_version: (update.expected_draft_version ?? 0) + 1,
  }));
  api.restoreUnpersistedAssistantTurnDraft.mockImplementation(async (id: string, request: {
    user_message: string; expected_draft_version: number;
  }) => ({
    status: "restored",
    conversation: {
      ...conversation(), id, draft_text: request.user_message,
      draft_version: request.expected_draft_version + 1,
    },
  }));
});

function conversation(scopeKind: "home" | "task" = "home", scopeId = scopeKind === "home" ? "home" : "task-one"): AssistantConversation {
  return {
    id: "conversation-one", workspace_id: "workspace-one", scope_kind: scopeKind, scope_id: scopeId,
    title: "新对话", draft_text: "", draft_version: 0, created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:00Z",
    turns: [{
      id: "turn-one", sequence: 1, user_message: "请先读当前方案",
      assistant_text: "已读取 **真实方案**。\n\n下一步可查看「本轮结果」。",
      status: "completed", created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:01Z",
      events: [
        { type: "tool_start", tool_id: 1, label: "读取当前方案" },
        { type: "text_delta", delta: "已读取 **真实方案**。\n\n下一步可查看「本轮结果」。" },
        { type: "tool_end", tool_id: 1, label: "读取当前方案", ok: true, summary: "已读取 1 项方案。" },
        { type: "tool_start", tool_id: 2, label: "检查新建方案" },
        { type: "tool_end", tool_id: 2, label: "检查新建方案", ok: false, summary: "这一步没有完成。" },
      ],
      result: { kind: "plan_preview", plan_preview: { confirmable: false } },
    }],
  };
}

function state(overrides: Record<string, unknown> = {}) {
  return {
    conversation: conversation(), conversations: [], loading: false, error: null,
    createNew: vi.fn(), resume: vi.fn(), rename: vi.fn(), stop: vi.fn(),
    loadList: vi.fn().mockResolvedValue([]), setError: vi.fn(),
    isCurrentConversation: vi.fn((id: string) => id === conversation().id),
    ...overrides,
  } as never;
}

it("keeps the connection prompt when a pending request blocks local editing", () => {
  const saved = conversation("task");
  const props = { input: "调整字幕", onInput: vi.fn(), onSend: vi.fn(), onSendLocalEdit: vi.fn(),
    busy: false, configured: false, scopeLabel: "当前作品" };
  const view = render(<AssistantConversationPanel {...props} state={state({ conversation: saved })}/>);
  expect(screen.getByText("可在本机编辑")).toBeVisible();
  expect(screen.getByRole("link", { name: /可在本机编辑/ })).toHaveAttribute("title", "请说明要改的对象和具体改法。");

  view.rerender(<AssistantConversationPanel {...props} state={state({ conversation: saved, inputRecovery: "pending" })}/>);
  expect(screen.queryByText("可在本机编辑")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "连接文字模型" })).toHaveTextContent("对话未连接");
  expect(screen.getByRole("button", { name: "发送" })).toBeDisabled();
});

it("shows the original bubble and copies the assistant reply without overwriting a draft", async () => {
  const saved = conversation("task");
  const turn: AssistantConversationTurn = {...saved.turns[0], status: "failed", assistant_text: "我已读完当前方案。",
    result: {kind: "failure", message: "等候回复太久，这次未收到完整回答。"}, events: [
      {type: "tool_start", tool_id: 0, label: "读取当前任务"},
      {type: "tool_end", tool_id: 0, label: "读取当前任务（发送前）", ok: true, summary: "已读取"},
      {type: "tool_end", tool_id: 8, label: "读取当前任务发送前", ok: true, summary: "已读取"},
    ]};
  const onInput = vi.fn();
  const props = {state: state({conversation: {...saved, turns: [turn]}}), onInput, onSend: vi.fn(),
    busy: false, configured: true, scopeLabel: "当前作品"};
  const view = render(<AssistantConversationPanel {...props} input="新的草稿" />);
  const message = within(screen.getByRole("article"));
  expect(message.getByText("等候回复太久，这次未收到完整回答。")).toBeVisible();
  expect(message.queryByText(/已执行 .*项步骤/)).not.toBeInTheDocument();
  expect(message.getByText(turn.user_message)).toBeVisible();
  expect(message.queryByRole("button", {name: /查看原要求|复制原要求/})).not.toBeInTheDocument();
  expect(message.queryByRole("button", {name: "恢复到输入框"})).not.toBeInTheDocument();
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", Object.create(navigator, {clipboard: {value: {writeText}}}));
  try {
    fireEvent.click(message.getByRole("button", {name: "复制回复"}));
    expect(writeText).toHaveBeenCalledWith(turn.assistant_text);
    expect(await message.findByRole("button", {name: "已复制"})).toBeEnabled();
  } finally {
    vi.unstubAllGlobals();
  }
  expect(onInput).not.toHaveBeenCalled();
  view.unmount();
  render(<AssistantConversationPanel {...props} input="" />);
  fireEvent.click(screen.getByRole("button", {name: "恢复到输入框"}));
  expect(onInput).toHaveBeenCalledWith(turn.user_message);
});

it.each(["local draft", "saved draft", "saved reference"])("does not restore a failed request over a %s", protectedValue => {
  const saved = conversation();
  saved.turns[0] = {...saved.turns[0], status: "failed", events: [], result: null};
  if (protectedValue === "saved draft") saved.draft_text = "已保存的另一条要求";
  if (protectedValue === "saved reference") saved.selected_reference = {
    kind: "material", label: "另选的片段", selection: {scope: "segment", asset_id: "asset-one", segment_id: "segment-one"},
  };
  const onInput = vi.fn();
  render(<AssistantConversationPanel state={state({conversation: saved, draftText: protectedValue === "local draft" ? "尚在输入的要求" : ""})}
    input="" onInput={onInput} onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>);
  expect(screen.getByText(saved.turns[0].user_message)).toBeVisible();
  expect(screen.queryByRole("button", {name: /恢复到输入框|复制原要求/})).not.toBeInTheDocument();
  expect(onInput).not.toHaveBeenCalled();
});

it.each([false, true])("explains an autosave failure without leaking its details and preserves the draft (conflict %s)", async conflict => {
  const current = conversation();
  api.getCurrentAssistantConversation.mockResolvedValue(current);
  api.listAssistantConversations.mockResolvedValue({items: [current]});
  const diagnostic = "QZX draft failure /private/file 503";
  api.updateAssistantConversation.mockRejectedValueOnce(conflict
    ? new CreationPlanApiError(409, "assistant_draft_conflict", diagnostic) : new Error(diagnostic));
  let controller!: ReturnType<typeof useAssistantConversation>;
  function Harness() {
    controller = useAssistantConversation({scope_kind: "home", scope_id: "home"});
    return <AssistantConversationPanel state={controller} input={controller.draftText} onInput={controller.setDraftText}
      onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>;
  }
  render(<Harness/>);
  const input = screen.getByRole("textbox");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, {target: {value: "尚待保存的片段要求"}});
  expect(await screen.findByRole("alert")).toHaveTextContent(conflict
    ? "草稿未保存，当前文字仍在输入框。请核对对话中的草稿后再试。"
    : "草稿未保存，文字仍在输入框。继续编辑可重新保存。");
  expect(input).toHaveValue("尚待保存的片段要求");
  expect(controller.error).not.toContain(diagnostic);
  expect(document.body).not.toHaveTextContent(diagnostic);
  if (!conflict) {
    fireEvent.change(input, {target: {value: "尚待保存的片段要求，保留原声"}});
    await waitFor(() => expect(controller.conversation?.draft_text).toBe("尚待保存的片段要求，保留原声"));
    expect(input).toHaveValue("尚待保存的片段要求，保留原声");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  }
});

it("uses the verified reason for a service block without leaking diagnostic text", () => {
  const saved = conversation("task");
  const turn: AssistantConversationTurn = {...saved.turns[0], status: "failed", assistant_text: "", events: [],
    result: {kind: "failure", failure_cause: "address_unreachable", message: "ECONNREFUSED https://service.invalid/v1 503"}};
  render(<AssistantConversationPanel state={state({conversation: {...saved, turns: [turn]}})} input=""
    onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品" />);
  expect(screen.getByText("这次没能连接到对话服务。")).toBeVisible();
  expect(screen.getByRole("link", {name: "前往服务设置"})).toHaveAttribute("href", "/settings?section=model");
  expect(screen.queryByText(/ECONNREFUSED|service\.invalid|503/)).not.toBeInTheDocument();
});

it("shows a validated edit proposal outside folded activity and opens the same proposal", async () => {
  const saved = conversation("task");
  const turn: AssistantConversationTurn = {...saved.turns[0], assistant_text: "", events: [
    {type: "tool_end", tool_id: 1, label: "读取当前任务", ok: true, summary: "已读取作品"},
  ], result: {kind: "task_turn", edit_preview: true, response: {edit_preview: {proposal: {
    id: "proposal-test", task_id: saved.scope_id, workspace_id: saved.workspace_id, status: "proposed", summary: "把访谈剪得更紧凑",
    preview: {before: {detail: "60.000 秒"}, after: {detail: "30.000 秒"}},
    operation: {operation_type: "RemoveTimelineRanges", payload: {range_edit: {removed_ranges_ms: [[1000, 31000]], reason: "「重复的介绍」删去重复铺垫"}}},
  }}}}};
  saved.turns = [turn];
  const refresh = vi.fn().mockResolvedValue(saved), open = vi.fn();
  render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input=""
    onInput={vi.fn()} onSend={vi.fn()} onOpenEditProposal={open} busy={false} configured scopeLabel="当前作品" />);
  const steps = screen.getByText("查看过程").closest("details");
  expect(steps).not.toHaveAttribute("open");
  expect(screen.getByText("60 秒 → 30 秒")).toBeVisible();
  expect(screen.getByText(/删去重复铺垫/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name: "查看并应用方案"}));
  await waitFor(() => expect(open).toHaveBeenCalledWith(turn));
});

it("uses a persisted result to locate the exact saved version", () => {
  const saved = conversation("task");
  const turn: AssistantConversationTurn = {...saved.turns[0], assistant_text: "", events: [], result: {
    kind: "task_turn", response: {}, continuation: {task_id: saved.scope_id, status: "confirmed", result_version_id: "version-new"},
  }};
  const locate = vi.fn();
  render(<AssistantConversationPanel state={state({conversation: {...saved, turns: [turn]}})} input=""
    onInput={vi.fn()} onSend={vi.fn()} onOpenResultStage={locate} busy={false} configured scopeLabel="当前作品" />);
  fireEvent.click(screen.getByRole("button", {name: "查看版本"}));
  expect(locate).toHaveBeenCalledWith("montage", turn);
});

it("requires an explicit choice before adopting one of the saved topic candidates", async () => {
  const saved = conversation("task");
  const candidates = ["讲清取舍", "从成果开场"].map((title, index) => ({id: `topic-${index}`, run_id: "run-one",
    title, angle: "以访谈为主线", audience: index ? "第一次观看的观众" : "熟悉产品的观众", outline: ["交待背景", "展示实际效果"],
    selection_status: "unselected"}));
  const topics = {task: {id: saved.scope_id, workspace_id: saved.workspace_id, stage: "topic", stage_status: "waiting_for_user"},
    latest_run: {id: "run-one", status: "succeeded", task_id: saved.scope_id, workspace_id: saved.workspace_id}, candidates, selected_topic_id: null};
  const confirmed = {...topics, selected_topic_id: "topic-1",
    candidates: [candidates[0], {...candidates[1], selection_status: "confirmed"}]};
  api.getCreationTaskTopics.mockResolvedValue(topics);
  api.confirmCreationTaskTopic.mockResolvedValue(confirmed);
  const turn: AssistantConversationTurn = {...saved.turns[0], assistant_text: "", events: [], result: {
    kind: "task_turn", response: {topic_candidates: topics},
  }};
  render(<AssistantConversationPanel state={state({conversation: {...saved, turns: [turn]}})} input="未发送的草稿"
    onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品" />);
  const options = screen.getAllByRole("radio");
  expect(options.every(option => !(option as HTMLInputElement).checked)).toBe(true);
  expect(screen.getByRole("button", {name: "采用所选方案"})).toBeDisabled();
  fireEvent.click(options[1]);
  const adopt = screen.getByRole("button", {name: "采用所选方案"});
  await waitFor(() => expect(adopt).toBeEnabled());
  fireEvent.click(adopt);
  await waitFor(() => expect(api.confirmCreationTaskTopic).toHaveBeenCalledWith(saved.scope_id, "topic-1"));
  expect(await screen.findByText(/已采用.*从成果开场/)).toBeVisible();
  expect(screen.getByRole("textbox")).toHaveValue("未发送的草稿");
});

it("clears the previous workspace model while reading the next workspace default", async () => {
  const capabilities = await api.getAssistantCapabilities();
  api.getAssistantCapabilities.mockResolvedValueOnce({...capabilities, default_llm: {provider: "deepseek"}})
    .mockResolvedValueOnce({...capabilities, default_llm: {provider: "minimax"}});
  const panel = (workspace_id: string) => <AssistantConversationPanel
    state={state({conversation: {...conversation("task"), workspace_id}})} taskModel taskModelMember="member-a"
    input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel("workspace-one"));
  expect(await screen.findByRole("button", {name: "本轮模型：DeepSeek"})).toBeVisible();
  view.rerender(panel("workspace-two"));
  expect(screen.queryByRole("button", {name: "本轮模型：DeepSeek"})).not.toBeInTheDocument();
  expect(await screen.findByRole("button", {name: "本轮模型：MiniMax"})).toBeVisible();
  api.getAssistantCapabilities.mockResolvedValueOnce({...capabilities, default_llm: {provider: "openai"}});
  fireEvent.focus(window);
  expect(await screen.findByRole("button", {name: "本轮模型：OpenAI"})).toBeVisible();
});

it("distinguishes a settled text reply from production without guessing from old messages", () => {
  const saved = conversation("task");
  const answer = "正在为您导出当前时间线成片。";
  const turn = { ...saved.turns[0], assistant_text: answer, events: [{ type: "text_delta" as const, delta: answer }] };
  const panel = (marked: boolean) => (
    <AssistantConversationPanel state={state({ conversation: { ...saved, turns: [{ ...turn,
      result: { kind: "task_turn", ...(marked ? { reply_only: true } : {}) },
    }] } })} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />
  );
  const view = render(panel(true));
  expect(screen.getByText(answer)).toBeVisible();
  expect(screen.queryByText(/本轮仅回复文字/)).not.toBeInTheDocument();
  expect(screen.getByText("仅文字回复")).toBeVisible();
  view.rerender(panel(false));
  expect(screen.getByText(answer)).toBeVisible();
  expect(screen.queryByText("仅文字回复")).not.toBeInTheDocument();
});

it("reads an attached AgentRun from the persisted turn receipt", async () => {
  api.getAgentRunTrajectory.mockResolvedValue({
    run: { state: "succeeded", stage: "internal-stage", progress: 100, waiting_reason: null },
    attempts: [], events: [], jobs: [], consistency: { status: "ready", label: "已核对", reason: null },
    diagnostics: {
      run_id: "run-1", status: "complete", attempt_count: 1, recovery_count: 0,
      current_attempt_id: null, current_attempt_number: 1, resource_wait: null,
      usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [],
      tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0,
      job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0,
      failure_reasons: [], attempts: [],
    },
  });
  const saved = conversation();
  saved.turns = [{ ...saved.turns[0], result: { kind: "task_turn", agent_run_id: "run-1" } }];
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  await waitFor(() => expect(api.getAgentRunTrajectory).toHaveBeenCalledWith("run-1"));
  expect(screen.getByText("查看过程")).toBeVisible();
  expect(screen.queryByText("已完成")).toBeNull();
});

it("keeps the existing conversation unchanged when no AgentRun receipt is present", () => {
  const saved = conversation();
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  expect(screen.getByText("请先读当前方案")).toBeVisible();
  expect(screen.getByText("真实方案")).toBeVisible();
  expect(screen.queryByText("正在处理")).not.toBeInTheDocument();
  expect(api.getAgentRunTrajectory).not.toHaveBeenCalled();
});

it("keeps the existing conversation unchanged when AgentRun loading fails", async () => {
  api.getAgentRunTrajectory.mockRejectedValue(new Error("trajectory unavailable"));
  const saved = conversation();
  saved.turns = [{ ...saved.turns[0], result: { kind: "task_turn", agent_run_id: "run-failed" } }];
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  await waitFor(() => expect(api.getAgentRunTrajectory).toHaveBeenCalledWith("run-failed"));
  expect(screen.getByText("请先读当前方案")).toBeVisible();
  expect(screen.getByText("真实方案")).toBeVisible();
  expect(screen.queryByText("需要核对")).not.toBeInTheDocument();
});

it("waits for a persisted AgentRun receipt before loading trajectory details", async () => {
  const saved = conversation();
  const running = { ...saved.turns[0], status: "running" as const, result: null, updated_at: "2026-10-09T00:00:02Z" };
  saved.turns = [running];
  const view = render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy configured scopeLabel="当前任务" />);

  expect(api.getAgentRunTrajectory).not.toHaveBeenCalled();
  api.getAgentRunTrajectory.mockResolvedValue({
    run: { state: "running", stage: "internal-stage", progress: 42, waiting_reason: null },
    attempts: [], events: [], jobs: [], consistency: { status: "ready", label: "已核对", reason: null },
    diagnostics: {
      run_id: "run-after-refresh", status: "partial", attempt_count: 1, recovery_count: 0,
      current_attempt_id: null, current_attempt_number: 1, resource_wait: null,
      usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [],
      tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0,
      job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0,
      failure_reasons: [], attempts: [],
    },
  });
  view.rerender(<AssistantConversationPanel state={state({ conversation: {
    ...saved,
    turns: [{ ...running, status: "completed", result: { kind: "task_turn", agent_run_id: "run-after-refresh" }, updated_at: "2026-10-09T00:00:03Z" }],
  } })} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  await waitFor(() => expect(api.getAgentRunTrajectory).toHaveBeenCalledWith("run-after-refresh"));
  expect(screen.getByText("查看过程")).toBeVisible();
  expect(screen.queryByText("正在处理")).toBeNull();
});

it("attaches a live AgentRun event to the current turn and loads its trajectory", async () => {
  const initial = conversation();
  initial.turns = [{ ...initial.turns[0], status: "running", result: null }];
  api.getCurrentAssistantConversation.mockResolvedValue(initial);
  api.listAssistantConversations.mockResolvedValue({ items: [initial] });
  api.getAgentRunTrajectory.mockResolvedValue({
    run: { state: "running", stage: "internal-stage", progress: 42, waiting_reason: null },
    attempts: [], events: [], jobs: [], consistency: { status: "ready", label: "已核对", reason: null },
    diagnostics: {
      run_id: "run-live", status: "partial", attempt_count: 1, recovery_count: 0,
      current_attempt_id: null, current_attempt_number: 1, resource_wait: null,
      usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [],
      tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0,
      job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0,
      failure_reasons: [], attempts: [],
    },
  });
  let controller!: ReturnType<typeof useAssistantConversation>;
  function Harness() {
    controller = useAssistantConversation({ scope_kind: "home", scope_id: "home" });
    return <AssistantConversationPanel state={controller} input="" onInput={vi.fn()} onSend={vi.fn()}
      busy={false} configured scopeLabel="首页创作" />;
  }
  render(<Harness />);
  await waitFor(() => expect(controller.loading).toBe(false));
  const stream = controller.bindTurnEvents(initial.id, initial.turns[0].id);

  act(() => stream({ type: "agent_run_attached", turn_id: initial.turns[0].id, agent_run_id: "run-live" }));

  expect(controller.conversation?.turns[0].result).toMatchObject({ agent_run_id: "run-live" });
  await waitFor(() => expect(api.getAgentRunTrajectory).toHaveBeenCalledWith("run-live"));
  expect(await screen.findByText("42%")).toBeVisible();
});

it("shows a completed referenced turn without claiming the promised candidate exists", () => {
  const saved = conversation("task");
  saved.turns = [{ ...saved.turns[0], assistant_text: "候选已生成。",
    events: [{ type: "text_delta", delta: "候选已生成。" }],
    result: { kind: "task_turn", edit_preview: false, reference_edit_outcome: "no_candidate" } }];
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  expect(screen.getByText("本轮未生成可确认的修改候选。")).toBeVisible();
  expect(screen.getByText("候选已生成。")).not.toBeVisible();
  expect(screen.queryByRole("button", { name: "查看并应用方案" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("查看助手原回复"));
  expect(screen.getByText("候选已生成。")).toBeVisible();
});

it("streams an ordinary reference answer and keeps it visible after completion", () => {
  const saved = conversation("task");
  const answer = "手册说明这款设备只可用于室内。";
  const running = { ...saved.turns[0], status: "running" as const, assistant_text: "", result: null,
    events: [{ type: "text_delta" as const, delta: answer }] };
  saved.turns = [running];
  const panel = (conversation: AssistantConversation, busy: boolean) => (
    <AssistantConversationPanel state={state({ conversation })} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={busy} configured scopeLabel="当前任务" />
  );
  const view = render(panel(saved, true));
  expect(screen.getByText(answer)).toBeVisible();

  view.rerender(panel({ ...saved, turns: [{ ...running, status: "completed", assistant_text: answer,
    result: { kind: "task_turn", edit_preview: false } }] }, false));
  expect(screen.getByText(answer)).toBeVisible();
  expect(screen.queryByText("本轮未生成可确认的修改候选。")).not.toBeInTheDocument();
  expect(screen.queryByText("本轮可确认的修改候选有 0 个。")).not.toBeInTheDocument();
});

it.each([
  ["请先给我看修改候选，并等我确认。", "候选已生成，可预览后再确认。"],
  ["给我解释一下下面这句。先给我看修改候选，等我确认后再保存。", "这句话要求先预览，确认后才保存。"],
])("shows a verified empty proposal result alongside the reply to %s", (message, reply) => {
  const saved = conversation("task");
  saved.turns = [{ ...saved.turns[0], user_message: message, assistant_text: reply,
    events: [{ type: "text_delta", delta: reply }],
    result: { kind: "task_turn", edit_preview: false, reference_edit_outcome: "no_registered_candidate" } }];
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  expect(screen.getByText("本轮可确认的修改候选有 0 个。")).toBeVisible();
  expect(screen.getByText(reply)).toBeVisible();
  expect(screen.queryByText("查看助手原回复")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "查看并应用方案" })).not.toBeInTheDocument();
});

it("shows a real business continuation without fabricating a user message or empty edit action", () => {
  const saved = conversation("task");
  saved.turns = [{...saved.turns[0], user_message: "", assistant_text: "已读取实际输出。", status: "failed",
    events: [{type: "goal_continuation_started", source_kind: "business_event", original_turn_id: "original-human-turn",
      source_turn_id: "source-turn", event_id: "real-event"}] as unknown as AssistantConversation["turns"][number]["events"],
    result: null}];
  const rendered = render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
  expect(screen.getByText("继续完成原要求")).toBeVisible();
  expect(rendered.container.querySelector(".assistant-user-message")).toBeNull();
  expect(screen.queryByRole("button", {name: "恢复到输入框"})).not.toBeInTheDocument();
  expect(screen.getByText("未能继续完成原要求。")).toBeVisible();
  expect(screen.getByText("已保存的内容仍保留。")).toBeVisible();
});

function openExecutionRecord(summary = screen.getByText("用量与诊断")) {
  const details = summary.closest("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  return details;
}

async function selectSettingsRecord(saved: AssistantConversation) {
  if (saved.scope_kind === "task") {
    api.listAssistantConversations.mockResolvedValueOnce({ items: [] });
    api.listCreationTasks.mockResolvedValueOnce({ items: [
      { id: saved.scope_id, name: "原作品", workspace_id: saved.workspace_id, updated_at: saved.updated_at },
    ] });
  }
  api.listAssistantConversations.mockResolvedValueOnce({items:[saved]});
  const view = render(<AssistantUsageSettings/>);
  const entry = screen.getByText("对话用量与诊断");
  expect(entry.closest("details")).not.toHaveAttribute("open");
  expect(api.getAssistantTurnTrace).not.toHaveBeenCalled();
  fireEvent.click(entry);
  if (saved.scope_kind === "task") {
    fireEvent.change(await screen.findByRole("combobox", { name: "对话范围" }), { target: { value: "task" } });
    fireEvent.change(await screen.findByRole("combobox", { name: "作品" }), { target: { value: saved.scope_id } });
  }
  fireEvent.change(await screen.findByRole("combobox",{name:"对话"}), {target:{value:saved.id}});
  expect(api.getAssistantTurnTrace).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole("combobox",{name:"轮次"}), {target:{value:saved.turns[0].id}});
  return {view, record:screen.getByRole("region",{name:"轮次诊断详情"})};
}

it("keeps parallel receipts in event order and expanded as the original turn settles", async () => {
  const saved = conversation();
  const now = Date.parse("2026-11-20T03:00:07Z");
  saved.turns[0] = {...saved.turns[0], status: "running", assistant_text: "我先核对开场。", result: null,
    events: [
      {type: "text_delta", delta: "我先核对"},
      {type: "text_delta", delta: "开场。"},
      {type: "tool_start", tool_id: 7, label: "读取原作品"},
      {type: "tool_start", tool_id: 7, label: "读取原作品"},
      {type: "tool_start", tool_id: 8, label: "检查素材", display_target: "开场镜头", at: new Date(now - 7000).toISOString()},
    ]};
  const reading = {current: new Map<string, Map<string, boolean>>()};
  api.getAssistantTurnTrace.mockResolvedValueOnce({
    turn_id: "turn-one", conversation_id:"conversation-one", events: [{type: "tool_end", label: "检查素材"}], next_before: null, provider_usage: null,
    usage_status: "unknown", duration_ms: null,
  });
  const panel = () => <AssistantConversationPanel state={state({conversation:saved, historyExpandedDetails:reading})} input=""
    onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>;
  function atCurrentTime<T>(renderView: () => T) {
    const clock = vi.spyOn(Date, "now").mockReturnValue(now);
    try { return renderView(); } finally { clock.mockRestore(); }
  }
  const view = atCurrentTime(() => render(panel()));
  expect(screen.getByRole("status")).toHaveTextContent("正在检查素材 · 另 1 项");
  expect(within(screen.getByRole("status")).getByText("7 秒")).toBeVisible();
  const preamble = screen.getByText("我先核对开场。");
  expect(preamble.compareDocumentPosition(screen.getByText("正在检查素材")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

  expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
  expect(api.getAssistantTurnTrace).not.toHaveBeenCalled();
  saved.turns[0].events.push({type:"tool_end", tool_id:8, label:"检查素材", ok:true, summary:"实际返回 3 段。", at:new Date(now - 5000).toISOString()});
  view.rerender(panel());
  expect(screen.getByText("正在读取原作品")).toBeVisible();
  expect(screen.queryByText("7 秒")).not.toBeInTheDocument();
  const receipt = openExecutionRecord(screen.getByText("检查素材", {exact:true}));
  expect(within(receipt).getByText("实际返回 3 段。")).toBeVisible();

  saved.turns[0].events.push({type:"tool_end", tool_id:7, label:"读取原作品", ok:true, summary:"已核对原作品。", at:new Date(now - 2000).toISOString()});
  atCurrentTime(() => view.rerender(panel()));
  expect(screen.getByRole("status")).toHaveTextContent("正在处理");
  expect(screen.getByText("2 秒")).toBeVisible();
  expect(screen.queryByText("5 秒")).not.toBeInTheDocument();

  saved.turns[0] = {...saved.turns[0], assistant_text:"我先核对开场。核对完毕。",
    events: [...saved.turns[0].events, {type:"text_delta", delta:"核对完毕。"}]};
  view.rerender(panel());
  expect(screen.getByText("核对完毕。")).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("正在处理");

  saved.turns[0] = {...saved.turns[0], status:"completed", assistant_text:"我先核对开场。核对完毕。原版本保留。"};
  view.rerender(panel());
  expect(screen.getByText("核对完毕。原版本保留。")).toBeVisible();
  expect(screen.getAllByText("我先核对开场。")).toHaveLength(1);
  const completed = screen.getByText("查看过程").closest("details")!;
  expect(within(completed).getAllByRole("listitem").map(item => item.querySelector(".assistant-activity-name")?.textContent))
    .toEqual(["读取原作品", "检查素材"]);
  expect(completed).toBe(receipt);
  expect(completed).toHaveAttribute("open");
  expect(within(completed).getByText("实际返回 3 段。")).toBeVisible();
  expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
  const {record} = await selectSettingsRecord(saved);
  expect(await within(record).findByLabelText("本轮用量")).toHaveTextContent("未提供");
  expect(within(record).queryByText(/检查素材/)).not.toBeInTheDocument();
  expect(api.getAssistantTurnTrace).toHaveBeenCalledExactlyOnceWith("turn-one");
});

it("summarizes completed calls by their public action labels and retains the full receipts", () => {
  const saved = conversation();
  const labels = ["读取文件", "编排受控业务工具", "读取文件", "查看当前文案", "保存镜头", "保存镜头"];
  saved.turns[0].events = labels.map((label, index) => ({
    type: "tool_end", tool_id: index + 1, label, ok: index !== 1, summary: `已保存 ${index + 1} 个镜头。`,
  }));
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>);
  const summary = screen.getByText("查看过程");
  expect(screen.queryByText("编排受控业务工具")).not.toBeInTheDocument();
  expect(screen.getByText("整理剪辑操作")).not.toBeVisible();
  expect(summary.closest("details")).not.toHaveAttribute("open");
  expect(screen.getAllByText("保存镜头").every(item => !item.closest("details")?.open)).toBe(true);
  const receipts = within(openExecutionRecord(summary)).getByRole("list", {name: "操作回执"});
  expect(within(receipts).getAllByRole("listitem")).toHaveLength(6);
  expect(within(receipts).getAllByText("保存镜头")).toHaveLength(2);
  expect(within(receipts).getByText("整理剪辑操作")).toBeVisible();
  expect(within(receipts).getByText("这一步没完成。")).toBeVisible();
  expect(within(receipts).getByText("已保存 6 个镜头。")).toBeVisible();
});

it.each([
  ["only the settled suffix", "核对完成，两项都是只读查询。"],
  ["the full saved reply", "我先核对当前任务。核对完成，两项都是只读查询。"],
])("keeps event-ordered work notes when the server returns %s", (_shape, savedText) => {
  const saved = conversation();
  saved.turns[0].assistant_text = savedText;
  saved.turns[0].events = [
    {type: "text_delta", delta: "我先核对当前任务。"},
    {type: "tool_start", tool_id: 9, label: "读取当前任务"},
    {type: "tool_end", tool_id: 9, label: "读取当前任务", ok: true, summary: "已返回任务事实。"},
    {type: "text_delta", delta: "旧的流式结论。"},
  ];
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByText("我先核对当前任务。")).toBeVisible();
  if (savedText !== "我先核对当前任务。") {
    expect(screen.getByText("核对完成，两项都是只读查询。")).toBeVisible();
  }
  expect(screen.queryByText("旧的流式结论。")).not.toBeInTheDocument();
});

it("marks a failed duplicate attempt as historical after the same action succeeds", () => {
  const saved = conversation();
  saved.turns[0].events = [
    {type:"tool_end", tool_id:11, label:"保存素材", ok:false, summary:"未执行保存。", failure:{
      submission_effect:"not_submitted", reason:"按工具参数契约补齐后再提交。", repair_action:"请补齐参数后重试。",
    }},
    {type:"text_delta", delta:"重新核对后继续保存。"},
    {type:"tool_end", tool_id:12, label:"保存素材", ok:true, summary:"已保存 1 项素材。"},
  ];
  saved.turns[0].assistant_text = "素材已保存。";
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>);
  const activity = screen.getByLabelText("本轮操作");
  expect(activity).not.toHaveAttribute("open");
  expect(within(activity).getByText("这一步没有开始。")).not.toBeVisible();
  fireEvent.click(activity.querySelector("summary")!);
  expect(within(activity).getByText("这一步没有开始。")).toBeVisible();
  expect(document.body).not.toHaveTextContent("按工具参数契约补齐后再提交。");
  expect(within(activity).getByText("已保存 1 项素材。")).toBeVisible();
  expect(screen.queryByText("请补齐参数后重试。")).not.toBeInTheDocument();
});

it("keeps a pre-tool work note in either language when the answer only arrives at settlement", () => {
  const saved = conversation();
  saved.turns[0].assistant_text = "Two versions are available.";
  saved.turns[0].events = [{type:"text_delta", delta:"Checking the timeline."},
    {type:"tool_end", tool_id:1, label:"读取时间线", ok:true, summary:"已读取"}];
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>);
  const operation = screen.getByText("读取时间线");
  expect(screen.getByText("Checking the timeline.").compareDocumentPosition(operation) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(operation.compareDocumentPosition(screen.getByText("Two versions are available.")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it("keeps rewritten saved replies and never replays superseded text deltas", () => {
  const saved = conversation();
  saved.turns[0].assistant_text = "服务端核对后的正文与实际保存回执。";
  saved.turns[0].events = [
    {type: "tool_start", tool_id: 1, label: "核对回执"},
    {type: "tool_end", tool_id: 1, label: "核对回执", ok: true, summary: "已核对"},
    {type: "text_delta", delta: "未核对的话。"},
  ];
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByText("服务端核对后的正文与实际保存回执。")).toBeVisible();
  expect(screen.queryByText("未核对的话。")).not.toBeInTheDocument();
  expect(screen.getByText("核对结果").closest("details")).not.toHaveAttribute("open");
});

it("loads earlier persisted trace events and keeps the newest page visible", async () => {
  const sameTime = "2026-10-09T00:00:01.000Z";
  api.getAssistantTurnTrace.mockImplementation(async (_turnId: string, before?: number | null) => ({
    turn_id: "turn-one", conversation_id: "conversation-one", session_id: null, status: "completed",
    sequence: 1, created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:01Z",
    events: before == null ? [
      { type: "business_result", event_id: "same-receipt", status: "confirmed" },
      { type: "tool_start", step: 5, label: "事件5" },
      { type: "tool_start", step: 6, label: "事件6" },
      { type: "tool_end", step: 7, parent_event_id: "clock-reversed", tool_call_ref: "reversed",
        label: "倒序计时", at: "2026-10-09T00:00:00.900Z", duration_ms: 0 },
      { type: "tool_end", step: 8, parent_event_id: "clock-zero", tool_call_ref: "zero",
        label: "同刻计时", at: sameTime, duration_ms: 0 },
    ] : [
      { type: "tool_start", step: 1, label: "事件1" },
      { type: "business_result", event_id: "earlier-receipt", status: "confirmed" },
      { type: "business_result", event_id: "same-receipt", status: "confirmed" },
      { type: "tool_start", step: 2, label: "事件2" },
      { type: "tool_start", step: 3, event_id: "clock-reversed", tool_call_ref: "reversed", label: "倒序计时", at: sameTime },
      { type: "tool_start", step: 4, event_id: "clock-zero", tool_call_ref: "zero", label: "同刻计时", at: sameTime },
    ],
    event_count: 11, events_returned: before == null ? 5 : 6, next_before: before == null ? 6 : null,
    tool_counts: {}, compaction_count: 0, provider_usage: null, usage_status: "unknown", usage_source: null,
    associations: [], business_status: null, evidence_candidates: [], started_at: null, ended_at: null,
    duration_ms: null, failure_class: null, retry_count: 0,
  }));
  const saved = conversation();
  saved.turns[0].events = [];
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前任务"/>);
  expect(api.getAssistantTurnTrace).not.toHaveBeenCalled();
  expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
  const {record} = await selectSettingsRecord(saved);
  expect(await within(record).findByLabelText("本轮用量")).toBeVisible();
  expect(within(record).getByText("费用").parentElement).toHaveTextContent("未提供");
  expect(within(record).getByText("开始工具调用：事件6")).toBeVisible();
  for (const label of ["倒序计时", "同刻计时"]) {
    expect(within(record).getByText(`工具调用返回：${label}`).closest("li")).toHaveTextContent("执行耗时 未知");
  }
  fireEvent.click(within(record).getByRole("button", {name: "加载更早记录"}));
  expect(await within(record).findByText("开始工具调用：事件1")).toBeVisible();
  expect(within(record).getByText("开始工具调用：事件2")).toBeVisible();
  expect(within(record).getByText("工具调用：倒序计时").closest("li")).toHaveTextContent("执行耗时 未知");
  expect(within(record).getByText("工具调用：同刻计时").closest("li")).toHaveTextContent("执行耗时 0 毫秒");
  expect(within(record).getByText("开始工具调用：事件5")).toBeVisible();
  expect(within(record).getByText("开始工具调用：事件6")).toBeVisible();
  expect(within(record).getAllByText("收到业务回执")).toHaveLength(2);
  expect(api.getAssistantTurnTrace).toHaveBeenNthCalledWith(2, "turn-one", 6);
});

it("retries an unreadable execution record locally and exposes measured usage without rendering raw tool data", async () => {
  const saved = conversation();
  saved.turns[0].events = [{ type:"tool_end", tool_id:7, label:"读取当前资料", ok:true,
    summary:'{"authorization":"private-fixture"}' }];
  saved.turns[0].result = { kind:"reply", model:"qwen-test" };
  api.getAssistantTurnTrace.mockRejectedValueOnce(new Error("HTTP 503")).mockResolvedValueOnce({
    turn_id:"turn-one", conversation_id:"conversation-one", events:[
      {type:"tool_end", tool_name:"read_sources", status:"succeeded"},
      {type:"private_reasoning", label:"private-reasoning-fixture"},
      {type:"retry", status:"completed", label:"/Users/private/test.json"},
    ], next_before:null, provider_usage:{ input:3250, output:12, cacheRead:0 },
    usage_status:"known", usage_source:"provider", duration_ms:2350, retry_count:1,
    usage_details:{provider:"qwen", model:"qwen-test", input_tokens:3250, output_tokens:12,
      latency_ms:1800, estimated_cost:{amount:0.012, currency:"USD", status:"estimated", source:"sdk_catalog"}},
  });
  const send = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="待保留的草稿" onInput={vi.fn()} onSend={send}
    busy={false} configured scopeLabel="当前任务"/>);
  const {record} = await selectSettingsRecord(saved);
  fireEvent.click(await within(record).findByRole("button", {name:"重试读取记录"}));
  const usage = await within(record).findByLabelText("本轮用量");
  expect(usage).toHaveTextContent("供应商实测");
  expect(usage).toHaveTextContent("输入 3,250");
  expect(usage).toHaveTextContent("缓存读取 0");
  expect(usage).toHaveTextContent("模型耗时");
  expect(usage).toHaveTextContent("1.8 秒");
  expect(usage).toHaveTextContent("整轮耗时");
  expect(usage).toHaveTextContent("2.35 秒");
  expect(usage).toHaveTextContent("0.012 USD（估算）");
  expect(usage).toHaveTextContent("qwen-test");
  expect(within(record).getByText("内部重试 1 次")).toBeVisible();
  expect(within(record).getByText("模型首段文字等待：未知（没有模型请求计时记录）。")).toBeVisible();
  expect(record).not.toHaveTextContent(/private-fixture|private-reasoning-fixture|read_sources|\/Users\//);
  expect(api.getAssistantTurnTrace).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("textbox")).toHaveValue("待保留的草稿");
  expect(send).not.toHaveBeenCalled();
});

it("keeps local edit timing without presenting missing model usage as unknown", async () => {
  const saved = conversation("task");
  saved.turns[0].result = { kind: "task_turn", timeline_action: "apply",
    response: { provider: "local", model: "本地编辑" } };
  api.getAssistantTurnTrace.mockResolvedValueOnce({
    turn_id: saved.turns[0].id, conversation_id: saved.id, usage_status: "unknown", model_attempts: [],
    duration_ms: 87, events: [],
  });
  const {record} = await selectSettingsRecord(saved);
  expect(await within(record).findByText("本轮未调用模型。")).toBeVisible();
  expect(record).toHaveTextContent("87 毫秒");
  expect(record).not.toHaveTextContent(/本地编辑|费用|模型首段文字等待|Token/);
});

it("separates first model text from overlapping tool durations and leaves missing clocks unknown", async () => {
  const saved = conversation();
  const timestamp = (ms: number) => new Date(Date.UTC(2026, 11, 11, 7, 0, 0, ms)).toISOString();
  api.getAssistantTurnTrace.mockResolvedValueOnce({
    turn_id: saved.turns[0].id, conversation_id: saved.id, usage_status: "unknown", duration_ms: 5000,
    model_attempts: [
      { id: "attempt-1", status: "failed", started_at_ms: Date.parse(timestamp(0)), first_text_ms: null, latency_ms: 60 },
      { id: "attempt-2", status: "succeeded", started_at_ms: Date.parse(timestamp(100)), first_text_ms: 350, latency_ms: 1400 },
      { id: "attempt-3", status: "succeeded", started_at_ms: null, first_text_ms: 0, latency_ms: null },
      { id: "attempt-4", status: "interrupted", first_text_ms: 300, latency_ms: 100 },
    ],
    events: [
      { type: "tool_start", event_id: "start-a", tool_call_ref: "a", label: "读取资料", at: timestamp(200) },
      { type: "tool_start", event_id: "start-b", tool_call_ref: "b", label: "读取资料", at: timestamp(400) },
      { type: "tool_end", event_id: "end-b", parent_event_id: "start-b", tool_call_ref: "b", status: "succeeded", at: timestamp(600), duration_ms: 200 },
      { type: "tool_end", event_id: "end-a", parent_event_id: "start-a", tool_call_ref: "a", status: "failed", at: timestamp(900), duration_ms: 700 },
      { type: "tool_start", event_id: "start-c", tool_call_ref: "c", label: "等待回执", at: timestamp(950) },
      { type: "tool_start", event_id: "start-d", tool_call_ref: "d", label: "读取来源" },
      { type: "tool_end", event_id: "end-d", tool_call_ref: "d", status: "succeeded", at: timestamp(1200) },
      { type: "tool_start", event_id: "start-e", tool_call_ref: "e", label: "时间点错序", at: timestamp(1300) },
      { type: "tool_end", event_id: "end-e", tool_call_ref: "e", status: "succeeded", at: timestamp(1250), duration_ms: 0 },
      { type: "tool_end", event_id: "end-f", label: "bash fixture-command", at: timestamp(1400), duration_ms: 500 },
    ],
    associations: [{ kind: "job", ref: "persisted-job-ref" }],
  });

  const { record } = await selectSettingsRecord(saved);
  const timing = within(await within(record).findByRole("region", { name: "阶段耗时" }));
  const attempts = within(timing.getByRole("list", { name: "模型请求耗时" })).getAllByRole("listitem");
  expect(attempts[0]).toHaveTextContent("首段文字等待 未知");
  expect(attempts[0]).toHaveTextContent("请求总耗时 60 毫秒");
  expect(attempts[1]).toHaveTextContent("首段文字等待 350 毫秒");
  expect(attempts[1]).toHaveTextContent("请求总耗时 1.4 秒");
  expect(attempts[1].querySelector("time")).toHaveAttribute("datetime", timestamp(100));
  expect(attempts[2]).toHaveTextContent("请求开始 未知");
  expect(attempts[2]).toHaveTextContent("首段文字等待 0 毫秒");
  expect(attempts[3]).toHaveTextContent("首段文字等待 未知");

  const tools = within(timing.getByRole("list", { name: "工具执行耗时" })).getAllByRole("listitem");
  expect(tools).toHaveLength(6);
  expect(tools[0]).toHaveTextContent("执行耗时 700 毫秒");
  expect(tools[1]).toHaveTextContent("执行耗时 200 毫秒");
  expect([...tools[0].querySelectorAll("time")].map(time => time.dateTime)).toEqual([timestamp(200), timestamp(900)]);
  expect([...tools[1].querySelectorAll("time")].map(time => time.dateTime)).toEqual([timestamp(400), timestamp(600)]);
  expect(tools[2]).toHaveTextContent("返回 未知");
  expect(tools[3]).toHaveTextContent("开始 未知");
  for (const row of tools.slice(2)) expect(row).toHaveTextContent("执行耗时 未知");
  expect(tools[5]).not.toHaveTextContent("fixture-command");
  expect(timing.getByText(/设备排队耗时：未知。媒体执行耗时：未知/)).toBeVisible();
  expect(api.getAssistantTurnTrace).toHaveBeenCalledExactlyOnceWith(saved.turns[0].id);
  expect(api.getTaskJobTiming).not.toHaveBeenCalled();
});

it.each(["task_turn", "failure"] as const)("reads the original job's mixed media timing from a persisted %s turn", async kind => {
  const saved = conversation("task");
  const job = { id: "original-job", kind: "creation_task_execution", status: "succeeded" };
  if (kind === "failure") saved.turns[0].status = "failed";
  saved.turns[0].result = { kind, goal_business_actions: [{ kind: "execution_status", id: job.id }],
    response: { execution_status: { task_id: saved.scope_id, job } } };
  api.getAssistantTurnTrace.mockResolvedValueOnce({
    turn_id: saved.turns[0].id, conversation_id: saved.id, usage_status: "unknown", events: [],
    associations: [{ kind: "job", ref: "opaque-neighbor" }],
  });
  const started = "2026-12-09T05:24:40.953848Z";
  const settled = "2026-12-09T05:24:44.675760Z";
  const response = { workspace_id: saved.workspace_id, task_id: saved.scope_id, job_id: job.id, device_queue_ms: null,
    ...(kind === "task_turn" ? { device_queue_windows: [
      { request_id: "original-picture", phase: null, attempt_number: null, epoch: null, permit_generation: 10,
        queued_at: null, granted_at: null, duration_ms: null },
      { request_id: "original-picture", phase: "picture_fragment", attempt_number: 1, epoch: 74, permit_generation: 11,
        queued_at: started, granted_at: started, duration_ms: 0 },
      { request_id: "original-audio", phase: "audio_delivery", attempt_number: 1, epoch: 75, permit_generation: 12,
        queued_at: started, granted_at: settled, duration_ms: 3722 },
      { request_id: "original-picture", phase: "picture_fragment", attempt_number: 1, epoch: 76, permit_generation: 13,
        queued_at: settled, granted_at: "2026-12-09T05:24:45.675760Z", duration_ms: 1000 },
    ] } : {}),
    media_units: [
      { phase: "picture_fragment", started_at: started, settled_at: settled, duration_ms: 3722 },
      { phase: "picture_fragment", started_at: "2026-12-09T05:24:54.063770Z", settled_at: null, duration_ms: null },
    ] };
  api.getTaskJobTiming.mockResolvedValueOnce({ ...response, job_id: "newer-job" }).mockResolvedValueOnce(response);

  const { record } = await selectSettingsRecord(saved);
  expect(await within(record).findByRole("alert")).toHaveTextContent("暂时无法读取这次作业的阶段记录");
  expect(within(record).queryByText("执行耗时 3.72 秒")).not.toBeInTheDocument();
  fireEvent.click(within(record).getByRole("button", { name: "重读阶段记录" }));
  const units = within(await within(record).findByRole("list", { name: "媒体执行耗时" })).getAllByRole("listitem");
  expect(units[0]).toHaveTextContent("画面渲染");
  expect(units[0]).toHaveTextContent("执行耗时 3.72 秒");
  expect(Array.from(units[0].querySelectorAll("time"), time => time.dateTime))
    .toEqual([new Date(started).toISOString(), new Date(settled).toISOString()]);
  expect(units[1]).toHaveTextContent("结算 未知");
  expect(units[1]).toHaveTextContent("执行耗时 未知");
  if (kind === "task_turn") {
    const queueRows = within(within(record).getByRole("list", { name: "设备排队耗时" })).getAllByRole("listitem");
    expect(queueRows[0]).toHaveTextContent("排队耗时 未知");
    expect(queueRows[0]).toHaveTextContent("尝试 未知 · 入队轮次 未知 · 许可代次 10");
    expect(queueRows[1]).toHaveTextContent("画面渲染");
    expect(queueRows[1]).toHaveTextContent("设备请求 original-picture");
    expect(queueRows[1]).toHaveTextContent("尝试 1 · 入队轮次 74 · 许可代次 11");
    expect(queueRows[1]).toHaveTextContent("排队耗时 0 毫秒");
    expect(queueRows[2]).toHaveTextContent("音频交付");
    expect(queueRows[2]).toHaveTextContent("设备请求 original-audio");
    expect(queueRows[2]).toHaveTextContent("尝试 1 · 入队轮次 75 · 许可代次 12");
    expect(queueRows[2]).toHaveTextContent("排队耗时 3.722 秒");
    expect(Array.from(queueRows[2].querySelectorAll("time"), time => time.dateTime))
      .toEqual([new Date(started).toISOString(), new Date(settled).toISOString()]);
    expect(queueRows[3]).toHaveTextContent("设备请求 original-picture");
    expect(queueRows[3]).toHaveTextContent("尝试 1 · 入队轮次 76 · 许可代次 13");
  } else {
    expect(within(record).getByText(/设备排队耗时：未知/)).toBeVisible();
  }
  expect(api.getTaskJobTiming.mock.calls.map(([taskId, jobId]) => [taskId, jobId])).toEqual([
    [saved.scope_id, job.id], [saved.scope_id, job.id],
  ]);
});

it.each(["failure", "api_restarted", "api_shutdown"])("opens the interrupted original reply only with its persisted execution proof (%s)", reason => {
  const saved = conversation("task");
  const turn = saved.turns[0];
  turn.status = "failed";
  const job = { id: "original-job", kind: "creation_task_execution" };
  const execution = { task_id: saved.scope_id, job };
  const proof = { kind: "execution_status", id: job.id };
  turn.result = { ...(reason === "failure" ? { kind: "failure" } : { reason }),
    response: { turn_id: turn.id, execution_status: execution }, goal_business_actions: [proof] };
  const open = vi.fn();
  const panel = () => <AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel());
  const action = screen.getByRole("button", { name: "查看本次制作" });
  fireEvent.click(action);
  expect(open).toHaveBeenCalledExactlyOnceWith("original-job", turn, action);
  const original = () => originalProductionJob(saved, turn.id);
  const diagnose = () => originalProductionJobForDiagnostics(saved, turn.id);
  const hidden = () => {
    view.rerender(panel());
    expect(screen.queryByRole("button", { name: "查看本次制作" })).not.toBeInTheDocument();
  };
  expect(original()).toMatchObject({ jobId: job.id, turnId: turn.id, workspaceId: saved.workspace_id, conversationId: saved.id,
    versionId: null, outputNotChecked: false });
  expect(originalProductionJob(saved, "other-turn")).toBeNull();
  expect(originalProductionJob({ ...saved, scope_id: "other-task" }, turn.id)).toBeNull();
  expect(originalProductionJob({ ...saved, scope_kind: "home" }, turn.id)).toBeNull();
  turn.result.submission_effect = "unknown";
  hidden();
  delete turn.result.submission_effect;
  turn.result.continuation = { status: "unknown" };
  hidden();
  delete turn.result.continuation;
  turn.result.response = { turn_id: "other-turn", execution_status: execution };
  hidden();
  turn.result.response = { turn_id: turn.id, execution_status: execution };
  turn.result.goal_business_actions = [];
  hidden();
  turn.result.goal_business_actions = [{ ...proof, input_id: "input-other" }];
  hidden();
  turn.result.goal_business_actions = [proof];
  const goal = { original_turn_id: turn.id, current_turn_id: turn.id, task_id: saved.scope_id,
    conversation_id: saved.id, workspace_id: saved.workspace_id, status: "waiting_result" };
  turn.result.goal_continuation = { ...goal, conversation_id: "another-conversation" };
  hidden();
  turn.result.goal_continuation = { ...goal, workspace_id: "another-workspace" };
  hidden();
  turn.result.goal_continuation = { ...goal, status: "waiting_unknown" };
  hidden();
  turn.result.goal_continuation = { ...goal, status: "production_completed", production_result: {
    scope: "production", job_id: "replacement", status: "succeeded", timeline_version_id: "replacement-version", video_ready: true,
  } };
  hidden();
  turn.result.goal_continuation = goal;
  view.rerender(panel());
  expect(screen.getByRole("button", { name: "查看本次制作" })).toBeVisible();

  turn.events.push({
    type: "assistant_input", input_id: "input-current", target_turn_id: turn.id,
    message: "继续按本轮说明处理", mode: "steer", status: "interrupted", reason: null,
    created_at: turn.created_at, updated_at: turn.updated_at,
  });
  turn.result.goal_business_actions = [{ ...proof, input_id: "input-old" }];
  expect(diagnose()).toBeNull();
  turn.result.goal_business_actions = [proof];
  hidden();
  turn.result.goal_business_actions = [{ ...proof, input_id: "input-current" }];
  expect(diagnose()?.jobId).toBe(job.id);
  hidden();
});

function projectedTaskConversation(status: "queued" | "unknown" | "proposed" | "confirmed" | "rejected"): AssistantConversation {
  const saved = conversation("task");
  const continuation = status === "queued" ? undefined : {type: "business_result", event_id: `event-${status}`,
    task_id: "task-one", status, actionable: status === "proposed", job_id: "job-preview", proposal_id: "proposal-preview",
    base_version_id: "version-base", result_version_id: status === "confirmed" ? "version-saved" : null,
    waiting_reason: status === "proposed" ? "请查看实际修改预览，再采用或拒绝。" : null};
  saved.turns = [{...saved.turns[0], assistant_text: "原始模型回复结束，后台结果仍以回读为准。", events: [],
    result: {kind: "task_turn", edit_preview: status === "proposed" || status === "confirmed",
      continuation, response: {reply: "预览结果", provider: "fixture", model: "fixture", script_draft: null,
        execution_action: null, execution_status: null, topic_candidates: null,
        edit_preview: status === "proposed" ? {intent: {task_id: "task-one"}, proposal: {id: "proposal-preview", task_id: "task-one", workspace_id: "workspace-one", status: "proposed"}} : null,
        media_job: status === "queued" ? {job_id: "job-preview", status: "queued", result_kind: "edit_preview",
          result_url: "/api/creation-tasks/task-one/media-jobs/job-preview", base_version_id: "version-base",
          result: null, waiting_reason: "等待本机资源可用", failure_reason: null, repair_action: null} : null,
        edit_request: status === "unknown" ? {task_id: "task-one", request_id: "request-original", phase: "preview",
          status: "unknown", query_url: "/api/creation-tasks/task-one/assistant/edit-requests/request-original?phase=preview",
          input_digest: null, result: null, submitted_input: {operation_type: "ReplaceClip", clip_id: "second"}} : null}}}];
  return saved;
}

it("renders one saved conclusion when an old edit reply repeats multiple generations of receipts", () => {
  const saved = projectedTaskConversation("confirmed");
  const turn = saved.turns[0];
  turn.assistant_text = [
    "保留核心论点，删去两处重复。 保留原素材与原声；这是草稿区间变化，听感与切点须用实际预览检查，可整组撤销。",
    "请在工作台确认后应用本提案；确认修改不等于完整成片已生成，成片以实际输出结果为准。",
    "修改预览已完成，可以查看并决定是否采用；当前草稿尚未改变。",
    "修改方案已准备好，可以查看并决定是否采用。",
    "修改已应用并保存到草稿，可撤销；成片尚未重新生成。",
    "修改已保存到草稿，可撤销。",
    "保存时已确认制作权限，尚未检查电脑是否能开始制作。",
  ].join("\n\n");
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={vi.fn()} busy={false} configured scopeLabel="当前作品" />);

  expect(screen.getByText("修改已保存到草稿，可撤销。")).toBeVisible();
  expect(screen.queryByText(/工作台确认|制作权限|草稿尚未改变|处理详情/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /查询.*结果/ })).not.toBeInTheDocument();
});

it.each(["unknown", "proposed"] as const)("gives an actual %s request precedence over a stale empty result", status => {
  const saved = projectedTaskConversation(status);
  saved.turns[0].result!.reference_edit_outcome = "no_registered_candidate";
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  expect(screen.queryByText("本轮可确认的修改候选有 0 个。")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: status === "unknown" ? "查询原操作结果" : "查看并应用方案" })).toBeVisible();
});

it("distinguishes a refused output check from discarding an edit proposal", () => {
  const saved = projectedTaskConversation("rejected");
  const response = saved.turns[0].result!.response as Record<string, unknown>;
  response.edit_request = {task_id:"task-one", request_id:"original-observation", phase:"observation",
    status:"rejected", query_url:"/api/creation-tasks/task-one/assistant/edit-requests/original-observation?phase=observation"};
  render(<AssistantConversationPanel state={state({conversation:saved})} input="保留草稿" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
  expect(screen.getByText("本次输出检查已被拒绝；原成片保留。")).toBeVisible();
  expect(screen.queryByText(/修改方案已放弃/)).not.toBeInTheDocument();
  expect(screen.getByRole("textbox")).toHaveValue("保留草稿");
});

it.each([
  ["查看当前文案", "script", {script_draft: {task_id:"task-one", id:"draft-version", updated_at:"2026-11-19T08:00:00Z"}}],
  ["查看当前配音", "narration", {segment_revision: {revision: {task_id:"task-one", status:"succeeded",
    adoption:{status:"current", current_timeline_version_id:"voice-version"}}}}],
  ["查看当前剪辑", "montage", {timeline_restore: {receipt: {task_id:"task-one", status:"applied", result_version_id:"restored-version"}}}],
] as const)("opens the persisted result via %s without submitting or reading a proposal", (label, stage, receipt) => {
  const saved = projectedTaskConversation("queued");
  const turn = saved.turns[0];
  turn.result = {kind:"task_turn", response:receipt};
  const open = vi.fn(), send = vi.fn(), proposal = vi.fn(), refresh = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved, refresh})} input="正在编辑的下一条要求"
    onInput={vi.fn()} onSend={send} onOpenEditProposal={proposal} onOpenResultStage={open} busy={false} configured scopeLabel="当前任务"/>);
  fireEvent.click(screen.getByRole("button", {name:label}));
  expect(open).toHaveBeenCalledExactlyOnceWith(stage, turn);
  expect(screen.getByRole("textbox")).toHaveValue("正在编辑的下一条要求");
  expect(send).not.toHaveBeenCalled();
  expect(proposal).not.toHaveBeenCalled();
  expect(refresh).not.toHaveBeenCalled();
});

it("locates a saved result after the reply failed without offering to replay the edit", () => {
  const saved = conversation("task");
  saved.turns[0] = {...saved.turns[0], status:"failed", result:{kind:"task_turn", response:{
    script_draft:{task_id:"task-one", id:"draft-version", updated_at:"2026-11-19T08:00:00Z"},
  }}};
  const open = vi.fn(), send = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={send}
    onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.queryByRole("button", {name:"恢复到输入框"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name:"查看当前文案"}));
  expect(open).toHaveBeenCalledExactlyOnceWith("script", saved.turns[0]);
  expect(send).not.toHaveBeenCalled();
});

it("does not navigate from model claims, another task's receipt, or a proposed edit", () => {
  const saved = projectedTaskConversation("proposed");
  const turn = saved.turns[0];
  turn.assistant_text = "文案、配音和剪辑都已保存。";
  const open = vi.fn(), onOpenEditProposal = vi.fn();
  const panel = () => <AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenEditProposal={onOpenEditProposal} onOpenResultStage={open} busy={false} configured scopeLabel="当前任务"/>;
  const view = render(panel());
  expect(screen.getByRole("button", {name:"查看并应用方案"})).toBeVisible();
  expect(screen.queryByRole("button", {name:/查看当前(?:文案|配音|剪辑)/})).not.toBeInTheDocument();
  for (const response of [undefined, {script_draft:{task_id:"another-task", id:"draft-version", updated_at:"2026-11-19T08:00:00Z"}},
    {segment_revision:{revision:{task_id:"task-one", status:"succeeded", adoption:{status:"candidate", current_timeline_version_id:"old"}}}}]) {
    turn.result = {kind:"task_turn", response};
    view.rerender(panel());
    expect(screen.queryByRole("button", {name:/查看当前(?:文案|配音|剪辑)/})).not.toBeInTheDocument();
  }
  expect(open).not.toHaveBeenCalled();
});

function goalTaskConversation(status = "waiting_result") {
  const saved = projectedTaskConversation("queued");
  saved.turns[0].result = {...saved.turns[0].result, goal_continuation: {
    original_turn_id: saved.turns[0].id, current_turn_id: saved.turns[0].id, status,
    workspace_id: saved.workspace_id, conversation_id: saved.id, task_id: "task-one",
    waiting_reason: status === "waiting_adoption" ? "await_real_adoption" : "read_original_request_result",
    unfinished_steps: ["observe_actual_result", "complete_original_instruction"],
  }};
  return saved;
}

it("keeps a definite preview refusal and the candidate notice visible while the broader goal is waiting", () => {
  const saved = goalTaskConversation();
  const turn = saved.turns[0];
  turn.assistant_text = "候选已生成，可预览确认后再保存。";
  turn.result!.reference_edit_outcome = "no_candidate";
  turn.result!.response = { edit_preview: null, edit_request: { task_id: "task-one", phase: "preview", status: "rejected" } };
  render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务" />);

  expect(screen.getByText("本次请求已被拒绝，没有沿该请求继续应用。")).toBeVisible();
  expect(screen.getByText("本轮未生成可确认的修改候选。")).toBeVisible();
  expect(screen.getByText(turn.assistant_text)).not.toBeVisible();
  expect(screen.queryByRole("button", { name: "查看并应用方案" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("查看助手原回复"));
  expect(screen.getByText(turn.assistant_text)).toBeVisible();
});

function savedEditWaitingForDevice(waitingReason = "await_render_device_preparation") {
  const saved = goalTaskConversation();
  const result = saved.turns[0].result!;
  result.kind = "task_turn";
  result.awaiting_device_for_edit = "saved-v4";
  Object.assign(result.goal_continuation as object, {awaiting_device_for_edit: "saved-v4", waiting_reason: waitingReason});
  saved.turns[0].assistant_text = "字幕已保存，可撤销。成片尚未更新。";
  return saved;
}

it("keeps the current device wait separate from the permission check saved with the edit", () => {
  const saved = savedEditWaitingForDevice();
  const turn = saved.turns[0];
  const result = turn.result!;
  const oldNotice = "保存时未能确认制作权限。继续制作前，请核对作品权限。";
  turn.assistant_text = `字幕已保存。 ${oldNotice}`;
  result.timeline_action = "apply";
  result.response = { timeline_action: "apply", edit_request: { task_id: "task-one", phase: "apply", status: "recorded",
    result: { execution_readiness: { status: "not_ready", reason_code: "task_authorization_unverified" } } } };
  const panel = () => <AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel());
  expect(screen.getByText("修改已保存，成片尚未更新。")).toBeVisible();
  expect(screen.getByText("设备准备完成后将继续制作。")).toBeVisible();
  expect(screen.getByText(turn.assistant_text)).not.toBeVisible();
  fireEvent.click(screen.getByText("查看保存时的回复"));
  expect(screen.getByText(turn.assistant_text)).toBeVisible();

  Object.assign(result.goal_continuation as object, {status: "waiting_identity", waiting_reason: "task_authorization_revoked"});
  (result.response as {edit_request: {result: {execution_readiness: {reason_code: string}}}}).edit_request.result.execution_readiness.reason_code = "task_authorization_revoked";
  turn.assistant_text = "字幕已保存。";
  view.rerender(panel());
  expect(screen.queryByText("设备准备完成后将继续制作。")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name: "停止后续制作"})).not.toBeInTheDocument();
  expect(screen.getByText("保存时制作授权已撤销。请联系作品负责人确认权限。")).toBeVisible();
});

it.each([
  ["task_authorization_revoked", "保存时制作授权已撤销。请联系作品负责人确认权限。"],
  ["task_authorization_expired", "保存时制作授权已过期。继续制作前，请重新授权。"],
  ["task_authorization_outside_scope", "保存时原授权未覆盖当前制作。请核对作品的制作授权。"],
  ["task_authorization_revoked", "保存时制作授权已撤销。请联系作品负责人确认权限。", "await_explicit_render_after_device_refusal"],
])("keeps %s visible on the same saved version even when the goal still waits for the device", async (reason, notice, waitingReason?: string) => {
  const saved = savedEditWaitingForDevice(waitingReason);
  const turn = saved.turns[0];
  turn.assistant_text = `修改已保存，可以撤销。本次制作尚未开始。 ${notice}`;
  turn.result!.timeline_action = "apply";
  turn.result!.response = {timeline_action: "apply", edit_request: {task_id: saved.scope_id, phase: "apply", status: "recorded",
    result: {operation: {status: "applied", result_version_id: "saved-v4"},
      execution_readiness: {status: "not_ready", reason_code: reason, device_admission: "not_checked"}}}};
  const stop = vi.fn().mockRejectedValue(new Error("stop response lost"));
  const refresh = vi.fn().mockResolvedValue(saved);
  const panel = (conversation: AssistantConversation) => <AssistantConversationPanel
    state={state({conversation, stop, refresh, isCurrentConversation: () => true})}
    input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel(saved));

  expect(screen.getByText("修改已保存，成片尚未更新。")).toBeVisible();
  expect(screen.getByText(notice)).toBeVisible();
  expect(screen.queryByText(/设备准备完成后将继续制作|即将继续制作|再在这里发送「继续制作」/)).not.toBeInTheDocument();
  expect(screen.queryByRole("link", {name: "查看设备准备"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "停止后续制作"}));
  expect(await screen.findByText(/暂时无法确认后续制作是否已停止/)).toBeVisible();
  expect(screen.getByText(notice)).toBeVisible();

  fireEvent.click(screen.getByRole("button", {name: "核对停止结果"}));
  expect(await screen.findByRole("button", {name: "停止后续制作"})).toBeEnabled();
  expect(stop).toHaveBeenCalledExactlyOnceWith(turn.id);
  expect(screen.queryByRole("link", {name: "查看设备准备"})).not.toBeInTheDocument();

  const stopped = structuredClone(saved);
  Object.assign(stopped.turns[0].result!.goal_continuation as object, {status: "invalidated", waiting_reason: "user_stopped"});
  view.rerender(panel(stopped));
  expect(screen.getByText("后续制作已停止。已保存的修改仍保留。")).toBeVisible();
  expect(screen.queryByText(notice)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name: "停止后续制作"})).not.toBeInTheDocument();
});

it.each(["await_render_device_preparation", "await_explicit_render_after_device_refusal"])("keeps the original request lookup ahead of %s with an unknown result", waitingReason => {
  const saved = savedEditWaitingForDevice(waitingReason);
  const saveTimeReply = "字幕已保存，可撤销。保存时未能确认制作权限。继续制作前，请核对作品权限。";
  saved.turns[0].assistant_text = saveTimeReply;
  saved.turns[0].result!.response = { edit_request: { task_id: "task-one", request_id: "original-request",
    phase: "apply", status: "unknown", query_url: "/api/creation-tasks/task-one/assistant/edit-requests/original-request" }};
  render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByRole("button", {name: "查询原操作结果"})).toBeVisible();
  expect(screen.queryByText("设备准备完成后将继续制作。")).not.toBeInTheDocument();
  expect(screen.queryByText(/再在这里发送「继续制作」/)).not.toBeInTheDocument();
  expect(screen.queryByRole("link", {name: "查看设备准备"})).not.toBeInTheDocument();
  expect(screen.getByText(saveTimeReply)).not.toBeVisible();
  fireEvent.click(screen.getByText("查看保存时的回复"));
  expect(screen.getByText(saveTimeReply)).toBeVisible();
});

function savedEditWithDeviceRefusal() {
  const saved = savedEditWaitingForDevice("await_explicit_render_after_device_refusal");
  const root = saved.turns[0];
  root.result!.timeline_action = "apply";
  root.result!.response = {timeline_action:"apply", edit_request:{task_id:saved.scope_id, phase:"apply", status:"recorded",
    result:{operation:{status:"applied", result_version_id:"saved-v4"},
      execution_readiness:{status:"not_ready", reason_code:"task_authorization_unverified", device_admission:"not_checked"}}}};
  saved.turns.push({...root, id:"refused-child", sequence:root.sequence + 1, status:"failed", user_message:"",
    assistant_text:"电脑还没准备好，这次制作没有提交。",
    events:[{type:"goal_continuation_started", source_kind:"business_event", original_turn_id:root.id,
      source_turn_id:root.id, event_id:"confirmed-saved-edit"}],
    result:{kind:"failure", settled_device_refusal:true,
      business_failure:{task_id:saved.scope_id, stage:"execution_preflight", error:"device_profile_unprepared", submission_effect:"not_submitted"}}});
  return saved;
}

it("requires a new user request after the saved edit's continuation was refused before production", async () => {
  const saved = savedEditWithDeviceRefusal();
  const root = saved.turns[0];
  const onSend = vi.fn();
  const stop = vi.fn().mockRejectedValue(new Error("stop response lost"));
  const refresh = vi.fn().mockResolvedValue(saved);
  const panel = (conversation: AssistantConversation) => <AssistantConversationPanel
    state={state({conversation, stop, refresh, isCurrentConversation:() => true})}
    input="未发送的草稿" onInput={vi.fn()} onSend={onSend} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel(saved));

  expect(screen.getByText("修改已保存，成片尚未更新。")).toBeVisible();
  expect(screen.getByText(/这次制作没有开始。请完成设备准备，再在这里发送「继续制作」/)).toBeVisible();
  expect(screen.getByText("电脑还未准备好，制作没有提交。")).toBeVisible();
  expect(screen.getByRole("link", {name:"查看设备准备"})).toHaveAttribute("href", "/settings?section=runtime&task_id=task-one");
  expect(screen.queryByText(/设备准备完成后将继续制作|即将继续制作|等待后台结果|继续完成原要求/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name:/查看处理进度|查询原操作结果/})).not.toBeInTheDocument();
  expect(screen.getByRole("textbox")).toHaveValue("未发送的草稿");

  fireEvent.click(screen.getByRole("button", {name:"停止后续制作"}));
  fireEvent.click(await screen.findByRole("button", {name:"核对停止结果"}));
  expect(await screen.findByRole("button", {name:"停止后续制作"})).toBeEnabled();
  expect(stop).toHaveBeenCalledExactlyOnceWith(root.id);
  expect(onSend).not.toHaveBeenCalled();

  const stopped = structuredClone(saved);
  Object.assign(stopped.turns[0].result!.goal_continuation as object, {status:"invalidated", waiting_reason:"user_stopped"});
  view.rerender(panel(stopped));
  expect(screen.getByText("后续制作已停止。已保存的修改仍保留。")).toBeVisible();
  expect(screen.queryByText(/制作没有提交|再在这里发送「继续制作」/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name:"停止后续制作"})).not.toBeInTheDocument();
});

it("keeps the original result query when a child refuses production after a job was accepted", async () => {
  const saved = savedEditWithDeviceRefusal();
  const [root, child] = saved.turns;
  // The accepted job is recorded separately. The original goal exposes its
  // uncertain result, while the child still exposes the local refusal.
  const savedReply = "修改已保存，本次制作尚未开始。请在电脑的「设置 → 高级诊断」中完成基础媒体准备。";
  root.assistant_text = savedReply;
  Object.assign(root.result!.goal_continuation as object, {status:"waiting_unknown", current_turn_id:child.id,
    waiting_reason:"waiting_unknown", unfinished_steps:["read_original_request_result"]});
  const failure = {stage:"execution_preflight", submission_effect:"not_submitted" as const,
    reason:"这台电脑还没准备好制作视频，本次制作请求未提交。"};
  child.events.push({type:"tool_start", tool_id:1, label:"提交连续制作"},
    {type:"tool_end", tool_id:1, label:"提交连续制作", ok:false, summary:failure.reason, failure});
  const refresh = vi.fn().mockResolvedValue(saved);
  const stop = vi.fn(), onSend = vi.fn(), onInput = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved, stop, refresh, isCurrentConversation:() => true})}
    input="未发送的草稿" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="当前作品"/>);

  expect(screen.getByLabelText("本次目标执行状态")).toHaveTextContent("请求结果待核实");
  const attempt = screen.getByRole("group", {name:"本轮操作"});
  expect(attempt).not.toHaveAttribute("open");
  fireEvent.click(attempt.querySelector("summary")!);
  expect(within(attempt).getByText("这一步没有开始。")).toBeVisible();
  expect(within(attempt).queryByText(/这次要求没有执行/)).not.toBeInTheDocument();
  expect(screen.getByText("修改已保存。")).toBeVisible();
  expect(screen.getByText(savedReply)).not.toBeVisible();
  expect(screen.queryByText(/制作没有提交|再在这里发送「继续制作」|设备准备完成后将继续制作/)).not.toBeInTheDocument();
  expect(screen.queryByRole("link", {name:"查看设备准备"})).not.toBeInTheDocument();
  expect(screen.queryByRole("button", {name:"停止后续制作"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("查看保存时的回复"));
  expect(screen.getByText(savedReply)).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name:/查看处理进度|查询原操作结果/}));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(screen.getByRole("textbox")).toHaveValue("未发送的草稿");
  expect(onInput).not.toHaveBeenCalled();
  expect(onSend).not.toHaveBeenCalled();
  expect(stop).not.toHaveBeenCalled();
});

it("keeps an unknown production preflight result in a continuation unconfirmed", () => {
  const saved = savedEditWithDeviceRefusal();
  const [root, child] = saved.turns;
  const failure = {stage:"execution_preflight", submission_effect:"unknown" as const, reason:"本次制作结果暂未核实。"};
  child.result = {kind:"failure", business_failure:failure};
  child.events.push({type:"tool_start", tool_id:1, label:"提交连续制作"},
    {type:"tool_end", tool_id:1, label:"提交连续制作", ok:false, summary:failure.reason, failure});
  Object.assign(root.result!.goal_continuation as object, {status:"waiting_unknown",
    current_turn_id:child.id, waiting_reason:"waiting_unknown"});
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);

  const attempt = screen.getByRole("group", {name:"本轮操作"});
  expect(attempt).not.toHaveAttribute("open");
  fireEvent.click(attempt.querySelector("summary")!);
  expect(within(attempt).getByText("还不能确认这一步的结果。")).toBeVisible();
  expect(within(attempt).queryByText(/未提交|没有执行/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", {name:/查看处理进度|查询原操作结果/})).toBeVisible();
});

it("stops only the current saved edit's later production and displays its stopped readback", async () => {
  const saved = savedEditWaitingForDevice();
  const stopped = structuredClone(saved);
  Object.assign(stopped.turns[0].result!.goal_continuation as object, { status: "invalidated", waiting_reason: "user_stopped" });
  const stop = vi.fn().mockResolvedValue(undefined);
  const panel = (current: AssistantConversation) => <AssistantConversationPanel state={state({conversation: current, stop})}
    input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
  const view = render(panel(saved));
  expect(screen.getByText("设备准备完成后将继续制作。")).toBeVisible();
  expect(screen.getByRole("link", {name: "查看设备准备"})).toHaveAttribute("href", "/settings?section=runtime&task_id=task-one");
  const button = screen.getByRole("button", {name: "停止后续制作"});
  fireEvent.click(button);
  await waitFor(() => expect(stop).toHaveBeenCalledWith(saved.turns[0].id));
  expect(screen.queryByText("后续制作已停止。已保存的修改仍保留。")).not.toBeInTheDocument();
  view.rerender(panel(stopped));
  expect(screen.getByText("后续制作已停止。已保存的修改仍保留。")).toBeVisible();
  expect(screen.getByText(stopped.turns[0].assistant_text)).not.toBeVisible();
  fireEvent.click(screen.getByText("查看停止前的回复"));
  expect(screen.getByText(stopped.turns[0].assistant_text)).toBeVisible();
  expect(screen.queryByRole("button", {name: "停止后续制作"})).not.toBeInTheDocument();
  view.unmount();
  render(panel(stopped));
  expect(screen.getByText("后续制作已停止。已保存的修改仍保留。")).toBeVisible();
});

it("still offers stopping a saved edit just before the ready device claims production", () => {
  const saved = savedEditWaitingForDevice();
  Object.assign(saved.turns[0].result!.goal_continuation as object, {waiting_reason: "continue_after_real_adoption"});
  render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    busy={false} configured scopeLabel="当前任务"/>);
  expect(screen.getByText("即将继续制作。")).toBeVisible();
  expect(screen.getByRole("button", {name: "停止后续制作"})).toBeVisible();
  expect(screen.queryByRole("link", {name: "查看设备准备"})).not.toBeInTheDocument();
});

it.each(["await_render_device_preparation", "await_explicit_render_after_device_refusal"])("reads the stopped %s goal without replacing the completed edit or touching the draft", async waitingReason => {
  const saved = savedEditWaitingForDevice(waitingReason);
  const stopped = structuredClone(saved);
  Object.assign(stopped.turns[0].result!.goal_continuation as object, {status: "invalidated", waiting_reason: "user_stopped"});
  api.getCurrentAssistantConversation.mockResolvedValue(saved);
  api.listAssistantConversations.mockResolvedValue({items: [saved]});
  api.stopAssistantConversationTurn.mockResolvedValue({turn_id: saved.turns[0].id, status: "stopped"});
  api.getAssistantConversation.mockResolvedValue(stopped);
  const {result} = renderHook(() => useAssistantConversation({scope_kind: "task", scope_id: saved.scope_id}));
  await waitFor(() => expect(result.current.loading).toBe(false));
  await act(async () => { await result.current.stop(saved.turns[0].id); });
  expect(api.stopAssistantConversationTurn).toHaveBeenCalledWith(saved.id, saved.turns[0].id);
  expect(api.getAssistantConversation).toHaveBeenCalledWith(saved.id);
  expect(result.current.conversation?.turns[0]).toMatchObject({status: "completed",
    result: {awaiting_device_for_edit: "saved-v4", goal_continuation: {status: "invalidated", waiting_reason: "user_stopped"}}});
  expect(api.updateAssistantConversation).not.toHaveBeenCalled();
});

it("keeps a failed stop unconfirmed and offers a read of the original result", async () => {
  const saved = savedEditWaitingForDevice();
  const stop = vi.fn().mockRejectedValue(new Error("synthetic backend failure"));
  const refresh = vi.fn().mockResolvedValueOnce(null).mockResolvedValue(saved);
  render(<AssistantConversationPanel state={state({conversation: saved, stop, refresh, isCurrentConversation: () => true})}
    input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
  fireEvent.click(screen.getByRole("button", {name: "停止后续制作"}));
  expect(await screen.findByText("暂时无法确认后续制作是否已停止，请先核对结果。已保存的修改仍保留。")).toBeVisible();
  expect(screen.queryByText("设备准备完成后将继续制作。")).not.toBeInTheDocument();
  expect(screen.queryByText("后续制作已停止。已保存的修改仍保留。")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "核对停止结果"}));
  await waitFor(() => expect(refresh).toHaveBeenCalled());
  expect(screen.queryByRole("button", {name: "停止后续制作"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "核对停止结果"}));
  expect(await screen.findByRole("button", {name: "停止后续制作"})).toBeEnabled();
  expect(screen.getByRole("link", {name: "查看设备准备"})).toBeVisible();
  expect(screen.queryByRole("button", {name: "核对停止结果"})).not.toBeInTheDocument();
  expect(stop).toHaveBeenCalledTimes(1);
});

it.each(["other task", "other conversation", "other workspace", "child turn", "unsaved edit", "different saved version", "adopted work"] as const)(
  "does not offer stopping a saved edit's production for %s", kind => {
    const saved = savedEditWaitingForDevice();
    const result = saved.turns[0].result!;
    const goal = result.goal_continuation as Record<string, unknown>;
    if (kind === "other task") goal.task_id = "other-task";
    if (kind === "other conversation") goal.conversation_id = "other-conversation";
    if (kind === "other workspace") goal.workspace_id = "other-workspace";
    if (kind === "child turn") goal.current_turn_id = "other-turn";
    if (kind === "unsaved edit") delete result.awaiting_device_for_edit;
    if (kind === "different saved version") goal.awaiting_device_for_edit = "saved-v5";
    if (kind === "adopted work") result.kind = "creation_task_adopted";
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
      busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.queryByRole("button", {name: "停止后续制作"})).not.toBeInTheDocument();
  },
);

describe("actual goal progress", () => {
  it("offers device preparation for the adopted task only while its original goal is waiting", () => {
    const saved = goalTaskConversation();
    const turn = saved.turns[0];
    turn.result!.kind = "creation_task_adopted";
    const goal = turn.result!.goal_continuation as Record<string, unknown>;
    goal.waiting_reason = "await_render_device_preparation";
    const panel = () => <AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    expect(screen.getByRole("link", {name: "查看设备准备"})).toHaveAttribute("href", "/settings?section=runtime&task_id=task-one");
    expect(screen.getByText(/作品已保存，等待设备准备/)).toBeVisible();
    goal.status = "invalidated";
    view.rerender(panel());
    expect(screen.queryByRole("link", {name: "查看设备准备"})).not.toBeInTheDocument();
  });
  it("shows the current adopted-task checkpoint instead of stale waiting prose", () => {
    const saved = goalTaskConversation("invalidated");
    const turn = saved.turns[0];
    turn.assistant_text = "任务已采用，等待接续制作。";
    turn.result!.kind = "creation_task_adopted";
    (turn.result!.goal_continuation as Record<string, unknown>).waiting_reason = "new_user_instruction";
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);
    expect(screen.getByText("原目标已停止接续。")).toBeVisible();
    expect(screen.queryByText("任务已采用，等待接续制作。")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "打开这个视频任务" })).toHaveAttribute("href", "/tasks/task-one");
  });
  it("distinguishes a delivered home task from an assistant spot check", () => {
    const saved = conversation("home");
    const turn = saved.turns[0];
    turn.events = [];
    turn.result = { kind: "creation_task_adopted", goal_continuation: {
      original_turn_id: turn.id, current_turn_id: turn.id, workspace_id: saved.workspace_id, conversation_id: saved.id,
      task_id: "task-one", status: "production_completed", waiting_reason: "output_not_checked",
      production_result: { scope: "production", status: "succeeded", job_id: "finished-job", timeline_version_id: "v5", video_ready: true },
    }};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="首页" />);
    const result = screen.getByRole("link", { name: "打开这个视频任务" }).parentElement!;
    expect(result).toHaveTextContent("成片已生成。本轮尚无完整的助手抽查结论。");
    expect(result).not.toHaveTextContent(/质检通过|质检未完成|助手抽查已完成|暂无助手抽查记录/);
  });
  it("shows verified production completion without claiming output inspection or reviving an old failure", () => {
    const saved = goalTaskConversation("production_completed");
    saved.turns[0].status = "failed";
    const goal = saved.turns[0].result!.goal_continuation as Record<string, unknown>;
    goal.waiting_reason = "output_not_checked";
    goal.production_result = { scope: "production", status: "succeeded", job_id: "finished-job", timeline_version_id: "v5", video_ready: true };
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);
    const summary = screen.getByLabelText("本次目标执行状态");
    expect(summary).toHaveTextContent("成片已生成");
    expect(screen.getByText("本轮回复曾中断。成片已生成，本轮尚无完整的助手抽查结论。")).toBeVisible();
    fireEvent.click(summary);
    expect(screen.getByText("本轮尚无完整的助手抽查结论。")).toBeVisible();
    expect(screen.queryByLabelText("实际输出检查范围")).not.toBeInTheDocument();
    expect(screen.queryByText("接续未取得新进展")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "打开作品" })).toHaveAttribute("href", "/tasks/task-one");
  });
  it("exposes the original job action only for a verified in-scope turn receipt", () => {
    const saved = goalTaskConversation("production_completed");
    const turn = saved.turns[0];
    const goal = turn.result!.goal_continuation as Record<string, unknown>;
    const production = { scope: "production", status: "succeeded", job_id: "finished-job", timeline_version_id: "v5", video_ready: true };
    goal.production_result = production;
    const open = vi.fn();
    const panel = () => <AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()}
      onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>;
    const view = render(panel());
    const action = screen.getByRole("button", { name: "查看本次制作" });
    fireEvent.click(action);
    expect(open).toHaveBeenCalledExactlyOnceWith("original-job", turn, action);

    for (const [field, foreign] of [["task_id", "another-task"], ["workspace_id", "another-space"],
      ["conversation_id", "another-conversation"], ["original_turn_id", "another-turn"]]) {
      const original = goal[field];
      goal[field] = foreign;
      view.rerender(panel());
      expect(screen.queryByRole("button", { name: "查看本次制作" })).not.toBeInTheDocument();
      goal[field] = original;
    }

    turn.result = { kind: "task_turn", response: { execution_status: {
      task_id: saved.scope_id, job: { id: "finished-job", kind: "creation_task_execution", status: "succeeded" },
    } } };
    view.rerender(panel());
    expect(screen.queryByRole("button", { name: "查看本次制作" })).not.toBeInTheDocument();
    turn.result.goal_business_actions = [{ kind: "execution_status", id: "finished-job" }];
    view.rerender(panel());
    expect(screen.getByRole("button", { name: "查看本次制作" })).toBeVisible();
    turn.result.reference_edit_outcome = "no_candidate";
    view.rerender(panel());
    expect(screen.queryByRole("button", { name: "查看本次制作" })).not.toBeInTheDocument();
  });

  it("distinguishes a returned submission, a queued job and an actual video, without adding a completion estimate", () => {
    const saved = goalTaskConversation();
    saved.turns[0].events = [{type: "tool_end", tool_id: 1, label: "开始制作", ok: true, summary: "导出已排队。"}];
    saved.turns[0].result!.response = {...saved.turns[0].result!.response as Record<string, unknown>,
      execution_status: {task_id: "task-one", job: {id: "actual-job", status: "queued"}, current_stage: "render",
        video_ready: false, stages: [{stage: "render", status: "pending"}], waiting_reason: "等待设备空闲"}};
    const view = render(<AssistantConversationPanel state={state({conversation: saved})} input="下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const summary = screen.getByLabelText("本次目标执行状态");
    expect(summary).toHaveTextContent("等待后台结果");
    expect(summary).toHaveTextContent("生成成片：已排队");
    const details = summary.closest("details")!;
    expect(details).not.toHaveAttribute("open");
    expect(within(details).queryByText("开始制作")).not.toBeInTheDocument();
    const operation = screen.getByText("查看过程").closest("details")!;
    expect(operation).not.toHaveAttribute("open");
    expect(within(operation).getByText("开始制作")).not.toBeVisible();
    expect(within(details).getByText("生成成片 · 待执行")).toBeInTheDocument();
    expect(within(details).queryByText(/成片已生成/)).not.toBeInTheDocument();
    expect(view.container.querySelector('[role="progressbar"]')).toBeNull();
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    const execution = response.execution_status as Record<string, unknown>;
    execution.job = {id: "actual-job", status: "succeeded"};
    view.rerender(<AssistantConversationPanel state={state({conversation: saved})} input="下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(within(details).getByText("制作已结束，还需确认成片是否可用。")).toBeInTheDocument();
    execution.video_ready = true;
    view.rerender(<AssistantConversationPanel state={state({conversation: saved})} input="下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(within(details).getByText("本轮记录显示成片已生成。")).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("下一条草稿");
  });

  it("summarizes consecutive stage completions within the original job and preserves interruptions and retries", () => {
    const saved = goalTaskConversation("production_completed");
    const root = saved.turns[0];
    const goal = root.result!.goal_continuation as Record<string, unknown>;
    const job = {id: "original-job", status: "succeeded", failure_reason: "resource_pressure"};
    goal.production_result = {scope: "production", job_id: job.id, status: job.status, timeline_version_id: "v5", video_ready: true};
    const stages = [
      ...Array.from({length: 5}, () => ({stage: "render", status: "completed", reason: null})),
      {stage: "render", status: "failed", reason: "file_unavailable"},
      {stage: "render", status: "failed", reason: "file_unavailable"},
      {stage: "render", status: "interrupted", reason: "resource_pressure"},
      {stage: "render", status: "pending", reason: "waiting_for_device"},
      {stage: "render", status: "running", reason: null},
      {stage: "render", status: "completed", reason: null},
      {stage: "render", status: "succeeded", reason: null},
      {stage: "cover", status: "completed", reason: null},
      {stage: "render", status: "completed", reason: null},
    ].map((stage, index) => ({...stage, at: new Date(index * 1000).toISOString()}));
    root.result!.response = {execution_status: {task_id: saved.scope_id, job, stages, video_ready: true}};
    saved.turns.push({
      ...root, id: "later-execution-read", sequence: 2, user_message: "", assistant_text: "",
      events: [{type: "goal_continuation_started", source_kind: "business_event", original_turn_id: root.id,
        source_turn_id: root.id, event_id: "read-result"}],
      result: {kind: "task_turn", response: {execution_status: {task_id: saved.scope_id,
        job: {id: "other-job", status: "succeeded"}, stages: [{stage: "narration", status: "completed"}]}}},
    });
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);

    fireEvent.click(screen.getByLabelText("本次目标执行状态"));
    const receipt = within(screen.getByLabelText("实际制作结果"));
    const stageList = within(receipt.getByRole("list", {name: "实际制作阶段"}));
    expect(stageList.getAllByRole("listitem").map(row => row.textContent)).toEqual([
      "生成成片 · 已完成", "生成成片 · 未完成", "生成成片 · 未完成", "生成成片 · 已中断",
      "生成成片 · 待执行", "生成成片 · 正在运行", "生成成片 · 已完成", "封面 · 已完成", "生成成片 · 已完成",
    ]);
    expect(receipt.queryByText("resource_pressure")).not.toBeInTheDocument();
    expect(stages).toHaveLength(14);
  });

  it.each(["waiting_adoption", "waiting_unknown"])("shows the actual %s decision and queries without sending or replacing the next draft", async status => {
    const saved = goalTaskConversation(status);
    const refresh = vi.fn().mockResolvedValue(saved), send = vi.fn(), input = vi.fn();
    render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input="先写下一条" onInput={input}
      onSend={send} busy={false} configured scopeLabel="当前任务"/>);
    const summary = screen.getByLabelText("本次目标执行状态");
    expect(summary).toHaveTextContent(status === "waiting_adoption" ? "等待查看并采用修改" : "请求结果待核实");
    fireEvent.click(summary);
    fireEvent.click(screen.getByRole("button", {name: "查询目标进展"}));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(send).not.toHaveBeenCalled();
    expect(input).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveValue("先写下一条");
  });

  it("shows the structured rejected tool outcome without exposing transport details", () => {
    const saved = conversation();
    saved.turns[0].events = [{type: "tool_end", tool_id: 3, label: "调整画面", ok: false, summary: "这一步没有完成。",
      failure: {submission_effect: "rejected", reason: "QZX opaque provider reason", repair_action: "QZX opaque provider action"}}];
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain("QZX opaque provider");
    const operation = screen.getByText("调整画面").closest("details")!;
    expect(operation).not.toHaveAttribute("open");
    fireEvent.click(operation.querySelector("summary")!);
    expect(within(operation).getByText("这一步未获允许。")).toBeVisible();
    expect(screen.queryByText("这一步没有完成。")).not.toBeInTheDocument();
  });

  it.each(["no task ID", "different summary", "mismatched task", "specific failure", "unknown result"])(
    "keeps the public export refusal distinct from later device checks (%s)", scenario => {
      const saved = conversation("task");
      const summary = scenario === "different summary" ? "这轮未能完成。" : "这次创作已到处理上限。请查看已保存的内容，再分步继续。";
      const failure = {submission_effect: "rejected" as const, reason: "导出请求被拒绝。",
        ...(scenario === "mismatched task" ? {task_id: "another-task"} : {})};
      const events: AssistantConversationTurn["events"] = [
        {type: "tool_start", tool_id: 1, label: "开始导出视频"},
        {type: "tool_end", tool_id: 1, label: "开始导出视频", ok: false, summary: failure.reason, failure},
        {type: "tool_start", tool_id: 2, label: "准备这台电脑"},
        {type: "tool_end", tool_id: 2, label: "准备这台电脑", ok: true, summary: "电脑已准备好。"},
        {type: "tool_start", tool_id: 3, label: "查看设备准备进度"},
        {type: scenario === "unknown result" ? "unknown" : "error", message: "QZX device check 503"},
        {type: "tool_end", tool_id: 3, label: "查看设备准备进度", ok: false, summary: "QZX device check 503"},
      ];
      saved.turns[0] = {...saved.turns[0], status: "failed", assistant_text: "我准备导出这个视频。", events,
        result: {kind: "failure", failure_cause: scenario === "specific failure" ? "edit_media_authorization_rejected" : "tool_failed", message: summary}};
      const onSend = vi.fn();
      render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
        onSend={onSend} busy={false} configured scopeLabel="当前作品"/>);
      const refusal = screen.queryByText(/这次导出请求没有获准/);
      if (scenario === "no task ID" || scenario === "different summary") {
        expect(refusal).toBeVisible();
        expect(screen.queryByText(summary)).not.toBeInTheDocument();
        const operations = screen.getByRole("group", {name: "本轮操作"});
        fireEvent.click(operations.querySelector("summary")!);
        const deviceCheck = within(operations).getByText("查看设备准备进度").closest("li")!;
        expect(within(deviceCheck).getByText("这一步没完成。")).toBeVisible();
      } else {
        expect(refusal).not.toBeInTheDocument();
      }
      if (scenario === "specific failure") expect(screen.getByText(/无法访问原素材/)).toBeVisible();
      if (scenario === "unknown result") expect(screen.getByRole("button", {name: "查询原操作结果"})).toBeEnabled();
      expect(document.body).not.toHaveTextContent(/QZX device check|随后查询进度中断|成片已生成/);
      expect(screen.queryByRole("button", {name: "继续导出"})).not.toBeInTheDocument();
      expect(onSend).not.toHaveBeenCalled();
    });

  it.each(["refusal", "mismatched task", "later export", "later accepted export", "existing job", "unknown", "interrupted read", "only prose", "specific failure"])(
    "uses only unambiguous public facts for an export refusal (%s)", async scenario => {
      const saved = conversation("task");
      const diagnostic = "QZX technical export failure 503";
      const refusal: AssistantStreamEvent = {type: "tool_end", tool_id: 3, label: "提交连续制作", ok: false,
        summary: diagnostic, failure: {submission_effect: "rejected", reason: diagnostic,
          task_id: scenario === "mismatched task" ? "another-task" : saved.scope_id} as NonNullable<Extract<AssistantStreamEvent, {type: "tool_end"}>["failure"]>};
      const events: AssistantConversationTurn["events"] = scenario === "only prose"
        ? [{type: "error", message: "导出被拒，随后查询进度中断。"}]
        : [refusal];
      if (scenario === "later export") events.push({type: "tool_start", tool_id: 4, label: "开始导出视频"});
      if (scenario === "later accepted export") events.push({type: "tool_end", tool_id: 4, label: "开始导出视频", ok: true, summary: "请求已接收"});
      if (scenario === "unknown") events.push({type: "tool_end", tool_id: 4, label: "继续导出视频", ok: false,
        summary: diagnostic, failure: {submission_effect: "unknown", reason: diagnostic}});
      if (scenario === "interrupted read") events.push({type: "tool_start", tool_id: 4, label: "读取原制作作业"}, {type: "error", message: diagnostic});
      const job = {id: "already-accepted", kind: "creation_task_execution", status: "queued"};
      saved.turns[0] = {...saved.turns[0], status: "failed", assistant_text: "", events, result: {
        kind: "failure",
        ...(scenario === "specific failure" ? {failure_cause: "edit_media_authorization_rejected"} : {}),
        ...(scenario === "existing job" ? {response: {turn_id: saved.turns[0].id, execution_status: {task_id: saved.scope_id, job}},
          goal_business_actions: [{kind: "execution_status", id: job.id}]} : {}),
      }};
      const refresh = vi.fn().mockRejectedValueOnce(new Error(diagnostic)).mockResolvedValueOnce(saved);
      const onSend = vi.fn(), onInput = vi.fn();
      render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input="" onInput={onInput}
        onSend={onSend} busy={false} configured scopeLabel="当前作品"/>);
      const refusalCopy = screen.queryByText(/这次导出请求没有获准/);
      if (scenario === "refusal") expect(refusalCopy).toBeVisible();
      else expect(refusalCopy).not.toBeInTheDocument();
      if (scenario === "specific failure") expect(screen.getByText(/无法访问原素材/)).toBeVisible();
      expect(document.body).not.toHaveTextContent(/QZX technical|随后查询进度中断|成片已生成/);
      expect(screen.queryByRole("button", {name: "继续导出"})).not.toBeInTheDocument();
      if (scenario === "unknown") {
        expect(screen.queryByRole("button", {name: /恢复到输入框|复制原要求/})).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", {name: "查询原操作结果"}));
        expect(await screen.findByText(/暂时无法查询本轮结果/)).toBeVisible();
        fireEvent.click(screen.getByRole("button", {name: "查询原操作结果"}));
        await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
      }
      expect(onSend).not.toHaveBeenCalled();
      expect(onInput).not.toHaveBeenCalled();
    });

  it("does not leave an unreturned tool running after the model turn stops", () => {
    const saved = conversation();
    saved.turns[0] = {...saved.turns[0], status: "stopped", events: [{type: "tool_start", tool_id: 5, label: "提交制作"}], result: null};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const activity = screen.getByLabelText("本轮操作");
    expect(activity).not.toHaveAttribute("open");
    fireEvent.click(activity.querySelector("summary")!);
    expect(within(activity).getByText("这一步已停止。")).toBeVisible();
    expect(screen.getByRole("region", {name:"本轮已停止"})).toHaveTextContent("已保存的内容仍保留。");
    expect(within(activity).queryByText("进行中")).not.toBeInTheDocument();
  });

  it("does not revive an older goal after a newer user instruction or trust another workspace's projection", () => {
    const saved = goalTaskConversation();
    const panel = () => <AssistantConversationPanel state={state({conversation: saved})} input="下一条" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    expect(screen.getByLabelText("本次目标执行状态")).toBeInTheDocument();
    saved.turns.push({...conversation().turns[0], id: "new-instruction", sequence: 2, user_message: "先暂停制作，只读当前资料", result: null});
    view.rerender(panel());
    expect(screen.queryByLabelText("本次目标执行状态")).not.toBeInTheDocument();
    saved.turns.pop();
    (saved.turns[0].result!.goal_continuation as Record<string, unknown>).workspace_id = "other-workspace";
    view.rerender(panel());
    expect(screen.queryByLabelText("本次目标执行状态")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("下一条");
  });

  it("uses the host's bounded completion proof to mark recovery and explains the actual inspection limits", () => {
    const saved = goalTaskConversation("no_progress");
    saved.turns[0].status = "failed";
    saved.turns[0].events = [{type: "tool_start", tool_id: 8, label: "开始制作"}];
    const goal = saved.turns[0].result!.goal_continuation as Record<string, unknown>;
    goal.waiting_reason = "bounded_output_checkpoint_completed";
    // Empty unfinished steps alone are deliberately not a completion certificate.
    goal.unfinished_steps = [];
    const panel = () => <AssistantConversationPanel state={state({conversation: saved})} input="下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    expect(screen.getByLabelText("本次目标执行状态")).toHaveTextContent("接续未取得新进展");
    expect(screen.queryByText(/助手抽查已完成/)).not.toBeInTheDocument();
    goal.completed_output_checkpoint = {status: "completed", scope: "production_and_output_observation",
      job_id: "real-creation", observation_job_id: "real-observation", timeline_version_id: "actual-version",
      sha256: "a".repeat(64), measurement_scope: "actual_output_bounded_frames", unavailable: [
        {scope: "visual_semantics", reason: "像素测量不代表看懂内容。"},
        {scope: "speech_and_listening", reason: "本次没有转写或听感检查。"},
      ]};
    view.rerender(panel());
    const summary = screen.getByLabelText("本次目标执行状态");
    expect(summary).toHaveTextContent("成片已生成，助手抽查已完成");
    expect(screen.getByText("本轮回复曾中断。成片已生成，助手抽查已完成。")).toBeVisible();
    fireEvent.click(summary);
    const details = summary.closest("details")!;
    expect(within(details).getByText(/实际成片的有限抽帧与媒体参数，未逐帧检查/)).toBeVisible();
    expect(within(details).getByText("像素测量不代表看懂内容。")).toBeVisible();
    expect(within(details).getByText("本次没有转写或听感检查。")).toBeVisible();
    expect(within(details).getByText("助手抽查与自动质检分开记录。请回看成片，确认是否符合创作要求。")).toBeVisible();
    expect(within(details).queryByText("开始制作")).not.toBeInTheDocument();
    const attempt = openExecutionRecord(screen.getByText("开始制作"));
    expect(within(attempt).getByText("还不能确认这一步的结果。")).toBeVisible();
    const work = within(details).getByRole("link", {name: "打开作品"});
    expect(work).toHaveAttribute("href", "/tasks/task-one");
    expect(within(details).getByText("作品页会打开当前版本。此前的交付可在版本历史查看。")).toBeVisible();
    expect(within(details).getByText("这份检查记录对应本轮交付时的成片。")).toBeVisible();
    expect(within(details).queryByText(/当前输出有效|查看对应.*成片/)).not.toBeInTheDocument();
    expect(saved.turns[0].status).toBe("failed");
    expect(screen.getByRole("textbox")).toHaveValue("下一条草稿");
    goal.status = "invalidated";
    view.rerender(panel());
    expect(summary).toHaveTextContent("原目标已停止接续");
    expect(screen.queryByText(/助手抽查已完成/)).not.toBeInTheDocument();
    expect(screen.queryByRole("link", {name: "打开作品"})).not.toBeInTheDocument();
  });

  it("shows decoded frame times only from the completed goal's matching output observation", () => {
    const saved = goalTaskConversation("output_checked");
    const root = saved.turns[0];
    const goal = root.result!.goal_continuation as Record<string, unknown>;
    const checkpoint = {
      status: "completed", scope: "production_and_output_observation", job_id: "production-job",
      observation_job_id: "observation-job", timeline_version_id: "delivery-version", sha256: "a".repeat(64),
      measurement_scope: "actual_output_bounded_frames", unavailable: [
        { scope: "ocr", reason: "未提取文字。" },
      ],
    };
    goal.completed_output_checkpoint = checkpoint;
    const result = {
      observation_id: checkpoint.observation_job_id, task_id: saved.scope_id,
      timeline_version_id: checkpoint.timeline_version_id, target: {kind: "final"}, output_role: "composed_output",
      output: {producer_job_id: checkpoint.job_id, sha256: checkpoint.sha256},
      measurement_scope: checkpoint.measurement_scope,
      samples: [
        {timestamp_seconds: 8.47, frame_timestamp_seconds: 8.5},
        {timestamp_seconds: 1.49, frame_timestamp_seconds: 1.5},
        {timestamp_seconds: 4.98, frame_timestamp_seconds: 5},
      ],
    };
    const job = {job_id: checkpoint.observation_job_id, base_version_id: checkpoint.timeline_version_id,
      status: "succeeded", operation: "output_observation", result_kind: "observation"};
    const continuation = (id: string, sequence: number, mediaJob: object, originalTurnId = root.id): AssistantConversationTurn => ({
      ...root, id, sequence, status: "completed", user_message: "", assistant_text: "",
      result: {kind: "task_turn", response: {media_job: mediaJob}},
      events: [{type: "goal_continuation_started", source_kind: "business_event", original_turn_id: originalTurnId,
        source_turn_id: originalTurnId, event_id: id}],
    });
    const stray = {...result, samples: [{timestamp_seconds: 90, frame_timestamp_seconds: 90}]};
    const valid = continuation("actual-observation", 3, {...job, result});
    saved.turns.push(
      continuation("foreign-goal", 2, {...job, result: stray}, "another-goal"),
      valid,
      continuation("newer-preview", 4, {...job, result: {...stray, target: {kind: "preview"}}}),
      continuation("other-observation", 5, {...job, job_id: "other-job", result: stray}),
    );
    const refresh = vi.fn(), send = vi.fn();
    const panel = () => <AssistantConversationPanel state={state({conversation: saved, refresh})} input="" onInput={vi.fn()}
      onSend={send} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    fireEvent.click(screen.getByLabelText("本次目标执行状态"));
    const details = within(screen.getByLabelText("实际输出检查范围"));
    expect(details.getByText("实际抽帧时间 1.5 秒、5 秒、8.5 秒")).toBeVisible();
    expect(details.getByText("未提取文字。")).toBeVisible();

    const mismatches = [
      {...job, status: "stale", result},
      {...job, base_version_id: "other-version", result},
      {...job, result: {...result, observation_id: "other-observation"}},
      {...job, result: {...result, task_id: "other-task"}},
      {...job, result: {...result, timeline_version_id: "other-version"}},
      {...job, result: {...result, output: {...result.output, producer_job_id: "other-production"}}},
      {...job, result: {...result, output: {...result.output, sha256: "b".repeat(64)}}},
      {...job, result: {...result, measurement_scope: "header_only"}},
      {...job, result: {...result, target: {kind: "preview"}}},
    ];
    for (const mediaJob of mismatches) {
      valid.result = {kind: "task_turn", response: {media_job: mediaJob}};
      view.rerender(panel());
      expect(details.queryByText(/实际抽帧时间/)).not.toBeInTheDocument();
    }

    valid.result = {kind: "task_turn", response: {media_job: {...job, result: {...result, samples: [
      {timestamp_seconds: 1.46, frame_timestamp_seconds: 1.5},
      {timestamp_seconds: 1.49, frame_timestamp_seconds: 1.5},
      {timestamp_seconds: 9, frame_timestamp_seconds: null},
    ]}}}};
    view.rerender(panel());
    expect(details.getByText("实际抽帧时间 1.5 秒")).toBeVisible();
    expect(details.getByText(/未逐帧检查/)).toBeVisible();
    expect(details.getByText("未提取文字。")).toBeVisible();

    const question: AssistantConversationTurn = {...conversation().turns[0], id: "version-question", sequence: 6,
      user_message: "现在是哪一版？", assistant_text: "当前是 V10。", events: [],
      result: {kind: "task_turn", response: {media_job: {...job, result: stray}}}};
    saved.turns.push(question);
    view.rerender(panel());
    expect(screen.getByText("当前是 V10。")).toBeVisible();
    expect(screen.queryByLabelText("本次目标执行状态")).not.toBeInTheDocument();
    const history = screen.getByText("历史成片抽查");
    expect(history.closest("article")).toHaveAttribute("data-turn-id", root.id);
    fireEvent.click(history);
    const historical = within(history.closest("details")!);
    expect(historical.getByText("这份检查记录对应本轮交付时的成片。")).toBeVisible();
    expect(historical.getByText("实际抽帧时间 1.5 秒")).toBeVisible();
    expect(historical.getByText("未提取文字。")).toBeVisible();
    expect(historical.queryByLabelText("本轮交付的成片")).not.toBeInTheDocument();
    expect(historical.getAllByRole("button")).toHaveLength(1);
    fireEvent.click(historical.getByRole("button", {name: "回看本轮成片"}));
    const delivered = historical.getByLabelText("本轮交付的成片");
    expect(delivered).toHaveAttribute("src", `/api/creation-tasks/task-one/timeline/versions/delivery-version/artifacts/video?preview=true&expected_sha256=${checkpoint.sha256}`);
    expect(delivered).not.toHaveAttribute("autoplay");
    fireEvent.error(delivered);
    expect(historical.getByRole("alert")).toHaveTextContent("暂时无法播放这一版");
    fireEvent.click(historical.getByRole("button", {name: "重新读取本轮成片"}));
    expect(historical.getByLabelText("本轮交付的成片")).toHaveAttribute("src", `/api/creation-tasks/task-one/timeline/versions/delivery-version/artifacts/video?preview=true&expected_sha256=${checkpoint.sha256}`);
    fireEvent.click(history);
    fireEvent(history.closest("details")!, new Event("toggle"));
    expect(historical.queryByLabelText("本轮交付的成片")).not.toBeInTheDocument();
    fireEvent.click(history);
    expect(historical.queryByRole("link")).not.toBeInTheDocument();
    expect(refresh).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();

    // The host saves the check before starting its report. A new human turn
    // can interrupt that report while leaving the completed checkpoint intact.
    goal.status = "invalidated";
    goal.waiting_reason = "new_user_instruction";
    view.rerender(panel());
    expect(screen.queryByLabelText("本次目标执行状态")).not.toBeInTheDocument();
    expect(historical.getByText("实际抽帧时间 1.5 秒")).toBeVisible();
    expect(historical.getByText("未提取文字。")).toBeVisible();
    for (const reason of ["current_task_or_member_not_authorized", "original_media_job_no_longer_authorized",
      "unrelated_timeline_change", "new_user_turn", undefined]) {
      goal.waiting_reason = reason;
      view.rerender(panel());
      expect(screen.queryByText("历史成片抽查")).not.toBeInTheDocument();
    }
    goal.waiting_reason = "new_user_instruction";
    view.rerender(panel());

    valid.result = null;
    view.rerender(panel());
    const restoredHistory = screen.getByText("历史成片抽查").closest("details")!;
    expect(within(restoredHistory).queryByText(/实际抽帧时间/)).not.toBeInTheDocument();
    for (const key of ["task_id", "conversation_id", "workspace_id", "original_turn_id", "completed_output_checkpoint"]) {
      const original = goal[key];
      goal[key] = "mismatched";
      view.rerender(panel());
      expect(screen.queryByText("历史成片抽查")).not.toBeInTheDocument();
      goal[key] = original;
    }

    const next = goalTaskConversation("waiting_adoption").turns[0];
    const nextGoal = next.result!.goal_continuation as Record<string, unknown>;
    saved.turns.push({...next, id: "new-production", sequence: 7,
      result: {...next.result, goal_continuation: {...nextGoal,
        original_turn_id: "new-production", current_turn_id: "new-production"}}});
    view.rerender(panel());
    expect(screen.getByLabelText("本次目标执行状态")).toHaveTextContent("等待查看并采用修改");
    expect(screen.getByText("历史成片抽查").closest("article")).toHaveAttribute("data-turn-id", root.id);
  });

  it("retains the expanded goal and middle reading while a bound continuation appends real steps", async () => {
    const saved = goalTaskConversation();
    const positions = {current: new Map<string, number>()}, following = {current: new Map<string, boolean>()};
    const expanded = {current: new Map<string, Map<string, boolean>>()};
    const panel = () => <AssistantConversationPanel state={state({conversation: saved, historyScrollPositions: positions,
      historyFollowBottom: following, historyExpandedDetails: expanded})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    const summary = screen.getByLabelText("本次目标执行状态");
    fireEvent.click(summary);
    await waitFor(() => expect(expanded.current.get(saved.id)?.get("goal:turn-one")).toBe(true));
    const viewport = screen.getByRole("region", {name: "持久对话记录"});
    Object.defineProperties(viewport, {scrollHeight: {configurable: true, value: 1400}, clientHeight: {configurable: true, value: 400}});
    viewport.scrollTop = 200;
    fireEvent.scroll(viewport);
    saved.turns.push({...saved.turns[0], id: "real-auto-child", sequence: 2, user_message: "", status: "running", result: null,
      events: [{type: "goal_continuation_started", source_kind: "business_event", original_turn_id: "turn-one", source_turn_id: "turn-one", event_id: "real-job-finished"},
        {type: "tool_start", tool_id: 9, label: "检查实际输出"}]});
    (saved.turns[0].result!.goal_continuation as Record<string, unknown>).current_turn_id = "real-auto-child";
    (saved.turns[0].result!.goal_continuation as Record<string, unknown>).status = "running";
    view.rerender(panel());
    expect(summary.closest("details")).toHaveAttribute("open");
    expect(screen.getByText("正在检查成片")).toBeVisible();
    expect(summary).not.toHaveTextContent("检查实际输出");
    expect(viewport.scrollTop).toBe(200);
    expect(following.current.get(saved.id)).toBe(false);
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
    view.unmount();
    render(panel());
    expect(screen.getByLabelText("本次目标执行状态").closest("details")).toHaveAttribute("open");
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
  });
});

const resourceReceipt: ResourceAdmissionReceipt = {
  observation_id: "resource-observation", device_request_id: "device-request", task_id: "task-one", job_id: "job-preview",
  input_digest: "frozen-input", base_version_id: "version-base", attempt_number: 1, last_grant_generation: null,
  phase: "admission", observation_kind: "first_refused", checked_at: "2026-10-13T01:02:03Z",
  observed_interval_seconds: 0.1, context: "pending_request", admitted: false,
  checks: [{metric: "cpu_percent", unit: "percent", actual: 95.6, minimum: null, maximum: 91, passed: false},
    {metric: "available_memory_bytes", unit: "bytes", actual: 1073741824, minimum: 3221225472, maximum: null, passed: false}],
  summary: "首次检查时设备资源余量不足，本请求仍在等待。", repair_action: "请等待资源恢复后查询原请求。",
};

describe('persisted section and restore receipts',()=>{
  it.each([
    ["not_ready", "task_authorization_expired", "本次保存时后台执行授权未就绪（原授权已过期）；修改已保留。", "保存时制作授权已过期。继续制作前，请重新授权。"],
    ["not_ready", "task_authorization_outside_scope", "本次保存时后台执行授权未就绪（修改超出原授权范围）；修改已保留。", "保存时原授权未覆盖当前制作。请核对作品的制作授权。"],
    ["authorization_ready", null, "本次保存时后台执行授权已核验；设备准入尚未检查。", "保存时已确认制作权限，尚未检查电脑是否能开始制作。"],
  ])("updates only the presentation of stored restore replies for %s / %s", (status, reason_code, old, expected) => {
    const saved = projectedTaskConversation("queued");
    const turn = saved.turns[0];
    const original = "原修改的撤销或重做已保存为新版本；实际采用和产物以当前作品为准。" + old;
    turn.assistant_text = original;
    turn.status = "completed";
    const response = turn.result!.response as Record<string,unknown>;
    response.media_job = null;
    response.timeline_restore = {kind: "timeline_restore_request", action: "query", request_id: "original",
      receipt: {status: "applied", execution_readiness: {status, reason_code}}};
    render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.queryByText(/后台执行授权|设备准入/)).not.toBeInTheDocument();
    if (status === "authorization_ready") expect(screen.queryByText(expected, {exact: false})).toBeNull();
    else expect(screen.getByText(expected, {exact: false})).toBeVisible();
    expect(turn.assistant_text).toBe(original);
  });

  it.each(['apply','restore'])('shows saved authorization checks separately from successful %s and device admission',kind=>{
    const saved=projectedTaskConversation('queued');
    const response=saved.turns[0].result!.response as Record<string,unknown>;
    response.media_job=null;response.edit_preview=null;
    const panel=()=> <AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view=render(panel());
    for (const status of ['not_ready','authorization_ready',null]) {
      const readiness=status ? {status,reason_code:status==='not_ready'?'task_authorization_expired':null,device_admission:'not_checked'} : null;
      if(kind==='apply') {
        saved.turns[0].result!.timeline_action='apply';
        response.timeline_action='apply';
        response.edit_request={phase:'apply',status:'recorded',result:{execution_readiness:readiness}};
      } else response.timeline_restore={kind:'timeline_restore_request',action:'query',request_id:'original',
        receipt:{status:'applied',execution_readiness:readiness}};
      view.rerender(panel());
      if(status==='not_ready') expect(screen.getByText('保存时制作授权已过期。继续制作前，请重新授权。')).toBeVisible();
      else expect(screen.queryByText(/保存时制作授权已过期/)).not.toBeInTheDocument();
      expect(screen.queryByText(/保存时已确认制作权限/)).not.toBeInTheDocument();
    }
  });
  it('shows an invalidated section as history and offers original request readback for unknown restoration',()=>{
    const saved=projectedTaskConversation('queued');
    const response=saved.turns[0].result!.response as Record<string,unknown>;
    response.media_job=null;response.edit_preview=null;
    response.segment_revision={kind:'segment_revision',action:'query',request_id:'section-request',revision:{
      task_id:'task-one',request_id:'section-request',status:'succeeded',adoption:{status:'invalidated',reason:'section_render_inputs_changed'}}};
    const panel=()=> <AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view=render(panel());
    expect(screen.getByText('原段产物仅保留为历史，当前作品未采用')).toBeVisible();
    expect(screen.getByText('当前片段的画面、声音或字幕已变化，原视频仅供历史查看。')).toBeVisible();
    expect(screen.queryByText('section_render_inputs_changed')).not.toBeInTheDocument();
    response.segment_revision=null;
    response.timeline_restore={kind:'timeline_restore_request',action:'undo',request_id:'restore-original',receipt:null,
      failure:{reason:'响应中断',submission_effect:'unknown',repair_action:'查询原请求'}};
    view.rerender(panel());
    expect(screen.getByText('撤销或重做结果尚未知；请查询原请求')).toBeVisible();
    expect(screen.getByRole('button',{name:'查询原操作结果'})).toBeVisible();
  });
});

describe("persisted storyboard regeneration receipts", () => {
  function storyboard(status: Extract<AssistantStoryboardRegeneration, {kind: "storyboard_regeneration_receipt"}>["receipt"]["status"],
    action: "submit" | "query" = "submit"): AssistantStoryboardRegeneration {
    return {kind: "storyboard_regeneration_receipt", action,
      receipt: {request_id: "storyboard-original", task_id: "task-one", job_id: "job-storyboard", status,
        stage: "montage_plan", script_id: "script-original", narration_cache_key: "narration-original",
        base_timeline_version_id: "version-original", base_timeline_sequence: 1,
        result: status === "succeeded" ? {request_id: "storyboard-original", montage_plan_id: "montage-saved",
          timeline_version_id: "version-saved", timeline_sequence: 2, operation_id: "operation-saved"} : null,
        failure_reason: status === "failed" ? "来源已变化，原故事板保留。" : null,
        result_url: "/api/creation-tasks/task-one/montage/plan/requests/storyboard-original"}};
  }
  function withStoryboard(outcome: AssistantStoryboardRegeneration) {
    const saved = projectedTaskConversation("queued");
    saved.turns[0].assistant_text = "";
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = null;
    response.storyboard_regeneration = outcome;
    return saved;
  }

  it.each([
    ["queued", "故事板重算已排队；尚未保存新故事板版本。"],
    ["running", "正在重算故事板；尚未保存新故事板版本。"],
    ["interrupted", "故事板重算已中断；尚未核实新故事板版本是否保存。"],
    ["succeeded", "新故事板版本已保存，可撤销；成片尚未重新生成。"],
    ["failed", "故事板重算失败；原稿保留。"],
    ["cancelled", "故事板重算已取消；未保存新故事板版本。"],
  ] as const)("shows the persisted %s storyboard result without claiming a video", (status, label) => {
    const saved = withStoryboard(storyboard(status));
    const original = structuredClone(saved);
    render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    expect(details.querySelector("summary")).toBeNull();
    expect(within(details).getByText(label)).toBeVisible();
    expect(details).not.toHaveTextContent(/预览已安排|成片已生成|视频已完成|已提交开始制作/);
    if (status === "failed") expect(details).not.toHaveTextContent("来源已变化，原故事板保留。");
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
    expect(saved).toEqual(original);
  });

  it.each(["unknown", "rejected"] as const)("keeps the original %s request without declaring success or retrying", kind => {
    const outcome: AssistantStoryboardRegeneration = {
      kind: kind === "unknown" ? "storyboard_regeneration_unknown" : "storyboard_regeneration_rejected",
      action: "submit", request_id: "storyboard-original",
      query_url: "/api/creation-tasks/task-one/montage/plan/requests/storyboard-original",
      failure: {reason: "原请求响应未能核验。", repair_action: "请查询原请求，不重复提交。"},
    };
    const saved = withStoryboard(outcome);
    const original = structuredClone(saved);
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={onSend} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    expect(within(details).getByText(kind === "unknown"
      ? "故事板重算结果尚未核实；原请求定位已保留，请查询原请求，不重复提交。"
      : "故事板重算请求已被拒绝；未取得新故事板版本。")).toBeVisible();
    expect(details).not.toHaveTextContent("原请求响应未能核验。");
    expect(details).not.toHaveTextContent(/新故事板版本已保存|成片已生成/);
    if (kind === "unknown") expect(details).not.toHaveTextContent(/重算失败|请求已被拒绝/);
    expect(onSend).not.toHaveBeenCalled();
    expect(saved).toEqual(original);
  });

  it.each(["queued", "succeeded"] as const)("identifies a historical query with a %s receipt as the original request", status => {
    const saved = withStoryboard(storyboard(status, "query"));
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    expect(within(details).getByText(status === "queued"
      ? "原故事板重算请求：故事板重算已排队；尚未保存新故事板版本。"
      : "原请求记录：故事板版本已保存；不代表当前版本或成片已更新。")).toBeVisible();
    expect(details).not.toHaveTextContent("新故事板版本已保存");
  });
});

describe("persisted business result cards", () => {
  it("reads the original queued job after the reply stops without offering to edit the request again", async () => {
    const saved = projectedTaskConversation("queued");
    saved.turns[0].status = "stopped";
    const refresh = vi.fn().mockResolvedValue(saved);
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input="" onInput={vi.fn()}
      onSend={onSend} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText(/本轮已停止/)).toBeVisible();
    expect(screen.getByText(/预览已安排，正在等待后台处理/)).toBeVisible();
    expect(screen.queryByRole("button", {name: "恢复到输入框"})).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name: /查看处理进度|查询原操作结果/}));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(onSend).not.toHaveBeenCalled();
  });

  it("shows the first same-request refusal beside the current wait and preserves the next draft", () => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, waiting_reason: "resource_busy", resource_wait: resourceReceipt};
    const original = structuredClone(saved);
    const onInput = vi.fn(), onSend = vi.fn();
    const rendered = render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={onInput}
      onSend={onSend} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    const receipt = screen.getByText("首次资源检查 · 未通过").closest("details")!;
    expect(screen.queryByText("处理详情")).toBeNull();
    expect(receipt).toHaveAttribute("open");
    expect(within(details).getByText("等待处理：本机资源检查尚未通过，正在等待满足制作条件。")).toBeVisible();
    expect(within(receipt).getByText(resourceReceipt.summary)).toBeVisible();
    expect(within(receipt).getByText("CPU 使用率：实测 95.6%；不高于 91%；检查未通过。")).toBeVisible();
    expect(within(receipt).getByText("可用内存：实测 1,073,741,824 字节；至少 3,221,225,472 字节；检查未通过。")).toBeVisible();
    expect(rendered.container.querySelector('time[datetime="2026-10-13T01:02:03Z"]')).toHaveTextContent("2026/10/13 01:02:03 UTC");
    expect(within(receipt).getByText("采样窗口：0.1 秒。")).toBeVisible();
    expect(within(receipt).getByText(resourceReceipt.repair_action)).toBeVisible();
    expect(details).not.toHaveTextContent(/实时|当前 CPU|预览已生成|device-request|frozen-input/);
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
    expect(onInput).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();
    expect(saved).toEqual(original);
  });

  it("follows an arriving receipt for the same queued Job and preserves reading when it becomes history", () => {
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0, height = 600;
    const request = vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
      frames.set(++frameId, callback); return frameId;
    });
    const cancel = vi.spyOn(window, "cancelAnimationFrame").mockImplementation(id => { frames.delete(id); });
    const paint = () => { const pending = [...frames.values()]; frames.clear(); pending.forEach(callback => callback(0)); };
    const reading = {historyScrollPositions: {current: new Map<string, number>()},
      historyFollowBottom: {current: new Map<string, boolean>()},
      historyExpandedDetails: {current: new Map<string, Map<string, boolean>>()}};
    const saved = projectedTaskConversation("queued");
    const panel = (conversation: AssistantConversation) => <AssistantConversationPanel state={state({conversation, ...reading})}
      input="保留下一条草稿" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    try {
      const view = render(panel(saved));
      const history = screen.getByLabelText("持久对话记录");
      Object.defineProperties(history, {clientHeight: {configurable: true, value: 200},
        scrollHeight: {configurable: true, get: () => height}});
      act(paint);
      history.scrollTop = 400;
      fireEvent.scroll(history);
      const pending = structuredClone(saved);
      const response = pending.turns[0].result!.response as Record<string, unknown>;
      response.media_job = {...response.media_job as Record<string, unknown>, resource_wait: resourceReceipt};
      height = 1000;
      view.rerender(panel(pending));
      act(paint);
      expect(history.scrollTop).toBe(800);
      expect(screen.getByText(resourceReceipt.summary)).toBeVisible();
      history.scrollTop = 120;
      fireEvent.scroll(history);
      const cancelled = structuredClone(pending);
      const cancelledResponse = cancelled.turns[0].result!.response as Record<string, unknown>;
      cancelledResponse.media_job = {...cancelledResponse.media_job as Record<string, unknown>, status: "cancelled",
        resource_wait: {...resourceReceipt, context: "history"}};
      view.rerender(panel(cancelled));
      act(paint);
      expect(history.scrollTop).toBe(120);
      expect(screen.getByText("历史资源检查 · 未通过").closest("details")).not.toHaveAttribute("open");
      expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
    } finally { request.mockRestore(); cancel.mockRestore(); }
  });

  it("shows unknown first observations without manufacturing a refusal, values or a sampling window", () => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    const receipt: ResourceAdmissionReceipt = {...resourceReceipt, observation_kind: "first_unknown", admitted: null,
      observed_interval_seconds: null, summary: "首次检查时暂不能可靠读取可用内存。", checks: [{
        metric: "available_memory_bytes", unit: "bytes", actual: null, minimum: 3221225472, maximum: null, passed: null}]};
    response.media_job = {...response.media_job as Record<string, unknown>, waiting_reason: "resource_unknown", resource_wait: receipt};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const record = screen.getByText("首次资源检查 · 暂未核实").closest("details")!;
    expect(record).toHaveAttribute("open");
    expect(within(record).getByText("可用内存：实测值未知；至少 3,221,225,472 字节；检查结果未知。")).toBeVisible();
    expect(record).not.toHaveTextContent(/实测 0|检查未通过|采样窗口|预览已生成/);
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
  });

  it("describes an expired observation as a check rather than an unapplied edit", () => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, status:"stale", result_kind:"observation"};
    render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText("原输出检查已失效，仅保留历史；请按当前条件重新检查。")).toBeVisible();
    expect(screen.queryByText(/原修改结果已过期/)).not.toBeInTheDocument();
  });

  it.each([
    ["cancelled", "cancelled", "后台处理已取消，未据此应用修改。"],
    ["stale", "expired", "原修改结果已过期，仅保留为历史，不能沿旧版本应用。"],
    ["succeeded", "proposed", "修改方案已准备好，可以查看并决定是否采用。"],
  ])("keeps %s state while putting its prior refusal in history", (status, outcome, label) => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, status, waiting_reason: null,
      resource_wait: {...resourceReceipt, context: "history", summary: "首次检查时设备资源余量不足。"}};
    if (status === "succeeded") response.edit_preview = {proposal: {id: "proposal-preview", task_id: "task-one", workspace_id: "workspace-one", status: "proposed"}};
    saved.turns[0].result!.continuation = {type: "business_result", status: outcome, actionable: outcome === "proposed"};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const history = screen.getByText("历史资源检查 · 未通过").closest("details")!;
    expect(screen.getByText(label)).toBeVisible();
    expect(history).not.toHaveAttribute("open");
    expect(within(history).getByText("首次检查时设备资源余量不足。")).not.toBeVisible();
    fireEvent.click(within(history).getByText("历史资源检查 · 未通过"));
    expect(within(history).getByText("这是该请求的历史检查记录，不能代表当前设备资源或执行许可。")).toBeVisible();
    expect(within(history).getByText("CPU 使用率：实测 95.6%；不高于 91%；检查未通过。")).toBeVisible();
    expect(screen.queryByText(/等待处理：|首次资源检查 ·/)).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
  });

  it.each([null, undefined])("keeps generic waiting text when resource_wait is %s", resource_wait => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, waiting_reason: "resource_busy", resource_wait};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText("等待处理：本机资源检查尚未通过，正在等待满足制作条件。")).toBeVisible();
    expect(screen.queryByText(/首次资源检查|历史资源检查|CPU|字节|首次检查时间/)).not.toBeInTheDocument();
  });

  it.each([
    ["resource_busy", "本机资源检查尚未通过，正在等待满足制作条件。"],
    ["resource_unknown", "暂不能确认设备资源是否足够。"],
  ])("shows the actual %s wait in the default-open result without inventing resource measurements", (reason, label) => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, waiting_reason: reason};
    saved.turns[0].result!.continuation = {status: "queued", actionable: false, waiting_reason: reason};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    expect(screen.queryByText("处理详情")).toBeNull();
    expect(within(details).getByText(`等待处理：${label}`)).toBeVisible();
    expect(within(details).queryByText(reason)).not.toBeInTheDocument();
    expect(details).not.toHaveTextContent(/处理未完成|交换空间|GiB|CPU|已生成预览/);
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
    expect(response.media_job).toMatchObject({job_id: "job-preview", waiting_reason: reason});
  });

  it("shows the actual cancelled conversation receipt without its generic unfinished-processing reason", () => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, status: "cancelled",
      waiting_reason: null, failure_reason: "user_cancelled", repair_action: null};
    saved.turns[0].result!.continuation = {status: "cancelled", actionable: false,
      waiting_reason: "媒体处理未完成；查看作业原因后再决定下一步。"};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="保留下一条草稿" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    expect(details.querySelector("summary")).toBeNull();
    expect(within(details).queryByText("预览已取消")).not.toBeInTheDocument();
    expect(within(details).getByText("后台处理已取消，未据此应用修改。")).toBeVisible();
    expect(details).not.toHaveTextContent(/user_cancelled|处理未完成|这次操作没有完成|预览已生成|修改已应用/);
    expect(screen.getByRole("textbox")).toHaveValue("保留下一条草稿");
    expect(response.media_job).toMatchObject({job_id: "job-preview", status: "cancelled",
      waiting_reason: null, failure_reason: "user_cancelled", repair_action: null});
    expect(saved.turns[0].result!.continuation).toMatchObject({status: "cancelled",
      waiting_reason: "媒体处理未完成；查看作业原因后再决定下一步。"});
  });

  it("shows the failed media job without its unstructured diagnostic fields", () => {
    const saved = projectedTaskConversation("queued");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.media_job = {...response.media_job as Record<string, unknown>, status: "failed", waiting_reason: null,
      failure_reason: "当前镜头源文件不可读取。", repair_action: "请重新定位镜头源素材。"};
    saved.turns[0].result!.continuation = {status: "failed", actionable: false, waiting_reason: null};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const details = document.querySelector<HTMLElement>(".assistant-turn-result")!;
    expect(within(details).getByText("后台处理未完成；请查看实际原因，当前草稿未因此改变。")).toBeVisible();
    expect(details).not.toHaveTextContent(/当前镜头源文件不可读取|请重新定位镜头源素材/);
    expect(within(details).queryByText("预览已取消")).not.toBeInTheDocument();
  });

  it("allows a failed model turn's host-verified actionable preview to be read, while stopped and unverified failures remain closed", async () => {
    const saved = projectedTaskConversation("proposed");
    saved.turns[0].status = "failed";
    const refresh = vi.fn().mockResolvedValue(saved), open = vi.fn();
    const panel = () => <AssistantConversationPanel state={state({conversation: saved, refresh})} input="" onInput={vi.fn()}
      onSend={vi.fn()} onOpenEditProposal={open} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    fireEvent.click(screen.getByRole("button", {name: "查看并应用方案"}));
    await waitFor(() => expect(open).toHaveBeenCalledWith(saved.turns[0]));
    expect(refresh).toHaveBeenCalledOnce();
    saved.turns[0].status = "stopped";
    view.rerender(panel());
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
    saved.turns[0].status = "failed";
    delete saved.turns[0].result!.continuation;
    view.rerender(panel());
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
  });

  it.each([
    ["save", "已保存"], ["query", "已查到原工具"], ["update", "新版本"], ["revoke", "已停用"],
  ] as const)("shows the actual %s tool receipt without offering edit adoption", (action, text) => {
    const saved = projectedTaskConversation("queued");
    saved.turns[0].result = {...saved.turns[0].result, response: {
      ...saved.turns[0].result!.response as Record<string, unknown>, media_job: null,
      script_tool: {action, status: "recorded", tool_id: "tool-real", tool_version: 2,
        expected_version: 1, query_url: "/api/media-script-tools/tool-real", tool: {name: "小标题"}},
    }};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText(new RegExp(text))).toBeVisible();
    expect(screen.getByText(/v2/)).toBeVisible();
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: /查看处理进度|查询原操作结果/})).not.toBeInTheDocument();
  });

  it("shows an unknown CAS write as unverified while retaining the actual source and the original query", async () => {
    const saved = projectedTaskConversation("queued");
    saved.turns[0].result = {...saved.turns[0].result, response: {
      ...saved.turns[0].result!.response as Record<string, unknown>,
      media_job: {status: "succeeded", result_kind: "graphic_source", result: {source_ref: "source", artifact_id: "image"}},
      script_tool: {action: "update", status: "unknown", tool_id: "tool-real", tool_version: 3,
        expected_version: 1, query_url: "/api/media-script-tools/tool-real", submitted_input: {expected_version: 1}},
    }};
    const refresh = vi.fn().mockResolvedValue(saved), send = vi.fn();
    render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input="新草稿" onInput={vi.fn()}
      onSend={send} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText(/v3.*不能证明本次更新成功/)).toBeVisible();
    expect(screen.getByText("已生成可供预览的图片。")).toBeVisible();
    expect(screen.queryByText(/新版本.*已保存/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name: "查询原操作结果"}));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(send).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
  });

  it("shows a real succeeded PNG source without presenting it as an applied edit or finished video", () => {
    const saved = projectedTaskConversation("queued");
    const result = saved.turns[0].result!;
    result.response = {...result.response as Record<string, unknown>, media_job: {
      job_id: "script-job", status: "succeeded", result_kind: "graphic_source", base_version_id: "version-base",
      result: {source_ref: "artifact:graphic-actual", artifact_id: "graphic-actual", sha256: "a".repeat(64),
        size_bytes: 156, name: "panel.png", width: 64, height: 64, applied: false}, failure_reason: null,
      waiting_reason: null, repair_action: null}};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText(/图片来源已生成，可以继续预览它在视频里的效果/)).toBeVisible();
    expect(screen.getByText(/尚未应用到草稿或生成成片/)).toBeVisible();
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
  });
  it("opens the actionable proposal from the same freshly read turn and preserves the next draft", async () => {
    const saved = projectedTaskConversation("proposed");
    const open = vi.fn(), send = vi.fn(), editDraft = vi.fn(), refresh = vi.fn().mockResolvedValue(saved);
    render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input="尚未发送的下一条要求"
      onInput={editDraft} onSend={send} onOpenEditProposal={open} busy={false} configured scopeLabel="当前任务"/>);
    fireEvent.click(screen.getByRole("button", {name: "查看并应用方案"}));
    await waitFor(() => expect(open).toHaveBeenCalledWith(saved.turns[0]));
    expect(screen.getByRole("textbox")).toHaveValue("尚未发送的下一条要求");
    expect(editDraft).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("uses the expired projection instead of an older unknown-request flag", () => {
    const saved = projectedTaskConversation("unknown");
    saved.turns[0].result = {...saved.turns[0].result, continuation: {type: "business_result", event_id: "event-stale",
      status: "stale", actionable: false, waiting_reason: "仅保留原目标的历史结果"}};
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.getByText(/原修改结果已过期/)).toBeVisible();
    expect(screen.queryByRole("button", {name: /查看处理进度|查询原操作结果/})).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
  });

  it.each(["queued", "unknown"] as const)("shows actual %s after the model ends and queries without sending or changing the focused draft", async status => {
    const saved = projectedTaskConversation(status);
    const refresh = vi.fn().mockResolvedValue(saved), send = vi.fn(), input = vi.fn();
    render(<AssistantConversationPanel state={state({conversation: saved, refresh})} input="正在写的新草稿"
      onInput={input} onSend={send} busy={false} configured scopeLabel="当前任务"/>);
    const textbox = screen.getByRole("textbox");
    textbox.focus();
    const query = screen.getByRole("button", {name: status === "unknown" ? "查询原操作结果" : "查看处理进度"});
    expect(query).toBeVisible();
    fireEvent.click(query);
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(send).not.toHaveBeenCalled();
    expect(input).not.toHaveBeenCalled();
    expect(textbox).toHaveValue("正在写的新草稿");
    expect(textbox).toHaveFocus();
    expect(screen.queryByText("正在回复")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
    if (status === "unknown") expect(screen.getByText("目前还不能确认这次操作是否完成。")).toBeVisible();
    else expect(screen.getByText(/预览已安排，正在等待后台处理/)).toBeVisible();
  });

  it("opens only the freshly read actionable proposal and removes the adopted card's action", async () => {
    const pending = projectedTaskConversation("proposed"), adopted = projectedTaskConversation("confirmed");
    const open = vi.fn(), refresh = vi.fn().mockResolvedValue(adopted);
    const panel = (saved: AssistantConversation) => <AssistantConversationPanel state={state({conversation: saved, refresh})}
      input="" onInput={vi.fn()} onSend={vi.fn()} onOpenEditProposal={open} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel(pending));
    fireEvent.click(screen.getByRole("button", {name: "查看并应用方案"}));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(open).not.toHaveBeenCalled();
    view.rerender(panel(adopted));
    expect(screen.queryByRole("button", {name: "查看并应用方案"})).not.toBeInTheDocument();
    expect(screen.getByText("修改已保存到草稿，可撤销。")).toBeVisible();
    expect(screen.queryByRole("button", {name: /查看处理进度|查询原操作结果/})).not.toBeInTheDocument();
  });

  it("does not offer review when a proposal receipt has no readable preview", () => {
    const saved = projectedTaskConversation("proposed");
    const response = saved.turns[0].result!.response as Record<string, unknown>;
    response.edit_preview = null;
    render(<AssistantConversationPanel state={state({conversation: saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} onOpenEditProposal={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    expect(screen.queryByRole("button", {name: /查看.*方案/})).not.toBeInTheDocument();
  });

  it("preserves scroll position when an earlier turn receives an asynchronous result", () => {
    const saved = projectedTaskConversation("queued");
    saved.turns.push({...conversation().turns[0], id: "later-turn", sequence: 2});
    const positions = {current: new Map<string, number>()}, following = {current: new Map<string, boolean>()};
    const panel = () => <AssistantConversationPanel state={state({conversation: saved, historyScrollPositions: positions,
      historyFollowBottom: following})} input="下一条草稿" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    const viewport = screen.getByRole("region", {name: "持久对话记录"});
    Object.defineProperties(viewport, {scrollHeight: {configurable: true, value: 1400}, clientHeight: {configurable: true, value: 400}});
    viewport.scrollTop = 230;
    fireEvent.scroll(viewport);
    saved.turns[0] = projectedTaskConversation("proposed").turns[0];
    view.rerender(panel());
    expect(viewport.scrollTop).toBe(230);
    expect(following.current.get(saved.id)).toBe(false);
    expect(screen.getByRole("textbox")).toHaveValue("下一条草稿");
  });
});

describe("AssistantConversationPanel", () => {
  it("returns to the latest reply explicitly without enabling follow while reading earlier messages", () => {
    const saved = conversation();
    const positions = { current: new Map<string, number>() }, following = { current: new Map<string, boolean>() };
    render(<AssistantConversationPanel state={state({ conversation: saved, historyScrollPositions: positions, historyFollowBottom: following })}
      input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
    const viewport = screen.getByRole("region", { name: "持久对话记录" });
    Object.defineProperties(viewport, { scrollHeight: { configurable: true, value: 1400 }, clientHeight: { configurable: true, value: 400 } });
    viewport.scrollTop = 200;
    fireEvent.scroll(viewport);
    expect(following.current.get(saved.id)).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "回到最新回复" }));
    expect(viewport.scrollTop).toBe(1000);
    expect(positions.current.get(saved.id)).toBe(1000);
    expect(following.current.get(saved.id)).toBe(true);
    expect(screen.queryByRole("button", { name: "回到最新回复" })).not.toBeInTheDocument();
  });
  it.each(["completed", "stopped", "failed"] as const)("withholds this turn's reply actions while streaming and exposes only truthful %s actions at its terminal state", terminal => {
    const saved = conversation();
    const partial = { ...saved.turns[0], id: "streamed-turn", sequence: 2, user_message: "当前要求",
      assistant_text: "**已经生成的部分正文**", status: "running" as const, events: [], result: null };
    saved.turns = [saved.turns[0], partial];
    const handoff = vi.fn();
    const panel = () => <AssistantConversationPanel state={state({ conversation: saved })} input="下一条草稿"
      onInput={vi.fn()} onSend={vi.fn()} onCreatePlanFromReply={handoff} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    const article = () => view.container.querySelectorAll(".assistant-persisted-turn")[1] as HTMLElement;
    expect(within(article()).getByText("已经生成的部分正文")).toBeVisible();
    expect(within(article()).queryByRole("button", { name: "复制回复" })).not.toBeInTheDocument();
    expect(within(article()).queryByRole("button", { name: "回复操作" })).not.toBeInTheDocument();
    expect(within(view.container.querySelectorAll(".assistant-persisted-turn")[0] as HTMLElement).getByRole("button", { name: "复制回复" })).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("下一条草稿");
    expect(screen.queryByText("正在回复")).not.toBeInTheDocument();
    saved.turns = [saved.turns[0], { ...partial, status: terminal,
      assistant_text: `${partial.assistant_text}\n\n收到的后续正文。` }];
    view.rerender(panel());
    expect(within(article()).getByRole("button", { name: "复制回复" })).toBeInTheDocument();
    expect(within(article()).getByText("收到的后续正文。")).toBeVisible();
    expect(screen.queryByText("正在回复")).not.toBeInTheDocument();
    if (terminal === "completed") {
      expect(within(article()).getByRole("button", { name: "带入新任务文案" })).toBeInTheDocument();
    } else {
      expect(within(article()).queryByRole("button", { name: "回复操作" })).not.toBeInTheDocument();
      expect(within(article()).getByText(partial.user_message)).toBeVisible();
      expect(within(article()).queryByRole("button", { name: /复制原要求|恢复到输入框/ })).not.toBeInTheDocument();
    }
    expect(screen.getByRole("textbox")).toHaveValue("下一条草稿");
    expect(handoff).not.toHaveBeenCalled();
  });

  it("keeps a greeting to readable text and small actions, with keyboard access to reply use", () => {
    const saved = conversation();
    saved.turns = [{ ...saved.turns[0], user_message: "你好", assistant_text: "你好，有什么想做的？", events: [], result: { kind: "conversation" } }];
    const handoff = vi.fn();
    render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()} onSend={vi.fn()}
      onCreatePlanFromReply={handoff} busy={false} configured scopeLabel="首页创作"/>);
    expect(screen.getByText("你好，有什么想做的？")).toBeVisible();
    expect(screen.queryByText("本轮结果")).not.toBeInTheDocument();
    expect(screen.queryByText(/未记录领域写入/)).not.toBeInTheDocument();
    expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "复制回复" }).textContent).toBe("");
    const copy = screen.getByRole("button", { name: "复制回复" });
    expect(within(copy.closest("footer")!).getAllByRole("button")).toEqual([copy]);
    expect(screen.queryByText("查看过程")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "带入新任务文案" }));
    expect(handoff).toHaveBeenCalledWith(saved.turns[0]);
  });

  it("mounts a single header action set into its own shell slot and preserves actual change callbacks", async () => {
    const saved = conversation();
    const historic = { ...saved, id: "historic", title: "旧对话", draft_text: "旧草稿" };
    const createNew = vi.fn().mockResolvedValue({ ...saved, id: "new", draft_text: "" });
    const resume = vi.fn().mockResolvedValue(historic);
    const onInput = vi.fn(), changed = vi.fn(), send = vi.fn();
    const controller = state({ createNew, resume, loadList: vi.fn().mockResolvedValue([saved, historic]),
      conversations: [saved, historic], setError: vi.fn() });
    const view = render(<section data-conversation-pane aria-label="对话"><header><div data-assistant-header-actions/></header>
      <AssistantConversationPanel state={controller} input="当前草稿" onInput={onInput} onSend={send}
        onConversationChange={changed} busy={false} configured scopeLabel="首页" legacyHistory={<details><summary>旧版只读历史</summary><p>任务原始旧回复</p></details>}/></section>);
    const slot = view.container.querySelector<HTMLElement>("[data-assistant-header-actions]")!;
    expect(within(slot).getByRole("button", {name: "历史对话：新对话"})).toHaveTextContent("新对话");
    expect(within(slot).getByRole("button", { name: "新建对话" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "新建对话" })).toHaveLength(1);
    expect(view.container.querySelector(".assistant-conversation-caption .assistant-header-controls")).toBeNull();
    expect(screen.queryByText("旧版只读历史")).not.toBeInTheDocument();
    fireEvent.click(within(slot).getByRole("button", { name: "新建对话" }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    expect(onInput).toHaveBeenLastCalledWith("");
    fireEvent.click(within(slot).getByRole("button", { name: /^历史对话：/ }));
    const dialog = await screen.findByRole("dialog", { name: "历史对话" });
    expect(within(dialog).getByRole("button", {name: "重命名"})).toBeEnabled();
    expect(within(dialog).getByText("旧版只读历史")).toBeInTheDocument();
    expect(within(dialog).getByText("任务原始旧回复")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: /旧对话/ }));
    await waitFor(() => expect(resume).toHaveBeenCalledWith("historic"));
    expect(onInput).toHaveBeenLastCalledWith("旧草稿");
    expect(changed).toHaveBeenCalledTimes(2);
    expect(send).not.toHaveBeenCalled();
  });

  it("distinguishes unsent first-work drafts in history and resumes the selected conversation", async () => {
    const draftA = {
      ...conversation("home", "draft:one"), id: "draft-conversation-a", draft_version: 1,
      draft_text: "剪一条公司活动回顾\n保留讲话声", turns: [],
    };
    const draftB = {
      ...conversation("home", "draft:two"), id: "draft-conversation-b", draft_version: 1,
      draft_text: "准备产品演示的第一版", turns: [],
    };
    const named = { ...draftA, id: "named-draft", title: "周五制作讨论" };
    const conversations = [draftB, draftA, named];
    const resume = vi.fn().mockResolvedValue(draftA);
    const onInput = vi.fn();
    render(<AssistantConversationPanel
      state={state({ conversations, loadList: vi.fn().mockResolvedValue(conversations), resume })}
      input="" onInput={onInput} onSend={vi.fn()} busy={false} configured scopeLabel="首页"
    />);

    fireEvent.click(screen.getByRole("button", { name: /^历史对话：/ }));
    const dialog = await screen.findByRole("dialog", { name: "历史对话" });
    expect(within(dialog).getByRole("button", { name: /准备产品演示的第一版/ })).toBeVisible();
    expect(within(dialog).getByRole("button", { name: /周五制作讨论/ })).toBeVisible();
    fireEvent.click(within(dialog).getByRole("button", { name: /剪一条公司活动回顾/ }));
    await waitFor(() => expect(onInput).toHaveBeenCalledWith(draftA.draft_text));
    expect(resume).toHaveBeenCalledWith(draftA.id);
  });

  it.each(["created", "failed"] as const)("hides old content during slow creation and restores the right view when creation %s", async outcome => {
    const original = {...conversation("task"), title: "上一段作品对话"};
    const next = {...original, id: "new-task-conversation", title: "新对话", turns: [], creation_contexts: [{
      conversation_id: "creation-origin",
      turns: [{...original.turns[0], id: "origin-turn", status: "running" as const, user_message: "最初的制作要求"}],
    }]};
    api.getCurrentAssistantConversation.mockResolvedValue(original);
    api.listAssistantConversations.mockResolvedValue({items: [original]});
    let saveDraft!: (value: AssistantConversation) => void;
    api.updateAssistantConversation.mockImplementationOnce(() => new Promise<AssistantConversation>(resolve => { saveDraft = resolve; }));
    let finishCreation!: (value: AssistantConversation) => void;
    let failCreation!: (error: Error) => void;
    api.createAssistantConversation.mockImplementationOnce(() => new Promise<AssistantConversation>((resolve, reject) => {
      finishCreation = resolve;
      failCreation = reject;
    }));
    let controller!: ReturnType<typeof useAssistantConversation>;
    const changed = vi.fn();
    function Harness() {
      controller = useAssistantConversation({scope_kind: "task", scope_id: "task-one"});
      return <AssistantConversationPanel state={controller} input={controller.draftText} onInput={controller.setDraftText}
        onSend={vi.fn()} onConversationChange={changed} busy={false} configured scopeLabel="原作品"
        composerActions={<button type="button">修改目标</button>}/>;
    }
    render(<Harness/>);
    await screen.findByRole("region", {name: "助手对话：上一段作品对话"});
    const oldDraft = "保留在上一段对话的修改草稿";
    fireEvent.change(screen.getByRole("textbox"), {target: {value: oldDraft}});
    const lateStream = controller.bindTurnEvents(original.id, original.turns[0].id);
    expect(screen.queryByText("草稿尚未保存")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue(oldDraft);
    expect(screen.getByRole("region", {name: "助手对话：上一段作品对话"})
      .querySelector(".assistant-composer-status")).toBeNull();
    fireEvent.click(screen.getByRole("button", {name: "新建对话"}));
    const assertSwitching = () => {
      expect(screen.getByRole("status")).toHaveTextContent("正在切换对话…");
      expect(screen.queryByRole("log")).not.toBeInTheDocument();
      expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", {name: "修改目标"})).not.toBeInTheDocument();
      expect(screen.queryByRole("button", {name: "添加素材引用"})).not.toBeInTheDocument();
    };
    assertSwitching();
    await waitFor(() => expect(api.updateAssistantConversation).toHaveBeenCalledWith(original.id,
      expect.objectContaining({draft_text: oldDraft, expected_draft_version: 0, draft_write_id: expect.any(String)}),
      {keepalive: true}));
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    await act(async () => saveDraft({...original, draft_text: oldDraft, draft_version: 1}));
    await waitFor(() => expect(api.createAssistantConversation).toHaveBeenCalledWith({scope_kind: "task", scope_id: "task-one"}));
    act(() => lateStream({type: "text_delta", delta: "迟到的上一段回复"}));
    assertSwitching();

    if (outcome === "failed") {
      await act(async () => failCreation(new Error("暂时无法创建对话")));
      expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法创建对话");
      expect(screen.getByRole("region", {name: "助手对话：上一段作品对话"})).toBeVisible();
      expect(screen.getByText("请先读当前方案")).toBeVisible();
      expect(screen.getByRole("textbox")).toHaveValue(oldDraft);
      expect(changed).not.toHaveBeenCalled();
    } else {
      await act(async () => finishCreation(next));
      expect(await screen.findByRole("region", {name: "助手对话：新对话"})).toBeVisible();
      expect(screen.getByLabelText("空对话")).toBeVisible();
      expect(screen.getByRole("textbox")).toHaveValue("");
      expect(screen.queryByText("请先读当前方案")).not.toBeInTheDocument();
      expect(screen.getByText("创建要求与制作记录").closest("details")).not.toHaveAttribute("open");
      expect(screen.getByText("最初的制作要求")).not.toBeVisible();
      expect(changed).toHaveBeenCalledOnce();
    }
    expect(screen.queryByText(/迟到的上一段回复/)).not.toBeInTheDocument();
  });

  it("keeps transport errors and persisted failure text out of the ordinary conversation", () => {
    const marker = "QZX fictitious transport marker";
    const saved = conversation();
    saved.turns = [{ ...saved.turns[0], status: "failed", assistant_text: marker,
      events: [{ type: "error", message: marker }], result: { kind: "failure", message: marker } }];
    render(<AssistantConversationPanel state={state({ conversation: saved, error: marker })}
      input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>);
    expect(screen.getByRole("alert")).toHaveTextContent("没有收到完整回复，暂时无法确认具体原因。");
    expect(document.body).not.toHaveTextContent(marker);
    expect(document.body.innerHTML).not.toContain(marker);
    expect(screen.queryByText("诊断详情")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "复制回复"})).not.toBeInTheDocument();
  });

  it.each([false, true])("explains the original turn's confirmed model billing refusal once (error event %s)", (hasError) => {
    const saved = conversation();
    const onInput = vi.fn();
    const onSend = vi.fn();
    const raw = "QZX provider response";
    saved.turns = [{ ...saved.turns[0], status: "failed", assistant_text: "",
      events: hasError ? [{ type: "error", message: raw }] : [],
      result: { kind: "failure", failure_cause: "model_billing_required", message: raw } }];
    render(<AssistantConversationPanel state={state({ conversation: saved })}
      input="" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="首页"/>);
    expect(screen.getAllByText(/模型服务因账户计费问题拒绝了这次请求/)).toHaveLength(1);
    expect(screen.getByRole("alert")).toHaveTextContent(/到服务商平台核对余额和付费状态/);
    expect(document.body).not.toHaveTextContent(/这轮回复未能完成|本轮未完成|扣费|model_billing_required|QZX provider response/);
    expect(screen.getByRole("link", {name: "前往服务设置"})).toHaveAttribute("href", "/settings?section=model");
    expect(screen.queryByRole("button", {name: "恢复到输入框"})).toBeNull();
    expect(onInput).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it.each([
    { failure_cause: "unknown" },
    { failure_cause: "model_billing_required", submission_effect: "unknown" },
    { failure_cause: "model_billing_required", goal_business_actions: [{ kind: "execution_status", id: "job-one" }] },
  ])("does not offer billing guidance without a settled billing refusal (%j)", (facts) => {
    const saved = conversation();
    saved.turns = [{ ...saved.turns[0], status: "failed", assistant_text: "", events: [],
      result: { kind: "failure", ...facts, message: "provider claims payment is required (402)" } }];
    render(<AssistantConversationPanel state={state({ conversation: saved })}
      input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>);
    expect(screen.getByText(facts.submission_effect === "unknown" ? "目前还不能确认这次操作是否完成。" : "没有收到完整回复，暂时无法确认具体原因。")).toBeVisible();
    expect(document.body).not.toHaveTextContent(/核对余额|402|provider claims/);
  });

  it.each([
    { reason: undefined, unknown: false, feedback: "本次费用上限不足或暂时无法核实费用，付费步骤已暂停。请核对费用设置和用量后再继续。" },
    { reason: "unrecognized_reason", unknown: true, feedback: "本次费用上限不足或暂时无法核实费用，付费步骤已暂停。请核对费用设置和用量后再继续。" },
    { reason: "rate_unavailable", unknown: false, feedback: "暂时无法核对当前模型的价格，付费步骤已暂停。请核对模型价格，或选择价格可核对的模型后再继续。" },
    { reason: "limit_exceeded", unknown: true, feedback: "本次创作的剩余额度不足以覆盖这一步，付费步骤已暂停。请核对本次创作的费用上限和用量后再继续。" },
  ])("explains the confirmed budget pause for $reason and preserves the recovery action", ({ reason, unknown, feedback }) => {
    const saved = conversation("task");
    const raw = "QZX internal spending rule";
    const partialReply = "上一段文案已保存。";
    saved.turns = [{...saved.turns[0], status: "failed", assistant_text: partialReply, events: [{type: "error", message: raw}],
      result: {kind: "failure", failure_cause: "model_budget_blocked", message: raw,
        ...(reason ? {budget_block_reason: reason} : {}),
        ...(unknown ? {submission_effect: "unknown"} : {})}}];
    const onInput = vi.fn();
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="当前作品"/>);
    expect(screen.getByText(feedback)).toBeVisible();
    expect(screen.getByText(partialReply)).toBeVisible();
    expect(document.body).not.toHaveTextContent(/核对余额|欠费|这轮回复未能完成|这次修改未保存|model_budget_blocked|rate_unavailable|limit_exceeded|unrecognized_reason|QZX internal spending rule/);
    if (unknown) {
      expect(screen.getByRole("button", {name: "查询原操作结果"})).toBeVisible();
      expect(screen.queryByRole("button", {name: "恢复到输入框"})).not.toBeInTheDocument();
    } else {
      expect(screen.getByRole("link", {name: "查看费用设置"})).toHaveAttribute("href", "/settings?section=runtime");
      expect(onInput).not.toHaveBeenCalled();
    }
    expect(onSend).not.toHaveBeenCalled();
  });

  it("keeps an unresolved media edit separate from a confirmed authorization refusal", () => {
    const saved = conversation("task");
    saved.turns = [{...saved.turns[0], status: "failed", assistant_text: "", events: [{type: "unknown", message: "Raw unknown edit"}],
      result: {kind: "failure", failure_cause: "edit_media_authorization_rejected", submission_effect: "unknown", message: "Raw reason"}}];
    render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
    expect(screen.getByText("目前还不能确认这次操作是否完成。")).toBeVisible();
    expect(screen.queryByText(/到设置核对素材目录|Raw unknown edit|Raw reason/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "恢复到输入框"})).not.toBeInTheDocument();
  });

  it("keeps a public reply readable through an unrelated operation failure", () => {
    const saved = conversation();
    saved.turns = [{ ...saved.turns[0], assistant_text: "可以讨论 JSON 作为创作示例。", events: [], result: { kind: "conversation" } }];
    render(<AssistantConversationPanel state={state({ conversation: saved, error: "QZX unrelated transport failure" })}
      input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>);
    expect(screen.getByRole("alert")).toHaveTextContent("这次操作未能确认");
    expect(document.body).not.toHaveTextContent("QZX unrelated transport failure");
    expect(screen.getByText(saved.turns[0].assistant_text)).toBeVisible();
  });

  it("retries the current conversation after an initial read failure and restores its history and draft", async () => {
    const original = { ...conversation(), draft_text: "还未发送的修改" };
    const selected = {kind: "material" as const, label: "已选中的现场片段",
      selection: {scope: "segment" as const, asset_id: "asset-one", segment_id: "segment-two", expected_updated_at: "2026-10-09T00:00:00Z"}};
    api.getCurrentAssistantConversation.mockRejectedValueOnce(new Error("QZX fictitious read failure")).mockResolvedValueOnce(original);
    api.listAssistantConversations.mockResolvedValue({items: [original]});
    api.referenceSaved.set(original.id, {selected_reference: selected, reference_version: 2, status: "ready", reason: null});
    const send = vi.fn();
    function Harness() {
      const current = useAssistantConversation({scope_kind: "home", scope_id: "home"});
      return <AssistantConversationPanel state={current} input={current.draftText} onInput={current.setDraftText}
        onSend={send} busy={false} configured scopeLabel="首页"/>;
    }
    render(<AssistantConversationProvider><Harness /></AssistantConversationProvider>);
    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取当前对话");
    const unavailable = screen.getByRole("textbox");
    expect(unavailable).toBeDisabled();
    expect(unavailable).not.toHaveAttribute("placeholder");
    expect(unavailable).toHaveAccessibleDescription(/重新读取/);
    expect(unavailable).not.toHaveAccessibleDescription(/Enter|发送/);
    expect(screen.queryByLabelText("空对话")).not.toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain("QZX fictitious read failure");
    fireEvent.click(screen.getByRole("button", {name: "重新读取对话"}));
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(original.draft_text));
    expect(screen.getByText(original.turns[0].user_message)).toBeVisible();
    expect(await screen.findByText(selected.label)).toBeVisible();
    expect(api.getCurrentAssistantConversation.mock.calls).toEqual([
      [{scope_kind: "home", scope_id: "home"}], [{scope_kind: "home", scope_id: "home"}],
    ]);
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("follows streamed text and tools near the bottom, preserves middle reading across navigation, and resumes only after scrolling down", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({ items: [conversation()] });
    const sizes = observeSizes();
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    const request = vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
      frames.set(++frameId, callback); return frameId;
    });
    const cancel = vi.spyOn(window, "cancelAnimationFrame").mockImplementation(id => { frames.delete(id); });
    const paint = () => { const pending = [...frames.values()]; frames.clear(); pending.forEach(callback => callback(0)); };
    let controller!: ReturnType<typeof useAssistantConversation>;
    let height = 600;
    function Harness({ page }: { page: string }) {
      controller = useAssistantConversation({ scope_kind: "home", scope_id: "home" });
      return <AssistantConversationPanel key={page} state={controller} input="" onInput={vi.fn()}
        onSend={vi.fn()} busy={false} configured scopeLabel={page} />;
    }
    const measure = () => {
      const node = screen.getByLabelText("持久对话记录");
      Object.defineProperties(node, {
        clientHeight: { configurable: true, value: 200 },
        scrollHeight: { configurable: true, get: () => height },
      });
      return node;
    };
    try {
      const view = render(<Harness page="首页" />);
      await waitFor(() => expect(controller.loading).toBe(false));
      let history = measure();
      act(paint);
      history.scrollTop = 380; // 20 px from the bottom, inside the 48 px tolerance.
      fireEvent.scroll(history);
      let turn!: ReturnType<typeof controller.beginTurn>;
      await act(async () => { turn = controller.beginTurn("读取当前事实"); await turn.draftCheckpoint; });
      const stream = controller.bindTurnEvents(turn.conversationId, turn.localTurnId);
      act(() => {
        stream({ type: "turn_started", turn_id: "streamed-turn", turn_state: "running", draft_version: 2 });
        stream({ type: "text_delta", delta: "第一段真实流式回复。" });
      });
      height = 900;
      act(paint);
      expect(history.scrollTop).toBe(700);
      expect(controller.historyScrollPositions.current.get(turn.conversationId)).toBe(700);
      history.scrollTop = 120;
      fireEvent.scroll(history);
      act(() => stream({ type: "text_delta", delta: "后续回复继续增长。" }));
      height = 1400;
      act(paint);
      expect(history.scrollTop).toBe(120);
      view.rerender(<Harness page="素材库" />);
      history = measure();
      const streamedTurn = history.querySelector<HTMLElement>('[data-turn-id="streamed-turn"]')!;
      const remountedReply = streamedTurn.querySelector(".assistant-markdown .assistant-message-content")!;
      Object.defineProperty(remountedReply, "scrollHeight", { configurable: true, value: 250 });
      const transcript = within(history).getByRole("log");
      let transcriptHeight = 1400;
      Object.defineProperty(transcript, "scrollHeight", { configurable: true, get: () => transcriptHeight });
      act(paint);
      expect(remountedReply).toHaveTextContent("后续回复继续增长。");
      expect(screen.queryByRole("button", { name: "展开全文" })).not.toBeInTheDocument();
      expect(history.scrollTop).toBe(120);
      expect(history.style.overflowAnchor).toBe("none");
      act(() => sizes.resize(transcript));
      act(paint);
      expect(history.style.overflowAnchor).toBe("none");
      transcriptHeight += 25;
      act(() => sizes.resize(transcript));
      act(paint);
      expect(history.scrollTop).toBe(120);
      expect(history.style.overflowAnchor).toBe("");
      act(() => stream({ type: "text_delta", delta: "跨导航后仍在运行。" }));
      height = 1600;
      act(paint);
      expect(history.scrollTop).toBe(120);
      history.scrollTop = 1400;
      fireEvent.scroll(history);
      act(() => stream({ type: "tool_start", tool_id: 1, label: "读取当前任务" }));
      height = 1700;
      act(paint);
      expect(history.scrollTop).toBe(1500);
      act(() => stream({ type: "tool_end", tool_id: 1, label: "读取当前任务", ok: true, summary: "已读取实际资料。" }));
      height = 1800;
      // Opening a receipt is an explicit reading action before the pending follow frame.
      fireEvent.click(within(streamedTurn).getByText("已完成 1 项步骤").closest("summary")!);
      act(paint);
      expect(history.scrollTop).toBe(1500);
      expect(screen.getByText("已读取实际资料。")).toBeVisible();
      expect(screen.getByRole("button", {name: "回到最新回复"})).toBeVisible();
      history.scrollTop = 100;
      fireEvent.scroll(history);
      act(paint);
      expect(history.scrollTop).toBe(100);
      view.unmount();
    } finally { request.mockRestore(); cancel.mockRestore(); sizes.restore(); }
  });

  it("restores native history anchoring when a reopened short transcript never resizes", () => {
    const saved = conversation();
    const short = { ...saved.turns[0], user_message: "短要求", assistant_text: "短回复", events: [],
      result: { kind: "conversation" } };
    saved.turns = [short, { ...short, id: "another-short-reply", sequence: 2 }];
    const sizes = observeSizes();
    const historyScrollPositions = { current: new Map([[saved.id, 120]]) };
    const historyFollowBottom = { current: new Map([[saved.id, false]]) };
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "requestAnimationFrame", "cancelAnimationFrame"] });
    try {
      render(<AssistantConversationPanel state={state({ conversation: saved, historyScrollPositions, historyFollowBottom })}
        input="保留原草稿" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务" />);
      const history = screen.getByRole("region", { name: "持久对话记录" });
      const transcript = within(history).getByRole("log");
      Object.defineProperties(history, { scrollHeight: { value: 500 }, clientHeight: { value: 200 } });
      Object.defineProperty(transcript, "scrollHeight", { value: 500 });
      act(() => vi.advanceTimersToNextFrame());
      expect(history.scrollTop).toBe(120);
      expect(history.style.overflowAnchor).toBe("none");
      expect(screen.queryByRole("button", { name: "展开全文" })).not.toBeInTheDocument();
      act(() => sizes.resize(transcript));
      act(() => vi.advanceTimersByTime(200));
      expect(history.style.overflowAnchor).toBe("");
      expect(history.scrollTop).toBe(120);
      expect(screen.getByRole("textbox")).toHaveValue("保留原草稿");
    } finally { cleanup(); sizes.restore(); vi.useRealTimers(); }
  });

  it("restores two result reading expansions before restoring scroll after navigation remount", async () => {
    const saved = conversation();
    saved.turns = [1, 2].map(sequence => ({
      ...windowConversation("saved").turns[0], id: `window-${sequence}`, sequence, status: "completed" as const,
      assistant_text: "",
      events: [{ type: "tool_end" as const, tool_id: 1, label: "读取当前任务", ok: false,
                 summary: `API unreachable: tool ${sequence}` }],
    }));
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    api.listAssistantConversations.mockResolvedValue({ items: [saved] });
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    const request = vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
      frames.set(++frameId, callback); return frameId;
    });
    const cancel = vi.spyOn(window, "cancelAnimationFrame").mockImplementation(id => { frames.delete(id); });
    const paint = () => { const pending = [...frames.values()]; frames.clear(); pending.forEach(callback => callback(0)); };
    try {
      const hook = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
      await waitFor(() => expect(hook.result.current.loading).toBe(false));
      const panel = () => <AssistantConversationPanel state={hook.result.current} input="" onInput={vi.fn()}
        onSend={vi.fn()} busy={false} configured scopeLabel="当前对话" />;
      const first = render(panel());
      act(paint);
      first.container.querySelectorAll<HTMLDetailsElement>("details[data-reading-key]").forEach(detail => {
        detail.open = true;
        fireEvent(detail, new Event("toggle"));
      });
      const history = screen.getByLabelText("持久对话记录");
      history.scrollTop = 420;
      fireEvent.scroll(history);
      first.unmount();
      // Navigation remount initially has no hydrated turns; readiness must trigger restoration.
      const next = render(<AssistantConversationPanel state={{ ...hook.result.current, loading: true,
        conversation: { ...saved, turns: [] } }} input="" onInput={vi.fn()} onSend={vi.fn()}
        busy={false} configured scopeLabel="素材库" />);
      act(paint);
      next.rerender(panel());
      const restoredDetails = next.container.querySelectorAll<HTMLDetailsElement>("details[data-reading-key]");
      const publicDetails = [...restoredDetails];
      expect(publicDetails).toHaveLength(2);
      expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
      expect(publicDetails.every(detail => detail.open)).toBe(true);
      const restoredHistory = screen.getByLabelText("持久对话记录");
      let scroll = 0;
      Object.defineProperty(restoredHistory, "scrollTop", { configurable: true,
        get: () => scroll, set: value => { scroll = publicDetails.every(detail => detail.open) ? Math.min(value, 500) : 0; },
      });
      expect(scroll).toBe(0);
      act(paint);
      expect(scroll).toBe(420);
      next.rerender(<AssistantConversationPanel state={{ ...hook.result.current,
        conversation: { ...saved, id: "another-conversation" } }} input="" onInput={vi.fn()}
        onSend={vi.fn()} busy={false} configured scopeLabel="另一段对话" />);
      expect([...next.container.querySelectorAll<HTMLDetailsElement>("details[data-reading-key]")].every(detail => !detail.open)).toBe(true);
      act(paint);
      expect(scroll).toBe(0);
      next.unmount();
    } finally { request.mockRestore(); cancel.mockRestore(); }
  });

  it("offers an explicit reply transfer and a second confirmation before replacing a draft", () => {
    const onTransferReply = vi.fn();
    render(<AssistantConversationPanel state={state()} input="" onInput={vi.fn()} onSend={vi.fn()}
      onTransferReply={onTransferReply} transferDraftState="draft" busy={false} configured scopeLabel="当前任务" />);
    fireEvent.click(screen.getByRole("button", { name: "替换当前草稿并带入回复" }));
    expect(onTransferReply).not.toHaveBeenCalled();
    expect(screen.getByText("这会覆盖当前待确认文案。")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "确认替换并带入回复" }));
    expect(onTransferReply).toHaveBeenCalledWith(expect.objectContaining({ id: "turn-one" }), true);
  });

  it("offers an explicit new-task handoff for a completed home reply", () => {
    const onCreatePlanFromReply = vi.fn();
    render(<AssistantConversationPanel state={state()} input="" onInput={vi.fn()} onSend={vi.fn()}
      onCreatePlanFromReply={onCreatePlanFromReply} busy={false} configured scopeLabel="首页创作" />);
    fireEvent.click(screen.getByRole("button", { name: "带入新任务文案" }));
    expect(onCreatePlanFromReply).toHaveBeenCalledWith(expect.objectContaining({ id: "turn-one", status: "completed" }));
    expect(screen.queryByText("先确认制作方案和选题；这条回复只作为文案来源，不代替资料事实。")).not.toBeInTheDocument();
  });

  it("renders one saved Markdown body and exposes old tool events in the conversation flow", async () => {
    render(<AssistantConversationPanel state={state()} input="" onInput={vi.fn()} onSend={vi.fn()}
      busy={false} configured scopeLabel="首页创作" />);

    expect(screen.getByText("真实方案").tagName).toBe("STRONG");
    expect(screen.getAllByRole("button", { name: "复制回复" })).toHaveLength(1);
    expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
    const completed = screen.getByText("读取当前方案").closest("details")!;
    const interrupted = screen.getByText("检查新建方案").closest("details")!;
    expect(completed).not.toHaveAttribute("open");
    expect(interrupted).not.toHaveAttribute("open");
    expect(within(openExecutionRecord(completed)).getByText("已读取 1 项方案。")).toBeVisible();
    expect(within(openExecutionRecord(interrupted)).getByText("这一步没完成。")).toBeVisible();
    expect(screen.queryByText("这一步没有完成。")).not.toBeInTheDocument();
    expect(screen.queryByText("本轮结果")).not.toBeInTheDocument();

    expect(screen.queryByRole("button", { name: "技术能力状态（诊断）" })).toBeNull();
    expect(screen.queryByText(/本机 Pi 隔离版本检查/)).not.toBeInTheDocument();
  });

  it("uses the complete persisted assistant text when it extends past streamed deltas", () => {
    const saved = conversation();
    saved.turns = [{ ...saved.turns[0], assistant_text: "完整的 Markdown 正文\n\n**终态尾段**。",
      events: [{ type: "text_delta", delta: "完整的 Markdown 正文" }] }];
    render(<AssistantConversationPanel state={state({ conversation: saved })} input="" onInput={vi.fn()} onSend={vi.fn()}
      busy={false} configured scopeLabel="首页创作" />);
    expect(screen.getByText("终态尾段").tagName).toBe("STRONG");
    expect(screen.queryByText("完整的 Markdown 正文完整的 Markdown 正文")).not.toBeInTheDocument();
  });

  it("sends on plain Enter only, preserves Shift+Enter and IME composition, and restores input focus", async () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    render(<AssistantConversationPanel state={state()} input="下一条要求" onInput={vi.fn()} onSend={onSend}
      busy={false} configured scopeLabel="首页创作" />);
    const input = screen.getByRole("textbox", { name: "对话要求" });

    fireEvent.keyDown(input, { key: " " });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, { key: "Enter", isComposing: true, keyCode: 229 });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.compositionEnd(input);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("下一条要求");
    await Promise.resolve();
    expect(document.activeElement).toBe(input);
  });

  it("recovers a failed command read in place and keeps the unsent command", async () => {
    api.getAssistantCapabilities.mockRejectedValueOnce(new Error("synthetic_debug_field"));
    const onInput = vi.fn();
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={state()} input="/name" onInput={onInput} onSend={onSend}
      busy={false} configured scopeLabel="首页创作"/>);
    const draft = screen.getByRole("textbox", {name: "对话要求"});
    const retry = await screen.findByRole("button", {name: "重新读取可用命令"});
    expect(screen.getByText("暂时无法读取可用命令，草稿仍保留。")).toBeVisible();
    expect(screen.queryByText(/synthetic_debug_field/)).not.toBeInTheDocument();
    expect(draft).toHaveValue("/name");
    fireEvent.click(retry);
    expect(await screen.findByRole("option", {name: /命名对话/})).toBeVisible();
    expect(screen.queryByRole("button", {name: "重新读取可用命令"})).not.toBeInTheDocument();
    expect(draft).toHaveValue("/name");
    expect(draft).toHaveFocus();
    expect(onInput).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it("ends a stalled command read after 30 seconds and ignores its result after a manual retry", async () => {
    const capabilities = await api.getAssistantCapabilities();
    api.getAssistantCapabilities.mockClear();
    let finishOldRead!: (value: typeof capabilities) => void;
    api.getAssistantCapabilities.mockImplementationOnce(() => new Promise(resolve => { finishOldRead = resolve; }));
    const onInput = vi.fn();
    const onSend = vi.fn();
    const createNew = vi.fn();
    vi.useFakeTimers({toFake: ["setTimeout", "clearTimeout"]});
    try {
      render(<AssistantConversationPanel state={state({ createNew })} input="/new" onInput={onInput} onSend={onSend}
        busy={false} configured scopeLabel="首页创作"/>);
      const draft = screen.getByRole("textbox", {name: "对话要求"});
      act(() => vi.advanceTimersByTime(29_999));
      expect(screen.getByRole("button", {name: "发送"})).toHaveAccessibleDescription("正在读取可用命令");
      const oldSignal = api.getAssistantCapabilities.mock.calls[0][0] as AbortSignal;
      expect(oldSignal.aborted).toBe(false);

      act(() => vi.advanceTimersByTime(1));
      expect(oldSignal.aborted).toBe(true);
      expect(screen.getByText("暂时无法读取可用命令，草稿仍保留。")).toBeVisible();
      expect(api.getAssistantCapabilities).toHaveBeenCalledTimes(1);

      await act(async () => { fireEvent.click(screen.getByRole("button", {name: "重新读取可用命令"})); });
      expect(api.getAssistantCapabilities).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("option", {name: /新对话/})).toBeVisible();

      await act(async () => { finishOldRead({ ...capabilities, application_commands: [] }); });
      expect(screen.getByRole("option", {name: /新对话/})).toBeVisible();
      expect(draft).toHaveValue("/new");
      expect(draft).toHaveFocus();
      expect(onInput).not.toHaveBeenCalled();
      expect(onSend).not.toHaveBeenCalled();
      expect(createNew).not.toHaveBeenCalled();
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  it.each(["timeout", "unmount"])("skips the obsolete capability read when local identity resolves after %s", async boundary => {
    let finishIdentityRead!: (value: Response) => void;
    const fetchMock = vi.fn(() => new Promise<Response>(resolve => { finishIdentityRead = resolve; }));
    vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
    vi.stubGlobal("fetch", fetchMock);
    vi.useFakeTimers({toFake: ["setTimeout", "clearTimeout"]});
    api.getAssistantCapabilities.mockImplementationOnce(getAssistantCapabilities);
    try {
      const view = render(<AssistantConversationPanel state={state()} input="/name" onInput={vi.fn()} onSend={vi.fn()}
        busy={false} configured scopeLabel="首页创作"/>);
      expect(fetchMock).toHaveBeenCalledWith(expect.stringMatching(/\/api\/members\/whoami$/), expect.objectContaining({ method: "GET" }));
      const signal = api.getAssistantCapabilities.mock.calls[0][0] as AbortSignal;
      const read = api.getAssistantCapabilities.mock.results[0].value;
      if (boundary === "timeout") {
        act(() => vi.advanceTimersByTime(30_000));
        expect(screen.getByText("暂时无法读取可用命令，草稿仍保留。")).toBeVisible();
      } else {
        view.unmount();
      }
      expect(signal.aborted).toBe(true);

      finishIdentityRead(Response.json({ member_token: "local-member", role: "owner" }));
      await expect(read).rejects.toMatchObject({ name: "AbortError" });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      cleanup();
      vi.useRealTimers();
      vi.unstubAllGlobals();
      vi.unstubAllEnvs();
    }
  });

  it.each(["/new", "/resume conversation-two"]) ("loads the returned draft after %s instead of the previous selection", async (command) => {
    const next = { ...conversation(), id: command.startsWith("/new") ? "conversation-new" : "conversation-two",
      draft_text: "恢复到这个会话的草稿", turns: [] };
    const onInput = vi.fn();
    const current = state({
      createNew: vi.fn().mockResolvedValue(next),
      resume: vi.fn().mockResolvedValue(next),
    });
    render(<AssistantConversationPanel state={current} input={command} onInput={onInput} onSend={vi.fn()}
      busy={false} configured scopeLabel="首页创作" />);

    await waitFor(() => expect(screen.getByRole("button", {name: "发送"})).toHaveAccessibleDescription(/Enter 执行本地会话操作/));
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(onInput).toHaveBeenCalledWith(next.draft_text));
  });

  it.each(["/new", "/name 会话甲", "/resume conversation-two", "/help"].flatMap((command) =>
    (["button", "enter"] as const).map((activation) => [command, activation] as const))) (
    "keeps %s available without a configured model via %s", async (command, activation) => {
    const next = { ...conversation(), id: "conversation-next", draft_text: "保留的当前草稿" };
    const renamed = { ...conversation(), title: "会话甲", draft_text: "保留的当前草稿" };
    const createNew = vi.fn().mockResolvedValue(next);
    const rename = vi.fn().mockResolvedValue(renamed);
    const resume = vi.fn().mockResolvedValue(next);
    const current = state({
      createNew, rename, resume,
    });
    const onSend = vi.fn();
    const onInput = vi.fn();
    const onConversationChange = vi.fn();
    render(<AssistantConversationPanel state={current} input={command} onInput={onInput} onSend={onSend}
      onConversationChange={onConversationChange} busy={false} configured={false} scopeLabel="首页创作" />);
    await waitFor(() => expect(screen.getByRole("button", {name: "发送"})).toHaveAccessibleDescription(/Enter 执行本地会话操作/));
    const send = screen.getByRole("button", { name: "发送" });
    expect(send).toBeEnabled();
    expect(send).toHaveAccessibleDescription( "Enter 执行本地会话操作；无效命令不会发送给模型");

    if (activation === "button") fireEvent.click(send);
    else fireEvent.keyDown(screen.getByRole("textbox", { name: "对话要求" }), { key: "Enter" });

    if (command === "/new") {
      await waitFor(() => expect(createNew).toHaveBeenCalledOnce());
      expect(onConversationChange).toHaveBeenCalledOnce();
      expect(onInput).toHaveBeenCalledWith(next.draft_text);
    } else if (command.startsWith("/name")) {
      await waitFor(() => expect(rename).toHaveBeenCalledWith("会话甲"));
      expect(onInput).toHaveBeenCalledWith(renamed.draft_text);
      expect(onConversationChange).not.toHaveBeenCalled();
    } else if (command.startsWith("/resume")) {
      await waitFor(() => expect(resume).toHaveBeenCalledWith("conversation-two"));
      expect(onConversationChange).toHaveBeenCalledOnce();
      expect(onInput).toHaveBeenCalledWith(next.draft_text);
    } else {
      await waitFor(() => expect(onInput).toHaveBeenCalledWith("/"));
      expect(createNew).not.toHaveBeenCalled();
      expect(rename).not.toHaveBeenCalled();
      expect(resume).not.toHaveBeenCalled();
    }
    expect(onSend).not.toHaveBeenCalled();
  });

  it.each(["button", "enter"] as const)("keeps invalid commands local when no model is configured via %s", async (activation) => {
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={state()} input="/unknown value" onInput={vi.fn()} onSend={onSend}
      busy={false} configured={false} scopeLabel="首页创作" />);
    await waitFor(() => expect(screen.getByRole("button", {name: "发送"})).toHaveAccessibleDescription(/Enter 执行本地会话操作/));
    const send = screen.getByRole("button", { name: "发送" });
    expect(send).toBeEnabled();

    if (activation === "button") fireEvent.click(send);
    else fireEvent.keyDown(screen.getByRole("textbox", { name: "对话要求" }), { key: "Enter" });

    expect(await screen.findByRole("alert")).toHaveTextContent("此命令格式不正确或当前不可用，没有发送给模型");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("blocks ordinary text consistently when the model is unconfigured", async () => {
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={state()} input="继续创作" onInput={vi.fn()} onSend={onSend}
      busy={false} configured={false} scopeLabel="首页创作" />);
    const send = screen.getByRole("button", { name: "发送" });
    expect(send).toBeDisabled();
    expect(send).toHaveAccessibleDescription( "请先配置对话服务");
    fireEvent.click(send);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "对话要求" }), { key: "Enter" });
    expect(await screen.findByRole("alert")).toHaveTextContent("请先配置对话服务");
    expect(onSend).not.toHaveBeenCalled();
  });

  it.each([
    ["busy", false, true, "本轮正在处理，请稍后再发送"],
    ["running", true, false, "暂时无法核对本次引用，请稍后发送。"],
  ] as const)("does not repeat ordinary sends while %s", async (_stateName, running, busy, reason) => {
    const current = state({ conversation: running ? {
      ...conversation(), turns: [{ ...conversation().turns[0], status: "running" as const }],
    } : conversation() });
    const onSend = vi.fn();
    render(<AssistantConversationPanel state={current} input="再发一条" onInput={vi.fn()} onSend={onSend}
      busy={busy} configured scopeLabel="首页创作" />);
    if (running) {
      expect(screen.queryByRole("button", { name: "发送" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "停止本轮" })).toBeEnabled();
    } else {
      const send = screen.getByRole("button", { name: "正在处理" });
      expect(send).toBeDisabled();
      expect(send).toHaveAccessibleDescription( reason);
    }
    fireEvent.keyDown(screen.getByRole("textbox", { name: "对话要求" }), { key: "Enter" });
    expect(await screen.findByRole("alert")).toHaveTextContent(reason);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("keeps an invalid application command visible and does not send it to Pi", async () => {
    const capabilities = await api.getAssistantCapabilities();
    let finishRead!: (value: typeof capabilities) => void;
    api.getAssistantCapabilities.mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve; }));
    const onSend = vi.fn();
    const createNew = vi.fn();
    const current = state({ createNew });
    render(<AssistantConversationPanel state={current} input="/new unexpected" onInput={vi.fn()} onSend={onSend}
      busy={false} configured scopeLabel="首页创作" />);
    const send = screen.getByRole("button", { name: "发送" });
    expect(send).toBeDisabled();
    expect(send).toHaveAccessibleDescription("正在读取可用命令");
    fireEvent.click(send);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "对话要求" }), { key: "Enter" });
    expect(createNew).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();

    await act(async () => { finishRead(capabilities); });
    expect(send).toBeEnabled();
    fireEvent.click(send);
    expect(await screen.findByRole("alert")).toHaveTextContent("此命令格式不正确");
    expect(screen.getByRole("textbox", {name: "对话要求"})).toHaveValue("/new unexpected");
    expect(createNew).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it("continues editing a historical failure explicitly and protects a nonempty current draft",()=>{
    const saved=conversation();saved.turns[0].status="failed";
    const onInput=vi.fn(),onSend=vi.fn();
    const view=render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="工作区"/>);
    fireEvent.click(screen.getByRole("button",{name:"恢复到输入框"}));
    expect(onInput).toHaveBeenCalledWith(saved.turns[0].user_message);
    expect(onSend).not.toHaveBeenCalled();
    view.rerender(<AssistantConversationPanel state={state({conversation:saved})} input="当前新草稿" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="工作区"/>);
    expect(screen.getByText(saved.turns[0].user_message)).toBeVisible();
    expect(screen.queryByRole("button",{name:"恢复到输入框"})).not.toBeInTheDocument();
    expect(screen.queryByRole("button",{name:"复制原要求"})).not.toBeInTheDocument();
    expect(onInput).toHaveBeenCalledOnce();
    expect(screen.getByRole("textbox")).toHaveValue("当前新草稿");
  });

  it("keeps a restored running turn as the send gate and exposes its stop action", () => {
    const running = conversation();
    running.turns = [{ ...running.turns[0], id: "restored-running-turn", status: "running" }];
    const stop = vi.fn();
    render(<AssistantConversationPanel state={state({ conversation: running, stop })} input="继续写" onInput={vi.fn()} onSend={vi.fn()}
      busy={false} configured scopeLabel="首页创作" />);
    expect(screen.queryByRole("button", { name: "发送" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "停止本轮" })).toBeInTheDocument();
  });

  it("keeps activity visible between tool completion and reply, then collapses the completed process", () => {
    const saved = conversation();
    saved.turns = [{...saved.turns[0], status: "running", assistant_text: "", result: null,
      events: [{type: "tool_start", tool_id: 1, label: "读取当前方案"},
        {type: "tool_end", tool_id: 1, label: "读取当前方案", ok: true, summary: "方案已读取"}]}];
    const stop = vi.fn().mockResolvedValue(undefined);
    const panel = () => <AssistantConversationPanel state={state({conversation: saved, stop})} input=""
      onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>;
    const view = render(panel());
    expect(screen.getByRole("status")).toHaveTextContent("正在处理");
    expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: /查看处理进度|查询原操作结果/})).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "发送"})).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "追加要求"})).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name: "停止本轮"}));
    expect(stop).toHaveBeenCalledOnce();
    saved.turns = [{...saved.turns[0], status: "completed", assistant_text: "方案内容已核实"}];
    view.rerender(panel());
    expect(screen.queryByText("正在处理")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", {name: "停止本轮"})).not.toBeInTheDocument();
    expect(screen.queryByText("用量与诊断")).not.toBeInTheDocument();
    expect(screen.getByText("方案内容已核实")).toBeVisible();
  });

  it("keeps a late stream callback bound to the conversation and turn that sent it", async () => {
    const first = conversation();
    const second = { ...conversation(), id: "conversation-two", turns: [], draft_text: "" };
    api.getCurrentAssistantConversation.mockResolvedValue(first);
    api.listAssistantConversations.mockResolvedValue({ items: [first] });
    api.updateAssistantConversation.mockImplementation(async (id: string) => ({ ...(id === first.id ? first : second), draft_text: "" }));
    api.createAssistantConversation.mockResolvedValue(second);
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(first.id));

    let stream: (event: AssistantStreamEvent) => void = () => undefined;
    await act(async () => {
      const turn = await result.current.beginTurn("旧会话发送中的请求");
      stream = result.current.bindTurnEvents(turn.conversationId, turn.localTurnId);
    });
    await act(async () => { await result.current.createNew(); });
    expect(result.current.conversation?.id).toBe(second.id);
    expect(result.current.isCurrentConversation(first.id)).toBe(false);
    expect(result.current.isCurrentConversation(second.id)).toBe(true);
    act(() => stream({ type: "text_delta", delta: "迟到的旧流事件" }));
    expect(result.current.conversation?.turns).toHaveLength(0);
  });

  it("records turn_started before the active scope gate so a late failure cannot restore a submitted message", async () => {
    const first = { ...conversation(), turns: [], draft_text: "" };
    const second = { ...conversation("task", "task-one"), id: "task-conversation", turns: [], draft_text: "" };
    api.getCurrentAssistantConversation.mockImplementation(async (scope: { scope_kind: string; scope_id: string }) =>
      scope.scope_kind === "home" ? first : second);
    api.listAssistantConversations.mockImplementation(async (scope: { scope_kind: string; scope_id: string }) => ({
      items: scope.scope_kind === "home" ? [first] : [second],
    }));
    api.updateAssistantConversation.mockImplementation(async (id: string, update: { draft_text?: string; expected_draft_version?: number }) => ({
      ...(id === first.id ? first : second), draft_text: update.draft_text ?? "",
      draft_version: (update.expected_draft_version ?? 0) + 1,
    }));

    const { result, rerender } = renderHook(({ scope }) => useAssistantConversation(scope), {
      initialProps: { scope: { scope_kind: "home" as "home" | "task", scope_id: "home" } },
    });
    await waitFor(() => expect(result.current.conversation?.id).toBe(first.id));
    let pending!: ReturnType<typeof result.current.beginTurn>;
    let stream!: (event: AssistantStreamEvent) => void;
    await act(async () => {
      pending = result.current.beginTurn("上一范围已提交的请求");
      stream = result.current.bindTurnEvents(pending.conversationId, pending.localTurnId);
      await pending.draftCheckpoint;
    });

    rerender({ scope: { scope_kind: "task", scope_id: "task-one" } });
    await waitFor(() => expect(result.current.conversation?.id).toBe(second.id));
    act(() => stream({ type: "turn_started", turn_id: "persisted-old-turn", turn_state: "running", draft_version: 2 }));
    api.restoreUnpersistedAssistantTurnDraft.mockResolvedValue({
      status: "already_persisted",
      conversation: {
        ...first, draft_version: 2,
        turns: [{ ...conversation().turns[0], id: "persisted-old-turn", status: "running" }],
      },
    });
    const updateCount = api.updateAssistantConversation.mock.calls.length;

    await act(async () => {
      expect(await result.current.failUnpersistedTurn(pending.conversationId, pending.localTurnId, "连接中断")).toBe(true);
    });

    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(updateCount);
    expect(result.current.conversation?.id).toBe(second.id);
    expect(result.current.draftText).toBe("");
  });

  it("shows a sent user turn immediately without waiting for the server request", async () => {
    const initial = { ...conversation(), draft_text: "上次未提交草稿", turns: [] };
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({ items: [initial] });
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.loading).toBe(false));
    const updatesBeforeBegin = api.updateAssistantConversation.mock.calls.length;

    let created!: ReturnType<typeof result.current.beginTurn>;
    act(() => { created = result.current.beginTurn("即时显示这条要求"); });
    expect(created.conversationId).toBe(initial.id);
    expect(result.current.conversation?.turns.at(-1)?.user_message).toBe("即时显示这条要求");
    expect(result.current.conversation?.turns.at(-1)?.status).toBe("running");
    expect(result.current.draftText).toBe("");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(updatesBeforeBegin);
  });

  it("marks a conversation inactive when its hook unmounts during a pending draft checkpoint", async () => {
    const initial = { ...conversation(), turns: [], draft_text: "" };
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({ items: [initial] });
    const { result, unmount } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let turn!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => {
      turn = result.current.beginTurn("卸载前等待保存的请求");
      await turn.draftCheckpoint;
    });

    unmount();

    expect(result.current.isCurrentConversation(initial.id)).toBe(false);
  });

  it("turns an unpersisted failed optimistic turn into a retryable draft", async () => {
    const saved = conversation();
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    api.listAssistantConversations.mockResolvedValue({ items: [saved] });
    api.getAssistantConversation.mockResolvedValue(saved);
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(saved.id));
    let localTurnId = "";
    await act(async () => {
      const turn = result.current.beginTurn("请再试一次读取当前方案");
      localTurnId = turn.localTurnId;
      await turn.draftCheckpoint;
      await result.current.refresh();
      api.restoreUnpersistedAssistantTurnDraft.mockResolvedValue({
        status: "restored", conversation: { ...saved, draft_text: "请再试一次读取当前方案", draft_version: 2 },
      });
      expect(await result.current.failUnpersistedTurn(turn.conversationId, turn.localTurnId, "网络请求未能建立轮次。")).toBe(true);
    });
    expect(result.current.conversation?.turns.some((turn) => turn.id === localTurnId)).toBe(false);
    expect(result.current.draftText).toBe("请再试一次读取当前方案");
    expect(api.restoreUnpersistedAssistantTurnDraft).toHaveBeenCalledWith(saved.id, {
      client_request_id: expect.any(String), user_message: "请再试一次读取当前方案", expected_draft_version: 1,
    });
  });

  it("restores the original request when the draft checkpoint failed before persisting", async () => {
    const initial = { ...conversation(), turns: [], draft_text: "" };
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({ items: [initial] });
    api.updateAssistantConversation.mockRejectedValueOnce(new Error("checkpoint unavailable"));
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let turn!: ReturnType<typeof result.current.beginTurn>;
    act(() => { turn = result.current.beginTurn("检查点失败仍需保留的原句"); });
    await expect(turn.draftCheckpoint).rejects.toThrow("checkpoint unavailable");

    await act(async () => {
      expect(await result.current.failUnpersistedTurn(turn.conversationId, turn.localTurnId, "连接中断")).toBe(true);
    });

    expect(api.restoreUnpersistedAssistantTurnDraft).toHaveBeenCalledWith(initial.id, {
      client_request_id: turn.clientRequestId, user_message: "检查点失败仍需保留的原句", expected_draft_version: 0,
    });
    expect(result.current.draftText).toBe("检查点失败仍需保留的原句");
    expect(result.current.conversation?.draft_version).toBe(1);
  });

  it("keeps a late unpersisted-turn failure in its original conversation without replacing a newer conversation draft", async () => {
    const first = { ...conversation(), turns: [], draft_text: "" };
    const second = { ...conversation(), id: "conversation-two", turns: [], draft_text: "" };
    api.getCurrentAssistantConversation.mockResolvedValue(first);
    api.listAssistantConversations.mockResolvedValue({ items: [first, second] });
    api.createAssistantConversation.mockResolvedValue(second);
    api.getAssistantConversation.mockResolvedValue(first);
    api.updateAssistantConversation.mockImplementation(async (id: string, update: { draft_text?: string; expected_draft_version?: number }) => ({
      ...(id === first.id ? first : second), draft_text: update.draft_text ?? "",
      draft_version: (update.expected_draft_version ?? 0) + 1,
      updated_at: "2026-10-09T00:01:00Z",
    }));
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(first.id));
    let pending!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => { pending = result.current.beginTurn("旧会话原始要求"); await pending.draftCheckpoint; });
    api.restoreUnpersistedAssistantTurnDraft.mockResolvedValue({
      status: "restored", conversation: { ...first, draft_text: "旧会话原始要求", draft_version: 2 },
    });
    await act(async () => { await result.current.createNew(); });
    act(() => result.current.setDraftText("新会话较新的草稿"));

    await act(async () => {
      expect(await result.current.failUnpersistedTurn(pending.conversationId, pending.localTurnId, "旧请求连接失败说明")).toBe(true);
    });

    expect(api.updateAssistantConversation).not.toHaveBeenCalledWith(first.id, expect.objectContaining({ draft_text: "" }));
    expect(api.restoreUnpersistedAssistantTurnDraft).toHaveBeenCalledWith(first.id, {
      client_request_id: expect.any(String), user_message: "旧会话原始要求", expected_draft_version: 1,
    });
    expect(result.current.conversation?.id).toBe(second.id);
    expect(result.current.draftText).toBe("新会话较新的草稿");
  });

  it("does not restore a submitted turn over a newer draft in the same conversation", async () => {
    const initial = { ...conversation(), turns: [], draft_text: "" };
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({ items: [initial] });
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let pending!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => { pending = result.current.beginTurn("已提交但失败的要求"); await pending.draftCheckpoint; });
    act(() => result.current.setDraftText("发送后新写的草稿"));
    api.restoreUnpersistedAssistantTurnDraft.mockResolvedValue({
      status: "restored", conversation: { ...initial, draft_text: "已提交但失败的要求", draft_version: 2 },
    });

    await act(async () => {
      expect(await result.current.failUnpersistedTurn(pending.conversationId, pending.localTurnId, "网络失败说明")).toBe(true);
    });

    expect(result.current.draftText).toBe("发送后新写的草稿");
    expect(result.current.conversation?.turns.some((turn) => turn.id === pending.localTurnId)).toBe(false);
  });

  it.each(["failed","stopped"] as const)("restores a persisted %s turn original text with draft CAS and keeps its durable record", async terminal => {
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("QA 本机文字连接错误验证，不执行任何写入。");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"real-failed-turn",turn_state:"running",draft_version:2}));
    act(()=>stream({type:"turn_status",turn_id:"real-failed-turn",turn_state:terminal}));
    expect(result.current.draftText).toBe("QA 本机文字连接错误验证，不执行任何写入。");
    await waitFor(()=>expect(api.updateAssistantConversation).toHaveBeenLastCalledWith(initial.id,{draft_text:result.current.draftText,expected_draft_version:2}));
    expect(result.current.conversation?.turns).toHaveLength(1);
    expect(result.current.conversation?.turns[0]).toMatchObject({id:"real-failed-turn",status:terminal});
    expect(api.restoreUnpersistedAssistantTurnDraft).not.toHaveBeenCalled();
  });

  it.each(["新写的草稿",""])("does not restore a terminal turn after the user edits the next draft to %j", async nextText=>{
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("原始失败要求");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"persisted-turn",turn_state:"running",draft_version:2}));
    act(()=>result.current.setDraftText(nextText));
    const count=api.updateAssistantConversation.mock.calls.length;
    act(()=>stream({type:"turn_status",turn_id:"persisted-turn",turn_state:"failed"}));
    expect(result.current.draftText).toBe(nextText);
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(count);
  });

  it("does not restore an old stream over the same conversation after an explicit resume epoch",async()=>{
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("旧epoch原文");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"persisted-turn",turn_state:"running",draft_version:2}));
    api.resumeAssistantConversation.mockResolvedValue({...result.current.conversation,draft_text:"",draft_version:3});
    await act(async()=>{await result.current.resume(initial.id);});
    const count=api.updateAssistantConversation.mock.calls.length;
    act(()=>stream({type:"turn_status",turn_id:"persisted-turn",turn_state:"failed"}));
    expect(result.current.draftText).toBe("");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(count);
  });

  it("restores the original request from a stopped server refresh when the stream has not returned its terminal event",async()=>{
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("停止后继续编辑的原文");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"persisted-turn",turn_state:"running",draft_version:2}));
    api.getAssistantConversation.mockResolvedValue({...result.current.conversation,draft_text:"",draft_version:2,turns:[{...result.current.conversation!.turns[0],status:"stopped"}]});
    await act(async()=>{await result.current.stop();});
    expect(api.stopAssistantConversationTurn).toHaveBeenCalledWith(initial.id,"persisted-turn");
    expect(result.current.draftText).toBe("停止后继续编辑的原文");
    await waitFor(()=>expect(api.updateAssistantConversation).toHaveBeenLastCalledWith(initial.id,{draft_text:"停止后继续编辑的原文",expected_draft_version:2}));
    expect(result.current.conversation?.turns[0].status).toBe("stopped");
  });

  it("prefers a newer server draft during terminal refresh instead of restoring the old request",async()=>{
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("较旧发送要求");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"persisted-turn",turn_state:"running",draft_version:2}));
    api.getAssistantConversation.mockResolvedValue({...result.current.conversation,draft_text:"服务器新版草稿",draft_version:3,turns:[{...result.current.conversation!.turns[0],status:"failed"}]});
    await act(async()=>{await result.current.refresh();});
    expect(result.current.draftText).toBe("服务器新版草稿");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);
  });

  it("preserves restored local text when refresh returns before its draft CAS has finished",async()=>{
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("等待保存的恢复原文");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"persisted-turn",turn_state:"running",draft_version:2}));
    let resolveSave!:(value:AssistantConversation)=>void;
    api.updateAssistantConversation.mockImplementationOnce(()=>new Promise(resolve=>{resolveSave=resolve;}));
    act(()=>stream({type:"turn_status",turn_id:"persisted-turn",turn_state:"failed"}));
    await waitFor(()=>expect(api.updateAssistantConversation).toHaveBeenCalledTimes(2));
    const failed={...result.current.conversation!,draft_text:"",draft_version:2};
    api.getAssistantConversation.mockResolvedValue(failed);
    api.restoreUnpersistedAssistantTurnDraft.mockResolvedValue({status:"already_persisted",conversation:failed});
    await act(async()=>{await result.current.failUnpersistedTurn(initial.id,pending.localTurnId,"已持久失败");});
    await act(async()=>{await result.current.refresh();});
    expect(result.current.draftText).toBe("等待保存的恢复原文");
    await act(async()=>{await result.current.refresh();});
    expect(result.current.draftText).toBe("等待保存的恢复原文");
    await act(async()=>{resolveSave({...failed,draft_text:"等待保存的恢复原文",draft_version:3});});
    expect(result.current.draftText).toBe("等待保存的恢复原文");
    expect(result.current.conversation?.turns[0].status).toBe("failed");
  });

  it.each([false,true])("preserves draft and diagnostics after restoration CAS conflict (server read fails: %s)",async readFails=>{
    const initial={...conversation(),draft_text:"",turns:[]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({items:[initial]});
    const {result}=renderHook(()=>useAssistantConversation({scope_kind:"home",scope_id:"home"}));
    await waitFor(()=>expect(result.current.loading).toBe(false));
    let pending!:ReturnType<typeof result.current.beginTurn>;
    await act(async()=>{pending=result.current.beginTurn("不能覆盖新版的原文");await pending.draftCheckpoint;});
    const stream=result.current.bindTurnEvents(initial.id,pending.localTurnId);
    act(()=>stream({type:"turn_started",turn_id:"persisted-turn",turn_state:"running",draft_version:2}));
    api.updateAssistantConversation.mockRejectedValueOnce(new Error("草稿CAS冲突409"));
    if(readFails) api.getAssistantConversation.mockRejectedValueOnce(new Error("服务器回读不可达"));
    else api.getAssistantConversation.mockResolvedValue({...result.current.conversation,draft_text:"其他窗口较新的草稿",draft_version:3});
    act(()=>stream({type:"turn_status",turn_id:"persisted-turn",turn_state:"failed"}));
    if(readFails) {
      await waitFor(()=>expect(result.current.error).toContain("服务器回读不可达"));
      expect(result.current.draftText).toBe("不能覆盖新版的原文");
    } else await waitFor(()=>expect(result.current.draftText).toBe("其他窗口较新的草稿"));
    expect(result.current.error).toContain("409");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(2);
    expect(result.current.conversation?.turns[0]).toMatchObject({id:"persisted-turn",status:"failed"});
  });

  it("reconciles a recovered server turn instead of leaving an optimistic duplicate running", async () => {
    const saved = conversation();
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    api.listAssistantConversations.mockResolvedValue({ items: [saved] });
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(saved.id));
    let localTurnId = "";
    let stream!: (event: AssistantStreamEvent) => void;
    await act(async () => {
      const pending = result.current.beginTurn("检查一条正在处理的请求");
      localTurnId = pending.localTurnId;
      stream = result.current.bindTurnEvents(saved.id, localTurnId);
    });
    const persisted = { ...saved.turns[0], id: "persisted-running", sequence: 2,
      user_message: "检查一条正在处理的请求", status: "running" as const,
      assistant_text: "", events: [], result: null,
      created_at: new Date().toISOString(), updated_at: new Date().toISOString() };
    api.getAssistantConversation.mockResolvedValue({ ...saved, turns: [...saved.turns, persisted] });
    act(() => stream({ type: "turn_started", turn_id: "persisted-running", turn_state: "running" }));
    await act(async () => { await result.current.refresh(); });
    expect(result.current.conversation?.turns.at(-1)?.id).toBe("persisted-running");
    expect(result.current.conversation?.turns.filter((turn) => turn.id === localTurnId)).toHaveLength(0);
    act(() => stream({ type: "text_delta", delta: "服务端已开始" }));
    expect(result.current.conversation?.turns.at(-1)?.assistant_text).toBe("服务端已开始");
  });

  it("does not let a stale conversation refresh replace newer streamed text", async () => {
    const initial = { ...conversation(), turns: [] };
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.listAssistantConversations.mockResolvedValue({ items: [initial] });
    let resolveFetch!: (value: AssistantConversation) => void;
    api.getAssistantConversation.mockReturnValue(new Promise((resolve) => { resolveFetch = resolve; }));
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.loading).toBe(false));

    let stream!: (event: AssistantStreamEvent) => void;
    act(() => {
      const turn = result.current.beginTurn("新一轮");
      stream = result.current.bindTurnEvents(turn.conversationId, turn.localTurnId);
      stream({ type: "turn_started", turn_id: "turn-live", turn_state: "running" });
    });
    let refresh!: Promise<AssistantConversation | null>;
    act(() => { refresh = result.current.refresh(); });
    act(() => { stream({ type: "text_delta", delta: "新鲜回复" }); });
    resolveFetch({ ...initial, turns: [{ id: "turn-live", sequence: 1, user_message: "新一轮",
      assistant_text: "旧快照", status: "running", events: [], result: null,
      created_at: initial.created_at, updated_at: initial.updated_at }] });
    await act(async () => { await refresh; });
    expect(result.current.conversation?.turns.at(-1)?.assistant_text).toBe("新鲜回复");
  });

  it("preserves and persists a local draft created while the initial conversation is loading", async () => {
    const initial = { ...conversation(), turns: [], draft_text: "" };
    let resolveCurrent!: (value: AssistantConversation) => void;
    api.getCurrentAssistantConversation.mockReturnValue(new Promise((resolve) => { resolveCurrent = resolve; }));
    api.listAssistantConversations.mockResolvedValue({ items: [initial] });
    api.updateAssistantConversation.mockImplementation(async (_id: string, update: { draft_text?: string; expected_draft_version?: number }) => ({
      ...initial, draft_text: update.draft_text ?? "",
      draft_version: initial.draft_version + (update.draft_text === undefined ? 0 : 1),
    }));
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));

    act(() => result.current.setDraftText("提取当前镜头原声"));
    await act(async () => { resolveCurrent(initial); });
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.draftText).toBe("提取当前镜头原声");
    expect(api.updateAssistantConversation).toHaveBeenCalledWith(initial.id, {
      draft_text: "提取当前镜头原声", expected_draft_version: initial.draft_version,
    });
  });
});


describe("persistent workbench conversation and command completion", () => {
  it("offers a progress question only for an empty task conversation and fills the draft", () => {
    const onInput = vi.fn();
    const onSend = vi.fn();
    const home = { ...conversation(), turns: [] };
    const task = { ...conversation("task"), turns: [] };
    const props = { input: "", onInput, onSend, busy: false, configured: true, scopeLabel: "当前任务" };
    const panel = render(<AssistantConversationPanel {...props} state={state({ conversation: home })}/>);
    expect(screen.queryByRole("button", { name: "查看当前作品进度" })).not.toBeInTheDocument();

    panel.rerender(<AssistantConversationPanel {...props} state={state({ conversation: task, loading: true })}/>);
    expect(screen.queryByRole("button", { name: "查看当前作品进度" })).not.toBeInTheDocument();
    expect(onInput).not.toHaveBeenCalled();

    panel.rerender(<AssistantConversationPanel {...props} state={state({ conversation: task })}/>);
    fireEvent.click(screen.getByRole("button", { name: "查看当前作品进度" }));
    expect(onInput).toHaveBeenCalledWith("当前作品做到哪一步了？继续制作还缺什么？");
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveFocus();

    panel.rerender(<AssistantConversationPanel {...props} input="正在编辑我的问题" state={state({ conversation: task })}/>);
    expect(screen.queryByRole("button", { name: "查看当前作品进度" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("正在编辑我的问题");
  });

  it("offers a read-only question for a single verified material reference without sending", async () => {
    const saved = { ...conversation(), turns: [] };
    const selected = { kind: "material" as const, label: "原片 6–12 秒",
      selection: { scope: "segment" as const, asset_id: "source", segment_id: "segment", expected_updated_at: "2026-10-09T00:00:00Z" } };
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    api.listAssistantConversations.mockResolvedValue({ items: [saved] });
    api.referenceSaved.set(saved.id, { selected_reference: selected, reference_version: 2, status: "ready", reason: null });
    const onInput = vi.fn();
    const onSend = vi.fn();
    render(<AssistantConversationProvider><AssistantConversationPanel state={state({ conversation: saved })}
      input="" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="素材库"/></AssistantConversationProvider>);

    fireEvent.click(await screen.findByRole("button", { name: "核对这段素材" }));
    expect(onInput).toHaveBeenCalledWith("请核对这段素材已有的信息，说明还缺什么。");
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveFocus();
  });

  it("keeps the valid reference when recovering a draft with one expired item", async () => {
    const saved = conversation();
    const manual = { kind: "knowledge" as const, knowledge_item_id: "manual", version: "1", locator: "第3页", label: "固定版说明书" };
    const segment = { kind: "material" as const, label: "原片 6–12 秒",
      selection: { scope: "segment" as const, asset_id: "source", segment_id: "segment", expected_updated_at: "2026-10-09T00:00:00Z" } };
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    api.listAssistantConversations.mockResolvedValue({ items: [saved] });
    api.getAssistantConversationReference.mockResolvedValue({
      selected_reference: { kind: "selection", items: [segment, manual] },
      reference_version: 2, status: "unavailable", reason: "素材记录已经变化",
    });
    render(<AssistantConversationProvider><AssistantConversationPanel state={state()} input="使用说明书和片段制作短片"
      onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="工作区"/></AssistantConversationProvider>);

    expect(await screen.findByText(/逐项重新选择或移除/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "清除不可用引用" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看本轮 2 项引用" }));
    fireEvent.click(await screen.findByRole("button", { name: "取消素材引用：原片 6–12 秒" }));

    await waitFor(() => expect(api.saveAssistantConversationReference).toHaveBeenCalledWith(
      saved.id, { kind: "selection", items: [manual] }, 2,
    ));
    expect(screen.getByRole("button", { name: "查看资料：固定版说明书" })).toBeVisible();
    expect(screen.getByRole("textbox")).toHaveValue("使用说明书和片段制作短片");
  });

  it.each([false, true])("checks the saved references after a failed removal response (committed=%s)", async committed => {
    const saved = conversation();
    const manual = { kind: "knowledge" as const, knowledge_item_id: "manual", version: "1", locator: "第3页", label: "固定版说明书" };
    const selected = { kind: "selection" as const, items: [manual] };
    const draft = "使用说明书制作短片";
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    api.listAssistantConversations.mockResolvedValue({ items: [saved] });
    api.referenceSaved.set(saved.id, {
      selected_reference: selected, reference_version: 2, status: "ready", reason: null,
    });
    api.saveAssistantConversationReference.mockImplementationOnce(async () => {
      if (committed) {
        api.referenceSaved.set(saved.id, {
          selected_reference: null, reference_version: 3, status: "ready", reason: null,
        });
      }
      throw new Error("未收到保存结果");
    });
    render(<AssistantConversationProvider><AssistantConversationPanel state={state()} input={draft}
      onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="工作区"/></AssistantConversationProvider>);

    fireEvent.click(await screen.findByRole("button", { name: "移除引用：固定版说明书" }));
    fireEvent.click(await screen.findByRole("button", { name: "重新核对引用" }));

    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(api.getAssistantConversationReference).toHaveBeenCalledTimes(2);
    expect(api.saveAssistantConversationReference).toHaveBeenCalledExactlyOnceWith(saved.id, null, 2);
    const restored = screen.queryByRole("button", { name: "查看资料：固定版说明书" });
    if (committed) expect(restored).not.toBeInTheDocument();
    else expect(restored).toBeVisible();
    expect(screen.getByRole("textbox")).toHaveValue(draft);
  });

  it.each(["pending", "unavailable"] as const)("keeps four local commands available across button, Enter and menu with %s references", async referenceState => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({items:[conversation()]});
    api.getAssistantConversationReference.mockImplementation(() => referenceState === "pending" ? new Promise(() => {}) : Promise.resolve({
      selected_reference:{kind:"knowledge",knowledge_item_id:"missing",version:"1",label:"旧资料"},
      reference_version:1,status:"unavailable",reason:"固定知识版本当前不可读取",
    }));
    const next={...conversation(),draft_text:"恢复的草稿"};
    const createNew=vi.fn().mockResolvedValue(next),rename=vi.fn().mockResolvedValue(next),resume=vi.fn().mockResolvedValue(next);
    const onInput=vi.fn(),onSend=vi.fn();
    const current=state({createNew,rename,resume,conversations:[{...conversation(),title:"可恢复记录"}]});
    const panel=(input:string,configured=false)=><AssistantConversationProvider><AssistantConversationPanel state={current} input={input} onInput={onInput} onSend={onSend} busy={false} configured={configured} scopeLabel="工作区"/></AssistantConversationProvider>;
    const view=render(panel("/new"));
    await waitFor(() => expect(screen.getByRole("button", {name: "发送"})).toHaveAccessibleDescription(/Enter 执行本地会话操作/));
    await waitFor(()=>expect(api.getAssistantConversationReference).toHaveBeenCalled());
    if(referenceState === "unavailable") await screen.findByText("引用核验未通过。固定版本保持原值，请重新查看或取消引用后发送。");
    for(const activation of ["button","enter"] as const) {
      for(const command of ["/new","/name 改名","/resume conversation-one","/help"]) {
        onInput.mockClear();createNew.mockClear();rename.mockClear();resume.mockClear();
        view.rerender(panel(command));
        const send=screen.getByRole("button",{name:"发送"});
        expect(send).toBeEnabled();
        expect(send).toHaveAccessibleDescription("Enter 执行本地会话操作；无效命令不会发送给模型");
        if(activation === "button") fireEvent.click(send);
        else fireEvent.keyDown(screen.getByRole("textbox"),{key:"Enter"});
        await waitFor(()=>expect(onInput).toHaveBeenCalledWith(command === "/help" ? "/" : next.draft_text));
        if(command === "/new") expect(createNew).toHaveBeenCalledOnce();
        if(command.startsWith("/name")) expect(rename).toHaveBeenCalledWith("改名");
        if(command.startsWith("/resume")) expect(resume).toHaveBeenCalledWith("conversation-one");
      }
    }
    for(const [name,query] of [["新对话","/ne"],["命名对话","/na"],["恢复对话","/re"],["查看命令","/he"]]) {
      onInput.mockClear();createNew.mockClear();resume.mockClear();
      view.rerender(panel(query));
      const option=screen.getByRole("option",{name:new RegExp(name)});
      expect(option).toBeEnabled();fireEvent.click(option);
      if(name === "新对话") await waitFor(()=>expect(onInput).toHaveBeenCalledWith(next.draft_text));
      if(name === "命名对话") expect(onInput).toHaveBeenCalledWith("/name ");
      if(name === "查看命令") expect(onInput).toHaveBeenCalledWith("/");
      if(name === "恢复对话") {
        fireEvent.click(await screen.findByRole("button",{name:/可恢复记录/}));
        await waitFor(()=>expect(resume).toHaveBeenCalledWith("conversation-one"));
      }
    }
    expect(onSend).not.toHaveBeenCalled();
    view.rerender(panel("/compact"));
    expect(screen.getByRole("button",{name:"发送"})).toBeEnabled();
    fireEvent.click(screen.getByRole("button",{name:"发送"}));
    expect(screen.getByRole("textbox")).toHaveValue("/compact");
    expect(screen.getAllByRole("alert").at(-1)).toHaveTextContent("没有发送给模型");
    view.rerender(panel("普通消息",true));
    expect(screen.getByRole("button",{name:"发送"})).toBeDisabled();
    expect(screen.getByRole("button",{name:"发送"})).toHaveAccessibleDescription(referenceState === "pending" ? "正在保存或核验引用" : "引用当前不可用，请重新查看或取消引用");
    fireEvent.keyDown(screen.getByRole("textbox"),{key:"Enter"});
    expect(onSend).not.toHaveBeenCalled();
  });

  it("reopens the command menu when slash is entered again after starting a new conversation", async () => {
    const created = { ...conversation(), id: "conversation-new", draft_text: "" };
    const onInput = vi.fn();
    const onSend = vi.fn();
    const createNew = vi.fn().mockResolvedValue(created);
    const panel = (input: string, active = conversation()) => <AssistantConversationPanel
      state={state({ conversation: active, createNew })} input={input} onInput={onInput}
      onSend={onSend} busy={false} configured={false} scopeLabel="工作区" />;
    const view = render(panel("/"));
    fireEvent.click(await screen.findByRole("option", { name: /新对话/ }));
    await waitFor(() => expect(onInput).toHaveBeenCalledWith(""));
    view.rerender(panel("", created));
    view.rerender(panel("/", created));
    expect(screen.getByRole("option", { name: /新对话/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("option", { name: /命名对话/ })).toBeVisible();
    expect(createNew).toHaveBeenCalledOnce();
    expect(onSend).not.toHaveBeenCalled();
  });

  it("pins the same catalog skill from the button and the slash menu, and allows removal", async () => {
    const originalFetch = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn().mockImplementation((path, options) =>
      path === "/api/editing-resource-catalog?category=skills" ? Promise.resolve({
        ok: true, json: async () => ({ resources: [
          {name:"local-edit", status:"connected", entrypoints:["read_creation_skill"],
            runtime_requirements:{label:"局部改片", skill_version:"sha256:fa1234567890"}},
          {name:"ffmpeg-skill", status:"catalog_only", entrypoints:["read_creation_skill"],
            runtime_requirements:{skill_version:"v3", status_reason:"仅供参考：执行器未接入"}},
        ]}),
      }) : originalFetch(path, options)));
    try {
      api.getCurrentAssistantConversation.mockResolvedValue(conversation());
      api.listAssistantConversations.mockResolvedValue({items:[conversation()]});
      const onSend = vi.fn();
      const current = state({conversation:conversation()});
      const panel = (input: string) => <AssistantConversationProvider><AssistantConversationPanel state={current}
        input={input} onInput={vi.fn()} onSend={onSend} busy={false} configured scopeLabel="工作区"/></AssistantConversationProvider>;
      const reference = {kind:"selection", items:[{kind:"skill",skill_name:"local-edit",version:"sha256:fa1234567890",label:"局部改片"}]};
      const view = render(panel(""));
      const button = await screen.findByRole("button",{name:"添加制作技能"});
      fireEvent.click(button);
      expect(await screen.findByRole("option",{name:/ffmpeg-skill.*暂时无法引用此技能/})).toBeDisabled();
      fireEvent.click(await screen.findByRole("option",{name:/局部改片/}));
      await waitFor(()=>expect(api.saveAssistantConversationReference).toHaveBeenLastCalledWith(expect.any(String),reference,0));
      fireEvent.click(await screen.findByRole("button",{name:"移除引用：局部改片"}));
      await waitFor(()=>expect(api.saveAssistantConversationReference).toHaveBeenLastCalledWith(expect.any(String),null,1));
      view.rerender(panel("/local-edit"));
      const option = await screen.findByRole("option",{name:/局部改片/});
      expect(option).toHaveAttribute("aria-selected","true");
      fireEvent.keyDown(screen.getByRole("textbox"),{key:"Enter"});
      await waitFor(()=>expect(api.saveAssistantConversationReference).toHaveBeenLastCalledWith(expect.any(String),reference,2));
      expect(onSend).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each(["loading","missing","busy","running","ime"] as const)("preserves a local command draft and blocks all execution paths while %s", async condition => {
    const currentConversation=conversation();
    if(condition === "running") currentConversation.turns=[{...currentConversation.turns[0],id:"pending-turn",status:"running"}];
    const createNew=vi.fn(),onInput=vi.fn(),onSend=vi.fn();
    const panel = (loading: boolean) => <AssistantConversationPanel state={state({conversation:condition === "missing" ? null : currentConversation,loading,createNew})} input="/new" onInput={onInput} onSend={onSend} busy={condition === "busy"} configured={false} scopeLabel="工作区"/>;
    const view = render(panel(condition === "loading"));
    if (condition === "loading") {
      expect(screen.getByRole("status")).toHaveTextContent("正在切换对话…");
      expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
      expect(screen.queryByRole("option")).not.toBeInTheDocument();
      view.rerender(panel(false));
      await screen.findByRole("option",{name:/新对话/});
      expect(screen.getByRole("textbox")).toHaveValue("/new");
      expect(createNew).not.toHaveBeenCalled();
      expect(onInput).not.toHaveBeenCalled();
      expect(onSend).not.toHaveBeenCalled();
      return;
    }
    const input=screen.getByRole("textbox");
    await screen.findByRole("option",{name:/新对话/});
    if(condition === "ime") fireEvent.compositionStart(input);
    const option=screen.getByRole("option",{name:/新对话/});
    expect(option).toBeDisabled();expect(option).toHaveAttribute("aria-disabled","true");
    expect(screen.getByRole("button",{name:"发送"})).toBeDisabled();
    fireEvent.click(option);fireEvent.click(screen.getByRole("button",{name:"发送"}));
    fireEvent.keyDown(input,{key:"Enter"});
    fireEvent.submit(input.closest("form")!);
    expect(createNew).not.toHaveBeenCalled();expect(onInput).not.toHaveBeenCalled();expect(onSend).not.toHaveBeenCalled();
    expect(input).toHaveValue("/new");
    if(condition === "ime") {
      fireEvent.compositionEnd(input);
      expect(screen.getByRole("button",{name:"发送"})).toBeEnabled();
      expect(screen.getByRole("option",{name:/新对话/})).toBeEnabled();
    }
  });

  it("preserves a failed local command draft without forwarding it to the model",async()=>{
    const onInput=vi.fn(),onSend=vi.fn();
    render(<AssistantConversationPanel state={state({rename:vi.fn().mockRejectedValue(new Error("名称没有保存，请重试。"))})} input="/name 原草稿名称" onInput={onInput} onSend={onSend} busy={false} configured={false} scopeLabel="工作区"/>);
    await waitFor(() => expect(screen.getByRole("button", {name: "发送"})).toHaveAccessibleDescription(/Enter 执行本地会话操作/));
    fireEvent.click(screen.getByRole("button",{name:"发送"}));
    expect(await screen.findByRole("alert")).toHaveTextContent("名称没有保存，请重试。");
    expect(screen.getByRole("textbox")).toHaveValue("/name 原草稿名称");
    expect(onInput).not.toHaveBeenCalled();expect(onSend).not.toHaveBeenCalled();
  });

  it("keeps one active conversation and next draft when page consumers unmount", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({ items: [conversation()] });
    function Consumer({ kind }: { kind: "home" | "task" }) {
      const value = useAssistantConversation({ scope_kind: kind, scope_id: kind === "home" ? "home" : "different-task" });
      return <><span>{value.conversation?.id}</span><input aria-label="next draft" value={value.draftText} onChange={event => value.setDraftText(event.target.value)}/></>;
    }
    const view = render(<AssistantConversationProvider><Consumer key="home" kind="home"/></AssistantConversationProvider>);
    await screen.findByText("conversation-one");
    fireEvent.change(screen.getByLabelText("next draft"), { target: { value: "跨页保留" } });
    view.rerender(<AssistantConversationProvider><Consumer key="task" kind="task"/></AssistantConversationProvider>);
    expect(screen.getByLabelText("next draft")).toHaveValue("跨页保留");
    expect(screen.getByText("conversation-one")).toBeInTheDocument();
    expect(api.getCurrentAssistantConversation).toHaveBeenCalledTimes(1);
    expect(api.getCurrentAssistantConversation).toHaveBeenCalledWith({scope_kind:"home",scope_id:"home"});
  });

  it("keeps a fixed knowledge reference across consumers and clears it explicitly", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({items:[conversation()]});
    function Consumer() {
      const value = useAssistantConversation({scope_kind:"home",scope_id:"home"});
      return <AssistantConversationPanel state={value} input={value.draftText} onInput={value.setDraftText} onSend={vi.fn()} busy={false} configured scopeLabel="工作区"/>;
    }
    const view = render(<AssistantConversationProvider><Consumer key="knowledge"/></AssistantConversationProvider>);
    await screen.findByRole("textbox");
    act(() => referenceAssistantKnowledge({knowledge_item_id:"knowledge-real",version:"1",locator:"第1段",label:"第一版资料"}));
    expect(screen.getByText(/第一版资料/)).toBeVisible();
    view.rerender(<AssistantConversationProvider><Consumer key="profiles"/></AssistantConversationProvider>);
    expect(screen.getByText(/第一版资料/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", {name:/查看本轮 .* 项引用/}));
    fireEvent.click(await screen.findByRole("button",{name:/取消资料引用：/}));
    expect(screen.queryByText(/第一版资料/)).not.toBeInTheDocument();
    act(() => referenceAssistantKnowledge({knowledge_item_id:"knowledge-real",version:"1",label:"第一版资料"}));
    act(() => referenceAssistantMaterial({selection:{scope:"asset",asset_id:"asset-real",expected_updated_at:"2026-10-10T00:00:00Z"},label:"明确素材"}));
    fireEvent.click(screen.getByRole("button", {name:/查看本轮 .* 项引用/}));
    expect(await screen.findByRole("button", {name:/定位资料 · 第一版资料/})).toBeVisible();
    expect(await screen.findByRole("button", {name:/定位素材 · 明确素材/})).toBeVisible();
  });

  it("restores saved reference after full Provider remount and persists explicit cancel", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({items:[conversation()]});
    function Consumer() {
      const value = useAssistantConversation({scope_kind:"home",scope_id:"home"});
      return <AssistantConversationPanel state={value} input={value.draftText} onInput={value.setDraftText} onSend={vi.fn()} busy={false} configured scopeLabel="工作区"/>;
    }
    const first=render(<AssistantConversationProvider><Consumer/></AssistantConversationProvider>);
    await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalled());
    act(() => referenceAssistantKnowledge({knowledge_item_id:"knowledge-real",version:"1",label:"固定旧版"}));
    await waitFor(() => expect(api.referenceSaved.get("conversation-one")?.selected_reference).toEqual({kind:"selection",items:[{kind:"knowledge",knowledge_item_id:"knowledge-real",version:"1",label:"固定旧版"}]}));
    first.unmount();
    const second=render(<AssistantConversationProvider><Consumer/></AssistantConversationProvider>);
    expect(await screen.findByText(/固定旧版/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", {name:/查看本轮 .* 项引用/}));
    fireEvent.click(await screen.findByRole("button",{name:/取消资料引用：/}));
    await waitFor(() => expect(api.referenceSaved.get("conversation-one")?.selected_reference).toBeNull());
    second.unmount();
    render(<AssistantConversationProvider><Consumer/></AssistantConversationProvider>);
    await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalledTimes(3));
    expect(screen.queryByText(/固定旧版/)).not.toBeInTheDocument();
  });

  it("restores each conversation's own fixed reference when resuming after an explicit selection", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({items:[conversation()]});
    api.resumeAssistantConversation.mockImplementation(async (id:string) => ({...conversation(),id}));
    api.referenceSaved.set("conversation-two",{selected_reference:null,reference_version:0,status:"ready",reason:null});
    function Consumer() {
      const value=useAssistantConversation({scope_kind:"home",scope_id:"home"});
      return <><button onClick={()=>void value.resume("conversation-two")}>第二段</button><button onClick={()=>void value.resume("conversation-one")}>第一段</button>
        <AssistantConversationPanel state={value} input={value.draftText} onInput={value.setDraftText} onSend={vi.fn()} busy={false} configured scopeLabel="工作区"/></>;
    }
    render(<AssistantConversationProvider><Consumer/></AssistantConversationProvider>);
    await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalled());
    act(() => referenceAssistantKnowledge({knowledge_item_id:"knowledge-real",version:"1",label:"第一段固定资料"}));
    await waitFor(() => expect(JSON.stringify(api.referenceSaved.get("conversation-one")?.selected_reference)).toContain("第一段固定资料"));
    fireEvent.click(screen.getByRole("button",{name:"第二段"}));
    await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalledWith("conversation-two"));
    await waitFor(() => expect(screen.queryByText(/第一段固定资料 ·/)).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("button",{name:"第一段"}));
    expect(await screen.findByText(/第一段固定资料/)).toBeVisible();
  });

  it("does not revive an older selected reference when its save returns after cancel", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(conversation());
    api.listAssistantConversations.mockResolvedValue({items:[conversation()]});
    let resolveSave!:(value:import("@/lib/types").AssistantConversationReferenceState)=>void;
    api.saveAssistantConversationReference.mockImplementationOnce(() => new Promise(resolve => {resolveSave=resolve;}));
    function Consumer() {
      const value=useAssistantConversation({scope_kind:"home",scope_id:"home"});
      return <AssistantConversationPanel state={value} input={value.draftText} onInput={value.setDraftText} onSend={vi.fn()} busy={false} configured scopeLabel="工作区"/>;
    }
    render(<AssistantConversationProvider><Consumer/></AssistantConversationProvider>);
    await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalled());
    const selected={kind:"knowledge" as const,knowledge_item_id:"knowledge-real",version:"1",label:"不能复活"};
    act(() => referenceAssistantKnowledge(selected));
    await waitFor(() => expect(api.saveAssistantConversationReference).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", {name:/查看本轮 .* 项引用/}));
    fireEvent.click(await screen.findByRole("button",{name:/取消资料引用：/}));
    expect(screen.queryByText(/不能复活/)).not.toBeInTheDocument();
    await act(async () => resolveSave({selected_reference:selected,reference_version:1,status:"ready",reason:null}));
    await waitFor(() => expect(api.saveAssistantConversationReference).toHaveBeenLastCalledWith("conversation-one",null,1));
    expect(screen.queryByText(/不能复活/)).not.toBeInTheDocument();
  });

  it("completes name parameters with Tab and protects IME, no results and Esc", async () => {
    const onInput = vi.fn(); const onSend = vi.fn();
    const view = render(<AssistantConversationPanel state={state()} input="/na" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="工作区"/>);
    await screen.findByRole("option", { name: /命名对话/ });
    const input = screen.getByRole("textbox"); input.focus();
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, {key:"Enter", keyCode:229});
    expect(onInput).not.toHaveBeenCalled();
    fireEvent.compositionEnd(input); fireEvent.keyDown(input, {key:"Tab"});
    expect(onInput).toHaveBeenCalledWith("/name "); expect(document.activeElement).toBe(input);
    view.rerender(<AssistantConversationPanel state={state()} input="/not-supported" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="工作区"/>);
    expect(screen.getByText("没有匹配的已接通命令")).toBeInTheDocument();
    fireEvent.keyDown(input, {key:"Enter"}); expect(onSend).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("没有发送给模型");
    fireEvent.keyDown(input, {key:"Escape"}); expect(screen.queryByRole("listbox")).not.toBeInTheDocument(); expect(input).toHaveValue("/not-supported");
  });

  it("allows filtering while running but cannot execute a command", async () => {
    const createNew = vi.fn(); const running = conversation(); running.turns[0].status="running";
    render(<AssistantConversationPanel state={state({conversation:running,createNew})} input="/new" onInput={vi.fn()} onSend={vi.fn()} busy configured scopeLabel="工作区"/>);
    await screen.findByRole("option", {name:/新对话/}); fireEvent.keyDown(screen.getByRole("textbox"), {key:"Enter"});
    expect(createNew).not.toHaveBeenCalled(); expect(screen.getByRole("option", {name:/新对话/})).toHaveAttribute("aria-disabled","true");
  });
});


it("queries an accepted append by its original receipt after remount, without resending or touching the newer draft", async () => {
  const running = conversation("task");
  running.turns[0].status = "running";
  api.getCurrentAssistantConversation.mockResolvedValueOnce(running);
  api.listAssistantConversations.mockResolvedValue({items: [running]});
  api.enqueueAssistantInput.mockRejectedValueOnce(new TypeError("连接断开"));
  const first = renderHook(() => useAssistantConversation({scope_kind: "task", scope_id: "task-one"}));
  await waitFor(() => expect(first.result.current.loading).toBe(false));
  act(() => first.result.current.setDraftText("字幕缩短"));
  await act(async () => { await first.result.current.sendInput("字幕缩短", "steer", 2); });
  expect(first.result.current.inputRecovery).toBe("pending");
  const payload = api.enqueueAssistantInput.mock.calls[0][1];
  expect(payload).toMatchObject({target_turn_id: running.turns[0].id, expected_reference_version: 2});
  expect(Object.values(localStorage).join(" ")).not.toContain("字幕缩短");
  first.unmount();

  const reopened = { ...running, draft_text: "还有一条手写草稿", draft_version: payload.expected_draft_version + 2 };
  const receipt: AssistantInputReceipt = {
    type: "assistant_input", input_id: payload.client_request_id, target_turn_id: payload.target_turn_id,
    message: payload.message, mode: "steer", status: "accepted", reason: "waiting_agent",
    created_at: running.created_at, updated_at: running.updated_at,
  };
  const acknowledged = { ...reopened, turns: [{...reopened.turns[0], events: [...reopened.turns[0].events, receipt]}] };
  api.getCurrentAssistantConversation.mockResolvedValueOnce(reopened);
  api.getAssistantConversation.mockResolvedValueOnce(reopened).mockResolvedValueOnce(acknowledged);
  const send = vi.fn();
  function Harness() {
    const state = useAssistantConversation({scope_kind: "task", scope_id: "task-one"});
    return <AssistantConversationPanel state={state} input={state.draftText} onInput={state.setDraftText}
      onSend={send} busy={false} configured scopeLabel="当前作品"/>;
  }

  render(<Harness/>);
  const query = await screen.findByRole("button", {name: "查询上一条追加要求"});
  expect(screen.getByRole("textbox")).toHaveValue(reopened.draft_text);
  fireEvent.keyDown(screen.getByRole("textbox"), {key:"Enter"});
  fireEvent.click(query);
  expect(await screen.findByText("还没有查到上一条追加要求的结果。")).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name: "查询上一条追加要求"}));
  const queue = await screen.findByRole("list", { name: "待发消息" });
  expect(within(queue).getByRole("button", { name: "字幕缩短" })).toBeVisible();
  expect(within(screen.getByRole("log")).queryByText("字幕缩短")).toBeNull();
  expect(within(queue).getByRole("button", {name: "撤回第 1 条消息"})).toBeVisible();
  expect(screen.queryByRole("button", {name: "查询上一条追加要求"})).not.toBeInTheDocument();
  expect(screen.getByRole("textbox")).toHaveValue(reopened.draft_text);
  expect(api.getAssistantConversation.mock.calls).toEqual([[running.id], [running.id]]);
  expect(api.enqueueAssistantInput).toHaveBeenCalledTimes(1);
  expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);
  expect(send).not.toHaveBeenCalled();
});

it.each(["original receipt", "newer remote draft", "newer empty draft", "different receipt", "member changed"] as const)(
  "saves only a newer local draft after an append response is lost (%s)",
  async scenario => {
    storeLocalMemberToken("fixture-member-a");
    let saved = { ...conversation("task"), draft_version: 3 };
    saved.turns[0].status = "running";
    api.getCurrentAssistantConversation.mockResolvedValueOnce(saved);
    api.listAssistantConversations.mockResolvedValue({items: []});
    api.updateAssistantConversation.mockImplementation(async (_id, update) => {
      if (update.expected_draft_version !== saved.draft_version) {
        throw new CreationPlanApiError(409, "assistant_draft_conflict", "草稿已在其他位置更新");
      }
      saved = { ...saved, draft_version: saved.draft_version + 1, draft_text: update.draft_text };
      return saved;
    });
    api.enqueueAssistantInput.mockImplementationOnce(async (_id, input) => {
      const receipt: AssistantInputReceipt = {
        type: "assistant_input",
        input_id: scenario === "different receipt" ? "another-input" : input.client_request_id,
        target_turn_id: input.target_turn_id,
        message: input.message, mode: input.mode, status: "accepted", reason: "waiting_agent",
        created_at: saved.created_at, updated_at: saved.updated_at,
      };
      saved = {
        ...saved, draft_version: input.expected_draft_version + 1, draft_text: "",
        turns: [{...saved.turns[0], events: [...saved.turns[0].events, receipt]}],
      };
      throw new TypeError("追加已受理，连接在收到回执前断开");
    });

    const readConversation = vi.fn();
    let resolveRead: () => void = () => {};
    const canReturn = new Promise<void>(resolve => { resolveRead = resolve; });
    api.getAssistantConversation.mockImplementationOnce(async () => {
      readConversation();
      const snapshot = saved;
      await canReturn;
      return snapshot;
    });
    const scope = {scope_kind: "task", scope_id: "task-one"} as const;
    const first = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(first.result.current.loading).toBe(false));
    act(() => first.result.current.setDraftText("字幕缩短"));
    await act(async () => { await first.result.current.sendInput("字幕缩短", "steer", 2); });
    const original = api.enqueueAssistantInput.mock.calls[0][1];
    expect(original.expected_draft_version).toBe(4);
    expect(first.result.current.inputRecovery).toBe("pending");

    const newDraft = "这是一条未发送的新草稿。";
    if (scenario === "newer remote draft") saved = {...saved, draft_text: "另一个窗口的草稿"};
    if (scenario === "newer empty draft") saved = {...saved, draft_version: 6};
    act(() => first.result.current.setDraftText(newDraft));
    await waitFor(() => expect(readConversation).toHaveBeenCalledTimes(1));
    await act(async () => {
      if (scenario === "member changed") storeLocalMemberToken("fixture-member-b");
      resolveRead();
    });
    expect(first.result.current.draftText).toBe(newDraft);
    expect(Object.values(localStorage).join(" ")).not.toContain(newDraft);

    const attemptedVersions = () => api.updateAssistantConversation.mock.calls.map(([, update]) => update.expected_draft_version);
    if (scenario !== "original receipt") {
      expect(attemptedVersions()).toEqual([3, 4]);
      expect(saved.draft_text).toBe(scenario === "newer remote draft" ? "另一个窗口的草稿" : "");
      expect(api.enqueueAssistantInput).toHaveBeenCalledTimes(1);
      await act(async () => { first.unmount(); });
      return;
    }

    await waitFor(() => expect(saved.draft_text).toBe(newDraft));
    expect(attemptedVersions()).toEqual([3, 4, 5]);
    first.unmount();
    api.getCurrentAssistantConversation.mockResolvedValueOnce(saved);
    api.getAssistantConversation.mockResolvedValueOnce(saved);
    const second = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(second.result.current.loading).toBe(false));
    expect(second.result.current.draftText).toBe(newDraft);
    expect(second.result.current.inputRecovery).toBe("pending");
    await act(async () => { await second.result.current.queryPendingInput(); });
    expect(second.result.current.inputRecovery).toBeNull();
    expect(second.result.current.draftText).toBe(newDraft);
    expect(saved.turns[0].events.filter(event => event.type === "assistant_input")).toEqual([
      expect.objectContaining({input_id: original.client_request_id, target_turn_id: original.target_turn_id}),
    ]);
    expect(api.enqueueAssistantInput).toHaveBeenCalledTimes(1);
    expect(attemptedVersions()).toEqual([3, 4, 5]);
  },
);

it("reports a rejected 409 append as unsent and keeps the draft available to check its reference", async () => {
  const running = conversation();
  running.turns[0].status = "running";
  api.getCurrentAssistantConversation.mockResolvedValueOnce(running);
  api.listAssistantConversations.mockResolvedValue({items: [running]});
  api.enqueueAssistantInput.mockRejectedValueOnce(new CreationPlanApiError(409, null, "QZX internal conflict"));
  const send = vi.fn();
  function Harness() {
    const state = useAssistantConversation({scope_kind: "home", scope_id: "home"});
    return <AssistantConversationPanel state={state} input={state.draftText} onInput={state.setDraftText}
      onSend={send} busy={false} configured scopeLabel="首页"/>;
  }
  render(<AssistantConversationProvider><Harness/></AssistantConversationProvider>);
  const input = await screen.findByRole("textbox");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, {target: {value: "字幕缩短"}});
  const append = screen.getByRole("button", {name: "排队发送"});
  await waitFor(() => expect(append).toBeEnabled());
  fireEvent.click(append);
  expect(await screen.findByRole("alert")).toHaveTextContent("上一条追加要求没有发送，草稿已保留。请核对草稿和引用后再发送。");
  expect(document.body.innerHTML).not.toContain("QZX internal conflict");
  expect(screen.queryByRole("button", {name: "查询上一条追加要求"})).not.toBeInTheDocument();
  expect(input).toHaveValue("字幕缩短");
  const reads = api.getAssistantConversationReference.mock.calls.length;
  fireEvent.click(screen.getByRole("button", {name: "重新核对引用"}));
  await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalledTimes(reads + 1));
  expect(api.enqueueAssistantInput).toHaveBeenCalledTimes(1);
  expect(send).not.toHaveBeenCalled();
});

it("keeps an absent append pending on a terminal turn until the original draft version can no longer be submitted", async () => {
  const running = conversation("task");
  running.turns[0].status = "running";
  api.getCurrentAssistantConversation.mockResolvedValueOnce(running);
  api.listAssistantConversations.mockResolvedValue({items: [running]});
  api.enqueueAssistantInput.mockRejectedValueOnce(new TypeError("连接断开"));
  const hook = renderHook(() => useAssistantConversation({scope_kind: "task", scope_id: "task-one"}));
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  act(() => hook.result.current.setDraftText("字幕缩短"));
  await act(async () => { await hook.result.current.sendInput("字幕缩短", "steer", 2); });
  const original = api.enqueueAssistantInput.mock.calls[0][1];
  const terminal = {...running, draft_text: "字幕缩短", draft_version: original.expected_draft_version,
    turns: [{...running.turns[0], status: "completed" as const}]};
  api.getAssistantConversation
    .mockRejectedValueOnce(new CreationPlanApiError(404, null, "没有读到对话"))
    .mockResolvedValueOnce({...terminal, draft_version: terminal.draft_version + 1, turns: []})
    .mockResolvedValueOnce(terminal)
    .mockResolvedValueOnce({...terminal, draft_version: terminal.draft_version + 1, draft_text: "已经保存的较新草稿"});
  await act(async () => { await hook.result.current.queryPendingInput(); });
  expect(hook.result.current.inputRecovery).toBe("unavailable");
  for (let read = 0; read < 2; read++) {
    await act(async () => { await hook.result.current.queryPendingInput(); });
    expect(hook.result.current.inputRecovery).toBe("unconfirmed");
  }
  await act(async () => { await expect(hook.result.current.queryPendingInput()).resolves.toBe("not_submitted"); });
  expect(hook.result.current.inputRecovery).toBeNull();
  expect(hook.result.current.draftText).toBe("已经保存的较新草稿");
  expect(Object.values(localStorage).join(" ")).not.toContain(original.client_request_id);
  expect(api.enqueueAssistantInput).toHaveBeenCalledTimes(1);
  expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);
});

it("opens a new conversation only by request, retaining the draft and pending append in the original history", async () => {
  const original = {...conversation("task"), draft_text: "已经保存的新草稿"};
  const next = {...original, id: "another-conversation", title: "新对话", turns: [], draft_text: ""};
  const pendingKey = "ai-video-diary.assistant-pending-input.v1:" + JSON.stringify([original.workspace_id, original.scope_kind, original.scope_id, original.id]);
  const pending = JSON.stringify({requestId: "unverified-input", turnId: original.turns[0].id});
  localStorage.setItem(pendingKey, pending);
  api.getCurrentAssistantConversation.mockResolvedValueOnce(original);
  api.listAssistantConversations.mockResolvedValue({items: [original]});
  api.createAssistantConversation.mockResolvedValueOnce(next);
  api.resumeAssistantConversation.mockResolvedValueOnce(original);
  const send = vi.fn();
  function Harness() {
    const state = useAssistantConversation({scope_kind: "task", scope_id: "task-one"});
    return <AssistantConversationPanel state={state} input={state.draftText} onInput={state.setDraftText}
      onSend={send} busy={false} configured scopeLabel="当前作品"/>;
  }
  render(<Harness/>);
  const leave = await screen.findByRole("button", {name: "保留原草稿并另开对话"});
  expect(api.createAssistantConversation).not.toHaveBeenCalled();
  expect(screen.getByRole("textbox")).toHaveValue(original.draft_text);
  fireEvent.click(leave);
  await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(""));
  expect(screen.queryByRole("button", {name: "查询上一条追加要求"})).not.toBeInTheDocument();
  expect(localStorage.getItem(pendingKey)).toBe(pending);
  fireEvent.click(screen.getByRole("button", {name: /^历史对话：/}));
  const history = await screen.findByRole("dialog", {name: "历史对话"});
  fireEvent.click(within(history).getByRole("button", {name: new RegExp(original.title)}));
  expect(await screen.findByRole("button", {name: "查询上一条追加要求"})).toBeVisible();
  expect(screen.getByRole("textbox")).toHaveValue(original.draft_text);
  expect(api.createAssistantConversation).toHaveBeenCalledExactlyOnceWith({scope_kind: "task", scope_id: "task-one"});
  expect(api.updateAssistantConversation).not.toHaveBeenCalled();
  expect(api.enqueueAssistantInput).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
});

it("queues Enter with the saved empty reference version and keeps stop separate", async () => {
  const running = { ...conversation(), selected_reference: null, reference_version: 7 };
  running.turns[0].status = "running";
  let resolve!: () => void;
  const sendInput = vi.fn(() => new Promise<void>(done => { resolve = done; }));
  const onSend = vi.fn();
  render(<AssistantConversationPanel state={state({ conversation: running, sendInput })}
    input="字幕缩短" onInput={vi.fn()} onSend={onSend} configured busy scopeLabel="当前任务"/>);
  const draft = screen.getByRole("textbox", { name: "对话要求" });
  expect(screen.getByRole("button", { name: "排队发送" })).toBeEnabled();
  fireEvent.keyDown(draft, { key: "Enter", isComposing: true });
  fireEvent.keyDown(draft, { key: "Enter", shiftKey: true });
  expect(sendInput).not.toHaveBeenCalled();
  fireEvent.keyDown(draft, { key: "Enter" });
  await waitFor(() => expect(sendInput).toHaveBeenCalledWith("字幕缩短", "follow_up", 7));
  fireEvent.keyDown(draft, { key: "Enter" });
  expect(sendInput).toHaveBeenCalledTimes(1);
  expect(onSend).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "停止本轮" })).toBeEnabled();
  await act(async () => resolve());
});


it("composes explicit references, preserves other kinds on ordinary selection, and removes only one chip", async () => {
  const saved=conversation();
  api.getCurrentAssistantConversation.mockResolvedValue(saved);
  api.listAssistantConversations.mockResolvedValue({items:[saved]});
  function SelectionConsumer() { const shared=useAssistantConversation({scope_kind:"home",scope_id:"home"});
    return <AssistantConversationPanel state={shared} input="" onInput={vi.fn()} onSend={vi.fn()} configured busy={false} scopeLabel="当前工作区"/>; }
  render(<AssistantConversationProvider><SelectionConsumer/></AssistantConversationProvider>);
  await waitFor(()=>expect(api.getAssistantConversationReference).toHaveBeenCalled());
  act(()=>{
    referenceAssistantProfile({kind:"voice",profile_id:"v1",version:"1",label:"声音甲"});
    referenceAssistantMaterial({selection:{scope:"asset",asset_id:"a1",expected_updated_at:"now"},label:"素材甲"});
    referenceAssistantMaterial({selection:{scope:"asset",asset_id:"a2",expected_updated_at:"now"},label:"素材乙"},true);
    referenceAssistantProfile({kind:"person",profile_id:"p1",version:"1",label:"人物甲"},true);
  });
  await waitFor(()=>expect(api.referenceSaved.get(saved.id)?.selected_reference).toMatchObject({kind:"selection",items:expect.any(Array)}));
  const final=api.referenceSaved.get(saved.id)?.selected_reference;
  expect(final?.kind === "selection" && final.items).toHaveLength(4);
  fireEvent.click(screen.getByRole("button",{name:"查看本轮 4 项引用"}));
  await screen.findByRole("button",{name:"取消素材引用：素材甲"});
  const referenceList=within(screen.getByRole("heading",{name:"本轮引用 · 4"}).parentElement!.parentElement!);
  expect(referenceList.getByText("人物甲")).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"取消素材引用：素材甲"}));
  expect(screen.queryByText("素材甲")).not.toBeInTheDocument();
  expect(referenceList.getByText("声音甲")).toBeVisible();expect(referenceList.getByText("素材乙")).toBeVisible();
  act(()=>{
    referenceAssistantSelection([{kind:"shot",task_id:"t",object_id:"c1",version:"v",label:"镜头甲"}]);
    referenceAssistantSelection([{kind:"shot",task_id:"t",object_id:"c2",version:"v",label:"镜头乙"}],true);
    referenceAssistantSelection([{kind:"shot",task_id:"t",object_id:"c2",version:"v",label:"镜头乙"}],true);
  });
  await waitFor(()=>{
    const value=api.referenceSaved.get(saved.id)?.selected_reference;
    expect(value?.kind === "selection" && value.items).toHaveLength(5);
  });
  act(()=>referenceAssistantSelection([{kind:"shot",task_id:"t",object_id:"c3",version:"v",label:"镜头丙"}]));
  await waitFor(()=>{
    const value=api.referenceSaved.get(saved.id)?.selected_reference;
    expect(value?.kind === "selection" && value.items).toHaveLength(4);
  });
});

it("keeps a rejected queued message in its original turn without replacing a newer draft", () => {
  const saved = conversation();
  const message = "请保留这条未执行的要求";
  saved.turns[0].events.push({type:"assistant_input",input_id:"rejected-one",target_turn_id:saved.turns[0].id,
    message, mode:"follow_up",status:"rejected",reason:"llm_connection_unavailable",created_at:"",updated_at:""});
  const onSend = vi.fn();
  const onInput = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="下一份草稿" onInput={onInput}
    onSend={onSend} busy={false} configured scopeLabel="当前任务"/>);
  expect(screen.getByText(message)).toBeVisible();
  expect(screen.getByText("未执行")).toBeVisible();
  expect(screen.getByDisplayValue("下一份草稿")).toBeVisible();
  expect(screen.queryByText(/llm_connection_unavailable/)).toBeNull();
  expect(onSend).not.toHaveBeenCalled();
  expect(onInput).not.toHaveBeenCalled();
});

it("moves accepted input from the queue into the original turn exactly once when consumed", async () => {
  const saved = conversation();
  const receipt = { type: "assistant_input" as const, input_id: "input-one", target_turn_id: "turn-one", message: "保留第一条已完成要求的完整正文", mode: "steer" as const, status: "accepted" as const, reason: "waiting_agent", created_at: "2026-10-24T00:00:00Z", updated_at: "2026-10-24T00:00:00Z" };
  saved.turns[0].events.push(receipt);
  saved.turns.push({ ...saved.turns[0], id: "turn-two", sequence: 2, status: "running", user_message: "继续制作", events: [
    { ...receipt, status: "completed", updated_at: "2026-10-24T00:00:01Z" },
  ] });
  const pendingReceipt: AssistantInputReceipt = { ...receipt, input_id: "input-two", target_turn_id: "turn-two",
    message: "仍在等待的追加要求", mode: "follow_up" };
  saved.turns[1].events.push(pendingReceipt);
  const promoted = { ...pendingReceipt, delivery_mode: "steer" as const, updated_at: "2026-10-24T00:00:01Z" };
  const changeQueuedInput = vi.fn().mockResolvedValue(promoted);
  const onInput = vi.fn();
  const onSend = vi.fn();
  const panel = () => <AssistantConversationPanel state={state({ conversation: saved, changeQueuedInput })}
    input="下一条未发送草稿" onInput={onInput} onSend={onSend} busy={false} configured scopeLabel="当前任务"/>;
  const rendered = render(panel());
  const pending = rendered.container.querySelector<HTMLElement>('[data-turn-id="turn-two"]')!;
  const fold = screen.getByRole("button", { name: "已排队" });
  expect(fold).toBeVisible();
  expect(within(pending).queryByText("仍在等待的追加要求")).toBeNull();
  expect(pending).not.toHaveTextContent(receipt.message);
  expect(screen.queryByLabelText("追加要求处理方式")).not.toBeInTheDocument();
  fireEvent.click(fold);
  expect(screen.queryByRole("list", { name: "待发消息" })).not.toBeInTheDocument();
  fireEvent.click(fold);
  const queue = await screen.findByRole("list", { name: "待发消息" });
  fireEvent.click(within(queue).getByRole("button", { name: "立即发送" }));
  expect(changeQueuedInput).toHaveBeenCalledWith("input-two", "promote");
  await act(async () => {
    saved.turns[1].events.push(promoted);
    rendered.rerender(panel());
  });
  expect(within(queue).queryByRole("button", { name: "立即发送" })).not.toBeInTheDocument();
  expect(within(queue).getByText("等待接收")).toBeVisible();
  fireEvent.click(within(queue).getByRole("button", { name: "撤回第 1 条消息" }));
  expect(changeQueuedInput).toHaveBeenCalledWith("input-two", "withdraw");
  expect(onInput).not.toHaveBeenCalled();
  expect(onSend).not.toHaveBeenCalled();
  await act(async () => {
    saved.turns[1].events.push({ ...receipt, input_id: "input-two", target_turn_id: "turn-two",
      message: "仍在等待的追加要求", status: "consumed", updated_at: "2026-10-24T00:00:02Z" });
    rendered.rerender(panel());
  });
  expect(screen.queryByRole("button", { name: "已排队" })).toBeNull();
  expect(within(pending).getByText("仍在等待的追加要求")).toBeVisible();
  expect(screen.getAllByText("仍在等待的追加要求")).toHaveLength(1);
  const original = rendered.container.querySelector('[data-turn-id="turn-one"]')!;
  expect(original).toHaveTextContent(receipt.message);
  expect(original).not.toHaveTextContent("Agent 已处理此输入");
  expect(screen.getAllByText(receipt.message)).toHaveLength(1);
  expect(rendered.container.querySelector('[data-turn-id="turn-two"]')).not.toHaveTextContent(receipt.message);
  expect(screen.getByRole("textbox")).toHaveValue("下一条未发送草稿");
});


it("keeps different source paragraphs and video ranges individually reachable from one reference summary", async () => {
  const onRemove = vi.fn();
  render(<ReferenceChips onRemove={onRemove} items={[
    {kind:"knowledge",knowledge_item_id:"document",version:"2",locator:"第1段",label:"同一份资料"},
    {kind:"knowledge",knowledge_item_id:"document",version:"2",locator:"第2段",label:"同一份资料"},
    {kind:"material",selection:{scope:"segment",asset_id:"video",segment_id:"range-one"},label:"同一视频 · 00:00–00:03"},
    {kind:"material",selection:{scope:"segment",asset_id:"video",segment_id:"range-two"},label:"同一视频 · 00:04–00:07"},
  ]}/>);
  const firstSegment = screen.getByRole("button", {name:/查看素材：同一视频.*00:00–00:03.*本轮引用/});
  expect(firstSegment).toBeVisible();
  expect(firstSegment).toHaveTextContent(/^同一视频 · 00:00–00:03 · 引用$/);
  const summary = screen.getByRole("button", { name:"查看本轮 4 项引用" });
  expect(screen.queryByRole("button", { name:/取消资料引用/ })).not.toBeInTheDocument();
  summary.focus(); fireEvent.click(summary);
  const remove = await screen.findByRole("button", {name:"取消资料引用：同一份资料 · 第2段"});
  expect(screen.getByRole("button", {name:"取消资料引用：同一份资料 · 第1段"})).toBeVisible();
  expect(screen.getByRole("button", {name:"取消素材引用：同一视频 · 00:00–00:03"})).toBeVisible();
  expect(screen.getByRole("button", {name:"取消素材引用：同一视频 · 00:04–00:07"})).toBeVisible();
  fireEvent.click(remove);
  expect(onRemove).toHaveBeenCalledWith(expect.objectContaining({knowledge_item_id:"document",locator:"第2段",version:"2"}));
  fireEvent.keyDown(screen.getByRole("dialog"), { key:"Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  await waitFor(() => expect(summary).toHaveFocus());
});

function windowConversation(status:AssistantScriptWindowRequest['status']='unknown',inputId='window-input',requestId='00000000-0000-4000-8000-000000000001') {
  const saved=conversation('task');
  const receipt:AssistantScriptWindowRequest={kind:'script_window_request',operation:status==='confirmed'?'confirm':'patch',task_id:'task-one',script_id:'script-one',request_id:requestId,
    status,input_id:inputId,input_turn_id:'turn-one',...(['unknown','failed'].includes(status)?{submission_effect:'unknown'}:status==='saved'||status==='confirmed'?{updated_at:'2026-10-25T00:00:00Z',total_count:45}:{})};
  saved.turns=[{...saved.turns[0],events:[],assistant_text:'原窗口业务回执',result:{kind:'task_turn',continuation:{status:'confirmed'},response:{reply:'原窗口业务回执',provider:'local',model:'local',edit_preview:null,script_draft:null,execution_action:null,execution_status:null,topic_candidates:null,
    input_id:inputId,input_turn_id:'turn-one',script_window_request:receipt}}}];
  return saved;
}

it.each(['saved','confirmed','unknown','failed','rejected','not_submitted'] as const)('shows the structured chat window %s receipt without confusing saved drafts with adoption or blocking fresh messages',async(status)=>{
  const saved=windowConversation(status);saved.turns[0].status='failed';
  const refresh=vi.fn(async()=>saved),send=vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved,refresh})} input="全新聊天草稿" onInput={vi.fn()} onSend={send} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByRole('article')).not.toHaveTextContent(/00000000-0000-4000-8000-000000000001|script-one/);
  if(status==='saved') expect(screen.getByText(/文案窗口已保存，其他已存段保留；尚未完整核查并采用/)).toBeInTheDocument();
  if(status==='confirmed') expect(screen.getByText('完整采用 45 段。')).toBeInTheDocument();
  if(status==='rejected') expect(screen.getByText('这次文案修改已被拒绝，原稿已保留。')).toBeInTheDocument();
  if(status==='not_submitted') expect(screen.getByText('这次文案修改未提交，原稿已保留。')).toBeInTheDocument();
  if(status==='unknown'||status==='failed') {
    expect(assistantTurnHasUnknownRequest(saved.turns[0])).toBe(true);
    expect(assistantTurnNeedsResultRefresh(saved.turns[0])).toBe(true);
    expect(screen.queryByRole('button',{name:'继续编辑本条要求'})).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button',{name:'查询原操作结果'}));
    await waitFor(()=>expect(refresh).toHaveBeenCalledWith('turn-one'));
  }
  await waitFor(()=>expect(screen.getByRole('button',{name:'发送'})).toBeEnabled());
  expect(send).not.toHaveBeenCalled();
});

it('reconciles the original window UUID through GET, preserves a newer draft on 404, and still refreshes unrelated chat data',async()=>{
  const initial=windowConversation();
  api.getCurrentAssistantConversation.mockResolvedValue(initial);
  api.listAssistantConversations.mockResolvedValue({items:[initial]});
  api.getAssistantConversation.mockResolvedValue(initial);
  api.readWindow.mockResolvedValue({task_id:'task-one',script_id:'script-one',request_id:'00000000-0000-4000-8000-000000000001',operation:'patch',status:'unknown',submission_effect:'unknown',message:'仍未完成',submitted_input_available:true});
  const {result}=renderHook(()=>useAssistantConversation({scope_kind:'task',scope_id:'task-one'}));
  await waitFor(()=>expect(result.current.loading).toBe(false));
  act(()=>result.current.setDraftText('用户正在写的新草稿'));
  await act(async()=>{await result.current.refresh('turn-one');});
  expect(api.readWindow).toHaveBeenCalledWith('task-one','00000000-0000-4000-8000-000000000001',{operation:'patch',script_id:'script-one'});
  expect(result.current.draftText).toBe('用户正在写的新草稿');
  api.readWindow.mockRejectedValue(new CreationPlanApiError(404,null,'未找到原窗口请求'));
  api.getAssistantConversation.mockResolvedValue({...initial,title:'其他聊天数据已更新'});
  await act(async()=>{await result.current.refresh('turn-one');});
  expect(result.current.conversation?.title).toBe('其他聊天数据已更新');
  expect(result.current.draftText).toBe('用户正在写的新草稿');
  expect(Object.values(result.current.scriptWindowReadErrors)).toContain('尚未查到原窗口回执，不代表请求未提交；原 UUID 和当前草稿仍保留。');
  expect(assistantTurnHasUnknownRequest(result.current.conversation!.turns[0])).toBe(true);
  api.readWindow.mockResolvedValue({task_id:'task-one',script_id:'script-one',request_id:'00000000-0000-4000-8000-000000000001',status:'saved',updated_at:'2026-10-25T00:01:00Z',total_count:45,affected_section_ids:['section-45']});
  await act(async()=>{await result.current.refresh('turn-one');});
  expect(assistantTaskTurnResult(result.current.conversation!.turns[0])?.response?.script_window_request).toMatchObject({status:'saved',total_count:45,input_id:'window-input',request_id:'00000000-0000-4000-8000-000000000001'});
  expect(result.current.draftText).toBe('用户正在写的新草稿');
  expect(assistantTurnHasUnknownRequest(result.current.conversation!.turns[0])).toBe(false);
  expect(Object.values(result.current.scriptWindowReadErrors)).toHaveLength(0);
  expect(api.restoreUnpersistedAssistantTurnDraft).not.toHaveBeenCalled();
});

it('does not apply an old window receipt to a newer input and request in the same chat turn',async()=>{
  const old=windowConversation(),newer=windowConversation('unknown','new-input','00000000-0000-4000-8000-000000000002');
  api.getCurrentAssistantConversation.mockResolvedValue(old);
  api.listAssistantConversations.mockResolvedValue({items:[old]});
  api.getAssistantConversation.mockResolvedValueOnce(old).mockResolvedValue(newer);
  let finish!:(value:unknown)=>void;
  api.readWindow.mockReturnValueOnce(new Promise(resolve=>{finish=resolve;})).mockResolvedValue({task_id:'task-one',script_id:'script-one',request_id:'00000000-0000-4000-8000-000000000002',operation:'patch',status:'unknown',submission_effect:'unknown',message:'新请求尚未完成',submitted_input_available:true});
  const {result}=renderHook(()=>useAssistantConversation({scope_kind:'task',scope_id:'task-one'}));
  await waitFor(()=>expect(result.current.loading).toBe(false));
  let oldRead!:Promise<unknown>;
  act(()=>{oldRead=result.current.refresh('turn-one');});
  await waitFor(()=>expect(finish).toBeDefined());
  await act(async()=>{await result.current.refresh('turn-one');});
  await act(async()=>{finish({task_id:'task-one',script_id:'script-one',request_id:'00000000-0000-4000-8000-000000000001',status:'saved',updated_at:'2026-10-25T00:01:00Z',total_count:45,affected_section_ids:[]});await oldRead;});
  expect(assistantTaskTurnResult(result.current.conversation!.turns[0])?.response?.script_window_request).toMatchObject({request_id:'00000000-0000-4000-8000-000000000002',input_id:'new-input',status:'unknown'});
});

it('does not let a historical window from another input block the current input or fresh messages',()=>{
  const saved=windowConversation();
  assistantTaskTurnResult(saved.turns[0])!.response!.input_id='current-input';
  expect(assistantTurnHasUnknownRequest(saved.turns[0])).toBe(false);
  render(<AssistantConversationPanel state={state({conversation:saved})} input="另一条新消息" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByRole('alert')).toHaveTextContent('这次文案结果与当前作品或要求不符');
  expect(screen.getByRole('button',{name:'发送'})).toBeEnabled();
});

it('does not automatically restore the original unknown window instruction but still allows a new local chat turn',async()=>{
  const initial={...conversation('task'),turns:[]};
  api.getCurrentAssistantConversation.mockResolvedValue(initial);
  api.listAssistantConversations.mockResolvedValue({items:[initial]});
  const failed=windowConversation();failed.turns[0].status='failed';failed.turns[0].user_message='原窗口请求';
  api.getAssistantConversation.mockResolvedValue(failed);
  api.readWindow.mockResolvedValue({task_id:'task-one',script_id:'script-one',request_id:'00000000-0000-4000-8000-000000000001',operation:'patch',status:'unknown',submission_effect:'unknown',message:'原请求结果未知',submitted_input_available:true});
  const {result}=renderHook(()=>useAssistantConversation({scope_kind:'task',scope_id:'task-one'}));
  await waitFor(()=>expect(result.current.loading).toBe(false));
  let pending!:ReturnType<typeof result.current.beginTurn>;
  await act(async()=>{pending=result.current.beginTurn('原窗口请求');await pending.draftCheckpoint;});
  act(()=>{result.current.bindTurnEvents(initial.id,pending.localTurnId)({type:'turn_started',turn_id:'turn-one',turn_state:'running'});});
  api.updateAssistantConversation.mockClear();
  await act(async()=>{await result.current.refresh('turn-one');});
  expect(result.current.draftText).toBe('');
  expect(api.updateAssistantConversation).not.toHaveBeenCalledWith(initial.id,expect.objectContaining({draft_text:'原窗口请求'}));
  let next!:ReturnType<typeof result.current.beginTurn>;
  await act(async()=>{next=result.current.beginTurn('完全不同的新要求');await next.draftCheckpoint;});
  expect(result.current.conversation?.turns.at(-1)?.user_message).toBe('完全不同的新要求');
});

it('does not query or lock the current task for an unrelated task window receipt',async()=>{
  const saved=windowConversation();
  assistantTaskTurnResult(saved.turns[0])!.response!.script_window_request!.task_id='another-task';
  expect(assistantTurnHasUnknownRequest(saved.turns[0],'task-one')).toBe(false);
  api.getCurrentAssistantConversation.mockResolvedValue(saved);
  api.listAssistantConversations.mockResolvedValue({items:[saved]});
  api.getAssistantConversation.mockResolvedValue(saved);
  const {result}=renderHook(()=>useAssistantConversation({scope_kind:'task',scope_id:'task-one'}));
  await waitFor(()=>expect(result.current.loading).toBe(false));
  await act(async()=>{await result.current.refresh('turn-one');});
  expect(api.readWindow).not.toHaveBeenCalled();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="当前作品的新要求" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByRole('alert')).toHaveTextContent('这次文案结果与当前作品或要求不符');
  await waitFor(()=>expect(screen.getByRole('button',{name:'发送'})).toBeEnabled());
});

it('shows a failed original window GET diagnostic without treating unknown submission as safely rejected',async()=>{
  const saved=windowConversation();
  api.getCurrentAssistantConversation.mockResolvedValue(saved);
  api.listAssistantConversations.mockResolvedValue({items:[saved]});
  api.getAssistantConversation.mockResolvedValue(saved);
  api.readWindow.mockResolvedValue({task_id:'task-one',script_id:'script-one',request_id:'00000000-0000-4000-8000-000000000001',operation:'patch',status:'failed',submission_effect:'unknown',message:'原请求失败但无最终回执',submitted_input_available:true,error_detail:{reason:'原段事实核查未通过',impact:'未确认本次保存效果',repair_action:'先核对原窗口请求'}});
  const {result}=renderHook(()=>useAssistantConversation({scope_kind:'task',scope_id:'task-one'}));
  await waitFor(()=>expect(result.current.loading).toBe(false));
  await act(async()=>{await result.current.refresh('turn-one');});
  render(<AssistantConversationPanel state={result.current} input="当前新草稿" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.queryByText('原段事实核查未通过')).not.toBeInTheDocument();
  expect(screen.getByText('暂时无法确认这次文案修改是否保存。请先查询原请求。')).toBeVisible();
  expect(assistantTurnHasUnknownRequest(result.current.conversation!.turns[0])).toBe(true);
  await waitFor(()=>expect(screen.getByRole('button',{name:'发送'})).toBeEnabled());
});

it('does not bind an origin-less historical window receipt to a known current input',async()=>{
  const saved=windowConversation();
  assistantTaskTurnResult(saved.turns[0])!.response!.script_window_request!.input_id=null;
  expect(assistantTurnHasUnknownRequest(saved.turns[0],'task-one')).toBe(false);
  api.getCurrentAssistantConversation.mockResolvedValue(saved);
  api.listAssistantConversations.mockResolvedValue({items:[saved]});
  api.getAssistantConversation.mockResolvedValue(saved);
  const {result}=renderHook(()=>useAssistantConversation({scope_kind:'task',scope_id:'task-one'}));
  await waitFor(()=>expect(result.current.loading).toBe(false));
  await act(async()=>{await result.current.refresh('turn-one');});
  expect(api.readWindow).not.toHaveBeenCalled();
});


function observeSizes() {
  const callbacks = new Map<Element, {callback: ResizeObserverCallback; observer: ResizeObserver}>();
  const original = Object.getOwnPropertyDescriptor(globalThis, "ResizeObserver")!;
  class Observer implements ResizeObserver {
    constructor(private callback: ResizeObserverCallback) {}
    observe(target: Element) { callbacks.set(target, {callback: this.callback, observer: this}); }
    unobserve(target: Element) { callbacks.delete(target); }
    disconnect() { for (const [target, entry] of callbacks) if (entry.observer === this) callbacks.delete(target); }
  }
  Object.defineProperty(globalThis, "ResizeObserver", {configurable: true, value: Observer});
  return { resize: (target: Element) => { const entry = callbacks.get(target); entry?.callback([], entry.observer); }, restore: () => { Object.defineProperty(globalThis, "ResizeObserver", original); } };
}

describe("conversation panel width changes", () => {
  it("remeasures the existing draft on width changes without resetting its content", () => {
    const sizes = observeSizes();
    try {
      const onInput = vi.fn();
      render(<AssistantConversationPanel state={state()} input="保留长草稿，缩窄后继续编辑" onInput={onInput}
        onSend={vi.fn()} busy={false} configured scopeLabel="当前任务"/>);
      const textarea = screen.getByRole<HTMLTextAreaElement>("textbox");
      let width = 320, height = 56;
      vi.spyOn(textarea, "getBoundingClientRect").mockImplementation(() => new DOMRect(0, 0, width, height));
      Object.defineProperty(textarea, "scrollHeight", {configurable: true, get: () => height});
      act(() => sizes.resize(textarea));
      expect(textarea.style.height).toBe("56px");
      width = 260; height = 98;
      act(() => sizes.resize(textarea));
      expect(textarea.style.height).toBe("98px");
      height = 140;
      act(() => sizes.resize(textarea));
      expect(textarea.style.height).toBe("98px");
      width = 360; height = 56;
      act(() => sizes.resize(textarea));
      expect(textarea.style.height).toBe("56px");
      expect(textarea).toHaveValue("保留长草稿，缩窄后继续编辑");
      expect(onInput).not.toHaveBeenCalled();
    } finally { cleanup(); sizes.restore(); }
  });

  it("only offers message expansion after actual overflow and preserves the full message", () => {
    const sizes = observeSizes();
    vi.useFakeTimers({toFake: ["requestAnimationFrame", "cancelAnimationFrame"]});
    try {
      const onOpenChange = vi.fn();
      const text = "完整要求：保留原声，加入两个素材，最后核对所有镜头。";
      const {container} = render(<ConversationMessage className="assistant-user-message" onOpenChange={onOpenChange}>{text}</ConversationMessage>);
      const content = container.querySelector<HTMLElement>(".assistant-message-content")!;
      let height = 42;
      Object.defineProperty(content, "scrollHeight", {configurable: true, get: () => height});
      const resize = () => act(() => {
        sizes.resize(content);
        vi.advanceTimersToNextFrame();
      });
      resize();
      expect(screen.queryByRole("button", {name: "展开全文"})).not.toBeInTheDocument();
      height = 105;
      resize();
      fireEvent.click(screen.getByRole("button", {name: "展开全文"}));
      expect(content).toHaveAttribute("data-expanded");
      expect(content).toHaveTextContent(text);
      expect(onOpenChange).toHaveBeenLastCalledWith(true);
      fireEvent.click(screen.getByRole("button", {name: "收起"}));
      expect(content).not.toHaveAttribute("data-expanded");
      expect(content).toHaveTextContent(text);
      expect(onOpenChange).toHaveBeenLastCalledWith(false);
      height = 42;
      resize();
      expect(screen.queryByRole("button", {name: "展开全文"})).not.toBeInTheDocument();
    } finally { cleanup(); sizes.restore(); vi.useRealTimers(); }
  });

  it("keeps streamed assistant prose fully visible across updates and resizes", () => {
    const {container, rerender} = render(<ConversationMessage className="assistant-markdown">
      <p>正在处理字幕</p>
    </ConversationMessage>);
    const content = container.querySelector<HTMLElement>(".assistant-message-content")!;
    Object.defineProperty(content, "scrollHeight", {configurable: true, value: 250});
    rerender(<ConversationMessage className="assistant-markdown"><p>字幕已修改并已保存，可以撤销。</p></ConversationMessage>);
    expect(content).toHaveTextContent("字幕已修改并已保存，可以撤销。");
    expect(content).not.toHaveAttribute("data-collapsed");
    expect(screen.queryByRole("button", {name: "展开全文"})).not.toBeInTheDocument();
  });
});

it.each(["text", "position"] as const)("shows one concrete saved subtitle %s reply only when it matches the applied edit", kind => {
  const saved = conversation("task");
  const turn = saved.turns[0];
  const summary = kind === "text" ? "字幕已保存，可以撤销。成片尚未更新。" : "字幕已移到画面底部，可以撤销。成片尚未更新。";
  turn.assistant_text = summary;
  turn.status = "completed";
  const operation = { id: "subtitle-1", task_id: "task-one", workspace_id: saved.workspace_id, status: "applied",
    base_version_id: "before", result_version_id: "after",
    ...(kind === "text" ? { operation_type: "UpdateSubtitleCue", payload: { cue_id: "cue", text: "新的一句" } }
      : { operation_type: "ConfigureSubtitleTrack", payload: { base_version_id: "before", style: { position: "bottom" } } }) };
  const completion = { task_id: operation.task_id, request_id: "request-1",
    operation_id: operation.id, base_version_id: "before", result_version_id: "after", summary,
    ...(kind === "text" ? { scope: "single_subtitle_text_edit", target_id: "cue", text_after: "新的一句" }
      : { scope: "subtitle_position", position: "bottom" }) };
  turn.result = { kind: "task_turn", timeline_action: "apply", completed_local_edit: completion,
    response: { provider: "local", model: "本地编辑", timeline_action: "apply", edit_request: { task_id: "task-one", request_id: completion.request_id,
      phase: "apply", status: "recorded", result: { operation } } } };
  const open = vi.fn();
  const panel = () => <AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel());
  expect(screen.getAllByText(summary)).toHaveLength(1);
  expect(screen.queryByText("本地编辑")).not.toBeInTheDocument();
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  expect(screen.queryByText("修改已保存到草稿，可撤销。")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: kind === "text" ? "定位修改的字幕" : "查看当前剪辑"}));
  expect(open).toHaveBeenCalledExactlyOnceWith("montage", turn);
  completion.result_version_id = "unrelated";
  view.rerender(panel());
  expect(screen.getByText("修改已保存到草稿，可撤销。")).toBeVisible();
});

it.each([
  [{font_size: 64}, {font_size: 64}, true],
  [{primary_color: "#FFD54F"}, {primary_color: "#FFD54F"}, true],
  [{font_size: 64}, {font_size: 65}, false],
  [{font_size: 64}, {font_size: 64, stroke_width: 2}, false],
] as const)("deduplicates a subtitle style reply only for the matching single applied field (%j, %j)", (style, savedStyle, matches) => {
  const saved = conversation("task");
  const turn = saved.turns[0];
  const summary = "字幕样式已保存，可以撤销。成片尚未更新。";
  turn.assistant_text = summary;
  turn.status = "completed";
  const operation = { id: "subtitle-style-1", task_id: "task-one", workspace_id: saved.workspace_id, status: "applied",
    operation_type: "ConfigureSubtitleTrack", base_version_id: "before", result_version_id: "after",
    payload: { base_version_id: "before", style: savedStyle } };
  turn.result = { kind: "task_turn", timeline_action: "apply",
    completed_local_edit: { scope: "subtitle_style", task_id: "task-one", request_id: "request-1",
      operation_id: operation.id, base_version_id: "before", result_version_id: "after", summary, style },
    response: { provider: "local", model: "本地编辑", timeline_action: "apply", edit_request: { task_id: "task-one", request_id: "request-1",
      phase: "apply", status: "recorded", result: { operation } } } };
  const open = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getAllByText(summary)).toHaveLength(1);
  const generic = screen.queryByText("修改已保存到草稿，可撤销。");
  if (matches) expect(generic).not.toBeInTheDocument();
  else expect(generic).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name: "查看当前剪辑"}));
  expect(open).toHaveBeenCalledExactlyOnceWith("montage", turn);
});

it.each([
  {label: "canvas", action: {operation_type: "ChangeCanvas", aspect_ratio: "16:9"}, payload: {aspect_ratio: "16:9", fit_mode: null}},
  {label: "subtitle display", action: {operation_type: "ConfigureSubtitleTrack", subtitle_display: "none"}},
  {label: "unlocked clip", action: {operation_type: "SetClipLock", clip_id: "clip-1", locked: false}, target: "定位修改的镜头"},
  {label: "confirmed clip", action: {operation_type: "ConfirmClip", clip_id: "clip-1"}},
  {label: "crop", action: {operation_type: "ChangeCrop", clip_id: "clip-1", fit_mode: "fill", crop_x: 0, crop_y: 0.5}, target: "定位修改的镜头"},
  {label: "reorder", action: {operation_type: "ReorderClip", clip_id: "clip-1", position: 1}},
  {label: "different crop parameter", action: {operation_type: "ChangeCrop", clip_id: "clip-1", fit_mode: "fill", crop_x: 0},
    payload: {clip_id: "clip-1", fit_mode: "fill", crop_x: 0.5}, target: "定位修改的镜头", mismatch: true},
  {label: "missing operation parameter", action: {operation_type: "ChangeCanvas"}, payload: {aspect_ratio: "16:9"}, mismatch: true},
  {label: "different operation type", action: {operation_type: "SetClipLock", clip_id: "clip-1", locked: true},
    savedType: "ConfirmClip", mismatch: true},
  {label: "different request", action: {operation_type: "ConfirmClip", clip_id: "clip-1"}, requestId: "another-request", mismatch: true},
  {label: "non-local result", action: {operation_type: "ConfirmClip", clip_id: "clip-1"}, provider: "deepseek", mismatch: true},
])("keeps the result location and verifies the saved local edit for $label", ({action, payload, savedType, target, requestId, provider, mismatch}) => {
  const saved = conversation("task");
  const turn = saved.turns[0];
  const summary = "这项修改已保存，可以撤销。成片尚未更新。";
  turn.assistant_text = summary;
  turn.status = "completed";
  const {operation_type: operationType, ...parameters} = action;
  const operation = {id: "exact-1", task_id: "task-one", workspace_id: saved.workspace_id, status: "applied",
    operation_type: savedType ?? operationType, base_version_id: "before", result_version_id: "after",
    payload: {base_version_id: "before", ...(payload ?? parameters)}};
  turn.result = {kind: "task_turn", timeline_action: "apply",
    completed_local_edit: {scope: "exact_edit", task_id: "task-one", request_id: requestId ?? "request-1",
      operation_id: operation.id, base_version_id: "before", result_version_id: "after", summary, action},
    response: {provider: provider ?? "local", timeline_action: "apply", edit_request: {task_id: "task-one", request_id: "request-1",
      phase: "apply", status: "recorded", result: {operation}}}};
  const open = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getAllByText(summary)).toHaveLength(1);
  const generic = screen.queryByText("修改已保存到草稿，可撤销。");
  if (mismatch) expect(generic).toBeVisible();
  else expect(generic).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: target ?? "查看当前剪辑"}));
  expect(open).toHaveBeenCalledExactlyOnceWith("montage", turn);
});

it.each([
  {label: "gain", values: {gain_db: -3}},
  {label: "unmute", values: {muted: false}},
  {label: "lock", values: {locked: true}},
  {label: "different saved edit value", values: {muted: false}, savedValues: {muted: true}, mismatch: true},
  {label: "different saved edit target", values: {gain_db: -3}, savedTarget: "another-track", mismatch: true},
  {label: "different resulting track value", values: {gain_db: -3}, tracks: [{id: "music", gain_db: 0}], mismatch: true},
  {label: "duplicate target tracks", values: {locked: true}, tracks: [{id: "music", locked: true}, {id: "music", locked: true}], mismatch: true},
  {label: "multiple values", values: {muted: false, locked: true}, mismatch: true},
])("deduplicates a local audio track reply only when the saved edit and actual track agree for $label", ({values, savedValues, savedTarget, tracks, mismatch}) => {
  const saved = conversation("task");
  const turn = saved.turns[0];
  const summary = "音轨设置已保存，可以撤销。成片尚未更新。";
  turn.assistant_text = summary;
  turn.status = "completed";
  const audioEdit = {action: "track", target_id: "music", values};
  const operation = {id: "audio-edit-1", task_id: "task-one", workspace_id: saved.workspace_id, status: "applied",
    operation_type: "EditAudioTimeline", base_version_id: "before", result_version_id: "after",
    payload: {base_version_id: "before",
      edit: {...audioEdit, base_version_id: "before", target_id: savedTarget ?? audioEdit.target_id, values: savedValues ?? values},
      audio_timeline: {format_version: 1, tracks: tracks ?? [{id: "music", ...values}]}}};
  turn.result = {kind: "task_turn", timeline_action: "apply",
    completed_local_edit: {scope: "exact_edit", task_id: "task-one", request_id: "request-1", operation_id: operation.id,
      base_version_id: "before", result_version_id: "after", summary, action: {operation_type: "EditAudioTimeline", audio_edit: audioEdit}},
    response: {provider: "local", timeline_action: "apply", edit_request: {task_id: "task-one", request_id: "request-1",
      phase: "apply", status: "recorded", result: {operation}}}};
  const open = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getAllByText(summary)).toHaveLength(1);
  const generic = screen.queryByText("修改已保存到草稿，可撤销。");
  if (mismatch) expect(generic).toBeVisible();
  else expect(generic).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "查看当前剪辑"}));
  expect(open).toHaveBeenCalledExactlyOnceWith("montage", turn);
});

it("keeps the concrete saved gain reply and folds supplementary admission facts", () => {
  const saved = conversation("task");
  const turn = saved.turns[0];
  const summary = "这段配音已从 0 dB 调整为 -3 dB。已保存，可撤销。";
  turn.assistant_text = summary;
  turn.status = "completed";
  const operation = { id: "edit-1", task_id: "task-one", workspace_id: saved.workspace_id, status: "applied",
    operation_type: "EditAudioTimeline", base_version_id: "before", result_version_id: "after",
    payload: { edit: { action: "update", target_id: "voice-clip" } } };
  const applied = { operation, narration: { task: { id: "task-one" }, audio_reference: "existing-narration" },
    execution_readiness: { status: "authorization_ready" } };
  turn.result = { kind: "task_turn", timeline_action: "apply",
    completed_local_edit: { scope: "single_narration_gain_edit", task_id: "task-one", request_id: "request-1",
      operation_id: operation.id, base_version_id: "before", result_version_id: "after", target_id: "voice-clip",
      gain_before_db: 0, gain_after_db: -3, summary },
    response: { timeline_action: "apply", edit_request: { task_id: "task-one", request_id: "request-1",
      phase: "apply", status: "recorded", result: applied } } };
  const open = vi.fn();
  const panel = () => <AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel());
  expect(screen.getAllByText(summary)).toHaveLength(1);
  expect(screen.queryByText("修改已保存到草稿，可撤销。")).not.toBeInTheDocument();
  expect(screen.queryByText(/保存时已确认制作权限/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "查看当前剪辑" }));
  expect(open).toHaveBeenCalledExactlyOnceWith("montage", turn);

  applied.execution_readiness = { status: "not_ready" };
  view.rerender(panel());
  expect(screen.getByText(/保存时未能确认制作权限。继续制作前，请核对作品权限。/)).toBeVisible();
  expect(screen.queryByText("修改已保存到草稿，可撤销。")).not.toBeInTheDocument();
});

type OpenFilmReplayEvent = { t: number } & (
  | { type: "user_message"; text: string }
  | { type: "session_title"; title: string }
  | { type: "agent_start" | "agent_end" }
  | { type: "assistant_text"; text: string; streamMs: number }
  | { type: "tool_start"; id: string; kind: string; title: string }
  | { type: "tool_end"; id: string; status: string }
);

it("replays the OpenFilm reference at C0–C8 and C6b with the production reading component", () => {
  const fixture = conversationReplay as {
    model: {name: string};
    events: OpenFilmReplayEvent[];
    checkpoints: {
      id: string; at_ms: number;
      expect: { statusLine: string | null; groupExpanded?: boolean | "unspecified" };
    }[];
  };
  const zero = Date.parse("2026-11-20T08:00:00Z");
  const at = (ms: number) => new Date(zero + ms).toISOString();
  const user = fixture.events.find(event => event.type === "user_message")!;
  const title = fixture.events.find(event => event.type === "session_title")!;
  const labels = [
    "读取当前作品", "检查素材", "检查素材", "检查素材", "检查素材", "读取文件", "检查素材",
    "检查素材", "检查素材", "检查素材", "检查素材", "检查素材", "查找配乐", "查找音效",
  ];
  const number = (id: string) => Number(id.slice(1));
  const label = (id: string) => labels[number(id) - 1];
  const reading = {current: new Map<string, Map<string, boolean>>()};
  const saved = conversation();
  saved.title = title.title;
  const original = { ...saved.turns[0], user_message: user.text, assistant_text: "", created_at: at(0),
    result: {model: fixture.model.name} };
  const completedSteps = new Map([["C2", 1], ["C3", 4], ["C4", 5], ["C5", 7], ["C6", 8], ["C6b", 12], ["C7", 12], ["C8", 14]]);
  const activeSteps = new Map([["C3", "正在检查素材"], ["C5", "正在检查素材"], ["C7", "正在查找音效 · 另 1 项"]]);
  const panel = () => <AssistantConversationPanel state={state({conversation:saved, historyExpandedDetails:reading})}
    input="" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>;
  vi.useFakeTimers();
  try {
    let view: ReturnType<typeof render> | undefined;
    let previous = 0;
    vi.setSystemTime(zero);
    for (const checkpoint of fixture.checkpoints) {
      const now = checkpoint.at_ms;
      act(() => vi.advanceTimersByTime(now - previous));
      previous = now;
      const events: AssistantConversation["turns"][number]["events"] = [];
      const notes: string[] = [];
      let done = false;
      for (const event of fixture.events) {
        if (event.t > now) break;
        if (event.type === "assistant_text") {
          const fraction = Math.min(1, (now - event.t) / event.streamMs);
          const delta = event.text.slice(0, Math.ceil(event.text.length * fraction));
          notes.push(delta);
          events.push({type:"text_delta", delta, at:at(Math.min(now, event.t + event.streamMs))});
        } else if (event.type === "tool_start") {
          events.push({type:"tool_start", tool_id:number(event.id), label:label(event.id), at:at(event.t),
            ...(event.kind === "read_file" ? {display_target:"/Users/<user>/MEMORY.md"} : {})});
        } else if (event.type === "tool_end") {
          events.push({type:"tool_end", tool_id:number(event.id), label:label(event.id), ok:event.status === "done",
            summary:`已核对第 ${number(event.id)} 项。`, at:at(event.t)});
        } else if (event.type === "agent_start" || event.type === "agent_end") {
          events.push({type:event.type, at:at(event.t)});
          done = event.type === "agent_end";
        }
      }
      saved.turns = [{...original, events, updated_at:at(now), status:done ? "completed" : "running", assistant_text:notes.join("")}];
      if (view) view.rerender(panel()); else view = render(panel());
      const turn = view.container.querySelector<HTMLElement>("[data-turn-id=turn-one]")!;
      const statuses = within(turn).queryAllByRole("status");
      if (done) expect(statuses, checkpoint.id).toHaveLength(0);
      else {
        expect(statuses, checkpoint.id).toHaveLength(1);
        const seconds = Math.floor(now / 1000);
        expect(statuses[0], checkpoint.id).toHaveTextContent(activeSteps.get(checkpoint.id) ?? "正在处理");
        expect(statuses[0], checkpoint.id).toHaveTextContent(seconds < 60 ? `${seconds} 秒` : `1 分 ${seconds - 60} 秒`);
      }
      expect(within(turn).queryByText(fixture.model.name), checkpoint.id).not.toBeInTheDocument();
      expect(screen.getByRole("region", {name:`助手对话：${title.title}`}), checkpoint.id).toBeVisible();
      expect(turn.querySelector(".assistant-user-message"), checkpoint.id).toHaveTextContent(user.text);
      if (checkpoint.id === "C0" || checkpoint.id === "C1") {
        expect(turn.querySelector(".assistant-markdown-wrap"), checkpoint.id).toBeNull();
        expect(screen.getByRole("button",{name:"停止本轮"})).toBeEnabled();
        expect(screen.getByPlaceholderText("还有什么要补充？")).toBeEnabled();
      }
      if (checkpoint.id === "C2") {
        const narrative = Array.from(turn.querySelectorAll(".assistant-markdown-wrap, .assistant-inline-activity"));
        expect(narrative.map(el => el.classList.contains("assistant-inline-activity") ? "steps" : "text"))
          .toEqual(["text", "steps", "text"]);
        expect(narrative[1]).toHaveTextContent("读取当前作品");
        expect(narrative[1]).not.toHaveTextContent(/×|已运行命令/);
      }
      const count = completedSteps.get(checkpoint.id);
      if (count !== undefined) {
        const group = within(turn).getByLabelText("本轮操作") as HTMLDetailsElement;
        expect(group.open, checkpoint.id).toBe(false);
        expect(group.querySelectorAll("li"), checkpoint.id).toHaveLength(count);
        expect(group.querySelector("summary"), checkpoint.id).toHaveTextContent(done ? "用时 90 秒" : `已完成 ${count} 项步骤`);
        if (checkpoint.id === "C5") {
          expect(within(group).getByText("读取文件")).not.toBeVisible();
          expect(turn).not.toHaveTextContent(/\/Users|MEMORY.md/);
        }
      }
      if (checkpoint.id === "C8") {
        expect(within(turn).getByRole("button",{name:"复制回复"})).toBeVisible();
        const footer = within(turn).getByRole("button", {name:"复制回复"}).closest("footer")!;
        expect(footer).not.toHaveTextContent("刚刚");
        expect(within(footer).getAllByRole("button")).toHaveLength(1);
        expect(within(turn).queryByText("用量与诊断")).not.toBeInTheDocument();
        expect(screen.getByRole("button",{name:"发送"})).toBeDisabled();
        expect(screen.queryByRole("button",{name:"停止本轮"})).not.toBeInTheDocument();
        expect(within(turn).getByText("口播或访谈精剪")).toBeVisible();
      }
    }
  } finally {
    vi.useRealTimers();
  }
});

it("places a repeated saved receipt and its action once, at the first event before the final answer", () => {
  const saved = projectedTaskConversation("confirmed");
  const turn = saved.turns[0];
  const action = vi.fn();
  const confirmed = {
    type:"business_result" as const, event_id:"saved-edit", task_id:"task-one", status:"confirmed",
    actionable:false, phase:"apply", result_version_id:"saved-v2",
  };
  turn.assistant_text = "我先核对原版。已帮你保存了修改。";
  turn.events = [
    {type:"text_delta",delta:"我先核对原版。"},
    {type:"tool_end",tool_id:1,label:"保存明确修改",ok:true,summary:"已帮你保存了修改。"},
    confirmed,
    {type:"text_delta",delta:"已帮你保存了修改。"},
    { ...confirmed },
  ];
  turn.result!.continuation = confirmed;
  const view = render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    onOpenResultStage={action} busy={false} configured scopeLabel="当前作品"/>);
  const timeline = view.container.querySelector("[data-turn-id=turn-one]")!;
  const answer = within(timeline as HTMLElement).getByText("已帮你保存了修改。");
  const open = within(timeline as HTMLElement).getByRole("button",{name:"查看版本"});
  expect(open.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(open);
  expect(action).toHaveBeenCalledWith("montage", turn);
});

it("shows projected progress and confirmation waiting where the tool started, without inventing a business action", () => {
  const saved = conversation();
  const turn = saved.turns[0];
  turn.status = "running";
  turn.assistant_text = "";
  turn.result = null;
  const start = {type:"tool_start", tool_id:4, label:"准备开场人物画面"};
  const progress = {type:"tool_progress", tool_id:4, progress:0.42, summary:"正在核对开场素材。"};
  const wait = {type:"confirmation_wait", tool_id:4, message:"需要查看人物授权。"};
  const projected = (...events: object[]) => events as AssistantConversation["turns"][number]["events"];
  const panel = () => <AssistantConversationPanel state={state({conversation:saved})} input=""
    onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>;
  turn.events = projected(start, progress);
  const view = render(panel());
  expect(screen.getByRole("progressbar", {name:"准备开场人物画面"})).toHaveAttribute("aria-valuenow", "42");
  expect(screen.getByText("正在核对开场素材。")).toBeVisible();
  turn.events = projected(start, progress, wait);
  view.rerender(panel());
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("等待确认");
  expect(screen.getByRole("status")).toHaveTextContent("需要查看人物授权。");
  expect(screen.queryByRole("button", {name:/确认|开始制作/})).not.toBeInTheDocument();
});

it.each(["error", "unknown"] as const)("keeps standalone %s in place without repeating the transport error", (type) => {
  const saved = conversation();
  const turn = saved.turns[0];
  const message = "服务连接中途断开。";
  turn.status = "running";
  turn.assistant_text = "先核对原件。";
  turn.result = null;
  turn.events = [{type:"text_delta",delta:turn.assistant_text}, {type,message}, {type,message}, {type:"agent_end"}];
  render(<AssistantConversationPanel state={state({conversation:saved,error:message})} input=""
    onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
  const notice = screen.getByText(type === "unknown" ? "目前还不能确认这次操作是否完成。" : "这轮回复未能完成。");
  expect(document.body).not.toHaveTextContent(message);
  expect(type === "unknown" ? notice.closest("[data-assistant-card=failure]") : notice.closest(".assistant-turn-conclusion")).toBeInTheDocument();
  expect(screen.getByText(turn.assistant_text).compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.queryByText("正在处理")).not.toBeInTheDocument();
  if (type === "unknown") expect(screen.getByRole("button", {name: "查询原操作结果"})).toBeVisible();
});

it("keeps a persisted confirmation waiting after reopening the settled turn", () => {
  const saved = conversation();
  const turn = saved.turns[0];
  turn.assistant_text = "";
  turn.result = null;
  turn.events = [{type:"tool_start",tool_id:1,label:"核对制作要求"},
    {type:"confirmation_wait",tool_id:1,label:"核对制作要求",message:"请先确认制作要求。"}, {type:"agent_end"}];
  render(<AssistantConversationPanel state={state({conversation:saved})} input=""
    onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.getByRole("status")).toHaveTextContent("等待确认");
  expect(screen.getByRole("status")).toHaveTextContent("请先确认制作要求。");
  expect(screen.queryByText("未收到结果")).not.toBeInTheDocument();
});

it.each([false, true])("reads the confirmed timeline save once and keeps the action and original receipt (old permission notice %s)", oldNotice => {
  const saved = projectedTaskConversation("confirmed");
  const turn = saved.turns[0];
  const reply = "修改已保存到可撤销的时间线版本；本次尚未重新生成视频。";
  const repeated = "修改已应用并保存到草稿，可撤销；成片尚未重新生成。";
  const previous = "本次保存时后台执行授权未就绪（原授权已过期）；修改已保留。";
  if (oldNotice) {
    const response = turn.result!.response as Record<string,unknown>;
    response.timeline_action = "apply";
    response.edit_request = {phase: "apply", status: "recorded", result: {
      execution_readiness: {status: "not_ready", reason_code: "task_authorization_expired"}}};
  }
  const raw = `${reply}${oldNotice ? previous : ""}\n\n${repeated}`;
  turn.assistant_text = raw;
  const event = {type:"business_result" as const,event_id:"confirmed-save",status:"confirmed",phase:"apply",
    task_id:"task-one",actionable:false,result_version_id:"v2",waiting_reason:"当前草稿已保存；这次修改尚未反映到成片。"};
  turn.events = [event];
  turn.result!.continuation = event;
  const open = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()} onSend={vi.fn()}
    onOpenResultStage={open} busy={false} configured scopeLabel="当前作品"/>);
  expect(screen.queryByText(/后台执行授权/)).not.toBeInTheDocument();
  expect(screen.queryByText(reply)).toBeNull();
  if (oldNotice) expect(screen.getByText("保存时制作授权已过期。继续制作前，请重新授权。")).toBeVisible();
  expect(turn.assistant_text).toBe(raw);
  expect(screen.queryByText(repeated)).not.toBeInTheDocument();
  expect(screen.queryByText("处理详情")).toBeNull();
  expect(screen.queryByText(event.waiting_reason)).toBeNull();
  expect(screen.getByText("修改已保存到草稿，可撤销。")).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"查看版本"}));
  expect(open).toHaveBeenCalledWith("montage", turn);
  expect(turn.assistant_text).toContain(repeated);
});

it("keeps success groups closed while running and omits empty tool receipt text", () => {
  const saved = conversation();
  const turn = saved.turns[0];
  turn.status = "running";
  turn.assistant_text = "";
  turn.result = null;
  turn.events = [
    {type:"tool_end",tool_id:1,label:"读取文案",display_target:"script.md",ok:true,summary:"工具已返回，请查看对应操作回执。"},
    {type:"tool_end",tool_id:2,label:"读取素材",ok:true,summary:"已读取 3 条素材。"},
    {type:"tool_start",tool_id:3,label:"检查时间线"},
  ];
  render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
  const group = screen.getByText("已完成 2 项步骤").closest("details")!;
  expect(group).not.toHaveAttribute("open");
  expect(screen.getByText("正在检查时间线")).toBeVisible();
  expect(within(group).getByText("已读取 3 条素材。")).not.toBeVisible();
  fireEvent.click(group.querySelector("summary")!);
  expect(within(group).getByText("已读取 3 条素材。")).toBeVisible();
  expect(within(group).queryByText(/工具已返回|script.md/)).not.toBeInTheDocument();
});

it("shows streaming prose immediately while its emphasis delimiter is incomplete", () => {
  const saved = conversation();
  const turn = saved.turns[0];
  turn.status = "running";
  turn.result = null;
  turn.assistant_text = "我正在核对 **当前画幅";
  turn.events = [{type:"text_delta",delta:turn.assistant_text}];
  const panel = () => <AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
    onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>;
  const view = render(panel());
  expect(screen.getByText("我正在核对 当前画幅")).toBeVisible();
  expect(screen.queryByText(/\*\*/)).not.toBeInTheDocument();
  turn.assistant_text += "**。";
  turn.events.push({type:"text_delta",delta:"**。"});
  view.rerender(panel());
  expect(screen.getByText("当前画幅").tagName).toBe("STRONG");
});

it.each(["", "工具已返回，请查看对应操作回执。", "正文已经说明保存结果。"])(
  "keeps the lone tool in one folded process when its receipt adds no information (%s)", summary => {
    const saved = conversation();
    const turn = saved.turns[0];
    turn.result = null;
    turn.assistant_text = "正文已经说明保存结果。";
    turn.events = [{type:"tool_end",tool_id:1,label:"确认素材",ok:true,summary}];
    render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前作品"/>);
    const row = screen.getByText("确认素材").closest(".assistant-activity-row")!;
    expect(row.querySelector(".assistant-activity-icon")).toBeInTheDocument();
    const process = screen.getByText("查看过程").closest("details")!;
    expect(process).not.toHaveAttribute("open");
    expect(row.closest("details")).toBe(process);
    expect(row.querySelector(".assistant-activity-chevron")).toBeNull();
    expect(screen.getAllByText(turn.assistant_text)).toHaveLength(1);
  },
);

it("disambiguates identical saved conversations and rejects a trace from another conversation", async () => {
  const a = {...conversation(), id:"conversation-first111", title:"同名历史"};
  const b = {...conversation(), id:"conversation-second22", title:a.title};
  api.listAssistantConversations.mockResolvedValueOnce({items:[a,b]});
  api.getAssistantTurnTrace.mockResolvedValueOnce({
    turn_id:a.turns[0].id, conversation_id:b.id, events:[],
    usage_status:"known", provider_usage:{input:34921}, next_before:null,
  });
  render(<AssistantUsageSettings/>);
  expect(api.listAssistantConversations).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("对话用量与诊断"));
  const select = await screen.findByRole("combobox",{name:"对话"});
  expect(within(select).getAllByRole("option",{name:/同名历史/}).map(option=>option.textContent)).toEqual([
    expect.stringContaining(a.id.slice(-8)), expect.stringContaining(b.id.slice(-8)),
  ]);
  fireEvent.change(select,{target:{value:a.id}});
  expect(api.getAssistantTurnTrace).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole("combobox",{name:"轮次"}), {target:{value:a.turns[0].id}});
  expect(await screen.findByRole("button",{name:"重试读取记录"})).toBeVisible();
  expect(screen.queryByText(/34,921/)).not.toBeInTheDocument();
  expect(screen.getAllByText(/用量与诊断/)).toHaveLength(1);
});

it("selects an authorized work scope and ignores out-of-scope conversations", async () => {
  const saved = conversation("task", "task-first111");
  const works = ["task-first111", "task-second22"].map(id => ({
    id, workspace_id:saved.workspace_id, name:"同名作品", updated_at:saved.updated_at,
  }));
  api.listCreationTasks.mockResolvedValueOnce({items:works});
  api.listAssistantConversations.mockResolvedValueOnce({items:[]}).mockResolvedValueOnce({items:[
    {...saved,title:"当前作品对话"},
    {...saved,id:"different-task",scope_id:works[1].id,title:"其他作品对话"},
    {...saved,id:"different-space",workspace_id:"other-workspace",title:"其他工作区对话"},
  ]});
  render(<AssistantUsageSettings/>);
  fireEvent.click(screen.getByText("对话用量与诊断"));
  fireEvent.change(await screen.findByRole("combobox",{name:"对话范围"}), {target:{value:"task"}});
  const work = await screen.findByRole("combobox",{name:"作品"});
  expect(within(work).getAllByRole("option",{name:/同名作品/}).map(option=>option.textContent)).toEqual([
    expect.stringContaining(works[0].id.slice(-8)), expect.stringContaining(works[1].id.slice(-8)),
  ]);
  fireEvent.change(work,{target:{value:saved.scope_id}});
  const scoped = await screen.findByRole("combobox",{name:"对话"});
  expect(api.listAssistantConversations).toHaveBeenLastCalledWith({scope_kind:"task",scope_id:saved.scope_id});
  expect(within(scoped).getByRole("option",{name:/当前作品对话/})).toBeInTheDocument();
  expect(within(scoped).queryByRole("option",{name:/其他作品|其他工作区/})).not.toBeInTheDocument();
});


it.each(["conversation", "plan_preview", "material_result"])(
  "shows the saved response model for %s only in settings", async kind => {
    const saved = conversation();
    saved.turns[0].result = {kind,response:{model:"MiniMax-M3"}};
    api.getAssistantTurnTrace.mockResolvedValueOnce({
      turn_id:saved.turns[0].id, conversation_id:saved.id, events:[],
      usage_status:"unknown", provider_usage:null, next_before:null,
    });
    render(<AssistantConversationPanel state={state({conversation:saved})} input="" onInput={vi.fn()}
      onSend={vi.fn()} busy={false} configured scopeLabel="当前工作区"/>);
    expect(screen.queryByText("MiniMax-M3")).not.toBeInTheDocument();
    const {record} = await selectSettingsRecord(saved);
    const usage = await within(record).findByLabelText("本轮用量");
    expect(usage).toHaveTextContent("MiniMax-M3");
    expect(usage).toHaveTextContent("未提供");
  },
);


it("applies the member send key to queued messages without overriding composition or newlines", async () => {
  const saved = conversation();
  saved.turns[0].status = "running";
  saved.reference_version = 3;
  localStorage.setItem('ai-video-diary.dialog-preferences.v1:["workspace-one","member-a"]',
    JSON.stringify({ defaultModel: null, sendKey: "mod-enter" }));
  const sendInput = vi.fn().mockResolvedValue({status: "accepted"});
  render(<AssistantConversationPanel state={state({ conversation: saved, sendInput })} taskModelMember="member-a"
    input="看这一段" onInput={vi.fn()} onSend={vi.fn()} busy configured scopeLabel="首页"/>);
  const field = screen.getByRole("textbox");
  fireEvent.keyDown(field, {key: "Enter"});
  fireEvent.keyDown(field, {key: "Enter", metaKey: true, shiftKey: true});
  fireEvent.keyDown(field, {key: "Enter", ctrlKey: true, isComposing: true});
  expect(sendInput).not.toHaveBeenCalled();
  fireEvent.keyDown(field, {key: "Enter", ctrlKey: true});
  await waitFor(() => expect(sendInput).toHaveBeenCalledWith("看这一段", "follow_up", 3));
});

it("blocks keyboard and button fallback when the chosen model cannot be verified", () => {
  const saved = conversation("task");
  localStorage.setItem('ai-video-diary.dialog-preferences.v1:["workspace-one","member-a"]', "{");
  const onSend = vi.fn(), onSendLocalEdit = vi.fn();
  const props = { state: state({conversation: saved}), taskModel: true, taskModelMember: "member-a",
    input: "看这一段", onInput: vi.fn(), onSend, onSendLocalEdit, busy: false, scopeLabel: "作品" };
  const view = render(<AssistantConversationPanel {...props} configured/>);
  fireEvent.keyDown(screen.getByRole("textbox"), {key: "Enter"});
  expect(onSend).not.toHaveBeenCalled();
  expect(screen.getByRole("button", {name: /^发送/})).toBeDisabled();
  view.rerender(<AssistantConversationPanel {...props} configured={false}/>);
  fireEvent.keyDown(screen.getByRole("textbox"), {key: "Enter"});
  expect(onSendLocalEdit).not.toHaveBeenCalled();
});

it.each(["local", "remote"])('confirms a temporary default only from its own saved %s response', async provider => {
  const saved = conversation("task");
  api.getCurrentAssistantConversation.mockResolvedValue(saved);
  api.listAssistantConversations.mockResolvedValue({items: [saved]});
  const { result } = renderHook(() => useAssistantConversation({scope_kind: "task", scope_id: saved.scope_id}));
  await waitFor(() => expect(result.current.loading).toBe(false));
  const confirm = vi.fn();
  await act(async () => {
    await result.current.sendWithImplicitSelection(async () => {
      const local = result.current.beginTurn("请检查");
      await local.draftCheckpoint;
      result.current.bindTurnEvents(saved.id, local.localTurnId)({type: "turn_started", turn_id: "exact", turn_state: "running"});
    }, confirm);
  });
  expect(confirm).not.toHaveBeenCalled();
  const response = (id: string, service: string) => ({...saved.turns[0], id, result: {kind: "task_turn", response: {provider: service}}});
  api.getAssistantConversation.mockResolvedValue({...saved, turns: [response("other", "remote")]});
  await act(async () => { await result.current.refresh(); });
  expect(confirm).not.toHaveBeenCalled();
  api.getAssistantConversation.mockResolvedValue({...saved, turns: [response("exact", provider)]});
  await act(async () => { await result.current.refresh(); await result.current.refresh(); });
  expect(confirm).toHaveBeenCalledTimes(provider === "local" ? 0 : 1);
});

it("refreshes capacity after a reply without starting a new read for each text fragment", async () => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
  storeLocalMemberToken("test-member");
  const reads: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    if (String(url).endsWith("/context")) reads.push(String(url));
    return Response.json({usage: {percent: 20, tokens: 20, context_window: 100}, busy: false, can_compact: false});
  });
  try {
    const saved = conversation();
    const panel = (step: number, status: "running" | "completed") => <AssistantConversationPanel
      state={state({ conversation: {...saved, turns: [{...saved.turns[0], status, updated_at: `2026-10-09T00:00:0${step}Z`,
        assistant_text: "内容".repeat(step)}]} })} taskModelMember="member-a" input="" onInput={vi.fn()} onSend={vi.fn()}
      busy={status === "running"} configured scopeLabel="首页"/>;
    const view = render(panel(1, "running"));
    await screen.findByRole("button", {name: /约剩 80%/});
    const initial = reads.length;
    view.rerender(panel(2, "running"));
    view.rerender(panel(3, "running"));
    await act(async () => {});
    expect(reads).toHaveLength(initial);
    view.rerender(panel(4, "completed"));
    await waitFor(() => expect(reads.length).toBeGreaterThan(initial));
  } finally {
    cleanup(); localStorage.clear(); vi.unstubAllGlobals(); vi.unstubAllEnvs();
  }
});

it("shows only the current conversation estimate and lets the user retry a failed read", async () => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
  storeLocalMemberToken("test-member");
  const saved = conversation();
  let retry = false;
  vi.stubGlobal("fetch", async (url: string) => {
    if (String(url).endsWith(`/conversations/${saved.id}/usage`)) {
      return retry ? Response.json({records: 102, estimated_records: 101, estimated_usd: 1.01})
        : Response.json({detail: "INTERNAL_ERROR"}, {status: 503});
    }
    return Response.json({usage: {percent: 20, tokens: 20, context_window: 100}, busy: false, can_compact: false,
      groups: [], details: [], count: 0});
  });
  try {
    render(<AssistantConversationPanel state={state({conversation: saved})} taskModelMember="member-a"
      input="保留草稿" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>);
    fireEvent.click(await screen.findByRole("button", {name: /约剩 80%/}));
    fireEvent.click(await screen.findByRole("button", {name: "查看对话用量"}));
    const dialog = await screen.findByRole("dialog", {name: "对话用量"});
    expect(dialog).not.toHaveTextContent(/诊断筛选|模型用量总览|INTERNAL_ERROR/);
    retry = true;
    fireEvent.click(await within(dialog).findByRole("button", {name: "重新读取"}));
    await waitFor(() => expect(dialog).toHaveTextContent(/1.01 美元/));
    expect(dialog).toHaveTextContent(/101.*102|102.*101/);
    expect(dialog).toHaveTextContent(/部分/);
  } finally {
    cleanup(); localStorage.clear(); vi.unstubAllGlobals(); vi.unstubAllEnvs();
  }
});

it("measures and compresses with the same verified default outside a task, without an effort override", async () => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
  storeLocalMemberToken("test-member");
  const saved = conversation();
  const capabilities = await api.getAssistantCapabilities();
  const binding = {connection_id: "default", provider: "deepseek", model: "deepseek-v4-flash", revision: "a".repeat(64)};
  api.getAssistantCapabilities.mockResolvedValueOnce({...capabilities, default_llm: {...binding, configured: false}});
  const reads: unknown[] = [];
  const writes: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const request = new URL(String(url), "http://localhost");
    if (request.pathname.endsWith("/context")) reads.push(JSON.parse(request.searchParams.get("binding") ?? "null"));
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      writes.push(body.binding);
      return Response.json({request_id: body.request_id, status: "completed"});
    }
    return Response.json({usage: {percent: 77, tokens: 77, context_window: 100}, busy: false, can_compact: true});
  });
  try {
    render(<AssistantConversationPanel state={state({conversation: saved})} taskModelMember="member-a"
      input="保留草稿" onInput={vi.fn()} onSend={vi.fn()} busy={false} configured scopeLabel="首页"/>);
    await waitFor(() => expect(reads.at(-1)).toEqual(binding));
    fireEvent.click(await screen.findByRole("button", {name: /约剩 23%/}));
    fireEvent.click(await screen.findByRole("button", {name: "压缩上下文"}));
    await waitFor(() => expect(writes).toEqual([binding]));
    expect(screen.getByRole("textbox")).toHaveValue("保留草稿");
  } finally {
    cleanup(); localStorage.clear(); vi.unstubAllGlobals(); vi.unstubAllEnvs();
  }
});

it("keeps the draft during a default model refresh and never sends an unbound task", async () => {
  const capabilities = await api.getAssistantCapabilities();
  const binding = {connection_id:"default", provider:"deepseek", model:"deepseek-v4-flash", revision:"a".repeat(64)};
  api.getAssistantCapabilities.mockResolvedValueOnce({...capabilities, default_llm: {...binding, configured:true}});
  const send = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:conversation("task")})} taskModel taskModelMember="member-a"
    input="保留草稿" onInput={vi.fn()} onSend={send} busy={false} configured scopeLabel="作品"/>);
  await screen.findByRole("button", {name:/本轮模型：deepseek-v4-flash/});
  let finish!: (capability: typeof capabilities) => void;
  api.getAssistantCapabilities.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  fireEvent.focus(window);
  fireEvent.keyDown(screen.getByRole("textbox"), {key:"Enter"});
  expect(send).not.toHaveBeenCalled();
  await act(async () => finish({...capabilities, default_llm:null}));
  expect(screen.getByRole("button", {name:"发送"})).toBeDisabled();
  expect(screen.getByRole("textbox")).toHaveValue("保留草稿");
});

it("allows only local edits when the default is missing and no override was requested", async () => {
  const capabilities = await api.getAssistantCapabilities();
  api.getAssistantCapabilities.mockResolvedValueOnce({...capabilities,
    default_llm:{provider:"deepseek", model:"deepseek-v4-flash", configured:false}});
  const send = vi.fn(), local = vi.fn();
  render(<AssistantConversationPanel state={state({conversation:conversation("task")})} taskModel taskModelMember="member-a"
    input="调整字号" onInput={vi.fn()} onSend={send} onSendLocalEdit={local} busy={false} configured={false} scopeLabel="作品"/>);
  await screen.findByRole("button", {name:/本轮模型：deepseek-v4-flash/});
  fireEvent.click(screen.getByRole("button", {name:"发送"}));
  expect(local).toHaveBeenCalledWith("调整字号");
  expect(send).not.toHaveBeenCalled();
});

describe("A6 作品对话",()=>{
  const task=conversation("task");
  const process:AssistantConversationTurn["events"]=[
    {type:"text_delta",delta:"准备核对"},
    {type:"tool_start",tool_id:1,label:"查看文案"},
    {type:"tool_end",tool_id:1,label:"查看文案",ok:true,summary:"已读取文案"},
  ];
  const send=vi.fn();
  const edit=vi.fn();
  function panel(events:AssistantConversationTurn["events"],status:AssistantConversationTurn["status"]="running", trace?:()=>void) {
    const text=events.map(event=>event.type==="text_delta"?event.delta:"").join("");
    const turn={...task.turns[0],status,assistant_text:text,events,result:null,follow_up_questions:["如何缩短？"]};
    return <AssistantConversationPanel state={state({conversation:{...task,turns:[turn]}})} taskModel taskModelMember="a6"
      input="已有草稿" onInput={edit} onSend={send} onOpenTurnTrace={trace} busy={false} configured scopeLabel="作品"/>;
  }
  it("只在首段明确正文收起一次，追问只追加草稿，复制排除过程", async()=>{
    const writeText=vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator,"clipboard",{configurable:true,value:{writeText}});
    const view=render(panel(process));
    expect(screen.getByText("准备核对")).toBeVisible();
    view.rerender(panel([...process,{type:"text_delta",delta:"",final_answer:true}]));
    expect(screen.getByText("准备核对")).toBeVisible();
    const final=[...process,{type:"text_delta" as const,delta:"结论",final_answer:true}];
    view.rerender(panel(final));
    expect(screen.getByText("准备核对")).not.toBeVisible();
    fireEvent.click(screen.getByRole("button",{name:"已完成 1 项步骤"}));
    const trace=vi.fn();
    view.rerender(panel([...final,{type:"text_delta",delta:"完成"}],"completed",trace));
    expect(screen.getByText("准备核对")).toBeVisible();
    fireEvent.click(screen.getByRole("button",{name:"复制回复"}));
    await waitFor(()=>expect(writeText).toHaveBeenCalledWith("结论完成"));
    fireEvent.click(screen.getByRole("button",{name:"查看本轮轨迹"}));
    expect(trace).toHaveBeenCalledWith(expect.objectContaining({id:"turn-one"}));
    fireEvent.click(screen.getByText("如何缩短？"));
    expect(edit).toHaveBeenCalledWith("已有草稿\n如何缩短？");
    expect(send).not.toHaveBeenCalled();
  });
  it("保留手动展开与无标记的原序，查找后可以返回", async()=>{
    const view=render(panel([...process,{type:"text_delta",delta:"继续检查"}]));
    expect(screen.getByText("准备核对")).toBeVisible();
    const details=screen.getByLabelText("本轮操作");
    fireEvent.click(details.querySelector("summary")!);
    view.rerender(panel([...process,{type:"text_delta",delta:"正文",final_answer:true}]));
    expect(screen.getByText("准备核对")).toBeVisible();
    expect(screen.getByRole("button",{name:"查看回答"})).toBeVisible();
    fireEvent.click(screen.getByRole("button",{name:"查找当前对话"}));
    const search=await screen.findByLabelText("查找消息或引用");
    fireEvent.change(search,{target:{value:"正文"}});
    fireEvent.keyDown(search,{key:"Enter"});
    fireEvent.click(await screen.findByRole("button",{name:"返回查找前的位置"}));
    expect(screen.getByRole("textbox",{name:"对话要求"}).textContent).toBe("已有草稿");
    expect(send).not.toHaveBeenCalled();
  });

  it("保留正在选读的过程，失败操作不收起",()=>{
    const view=render(panel(process));
    const range=document.createRange();
    range.selectNodeContents(screen.getByText("准备核对"));
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
    expect(window.getSelection()?.toString()).toBe("准备核对");
    const final={type:"text_delta" as const,delta:"正文",final_answer:true};
    view.rerender(panel([...process,final]));
    expect(screen.getByText("准备核对")).toBeVisible();
    window.getSelection()!.removeAllRanges();
    view.rerender(panel([...process.slice(0,2),{type:"tool_end",tool_id:1,label:"查看文案",ok:false,summary:"没有读到文案"},final]));
    expect(screen.queryByRole("button",{name:"收起过程"})).toBeNull();
    expect(screen.getByText("准备核对")).toBeVisible();
  });
  it("仅预览绑定选区，普通发送不带预览标志，过期版本禁止两种提交",async()=>{
    const current=conversation();
    const shot={kind:"shot" as const,task_id:task.scope_id,object_id:"shot",version:"v1",label:"开场镜头"};
    api.getCurrentAssistantConversation.mockResolvedValue(current);
    api.listAssistantConversations.mockResolvedValue({items:[current]});
    api.referenceSaved.set(current.id,{selected_reference:{kind:"selection",items:[shot]},reference_version:1,status:"ready",reason:null});
    const capabilities=await api.getAssistantCapabilities();
    api.getAssistantCapabilities.mockResolvedValueOnce({...capabilities,default_llm:{connection_id:"default",provider:"deepseek",model:"deepseek-v4-flash",revision:"a".repeat(64),configured:true}});
    const sendWithContent=vi.fn((_content,submit)=>submit());
    const onSend=vi.fn();
    const renderPanel=(versionId:string)=><AssistantConversationProvider><AssistantConversationPanel
      state={state({conversation:task,sendWithContent})} taskModel taskModelMember="a6"
      input="换成夜景" onInput={vi.fn()} onSend={onSend} busy={false} configured scopeLabel="作品"
      materialUsage={{taskId:task.scope_id,taskName:"作品",versionId,clips:[],selectedClipId:null}}/></AssistantConversationProvider>;
    const view=render(renderPanel("v1"));
    const preview=await screen.findByRole("button",{name:"仅预览"});
    expect(screen.getByRole("textbox",{name:"对话要求"})).toHaveAttribute("contenteditable","true");
    await waitFor(()=>expect(preview).toBeEnabled());
    fireEvent.click(preview);
    const payload={selected_references:[shot],content_parts:[{type:"text",text:"换成夜景"}]};
    expect(sendWithContent.mock.calls[0][0]).toEqual({...payload,execution_mode:"preview_only"});
    fireEvent.click(screen.getByRole("button",{name:"发送"}));
    expect(sendWithContent.mock.calls[1][0]).toEqual(payload);
    view.rerender(renderPanel("v2"));
    expect(preview).toBeDisabled();
    expect(screen.getByRole("button",{name:"发送"})).toBeDisabled();
    fireEvent.keyDown(screen.getByRole("textbox",{name:"对话要求"}),{key:"Enter"});
    expect(onSend).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("textbox",{name:"对话要求"})).toHaveTextContent("换成夜景");
  });
});
