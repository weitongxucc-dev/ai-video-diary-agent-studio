import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AssistantConversationProvider, useAssistantReferenceStatus, useAssistantSelection } from "../AssistantConversationProvider";
import { useAssistantConversation } from "../useAssistantConversation";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { readDraftWriteReceipt, rememberDraftWrite } from "@/lib/assistant-draft-recovery";
import type { AssistantConversation, AssistantConversationReferenceState, AssistantSavedReference, AssistantScriptToolReceipt, CreationTaskAssistantTurnResponse } from "@/lib/types";

const api = vi.hoisted(() => ({
  getCurrentAssistantConversation: vi.fn(),
  listAssistantConversations: vi.fn(),
  getAssistantConversation: vi.fn(),
  updateAssistantConversation: vi.fn(),
  restoreUnpersistedAssistantTurnDraft: vi.fn(),
  createAssistantConversation: vi.fn(),
  resumeAssistantConversation: vi.fn(),
  stopAssistantConversationTurn: vi.fn(),
  getAssistantConversationReference: vi.fn(),
  saveAssistantConversationReference: vi.fn(),
}));

vi.mock("@/lib/api", async () => ({
  ...api, CreationPlanApiError: (await import("@/lib/api/creation-transport")).CreationPlanApiError,
}));
vi.mock("next/navigation", () => ({useRouter: () => ({push: vi.fn()})}));
vi.mock("@/hooks/useLocalMemberIdentity", () => ({useLocalMemberIdentity: () => ({token: "test-member"})}));

