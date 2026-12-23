"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { listLlmConnections, type LlmConnection } from "@/lib/api/llm-connections";
import { readAssistantConversationRequest } from "@/lib/api/assistant";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { ensureLocalMemberIdentity, subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";
import { createClient } from "@/lib/supabase/client";
import type { AssistantConversation, TaskLlmConnectionBinding, TaskLlmThinkingLevel } from "@/lib/types/assistant";

type PendingTurn = { member: string; requestId: string; draftVersion: number; connection: TaskLlmConnectionBinding };
type Catalog = { scope: string; status: "loading" | "ready" | "unavailable"; items: LlmConnection[] };
type Readback = "reading" | "missing" | "unavailable";

type ConnectionRefusal = "connection-unavailable" | "device-unavailable";

export type TaskLlmSendAttempt = {
  connection: TaskLlmConnectionBinding;
  isCurrent: () => boolean;
  dispatch: (requestId: string, draftVersion: number) => boolean;
  settle: (outcome: "accepted" | "rejected" | "model-not-used" | ConnectionRefusal) => void;
};

export function taskLlmRejectedBeforeTurn(error: unknown, started: boolean) {
  // Admission sends 403 and connection revision conflicts before BeginTurn.
  // A refusal after turn_started cannot undo the durable request.
  return !started && error instanceof CreationPlanApiError
    && (error.status === 401 || error.status === 403 || error.status === 409
      || error.submissionEffect === "not_submitted" || error.submissionEffect === "rejected");
}

export function taskLlmRefusal(error: unknown, started: boolean): ConnectionRefusal | null {
  if (started || !(error instanceof CreationPlanApiError) || error.submissionEffect !== "not_submitted") return null;
  if (error.status === 503 && error.code === "llm_device_access_unavailable") return "device-unavailable";
  return (error.status === 409 || error.status === 503) && error.code === "llm_connection_unavailable"
    ? "connection-unavailable" : null;
}

const standardThinkingLevels: readonly TaskLlmThinkingLevel[] = ["off", "minimal", "low", "medium", "high", "xhigh", "max"];

function supportedThinkingLevels(item: LlmConnection | undefined) {
  const advertised = item && "thinking_levels" in item ? item.thinking_levels : undefined;
  return Array.isArray(advertised) ? standardThinkingLevels.filter(level => advertised.includes(level)) : [];
}

function sameTurnBinding(item: unknown, binding: TaskLlmConnectionBinding) {
  return sameConnection(item, binding)
    && ((item as Partial<TaskLlmConnectionBinding>).thinking_level ?? undefined) === binding.thinking_level;
}

function sameConnection(item: unknown, binding: TaskLlmConnectionBinding) {
  if (!item || typeof item !== "object") return false;
  const candidate = item as Partial<TaskLlmConnectionBinding>;
  return candidate.connection_id === binding.connection_id && candidate.revision === binding.revision
    && candidate.model === binding.model;
}

type RequestReceipt = Awaited<ReturnType<typeof readAssistantConversationRequest>>;

function matchesOriginalReceipt(receipt: RequestReceipt, task: Pick<AssistantConversation, "id" | "scope_id">, original: PendingTurn) {
  const context = receipt.request_context;
  return receipt.conversation_id === task.id && receipt.client_request_id === original.requestId
    && receipt.expected_draft_version === original.draftVersion
    && (receipt.outcome === "consumed" ? Boolean(receipt.turn_id) && context.kind === "task"
      && context.task_id === task.scope_id && sameTurnBinding(context.llm_connection, original.connection)
      : receipt.outcome === "recovered" && receipt.turn_id === null);
}

function samePendingTurn(stored: PendingTurn, original: PendingTurn) {
  return stored.member === original.member && stored.requestId === original.requestId
    && stored.draftVersion === original.draftVersion && sameTurnBinding(stored.connection, original.connection);
}

function terminal(status: string) {
  return status === "completed" || status === "failed" || status === "stopped" || status === "cancelled";
}

function readPending(scope: string): PendingTurn | null {
  const pending = JSON.parse(localStorage.getItem(scope) ?? "null") as PendingTurn | null;
  if (pending === null) return null;
  if (typeof pending.member !== "string" || typeof pending.requestId !== "string" || !Number.isSafeInteger(pending.draftVersion)
    || typeof pending.connection?.connection_id !== "string" || typeof pending.connection.revision !== "string"
    || typeof pending.connection.model !== "string" || (pending.connection.thinking_level !== undefined
      && !standardThinkingLevels.includes(pending.connection.thinking_level))) throw new Error("无法读取原发送记录。");
  return pending;
}

export function useTaskLlmConnection(conversation: AssistantConversation | null, enabled: boolean,
  refresh: () => Promise<AssistantConversation | null>, suppliedMember?: string | null) {
  const [ownMember, setMember] = useState<string | null>(null);
  const memberRef = useRef<string | null>(null);
  const ownerEpoch = useRef(0);
  const externalIdentity = suppliedMember !== undefined;
  const member = externalIdentity ? suppliedMember : ownMember;
  if (externalIdentity && memberRef.current !== suppliedMember) {
    ownerEpoch.current += 1;
    memberRef.current = suppliedMember;
  }
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [choice, setChoice] = useState<{ scope: string; binding: TaskLlmConnectionBinding } | null>(null);
  const [openScope, setOpenScope] = useState<string | null>(null);
  const [pending, setPending] = useState<{ scope: string; turn: PendingTurn } | null>(null);
  const [readback, setReadback] = useState<{ scope: string; status: Readback } | null>(null);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<{ scope: string; kind: ConnectionRefusal } | null>(null);
  const listing = useRef<AbortController | null>(null);
  const checking = useRef<AbortController | null>(null);
  const [matchedTurn, setMatchedTurn] = useState<{ scope: string; original: PendingTurn; id: string } | null>(null);

  useEffect(() => {
    if (!enabled || externalIdentity) return;
    let active = true;
    let revision = 0;
    function setIdentity(id: string | null) {
      if (!active || memberRef.current === id) return;
      ownerEpoch.current += 1;
      memberRef.current = id;
      listing.current?.abort();
      checking.current?.abort();
      setMember(id);
      setChoice(null);
      setOpenScope(null);
      setCatalog(null);
      setReadback(null);
    }
    let unsubscribe: (() => void) | undefined;
    if (isLocalAuthMode()) {
      const readIdentity = () => {
        const attempt = ++revision;
        setIdentity(null);
        void ensureLocalMemberIdentity().then(identity => {
          if (revision === attempt) setIdentity(identity.member_id);
        }).catch(() => {});
      };
      unsubscribe = subscribeLocalMemberTokenChanges(readIdentity);
      readIdentity();
    } else {
      try {
        const { data } = createClient().auth.onAuthStateChange((_event, session) => setIdentity(session?.user.id ?? null));
        unsubscribe = () => data.subscription.unsubscribe();
      } catch {
        // The model picker stays unavailable without a known member.
      }
    }
    return () => {
      active = false;
      ownerEpoch.current += 1;
      memberRef.current = null;
      listing.current?.abort();
      checking.current?.abort();
      unsubscribe?.();
    };
  }, [enabled, externalIdentity]);

  const task = enabled && conversation?.scope_kind === "task" ? conversation : null;
  const storageKey = task ? "ai-video-diary.task-llm-request.v1:" +
    JSON.stringify([task.workspace_id, task.scope_id, task.id]) : null;
  const scope = member && storageKey ? JSON.stringify([member, storageKey]) : null;
  const scopeRef = useRef(scope);
  if (scopeRef.current !== scope) {
    ownerEpoch.current += 1;
    scopeRef.current = scope;
  }
  function isCurrent(expected: string) {
    return Boolean(member && memberRef.current === member && scopeRef.current === expected);
  }

  // Finish clearing the old member's state before the new picker can be clicked.
  // A passive cleanup could abort the new member's first catalog request.
  useLayoutEffect(() => {
    setChoice(null);
    setOpenScope(null);
    setCatalog(null);
    setReadback(null);
    setStorageError(null);
    setRefusal(null);
    function restore() {
      try {
        const saved = storageKey && scope ? readPending(storageKey) : null;
        setPending(scope && saved?.member === member ? { scope, turn: saved } : null);
      } catch {
        setStorageError(scope);
      }
    }
    restore();
    function storageChanged(event: StorageEvent) {
      if (event.key === storageKey || event.key === null) restore();
    }
    if (scope) window.addEventListener("storage", storageChanged);
    return () => {
      listing.current?.abort();
      checking.current?.abort();
      window.removeEventListener("storage", storageChanged);
    };
  }, [member, scope, storageKey]);

  const current = scope && catalog?.scope === scope ? catalog : null;
  const original = scope && pending?.scope === scope ? pending.turn : null;
  const selected = scope && choice?.scope === scope ? choice.binding : null;
  const lastTerminalId = task?.turns.filter(turn => terminal(turn.status) && !turn.id.startsWith("pending-")).at(-1)?.id;
  const historyAdvanced = Boolean(original && task && task.draft_version > original.draftVersion);
  const hasMatchedTurn = matchedTurn?.scope === scope && matchedTurn.original === original;
  const taskId = task?.id;
  const taskScopeId = task?.scope_id;
  useEffect(() => {
    if (!original || !scope || !taskId || !taskScopeId || !historyAdvanced || !lastTerminalId || hasMatchedTurn) return;
    // Legacy pending records do not store a turn ID. The owned request
    // receipt is the binding; the most recent turn is never a substitute.
    const controller = new AbortController();
    const epoch = ownerEpoch.current;
    void readAssistantConversationRequest(taskId, original.requestId, controller.signal).then(receipt => {
      if (!controller.signal.aborted && epoch === ownerEpoch.current && receipt.turn_id
        && matchesOriginalReceipt(receipt, {id: taskId, scope_id: taskScopeId}, original)) {
        setMatchedTurn({scope, original, id: receipt.turn_id});
      }
    }).catch(() => { /* Keep the lock and explicit lookup if the original cannot be verified. */ });
    return () => controller.abort();
  }, [original, scope, taskId, taskScopeId, historyAdvanced, lastTerminalId, hasMatchedTurn]);

  const settledOriginal = Boolean(scope && original && matchedTurn?.scope === scope && matchedTurn.original === original
    && task?.turns.some(turn => turn.id === matchedTurn.id && terminal(turn.status)));
  useEffect(() => {
    if (!settledOriginal || !storageKey || !scope || !original) return;
    try {
      const stored = readPending(storageKey);
      if (stored && !samePendingTurn(stored, original)) return;
      localStorage.removeItem(storageKey);
      setPending(value => value?.scope === scope && value.turn === original ? null : value);
      setChoice(null);
      setReadback(null);
    } catch {
      setStorageError(scope);
    }
  }, [settledOriginal, storageKey, scope, original]);
  // Do not let a default send slip through before an original connection
  // can be shown in its verified member and conversation.
  let waitingForOwner = false;
  if (storageKey && !original) {
    try { waitingForOwner = localStorage.getItem(storageKey) !== null; }
    catch { /* Reserve fails closed if a user selects an extra connection. */ }
  }
  const blocked = waitingForOwner || Boolean(scope && storageError === scope);
  const connectionUnavailable = refusal?.scope === scope && refusal?.kind === "connection-unavailable";
  const deviceUnavailable = refusal?.scope === scope && refusal?.kind === "device-unavailable";
  const selectedConnection = selected && current?.status === "ready"
    ? current.items.find(item => sameConnection(item, selected)) : undefined;
  const thinkingLevels = supportedThinkingLevels(selectedConnection);
  const ready = Boolean(selectedConnection && selectedConnection.configured !== false && !connectionUnavailable
    && (selected?.thinking_level === undefined || thinkingLevels.includes(selected.thinking_level)));

  function load() {
    if (!scope || !isCurrent(scope) || original || blocked) return;
    listing.current?.abort();
    const controller = new AbortController();
    listing.current = controller;
    setCatalog({ scope, status: "loading", items: current?.items ?? [] });
    void listLlmConnections(controller.signal).then(({items}) => {
      if (controller.signal.aborted || !isCurrent(scope)) return;
      setCatalog({ scope, status: "ready", items: items.filter(item =>
        item.connection_id === item.provider && (item.provider === "deepseek" || item.provider === "minimax")) });
    }).catch(() => {
      if (!controller.signal.aborted && isCurrent(scope))
        setCatalog({ scope, status: "unavailable", items: current?.items ?? [] });
    });
  }
  function toggle() {
    if (!scope || !isCurrent(scope) || original || blocked) return;
    if (openScope === scope) { setOpenScope(null); return; }
    setOpenScope(scope);
    load();
  }
  function pick(item?: LlmConnection, keepOpen = false) {
    if (!scope || !isCurrent(scope) || original || blocked) return;
    if (item && (current?.status !== "ready" || item.configured === false)) return;
    setChoice(item ? { scope, binding: { connection_id: item.connection_id, revision: item.revision, model: item.model } } : null);
    setRefusal(null);
    if (!keepOpen) setOpenScope(null);
  }

  function pickThinkingLevel(level: string) {
    if (!scope || !selected || !selectedConnection || selectedConnection.configured === false
      || !isCurrent(scope) || original || blocked || connectionUnavailable) return;
    const thinking = thinkingLevels.find(item => item === level);
    if (level !== "" && thinking === undefined) return;
    const { connection_id, revision, model } = selected;
    setChoice({ scope, binding: { connection_id, revision, model,
      ...(thinking === undefined ? {} : { thinking_level: thinking }) } });
  }

  function attempt(): TaskLlmSendAttempt | undefined {
    if (!scope || !storageKey || !member || !selected || !ready || original || blocked || !isCurrent(scope)) return undefined;
    let requestId: string | undefined;
    const epoch = ownerEpoch.current;
    const ownsAttempt = () => epoch === ownerEpoch.current && isCurrent(scope);
    return {
      connection: selected,
      isCurrent: ownsAttempt,
      dispatch(id, draftVersion) {
        if (!ownsAttempt()) return false;
        try {
          if (readPending(storageKey)) return false;
          const turn = { member, requestId: id, draftVersion, connection: selected };
          localStorage.setItem(storageKey, JSON.stringify(turn));
          requestId = id;
          setRefusal(null);
          setPending({ scope, turn });
          return true;
        } catch {
          setStorageError(scope);
          return false;
        }
      },
      settle(outcome) {
        if (!requestId) return;
        try {
          if (readPending(storageKey)?.requestId !== requestId) return;
          localStorage.removeItem(storageKey);
        } catch {
          if (isCurrent(scope)) setStorageError(scope);
          return;
        }
        if (isCurrent(scope)) setPending(value =>
          value?.scope === scope && value.turn.requestId === requestId ? null : value);
        if (!ownsAttempt() || outcome === "model-not-used") return;
        if (outcome === "accepted") setChoice(null);
        else if (outcome !== "rejected") setRefusal({ scope, kind: outcome });
        else setCatalog(value => value?.scope === scope ? { ...value, status: "unavailable" } : value);
      },
    };
  }

  async function queryOriginal() {
    if (!task || !scope || !storageKey || !original || !isCurrent(scope) || checking.current && !checking.current.signal.aborted) return;
    const controller = new AbortController();
    checking.current = controller;
    const ownsRead = () => !controller.signal.aborted && isCurrent(scope);
    setReadback({ scope, status: "reading" });
    try {
      const receipt = await readAssistantConversationRequest(task.id, original.requestId, controller.signal);
      if (!ownsRead()) return;
      if (!matchesOriginalReceipt(receipt, task, original)) {
        setReadback({ scope, status: "unavailable" });
        return;
      }
      const fresh = await refresh();
      if (!ownsRead()) return;
      const stored = readPending(storageKey);
      if (fresh?.id !== task.id || fresh.workspace_id !== task.workspace_id
        || fresh.scope_kind !== "task" || fresh.scope_id !== task.scope_id
        || receipt.turn_id && !fresh.turns.some(turn => turn.id === receipt.turn_id)
        || (stored && !samePendingTurn(stored, original))) {
        setReadback({ scope, status: "unavailable" });
        return;
      }
      localStorage.removeItem(storageKey);
      setPending(null);
      setChoice(null);
      setReadback(null);
    } catch (cause) {
      if (ownsRead()) setReadback({ scope, status: cause instanceof CreationPlanApiError && cause.status === 404
        ? "missing" : "unavailable" });
    } finally {
      if (checking.current === controller) checking.current = null;
    }
  }

  return { scope, catalog: current, open: Boolean(scope && openScope === scope), toggle, pick, load, original, selected,
    blocked, ready, thinkingLevels, pickThinkingLevel, connectionUnavailable, deviceUnavailable, attempt, queryOriginal, readback: scope && readback?.scope === scope ? readback.status : null };
}
