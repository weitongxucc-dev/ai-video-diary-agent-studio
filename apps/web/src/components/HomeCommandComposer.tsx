"use client";
import { useAssistantSendAccess, type AssistantSendOutcome } from "@/hooks/useAssistantSendAccess";
import { taskLlmRefusal, taskLlmRejectedBeforeTurn, type TaskLlmSendAttempt } from "./useTaskLlmConnection";
import type { OpenAssistantResult } from "@/lib/types/assistant";

import { AlertCircle, LoaderCircle, RotateCcw, Undo2 } from "lucide-react";
import { Button } from "./ui/button";
import Image from "next/image";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { apiUrl, confirmCreationPlan, confirmCreationTaskEdit, previewCreationPlan, sendCreationTaskAssistantTurn, sendMaterialAssistantTurn, sendWorkspaceAssistantPlanTurn, undoCreationTaskTimeline, updateAssistantPlanPreview } from "@/lib/api";
import { CreationPlanApiError, isLocalEditNotResolved, localEditValidationFeedback } from "@/lib/api/creation-transport";
import { readCreationTaskTimelineRestore } from '@/lib/api';
import type { AssistantConversation, AssistantConversationTurn, CreationPlanPreview, CreationTask, CreationTaskEditConfirmResponse, CreationTaskEditPreviewResponse, MaterialAssistantResult, MaterialAssistantSelection, WorkspaceAssistantPlanTurnResponse } from "@/lib/types";
import { PreflightFacts } from "@/components/CreateProductionTaskForm";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { CreationRequestPanel } from "@/components/CreationRequestPanel";
import { PresenterShareSlider, type PresenterShare } from "@/components/PresenterShareSlider";
import { LipSyncQualitySelect, type LipSyncQuality } from "@/components/LipSyncQualitySelect";
import { useAssistantSelection, useAssistantKnowledgeReference, useAssistantMaterialReference, useAssistantProfileReference } from "./AssistantConversationProvider";
import { assistantConversationGoal, assistantTaskTurnResult, assistantTurnBudgetBlocked, assistantTurnMediaEditAuthorizationRefused, assistantTurnScriptWindowRequest, useAssistantConversation } from "@/components/useAssistantConversation";
import { AssistantConversationPanel, AssistantFailureMessage } from "@/components/AssistantConversationPanel";
import { editExecutionReadinessMessage } from './creation-task/stage-labels';
import { assistantSavedEdit, persistedTitleReplayInput, titleReplayIntent, type TitleReplayInput, type TitleReplayIntent } from "./creation-task/assistant-result-location";
import { CREATION_TASKS_CHANGED_EVENT } from './creation-task/task-list-facts';

import type { MaterialUsageContext } from "./ui/material-usage";

export type HomeCommandComposerProps = {
  assignLocation?: (url: string) => void;
  autoFocus?: boolean;
  task?: CreationTask | null;
  onTaskUpdated?: () => void | Promise<void>;
  legacyHistory?: ReactNode;
  sendAccess?: Pick<ReturnType<typeof useAssistantSendAccess>, "configured" | "reserve">;
  taskModelMember?: string | null;
  pageContext?: { pathname: string };
  taskContext?: {
    stage: string;
    materialUsage?: MaterialUsageContext;
    onReplaceClipFromMaterial?: (source: { assetId: string; segmentId: string; startSeconds: number; clipId: string; versionId: string }) => Promise<boolean>;
    timelinePresent?: boolean;
    localEditAvailable?: boolean;
    editConfirmationBlocked?: string;
    selectedObjectRefs: string[];
    getPlayheadMs: () => number | null;
    onTransferReply?: (turn: AssistantConversationTurn, replace: boolean) => void;
    transferDraftState?: "none" | "draft" | "confirmed";
    onOpenResultStage?: OpenAssistantResult;
    onOpenEditProposal?: (turn: AssistantConversationTurn) => void;
    onPreviewPinnedEdit?: () => void;
    onTaskEditSaved?: (result: CreationTaskEditConfirmResponse, conversationId: string) => void;
    prepareTitleReplay?: (intent: TitleReplayIntent) => (
      input: TitleReplayInput, isCurrent: () => boolean
    ) => Promise<string | undefined>;
  };
  materialContext?: {
    selection: MaterialAssistantSelection | null;
    label: string | null;
    onResult: (selection: MaterialAssistantSelection, result: MaterialAssistantResult) => void;
  };
};

const issueNames: Record<string, string> = {
  content_sources_missing: "缺少资料",
  template_voice_unavailable: "模板声音缺失",
  voice_language_unavailable: "声音不匹配",
  voice_authorization_missing: "缺少声音",
  voice_missing: "缺少声音",
  voice_model_unavailable: "配音未就绪",
  voice_reference_wav_unavailable: "缺少样本",
  approved_material_clips_missing: "缺少镜头",
  template_material_matches_missing: "镜头不匹配",
  person_render_unavailable: "口型未就绪",
};

function assignDocumentLocation(url: string) {
  window.location.assign(url);
}

function displayEditSummary(summary: string) {
  return summary.replace(/zh-CN字幕轨/g, "中文字幕").replace(/en-US字幕轨/g, "英文字幕");
}

function displayInvalidatedRefs(refs: string[]) {
  return [...new Set(refs.map((ref) => ref.endsWith(".srt") ? "字幕" : ref.endsWith(".mp4") ? "成片" : ref.endsWith(".png") || ref.endsWith(".jpg") ? "封面" : ref.endsWith(".wav") || ref.endsWith(".mp3") ? "声音" : "关联内容"))].join("、");
}

function voiceIsReady(preview: CreationPlanPreview) {
  return Boolean(preview.selected_voice) && !preview.blockers.some((item) => item.stage === "narration");
}

