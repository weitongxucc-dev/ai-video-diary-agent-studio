"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { listLlmConnections, type LlmConnection } from "@/lib/api/llm-connections";
import { readAssistantConversationRequest } from "@/lib/api/assistant";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { thinkingLevels as standardThinkingLevels, useDialogPreferences } from "@/lib/dialog-preferences";
import type { AssistantConversation, AssistantDefaultLlm, TaskLlmConnectionBinding, TaskLlmThinkingLevel } from "@/lib/types/assistant";
import { connectionModelOptions, workspaceModelOption, type DialogModelOption } from "./dialog-model-options";
import { useDialogMember } from "./useDialogMember";

type PendingTurn = { member: string; requestId: string; draftVersion: number; connection: TaskLlmConnectionBinding };
type Catalog = { scope: string; status: "loading" | "ready" | "unavailable"; items: LlmConnection[] };
type ModelChoice = { scope: string; option: DialogModelOption | null; effort?: TaskLlmThinkingLevel };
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
  return (error.status === 403 || error.status === 409 || error.status === 503) && error.code === "llm_connection_unavailable"
    ? "connection-unavailable" : null;
}

function sameTurnBinding(item: unknown, binding: TaskLlmConnectionBinding) {
  if (!sameConnection(item, binding)) return false;
  const candidate = item as Partial<TaskLlmConnectionBinding>;
  return candidate.provider === binding.provider
    && (candidate.thinking_level ?? undefined) === binding.thinking_level;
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
  const { connection } = pending;
  // Stored records are untyped. The legacy connection ID type is open-ended.
  const invalidBinding = connection.connection_id === "default"
    ? typeof connection.provider !== "string" || !connection.provider.trim()
      || !connection.model.trim() || !connection.revision.trim()
    : connection.provider !== undefined;
  if (invalidBinding) throw new Error("无法读取原发送记录。");
  return pending;
}

