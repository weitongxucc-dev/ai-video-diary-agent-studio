"use client";

import { useCallback, useContext, useEffect, useRef, useState } from "react";
import {
  createAssistantConversation,
  getAssistantConversation,
  getCurrentAssistantConversation,
  listAssistantConversations,
  restoreUnpersistedAssistantTurnDraft,
  resumeAssistantConversation,
  stopAssistantConversationTurn,
  updateAssistantConversation,
} from "@/lib/api";
import type {
  AssistantConversation,
  AssistantConversationScope,
  AssistantConversationTurn,
  AssistantGoalContinuation,
  AssistantStreamEvent,
  AssistantTaskTurnResult,
} from "@/lib/types";

import { AssistantConversationContext } from "./AssistantConversationContext";
import type { AssistantTurnContent } from "@/lib/types/assistant";
import { bindTurnContent, enqueueAssistantInput, promoteAssistantInput, readAssistantInput, withdrawAssistantInput } from "@/lib/api/assistant";
import { getCreationTaskScriptWindowRequest } from "@/lib/api/creation-tasks";
import { CreationPlanApiError } from "@/lib/api";
import {
  awaitsDraftWrite, forgetDraftWrite, readDraftWriteReceipt, rememberDraftWrite, type DraftWriteReceipt,
} from "@/lib/assistant-draft-recovery";
import type { AssistantInputReceipt, AssistantScriptWindowRequest } from "@/lib/types/assistant";
import { subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";

export function isAssistantCompactionTurn(turn: AssistantConversationTurn) {
  return turn.result?.kind === "context_compaction";
}

export function assistantRunningTurn(conversation?: AssistantConversation | null) {
  return [...(conversation?.turns ?? [])].reverse().find(turn => turn.status === "running" && !isAssistantCompactionTurn(turn));
}

export function assistantLatestWorkTurn(conversation?: AssistantConversation | null) {
  return [...(conversation?.turns ?? [])].reverse().find(turn => turn.result?.kind !== "task_progress" && !isAssistantCompactionTurn(turn));
}

export function assistantTaskTurnResult(turn: AssistantConversationTurn) {
  return turn.result?.kind === "task_turn" ? turn.result as AssistantTaskTurnResult : null;
}

export function assistantTurnScriptWindowRequest(turn: AssistantConversationTurn, expectedTaskId?: string) {
  const response = assistantTaskTurnResult(turn)?.response;
  const window = response?.script_window_request;
  if (!window) return null;
  const goal = turn.result?.goal_continuation;
  const taskId = expectedTaskId ?? (goal && typeof goal === "object" && "task_id" in goal && typeof goal.task_id === "string" ? goal.task_id : undefined);
  if (taskId && window.task_id !== taskId) return null;
  if (response.input_id !== undefined && response.input_id !== (window.input_id ?? null)) return null;
  if (response.input_turn_id !== undefined && response.input_turn_id !== (window.input_turn_id ?? null)) return null;
  return window;
}
export function assistantScriptWindowReadKey(conversationId: string, turn: AssistantConversationTurn) {
  const window = assistantTurnScriptWindowRequest(turn);
  return JSON.stringify([conversationId, turn.id, window?.task_id, window?.operation, window?.request_id, window?.script_id, window?.input_id, window?.input_turn_id]);
}
function scriptWindowUnknown(window: AssistantScriptWindowRequest | null) {
  if (!window || window.status === "saved" || window.status === "confirmed") return false;
  return window.status === "unknown" || window.submission_effect === "unknown" || window.failure?.submission_effect === "unknown"
    || window.status === "failed" && window.submission_effect !== "rejected" && window.submission_effect !== "not_submitted";
}
async function readScriptWindow(turn: AssistantConversationTurn): Promise<AssistantScriptWindowRequest> {
  const window = assistantTurnScriptWindowRequest(turn)!;
  if (window.operation !== "start" && !window.script_id) throw new Error("原窗口请求缺少稿件定位，保留原 UUID，未重复提交。");
  const receipt = await getCreationTaskScriptWindowRequest(window.task_id, window.request_id,
    window.operation === "start" ? { operation: "start" } : { operation: window.operation, script_id: window.script_id! });
  if (receipt.task_id !== window.task_id || receipt.request_id !== window.request_id
      || (window.script_id && receipt.script_id !== window.script_id)) throw new Error("窗口回执与原请求定位不符，原结果保留。");
  if (receipt.status === "saved" || receipt.status === "confirmed") {
    if (receipt.status !== (window.operation === "confirm" ? "confirmed" : "saved")) throw new Error("窗口回执与原操作不符，原结果保留。");
    return { ...window, status: receipt.status, script_id: receipt.script_id, updated_at: receipt.updated_at,
      total_count: receipt.total_count, affected_section_ids: receipt.status === "saved" ? receipt.affected_section_ids : undefined,
      submission_effect: null, failure: null };
  }
  if (receipt.operation !== window.operation) throw new Error("窗口回执与原操作不符，原结果保留。");
  if (receipt.status === "failed") {
    const detail = receipt.error_detail;
    const fields = detail && typeof detail === "object" ? detail as Record<string, unknown> : {};
    return { ...window, status: receipt.status, submission_effect: receipt.submission_effect, failure: { ...window.failure,
      reason: typeof detail === "string" ? detail : typeof fields.reason === "string" ? fields.reason : receipt.message,
      ...(typeof fields.impact === "string" ? { impact: fields.impact } : {}),
      ...(typeof fields.repair_action === "string" ? { repair_action: fields.repair_action } : {}), submission_effect: "unknown" } };
  }
  return { ...window, status: receipt.status, submission_effect: receipt.submission_effect };
}
const settledBusinessStatuses = new Set(["confirmed", "rejected", "cancelled", "failed", "stale", "stopped", "expired"]);
const activeGoalStatuses = new Set(["running", "waiting_result", "waiting_adoption", "waiting_identity", "waiting_unknown"]);

export function assistantTurnGoalRefreshState(turn: AssistantConversationTurn) {
  const goal = turn.result?.goal_continuation;
  if (!goal || typeof goal !== "object") return null;
  const value = goal as Record<string, unknown>;
  if (value.original_turn_id !== turn.id || typeof value.status !== "string"
    || typeof value.current_turn_id !== "string" || typeof value.conversation_id !== "string"
    || typeof value.workspace_id !== "string" || typeof value.task_id !== "string") return null;
  const checkpoint = value.completed_output_checkpoint && typeof value.completed_output_checkpoint === "object"
    ? value.completed_output_checkpoint as Record<string, unknown> : null;
  const completedOutput = checkpoint?.status === "completed" && checkpoint.scope === "production_and_output_observation"
    && [checkpoint.job_id, checkpoint.observation_job_id, checkpoint.timeline_version_id, checkpoint.sha256, checkpoint.measurement_scope]
      .every(field => typeof field === "string" && field.length > 0)
    && Array.isArray(checkpoint.unavailable) && checkpoint.unavailable.every(item => item && typeof item === "object"
      && typeof item.scope === "string" && typeof item.reason === "string")
    ? checkpoint as AssistantGoalContinuation["completed_output_checkpoint"] : undefined;
  const production = value.production_result && typeof value.production_result === "object"
    ? value.production_result as Record<string, unknown> : null;
  const productionResult = production?.scope === "production" && ["succeeded", "failed"].includes(String(production.status))
    && typeof production.job_id === "string" && production.job_id.length > 0
    && (production.timeline_version_id === null || typeof production.timeline_version_id === "string")
    && typeof production.video_ready === "boolean"
    ? production as AssistantGoalContinuation["production_result"] : undefined;
  return {
    original_turn_id: turn.id, task_id: value.task_id,
    status: value.status, current_turn_id: value.current_turn_id,
    conversation_id: value.conversation_id, workspace_id: value.workspace_id,
    ...(typeof value.waiting_reason === "string" ? {waiting_reason: value.waiting_reason} : {}),
    ...(Array.isArray(value.unfinished_steps) && value.unfinished_steps.every(step => typeof step === "string")
      ? {unfinished_steps: value.unfinished_steps as string[]} : {}),
    ...(completedOutput ? {completed_output_checkpoint: completedOutput} : {}),
    ...(productionResult ? {production_result: productionResult} : {}),
  } satisfies AssistantGoalContinuation;
}

const explicitRenderWait = "await_explicit_render_after_device_refusal";

export function assistantSavedEditDeviceState(conversation: AssistantConversation, turn: AssistantConversationTurn) {
  const goal = assistantTurnGoalRefreshState(turn);
  const savedGoal = turn.result?.goal_continuation;
  const version = turn.result?.awaiting_device_for_edit;
  if (conversation.scope_kind !== "task" || turn.status !== "completed" || turn.result?.kind !== "task_turn"
      || !turn.user_message.trim() || !goal || typeof version !== "string" || !version
      || !savedGoal || typeof savedGoal !== "object" || !("awaiting_device_for_edit" in savedGoal)
      || savedGoal.awaiting_device_for_edit !== version
      || goal.current_turn_id !== turn.id || goal.conversation_id !== conversation.id
      || goal.workspace_id !== conversation.workspace_id || goal.task_id !== conversation.scope_id) return null;
  if (goal.status === "waiting_result" && goal.waiting_reason === "await_render_device_preparation") return "waiting";
  if (goal.status === "waiting_result" && goal.waiting_reason === "continue_after_real_adoption") return "ready";
  if (goal.status === "waiting_result" && goal.waiting_reason === explicitRenderWait) return "explicit";
  if (goal.status === "invalidated" && goal.waiting_reason === "user_stopped") return "stopped";
  return null;
}

export function assistantConversationGoal(conversation: AssistantConversation | null) {
  if (!conversation) return null;
  const root = [...conversation.turns].reverse().find(turn => turn.result?.kind !== "task_progress" && turn.user_message.trim() !== "");
  if (!root) return null;
  const goal = assistantTurnGoalRefreshState(root);
  if (!goal || goal.conversation_id !== conversation.id || goal.workspace_id !== conversation.workspace_id) return null;
  const turns = conversation.turns.filter(turn => turn.id === root.id || turn.events.some(event =>
    event.type === "goal_continuation_started" && event.original_turn_id === root.id));
  return {root, goal, turns};
}

export function assistantTurnHasUnknownRequest(turn: AssistantConversationTurn, taskId?: string) {
  const result = assistantTaskTurnResult(turn);
  if (scriptWindowUnknown(assistantTurnScriptWindowRequest(turn, taskId))) return true;
  if (result?.response?.segment_revision?.failure?.submission_effect === 'unknown'
      || result?.response?.timeline_restore?.failure?.submission_effect === 'unknown'
      || result?.response?.timeline_restore?.receipt?.status === 'result_unknown') return true;
  if (result?.continuation && settledBusinessStatuses.has(result.continuation.status)) return false;
  return result?.continuation?.status === "unknown" || result?.response?.edit_request?.status === "unknown"
    || result?.response?.script_tool?.status === "unknown";
}

export function assistantTurnMediaEditAuthorizationRefused(turn: AssistantConversationTurn) {
  const result = turn.result;
  return turn.status === "failed" && result?.kind === "failure" && result.failure_cause === "edit_media_authorization_rejected"
    && (result.submission_effect == null || result.submission_effect === "rejected")
    && !turn.events.some(event => event.type === "unknown" || event.type === "tool_end" && event.failure?.submission_effect === "unknown");
}

export function assistantTurnBudgetBlocked(turn: AssistantConversationTurn) {
  return turn.status === "failed" && turn.result?.kind === "failure" && turn.result.failure_cause === "model_budget_blocked";
}

function blocksTaskDraftRestoration(turn: AssistantConversationTurn, taskId: string) {
  const result = turn.result;
  const actions = result?.goal_business_actions;
  // The host records accepted production on the consuming turn before the model
  // can fail. A receipt from an appended input belongs to that input alone.
  return (Array.isArray(actions) && actions.some(action => action?.kind === "execution_status"
    && typeof action.id === "string" && action.id && action.input_id == null))
    || result?.submission_effect === "unknown"
    || ["api_shutdown", "api_restarted", "goal_runner_interrupted"].includes(String(result?.reason))
    || (result?.continuation && typeof result.continuation === "object" && "status" in result.continuation
      && result.continuation.status === "unknown")
    || assistantTurnHasUnknownRequest(turn, taskId)
    || turn.events.some(event => event.type === "tool_end" && event.failure?.submission_effect === "unknown");
}

export function assistantTurnNeedsResultRefresh(turn: AssistantConversationTurn, taskId?: string) {
  if (turn.status === "stopped") return false;
  const original=assistantTaskTurnResult(turn)?.response;
  if (assistantTurnHasUnknownRequest(turn, taskId) || original?.segment_revision?.revision
      && ['queued','running','interrupted'].includes(original.segment_revision.revision.status)) return true;
  const goal = assistantTurnGoalRefreshState(turn);
  if (goal) return activeGoalStatuses.has(goal.status) && goal.waiting_reason !== explicitRenderWait;
  if (turn.status === "running") return true;
  const result = assistantTaskTurnResult(turn);
  if (!result) return false;
  const continuation = result.continuation;
  if (continuation && settledBusinessStatuses.has(continuation.status)) return false;
  const response = result.response;
  return assistantTurnHasUnknownRequest(turn, taskId) || continuation?.actionable === true
    || Boolean(response?.media_job && ["queued", "running"].includes(response.media_job.status))
    || Boolean(response?.execution_status?.job && ["queued", "running", "interrupted"].includes(response.execution_status.job.status))
    || Boolean(response?.segment_revision?.revision && ["queued", "running", "interrupted"].includes(response.segment_revision.revision.status))
    || (!continuation && response?.edit_preview?.proposal.status === "proposed");
}

function assistantConversationRefreshTurns(conversation: AssistantConversation | null) {
  if (!conversation) return [];
  const taskId = conversation.scope_kind === "task" ? conversation.scope_id : undefined;
  const latestUser = [...conversation.turns].reverse().find(turn => turn.result?.kind !== "task_progress" && turn.user_message.trim() !== "");
  if (latestUser?.result?.goal_continuation) {
    const goal = assistantTurnGoalRefreshState(latestUser);
    if (!goal || goal.conversation_id !== conversation.id || goal.workspace_id !== conversation.workspace_id
      || !assistantTurnNeedsResultRefresh(latestUser, taskId)) return [];
    // A root may remain completed while the driver claims its next child.
    // Keep that root observable without reviving older goals in this history.
    return conversation.turns.filter(turn => turn.id === latestUser.id || turn.id === goal.current_turn_id)
      .filter(turn => assistantTurnNeedsResultRefresh(turn, taskId));
  }
  const latest = assistantLatestWorkTurn(conversation);
  return latest && assistantTurnNeedsResultRefresh(latest, taskId) ? [latest] : [];
}

function hasNewConversationInput(current: AssistantConversation, fresh: AssistantConversation) {
  const turnIds = new Set(current.turns.map(turn => turn.id));
  const inputIds = new Set(current.turns.flatMap(turn =>
    turn.events.flatMap(event => event.type === "assistant_input" ? [event.input_id] : [])));
  return fresh.turns.some(turn => (turn.user_message.trim() !== "" && !turnIds.has(turn.id))
    || turn.events.some(event => event.type === "assistant_input" && !inputIds.has(event.input_id)));
}

function localTurn(message: string): AssistantConversationTurn {
  const now = new Date().toISOString();
  return {
    id: `pending-${crypto.randomUUID()}`, sequence: 0, user_message: message,
    assistant_text: "", status: "running", events: [], result: null, created_at: now, updated_at: now,
  };
}

function draftRevisionFor(revisions: Map<string, number>, conversationId: string): number {
  return revisions.get(conversationId) ?? 0;
}

function advanceDraftRevision(revisions: Map<string, number>, conversationId: string): number {
  const next = draftRevisionFor(revisions, conversationId) + 1;
  revisions.set(conversationId, next);
  return next;
}

type PendingDraft = {
  conversation: AssistantConversation;
  version: number;
  text: string;
  memberEpoch: number;
  append: PendingAssistantInput | null;
};

type PendingAssistantInput = { requestId: string; turnId: string; expectedDraftVersion?: number };

function assistantInputStorageKey(conversation: AssistantConversation) {
  // Conversation IDs are issued and returned only in the authenticated member's scope.
  return "ai-video-diary.assistant-pending-input.v1:" + JSON.stringify([
    conversation.workspace_id, conversation.scope_kind, conversation.scope_id, conversation.id,
  ]);
}

function readPendingAssistantInput(key: string): PendingAssistantInput | null {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? "null");
    if (typeof value?.requestId !== "string" || typeof value?.turnId !== "string") return null;
    return {
      requestId: value.requestId,
      turnId: value.turnId,
      expectedDraftVersion: Number.isSafeInteger(value.expectedDraftVersion) && value.expectedDraftVersion >= 0
        ? value.expectedDraftVersion : undefined,
    };
  } catch {
    return null;
  }
}