function EditMedia({ item, label }: { item: CreationTaskEditPreviewResponse["proposal"]["preview"]["after"]; label: string }) {
  return <>
    {item.image_url ? <Image alt={label} className="home-edit-preview__image" height={240} src={apiUrl(item.image_url)} unoptimized width={360} /> : null}
    {item.video_url ? <video aria-label={label} className="home-edit-preview__video" controls playsInline preload="metadata" src={apiUrl(item.video_url)} /> : null}
    {item.audio_url ? <audio aria-label={label} controls preload="metadata" src={apiUrl(item.audio_url)} /> : null}
  </>;
}

function appliedTaskReceiptKeys(conversation: AssistantConversation, taskId: string) {
  return conversation.turns.flatMap(turn => {
    const receipt = assistantTaskTurnResult(turn)?.continuation;
    const keys = receipt?.type === "business_result" && receipt.task_id === taskId && receipt.phase === "apply"
      && receipt.status === "confirmed" && receipt.operation_id && receipt.result_version_id
      ? [JSON.stringify([conversation.id, taskId, receipt.operation_id])] : [];
    const script = assistantTurnScriptWindowRequest(turn, taskId);
    if (script && (script.status === "saved" || script.status === "confirmed")) {
      keys.push(JSON.stringify([conversation.id, taskId, "script", script.request_id, script.operation,
        script.script_id, script.status, script.updated_at]));
    }
    return keys;
  });
}