function conversation(overrides: Partial<AssistantConversation> = {}): AssistantConversation {
  return {
    id: "conversation-one", workspace_id: "workspace-one", scope_kind: "home", scope_id: "home",
    title: "对话", draft_text: "", draft_version: 1, created_at: "2026-10-09T00:00:00Z",
    updated_at: "2026-10-09T00:00:00Z", turns: [], ...overrides,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((accept, fail) => { resolve = accept; reject = fail; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  const initial = conversation();
  api.getCurrentAssistantConversation.mockResolvedValue(initial);
  api.listAssistantConversations.mockResolvedValue({ items: [initial] });
  api.getAssistantConversation.mockResolvedValue(initial);
  api.updateAssistantConversation.mockImplementation(async (id: string, update: { draft_text?: string; expected_draft_version?: number }) => ({
    ...initial, id, draft_text: update.draft_text ?? initial.draft_text,
    draft_version: (update.expected_draft_version ?? initial.draft_version) + (update.draft_text === undefined ? 0 : 1),
  }));
  api.restoreUnpersistedAssistantTurnDraft.mockImplementation(async (id: string, input: { user_message: string; expected_draft_version: number }) => ({
    status: "restored", conversation: conversation({ id, draft_text: input.user_message, draft_version: input.expected_draft_version + 1 }),
  }));
});

afterEach(() => { vi.useRealTimers(); });

describe("incoming companion turns", () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it.each(["home", "task"] as const)("discovers an external turn in an idle %s conversation and follows its persisted reply", async scopeKind => {
    const scope = { scope_kind: scopeKind, scope_id: scopeKind === "home" ? "home" : "task-one" };
    const reference: AssistantSavedReference = {
      kind: "knowledge", knowledge_item_id: "knowledge-one", version: "1", label: "留在桌面的资料",
    };
    const initial = conversation({ ...scope, draft_text: "留在桌面的草稿", selected_reference: reference });
    const turn: AssistantConversation["turns"][number] = {
      id: "remote-turn", sequence: 1, user_message: "开始剪辑视频", assistant_text: "",
      status: "running", events: [], result: null, created_at: initial.created_at, updated_at: initial.updated_at,
    };
    let enabled = false;
    vi.stubGlobal("electronAPI", { companionStatus: vi.fn(async () => ({ enabled })) });
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation
      .mockResolvedValueOnce({ ...initial, turns: [turn] })
      .mockResolvedValueOnce({ ...initial, turns: [{ ...turn, assistant_text: "正在看素材。",
        events: [{ type: "text_delta", delta: "正在看素材。" }] }] })
      .mockResolvedValue({ ...initial, turns: [{ ...turn, status: "completed", assistant_text: "已核对素材。" }] });
    vi.useFakeTimers();
    const { result, unmount } = renderHook(() => useAssistantConversation(scope));
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();

    enabled = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.conversation?.turns).toEqual([turn]);
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(result.current.conversation?.turns[0]).toMatchObject({
      id: turn.id, status: "running", assistant_text: "正在看素材。",
      events: [{ type: "text_delta", delta: "正在看素材。" }],
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(result.current.conversation?.turns).toEqual([{ ...turn, status: "completed", assistant_text: "已核对素材。" }]);
    expect(api.getAssistantConversation.mock.calls).toEqual([[initial.id], [initial.id], [initial.id]]);
    expect(result.current.draftText).toBe(initial.draft_text);
    expect(result.current.conversation?.selected_reference).toEqual(reference);
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("discovers a new companion turn after a prior result lookup paused", async () => {
    vi.stubGlobal("electronAPI", { companionStatus: vi.fn(async () => ({ enabled: true })) });
    const initial = businessConversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const { result, unmount } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(result.current.businessRefreshPaused).toBe(true);

    api.getCurrentAssistantConversation.mockResolvedValue(businessConversation("running"));
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.businessRefreshPaused).toBe(true);
    expect(result.current.conversation?.turns).toEqual(initial.turns);

    const next = { ...initial.turns[0], id: "new-companion-input", sequence: 2, user_message: "继续剪辑",
      status: "running" as const, events: [], assistant_text: "", result: null };
    api.getCurrentAssistantConversation.mockResolvedValue({ ...initial, turns: [...initial.turns, next] });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.businessRefreshPaused).toBe(false);
    expect(result.current.conversation?.turns.at(-1)).toEqual(next);
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it.each(["idle", "waiting"])("follows a fresh home from an %s conversation without creating a turn", async state => {
    vi.stubGlobal("electronAPI", { companionStatus: vi.fn(async () => ({ enabled: true })) });
    const initial = state === "waiting" ? businessConversation() : conversation();
    const fresh = conversation({ id: "new-home", draft_version: 0 });
    const turn = { ...businessConversation().turns[0], id: "new-command", user_message: "剪刚传的视频", result: null };
    api.getCurrentAssistantConversation.mockResolvedValueOnce(initial).mockResolvedValueOnce(fresh)
      .mockResolvedValue({ ...fresh, draft_version: 1, turns: [turn] });
    vi.useFakeTimers();
    const { result, unmount } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.conversation).toEqual(fresh);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.conversation?.turns).toEqual([turn]);
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("does not supersede an explicit receipt lookup while awaiting companion status", async () => {
    const status = deferred<{ enabled: boolean }>();
    const check = vi.fn(() => status.promise);
    vi.stubGlobal("electronAPI", { companionStatus: check });
    const receipt = deferred<AssistantConversation>();
    api.getCurrentAssistantConversation.mockResolvedValue(businessConversation());
    api.getAssistantConversation.mockReturnValueOnce(receipt.promise);
    vi.useFakeTimers();
    const { result, unmount } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(check).toHaveBeenCalledTimes(1);
    const manual = result.current.refresh();
    await act(async () => status.resolve({ enabled: true }));
    expect(api.getCurrentAssistantConversation).toHaveBeenCalledTimes(1);
    const finished = businessConversation("confirmed");
    await act(async () => { receipt.resolve(finished); await manual; });
    expect(result.current.conversation?.turns).toEqual(finished.turns);
    unmount();
  });

  it("keeps a desktop draft typed while the alternate home read is outstanding", async () => {
    vi.stubGlobal("electronAPI", { companionStatus: vi.fn(async () => ({ enabled: true })) });
    const initial = conversation();
    const incoming = deferred<AssistantConversation>();
    api.getCurrentAssistantConversation.mockResolvedValueOnce(initial).mockReturnValueOnce(incoming.promise);
    const { result, unmount } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    await act(async () => window.dispatchEvent(new Event("online")));
    expect(api.getCurrentAssistantConversation).toHaveBeenCalledTimes(2);
    act(() => result.current.setDraftText("留在这段对话"));
    await act(async () => incoming.resolve(conversation({ id: "new-home", draft_version: 0 })));
    expect(result.current.conversation?.id).toBe(initial.id);
    expect(result.current.draftText).toBe("留在这段对话");
    unmount();
  });

  it("drops a pending companion read when the desktop enters a different work", async () => {
    vi.stubGlobal("electronAPI", { companionStatus: vi.fn(async () => ({ enabled: true })) });
    const first = conversation({ id: "conversation-a", scope_kind: "task", scope_id: "task-a" });
    const second = conversation({ id: "conversation-b", scope_kind: "task", scope_id: "task-b", draft_text: "作品 B 草稿" });
    const incoming = deferred<AssistantConversation>();
    api.getCurrentAssistantConversation.mockResolvedValueOnce(first).mockResolvedValueOnce(second);
    api.getAssistantConversation.mockReturnValueOnce(incoming.promise);
    const { result, rerender } = renderHook(({ scope_id }) => useAssistantConversation({ scope_kind: "task", scope_id }), {
      initialProps: { scope_id: first.scope_id },
    });
    await waitFor(() => expect(result.current.conversation?.id).toBe(first.id));
    await act(async () => window.dispatchEvent(new Event("online")));
    expect(api.getAssistantConversation).toHaveBeenCalledExactlyOnceWith(first.id);
    rerender({ scope_id: second.scope_id });
    await waitFor(() => expect(result.current.conversation?.id).toBe(second.id));
    await act(async () => incoming.resolve({ ...first, title: "旧作品迟到回执", draft_text: "旧作品输入" }));
    expect(result.current.conversation).toEqual(second);
    expect(result.current.draftText).toBe(second.draft_text);
  });
});

describe("recovering a failed task turn's draft", () => {
  const scope = { scope_kind: "task", scope_id: "task-one" } as const;
  const originalMessage = "导出成片并检查结果";
  const productionReceipt = {
    kind: "message",
    goal_business_actions: [{ kind: "execution_status", id: "original-job" }],
    response: { execution_status: { task_id: scope.scope_id, job: { id: "original-job", status: "succeeded" } } },
  };

  async function failAfterStartingTurn() {
    const initial = conversation(scope);
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    const hook = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    let pending!: ReturnType<typeof hook.result.current.beginTurn>;
    let submittedVersion!: number;
    await act(async () => {
      pending = hook.result.current.beginTurn(originalMessage);
      submittedVersion = await pending.draftCheckpoint;
    });
    const stream = hook.result.current.bindTurnEvents(initial.id, pending.localTurnId);
    act(() => stream({ type: "turn_started", turn_id: "original-turn", turn_state: "running", draft_version: submittedVersion + 1 }));
    const read = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValue(read.promise);
    act(() => stream({ type: "turn_status", turn_id: "original-turn", turn_state: "failed" }));
    expect(hook.result.current.draftText).toBe("");
    const terminal = (result: Record<string, unknown> | null) => ({
      ...initial, draft_version: submittedVersion + 1,
      turns: [{ ...hook.result.current.conversation!.turns[0], status: "failed" as const, result }],
    });
    return { ...hook, read, terminal };
  }

  it("never writes consumed text back when failure arrives before the production receipt", async () => {
    const { result, read, terminal, unmount } = await failAfterStartingTurn();
    const saved = terminal(productionReceipt);
    await act(async () => read.resolve(saved));
    api.getAssistantConversation.mockResolvedValue(saved);
    await act(async () => { await result.current.refresh(); });
    expect(result.current.draftText).toBe("");
    expect(result.current.conversation?.turns[0]).toMatchObject({ id: "original-turn", status: "failed", result: productionReceipt });
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);

    unmount();
    api.getCurrentAssistantConversation.mockResolvedValue(saved);
    const reopened = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(reopened.result.current.conversation?.turns[0]?.id).toBe("original-turn"));
    expect(reopened.result.current.draftText).toBe("");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);

    reopened.unmount();
    api.getCurrentAssistantConversation.mockResolvedValue({ ...saved, draft_text: originalMessage, draft_version: saved.draft_version + 1 });
    const withExistingDraft = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(withExistingDraft.result.current.draftText).toBe(originalMessage));
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);
  });

  it("leaves the draft empty while the result is unknown", async () => {
    const { result, read, terminal } = await failAfterStartingTurn();
    const stillUnknown = terminal({ kind: "failure", submission_effect: "unknown" });
    await act(async () => read.resolve(stillUnknown));
    api.getAssistantConversation.mockResolvedValue(stillUnknown);
    await act(async () => { await result.current.refresh(); });
    expect(result.current.draftText).toBe("");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);
  });

  it("restores an ordinary failure when the terminal read has no accepted work", async () => {
    const { result, read, terminal } = await failAfterStartingTurn();
    const failed = terminal({ kind: "failure", submission_effect: "not_submitted" });
    await act(async () => read.resolve(failed));
    expect(result.current.draftText).toBe(originalMessage);
    expect(api.updateAssistantConversation).toHaveBeenLastCalledWith(failed.id, {
      draft_text: originalMessage, expected_draft_version: failed.draft_version,
    });
  });

  it("keeps new input typed while ordinary failure recovery awaits the terminal read", async () => {
    const { result, read, terminal } = await failAfterStartingTurn();
    act(() => result.current.setDraftText("新写的要求"));
    await act(async () => read.resolve(terminal({ kind: "failure", submission_effect: "not_submitted" })));
    expect(result.current.draftText).toBe("新写的要求");
    expect(api.updateAssistantConversation.mock.calls.filter(([, update]) => update.draft_text === originalMessage)).toHaveLength(1);
  });

  it.each(["", "桌面新草稿"])("reconciles a newer empty draft after the recovery CAS conflicts, with local text %j", async localText => {
    const { result, read, terminal } = await failAfterStartingTurn();
    const failed = terminal({ kind: "failure", submission_effect: "not_submitted" });
    const companionTurn = { ...failed.turns[0], id: "companion-turn", sequence: 2, user_message: "手机的新要求", status: "completed" as const };
    const newer = { ...failed, draft_version: failed.draft_version + 1, turns: [...failed.turns, companionTurn] };
    const write = deferred<AssistantConversation>();
    api.updateAssistantConversation.mockReturnValueOnce(write.promise);
    await act(async () => read.resolve(failed));
    await waitFor(() => expect(api.updateAssistantConversation).toHaveBeenLastCalledWith(failed.id, {
      draft_text: originalMessage, expected_draft_version: failed.draft_version,
    }));
    expect(result.current.draftText).toBe("");
    if (localText) act(() => result.current.setDraftText(localText));

    api.getAssistantConversation.mockResolvedValue(newer);
    await act(async () => write.reject(new CreationPlanApiError(409, null, "草稿版本已变化")));
    expect(result.current.draftText).toBe(localText);
    if (!localText) expect(result.current.conversation?.turns.at(-1)?.id).toBe(companionTurn.id);
    await act(async () => { await result.current.refresh(); });
    expect(result.current.draftText).toBe(localText);
    expect(result.current.conversation?.draft_version).toBe(newer.draft_version);
    expect(result.current.conversation?.turns.at(-1)?.id).toBe(companionTurn.id);
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(2);
  });

  it("does not write the old instruction with the newer version learned while recovery is queued", async () => {
    const { result, read, terminal } = await failAfterStartingTurn();
    const failed = terminal({ kind: "failure", submission_effect: "not_submitted" });
    const newer = { ...failed, draft_version: failed.draft_version + 1 };
    const refresh = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValueOnce(refresh.promise);
    let refreshed!: Promise<unknown>;
    act(() => { refreshed = result.current.refresh(); });
    await act(async () => {
      read.resolve(failed);
      await Promise.resolve();
      refresh.resolve(newer);
      await refreshed;
    });
    expect(result.current.conversation?.draft_version).toBe(newer.draft_version);
    expect(result.current.draftText).toBe("");
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1);
  });
});