export function useScopedAssistantConversation(scope: AssistantConversationScope, referenceBusy?: { readonly current: boolean }) {
  const { scope_kind: scopeKind, scope_id: scopeId } = scope;
  const scopeKey = `${scopeKind}:${scopeId}`;
  const activeScopeKey = useRef<string | null>(scopeKey);
  activeScopeKey.current = scopeKey;
  const matchesScope = useCallback((value: AssistantConversation | null | undefined) => Boolean(
    value && ((scopeKind === "home" && scopeId === "home") || value.scope_kind === scopeKind && (value.scope_id === scopeId
      || (scopeKind === "material" && scopeId === "library"))),
  ), [scopeKind, scopeId]);
  const [conversation, setConversation] = useState<AssistantConversation | null>(null);
  const conversationRef = useRef<AssistantConversation | null>(null);
  const [conversations, setConversations] = useState<AssistantConversation[]>([]);
  const [draftText, setDraftTextState] = useState("");
  const draftValue = useRef("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [failedLoadScope, setFailedLoadScope] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const reloadCurrentConversation = useCallback(() => setLoadAttempt(attempt => attempt + 1), []);
  const [scriptWindowReadErrors, setScriptWindowReadErrors] = useState<Record<string, string>>({});
  const historyScrollPositions = useRef(new Map<string, number>());
  const historyExpandedDetails = useRef(new Map<string, Map<string, boolean>>());
  const historyFollowBottom = useRef(new Map<string, boolean>());
  const draftTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const draftQueue = useRef<Promise<unknown>>(Promise.resolve());
  const sendingInputs = useRef(new Set<string>());
  const [inputRecovery, setInputRecovery] = useState<{key: string; state: "pending" | "reading" | "unconfirmed" | "unavailable"} | null>(null);
  const revision = useRef(0);
  const loadedScope = useRef<string | null>(null);
  const streamRevision = useRef(0);
  const readRevision = useRef(0);
  const listRevision = useRef(0);
  const loadEpoch = useRef(0);
  const memberEpoch = useRef(0);
  useEffect(() => subscribeLocalMemberTokenChanges(() => { memberEpoch.current += 1; }), []);
  const activeReads = useRef({ epoch: 0, count: 0 });
  const [businessRefreshPaused, setBusinessRefreshPaused] = useState(false);
  const [businessRefreshWake, setBusinessRefreshWake] = useState(0);
  const navigationQueue = useRef<Promise<unknown>>(Promise.resolve());
  const navigationRevision = useRef(0);
  const renameRevision = useRef(0);
  const draftVersionByConversation = useRef(new Map<string, number>());
  const draftRevisionByConversation = useRef(new Map<string, number>());
  const pendingDrafts = useRef(new Map<string, PendingDraft>());
  const draftWrites = useRef(new Map<string, { draft: PendingDraft; receipt: DraftWriteReceipt; unknown: boolean }>());
  // Only a turn begun synchronously by this send can consume the temporary default.
  const implicitSelection = useRef<(() => void) | undefined>(undefined);
  const sendWithImplicitSelection = useCallback((send: () => Promise<void>, confirm: () => void) => {
    implicitSelection.current = confirm;
    try { return send(); }
    finally { implicitSelection.current = undefined; }
  }, []);
  const localTurnRecovery = useRef(new Map<string, {
    confirmModel?: () => void;
    conversationId: string;
    userMessage: string;
    draftRevision: number;
    persistedTurnId: string | null;
    clientRequestId: string;
    initialDraftVersion: number;
    expectedDraftVersion: number | null;
    navigationRevision: number;
  }>());

  const replace = useCallback((next: AssistantConversation | null) => {
    if (conversationRef.current?.id !== next?.id) {
      setScriptWindowReadErrors({});
      const key = next ? assistantInputStorageKey(next) : null;
      setInputRecovery(key && readPendingAssistantInput(key) ? {key, state: "pending"} : null);
    }
    conversationRef.current = next;
    setConversation(next);
  }, []);

  const persistDraftValue = useCallback(async (conversationId: string, text: string, draft?: PendingDraft, expectedVersion = draft?.version) => {
    const current = conversationRef.current;
    const knownVersion = expectedVersion ?? draftVersionByConversation.current.get(conversationId)
      ?? (current?.id === conversationId ? current.draft_version : 0);
    const previous = draftWrites.current.get(conversationId);
    const after = previous?.receipt.version === knownVersion ? previous.receipt.id : undefined;
    const write = draft ? { draft, receipt: rememberDraftWrite(draft.conversation, knownVersion, after), unknown: false } : undefined;
    if (write) draftWrites.current.set(conversationId, write);
    const payload = { draft_text: text, expected_draft_version: knownVersion };
    let updated: AssistantConversation;
    try {
      updated = write ? await updateAssistantConversation(conversationId, {
        ...payload, draft_write_id: write.receipt.id, after_draft_write_id: after,
      }, { keepalive: true }) : await updateAssistantConversation(conversationId, payload);
      if (write) forgetDraftWrite(write.draft.conversation, write.receipt);
    } catch (cause) {
      if (write && !(cause instanceof CreationPlanApiError && cause.status >= 400 && cause.status < 500)) {
        write.unknown = true;
      } else if (write) {
        forgetDraftWrite(write.draft.conversation, write.receipt);
      }
      throw cause;
    } finally {
      if (write && !write.unknown && draftWrites.current.get(conversationId) === write) {
        draftWrites.current.delete(conversationId);
      }
    }
    const saved = pendingDrafts.current.get(conversationId);
    if (saved && updated.draft_version > saved.version) {
      if (updated.draft_text === saved.text) pendingDrafts.current.delete(conversationId);
      else pendingDrafts.current.set(conversationId, { ...saved, version: updated.draft_version });
    }
    const latestVersion = Math.max(updated.draft_version, draftVersionByConversation.current.get(conversationId) ?? 0);
    draftVersionByConversation.current.set(conversationId, latestVersion);
    const latest = conversationRef.current;
    if (latest?.id === conversationId && updated.draft_version === latestVersion) {
      if (draftValue.current === updated.draft_text) setDraftError(null);
      replace({
        ...latest,
        draft_text: updated.draft_text,
        draft_version: updated.draft_version,
        draft_write_id: updated.draft_write_id,
        updated_at: updated.updated_at,
      });
    }
    return updated;
  }, [replace]);

  const reportDraftError = useCallback((id: string, text: string, cause: unknown) => {
    if (conversationRef.current?.id === id && activeScopeKey.current === scopeKey && draftValue.current === text) {
      const conflict = cause instanceof CreationPlanApiError && cause.code === "assistant_draft_conflict";
      setDraftError(conflict ? "草稿未保存，当前文字仍在输入框。请核对对话中的草稿后再试。"
        : "草稿未保存，文字仍在输入框。继续编辑可重新保存。");
    }
  }, [scopeKey]);

  const saveDraftValue = useCallback((id: string, text: string) => {
    const save = draftQueue.current.catch(() => undefined).then(() => {
      const pending = pendingDrafts.current.get(id);
      return persistDraftValue(id, text, pending?.text === text ? pending : undefined);
    });
    draftQueue.current = save;
    return save.catch(cause => {
      reportDraftError(id, text, cause);
      throw cause;
    });
  }, [persistDraftValue, reportDraftError]);

  const saveEditedDraft = useCallback((id: string, text: string, leaving = false) => {
    const save = async () => {
      const pending = pendingDrafts.current.get(id);
      const writing = draftWrites.current.get(id);
      if (pending?.text !== text || pending.memberEpoch !== memberEpoch.current
          || (writing?.draft.text === text && !writing.unknown)) return;
      const epoch = loadEpoch.current;
      const sameConversation = (conversation: AssistantConversation | null) =>
        conversation?.id === id && conversation.workspace_id === pending.conversation.workspace_id
        && conversation.scope_kind === pending.conversation.scope_kind && conversation.scope_id === pending.conversation.scope_id;
      const ownsDraft = () => loadEpoch.current === epoch && activeScopeKey.current === scopeKey
        && memberEpoch.current === pending.memberEpoch && sameConversation(conversationRef.current)
        && pendingDrafts.current.get(id) === pending && draftValue.current === text;
      try {
        return await persistDraftValue(id, text, pending);
      } catch (cause) {
        if (!(cause instanceof CreationPlanApiError) || cause.status !== 409 || cause.code !== "assistant_draft_conflict") throw cause;
        const append = pending.append;
        if (!ownsDraft()) return;
        if (!append || append.expectedDraftVersion !== pending.version) throw cause;
        const fresh = await getAssistantConversation(id).catch(() => null);
        if (!ownsDraft()) return;
        // The original append owns exactly one draft version. Anything newer
        // may be another edit, even if the server's latest draft is empty.
        if (!fresh || !sameConversation(fresh) || fresh.draft_text !== "" || fresh.draft_version !== pending.version + 1
            || (draftVersionByConversation.current.get(id) ?? 0) > fresh.draft_version
            || !fresh.turns.find(turn => turn.id === append.turnId)?.events.some(event =>
              event.type === "assistant_input" && event.input_id === append.requestId && event.target_turn_id === append.turnId)) {
          throw cause;
        }
        return persistDraftValue(id, text, pending, fresh.draft_version);
      }
    };
    // Start the final PATCH while this page still owns the input and session.
    // An older outstanding save can win only through its exact CAS receipt.
    const operation = leaving ? Promise.resolve(save()) : draftQueue.current.catch(() => undefined).then(save);
    draftQueue.current = leaving ? Promise.allSettled([draftQueue.current, operation]) : operation;
    void operation.catch(cause => reportDraftError(id, text, cause));
  }, [persistDraftValue, reportDraftError, scopeKey]);

  const recoverDraft = useCallback(async (current: AssistantConversation, ownsView: () => boolean) => {
    const receipt = readDraftWriteReceipt(current);
    if (!receipt) return current;
    let latest = current;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 1400);
    try {
      for (const delay of [80, 160, 320, 640]) {
        if (!ownsView() || !awaitsDraftWrite(latest, receipt)) break;
        await new Promise(resolve => setTimeout(resolve, delay));
        if (!ownsView()) break;
        const saved = await getAssistantConversation(current.id, controller.signal);
        if (!ownsView()) break;
        if (saved.draft_version >= latest.draft_version) latest = saved;
      }
    } catch {
      // Keep the last server snapshot; an unconfirmed receipt is never replayed.
    } finally {
      clearTimeout(timeout);
    }
    if (!awaitsDraftWrite(latest, receipt)) forgetDraftWrite(current, receipt);
    else if (ownsView()) setDraftError("上次离开前的草稿保存未确认。当前显示已保存的草稿。");
    return latest;
  }, []);

  const restoreSubmittedDraft = useCallback(async (conversationId: string, turnId: string, saved?: AssistantConversation) => {
    const recovery = [...localTurnRecovery.current.values()].find(item =>
      item.conversationId === conversationId && item.persistedTurnId === turnId);
    const current = conversationRef.current;
    if (!recovery || !current || current.id !== conversationId || !matchesScope(current)) return;
    const canRestore = () => activeScopeKey.current === scopeKey && conversationRef.current?.id === conversationId
      && draftValue.current === "" && conversationRef.current.draft_text === ""
      && recovery.navigationRevision === navigationRevision.current
      && draftRevisionFor(draftRevisionByConversation.current, conversationId) === recovery.draftRevision;
    if (!canRestore()) return;
    if (current.scope_kind === "task") {
      // The stream's turn ID is bound to this request by turn_started. Its terminal
      // event can arrive before the client has read the same turn's business receipt.
      const fresh = saved ?? await getAssistantConversation(conversationId).catch(() => null);
      if (!fresh || !canRestore() || fresh.id !== conversationId || fresh.workspace_id !== current.workspace_id
        || !matchesScope(fresh) || fresh.draft_text !== "" || recovery.expectedDraftVersion === null
        || fresh.draft_version !== recovery.expectedDraftVersion + 1
        || (draftVersionByConversation.current.get(conversationId) ?? 0) > fresh.draft_version) return;
      const original = fresh.turns.find(turn => turn.id === turnId);
      const live = conversationRef.current?.turns.find(turn => turn.id === turnId);
      if (!original || (original.status !== "failed" && original.status !== "stopped") || !original.result
        || blocksTaskDraftRestoration(original, current.scope_id)
        || (live && blocksTaskDraftRestoration(live, current.scope_id))) return;
      draftVersionByConversation.current.set(conversationId, fresh.draft_version);
    } else {
      const original = current.turns.find(turn => turn.id === turnId);
      if (original && assistantTurnHasUnknownRequest(original)) return;
    }
    const taskDraft = current.scope_kind === "task";
    const expectedVersion = draftVersionByConversation.current.get(conversationId) ?? current.draft_version;
    const restoredRevision = advanceDraftRevision(draftRevisionByConversation.current, conversationId);
    const stillOwnsDraft = () => activeScopeKey.current === scopeKey
      && conversationRef.current?.id === conversationId
      && navigationRevision.current === recovery.navigationRevision
      && draftRevisionFor(draftRevisionByConversation.current, conversationId) === restoredRevision
      && draftValue.current === (taskDraft ? "" : recovery.userMessage);
    const showDraft = (text: string) => {
      revision.current += 1;
      draftValue.current = text;
      setDraftTextState(text);
    };
    const adoptNewerDraft = (fresh: AssistantConversation) => {
      const latest = conversationRef.current;
      if (!stillOwnsDraft() || !latest || fresh.id !== latest.id || fresh.workspace_id !== latest.workspace_id
        || !matchesScope(fresh) || fresh.draft_version <= expectedVersion
        || fresh.draft_version < (draftVersionByConversation.current.get(conversationId) ?? 0)) return;
      draftVersionByConversation.current.set(conversationId, fresh.draft_version);
      advanceDraftRevision(draftRevisionByConversation.current, conversationId);
      showDraft(fresh.draft_text);
      const knownTurns = new Set(latest.turns.map(turn => turn.id));
      replace({ ...latest, draft_text: fresh.draft_text, draft_version: fresh.draft_version,
        draft_write_id: fresh.draft_write_id, turns: [...latest.turns, ...fresh.turns.filter(turn => !knownTurns.has(turn.id))] });
    };
    // A task draft becomes sendable only after the same-version recovery commits.
    if (!taskDraft) showDraft(recovery.userMessage);
    const save = draftQueue.current.catch(() => undefined).then(async () => {
      if (!stillOwnsDraft()) return;
      const beforeWrite = conversationRef.current;
      if ((draftVersionByConversation.current.get(conversationId) ?? expectedVersion) > expectedVersion) {
        if (beforeWrite) adoptNewerDraft(beforeWrite);
        return;
      }
      const saved = await persistDraftValue(conversationId, recovery.userMessage, undefined, expectedVersion);
      const latest = conversationRef.current;
      if (!stillOwnsDraft() || !latest) return;
      if (saved.draft_version < latest.draft_version) adoptNewerDraft(latest);
      else if (taskDraft) showDraft(saved.draft_text);
    });
    draftQueue.current = save;
    void save.catch(async cause => {
      if (!stillOwnsDraft()) return;
      setError(cause instanceof Error ? cause.message : "原要求的草稿恢复未能确认。");
      // A rejected CAS can mean another client saved a newer server draft.
      // Read it once, without retrying this rejected restoration over it.
      try {
        const fresh = await getAssistantConversation(conversationId);
        adoptNewerDraft(fresh);
      } catch (readCause) {
        if (stillOwnsDraft()) setError(`${cause instanceof Error ? cause.message : "草稿没有确认保存。"}；服务器草稿也未能回读：${readCause instanceof Error ? readCause.message : "读取失败"}`);
      }
    });
  }, [matchesScope, persistDraftValue, replace, scopeKey]);

  const flushDraft = useCallback(async () => {
    if (draftTimer.current) {
      clearTimeout(draftTimer.current);
      draftTimer.current = null;
    }
    revision.current += 1;
    const current = conversationRef.current;
    if (!current) return;
    await draftQueue.current.catch(() => undefined);
    const latest = conversationRef.current;
    const text = draftValue.current;
    if (latest?.id !== current.id) return;
    if (latest.draft_text === text) return latest;
    const recoveryOwnsEmptyDraft = text === "" && [...localTurnRecovery.current.values()].some((turn) =>
      turn.conversationId === current.id
        && turn.persistedTurnId === null
        && draftRevisionFor(draftRevisionByConversation.current, current.id) === turn.draftRevision);
    if (!recoveryOwnsEmptyDraft) return saveDraftValue(current.id, text);
  }, [saveDraftValue]);

  const loadList = useCallback(async (scopeArg?: AssistantConversationScope) => {
    const requestedScope = scopeArg ?? { scope_kind: scopeKind, scope_id: scopeId };
    const requestedKey = `${requestedScope.scope_kind}:${requestedScope.scope_id}`;
    const epoch = loadEpoch.current;
    const list = ++listRevision.current;
    const result = await listAssistantConversations(requestedScope);
    if (activeScopeKey.current === requestedKey && loadEpoch.current === epoch && listRevision.current === list) {
      setConversations(result.items);
    }
    return result.items;
  }, [scopeKind, scopeId]);

  const refresh = useCallback(async (windowTurnId?: string, onlyNewInput = false, companion = false) => {
    const current = conversationRef.current;
    if (!current) return null;
    const read = ++readRevision.current;
    const epoch = loadEpoch.current;
    const observedStreamRevision = streamRevision.current;
    const observedRevision = revision.current;
    const observedDraftRevision = draftRevisionFor(draftRevisionByConversation.current, current.id);
    const hasUnpersistedDraft = draftValue.current !== current.draft_text;
    if (activeReads.current.epoch !== epoch) activeReads.current = {epoch, count: 0};
    const reads = activeReads.current;
    reads.count += 1;
    try {
      // A paired phone can explicitly start a fresh home. Poll the current
      // home instead of polling both histories, and never leave a local edit.
      const canFollowHome = () => companion && scopeKey === "home:home"
        && current.scope_kind === "home" && current.scope_id === "home"
        && !current.selected_reference && !referenceBusy?.current
        && !draftValue.current && !current.draft_text && !pendingDrafts.current.has(current.id)
        && !draftWrites.current.has(current.id) && !sendingInputs.current.has(current.id)
        && !readPendingAssistantInput(assistantInputStorageKey(current))
        && !current.turns.some(turn => turn.status === "running");
      const followHome = canFollowHome();
      let fresh = followHome
        ? await getCurrentAssistantConversation({ scope_kind: "home", scope_id: "home" })
        : await getAssistantConversation(current.id);
      if (followHome && fresh.id !== current.id) {
        if (fresh.workspace_id !== current.workspace_id || fresh.scope_kind !== "home" || fresh.scope_id !== "home"
          || activeScopeKey.current !== scopeKey || loadEpoch.current !== epoch || readRevision.current !== read
          || conversationRef.current !== current || streamRevision.current !== observedStreamRevision
          || revision.current !== observedRevision || document.visibilityState !== "visible" || !canFollowHome()) return null;
        ++navigationRevision.current;
        ++loadEpoch.current;
        advanceDraftRevision(draftRevisionByConversation.current, fresh.id);
        draftVersionByConversation.current.set(fresh.id, fresh.draft_version);
        draftValue.current = fresh.draft_text;
        setDraftTextState(fresh.draft_text);
        setError(null);
        setDraftError(null);
        replace(fresh);
        setConversations(items => [fresh, ...items.filter(item => item.id !== fresh.id)]);
        return fresh;
      }
      if (fresh.id !== current.id || fresh.workspace_id !== current.workspace_id) return null;
      if (onlyNewInput && !hasNewConversationInput(current, fresh)) return null;
      const windowTurns = (windowTurnId ? fresh.turns.filter(turn => turn.id === windowTurnId) : assistantConversationRefreshTurns(fresh))
        .filter(turn => assistantTurnScriptWindowRequest(turn, fresh.scope_kind === "task" ? fresh.scope_id : undefined) !== null);
      const windowErrors: Record<string, string | null> = {};
      if (windowTurns.length && activeScopeKey.current === scopeKey && loadEpoch.current === epoch
          && conversationRef.current?.id === fresh.id && matchesScope(fresh)) {
        const bindings = new Map(windowTurns.map(turn => {
          const live = conversationRef.current?.turns.find(item => item.id === turn.id);
          return [turn.id, live ? assistantScriptWindowReadKey(fresh.id, live) : null];
        }));
        const receipts = await Promise.allSettled(windowTurns.map(turn => readScriptWindow(turn)));
        if (activeScopeKey.current !== scopeKey || loadEpoch.current !== epoch || conversationRef.current?.id !== fresh.id || !matchesScope(fresh)) return null;
        if (streamRevision.current !== observedStreamRevision) return conversationRef.current;
        const updates = new Map<string, AssistantScriptWindowRequest>();
        const preserved = new Map<string, AssistantConversationTurn>();
        windowTurns.forEach((turn, index) => {
          const key = assistantScriptWindowReadKey(fresh.id, turn);
          const live = conversationRef.current?.turns.find(item => item.id === turn.id);
          const liveWindow = live && assistantTurnScriptWindowRequest(live);
          if (live && bindings.get(turn.id) !== assistantScriptWindowReadKey(fresh.id, live)) {
            preserved.set(turn.id, live); return;
          }
          const receipt = receipts[index];
          if (receipt.status === "fulfilled") { updates.set(turn.id, receipt.value); windowErrors[key] = null; }
          else {
            windowErrors[key] = receipt.reason instanceof CreationPlanApiError && receipt.reason.status === 404
              ? "尚未查到原窗口回执，不代表请求未提交；原 UUID 和当前草稿仍保留。"
              : receipt.reason instanceof Error ? receipt.reason.message : "原窗口回执未能读回，未重新提交。";
            if (liveWindow && (liveWindow.status === "saved" || liveWindow.status === "confirmed")) updates.set(turn.id, liveWindow);
          }
        });
        fresh = { ...fresh, turns: fresh.turns.map(turn => {
          if (preserved.has(turn.id)) return preserved.get(turn.id)!;
          const window = updates.get(turn.id), result = assistantTaskTurnResult(turn);
          return window && result?.response ? { ...turn, result: { ...result, response: { ...result.response, script_window_request: window } } } : turn;
        }) };
      }
      if (activeScopeKey.current === scopeKey
        && readRevision.current === read && loadEpoch.current === epoch
        && conversationRef.current?.id === fresh.id && matchesScope(fresh)
        && streamRevision.current === observedStreamRevision) {
        if (Object.keys(windowErrors).length) setScriptWindowReadErrors(previous => {
          const next = { ...previous };
          for (const [key, message] of Object.entries(windowErrors)) { if (message) next[key] = message; else delete next[key]; }
          return next;
        });
        const latestLocal = conversationRef.current;
        const freshTurnIds = new Set(fresh.turns.map((turn) => turn.id));
        const localPendingTurns = latestLocal?.turns.filter((turn) => {
          return turn.id.startsWith("pending-") && !freshTurnIds.has(turn.id);
        }) ?? [];
        const preserveDraft = hasUnpersistedDraft || revision.current !== observedRevision
          || draftRevisionFor(draftRevisionByConversation.current, fresh.id) !== observedDraftRevision
          || fresh.draft_version < (draftVersionByConversation.current.get(fresh.id) ?? 0);
        const knownDraftVersion = Math.max(
          fresh.draft_version,
          draftVersionByConversation.current.get(fresh.id) ?? 0,
          latestLocal?.draft_version ?? 0,
        );
        draftVersionByConversation.current.set(fresh.id, knownDraftVersion);
        const currentConversation = {
          ...fresh,
          draft_text: fresh.draft_version < knownDraftVersion
            ? latestLocal?.draft_text ?? fresh.draft_text : fresh.draft_text,
          draft_version: knownDraftVersion,
          turns: localPendingTurns.length ? [...fresh.turns, ...localPendingTurns] : fresh.turns,
        };
        replace(currentConversation);
        if (fresh.scope_kind === "task" && fresh.scope_id === current.scope_id) {
          for (const submitted of localTurnRecovery.current.values()) {
            if (!submitted.confirmModel || submitted.conversationId !== fresh.id || !submitted.persistedTurnId
                || submitted.navigationRevision !== navigationRevision.current) continue;
            const saved = fresh.turns.find(turn => turn.id === submitted.persistedTurnId);
            const provider = saved && assistantTaskTurnResult(saved)?.response?.provider;
            if (saved?.status === "completed" && provider && provider !== "local") {
              submitted.confirmModel();
              submitted.confirmModel = undefined;
            }
          }
        }
        if (!preserveDraft && draftValue.current !== fresh.draft_text) {
          advanceDraftRevision(draftRevisionByConversation.current, fresh.id);
          revision.current += 1;
          draftValue.current = fresh.draft_text;
          setDraftTextState(fresh.draft_text);
        }
        for (const turn of fresh.turns) {
          if ((turn.status === "failed" || turn.status === "stopped")
            && assistantTaskTurnResult(turn)?.response?.edit_request?.status !== "unknown") void restoreSubmittedDraft(fresh.id, turn.id, fresh);
        }
        setConversations((items) => [currentConversation, ...items.filter((item) => item.id !== currentConversation.id)]
          .sort((left, right) => right.updated_at.localeCompare(left.updated_at)));
        return fresh;
      }
      return null;
    } finally { reads.count -= 1; }
  }, [replace, matchesScope, restoreSubmittedDraft, scopeKey, referenceBusy]);

  const refreshAfterTaskAdoption = useCallback(async (adoption: {
    conversation_id: string; original_turn_id: string; task_id: string; proposal_id: string;
  }) => {
    const adoptionEpoch = loadEpoch.current;
    const adoptionNavigation = navigationRevision.current;
    const ownsGoal = () => {
      const current = conversationRef.current;
      const root = [...(current?.turns ?? [])].reverse().find(turn => turn.result?.kind !== "task_progress" && turn.user_message.trim() !== "");
      const goal = root && assistantTurnGoalRefreshState(root);
      return activeScopeKey.current === scopeKey && loadEpoch.current === adoptionEpoch
        && navigationRevision.current === adoptionNavigation && current?.id === adoption.conversation_id
        && root?.id === adoption.original_turn_id && root.status !== "stopped"
        && goal?.task_id === adoption.task_id && goal.conversation_id === current.id
        && goal.workspace_id === current.workspace_id && activeGoalStatuses.has(goal.status)
        ? {current, root, goal} : null;
    };
    const owned = ownsGoal();
    if (!owned || !owned.current.turns.some(turn => {
      if (turn.id !== owned.root.id && turn.id !== owned.goal.current_turn_id) return false;
      const proposal = assistantTaskTurnResult(turn)?.response?.edit_preview?.proposal;
      return proposal?.id === adoption.proposal_id && proposal.task_id === adoption.task_id
        && proposal.workspace_id === owned.current.workspace_id;
    })) return null;
    // The caller has received the real adoption response. Read immediately,
    // then reopen one bounded result window even if the projection is unchanged.
    const fresh = await refresh();
    if (fresh && ownsGoal()) setBusinessRefreshWake(value => value + 1);
    return fresh;
  }, [refresh, scopeKey]);

  useEffect(() => {
    const epoch = ++loadEpoch.current;
    activeScopeKey.current = scopeKey;
    const ownsView = () => activeScopeKey.current === scopeKey && loadEpoch.current === epoch;
    if (loadedScope.current !== scopeKey) {
      loadedScope.current = scopeKey;
      revision.current += 1;
      draftValue.current = "";
      setDraftTextState("");
    }
    const loadRevision = revision.current;
    setFailedLoadScope(null);
    setLoading(true);
    setError(null);
    setDraftError(null);
    replace(null);
    setDraftTextState("");
    void getCurrentAssistantConversation({ scope_kind: scopeKind, scope_id: scopeId })
      .then(async (current) => {
        if (!ownsView()) return;
        const recovered = await recoverDraft(current, () => ownsView() && revision.current === loadRevision);
        if (!ownsView()) return;
        const restored = revision.current === loadRevision ? recovered : current;
        // Re-entering a conversation is a new editing epoch. A request left
        // behind by its previous visit must not replace this visit's draft.
        advanceDraftRevision(draftRevisionByConversation.current, current.id);
        draftVersionByConversation.current.set(restored.id, restored.draft_version);
        replace(restored);
        if (revision.current === loadRevision) {
          pendingDrafts.current.delete(restored.id);
          draftValue.current = restored.draft_text;
          setDraftTextState(restored.draft_text);
        } else {
          const localDraft = draftValue.current;
          setDraftTextState(localDraft);
          if (localDraft !== current.draft_text) {
            void saveDraftValue(current.id, localDraft).catch(() => undefined);
          }
        }
        void loadList().catch((cause) => {
          if (ownsView()) setError(cause instanceof Error ? cause.message : "无法读取对话历史。");
        });
      })
      .catch(() => {
        if (ownsView()) {
          setFailedLoadScope(scopeKey);
          setError("暂时无法读取此处的对话。");
        }
      })
      .finally(() => { if (ownsView()) setLoading(false); });
    const recoveries = localTurnRecovery.current;
    const draftRevisions = draftRevisionByConversation.current;
    return () => {
      loadEpoch.current += 1;
      navigationRevision.current += 1;
      if (draftTimer.current) clearTimeout(draftTimer.current);
      const previous = conversationRef.current;
      const recoveryOwnsEmptyDraft = previous && draftValue.current === "" && [...recoveries.values()].some((turn) =>
        turn.conversationId === previous.id
          && turn.persistedTurnId === null
          && draftRevisionFor(draftRevisions, previous.id) === turn.draftRevision);
      if (previous && previous.draft_text !== draftValue.current && !recoveryOwnsEmptyDraft) {
        saveEditedDraft(previous.id, draftValue.current);
      }
      if (activeScopeKey.current === scopeKey) activeScopeKey.current = null;
    };
  }, [scopeKind, scopeId, scopeKey, loadAttempt, replace, saveDraftValue, saveEditedDraft, loadList, recoverDraft]);

  useEffect(() => {
    const saveOnExit = () => {
      const current = conversationRef.current;
      if (!current || activeScopeKey.current !== scopeKey || !matchesScope(current)) return;
      if (draftTimer.current) clearTimeout(draftTimer.current);
      saveEditedDraft(current.id, draftValue.current, true);
    };
    const saveWhenHidden = () => {
      if (document.visibilityState === "hidden") saveOnExit();
    };
    document.addEventListener("visibilitychange", saveWhenHidden);
    window.addEventListener("pagehide", saveOnExit);
    return () => {
      document.removeEventListener("visibilitychange", saveWhenHidden);
      window.removeEventListener("pagehide", saveOnExit);
    };
  }, [matchesScope, saveEditedDraft, scopeKey]);

  const setDraftText = useCallback((text: string) => {
    const changed = text !== draftValue.current;
    draftValue.current = text;
    setDraftTextState(text);
    const currentRevision = changed ? ++revision.current : revision.current;
    const current = conversationRef.current;
    const id = matchesScope(current) ? current?.id : undefined;
    if (!id || !current) return;
    advanceDraftRevision(draftRevisionByConversation.current, id);
    if (!changed) return;
    setDraftError(null);
    const version = pendingDrafts.current.get(id)?.version ?? draftVersionByConversation.current.get(id) ?? current.draft_version;
    pendingDrafts.current.set(id, {
      conversation: current, version, text, memberEpoch: memberEpoch.current,
      append: readPendingAssistantInput(assistantInputStorageKey(current)),
    });
    if (draftTimer.current) clearTimeout(draftTimer.current);
    draftTimer.current = setTimeout(() => {
      if (currentRevision !== revision.current) return;
      saveEditedDraft(id, text);
    }, 450);
  }, [matchesScope, saveEditedDraft]);

  const submitting = useRef<{content: AssistantTurnContent; release?: () => void} | null>(null);
  const sendWithContent = useCallback(async (content: AssistantTurnContent, send: () => Promise<void>) => {
    const intent: NonNullable<typeof submitting.current> = {content};
    // Both task hosts call beginTurn synchronously before awaiting draftCheckpoint.
    submitting.current = intent;
    try {
      const operation = send();
      submitting.current = null;
      await operation;
    } finally {
      submitting.current = null;
      intent.release?.();
    }
  }, []);
  const beginTurn = useCallback((message: string) => {
    const current = conversationRef.current;
    if (!current) throw new Error("对话尚未恢复，请稍后重试。");
    if (!matchesScope(current)) {
      throw new Error("对话范围正在切换，请等当前范围恢复后再发送。");
    }
    if (assistantRunningTurn(current)) {
      throw new Error("此对话已有正在运行的轮次；可停止它，或切换到另一段对话。草稿仍保留。");
    }
    if (draftTimer.current) {
      clearTimeout(draftTimer.current);
      draftTimer.current = null;
    }
    revision.current += 1;
    const intent = submitting.current;
    const turn = {...localTurn(message), ...intent?.content};
    const draftRevision = advanceDraftRevision(draftRevisionByConversation.current, current.id);
    const clientRequestId = crypto.randomUUID();
    if (intent) intent.release = bindTurnContent(current.id, clientRequestId, intent.content);
    const recovery = {
      conversationId: current.id,
      userMessage: message,
      draftRevision,
      persistedTurnId: null as string | null,
      confirmModel: implicitSelection.current,
      clientRequestId,
      initialDraftVersion: current.draft_version,
      expectedDraftVersion: null as number | null,
      navigationRevision: navigationRevision.current,
    };
    localTurnRecovery.current.set(turn.id, recovery);
    replace({ ...current, draft_text: "", turns: [...current.turns, turn] });
    draftValue.current = "";
    setDraftTextState("");
    const checkpoint = draftQueue.current.catch(() => undefined).then(async () => {
      const saved = await persistDraftValue(current.id, message);
      recovery.expectedDraftVersion = saved.draft_version;
      return saved.draft_version;
    });
    draftQueue.current = checkpoint.then(() => undefined, () => undefined);
    return {
      conversationId: current.id,
      localTurnId: turn.id,
      clientRequestId,
      draftCheckpoint: checkpoint,
    };
  }, [replace, persistDraftValue, scopeKind, scopeId, matchesScope]);

  const isCurrentConversation = useCallback((conversationId: string) =>
    activeScopeKey.current === scopeKey
      && conversationRef.current?.id === conversationId
      && matchesScope(conversationRef.current), [scopeKey, matchesScope]);

  const forgetUnconfirmedLocalTurn = useCallback((conversationId: string, localTurnId: string) => {
    const current = conversationRef.current;
    if (!current || !isCurrentConversation(conversationId) || !current.turns.some(turn => turn.id === localTurnId)) return;
    localTurnRecovery.current.delete(localTurnId);
    replace({ ...current, turns: current.turns.filter(turn => turn.id !== localTurnId) });
  }, [isCurrentConversation, replace]);

  const failUnpersistedTurn = useCallback(async (conversationId: string, localTurnId: string, _message: string,
    onPersistedTurn?: (turn: AssistantConversationTurn) => void) => {
    const recovery = localTurnRecovery.current.get(localTurnId);
    if (recovery?.conversationId !== conversationId) return false;
    const observedRevision = revision.current;
    const observedDraftRevision = draftRevisionFor(draftRevisionByConversation.current, conversationId);
    const observedStreamRevision = streamRevision.current;
    const isActiveHere = () => activeScopeKey.current === scopeKey
      && navigationRevision.current === recovery.navigationRevision
      && conversationRef.current?.id === conversationId && matchesScope(conversationRef.current);
    const canReplaceDraft = () => isActiveHere()
      && revision.current === observedRevision
      && draftRevisionFor(draftRevisionByConversation.current, conversationId) === observedDraftRevision
      && observedDraftRevision === recovery.draftRevision;
    const dropPending = (value: AssistantConversation) => ({
      ...value, turns: value.turns.filter((turn) => turn.id !== localTurnId),
    });
    const mergeRead = (fresh: AssistantConversation, replaceDraft: boolean) => {
      const latest = conversationRef.current;
      if (!latest || latest.id !== conversationId) return;
      const freshTurnIds = new Set(fresh.turns.map((turn) => turn.id));
      const streamAdvanced = streamRevision.current !== observedStreamRevision;
      const currentTurns = streamAdvanced
        ? latest.turns.filter((turn) => turn.id !== localTurnId)
        : latest.turns.filter((turn) => turn.id.startsWith("pending-")
          && !freshTurnIds.has(turn.id) && turn.id !== localTurnId);
      const mergedTurns = [...fresh.turns];
      for (const turn of currentTurns) {
        const index = mergedTurns.findIndex((candidate) => candidate.id === turn.id);
        if (index < 0) mergedTurns.push(turn);
        else if (streamAdvanced && !(turn.id === recovery.persistedTurnId
          && (assistantTurnMediaEditAuthorizationRefused(mergedTurns[index]) || assistantTurnBudgetBlocked(mergedTurns[index])))) mergedTurns[index] = turn;
      }
      const knownDraftVersion = Math.max(
        fresh.draft_version,
        draftVersionByConversation.current.get(conversationId) ?? 0,
        latest.draft_version,
      );
      draftVersionByConversation.current.set(conversationId, knownDraftVersion);
      const next = {
        ...fresh,
        // Keep server draft metadata distinct from an unsaved local restoration.
        draft_text: fresh.draft_text,
        draft_version: knownDraftVersion,
        turns: mergedTurns,
      };
      replace(next);
      if (replaceDraft) {
        revision.current += 1;
        advanceDraftRevision(draftRevisionByConversation.current, conversationId);
        draftValue.current = fresh.draft_text;
        setDraftTextState(fresh.draft_text);
      }
    };

    try {
      const restored = await restoreUnpersistedAssistantTurnDraft(conversationId, {
        client_request_id: recovery.clientRequestId,
        user_message: recovery.userMessage,
        expected_draft_version: recovery.expectedDraftVersion ?? recovery.initialDraftVersion,
      });
      const saved = restored.conversation;
      const knownDraftVersion = draftVersionByConversation.current.get(conversationId) ?? 0;
      draftVersionByConversation.current.set(conversationId, Math.max(knownDraftVersion, saved.draft_version));
      if (isActiveHere()) {
        if (restored.status === "already_persisted") {
          const refreshed = await getAssistantConversation(conversationId);
          if (isActiveHere()) {
            mergeRead(refreshed, canReplaceDraft() && refreshed.draft_text !== "");
            const persisted = refreshed.turns.find(turn => turn.id === recovery.persistedTurnId);
            if (persisted) onPersistedTurn?.(persisted);
            for (const turn of refreshed.turns) {
              if (turn.status === "failed" || turn.status === "stopped") void restoreSubmittedDraft(conversationId, turn.id, refreshed);
            }
          }
        } else {
          mergeRead(saved, canReplaceDraft());
        }
      }
      return restored.status !== "already_persisted" || Boolean(saved.turns.some((turn) => turn.id === recovery.persistedTurnId));
    } catch (cause) {
      if (isActiveHere()) {
        const latest = conversationRef.current;
        if (latest) replace(dropPending(latest));
        const refreshed = await getAssistantConversation(conversationId).catch(() => null);
        if (refreshed && isActiveHere()) mergeRead(refreshed, canReplaceDraft());
        if (isActiveHere()) {
          setError(cause instanceof Error ? cause.message : "未发送草稿没有恢复；较新的草稿未被覆盖。请重新读取后确认。");
        }
      }
      return false;
    }
  }, [replace, matchesScope, restoreSubmittedDraft, scopeKey, referenceBusy]);

  const bindTurnEvents = useCallback((conversationId: string, localTurnId: string) => {
    let persistedTurnId = localTurnId;
    const navigation = navigationRevision.current;
    return (event: AssistantStreamEvent) => {
      if (event.type === "workspace_saved") return;
      // The stream receipt belongs to the submitted turn even after navigation
      // has moved the visible hook to another scope. Record its durable identity
      // before deciding whether this hook should render the event.
      if (event.type === "turn_started") {
        persistedTurnId = event.turn_id;
        if (event.draft_version !== undefined) {
          const knownVersion = draftVersionByConversation.current.get(conversationId) ?? 0;
          draftVersionByConversation.current.set(conversationId, Math.max(knownVersion, event.draft_version));
        }
        const recovery = localTurnRecovery.current.get(localTurnId);
        if (recovery?.conversationId === conversationId) recovery.persistedTurnId = event.turn_id;
      } else if (event.type === "agent_run_attached") {
        persistedTurnId = event.turn_id;
      }
      if (activeScopeKey.current !== scopeKey || navigationRevision.current !== navigation) return;
      const current = conversationRef.current;
      if (!current || current.id !== conversationId) return;
      const turns = [...current.turns];
      const index = turns.findIndex((turn) =>
        turn.id === persistedTurnId
          || ((event.type === "turn_started" || event.type === "agent_run_attached")
            && (turn.id === localTurnId || turn.id === event.turn_id)));
      if (index < 0) return;
      const turn = turns[index];
      if (event.type === "turn_started") {
        turns[index] = { ...turn, id: event.turn_id, status: event.turn_state, updated_at: new Date().toISOString() };
        const nextVersion = event.draft_version ?? current.draft_version;
        if (nextVersion > current.draft_version) draftVersionByConversation.current.set(current.id, nextVersion);
        replace({ ...current, draft_text: draftValue.current, draft_version: Math.max(current.draft_version, nextVersion),
          draft_write_id: nextVersion > current.draft_version ? null : current.draft_write_id, turns });
        streamRevision.current += 1;
        if (event.turn_state === "failed" || event.turn_state === "stopped") void restoreSubmittedDraft(conversationId, event.turn_id);
        return;
      } else if (event.type === "agent_run_attached") {
        turns[index] = {
          ...turn,
          result: { ...(turn.result ?? {}), agent_run_id: event.agent_run_id },
          updated_at: new Date().toISOString(),
        };
        streamRevision.current += 1;
        replace({ ...current, turns });
        return;
      } else if (event.type === "turn_status") {
        turns[index] = { ...turn, status: event.turn_state, updated_at: new Date().toISOString() };
      } else {
        const events = [...turn.events, event];
        turns[index] = {
          ...turn,
          events,
          assistant_text: event.type === "text_delta" ? turn.assistant_text + event.delta
            : event.type === "assistant_text" ? turn.assistant_text + event.text : turn.assistant_text,
          updated_at: new Date().toISOString(),
        };
      }
      streamRevision.current += 1;
      replace({ ...current, turns });
      if (event.type === "turn_status" && (event.turn_state === "failed" || event.turn_state === "stopped")) {
        void restoreSubmittedDraft(conversationId, event.turn_id);
      }
    };
  }, [replace, restoreSubmittedDraft, scopeKey]);

  const switchConversation = useCallback((load: () => Promise<AssistantConversation>) => {
    if (activeScopeKey.current !== scopeKey) return Promise.reject(new Error("对话范围正在切换，请稍后再试。"));
    const navigation = ++navigationRevision.current;
    const epoch = ++loadEpoch.current;
    const ownsView = () => activeScopeKey.current === scopeKey && loadEpoch.current === epoch;
    const requireView = () => {
      if (!ownsView()) throw new Error("页面或会话已切换；请回到原范围查看。");
    };
    setLoading(true);
    setError(null);
    setDraftError(null);
    const operation = navigationQueue.current.catch(() => undefined).then(async () => {
      requireView();
      await flushDraft();
      requireView();
      const selected = await load();
      requireView();
      if (!matchesScope(selected)) {
        throw new Error("这段对话属于其他页面或对象，请回到原范围恢复。");
      }
      const next = await recoverDraft(selected, ownsView);
      requireView();
      advanceDraftRevision(draftRevisionByConversation.current, next.id);
      draftVersionByConversation.current.set(next.id, next.draft_version);
      replace(next);
      pendingDrafts.current.delete(next.id);
      draftValue.current = next.draft_text;
      setDraftTextState(next.draft_text);
      setConversations(items => [next, ...items.filter(item => item.id !== next.id)]);
      void loadList().catch((cause) => {
        if (ownsView()) setError(cause instanceof Error ? cause.message : "无法读取对话历史。");
      });
      return next;
    }).finally(() => {
      if (navigation === navigationRevision.current && ownsView()) setLoading(false);
    });
    navigationQueue.current = operation.then(() => undefined, () => undefined);
    return operation;
  }, [scopeKey, replace, flushDraft, matchesScope, loadList, recoverDraft]);

  const createNew = useCallback(() => switchConversation(() => createAssistantConversation({
    scope_kind: scopeKind, scope_id: scopeId,
  })), [switchConversation, scopeKind, scopeId]);

  const resume = useCallback((id: string) => switchConversation(() => resumeAssistantConversation(id)),
    [switchConversation]);

  const rename = useCallback(async (title: string) => {
    const current = conversationRef.current;
    if (!current) throw new Error("当前对话尚未恢复。");
    const navigation = navigationRevision.current;
    const renameRequest = ++renameRevision.current;
    const updated = await updateAssistantConversation(current.id, { title });
    if (navigation !== navigationRevision.current || renameRequest !== renameRevision.current
      || !isCurrentConversation(current.id)) return updated;
    replace(updated);
    await loadList({ scope_kind: scopeKind, scope_id: scopeId });
    return updated;
  }, [replace, loadList, isCurrentConversation, scopeKind, scopeId]);

  const stop = useCallback(async (savedEditTurnId?: string) => {
    const current = conversationRef.current;
    if (savedEditTurnId && current && isCurrentConversation(current.id)) {
      const root = assistantConversationGoal(current)?.root;
      const deviceState = root && assistantSavedEditDeviceState(current, root);
      if (!root || root.id !== savedEditTurnId || !deviceState || deviceState === "stopped") {
        throw new Error("当前没有可停止的后续制作。");
      }
      const navigation = navigationRevision.current;
      const ownsView = () => navigationRevision.current === navigation && isCurrentConversation(current.id);
      const result = await stopAssistantConversationTurn(current.id, root.id);
      if (!ownsView()) return;
      if (result.turn_id !== root.id || result.status !== "stopped") throw new Error("停止结果尚未核实。");
      const latest = await refresh();
      if (!ownsView()) return;
      const updated = latest?.turns.find(item => item.id === root.id);
      if (!latest || !updated || assistantSavedEditDeviceState(latest, updated) !== "stopped") {
        throw new Error("停止结果尚未核实。");
      }
      return;
    }
    const running = assistantRunningTurn(current);
    if (savedEditTurnId || !current || !running || running.status !== "running" || running.id.startsWith("pending-")) {
      throw new Error("助手进程尚未建立可停止的轮次连接。");
    }
    await stopAssistantConversationTurn(current.id, running.id);
    if (isCurrentConversation(current.id)) await refresh();
  }, [refresh, isCurrentConversation]);

  const clearPendingInput = useCallback((key: string, requestId: string) => {
    if (readPendingAssistantInput(key)?.requestId !== requestId) return;
    localStorage.removeItem(key);
    setInputRecovery(current => current?.key === key ? null : current);
  }, []);
  const queryPendingInput = useCallback(async () => {
    const current = conversationRef.current;
    if (!current) return;
    const key = assistantInputStorageKey(current);
    const pending = readPendingAssistantInput(key);
    if (!pending || sendingInputs.current.has(current.id)) return;
    const epoch = loadEpoch.current;
    const ownsView = () => loadEpoch.current === epoch && conversationRef.current?.id === current.id;
    setInputRecovery({key, state: "reading"});
    try {
      const fresh = await refresh();
      if (!ownsView()) return;
      if (fresh?.id === current.id && fresh.workspace_id === current.workspace_id
          && fresh.scope_kind === current.scope_kind && fresh.scope_id === current.scope_id) {
        const receipt = fresh.turns.flatMap(turn => turn.events).find(event =>
          event.type === "assistant_input" && event.input_id === pending.requestId);
        if (receipt?.type === "assistant_input" && receipt.target_turn_id === pending.turnId) {
          clearPendingInput(key, pending.requestId);
          return;
        }
        const routed = fresh.turns.some(turn => {
          const input = turn.result?.conversation_input;
          return input && typeof input === "object"
            && "input_id" in input && input.input_id === pending.requestId
            && "target_turn_id" in input && input.target_turn_id === pending.turnId;
        });
        if (routed) {
          clearPendingInput(key, pending.requestId);
          return;
        }
        const originalTurn = fresh.turns.find(turn => turn.id === pending.turnId);
        // A newer server draft fences off a delayed submission of this original request.
        if (!receipt && originalTurn && ["completed", "failed", "stopped"].includes(originalTurn.status)
            && pending.expectedDraftVersion !== undefined && Number.isSafeInteger(fresh.draft_version)
            && fresh.draft_version > pending.expectedDraftVersion) {
          clearPendingInput(key, pending.requestId);
          return "not_submitted" as const;
        }
      }
      setInputRecovery({key, state: "unconfirmed"});
    } catch {
      if (ownsView()) setInputRecovery({key, state: "unavailable"});
    }
  }, [refresh, clearPendingInput]);
  const sendInput = useCallback(async (message: string, mode: "steer" | "follow_up", referenceVersion: number, content?: AssistantTurnContent) => {
    const current = conversationRef.current;
    if (current?.turns.some(turn => turn.status === "running" && isAssistantCompactionTurn(turn))) {
      return { status: "not_submitted" } as const;
    }
    const target = assistantRunningTurn(current) ?? assistantLatestWorkTurn(current);
    if (!current || !target || target.id.startsWith("pending-")) throw new Error("正在确认本轮归属，草稿已保留。");
    const key = assistantInputStorageKey(current);
    if (sendingInputs.current.has(current.id)) return;
    if (readPendingAssistantInput(key)) {
      setInputRecovery({key, state: "pending"});
      return;
    }
    const epoch = loadEpoch.current;
    sendingInputs.current.add(current.id);
    const draftRevision = draftRevisionFor(draftRevisionByConversation.current, current.id);
    try {
      if (draftTimer.current) { clearTimeout(draftTimer.current); draftTimer.current = null; }
      const saved = await saveDraftValue(current.id, message);
      if (loadEpoch.current !== epoch || conversationRef.current?.id !== current.id
        || readPendingAssistantInput(key) || draftRevisionFor(draftRevisionByConversation.current, current.id) !== draftRevision) return;
      const requestId = crypto.randomUUID();
      try {
        localStorage.setItem(key, JSON.stringify({
          requestId, turnId: target.id, expectedDraftVersion: saved.draft_version,
        } satisfies PendingAssistantInput));
      } catch {
        throw new Error("未能保存追加要求的回查信息。这条要求尚未发送。");
      }
      let receipt;
      try {
        receipt = await enqueueAssistantInput(current.id, {
          ...content, client_request_id: requestId, target_turn_id: target.id, message, mode,
          expected_draft_version: saved.draft_version, expected_reference_version: referenceVersion,
        });
      } catch (cause) {
        if (cause instanceof CreationPlanApiError
          && (cause.submissionEffect === "not_submitted" || cause.submissionEffect === "rejected"
            || cause.submissionEffect == null && [400, 401, 403, 404, 409, 422].includes(cause.status))) {
          clearPendingInput(key, requestId);
          if (cause.status === 409) return {status: "not_submitted"} as const;
          throw cause;
        }
        if (loadEpoch.current === epoch && conversationRef.current?.id === current.id) setInputRecovery({key, state: "pending"});
        return;
      }
      if (receipt.input_id !== requestId || receipt.target_turn_id !== target.id) {
        if (loadEpoch.current === epoch && conversationRef.current?.id === current.id) setInputRecovery({key, state: "pending"});
        return;
      }
      clearPendingInput(key, requestId);
      if (loadEpoch.current !== epoch || conversationRef.current?.id !== current.id) return receipt;
      const nextVersion = saved.draft_version + 1;
      const knownVersion = draftVersionByConversation.current.get(current.id) ?? 0;
      draftVersionByConversation.current.set(current.id, Math.max(nextVersion, knownVersion));
      if (knownVersion <= nextVersion && draftValue.current === message
          && draftRevisionFor(draftRevisionByConversation.current, current.id) === draftRevision) {
        draftValue.current = "";
        setDraftTextState("");
        replace({...conversationRef.current, draft_text: "", draft_version: nextVersion, draft_write_id: null});
      }
      await refresh();
      return receipt;
    } finally {
      sendingInputs.current.delete(current.id);
    }
  }, [saveDraftValue, refresh, replace, clearPendingInput]);
  const changeQueuedInput = useCallback(async (inputId: string, action: "promote" | "withdraw" | "read") => {
    const id = conversationRef.current?.id;
    const epoch = loadEpoch.current;
    if (!id) return;
    const read = () => readAssistantInput(id, inputId);
    const write = action === "promote" ? promoteAssistantInput : withdrawAssistantInput;
    const receipt = await (action === "read" ? read() : write(id, inputId).catch(read));
    const current = conversationRef.current;
    if (!receipt || receipt.input_id !== inputId || !current || current.id !== id || loadEpoch.current !== epoch) return;

    // Only the receipt belongs to this action. A queue read cannot replace the
    // active draft, its references, or newer facts already seen from the stream.
    ++readRevision.current;
    const mergeReceipt = (event: AssistantInputReceipt) => ({
      ...event, delivery_mode: receipt.delivery_mode, status: receipt.status,
      reason: receipt.reason, updated_at: receipt.updated_at,
    });
    replace({ ...current, turns: current.turns.map(turn => ({ ...turn, events: turn.events.map(event =>
      event.type === "assistant_input" && event.input_id === inputId && event.target_turn_id === receipt.target_turn_id
        && event.updated_at <= receipt.updated_at ? mergeReceipt(event) : event,
    ) })) });
    return receipt;
  }, [replace]);
  const running = Boolean(assistantRunningTurn(conversation));
  const pendingResults = assistantConversationRefreshTurns(conversation)
    .map(turn => [turn.id, assistantTurnGoalRefreshState(turn)?.status,
      assistantTurnGoalRefreshState(turn)?.current_turn_id, assistantTaskTurnResult(turn)?.continuation?.status,
      assistantTaskTurnResult(turn)?.response?.media_job?.status, assistantTaskTurnResult(turn)?.response?.edit_request?.status,
      assistantTaskTurnResult(turn)?.response?.execution_status?.job?.status,
      assistantTurnScriptWindowRequest(turn)?.request_id, assistantTurnScriptWindowRequest(turn)?.status]);
  const waitingInputs=conversation?.turns.flatMap(turn=>turn.events.filter(event=>event.type==="assistant_input" && ["accepted","consumed"].includes(event.status))) ?? [];
  const pendingKey = JSON.stringify([pendingResults,waitingInputs]);
  const hasPendingResults = pendingResults.length > 0 || waitingInputs.length > 0;
  useEffect(() => {
    setBusinessRefreshPaused(false);
    if ((!running && !hasPendingResults) || loading) return;
    const id = conversation?.id;
    let active = true, reading = false, attempts = 0;
    const tick = async () => {
      if (!active || reading || (activeReads.current.epoch === loadEpoch.current && activeReads.current.count > 0)) return;
      if (!running && attempts >= 24) {
        clearInterval(timer);
        setBusinessRefreshPaused(true);
        return;
      }
      reading = true;
      const epoch = loadEpoch.current;
      const read = readRevision.current;
      try {
        // Reuse the pending-result tick too. A finished turn can leave a job
        // pending long after the paired user starts a different creation.
        const readStatus = window.electronAPI?.companionStatus;
        const followHome = !running && scopeKey === "home:home" && document.visibilityState === "visible"
          && !!readStatus && await readStatus().then(status => status.enabled, () => false);
        if (active && conversationRef.current?.id === id && activeScopeKey.current === scopeKey
          && epoch === loadEpoch.current && read === readRevision.current) {
          attempts += 1;
          await refresh(undefined, false, followHome);
        }
      } catch (cause) {
        if (active && conversationRef.current?.id === id && activeScopeKey.current === scopeKey) {
          setError(cause instanceof Error ? cause.message : "暂时无法查询本轮结果。");
          setBusinessRefreshPaused(true);
          clearInterval(timer);
        }
      } finally { reading = false; }
    };
    const timer = setInterval(() => { void tick(); }, running ? 1500 : 5000);
    return () => { active = false; clearInterval(timer); };
  }, [conversation?.id, running, pendingKey, hasPendingResults, loading, refresh, scopeKey, businessRefreshWake]);

  useEffect(() => {
    const readCompanionStatus = window.electronAPI?.companionStatus;
    const id = conversation?.id;
    if (!readCompanionStatus || !id || loading || running || (hasPendingResults && !businessRefreshPaused)
      || (scopeKind !== "home" && scopeKind !== "task")) return;
    const epoch = loadEpoch.current;
    let active = true;
    let reading = false;
    const canRead = () => active && document.visibilityState === "visible"
      && activeScopeKey.current === scopeKey && loadEpoch.current === epoch
      && conversationRef.current?.id === id
      && !(activeReads.current.epoch === epoch && activeReads.current.count > 0);
    const readIncomingTurn = async () => {
      if (reading || !canRead()) return;
      reading = true;
      try {
        const read = readRevision.current;
        const status = await readCompanionStatus();
        // Once the original lookup pauses, detect new input without waking its old result.
        if (status.enabled && read === readRevision.current && canRead()) await refresh(undefined, businessRefreshPaused, true);
      } catch {
        // A failed background read leaves the current conversation and draft available.
        // The next idle check or reconnect can read the same conversation.
      } finally {
        reading = false;
      }
    };
    const timer = window.setInterval(() => void readIncomingTurn(), 5000);
    const wake = () => void readIncomingTurn();
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("online", wake);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("online", wake);
    };
  }, [conversation?.id, loading, running, hasPendingResults, businessRefreshPaused, refresh, scopeKey, scopeKind]);

  const scopeReady = loadedScope.current === scopeKey && matchesScope(conversation);
  const currentConversationLoadFailed = !scopeReady && failedLoadScope === scopeKey;
  return {
    conversation: scopeReady ? conversation : null, conversations: scopeReady ? conversations : [],
    draftText: loadedScope.current === scopeKey ? draftText : "", setDraftText, loading: loading || (!scopeReady && !currentConversationLoadFailed),
    error: error ?? (scopeReady ? draftError : null), setError,
    draftError: scopeReady ? draftError : null,
    currentConversationLoadFailed, reloadCurrentConversation,
    inputRecovery: scopeReady && conversation && inputRecovery?.key === assistantInputStorageKey(conversation) ? inputRecovery.state : null,
    queryPendingInput, sendWithContent, beginTurn, bindTurnEvents, sendWithImplicitSelection, isCurrentConversation, failUnpersistedTurn, forgetUnconfirmedLocalTurn, sendInput, changeQueuedInput,
    flushDraft, refresh, scriptWindowReadErrors, refreshAfterTaskAdoption, createNew, resume, rename, stop, loadList, historyScrollPositions, historyExpandedDetails, historyFollowBottom,
    businessRefreshPaused,
  };
}

export function useAssistantConversation(scope: AssistantConversationScope) {
  const shared = useContext(AssistantConversationContext);
  // Provider presence is fixed for the lifetime of every consumer. Standalone
  // tests and isolated embedded consumers retain the scoped entry point.
  // eslint-disable-next-line react-hooks/rules-of-hooks
  return shared ?? useScopedAssistantConversation(scope);
}