export function useTaskLlmConnection(conversation: AssistantConversation | null, enabled: boolean,
  refresh: () => Promise<AssistantConversation | null>, suppliedMember?: string | null,
  defaultLlm?: AssistantDefaultLlm | null, allowOverride = true) {
  const { member, memberVersion, ownsMember } = useDialogMember(Boolean(conversation), suppliedMember, conversation?.scope_kind === "task");
  const personal = useDialogPreferences(conversation?.workspace_id, member, ownsMember);
  const ownerEpoch = useRef(0);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [choice, setChoice] = useState<ModelChoice | null>(null);
  const [openScope, setOpenScope] = useState<string | null>(null);
  const [pending, setPending] = useState<{ scope: string; turn: PendingTurn } | null>(null);
  const [readback, setReadback] = useState<{ scope: string; status: Readback } | null>(null);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<{ scope: string; kind: ConnectionRefusal; connection: TaskLlmConnectionBinding } | null>(null);
  const listing = useRef<AbortController | null>(null);
  const checking = useRef<AbortController | null>(null);
  const [matchedTurn, setMatchedTurn] = useState<{ scope: string; original: PendingTurn; id: string } | null>(null);

  const task = enabled && conversation?.scope_kind === "task" ? conversation : null;
  const storageKey = task ? "ai-video-diary.task-llm-request.v1:" +
    JSON.stringify([task.workspace_id, task.scope_id, task.id]) : null;
  const scope = member && storageKey ? JSON.stringify([member, storageKey]) : null;
  const scopeRef = useRef(scope);
  if (scopeRef.current !== scope) {
    ownerEpoch.current += 1;
    scopeRef.current = scope;
  }
  const isCurrent = useCallback((expected: string) =>
    Boolean(member && ownsMember(member, memberVersion) && scopeRef.current === expected), [member, memberVersion, ownsMember]);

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
      ownerEpoch.current += 1;
      listing.current?.abort();
      checking.current?.abort();
      window.removeEventListener("storage", storageChanged);
    };
  }, [member, memberVersion, scope, storageKey]);

  const current = scope && catalog?.scope === scope ? catalog : null;
  const original = scope && pending?.scope === scope ? pending.turn : null;
  const activeChoice = scope && choice?.scope === scope ? choice : null;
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
  const currentRefusal = allowOverride && refusal?.scope === scope ? refusal : null;
  const connectionUnavailable = currentRefusal?.kind === "connection-unavailable";
  const deviceUnavailable = currentRefusal?.kind === "device-unavailable";
  const workspaceModel = workspaceModelOption(defaultLlm);
  const options = connectionModelOptions(current?.items ?? []);
  const preferredKey = allowOverride && scope ? personal.preferences.defaultModel : null;
  const preferredModel = preferredKey ? options.find(option => option.key === preferredKey) : workspaceModel;
  const intendedModel = activeChoice ? activeChoice.option : preferredModel;
  const effort = activeChoice ? activeChoice.effort : intendedModel && scope && allowOverride
    ? personal.preferences.modelEffort[intendedModel.key] : undefined;
  const extraIntended = activeChoice ? Boolean(intendedModel && intendedModel.connection_id !== "default") : Boolean(preferredKey);
  const effectiveKey = activeChoice ? activeChoice.option?.key ?? workspaceModel?.key : preferredKey ?? workspaceModel?.key;
  const currentOption = extraIntended ? options.find(option => option.key === effectiveKey) : workspaceModel;
  const advertised = currentOption && (!intendedModel || intendedModel.key === currentOption.key)
    && (!activeChoice?.option || activeChoice.option.revision === currentOption.revision)
    && (!extraIntended || current?.status === "ready") ? currentOption : null;
  const wantsOverride = Boolean(extraIntended || (effort !== undefined && intendedModel));
  const overrideIncompatible = !allowOverride && wantsOverride;
  const wantsBinding = Boolean(allowOverride && task && (workspaceModel || activeChoice?.option || wantsOverride || currentRefusal));
  const selectionChecking = allowOverride && extraIntended && (!current || current.status === "loading");
  const thinkingLevels = allowOverride ? advertised?.thinkingLevels ?? [] : [];
  // A saved extra model may send automatically only after an affirmative observation.
  const mustConfirmPreferences = Boolean(scope && allowOverride && !activeChoice && personal.preferenceReadFailed);
  const canBind = scope && advertised?.revision
    && (advertised.connection_id === "default" || advertised.configured === true || Boolean(activeChoice))
    && (effort === undefined || thinkingLevels.includes(effort)) && !connectionUnavailable && !mustConfirmPreferences;
  let selected: TaskLlmConnectionBinding | null = null;
  if (wantsBinding && advertised?.revision && canBind) {
    const fields = { revision: advertised.revision, model: advertised.model,
      ...(effort === undefined ? {} : { thinking_level: effort }) };
    const candidate = advertised.connection_id === "default"
      ? { ...fields, connection_id: "default" as const, provider: advertised.provider }
      : { ...fields, connection_id: advertised.connection_id };
    // A definite device refusal permits an explicit retry of that exact binding.
    if (!currentRefusal || sameTurnBinding(currentRefusal.connection, candidate)) selected = candidate;
  }
  const selectionBlocked = mustConfirmPreferences || overrideIncompatible || (wantsBinding && !selected);
  const latestBinding = useRef(selected);
  latestBinding.current = selected;

  const load = useCallback(() => {
    if (!scope || !isCurrent(scope) || !allowOverride) return;
    listing.current?.abort();
    const controller = new AbortController();
    listing.current = controller;
    setCatalog(value => ({ scope, status: "loading", items: value?.scope === scope ? value.items : [] }));
    void listLlmConnections(controller.signal).then(({items}) => {
      if (controller.signal.aborted || !isCurrent(scope)) return;
      setCatalog({ scope, status: "ready", items });
    }).catch(() => {
      if (!controller.signal.aborted && isCurrent(scope))
        setCatalog(value => ({ scope, status: "unavailable", items: value?.scope === scope ? value.items : [] }));
    });
  }, [scope, isCurrent, allowOverride]);

  useEffect(() => {
    if (preferredKey && !activeChoice && !current && !original && !blocked) load();
  }, [preferredKey, activeChoice, current, original, blocked, load]);

  function toggle() {
    if (!scope || !isCurrent(scope) || original || blocked) return;
    if (openScope === scope) { setOpenScope(null); return; }
    setOpenScope(scope);
    load();
  }

  function pick(item?: DialogModelOption | LlmConnection, keepOpen = false) {
    if (!scope || !isCurrent(scope) || original || blocked || !allowOverride) return;
    const option = item && ("key" in item ? options.find(model => model.key === item.key && model.revision === item.revision)
      : options.find(model => model.connection_id === item.connection_id && model.revision === item.revision && model.model === item.model));
    if (item && (current?.status !== "ready" || !option)) return;
    // Choosing the workspace default is also the recovery route from a stale model or effort.
    setChoice(option ? { scope, option, effort: personal.preferences.modelEffort[option.key] } : { scope, option: workspaceModel });
    setRefusal(null);
    if (!keepOpen) setOpenScope(null);
  }

  function cancelTemporarySelection() {
    if (!scope || !activeChoice?.option || !isCurrent(scope) || original || blocked) return;
    // This draft follows the workspace after the user's explicit cancellation.
    setChoice({ scope, option: null });
    setRefusal(null);
    setOpenScope(null);
  }

  function pickThinkingLevel(level: string) {
    if (!scope || !advertised?.revision || !isCurrent(scope) || original || blocked || !allowOverride
      || connectionUnavailable || deviceUnavailable) return;
    const effort = thinkingLevels.find(item => item === level);
    if (level !== "" && effort === undefined) return;
    setChoice({ scope, option: advertised, effort });
  }

  function captureImplicitSelection() {
    if (!scope || !activeChoice || activeChoice.option || selectionBlocked || original || blocked) return undefined;
    const epoch = ownerEpoch.current;
    return () => {
      if (epoch === ownerEpoch.current && isCurrent(scope))
        setChoice(value => value === activeChoice ? null : value);
    };
  }

  function attempt(): TaskLlmSendAttempt | undefined {
    if (!scope || !storageKey || !member || !selected || original || blocked || !isCurrent(scope)) return undefined;
    let requestId: string | undefined;
    const epoch = ownerEpoch.current;
    const ownsAttempt = () => epoch === ownerEpoch.current && isCurrent(scope);
    return {
      connection: selected,
      isCurrent: ownsAttempt,
      dispatch(id, draftVersion) {
        if (!ownsAttempt() || !latestBinding.current || !sameTurnBinding(latestBinding.current, selected)) return false;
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
          const stored = readPending(storageKey);
          if (!stored || stored.member !== member || stored.requestId !== requestId || !sameTurnBinding(stored.connection, selected)) return;
          localStorage.removeItem(storageKey);
        } catch {
          if (isCurrent(scope)) setStorageError(scope);
          return;
        }
        if (isCurrent(scope)) setPending(value =>
          value?.scope === scope && value.turn.requestId === requestId ? null : value);
        if (!ownsAttempt() || outcome === "model-not-used") return;
        if (outcome === "accepted") setChoice(value => value === activeChoice ? null : value);
        else if (outcome !== "rejected") setRefusal({ scope, kind: outcome, connection: selected });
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
      if (receipt.outcome === "consumed") setChoice(value => value === activeChoice ? null : value);
      setReadback(null);
    } catch (cause) {
      if (ownsRead()) setReadback({ scope, status: cause instanceof CreationPlanApiError && cause.status === 404
        ? "missing" : "unavailable" });
    } finally {
      if (checking.current === controller) checking.current = null;
    }
  }

  return { ...personal, scope, catalog: current, options, workspaceModel, effectiveKey, intendedModel, effort,
    canChooseModels: Boolean(scope && allowOverride),
    open: Boolean(scope && openScope === scope), toggle, pick, load, original, selected,
    blocked, ready: Boolean(selected), selectionBlocked, selectionChecking, overrideIncompatible, thinkingLevels, pickThinkingLevel,
    requiresSelectionConfirmation: Boolean(activeChoice || wantsOverride || mustConfirmPreferences || currentRefusal),
    connectionUnavailable, deviceUnavailable, cancelTemporarySelection, captureImplicitSelection, attempt, queryOriginal,
    readback: scope && readback?.scope === scope ? readback.status : null };
}