describe("draft persistence through page exit", () => {
  const scope = { scope_kind: "home" as const, scope_id: "home" };

  it("dispatches the newest edit immediately with the outstanding write as its CAS predecessor", async () => {
    const earlier = deferred<AssistantConversation>();
    const final = deferred<AssistantConversation>();
    api.updateAssistantConversation.mockReturnValueOnce(earlier.promise).mockReturnValueOnce(final.promise);
    const { result } = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => result.current.setDraftText("正在保存的第一笔"));
    await waitFor(() => expect(api.updateAssistantConversation).toHaveBeenCalledTimes(1));
    const first = api.updateAssistantConversation.mock.calls[0][1];
    act(() => {
      result.current.setDraftText("离开页面前的最新编辑");
      window.dispatchEvent(new Event("pagehide"));
      window.dispatchEvent(new Event("pagehide"));
    });
    expect(api.updateAssistantConversation).toHaveBeenCalledTimes(2);
    const [id, second, options] = api.updateAssistantConversation.mock.calls[1];
    expect(id).toBe("conversation-one");
    expect(options).toEqual({ keepalive: true });
    expect(second).toMatchObject({ draft_text: "离开页面前的最新编辑", expected_draft_version: 1,
      after_draft_write_id: first.draft_write_id });
    expect(Object.values(localStorage).join("")).not.toContain(second.draft_text);
    await act(async () => {
      final.resolve(conversation({ draft_text: second.draft_text, draft_version: 2, draft_write_id: second.draft_write_id }));
      earlier.reject(new CreationPlanApiError(409, null, "旧请求输给最新编辑"));
    });
    expect(result.current.draftText).toBe(second.draft_text);
    expect(result.current.error).toBeNull();
    expect(readDraftWriteReceipt(conversation())).toBeUndefined();
  });

  it("reads a late committed write after reopening without replaying its text", async () => {
    const first = conversation();
    const prior = rememberDraftWrite(first, 1);
    const receipt = rememberDraftWrite(first, 1, prior.id);
    api.getCurrentAssistantConversation.mockResolvedValue(conversation({ draft_version: 2, draft_write_id: prior.id }));
    api.getAssistantConversation.mockResolvedValue(conversation({
      draft_text: "服务器已核验的最后一笔", draft_version: 3, draft_write_id: receipt.id,
    }));
    const { result } = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(result.current.draftText).toBe("服务器已核验的最后一笔"));
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    expect(readDraftWriteReceipt(first)).toBeUndefined();
  });

  it("does not rebase a newer local edit onto a receipt read that was already in flight", async () => {
    const initial = conversation();
    const receipt = rememberDraftWrite(initial, initial.draft_version);
    const reading = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValueOnce(reading.promise);
    const { result } = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(api.getAssistantConversation).toHaveBeenCalled());
    act(() => result.current.setDraftText("回读发出之后的新编辑"));
    await act(async () => reading.resolve(conversation({
      draft_text: "上一页保存的文字", draft_version: 2, draft_write_id: receipt.id,
    })));
    expect(result.current.draftText).toBe("回读发出之后的新编辑");
    expect(api.updateAssistantConversation).toHaveBeenCalledWith(initial.id, {
      draft_text: "回读发出之后的新编辑", expected_draft_version: 1,
    });
  });

  it("uses the freshly loaded draft version when returning after a save conflict", async () => {
    let saved = conversation({ scope_kind: "task", scope_id: "task-one" });
    const second = conversation({ id: "conversation-two", scope_kind: "task", scope_id: "task-two" });
    api.getCurrentAssistantConversation.mockImplementation(async ({ scope_id }) =>
      scope_id === saved.scope_id ? saved : second);
    api.updateAssistantConversation.mockImplementation(async (_id, update) => {
      if (update.expected_draft_version !== saved.draft_version) {
        throw new CreationPlanApiError(409, "assistant_draft_conflict", "另一窗口已保存");
      }
      saved = { ...saved, draft_text: update.draft_text, draft_version: saved.draft_version + 1 };
      return saved;
    });
    const { result, rerender } = renderHook(
      ({ scopeId }) => useAssistantConversation({ scope_kind: "task", scope_id: scopeId }),
      { initialProps: { scopeId: saved.scope_id } },
    );
    await waitFor(() => expect(result.current.conversation?.draft_version).toBe(1));

    saved = { ...saved, draft_text: "另一窗口的草稿", draft_version: 2 };
    act(() => {
      result.current.setDraftText("未同步的旧编辑");
      window.dispatchEvent(new Event("pagehide"));
    });
    await waitFor(() => expect(result.current.draftError).toMatch(/草稿未保存.*核对/));
    expect(result.current.error).not.toContain("另一窗口已保存");
    expect(result.current.draftText).toBe("未同步的旧编辑");
    expect(saved.draft_text).toBe("另一窗口的草稿");
    rerender({ scopeId: second.scope_id });
    await waitFor(() => expect(result.current.conversation?.id).toBe(second.id));
    rerender({ scopeId: saved.scope_id });
    await waitFor(() => expect(result.current.draftText).toBe("另一窗口的草稿"));

    act(() => {
      result.current.setDraftText("回到作品后的新编辑");
      window.dispatchEvent(new Event("pagehide"));
    });
    expect(api.updateAssistantConversation).toHaveBeenLastCalledWith(saved.id, expect.objectContaining({
      draft_text: "回到作品后的新编辑", expected_draft_version: 2,
    }), { keepalive: true });
    await waitFor(() => expect(result.current.conversation?.draft_version).toBe(3));
  });

  it.each([
    ["another client's edit", { draft_text: "另一客户端的草稿", draft_write_id: "98032ffc-60a8-4a06-9191-79def82d9c83" }],
    ["accepted input", { draft_text: "", draft_write_id: null }],
    ["another member's conversation", { id: "conversation-other" }],
  ])("loads only the authorized server snapshot after %s", async (_description, overrides) => {
    rememberDraftWrite(conversation(), 1);
    const current = conversation({ ...overrides, draft_version: 2 });
    api.getCurrentAssistantConversation.mockResolvedValue(current);
    const { result } = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.draftText).toBe(current.draft_text);
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
  });
});