export function HomeCommandComposer({ assignLocation = assignDocumentLocation, autoFocus = false, task = null, onTaskUpdated, materialContext, pageContext, taskContext, legacyHistory, sendAccess, taskModelMember }: HomeCommandComposerProps) {
  const selectionState = useAssistantSelection();
  const selectionSnapshot = JSON.stringify([selectionState?.version, selectionState?.items]);
  const latestSelectionSnapshot = useRef(selectionSnapshot);
  latestSelectionSnapshot.current = selectionSnapshot;
  const materialReference = useAssistantMaterialReference();
  const profileReference = useAssistantProfileReference()?.reference;
  const knowledgeReference = useAssistantKnowledgeReference()?.reference;
  const effectiveMaterialContext = materialReference?.reference ? {
    selection: materialReference.reference.selection, label: materialReference.reference.label,
    onResult: materialContext?.onResult ?? (() => undefined),
  } : materialReference && materialContext ? { ...materialContext, selection: null, label: null } : materialContext;
  materialContext = effectiveMaterialContext;
  const materialSelectionKey = materialContext
    ? materialContext.selection
      ? materialContext.selection.scope === "asset"
        ? `asset:${materialContext.selection.asset_id}`
        : `segment:${materialContext.selection.asset_id}:${materialContext.selection.segment_id}`
      : "browse"
    : null;
  const scopeKind = task ? "task" as const : "home" as const;
  const scopeId = task?.id ?? "home";
  const assistant = useAssistantConversation({ scope_kind: scopeKind, scope_id: scopeId });
  const persistedConversation = assistant.conversation;
  const isCurrentConversation = assistant.isCurrentConversation;
  const adoptionRevision = JSON.stringify(persistedConversation?.turns.flatMap(turn =>
    turn.events.filter(event => event.type === 'business_result' && 'phase' in event && event.phase === 'creation')
      .map(event => [turn.id, event])) ?? []);
  useEffect(() => {
    if (adoptionRevision !== '[]') window.dispatchEvent(new Event(CREATION_TASKS_CHANGED_EVENT));
  }, [adoptionRevision]);
  const [preview, setPreview] = useState<CreationPlanPreview | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [requestBinding, setRequestBinding] = useState<{ id: string; conversationId: string; revision: number } | null>(null);
  const [requestOpen, setRequestOpen] = useState(false);
  const [requestGoalsDraft, setRequestGoalsDraft] = useState<{ key: string; text: string } | null>(null);
  const [shareValue, setShareValue] = useState<PresenterShare>(20);
  const [qualityValue, setQualityValue] = useState<LipSyncQuality>("high");
  const [activePlanTurnId, setActivePlanTurnId] = useState<string | null>(null);
  const [shareUpdating, setShareUpdating] = useState(false);
  const shareRevision = useRef(0);
  const [proposalForConversation, setTaskPreview] = useState<{conversationId: string; preview: CreationTaskEditPreviewResponse} | null>(null);
  const taskPreview = !assistant.loading && proposalForConversation?.conversationId === assistant.conversation?.id
    ? proposalForConversation?.preview : null;
  const [taskPreviewOpen, setTaskPreviewOpen] = useState(false);
  const latestTaskFacts = useRef(task);
  latestTaskFacts.current = task;
  // A command return is not a task read; retain a read barrier until new immutable facts arrive.
  const [taskAwaitingRead, setTaskAwaitingRead] = useState<CreationTask | null>(null);
  const [taskVersionConflict, setTaskVersionConflict] = useState<CreationTask | null>(null);
  const awaitingTaskRead = Boolean(task && taskAwaitingRead === task);
  const awaitingVersionRead = Boolean(task && taskVersionConflict === task);
  const [restoreRequests,setRestoreRequests]=useState<Record<string,string>>({});
  const restoreRequest=task?restoreRequests[task.id]:undefined;
  const undoAvailable = task?.can_undo === true && !awaitingTaskRead && !restoreRequest;
  const ownSendAccess = useAssistantSendAccess(sendAccess ? null : task?.workspace_id ?? persistedConversation?.workspace_id ?? null);
  const modelAccess = sendAccess ?? ownSendAccess;
  const localEditAvailable = Boolean(task && taskContext?.localEditAvailable && !materialContext?.selection);
  const latestLocalEditAvailable = useRef(localEditAvailable);
  latestLocalEditAvailable.current = localEditAvailable;
  const [pending, setPending] = useState<"chat" | "confirm" | "undo" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [taskActionStatus, setTaskActionStatus] = useState<string | null>(null);
  const scopeRevision = useRef(0);
  const restoredPlanKey = useRef<string | null>(null);
  const replyPlanRequests = useRef(new Map<string, string>());
  const appliedTaskReads = useRef(new Set<string>());
  const consumedReplayInputs = useRef(new Set<string>());
  const sendRevision = useRef(0);
  useEffect(() => { setPending(null); setTaskActionStatus(null); }, [scopeKind, scopeId, assistant.conversation?.id]);
  useEffect(() => {
    scopeRevision.current += 1;
    setPreview(null); setPreviewOpen(false);
    setRequestBinding(null); setRequestOpen(false);
    setActivePlanTurnId(null);
    shareRevision.current += 1; setShareValue(20); setQualityValue("high"); setShareUpdating(false);
    setTaskPreview(null); setTaskPreviewOpen(false); setTaskAwaitingRead(null); setTaskVersionConflict(null);
    setError(null); setTaskActionStatus(null);
    restoredPlanKey.current = null;
    return () => { scopeRevision.current += 1; shareRevision.current += 1; };
  }, [task?.id, materialSelectionKey, pageContext?.pathname]);
  useEffect(() => {
    const saved = persistedConversation;
    if (scopeKind !== "task" || !onTaskUpdated || pending === "chat" || !saved || !isCurrentConversation(saved.id)) return;
    let needsRead = false;
    for (const key of appliedTaskReceiptKeys(saved, scopeId)) {
      if (appliedTaskReads.current.has(key)) continue;
      appliedTaskReads.current.add(key);
      needsRead = true;
    }
    if (needsRead) onTaskUpdated();
  }, [persistedConversation, isCurrentConversation, onTaskUpdated, pending, scopeId, scopeKind]);
  useEffect(() => {
    const saved = assistant.conversation;
    if (!saved) return;
    const planTurn = [...saved.turns].reverse().find((turn) =>
      (turn.result?.kind === "creation_request" && typeof turn.result.creation_request_id === "string")
      || (turn.result?.kind === "plan_preview"
      && typeof turn.result.plan_preview === "object"
      && turn.result.plan_preview !== null),
    );
    const key = `${saved.id}:${planTurn?.id ?? "none"}:${planTurn?.updated_at ?? ""}`;
    if (restoredPlanKey.current === key) return;
    const previousKey = restoredPlanKey.current;
    restoredPlanKey.current = key;
    const restored = planTurn?.result?.plan_preview as CreationPlanPreview | undefined;
    const requestId = planTurn?.result?.kind === "creation_request" ? planTurn.result.creation_request_id as string : null;
    setRequestBinding(requestId && scopeKind === "home" ? { id: requestId, conversationId: saved.id, revision: scopeRevision.current } : null);
    if (!previousKey?.startsWith(`${saved.id}:`)) setRequestOpen(false);
    setActivePlanTurnId(planTurn?.id ?? null);
    setPreview(restored ?? null);
    if (!previousKey?.startsWith(`${saved.id}:`)) setPreviewOpen(false);
    setShareValue(restored?.presenter_share_target ?? 20);
    setQualityValue(restored?.lipsync_quality ?? "high");
  }, [assistant.conversation, scopeId, scopeKind, pageContext?.pathname]);
  async function sendToAssistant(rawMessage: string, taskModel?: TaskLlmSendAttempt, localOnly = false) {
    const command = rawMessage.trim();
    if (!command || pending || awaitingVersionRead) return;
    const replayIntent = task ? titleReplayIntent(command) : undefined;
    const localReplay = localReplayDraft && replayIntent === "last-title-edit";
    if (taskModel && (!task || !taskModel.isCurrent())) return;
    if (localOnly && (!localEditAvailable || taskModel)) return;
    const attempt = localReplay || localOnly || taskModel ? null : modelAccess.reserve();
    if (!localReplay && !localOnly && !taskModel && !attempt) return;
    const referenceSnapshot = latestSelectionSnapshot.current;
    const timelineReferences = selectionState?.items.filter(item => "task_id" in item) ?? [];
    const pinned = timelineReferences.length === 1 ? timelineReferences[0] : null;
    const editorRefs = taskContext?.selectedObjectRefs;
    const editorSelection = selectionState?.version === 0 && selectionState.items.length === 0
      && task?.current_timeline_version_id && editorRefs?.length === 1 && editorRefs[0].startsWith("clip:")
      ? { selected_object_refs: [...editorRefs], playhead_ms: taskContext?.getPlayheadMs() ?? null, use_current_editor_selection: true }
      : null;
    const revision = scopeRevision.current;
    const requestRevision = ++sendRevision.current;
    const completeReplay = replayIntent && taskContext?.prepareTitleReplay?.(replayIntent);
    setPending("chat");
    setError(null);
    setTaskVersionConflict(null);
    setTaskActionStatus(null);
    setPreview(null);
    setPreviewOpen(false);
    setRequestBinding(null); setRequestOpen(false);
    setTaskPreview(null);
    setTaskPreviewOpen(false);
    let requestConversationId: string | null = null;
    let requestLocalTurnId: string | null = null;
    let sendOutcome: AssistantSendOutcome = "not-dispatched";
    let responseReceived = false;
    let turnStarted = false;
    let handledWithoutModel = false;
    try {
      if (!assistant.conversation) await assistant.createNew();
      const turn = assistant.beginTurn(command);
      requestConversationId = turn.conversationId;
      requestLocalTurnId = turn.localTurnId;
      const onConversationEvent = assistant.bindTurnEvents(turn.conversationId, turn.localTurnId);
      const onStreamEvent: typeof onConversationEvent = event => {
        onConversationEvent(event);
        if (event.type === "turn_started") turnStarted = true;
      };
      const expectedDraftVersion = await turn.draftCheckpoint;
      if (attempt?.isCurrent() === false || taskModel?.isCurrent() === false || !assistant.isCurrentConversation(turn.conversationId)
        || (localOnly && !latestLocalEditAvailable.current) || referenceSnapshot !== latestSelectionSnapshot.current) {
        const message = "会话或引用已切换；本轮没有发送，原要求已保留为草稿。";
        await assistant.failUnpersistedTurn(turn.conversationId, turn.localTurnId,
          message);
        if (assistant.isCurrentConversation(turn.conversationId)) setError(message);
        return;
      }
      if (taskModel && !taskModel.dispatch(turn.clientRequestId, expectedDraftVersion)) {
        await assistant.failUnpersistedTurn(turn.conversationId, turn.localTurnId,
          "本轮请求未发送，原要求已保留为草稿。");
        return;
      }
      sendOutcome = "dispatched";
      if (task) {
        const result = await sendCreationTaskAssistantTurn(task.id, {
          conversation_id: turn.conversationId,
          message: command,
          context_stage: pinned?.kind === "shot" ? "montage" : pinned?.kind === "subtitle" ? "subtitle_cover" : taskContext?.stage ?? task.stage,
          client_request_id: turn.clientRequestId,
          ...(taskModel ? { llm_connection: taskModel.connection } : {}),
          ...(localOnly ? { local_only: true } : {}),
          expected_draft_version: expectedDraftVersion,
          expected_reference_version: selectionState?.version,
          ...(taskContext?.editConfirmationBlocked ? { protect_manual_timeline_draft: true } : {}),
          expected_timeline_version_id: task.current_timeline_version_id, expected_timeline_sequence: task.timeline_sequence,
          ...(profileReference ? {selected_profile_reference:{kind:profileReference.kind,profile_id:profileReference.profile_id,version:profileReference.version}} : {}),
          ...(knowledgeReference ? {selected_knowledge_reference:{knowledge_item_id:knowledgeReference.knowledge_item_id,version:knowledgeReference.version,...(knowledgeReference.locator ? {locator:knowledgeReference.locator} : {})}} : {}),
          // With a saved selection, the API derives refs from its frozen CAS.
          // Removing a chip must not resurrect a page's previous local selection.
          ...(editorSelection ?? {
            selected_object_refs: selectionState ? [] : taskContext?.selectedObjectRefs ?? [],
            playhead_ms: localOnly ? null : timelineReferences.length ? pinned?.kind === "shot" ? pinned.start_ms ?? null : null : taskContext?.getPlayheadMs() ?? null,
          }),
        }, onStreamEvent);
        responseReceived = true;
        handledWithoutModel = result.provider === "local";
        taskModel?.settle(handledWithoutModel ? "model-not-used" : "accepted");
        const fresh = assistant.isCurrentConversation(turn.conversationId) ? await assistant.refresh() : null;
        const isCurrent = () => revision === scopeRevision.current && assistant.isCurrentConversation(turn.conversationId);
        if (!isCurrent()) return;
        setTaskPreview(result.edit_preview ? { conversationId: turn.conversationId, preview: result.edit_preview } : null);
        setTaskPreviewOpen(Boolean(result.edit_preview));
        const savedEdit = assistantSavedEdit(task.id, result);
        if (savedEdit) taskContext?.onTaskEditSaved?.(savedEdit, turn.conversationId);
        const replay = completeReplay && replayIntent && persistedTitleReplayInput(fresh, task, turn.conversationId, command, result, replayIntent);
        const replayKey = replay ? `${turn.conversationId}:${replay.turnId}` : null;
        const receiptKeys = fresh ? appliedTaskReceiptKeys(fresh, task.id) : [];
        let updated: void | Promise<void> = undefined;
        if (onTaskUpdated && (savedEdit || result.execution_action || result.topic_candidates || result.timeline_action || result.script_draft || result.storyboard_regeneration || result.segment_revision || result.timeline_restore
          || receiptKeys.some(key => !appliedTaskReads.current.has(key)))) {
          for (const key of receiptKeys) appliedTaskReads.current.add(key);
          updated = onTaskUpdated();
        }
        if (replay && replayKey && completeReplay && !consumedReplayInputs.current.has(replayKey)) {
          consumedReplayInputs.current.add(replayKey);
          if ("saved" in replay) await updated;
          const replayScopeCurrent = () => isCurrent() && requestRevision === sendRevision.current
            && latestSelectionSnapshot.current === referenceSnapshot;
          if (!replayScopeCurrent()) return;
          const status = await completeReplay(replay, replayScopeCurrent);
          if (replayScopeCurrent() && status) setTaskActionStatus(status);
        }
      } else {
        const result = (materialContext
          ? await sendMaterialAssistantTurn(command, turn.conversationId, materialContext.selection,
            turn.clientRequestId, expectedDraftVersion, onStreamEvent, selectionState?.version)
          : await sendWorkspaceAssistantPlanTurn(command, turn.conversationId,
          turn.clientRequestId, expectedDraftVersion, onStreamEvent, profileReference ? {kind:profileReference.kind,profile_id:profileReference.profile_id,version:profileReference.version} : undefined, knowledgeReference ? {knowledge_item_id:knowledgeReference.knowledge_item_id,version:knowledgeReference.version,...(knowledgeReference.locator ? {locator:knowledgeReference.locator} : {})} : undefined, selectionState?.version)) as WorkspaceAssistantPlanTurnResponse & { material_result?: MaterialAssistantResult };
        responseReceived = true;
        if (assistant.isCurrentConversation(turn.conversationId)) await assistant.refresh();
        if (assistant.isCurrentConversation(turn.conversationId) && materialContext?.selection && result.material_result) materialContext.onResult(materialContext.selection, result.material_result);
        if (revision !== scopeRevision.current || !assistant.isCurrentConversation(turn.conversationId)) return;
        setRequestBinding(result.creation_request ? { id: result.creation_request.id, conversationId: turn.conversationId, revision } : null);
        setRequestOpen(Boolean(result.creation_request));
        setPreview(result.creation_request ? null : result.plan_preview);
        setActivePlanTurnId(result.turn_id ?? null);
        setShareValue(result.plan_preview?.presenter_share_target ?? 20);
        setQualityValue(result.plan_preview?.lipsync_quality ?? "high");
        setPreviewOpen(!result.creation_request && Boolean(result.plan_preview));
      }
      if (assistant.isCurrentConversation(turn.conversationId)) await assistant.refresh();
    } catch (cause) {
      const validationFeedback = !turnStarted && !responseReceived ? localEditValidationFeedback(cause) : null;
      if (sendOutcome === "dispatched" && validationFeedback) handledWithoutModel = true;
      const versionConflict = !responseReceived && task && cause instanceof CreationPlanApiError
        && cause.status === 409 && cause.code === "creation_task_timeline_version_conflict";
      if (versionConflict && sendOutcome === "dispatched" && !turnStarted) sendOutcome = "rejected-before-credential";
      const rejected = taskModel ? taskLlmRejectedBeforeTurn(cause, turnStarted) : cause instanceof CreationPlanApiError
        && (cause.submissionEffect === "not_submitted" || cause.submissionEffect === "rejected");
      const permissionDenied = cause instanceof CreationPlanApiError && (cause.status === 401 || cause.status === 403);
      const feedback = responseReceived ? "已收到回复，暂时无法重新读取这次结果。请查看当前对话。"
        : sendOutcome === "not-dispatched" ? "这条要求尚未发送。请检查当前草稿后再试。"
          : permissionDenied ? "当前账号无法发送这条要求。请核对登录状态和作品权限。"
            : rejected ? "这条要求未能提交。请核对当前作品和输入。"
              : "暂时无法确认这条要求是否送达。请先查看当前对话中的结果。";
      const refusal = taskModel && sendOutcome === "dispatched" && !responseReceived
        ? taskLlmRefusal(cause, turnStarted) : null;
      const needsReadback = taskModel && sendOutcome === "dispatched" && !responseReceived && !rejected;
      let draftRecovered = false;
      let failureConfirmed = false;
      if (requestConversationId && requestLocalTurnId) {
        if (needsReadback) assistant.forgetUnconfirmedLocalTurn(requestConversationId, requestLocalTurnId);
        else draftRecovered = await assistant.failUnpersistedTurn(requestConversationId, requestLocalTurnId, feedback, turn => {
          failureConfirmed = assistantTurnBudgetBlocked(turn) || Boolean(task && assistantTurnMediaEditAuthorizationRefused(turn));
        });
      }
      if (!needsReadback && !responseReceived) taskModel?.settle(refusal ?? (handledWithoutModel ? "model-not-used" : "rejected"));
      if (revision === scopeRevision.current && (!requestConversationId || assistant.isCurrentConversation(requestConversationId))) {
        if (validationFeedback) {
          if (draftRecovered) throw cause;
          return;
        }
        if (localOnly && !turnStarted && draftRecovered && isLocalEditNotResolved(cause)) throw cause;
        if (failureConfirmed) return;
        if (versionConflict) {
          setTaskVersionConflict(latestTaskFacts.current);
          setError(null);
          onTaskUpdated?.();
        } else if (!needsReadback && !refusal) {
          setError(feedback);
        }
      }
    } finally {
      // The task endpoint can finish or refuse a precise edit before using a model connection.
      attempt?.finish(handledWithoutModel ? "not-dispatched" : sendOutcome);
      if (!requestConversationId || assistant.isCurrentConversation(requestConversationId)) setPending(null);
    }
  }

  async function confirmTaskPreview() {
    const conversationId = assistant.conversation?.id;
    if (!task || !taskPreview || !conversationId || pending) return;
    if (taskContext?.editConfirmationBlocked) { setError(taskContext.editConfirmationBlocked); return; }
    const revision = scopeRevision.current;
    setPending("confirm");
    setError(null);
    try {
      const result = await confirmCreationTaskEdit(task.id, taskPreview.proposal.id);
      if (revision !== scopeRevision.current || latestTaskFacts.current?.id !== task.id || !assistant.isCurrentConversation(conversationId)) return;
      setTaskPreview(null);
      setTaskPreviewOpen(false);
      const queued = "status" in result;
      if (!queued) {
        taskContext?.onTaskEditSaved?.(result, conversationId);
        setTaskAwaitingRead(latestTaskFacts.current);
      }
      setTaskActionStatus(queued ? "修改已排队，当前版本尚未更新。" : '修改已保存，可撤销。'+(editExecutionReadinessMessage(result.execution_readiness) ?? ''));
      onTaskUpdated?.();
    } catch (cause) {
      if (revision === scopeRevision.current && latestTaskFacts.current?.id === task.id) {
        const rejected = cause instanceof CreationPlanApiError
          && (cause.submissionEffect === "not_submitted" || cause.submissionEffect === "rejected");
        setError(rejected ? "这次修改未保存。查看当前作品后可重新预览。"
          : "暂时无法确认修改是否已保存。请先核对当前作品。");
        setTaskPreview(null);
        setTaskPreviewOpen(false);
        setTaskAwaitingRead(latestTaskFacts.current);
        onTaskUpdated?.();
      }
    } finally {
      if (revision === scopeRevision.current) setPending(null);
    }
  }

  async function undoTaskEdit() {
    if (!task || !undoAvailable || pending) return;
    const revision = scopeRevision.current;
    setPending("undo");
    setError(null);
    const requestId=crypto.randomUUID();
    setRestoreRequests(value=>({...value,[task.id]:requestId}));
    let writeReturned=false;
    try {
      await undoCreationTaskTimeline(task.id, {
        request_id:requestId,
        expected_timeline_version_id: task.current_timeline_version_id,
        expected_timeline_sequence: task.timeline_sequence,
      });
      writeReturned=true;
      if (revision !== scopeRevision.current || latestTaskFacts.current?.id !== task.id) return;
      const receipt=await readCreationTaskTimelineRestore(task.id,requestId);
      if (revision !== scopeRevision.current || latestTaskFacts.current?.id !== task.id) return;
      if (receipt.task_id!==task.id || receipt.request_id!==requestId) throw new Error('原撤销回执身份不一致');
      if (receipt.status==='applied' || receipt.status==='refused') setRestoreRequests(value=>{const next={...value};delete next[task.id];return next;});
      if (receipt.status !== "applied") setError(receipt.status === "refused" ? "这次撤销已被拒绝。请查看当前作品。"
        : "原撤销结果尚未确认，请查询原撤销结果。");
      else setTaskActionStatus('原修改的撤销已保存。'+(editExecutionReadinessMessage(receipt.execution_readiness) ?? ''));
      setTaskAwaitingRead(latestTaskFacts.current);
      onTaskUpdated?.();
    } catch (cause) {
      if (revision === scopeRevision.current && latestTaskFacts.current?.id === task.id) {
        const rejected = !writeReturned && cause instanceof CreationPlanApiError
          && (cause.submissionEffect === "not_submitted" || cause.submissionEffect === "rejected");
        if (rejected) setRestoreRequests(value=>{const next={...value};delete next[task.id];return next;});
        setError(rejected ? "这次撤销未执行。请先查看当前作品。"
          : "暂时无法读取原撤销结果，请查询原撤销结果。");
        setTaskAwaitingRead(latestTaskFacts.current);
        onTaskUpdated?.();
      }
    } finally {
      if (revision === scopeRevision.current) setPending(null);
    }
  }

  async function queryTaskRestore() {
    if (!task || !restoreRequest || pending) return;
    const revision=scopeRevision.current;
    setPending('undo');setError(null);
    try {
      const receipt=await readCreationTaskTimelineRestore(task.id,restoreRequest);
      if (revision!==scopeRevision.current || latestTaskFacts.current?.id!==task.id) return;
      if (receipt.task_id!==task.id || receipt.request_id!==restoreRequest) throw new Error('原撤销回执身份不一致');
      if (receipt.status==='applied' || receipt.status==='refused') setRestoreRequests(value=>{const next={...value};delete next[task.id];return next;});
      if (receipt.status !== "applied") setError(receipt.status === "refused" ? "这次撤销已被拒绝。请查看当前作品。"
        : "原撤销结果尚未确认，请查询原撤销结果。");
      else setTaskActionStatus('原修改的撤销已保存。'+(editExecutionReadinessMessage(receipt.execution_readiness) ?? ''));
      setTaskAwaitingRead(latestTaskFacts.current);onTaskUpdated?.();
    } catch {
      if (revision === scopeRevision.current && latestTaskFacts.current?.id === task.id)
        setError("暂时无法读取原撤销结果，请查询原撤销结果。");
    }
    finally {if (revision===scopeRevision.current) setPending(null);}
  }

  async function confirmPlan() {
    if (!preview?.confirmable || pending || shareUpdating || shareValue !== (preview.presenter_share_target ?? 20) || qualityValue !== (preview.lipsync_quality ?? "high")) return;
    const revision = scopeRevision.current;
    const conversationId = assistant.conversation?.id;
    setPending("confirm");
    setError(null);
    try {
      const plan = await confirmCreationPlan({
        goal: preview.goal, name: preview.name, target_count: preview.target_count,
        language: preview.language, aspect_ratio: preview.aspect_ratio,
        duration_target_seconds: preview.duration_target_seconds,
        presenter_share_target: preview.presenter_share_target ?? 20,
        lipsync_quality: preview.lipsync_quality ?? "high",
        ...(preview.template_id ? { template_id: preview.template_id, template_version: preview.template_version } : {}),
        preflight_fingerprint: preview.preflight_fingerprint,
      });
      if (revision !== scopeRevision.current || (conversationId && !assistant.isCurrentConversation(conversationId))) return;
      assignLocation(`/tasks/${encodeURIComponent(plan.creation_task.id)}`);
    } catch (cause) {
      if (revision === scopeRevision.current && (!conversationId || assistant.isCurrentConversation(conversationId))) {
        const rejected = cause instanceof CreationPlanApiError
          && (cause.submissionEffect === "not_submitted" || cause.submissionEffect === "rejected"
            || cause.status === 409 && cause.code === "creation_plan_preflight_stale");
        setError(rejected ? "这次未创建任务。请重新核对方案。"
          : "暂时无法确认任务是否已创建。请先查看作品列表。");
        setPreview(null);
        setPreviewOpen(false);
      }
    } finally {
      if (revision === scopeRevision.current && (!conversationId || assistant.isCurrentConversation(conversationId))) setPending(null);
    }
  }

  function startPlanFromReply(turn: AssistantConversationTurn) {
    const conversation = assistant.conversation;
    if (scopeKind !== "home" || task || !conversation
      || !assistant.isCurrentConversation(conversation.id) || turn.status !== "completed"
      || !turn.assistant_text.trim() || !conversation.turns.some(item => item.id === turn.id && item.status === "completed")) {
      setError("当前首页对话或完成回复已变化，没有带入其他内容。");
      return;
    }
    const key = `${conversation.id}:${turn.id}`;
    let requestId = replyPlanRequests.current.get(key);
    if (!requestId) {
      const storageKey = `ai-video-diary.reply-plan-request.v1:${conversation.id}:${turn.id}`;
      try {
        const saved = window.sessionStorage.getItem(storageKey);
        const savedRequestId = saved && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(saved)
          ? saved : null;
        requestId = savedRequestId ?? crypto.randomUUID();
        if (!savedRequestId) window.sessionStorage.setItem(storageKey, requestId);
      } catch {
        setError("浏览器暂存不可用，没有开始新任务；请恢复暂存后重试。");
        return;
      }
      replyPlanRequests.current.set(key, requestId);
    }
    const query = new URLSearchParams({
      new: "1", reply_conversation_id: conversation.id, reply_turn_id: turn.id,
      reply_request_id: requestId,
    });
    assignLocation(`/production?${query.toString()}`);
  }

  async function changePlanOptions(value: PresenterShare, quality: LipSyncQuality) {
    if (!preview || pending) return;
    setShareValue(value);
    setQualityValue(quality);
    setShareUpdating(true);
    setError(null);
    const revision = ++shareRevision.current;
    const scopeAtStart = scopeRevision.current;
    const conversationId = assistant.conversation?.id;
    const planTurnId = activePlanTurnId;
    try {
      const input = {
        goal: preview.goal, name: preview.name, target_count: preview.target_count,
        language: preview.language, aspect_ratio: preview.aspect_ratio,
        duration_target_seconds: preview.duration_target_seconds,
        presenter_share_target: value,
        lipsync_quality: quality,
        ...(preview.template_id ? { template_id: preview.template_id, template_version: preview.template_version } : {}),
      };
      const updated = conversationId && planTurnId
        ? await updateAssistantPlanPreview(conversationId, planTurnId, input)
        : await previewCreationPlan(input);
      if (revision === shareRevision.current && scopeAtStart === scopeRevision.current
        && (!conversationId || assistant.isCurrentConversation(conversationId))) setPreview(updated);
    } catch {
      if (revision === shareRevision.current && scopeAtStart === scopeRevision.current
        && (!conversationId || assistant.isCurrentConversation(conversationId))) {
        setError("暂时无法核对制作方案。请重新查看方案。");
        setPreview(null);
        setPreviewOpen(false);
      }
    } finally {
      if (revision === shareRevision.current && scopeAtStart === scopeRevision.current
        && (!conversationId || assistant.isCurrentConversation(conversationId))) setShareUpdating(false);
    }
  }

  const pathname = pageContext?.pathname ?? "/";
  const requestScopeKey = requestBinding ? `${scopeKind}:${scopeId}:${requestBinding.conversationId}:${requestBinding.revision}:${requestBinding.id}` : "";
  const localReplayDraft = Boolean(task && taskContext?.prepareTitleReplay && persistedConversation
    && titleReplayIntent(assistant.draftText) === "last-title-edit"
    && persistedConversation.turns.at(-1)?.status !== "running"
    && !["running", "waiting_result", "waiting_adoption", "waiting_identity", "waiting_unknown"]
      .includes(assistantConversationGoal(persistedConversation)?.goal.status ?? ""));

  return (
    <div className="home-composer">
      {!materialReference && materialContext?.selection ? <p className="home-composer__context" aria-label="当前素材对话范围" data-material-context>
        {materialContext.selection ? `当前范围：${materialContext.label ?? (materialContext.selection.scope === "asset" ? "整条素材" : "当前片段")}` : "当前未选中素材或片段。"}
      </p> : null}

      <AssistantConversationPanel
        autoFocus={autoFocus}
        legacyHistory={legacyHistory}
        materialUsage={taskContext?.materialUsage}
        busy={pending !== null || awaitingVersionRead}
        configured={modelAccess.configured || localReplayDraft}
        taskModel={Boolean(task)} taskModelMember={taskModelMember}
        composerActions={<>
          {taskContext?.onPreviewPinnedEdit ? <Button variant="ghost" type="button"
            disabled={pending !== null || awaitingVersionRead || !assistant.draftText.trim()}
            onClick={taskContext.onPreviewPinnedEdit}>精确预览修改</Button> : null}
          {task && undoAvailable && !taskContext?.timelinePresent ? <Button variant="ghost" className="assistant-recovery-action" disabled={pending !== null} onClick={() => void undoTaskEdit()} type="button" aria-label={pending === "undo" ? "撤销中" : "撤销修改"} title={`撤销“${task.name}”上一次已保存的修改`}>{pending === "undo" ? <LoaderCircle size={15} aria-hidden className="is-spinning"/> : <Undo2 size={15} aria-hidden/>}撤销作品修改</Button> : null}
          {task && restoreRequest ? <Button variant="ghost" className="assistant-recovery-action" disabled={pending !== null} onClick={() => void queryTaskRestore()} type="button" aria-label="查询原撤销结果" title="查询原请求的结果，不重复提交撤销">{pending === "undo" ? <LoaderCircle size={14} aria-hidden className="is-spinning"/> : <RotateCcw size={14} aria-hidden/>}查询原撤销结果</Button> : null}
        </>}
        input={assistant.draftText}
        inputLabel={task ? "任务对话要求" : materialContext ? "素材对话" : "制作要求"}
        onInput={(value) => { assistant.setDraftText(value); setPreview(null); setPreviewOpen(false); }}
        onConversationChange={() => { scopeRevision.current += 1; shareRevision.current += 1; setRequestBinding(null); setRequestOpen(false); setPending(null); setShareUpdating(false); setError(null); setTaskVersionConflict(null); }}
        onSend={sendToAssistant}
        onSendLocalEdit={localEditAvailable ? text => sendToAssistant(text, undefined, true) : undefined}
        onTransferReply={taskContext?.onTransferReply}
        transferDraftState={taskContext?.transferDraftState}
        onOpenResultStage={taskContext?.onOpenResultStage}
        onOpenEditProposal={taskContext?.onOpenEditProposal}
        onCreatePlanFromReply={scopeKind === "home" && !task ? startPlanFromReply : undefined}
        onOpenCreationRequest={scopeKind === "home" ? turn => {
          const id = turn.result?.creation_request_id;
          const conversationId = assistant.conversation?.id;
          if (typeof id !== "string" || !conversationId) return;
          setRequestBinding({ id, conversationId, revision: scopeRevision.current });
          setRequestOpen(true);
        } : undefined}
        scopeLabel={task ? task.name : materialContext ? (materialContext.label ?? (materialContext.selection ? "当前素材" : "素材库")) : pathname === "/" ? "首页创作" : "工作区对话"}
        state={assistant}
      />
      {taskActionStatus ? <p role="status" aria-live="polite">{taskActionStatus}</p> : null}
      {requestBinding && requestOpen && scopeKind === "home" && assistant.conversation?.id === requestBinding.conversationId ? <HomeCardDialog onClose={() => setRequestOpen(false)} title="创作目标"><CreationRequestPanel key={`${requestBinding.conversationId}:${requestBinding.revision}:${requestBinding.id}`} requestId={requestBinding.id} scopeKey={requestScopeKey} goalsDraft={requestGoalsDraft?.key === requestScopeKey ? requestGoalsDraft.text : ""} onGoalsDraftChange={text => setRequestGoalsDraft({ key: requestScopeKey, text })} isCurrentScope={() => requestBinding.revision === scopeRevision.current && assistant.isCurrentConversation(requestBinding.conversationId)} /></HomeCardDialog> : null}
      {preview && !requestBinding ? <button className="home-composer__open-card" onClick={() => setPreviewOpen(true)} type="button">查看方案</button> : null}
      {preview && previewOpen && !requestBinding ? <HomeCardDialog onClose={() => setPreviewOpen(false)} title="制作方案"><section className="home-composer__result" aria-label="制作方案">
        <div className="home-composer__result-head"><strong>{preview.name.replace(/^创作任务[:：]\s*/, "")}</strong><span>{preview.aspect_ratio} · {preview.duration_target_seconds} 秒</span></div>
        <div className="home-composer__result-facts"><span>镜头 {preview.approved_clip_count}</span><span>{voiceIsReady(preview) ? "声音已就绪" : "声音待处理"}</span><span>{preview.language === "en-US" ? "英文" : preview.language === "zh-CN/en-US" ? "中英双语" : "中文"}</span></div>
        <PresenterShareSlider disabled={pending !== null} onChange={(value) => void changePlanOptions(value, qualityValue)} value={shareValue} />
        <LipSyncQualitySelect disabled={pending !== null || shareValue === 0} onChange={(value) => void changePlanOptions(shareValue, value)} value={qualityValue} />
        {preview.blockers.length ? <details className="home-composer__issues" open>
          <summary><AlertCircle size={15} />{preview.confirmable ? "可先建任务" : "先处理"}<span>{preview.blockers.map((item) => issueNames[item.reason] ?? "制作受限").join(" · ")}</span></summary>
          <div>{preview.blockers.map((item, index) => <article key={`${item.reason}-${index}`}>
            <strong>{issueNames[item.reason] ?? "制作受限"}</strong><p>{item.impact}</p><p>{item.repair_action}</p>
          </article>)}</div>
        </details> : null}
        <div className="home-composer__result-actions"><details className="home-composer__facts"><summary>查看依据</summary><PreflightFacts preview={preview} /></details>
          <button className="composer-submit" disabled={!preview.confirmable || pending !== null || shareUpdating || shareValue !== (preview.presenter_share_target ?? 20) || qualityValue !== (preview.lipsync_quality ?? "high")} onClick={() => void confirmPlan()} type="button">{pending === "confirm" ? "创建中" : shareUpdating ? "检查中" : "创建任务"}</button></div>
      </section></HomeCardDialog> : null}
      {taskPreview ? <button className="home-composer__open-card" onClick={() => setTaskPreviewOpen(true)} type="button">查看修改</button> : null}
      {taskPreview && taskPreviewOpen ? <HomeCardDialog onClose={() => setTaskPreviewOpen(false)} title="修改预览">
        <div className="home-edit-preview">
          <strong>{displayEditSummary(taskPreview.proposal.summary)}</strong>
          {taskPreview.proposal.preview.text_changes?.length ? <div className="home-edit-preview__text-changes">{taskPreview.proposal.preview.text_changes.map((change) => <div key={change.cue_id}><section><span>修改前</span><p>{change.before}</p></section><section><span>修改后</span><p>{change.after}</p></section></div>)}</div> : <div className="home-edit-preview__comparison">
            <section><span>修改前</span><strong>{taskPreview.proposal.preview.before.label}</strong><p>{taskPreview.proposal.preview.before.detail}</p><EditMedia item={taskPreview.proposal.preview.before} label="修改前效果" /></section>
            <section><span>修改后</span><strong>{taskPreview.proposal.preview.after.label}</strong><p>{taskPreview.proposal.preview.after.detail}</p><EditMedia item={taskPreview.proposal.preview.after} label="修改后效果" /></section>
          </div>}
          {taskPreview.proposal.invalidated_refs.length ? <p>需重做：{displayInvalidatedRefs(taskPreview.proposal.invalidated_refs)}</p> : null}
          {taskPreview.proposal.external_effects.length ? <details className="home-edit-preview__effects"><summary>其他影响</summary><p>{taskPreview.proposal.external_effects.join("；")}</p></details> : null}
          <div className="home-edit-preview__actions"><button onClick={() => setTaskPreviewOpen(false)} type="button">先不改</button><button className="composer-submit" disabled={pending !== null} onClick={() => void confirmTaskPreview()} type="button">{pending === "confirm" ? "修改中" : "确认修改"}</button></div>
        </div>
      </HomeCardDialog> : null}
      {error ? <div className="home-composer__error" role="alert"><AssistantFailureMessage summary={error}/></div> : null}
      {taskVersionConflict && taskVersionConflict.id === task?.id ? <p role="status">{awaitingVersionRead
        ? "作品版本已变化，正在重新读取；原要求与引用保持原值，暂不发送。"
        : "当前作品已重新读取，请核对内容与引用后再发送；原要求已保留。"}</p> : null}
      {awaitingTaskRead ? <p role="status">正在回读当前草稿，撤销暂不可用。</p> : null}
    </div>
  );
}