function businessConversation(status: "queued" | "running" | "confirmed" | "unknown" = "queued"): AssistantConversation {
  const current = conversation();
  const response = {
    reply: "预览已安排，尚未应用", provider: "fixture", model: "fixture", edit_preview: null,
    script_draft: null, execution_action: null, execution_status: null, topic_candidates: null,
    media_job: status === "unknown" ? null : {job_id: "job-preview", status: status === "confirmed" ? "succeeded" : status,
      operation: "preview_edit", target_refs: ["clip:second"], input_digest: "fixture-digest", created_at: current.created_at,
      result_kind: "edit_preview", result_url: "/api/creation-tasks/task-one/media-jobs/job-preview",
      device_request_id: null, waiting_reason: null, base_version_id: "version-base", result: null, failure_reason: null, repair_action: null},
    edit_request: status === "unknown" ? {task_id: "task-one", request_id: "00000000-0000-5000-8000-000000000001",
      phase: "preview", status: "unknown", query_url: "/api/creation-tasks/task-one/assistant/edit-requests/request?phase=preview",
      input_digest: null, result: null, submitted_input: {operation_type: "ReplaceClip", clip_id: "second"}} : null,
  };
  return {...current, turns: [{id: "turn-business", sequence: 1, user_message: "换第二镜头并保留旁白",
    assistant_text: response.reply, status: "completed", events: [], created_at: current.created_at, updated_at: current.updated_at,
    result: {kind: "task_turn", response, edit_preview: false,
      ...(status === "confirmed" ? {continuation: {type: "business_result", event_id: "event-applied", task_id: "task-one",
        status: "confirmed", actionable: false, base_version_id: "version-base", result_version_id: "version-saved"}} : {})}}]};
}

function scriptToolConversation(action: AssistantScriptToolReceipt["action"], status: AssistantScriptToolReceipt["status"] = "unknown") {
  const initial = businessConversation("unknown");
  initial.turns[0].result = {...initial.turns[0].result, response: {
    ...initial.turns[0].result!.response as CreationTaskAssistantTurnResponse, edit_request: null,
    script_tool: {action, status, request_id: "original-creation", tool_id: status === "recorded" ? "tool-real" : null,
      tool_version: status === "recorded" ? 1 : null, query_url: "/api/media-script-tools/requests/original-creation", submitted_input: {name: "小标题"}},
  }};
  return initial;
}

function goalConversation(status = "waiting_adoption", currentTurnId = "turn-business") {
  const current = businessConversation("confirmed");
  current.turns[0].result = {...current.turns[0].result, goal_continuation: {
    original_turn_id: "turn-business", current_turn_id: currentTurnId, status,
    conversation_id: current.id, workspace_id: current.workspace_id, task_id: "task-one",
  }};
  return current;
}

function adoptionConversation(): AssistantConversation {
  const current = goalConversation();
  current.turns[0].result!.response = {...current.turns[0].result!.response as CreationTaskAssistantTurnResponse,
    edit_preview: {proposal: {id: "proposal-adopted", task_id: "task-one", workspace_id: current.workspace_id,
      status: "proposed"}} as CreationTaskAssistantTurnResponse["edit_preview"]};
  return current;
}

const actualAdoption = {conversation_id: "conversation-one", original_turn_id: "turn-business",
  task_id: "task-one", proposal_id: "proposal-adopted"};

describe("same-turn business result reads", () => {
  it("immediately reads actual adoption after pausing, preserves the new draft, and reopens only one bounded window", async () => {
    const initial = adoptionConversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(24);
    expect(result.current.businessRefreshPaused).toBe(true);
    act(() => result.current.setDraftText("采用之后继续写的新草稿"));
    await act(async () => { await result.current.refreshAfterTaskAdoption(actualAdoption); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(25);
    expect(result.current.businessRefreshPaused).toBe(false);
    expect(result.current.draftText).toBe("采用之后继续写的新草稿");
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(49);
    expect(result.current.businessRefreshPaused).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(49);
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it.each(["task_id", "proposal_id", "original_turn_id", "conversation_id"] as const)("does not wake an adoption for another %s", async key => {
    const initial = adoptionConversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    api.getAssistantConversation.mockClear();
    await act(async () => { await result.current.refreshAfterTaskAdoption({...actualAdoption, [key]: "foreign"}); });
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    expect(result.current.businessRefreshPaused).toBe(true);
    unmount();
  });

  it("keeps the original paused goal and read error when actual adoption's conversation GET is rejected", async () => {
    const initial = adoptionConversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(result.current.businessRefreshPaused).toBe(true);
    act(() => result.current.setError("上一次读取的诊断仍保留"));
    api.getAssistantConversation.mockRejectedValue(new Error("403 当前成员不能读取这个对话"));
    await act(async () => { await expect(result.current.refreshAfterTaskAdoption(actualAdoption))
      .rejects.toThrow("403 当前成员不能读取这个对话"); });
    expect(result.current.error).toBe("上一次读取的诊断仍保留");
    expect(result.current.businessRefreshPaused).toBe(true);
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(25);
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(25);
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("does not let an adoption's old read wake the re-entered scope or replace a newer draft", async () => {
    const initial = {...adoptionConversation(), scope_kind: "task" as const, scope_id: "task-one"};
    api.getCurrentAssistantConversation.mockImplementation(async ({scope_id}: {scope_id: string}) => scope_id === "task-one"
      ? initial : conversation({id: "conversation-two", scope_kind: "task", scope_id: "task-two"}));
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, rerender, unmount} = renderHook(({id}) => useAssistantConversation({scope_kind: "task", scope_id: id}),
      {initialProps: {id: "task-one"}});
    await act(async () => { await Promise.resolve(); });
    const late = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValueOnce(late.promise);
    let adopting!: Promise<AssistantConversation | null>;
    act(() => { adopting = result.current.refreshAfterTaskAdoption(actualAdoption); });
    await act(async () => { rerender({id: "task-two"}); });
    await act(async () => { rerender({id: "task-one"}); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(result.current.businessRefreshPaused).toBe(true);
    act(() => result.current.setDraftText("返回后写的新草稿"));
    const reads = api.getAssistantConversation.mock.calls.length;
    await act(async () => { late.resolve({...initial, title: "旧采用回包", draft_text: "旧草稿"}); await adopting; });
    expect(result.current.conversation?.title).not.toBe("旧采用回包");
    expect(result.current.draftText).toBe("返回后写的新草稿");
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(reads);
    expect(result.current.businessRefreshPaused).toBe(true);
    unmount();
  });

  it("does not let a late adoption read replace or restart a new human goal", async () => {
    const initial = adoptionConversation();
    const newer = {...initial, turns: [...initial.turns, {...initial.turns[0], id: "new-human", sequence: 2,
      user_message: "只解释现在的结果", result: null}]};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    const late = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValueOnce(late.promise).mockResolvedValue(newer);
    let adopting!: Promise<AssistantConversation | null>;
    act(() => { adopting = result.current.refreshAfterTaskAdoption(actualAdoption); });
    await act(async () => { await result.current.refresh(); });
    await act(async () => { late.resolve(initial); await adopting; });
    expect(result.current.conversation?.turns.at(-1)?.id).toBe("new-human");
    api.getAssistantConversation.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("keeps reading after real adoption, shows the running child, then stops at the persisted goal terminal", async () => {
    const adopted = goalConversation();
    const running = goalConversation("running", "turn-auto");
    running.turns.push({id: "turn-auto", sequence: 2, user_message: "", assistant_text: "正在继续原要求",
      status: "running", events: [], result: null, created_at: running.created_at, updated_at: running.updated_at});
    const terminal = goalConversation("no_progress", "turn-auto");
    terminal.turns.push({...running.turns[1], status: "completed", assistant_text: "实际结果已回读"});
    api.getCurrentAssistantConversation.mockResolvedValue(adopted);
    api.getAssistantConversation.mockResolvedValueOnce(running).mockResolvedValue(terminal);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.conversation?.turns.at(-1)).toMatchObject({id: "turn-auto", user_message: "", status: "running"});
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(result.current.conversation?.turns.at(-1)).toMatchObject({id: "turn-auto", status: "completed"});
    api.getAssistantConversation.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it.each(["invalidated", "no_progress", "limit_reached"])("does not poll a %s goal despite an old queued receipt", async status => {
    const initial = goalConversation(status);
    initial.turns[0].result!.response = businessConversation().turns[0].result!.response;
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("does not revive an older active goal after a new real instruction", async () => {
    const initial = goalConversation("waiting_result");
    initial.turns.push({...initial.turns[0], id: "turn-new-user", sequence: 2, user_message: "只查看这个结果",
      status: "completed", result: null});
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("does not poll a goal bound to another conversation or a stopped root", async () => {
    const initial = goalConversation();
    initial.turns[0].result!.goal_continuation = {...initial.turns[0].result!.goal_continuation as Record<string, unknown>,
      conversation_id: "unrelated-conversation"};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    const stopped = goalConversation("waiting_result");
    stopped.turns[0].status = "stopped";
    api.getAssistantConversation.mockResolvedValue(stopped);
    await act(async () => { await result.current.refresh(); });
    api.getAssistantConversation.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it.each([true, false])("bounds pending execution reads with persisted goal=%s without re-submitting production", async withGoal => {
    const initial = goalConversation("waiting_result");
    if (!withGoal) {
      delete initial.turns[0].result!.goal_continuation;
      delete initial.turns[0].result!.continuation;
    }
    initial.turns[0].result!.response = {...initial.turns[0].result!.response as CreationTaskAssistantTurnResponse,
      media_job: null, execution_status: {task_id: "task-one", job: {id: "render-job", kind: "creation_execution",
        status: "queued", progress: 0, failure_reason: null, impact: null, repair_action: null}, stages: [],
        current_stage: "render", waiting_reason: null, status_updated_at: null, video_ready: false,
        cover_status: "pending", cover_message: null}};
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(24);
    expect(result.current.businessRefreshPaused).toBe(true);
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it.each(["save", "update", "revoke"] as const)("bounds unknown tool %s reads without repeating writes", async action => {
    const initial = scriptToolConversation(action);
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(24);
    expect(result.current.businessRefreshPaused).toBe(true);
    expect(result.current.conversation?.turns[0].id).toBe(initial.turns[0].id);
    expect(result.current.conversation?.turns[0].result?.response).toMatchObject({script_tool: {action, status: "unknown"}});
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("stops querying when the original tool save has been read back as recorded", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(scriptToolConversation("save"));
    api.getAssistantConversation.mockResolvedValue(scriptToolConversation("save", "recorded"));
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.conversation?.turns[0].result?.response).toMatchObject({script_tool: {status: "recorded", tool_id: "tool-real"}});
    api.getAssistantConversation.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("keeps a new draft while the unknown tool save is read on the same turn", async () => {
    const initial = scriptToolConversation("save"), late = deferred<AssistantConversation>();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockReturnValue(late.promise);
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let reading!: Promise<AssistantConversation | null>;
    act(() => { reading = result.current.refresh(); result.current.setDraftText("本轮查询期间的新草稿"); });
    await act(async () => { late.resolve(scriptToolConversation("save", "recorded")); await reading; });
    expect(result.current.draftText).toBe("本轮查询期间的新草稿");
    expect(result.current.conversation?.turns[0].id).toBe(initial.turns[0].id);
    expect(result.current.conversation?.turns[0].result?.response).toMatchObject({script_tool: {status: "recorded"}});
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("does not poll a stopped turn with an unknown tool write", async () => {
    const initial = scriptToolConversation("save");
    initial.turns[0].status = "stopped";
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it.each(["queued", "running", "unknown"] as const)("reads a completed model turn while %s still awaits an actual result", async status => {
    const initial = businessConversation(status);
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result, unmount} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    expect(result.current.conversation?.turns[0].status).toBe("completed");
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(api.getAssistantConversation).toHaveBeenCalledWith(initial.id);
    expect(api.createAssistantConversation).not.toHaveBeenCalled();
    expect(api.updateAssistantConversation).not.toHaveBeenCalled();
    unmount();
  });

  it("stops read timers when the original proposal is adopted", async () => {
    api.getCurrentAssistantConversation.mockResolvedValue(businessConversation());
    api.getAssistantConversation.mockResolvedValue(businessConversation("confirmed"));
    vi.useFakeTimers();
    const {result} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(result.current.conversation?.turns[0].result?.continuation).toMatchObject({status: "confirmed", actionable: false});
    api.getAssistantConversation.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).not.toHaveBeenCalled();
  });

  it("bounds unattended pending reads without claiming a queued job completed", async () => {
    const initial = businessConversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    api.getAssistantConversation.mockResolvedValue(initial);
    vi.useFakeTimers();
    const {result} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(125000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(24);
    expect(result.current.businessRefreshPaused).toBe(true);
    expect(result.current.conversation?.turns[0].result?.response).toMatchObject({media_job: {status: "queued"}});
    await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
    expect(api.getAssistantConversation).toHaveBeenCalledTimes(24);
  });

  it("does not let a previous visit's pending read replace the re-entered scope or new draft", async () => {
    const initial = {...businessConversation(), scope_kind: "task" as const, scope_id: "task-one"};
    api.getCurrentAssistantConversation.mockImplementation(async ({scope_id}: {scope_id: string}) => ({...initial,
      scope_id, id: scope_id === "task-one" ? initial.id : "conversation-task-two"}));
    const late = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValue(late.promise);
    const {result, rerender} = renderHook(({id}) => useAssistantConversation({scope_kind: "task", scope_id: id}),
      {initialProps: {id: "task-one"}});
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let reading!: Promise<AssistantConversation | null>;
    act(() => { reading = result.current.refresh(); });
    rerender({id: "task-two"});
    await waitFor(() => expect(result.current.loading).toBe(false));
    rerender({id: "task-one"});
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => result.current.setDraftText("重新进入后写下的草稿"));
    await act(async () => { late.resolve({...initial, title: "旧回包不得替换", draft_text: "旧草稿"}); await reading; });
    expect(result.current.conversation?.title).not.toBe("旧回包不得替换");
    expect(result.current.draftText).toBe("重新进入后写下的草稿");
  });
});

describe("useAssistantConversation read races", () => {
  it("keeps a new conversation when the original current read arrives late", async () => {
    const originalRead = deferred<AssistantConversation>();
    const old = conversation({ draft_text: "旧草稿", turns: businessConversation().turns });
    const created = conversation({ id: "new-conversation", draft_version: 0 });
    api.getCurrentAssistantConversation.mockReturnValueOnce(originalRead.promise);
    api.createAssistantConversation.mockResolvedValueOnce(created);
    const {result} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await act(async () => { await result.current.createNew(); });
    await act(async () => { originalRead.resolve(old); });
    expect(result.current.conversation).toMatchObject({id: created.id, turns: []});
    expect(result.current.draftText).toBe("");
    expect(result.current.loading).toBe(false);
  });

  it("discards a slow result read from before leaving and resuming the same conversation", async () => {
    const initial = businessConversation("queued");
    const restored = businessConversation("confirmed");
    const delayed = deferred<AssistantConversation>();
    api.getCurrentAssistantConversation.mockResolvedValueOnce(initial);
    api.getAssistantConversation.mockReturnValueOnce(delayed.promise);
    api.createAssistantConversation.mockResolvedValueOnce(conversation({id: "new-conversation"}));
    api.resumeAssistantConversation.mockResolvedValueOnce(restored);
    const {result} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await waitFor(() => expect(result.current.loading).toBe(false));
    let read!: ReturnType<typeof result.current.refresh>;
    act(() => { read = result.current.refresh(); });
    await act(async () => { await result.current.createNew(); });
    await act(async () => { await result.current.resume(initial.id); });
    await act(async () => { delayed.resolve(initial); await read; });
    expect(result.current.conversation?.turns).toEqual(restored.turns);
  });

  it("opens for a first send without waiting for the history index or importing an old SSE turn", async () => {
    const initial = conversation();
    const created = conversation({id: "new-conversation", draft_version: 0});
    const history = deferred<{items: AssistantConversation[]}>();
    api.createAssistantConversation.mockResolvedValueOnce(created);
    const {result} = renderHook(() => useAssistantConversation({scope_kind: "home", scope_id: "home"}));
    await waitFor(() => expect(result.current.loading).toBe(false));
    let original!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => { original = result.current.beginTurn("旧轮次"); await original.draftCheckpoint; });
    const oldEvent = result.current.bindTurnEvents(original.conversationId, original.localTurnId);
    api.listAssistantConversations.mockReturnValueOnce(history.promise);
    let switched = false;
    let creating!: ReturnType<typeof result.current.createNew>;
    await act(async () => { creating = result.current.createNew(); void creating.then(() => { switched = true; }); });
    expect(switched).toBe(true);

    act(() => {
      oldEvent({type: "turn_started", turn_id: "old-turn", turn_state: "running", draft_version: 2});
      oldEvent({type: "text_delta", delta: "旧回复"});
    });
    expect(result.current.conversation?.turns).toEqual([]);
    let first!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => { first = result.current.beginTurn("新的第一条"); await first.draftCheckpoint; });
    await act(async () => { history.resolve({items: [initial, created]}); await creating; });
    expect(first.conversationId).toBe(created.id);
    expect(result.current.conversation?.turns.map(turn => turn.user_message)).toEqual(["新的第一条"]);
    expect(api.stopAssistantConversationTurn).not.toHaveBeenCalled();
  });

  it("authenticates the new conversation's empty references while the old reference read is still pending", async () => {
    const oldReference: AssistantSavedReference = {
      kind: "knowledge", knowledge_item_id: "old-knowledge", version: "1", label: "旧会话资料",
    };
    const original = conversation({selected_reference: oldReference});
    const created = conversation({id: "new-conversation", selected_reference: null, draft_version: 0});
    const oldRead = deferred<AssistantConversationReferenceState>();
    api.getCurrentAssistantConversation.mockResolvedValueOnce(original);
    api.createAssistantConversation.mockResolvedValueOnce(created);
    api.getAssistantConversationReference.mockImplementation((id: string) => id === original.id
      ? oldRead.promise : Promise.resolve({selected_reference: null, reference_version: 0, status: "ready", reason: null}));
    const wrapper = ({children}: {children: ReactNode}) => createElement(AssistantConversationProvider, null, children);
    const {result} = renderHook(() => ({
      state: useAssistantConversation({scope_kind: "home", scope_id: "home"}),
      references: useAssistantSelection(),
      status: useAssistantReferenceStatus(),
    }), {wrapper});
    await waitFor(() => expect(api.getAssistantConversationReference).toHaveBeenCalledWith(original.id));
    await act(async () => { await result.current.state.createNew(); });
    expect(result.current.references).toMatchObject({items: [], version: 0});
    expect(result.current.status.pending).toBe(false);
    await act(async () => { oldRead.resolve({selected_reference: oldReference, reference_version: 2, status: "ready", reason: null}); });
    expect(result.current.references).toMatchObject({items: [], version: 0});
    expect(api.saveAssistantConversationReference).not.toHaveBeenCalled();
  });

  it("does not let a refresh GET replace text typed after that read started", async () => {
    const initial = conversation({ draft_text: "旧服务端草稿" });
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    let resolveRead!: (value: AssistantConversation) => void;
    api.getAssistantConversation.mockReturnValue(new Promise((resolve) => { resolveRead = resolve; }));
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));

    let refresh!: Promise<AssistantConversation | null>;
    act(() => { refresh = result.current.refresh(); });
    act(() => result.current.setDraftText("刷新期间新写的草稿"));
    await act(async () => {
      resolveRead(conversation({ draft_text: "旧服务端草稿", draft_version: 2 }));
      await refresh;
    });

    expect(result.current.draftText).toBe("刷新期间新写的草稿");
    // conversation keeps the persisted snapshot; draftText owns newer local edits.
    expect(result.current.conversation?.draft_text).toBe("旧服务端草稿");
  });

  it("preserves an unsaved local draft even when refresh starts after the edit", async () => {
    const initial = conversation({ draft_text: "旧服务端草稿" });
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    act(() => result.current.setDraftText("尚未到自动保存时间的新草稿"));
    api.getAssistantConversation.mockResolvedValue(conversation({ draft_text: "旧服务端草稿", draft_version: 2 }));

    await act(async () => { await result.current.refresh(); });

    expect(result.current.draftText).toBe("尚未到自动保存时间的新草稿");
    expect(result.current.conversation?.draft_text).toBe("旧服务端草稿");
    expect(result.current.conversation?.draft_version).toBe(2);
  });

  it("does not let a failed restore read started after the failure wipe text typed while restore was pending", async () => {
    const initial = conversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    const restore = deferred<Awaited<ReturnType<typeof api.restoreUnpersistedAssistantTurnDraft>>>();
    api.restoreUnpersistedAssistantTurnDraft.mockReturnValue(restore.promise);
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let turn!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => { turn = result.current.beginTurn("提交中的原句"); await turn.draftCheckpoint; });

    let fail!: Promise<boolean>;
    act(() => { fail = result.current.failUnpersistedTurn(turn.conversationId, turn.localTurnId, "提交失败"); });
    act(() => result.current.setDraftText("恢复请求期间新写的草稿"));
    const staleRead = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValue(staleRead.promise);
    await act(async () => { restore.reject(new Error("恢复接口不可用")); await Promise.resolve(); });
    await waitFor(() => expect(api.getAssistantConversation).toHaveBeenCalledWith(initial.id));
    await act(async () => {
      staleRead.resolve(conversation({ draft_text: "提交中的原句", draft_version: 2 }));
      await fail;
    });

    expect(result.current.draftText).toBe("恢复请求期间新写的草稿");
    expect(result.current.error).toContain("恢复接口不可用");
  });

  it("drops only the failed optimistic turn when a successful restore races with a newer draft", async () => {
    const initial = conversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    const restore = deferred<{ status: "restored"; conversation: AssistantConversation }>();
    api.restoreUnpersistedAssistantTurnDraft.mockReturnValue(restore.promise);
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let turn!: ReturnType<typeof result.current.beginTurn>;
    await act(async () => { turn = result.current.beginTurn("提交失败后可恢复的原句"); await turn.draftCheckpoint; });

    let fail!: Promise<boolean>;
    act(() => { fail = result.current.failUnpersistedTurn(turn.conversationId, turn.localTurnId, "连接中断"); });
    act(() => result.current.setDraftText("恢复完成前写下的新内容"));
    await act(async () => {
      restore.resolve({ status: "restored", conversation: conversation({ draft_text: "提交失败后可恢复的原句", draft_version: 3 }) });
      await fail;
    });

    expect(result.current.draftText).toBe("恢复完成前写下的新内容");
    expect(result.current.conversation?.draft_text).toBe("提交失败后可恢复的原句");
    expect(result.current.conversation?.draft_version).toBe(3);
    expect(result.current.conversation?.turns).toHaveLength(0);
  });

  it("rechecks the draft epoch after an already-persisted receipt's follow-up GET", async () => {
    const initial = conversation();
    api.getCurrentAssistantConversation.mockResolvedValue(initial);
    const { result } = renderHook(() => useAssistantConversation({ scope_kind: "home", scope_id: "home" }));
    await waitFor(() => expect(result.current.conversation?.id).toBe(initial.id));
    let turn!: ReturnType<typeof result.current.beginTurn>;
    let stream!: ReturnType<typeof result.current.bindTurnEvents>;
    await act(async () => {
      turn = result.current.beginTurn("已持久化的原句");
      stream = result.current.bindTurnEvents(initial.id, turn.localTurnId);
      await turn.draftCheckpoint;
    });
    act(() => stream({ type: "turn_started", turn_id: "persisted-turn", turn_state: "running", draft_version: 2 }));
    api.restoreUnpersistedAssistantTurnDraft.mockResolvedValue({
      status: "already_persisted", conversation: conversation({ draft_version: 3,
        turns: [{ id: "persisted-turn", sequence: 1, user_message: "已持久化的原句", assistant_text: "", status: "running", events: [], result: null, created_at: initial.created_at, updated_at: initial.updated_at }] }),
    });
    const latest = deferred<AssistantConversation>();
    api.getAssistantConversation.mockReturnValue(latest.promise);

    let fail!: Promise<boolean>;
    act(() => { fail = result.current.failUnpersistedTurn(turn.conversationId, turn.localTurnId, "连接中断"); });
    await waitFor(() => expect(api.getAssistantConversation).toHaveBeenCalledWith(initial.id));
    act(() => result.current.setDraftText("二次读取期间新写的草稿"));
    act(() => stream({ type: "text_delta", delta: "保留的实时增量" }));
    await act(async () => {
      latest.resolve(conversation({ draft_text: "已持久化的原句", draft_version: 2,
        turns: [{ id: "persisted-turn", sequence: 1, user_message: "已持久化的原句", assistant_text: "", status: "running", events: [], result: null, created_at: initial.created_at, updated_at: initial.updated_at }] }));
      await fail;
    });

    expect(result.current.draftText).toBe("二次读取期间新写的草稿");
    expect(result.current.conversation?.draft_text).toBe("已持久化的原句");
    expect(result.current.conversation?.draft_version).toBe(3);
    expect(result.current.conversation?.turns.at(-1)?.assistant_text).toBe("保留的实时增量");
  });

  it("restores the persisted event timeline after reopening without replaying the stream", async () => {
    const scope = { scope_kind: "home" as const, scope_id: "home" };
    const persisted = conversation({
      updated_at: "2026-10-09T00:00:04Z",
      turns: [{
        id: "persisted-turn", sequence: 1, user_message: "检查当前作品", assistant_text: "已完成检查。",
        status: "completed", created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:04Z",
        events: [
          { type: "assistant_text", text: "我先读取当前作品。", at: "2026-10-09T00:00:01Z" },
          { type: "tool_start", tool_id: 1, label: "读取当前作品", at: "2026-10-09T00:00:02Z" },
          { type: "tool_end", tool_id: 1, label: "读取当前作品", ok: false, summary: "读取失败。", at: "2026-10-09T00:00:03Z",
            failure: { reason: "项目当前不可读。" } },
          { type: "agent_end", at: "2026-10-09T00:00:04Z" },
        ], result: null,
      }],
    });
    api.getCurrentAssistantConversation.mockResolvedValue(persisted);

    const first = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(first.result.current.conversation?.turns[0]?.events).toHaveLength(4));
    expect(first.result.current.conversation?.turns[0]?.events.map(event => event.type)).toEqual([
      "assistant_text", "tool_start", "tool_end", "agent_end",
    ]);
    expect(first.result.current.conversation?.turns[0]?.events[2]).toMatchObject({
      type: "tool_end", ok: false, failure: { reason: "项目当前不可读。" },
    });

    first.unmount();
    const reopened = renderHook(() => useAssistantConversation(scope));
    await waitFor(() => expect(reopened.result.current.conversation?.turns[0]?.id).toBe("persisted-turn"));
    expect(reopened.result.current.conversation?.turns[0]?.events.map(event => event.type)).toEqual([
      "assistant_text", "tool_start", "tool_end", "agent_end",
    ]);
    expect(api.getCurrentAssistantConversation).toHaveBeenCalledTimes(2);
  });
});
