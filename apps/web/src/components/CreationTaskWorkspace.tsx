"use client";
import { useAssistantSendAccess, type AssistantSendOutcome } from "@/hooks/useAssistantSendAccess";
import { WorkspacePanelContext, useWorkspacePage, useWorkspaceViewState } from "./workbench/context";

import { ASSISTANT_LOCATE_REFERENCE_EVENT, readAssistantLocateReference, referenceAssistantSelection, type SelectedAssistantReference } from "@/lib/assistant-reference";
import { useWorkspaceSearchParams as useSearchParams } from "./workbench/context";
import { canAddFirstSubtitle, canOpenStage, hasCurrentReviewOutput, hasSavedTimeline } from "./creation-task/stage-navigation";
import { editExecutionReadinessMessage } from './creation-task/stage-labels';
import { saveTaskVideo, saveTaskCover, saveTaskSubtitles, type SaveFeedback } from "./creation-task/output-saving";
import { ReviewOutputView } from "./creation-task/ReviewOutputView";
import { NarrationAuditionPicker } from "./creation-task/NarrationAuditionPicker";
import { NarrationPreparation, voiceVersionKey } from "./creation-task/NarrationPreparation";
import type { AuditionVoice } from "./creation-task/DeliveryVoiceSample";
import { ScriptWindowStart } from "./creation-task/ScriptWindowEditor";
import { useScriptGenerationRequest } from "./creation-task/useScriptGenerationRequest";
import { TopicSelection } from "./creation-task/TopicSelection";
import { useEditorPosition } from "./creation-task/useEditorPosition";
import { useCreationExecution } from "./creation-task/useCreationExecution";
import type { TaskMediaJob, TaskMediaResultMap, CreationTaskNarrationVoiceSelectionRequest } from "@/lib/types";
import { confirmProvidedCreationTaskTopic, getAssistantScriptContext, getCreationTaskNarrationVoiceSelection, saveCreationTaskPresenterSelection } from "@/lib/api/creation-tasks";
import { getCreationExecution, readCreationTaskTimelineRestore } from '@/lib/api';
import { useLocalMemberIdentity } from "@/hooks/useLocalMemberIdentity";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { ensureLocalMemberIdentity } from "@/lib/local-member-auth";
import { createClient } from "@/lib/supabase/client";
import { CreationPlanApiError } from "@/lib/api";
import { isLocalEditNotResolved, localEditValidationFeedback } from "@/lib/api/creation-transport";
import { Tabs, TabsContent } from "./ui/tabs";
import { Button } from "./ui/button";
import { MediaVisibility } from "./ui/media-visibility";
import { EditingStatusTray, InlineEditingDetails } from "./creation-task/EditingStatusTray";
import { AdoptedSourceClips } from "./creation-task/AdoptedSourceClips";
import { matchesRecoveredSource, SourceRevisionRecovery } from "./creation-task/SourceRevisionRecovery";
import type { SourceRevisionRecoveryReceipt } from "@/lib/api/source-revision-recovery";
import { TaskViewNavigation } from "./creation-task/TaskViewNavigation";
import { TaskSaveState, TaskOutputActions, TimelineEditingActions, SelectedObjectReferenceAction } from "./creation-task/TaskActions";

import { SubtitleCueEditor, SubtitleWorkspace } from "./SubtitleWorkspace";
import { FirstSubtitleCueEditor } from "./creation-task/FirstSubtitleCueEditor";
import { GraphicOverlayEditor } from "./GraphicOverlayEditor";
import { DesktopVoiceRecorder } from "./DesktopVoiceRecorder";
import { TimelineHistoryPanel } from "./TimelineVersionHistory";
import { CandidateComparisonView, type CandidateComparisonTarget } from "./creation-task/TimelineCandidateComparison";
import { SourceClipCutPanel, type SourceClipCutTarget } from "./creation-task/SourceClipCut";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ResourceVisualAdoption } from "./resource-library/ResourceVisualAdoption";
import { EditorPaneMount } from "./workbench/EditorPaneMount";
import { creationTaskShortStatus, creationTaskStatusPresentation } from "@/lib/creation-task-status";
import { CheckCircle2, Clapperboard, FileText, LoaderCircle } from "lucide-react";
import { useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { useAssistantSelection, useAssistantReferenceStatus, useAssistantKnowledgeReference, useAssistantMaterialReference, useAssistantProfileReference } from "./AssistantConversationProvider";
import { assistantTurnBudgetBlocked, assistantTurnMediaEditAuthorizationRefused, useAssistantConversation } from "@/components/useAssistantConversation";
import { AppShell } from "@/components/AppShell";
import { taskLlmRefusal, taskLlmRejectedBeforeTurn, type TaskLlmSendAttempt } from "./useTaskLlmConnection";
import { HomeCommandComposer, type HomeCommandComposerProps } from "@/components/HomeCommandComposer";
import { getCreationTaskMediaJob, taskMediaJobMatchesContext, getCreationTaskGraphicSources, cancelCreationTaskMediaJob, resolveCreationTaskMediaResponse, TaskMediaJobError, confirmCreationTaskEdit, confirmCreationTaskScript, transferAssistantReplyToScript, confirmCreationTaskTopic, generateCreationTaskPersonRender, generateCreationTaskTopics, getCreationTaskMontageClipCandidates, getCreationTaskTopics, getCreationPlan, getCreationTaskWorkspace, getCreationTaskTimelineVersion, getCreationTaskScriptSections, getCreationTaskEditPreview, setCreationPlanVisibility, setCreationTaskVisibility, initializeCreationTaskTimeline, startCreationExecution, resumeCreationExecution, cancelCreationExecution, previewCreationTaskEdit, sendCreationTaskAssistantTurn, sendMaterialAssistantTurn, previewCompoundSelection, previewCreationTaskExactEdit, applyCreationTaskExactEdit, getCreationTaskEditRequest, selectCreationTaskNarrationVoice, listCreationTaskRecordings, adoptCreationTaskRecording, undoCreationTaskTimeline, redoCreationTaskTimeline } from "@/lib/api";
import type { SpeechCut } from "./creation-task/SpeechDocument";
import type { CreationTask, AssistantConversationTurn, CreationTaskQualityCheck, CreationTaskExactEditInput, CreationTaskClipMetadataInput, CreationTaskMetadataSaveInput, CreationTaskEditConfirmResponse, CreationTaskEditPreviewResponse, CreationTaskAssistantTurnResponse, CreationTaskRecording, CreationTaskTopicsResponse, CreationTaskWorkspace as WorkspaceState, CreationExecutionStatus, MontageClipCandidate } from "@/lib/types";
import styles from "./CreationTaskWorkspace.module.css";
import { LayoutInspector } from "./creation-task/PictureLayout";
import { AudioTimelineTracks, AudioTimelineInspector } from "./AudioTimelineEditor";
import { previewCreationTaskAudio, previewCreationTaskVisual, saveCreationTaskRecording } from "@/lib/api";
import type { AudioEditInput, VisualEditInput } from "@/lib/types";
import { SaveVideoTemplateForm } from "./SaveVideoTemplateForm";
import { useClipSplitDraft, useSourceRangeDraft } from "./creation-task/useManualTimelineDraft";
import { VideoEditingStage, VideoClipInspector, VideoClipQuickEditor, createVideoClipDraft, hasPendingClipTrim, editorTime, type CaptureReplayPermission, type TitleReplayRequest, type VideoClipDraft } from "./VideoEditor";
import editorUi from "./VideoEditor.module.css";
import type { BusyAction, PendingLocalEdit } from './creation-task/edit-context';
import type { OpenAssistantResult } from "@/lib/types/assistant";
import { assistantSavedEdit, assistantTaskJobReadKey, matchesTitlePublication, originalProductionJob, savedAssistantResultLocation, savedTitleEditTarget, timelineEditTarget, timelineEditTargetLabel, titlePublicationCandidate, type TimelineEditTarget, type TitleReplayInput, type TitleReplayIntent, type OriginalProductionJob } from "./creation-task/assistant-result-location";
import { savedAssistantAudioResult } from "./creation-task/assistant-result-audio";
import type { WorkspaceView } from './creation-task/stage-navigation';
import { queuedEditNotice } from './creation-task/edit-context';
import { productStages, stageLabels, defaultWorkspaceView, productStageState } from './creation-task/stage-navigation';
import { errorDetails } from './creation-task/request-errors';
import { TaskIssue } from './creation-task/TaskIssue';
import { ClipPreviewPreparationPanel } from './ClipPreviewPreparationPanel';
import { Inspector, SubtitleCoverInspector } from './creation-task/TaskInspector';
import { ConfirmedTopicView } from './creation-task/TopicStage';
import { ReadonlyScriptsView, ConfirmedScriptView, ScriptGenerationStatus, ScriptLibrarySave, PlanReplyDraftAction, ScriptEditor } from './creation-task/ScriptStage';
import { NarrationDurationReviewPanel, NarrationResultView, SegmentProductionPanel } from './creation-task/NarrationStage';
import { PersonStageView } from './creation-task/PersonStage';
import { CreationExecutionPanel } from './creation-task/CreationExecutionPanel';
import { EditPreviewCard, EditSourcePages, editSourcePages } from './creation-task/EditPreviewCard';
import { ContextCommandBar, TaskConversationHistory } from './creation-task/TaskConversation';
import { MaterialScopePicker } from './creation-task/MaterialScopePicker';
import { PrepareMaterialsView } from './creation-task/PrepareMaterialsView';
import { PublishStageView } from './creation-task/PublishStageView';
import { FinalVideoQualityCheck } from './creation-task/FinalVideoQualityCheck';
import { JobProgressPanel, NativeOperationsPanel } from './creation-task/TaskJobProgress';

export type Props = {
  initialWorkspace: WorkspaceState;
  initialTopics: CreationTaskTopicsResponse | null;
  initialTasks: CreationTask[];
};

type CanvasEditInput = Extract<CreationTaskExactEditInput, { operation_type: "ChangeCanvas" }>;
type MetadataEditInput = CanvasEditInput | CreationTaskClipMetadataInput | Extract<CreationTaskExactEditInput, { operation_type: "RemoveTimelineRanges" | "EditVideoTrack" | "AddFirstSubtitleCue" | "UpdateSubtitleCue" | "ConfigureSubtitleTrack" | "EditGraphicOverlay" | "InsertClipAtPlayhead" | "OverwriteClipAtPlayhead" }>;

function isMetadataSaveInput(input: CreationTaskExactEditInput): input is MetadataEditInput {
  return (input.operation_type === "ConfigureSubtitleTrack" && input.target_language === "en-US")
    || (input.operation_type==='EditGraphicOverlay'&&input.graphic_overlay?.kind==='template') || ["ChangeCanvas", "RemoveTimelineRanges", "EditVideoTrack", "InsertClipAtPlayhead", "OverwriteClipAtPlayhead", "AddFirstSubtitleCue", "UpdateSubtitleCue", "ChangeCrop", "ChangeClipSpeed", "SetClipLock", "ConfirmClip", "ReplaceClip", "TrimClip", "SplitClip", "ReorderClip"].includes(input.operation_type);
}

type WorkspaceMetadataSaveInput = MetadataEditInput & Pick<CreationTaskMetadataSaveInput,
  "request_id" | "expected_timeline_version_id" | "expected_timeline_sequence">;

type PendingMetadataSave = {
  memberId: string;
  taskId: string;
  workspaceId: string;
  input: WorkspaceMetadataSaveInput;
  awaitingRefresh?: boolean;
  submissionError?: ReturnType<typeof errorDetails>;
};

type WorkspaceIssue = ReturnType<typeof errorDetails> & {
  topicGeneration?: true;
  metadataSave?: { input: WorkspaceMetadataSaveInput; status?: number; effect?: "not_submitted" | "not_applied" };
};

function metadataSaveSubject(input: MetadataEditInput): { view: WorkspaceView; action: string } {
  switch (input.operation_type) {
    case "ConfigureSubtitleTrack": return { view: "subtitle_cover", action: "生成英文字幕" };
    case "AddFirstSubtitleCue": return { view: "subtitle_cover", action: "保存首条字幕" };
    case "UpdateSubtitleCue": return { view: "subtitle_cover", action: "保存字幕修改" };
    case "EditGraphicOverlay": return { view: "montage", action: "保存动画图层修改" };
    case "InsertClipAtPlayhead": return { view: "montage", action: "插入镜头" };
    case "OverwriteClipAtPlayhead": return { view: "montage", action: "覆盖镜头" };
    case "ChangeCanvas": return { view: "montage", action: "应用画幅" };
    case "RemoveTimelineRanges": return { view: "montage", action: "保存文稿剪辑" };
    case "EditVideoTrack": return { view: "montage", action: "保存视频轨道修改" };
    default: return { view: "montage", action: "保存镜头修改" };
  }
}

type PendingTimelineRestore = {
  memberId: string;
  taskId: string;
  workspaceId: string;
  action: "undo" | "redo";
  input: Parameters<typeof undoCreationTaskTimeline>[1];
  submissionError?: ReturnType<typeof errorDetails>;
};

// This identity scopes the local pending request; the API still performs authorization.
async function editRequestMemberId() {
  if (isLocalAuthMode()) return (await ensureLocalMemberIdentity()).member_id;
  const { data, error } = await createClient().auth.getSession();
  if (error || !data.session) throw new Error("请先登录原保存请求所属的账号。");
  return data.session.user.id;
}

function metadataInputKey(value: unknown): string {
  return JSON.stringify(value, (_key, item) => item && typeof item === "object" && !Array.isArray(item)
    ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a.localeCompare(b))) : item);
}

export function CreationTaskWorkspace({ initialWorkspace, initialTopics, initialTasks }: Props) {
  const panel = useContext(WorkspacePanelContext);
  const [savingTemplate, setSavingTemplate] = useState(false);
  const [workspace, setWorkspace] = useState(initialWorkspace);
  const [activeView, setActiveView] = useWorkspaceViewState<WorkspaceView>("task.activeView", () => defaultWorkspaceView(initialWorkspace));
  const [reviewChoice, setReviewChoice] = useWorkspaceViewState<{ taskId: string; pane: "prepare" | "result" } | null>("task.reviewChoice", null);
  const [topics, setTopics] = useState(initialTopics);
  const [selectedTopicId, setSelectedTopicId] = useWorkspaceViewState("task.selectedTopicId", initialTopics?.selected_topic_id ?? initialTopics?.candidates[0]?.id ?? null);
  const [topicTitleDraft, setTopicTitleDraft] = useWorkspaceViewState("task.topicTitleDraft",
    () => initialTopics?.candidates.find((candidate) => candidate.id === (initialTopics?.selected_topic_id ?? initialTopics?.candidates[0]?.id))?.title ?? "",
  );
  const [tasks, setTasks] = useState(initialTasks);
  const [busy, setBusy] = useState<BusyAction | null>(null);
  const currentBusy = useRef(busy);
  currentBusy.current = busy;
  const [error, setError] = useState<WorkspaceIssue | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [originalJob, setOriginalJob] = useState<OriginalProductionJob | null>(null);
  const [editingDetails, setEditingDetails] = useState<{ taskId: string; pane: "requirements" | "quality" } | null>(null);
  const [canvasOpenTask, setCanvasOpenTask] = useState<string | null>(null);
  const [verifiedCanvas, setVerifiedCanvas] = useState<{ taskId: string; baseVersionId: string; resultVersionId: string } | null>(null);
  const jobDetailsAnchor = useRef<HTMLButtonElement | null>(null);
  const [savedEditSource, setSavedEditSource] = useState<{
    taskId: string; versionId: string; intent: CreationTaskEditPreviewResponse["intent"];
  } | null>(null);
  const [editorSaveNotice, setEditorSaveNotice] = useState<{
    taskId: string; versionId: string | null; message: string;
  } | null>(null);
  const [pendingMetadataSave, setPendingMetadataSave] = useState<PendingMetadataSave | null>(null);
  const pendingMetadataSaveRef = useRef<PendingMetadataSave | null>(null);
  const [pendingTimelineRestore, setPendingTimelineRestore] = useState<PendingTimelineRestore | null>(null);
  const pendingTimelineRestoreRef = useRef<PendingTimelineRestore | null>(null);
  const editRequestScope = useRef<string | null>(null);
  const [editorMemberTaskScope, setEditorMemberTaskScope] = useState<string | null>(null);
  const restoredIdentityScope = useRef<string | undefined>(undefined);
  const [editRequestRecoveryReady, setEditRequestRecoveryReady] = useState(false);
  const editRequestRecoveryError = useRef<ReturnType<typeof errorDetails> | null>(null);
  const editRequestOperation = useRef<{ taskId: string; memberId: string | null } | null>(null);
  const editRequestIdentity = useLocalMemberIdentity();
  const subtitleStoragePrefix = `subtitle-save:${workspace.task.workspace_id}:${workspace.task.id}:`;
  const recoverEditingRequests = useCallback((memberId: string) => {
    try {
      const stored = sessionStorage.getItem(`${subtitleStoragePrefix}${memberId}`);
      const pending: PendingMetadataSave | null = stored ? JSON.parse(stored) : null;
      if (pending && (pending.taskId !== workspace.task.id || pending.workspaceId !== workspace.task.workspace_id
        || pending.memberId !== memberId || !pending.input.request_id
        || !isMetadataSaveInput(pending.input))) throw new Error("原保存请求无法读取，请保留此页面并核对原结果。");
      pendingMetadataSaveRef.current = pending;
      setPendingMetadataSave(pending);
      if (pending?.submissionError && !pending.awaitingRefresh) setError({ ...pending.submissionError, metadataSave: { input: pending.input } });
    } catch (cause) { editRequestRecoveryError.current = errorDetails(cause); setError(editRequestRecoveryError.current); }
    try {
      const stored = sessionStorage.getItem(`timeline-restore:${workspace.task.workspace_id}:${workspace.task.id}:${memberId}`);
      const pending: PendingTimelineRestore | null = stored ? JSON.parse(stored) : null;
      if (pending && (pending.taskId !== workspace.task.id || pending.workspaceId !== workspace.task.workspace_id
        || pending.memberId !== memberId || !pending.input.request_id || !["undo", "redo"].includes(pending.action)))
        throw new Error("原撤销重做请求无法读取，请保留现场核对。");
      pendingTimelineRestoreRef.current = pending;
      setPendingTimelineRestore(pending);
      if (pending?.submissionError) setNotice(`${pending.action === "undo" ? "撤销" : "重做"}结果尚未核实，请先查询结果。`);
    } catch (cause) { editRequestRecoveryError.current = errorDetails(cause); setError(editRequestRecoveryError.current); }
    return Boolean(editRequestRecoveryError.current || pendingMetadataSaveRef.current || pendingTimelineRestoreRef.current);
  }, [subtitleStoragePrefix, workspace.task.id, workspace.task.workspace_id]);
  useEffect(() => {
    let active = true;
    let identityRevision = 0;
    setEditRequestRecoveryReady(false);
    const restore = (memberId: string | null) => {
      if (!active) return;
      const nextScope = memberId ? `${subtitleStoragePrefix}${memberId}` : null;
      if (editRequestScope.current === nextScope && editRequestOperation.current) return;
      setEditRequestRecoveryReady(false);
      editRequestRecoveryError.current = null;
      const previousScope = editRequestScope.current;
      editRequestScope.current = nextScope;
      setEditorMemberTaskScope(memberId ? JSON.stringify([workspace.task.workspace_id, workspace.task.id, memberId]) : null);
      const restoredScope = JSON.stringify([subtitleStoragePrefix, memberId]);
      if (restoredIdentityScope.current !== undefined && restoredIdentityScope.current !== restoredScope) {
        setError(null); setNotice(null); setEditorSaveNotice(null);
      }
      restoredIdentityScope.current = restoredScope;
      const operation = editRequestOperation.current;
      if (operation && ((previousScope !== null && previousScope !== nextScope)
        || (operation.memberId !== null && (operation.memberId !== memberId || operation.taskId !== workspace.task.id)))) {
        editRequestOperation.current = null;
        setBusy(null);
      }
      pendingMetadataSaveRef.current = null;
      setPendingMetadataSave(null);
      pendingTimelineRestoreRef.current = null;
      setPendingTimelineRestore(null);
      if (!memberId) { setEditRequestRecoveryReady(true); return; }
      recoverEditingRequests(memberId);
      setEditRequestRecoveryReady(editRequestRecoveryError.current === null);
    };
    void editRequestMemberId().then(memberId => { if (identityRevision === 0) restore(memberId); })
      .catch(cause => { if (active && identityRevision === 0) setError(errorDetails(cause)); });
    // Local identity changes already notify the existing hook; formal sessions
    // notify here without starting another auth or task lifecycle.
    let unsubscribe: (() => void) | undefined;
    try {
      if (!isLocalAuthMode()) {
        const { data } = createClient().auth.onAuthStateChange((_event, session) => {
          identityRevision += 1;
          restore(session?.user.id ?? null);
        });
        unsubscribe = () => data.subscription.unsubscribe();
      }
    } catch (cause) { setError(errorDetails(cause)); }
    return () => { active = false; unsubscribe?.(); };
  }, [subtitleStoragePrefix, workspace.task.id, workspace.task.workspace_id, editRequestIdentity.token, recoverEditingRequests]);
  const [pendingLocalEdit, setPendingLocalEdit] = useState<PendingLocalEdit | null>(null);
  const pendingLocalEditRef = useRef(pendingLocalEdit);
  pendingLocalEditRef.current = pendingLocalEdit;
  const [pendingMediaJob, setPendingMediaJob] = useState<{ taskId: string; value: TaskMediaJob } | null>(null);
  const [recoveredMedia, setRecoveredMedia] = useState<{ taskId: string; job: TaskMediaJob; result: TaskMediaResultMap[keyof TaskMediaResultMap] } | null>(null);
  const pendingMediaJobRef = useRef(pendingMediaJob);
  pendingMediaJobRef.current = pendingMediaJob;
  const mediaController = useRef<AbortController | null>(null);
  useEffect(() => {
    currentTaskId.current = currentWorkspace.current.task.id;
    return () => {
      currentTaskId.current = "";
      previewRequestSequence.current += 1;
      assistantRequestSequence.current += 1;
      mediaController.current?.abort();
    };
  }, []);
  const currentTaskId = useRef(initialWorkspace.task.id);
  currentTaskId.current = workspace.task.id;
  const currentWorkspace = useRef(workspace);
  currentWorkspace.current = workspace;
  const workspaceReceiptRevision = useRef(0);
  function acceptWorkspace(next: WorkspaceState, readRevision: number) {
    if (readRevision !== workspaceReceiptRevision.current || next.task.id !== currentTaskId.current
      || Date.parse(next.task.updated_at) < Date.parse(currentWorkspace.current.task.updated_at)) return false;
    workspaceReceiptRevision.current += 1;
    currentWorkspace.current = next;
    setWorkspace(next);
    setTasks(items => [next.task, ...items.filter(item => item.id !== next.task.id)]);
    return true;
  }
  async function readRecoveredSource(receipt: SourceRevisionRecoveryReceipt, isCurrent: () => boolean) {
    const readRevision = workspaceReceiptRevision.current;
    const next = await getCreationTaskWorkspace(receipt.task_id);
    const current = currentWorkspace.current;
    if (!isCurrent() || currentTaskId.current !== receipt.task_id || readRevision !== workspaceReceiptRevision.current
      || next.task.id !== receipt.task_id || next.task.workspace_id !== current.task.workspace_id) return "unverified";
    if (current.task.plan_id !== receipt.plan_id || next.task.plan_id !== receipt.plan_id
      || current.task.current_timeline_version_id !== receipt.timeline_version_id
      || next.task.current_timeline_version_id !== receipt.timeline_version_id
      || current.task.timeline_sequence !== receipt.timeline_sequence || next.task.timeline_sequence !== receipt.timeline_sequence)
      return "past";
    const bound = current.plan.source_media;
    const recovered = next.plan.source_media;
    if (!bound || !recovered || !matchesRecoveredSource(bound, recovered, receipt)) return "unverified";
    // This operation only changes the source proof on the existing head.
    // The general refresh also resets editor drafts and transient proposals.
    return acceptWorkspace({ ...current, plan: { ...current.plan, source_media: recovered } }, readRevision)
      ? "updated" : "unverified";
  }
  const navigationReadRevision = useRef(0);
  const pendingNavigationRead = useRef<{ taskId: string; inputRevision: number } | null>({ taskId: initialWorkspace.task.id, inputRevision: 0 });
  // 共享/收回只用接口回读的值：保存失败就保持原样，不显示成已保存。
  async function changeTaskVisibility(next: "private" | "shared") {
    setVisibilityBusy(true);
    setVisibilityError(null);
    try {
      const saved = await setCreationTaskVisibility(task.id, next);
      acceptWorkspace({ ...currentWorkspace.current, task: saved.task }, workspaceReceiptRevision.current);
    } catch (err) {
      if (task.id === currentTaskId.current) setVisibilityError(err instanceof Error ? err.message : "共享设置没有保存成功，请再试一次。");
    } finally {
      if (task.id === currentTaskId.current) setVisibilityBusy(false);
    }
  }
  const [selectedVoiceKey, setSelectedVoiceKey] = useWorkspaceViewState<string | null>(`task:${workspace.task.id}.selectedVoiceVersion`, null);
  const [pendingVoiceSelection, setPendingVoiceSelection] = useWorkspaceViewState<CreationTaskNarrationVoiceSelectionRequest | null>(`task:${workspace.task.id}.voiceSelectionRequest`, null);
  const [voiceSelectionNotFound, setVoiceSelectionNotFound] = useState<string | null>(null);
  const [replacementClipId, setReplacementClipId] = useState<string | null>(null);
  const [replacementCandidates, setReplacementCandidates] = useState<MontageClipCandidate[]>([]);
  const [inserting, setInserting] = useState(false);
  const [sourceRangeDraft, saveSourceRangeDraft, rangeStorageError] = useSourceRangeDraft(editorMemberTaskScope);
  const [clipSplitDraft, saveClipSplitDraft, splitStorageError] = useClipSplitDraft(editorMemberTaskScope);
  const splitDraftPending = Boolean(clipSplitDraft && !clipSplitDraft.held);
  const [speechCuts, setSpeechCuts] = useWorkspaceViewState<SpeechCut[]>(
    `video.speech:${JSON.stringify([editorMemberTaskScope,workspace.task.id,workspace.task.current_timeline_version_id])}`, []);
  const speechPending = speechCuts.length > 0;
  const speechReminder = "请先在极简模式的口播文稿中采用剪辑，或恢复跳过的内容。";
  const otherManualBlock = splitDraftPending ? "先保留或完成手动分割点，再采用助手修改。"
    : sourceRangeDraft && !sourceRangeDraft.held ? "先保留或完成手动源区间，再采用助手修改。" : undefined;
  const manualDraftEditBlock = speechPending ? speechReminder : otherManualBlock;
  const initializedDraft = useRef<{ versionId: string; clips: Record<string, VideoClipDraft>; dirty: boolean } | null>(null);
  const [subtitleDraft, setSubtitleDraft] = useWorkspaceViewState<"editing" | "blocked" | null>(
    `task:${workspace.task.current_timeline_version_id}.professionalSubtitleDraft`, null);
  const [otherEditorDraft, setEditorDraft] = useWorkspaceViewState(`task:${workspace.task.current_timeline_version_id}.editorDraft`,
    () => initializedDraft.current?.versionId === workspace.task.current_timeline_version_id ? initializedDraft.current.dirty : false);
  const editorDraft = Boolean(subtitleDraft) || otherEditorDraft || speechPending;
  const currentEditorDraft = useRef(editorDraft);
  currentEditorDraft.current = editorDraft;
  const [clipDrafts, setClipDrafts] = useWorkspaceViewState<Record<string, VideoClipDraft>>(`task:${workspace.task.current_timeline_version_id}.clipDrafts`,
    () => initializedDraft.current?.versionId === workspace.task.current_timeline_version_id ? initializedDraft.current.clips : {});
  const [audioPlayhead, setAudioPlayhead] = useWorkspaceViewState("task.audioPlayhead", 0);
  const workbenchPage = useWorkspacePage();
  const restoredPlayhead = workbenchPage?.viewState.get("task.audioPlayhead") as number | undefined;
  const [selectedAudioId, setSelectedAudioId] = useWorkspaceViewState<string | null>("task.selectedAudioId", null);
  const [selectedOverlayId, setSelectedOverlayId] = useWorkspaceViewState<string | null>("task.selectedOverlayId", null);
  const [selectedClipId, setSelectedClipId] = useWorkspaceViewState<string | null>("task.selectedClipId", null);
  const montageVideoRef = useRef<HTMLVideoElement>(null);
  const playheadRef = useRef<number | null>(restoredPlayhead ?? null);
  const [timelineFocus, setTimelineFocus] = useState<{ versionId: string | null; seconds: number } | null>(null);
  const [lastLocalEdit, setLastLocalEdit] = useState<{ versionId: string; target: TimelineEditTarget; conversationId?: string } | null>(null);
  const [titleReplayRequest, setTitleReplayRequest] = useState<TitleReplayRequest | null>(null);
  const [waitingTitleReplay, setWaitingTitleReplay] = useState<{
    taskId: string; baseVersionId: string | null; editVersionId: string; turnId: string; savedAt: number;
    isCurrent: () => boolean; canStart: () => boolean;
  } | null>(null);
  const [titleReplayNotice, setTitleReplayNotice] = useState<{ editVersionId: string; message: string } | null>(null);
  const replayRenderJob = useRef<{ turnId: string; jobId: string } | null>(null);
  const replayPermissionRef = useRef<CaptureReplayPermission>(null);
  const replayEditorRevision = useRef(0);
  const editContextRevision = useRef(0);
  const previewRequestSequence = useRef(0);
  const assistantRequestSequence = useRef(0);
  const [selectedCueId, setSelectedCueId] = useWorkspaceViewState<string | null>("task.selectedCueId", null);
  const [subtitleFocusRequest, setSubtitleFocusRequest] = useState(0);
  const [selectedCover, setSelectedCover] = useWorkspaceViewState("task.selectedCover", false);
  const [activeSubtitleTrackId, setActiveSubtitleTrackId] = useWorkspaceViewState<string | null>("task.activeSubtitleTrackId",
    initialWorkspace.subtitle_tracks.find((track) => track.language === "zh-CN")?.id
      ?? initialWorkspace.subtitle_tracks[0]?.id
      ?? null,
  );
  const [selectedNarrationSegmentId, setSelectedNarrationSegmentId] = useWorkspaceViewState<string | null>("task.selectedNarrationSegmentId", null);
  const keepCurrentEditorPosition = useEditorPosition(editorMemberTaskScope, workspace, workbenchPage?.active !== false, {
    view: activeView, playhead: audioPlayhead, audioId: selectedAudioId, clipId: selectedClipId,
    overlayId: selectedOverlayId, cueId: selectedCueId, subtitleTrackId: activeSubtitleTrackId,
    narrationId: selectedNarrationSegmentId, coverSelected: selectedCover,
  }, saved => {
    if (saved.view) setActiveView(saved.view);
    if (saved.playhead !== undefined) {
      playheadRef.current = saved.playhead;
      setAudioPlayhead(saved.playhead);
      setTimelineFocus({ versionId: workspace.task.current_timeline_version_id, seconds: saved.playhead });
    }
    setSelectedAudioId(saved.audioId ?? null);
    setSelectedClipId(saved.clipId ?? null);
    setSelectedOverlayId(saved.overlayId ?? null);
    setSelectedCueId(saved.cueId ?? null);
    if (saved.subtitleTrackId) setActiveSubtitleTrackId(saved.subtitleTrackId);
    setSelectedNarrationSegmentId(saved.narrationId ?? null);
    setSelectedCover(saved.coverSelected ?? false);
  });
  const [{ preview: editPreview, inRunDetails }, setEditPreviewState] = useState<{
    preview: CreationTaskEditPreviewResponse | null;
    inRunDetails: boolean;
  }>({ preview: null, inRunDetails: false });
  type DraftInput = { taskId: string; conversationId: string | undefined; text: string };
  const previewInputOwner = useRef<{ proposalId: string; input: DraftInput } | null>(null);
  function setEditPreview(preview: CreationTaskEditPreviewResponse | null, input: DraftInput | null = null, inRunDetails = false) {
    previewInputOwner.current = preview && input ? { proposalId: preview.proposal.id, input } : null;
    setEditPreviewState({ preview, inRunDetails });
  }
  const currentEditPreview = useRef(editPreview);
  currentEditPreview.current = editPreview;
  const [assistantPreview, setAssistantPreview] = useState(false);
  const [recordingOpen, setRecordingOpen] = useState(false);
  const [recordings, setRecordings] = useState<CreationTaskRecording[]>([]);
  const [recordingsError, setRecordingsError] = useState<string | null>(null);
  const [historyTask, setHistoryTask] = useState<string | null>(null);
  const historyPanelId = useId();
  const historyTrigger = useRef<HTMLButtonElement | null>(null);
  const comparisonTrigger = useRef<HTMLButtonElement | null>(null);
  const [candidateComparison, setCandidateComparison] = useState<CandidateComparisonTarget | null>(null);
  const [sourceCut, setSourceCut] = useState<{ target: SourceClipCutTarget; key: string; memberScope: string; open: boolean } | null>(null);
  const sourceCutPanelId = useId();
  const sourceCutTrigger = useRef<HTMLButtonElement | null>(null);
  const persistentStage = useRef<HTMLDivElement>(null);
  const [sourceCutJobKey, setSourceCutJobKey] = useState("");
  const modelAccess = useAssistantSendAccess(workspace.task.workspace_id);
  useEffect(() => {
    let active = true;
    if (!workspace.task.confirmed_script_id && workspace.task.scenario !== "source_video_edit") {
      setRecordings([]);
      setRecordingsError(null);
      return () => { active = false; };
    }
    void listCreationTaskRecordings(workspace.task.id).then(({ items }) => {
      if (active) {
        setRecordings(items);
        setRecordingsError(null);
      }
    }).catch((cause) => {
      if (active) setRecordingsError(cause instanceof Error ? cause.message : "无法读取本任务已保存的录音。");
    });
    return () => { active = false; };
  }, [workspace.task.id, workspace.task.confirmed_script_id, workspace.task.scenario, workspace.task.current_timeline_version_id, workspace.task.stage]);
  const task = workspace.task;
  const confirmedScript = workspace.scripts.find(script => script.id === task.confirmed_script_id);
  const presenterSelection = workspace.plan.presenter_selection;
  const presenterSelectionCurrent = Boolean(presenterSelection && confirmedScript &&
    presenterSelection.script_id === confirmedScript.id &&
    presenterSelection.script_updated_at === confirmedScript.updated_at &&
    presenterSelection.voice_profile_id === workspace.plan.selected_voice?.profile_id &&
    presenterSelection.voice_version === workspace.plan.selected_voice?.version);
  const executionController = useCreationExecution({
    taskId: task.id, confirmedScriptId: task.confirmed_script_id,
    sourceMedia: Boolean(workspace.plan.source_media),
    timelineVersionId: task.current_timeline_version_id,
    voiceId: workspace.plan.selected_voice?.profile_id,
    voiceVersion: workspace.plan.selected_voice?.version,
    presenterSelectionKey: presenterSelection
      ? `${presenterSelection.script_id}:${presenterSelection.script_updated_at}:${presenterSelection.section_id}:${presenterSelection.voice_profile_id}:${presenterSelection.voice_version}`
      : undefined,
    workspaceReadRevision: workspaceReceiptRevision.current,
    onWorkspaceRead: acceptWorkspace,
  });
  const { executionPreview, execution, executionError, pollExecution } = executionController;
  const storyboardInput = task.confirmed_script_id && executionPreview?.task_id === task.id && executionPreview.script_id === task.confirmed_script_id
    && task.current_timeline_version_id && task.timeline_sequence >= 1 ? {
      script_id: executionPreview.script_id, input_digest: executionPreview.input_digest,
      expected_timeline_version_id: task.current_timeline_version_id, expected_timeline_sequence: task.timeline_sequence,
    } : null;
  const assistantConversation = useAssistantConversation({ scope_kind: "task", scope_id: task.id });
  const assistantJobReadKey = workbenchPage?.active === false ? null : assistantTaskJobReadKey(assistantConversation.conversation, task);
  const lastAssistantJobRead = useRef<string | null>(null);
  useEffect(() => {
    if (!assistantJobReadKey || lastAssistantJobRead.current === assistantJobReadKey) return;
    lastAssistantJobRead.current = assistantJobReadKey;
    pollExecution();
  }, [assistantJobReadKey, pollExecution]);
  const visibleOriginalJob = originalJob?.taskId === task.id && originalJob.workspaceId === task.workspace_id
    && originalJob.conversationId === assistantConversation.conversation?.id && workbenchPage?.active !== false
    ? originalJob : null;
  useEffect(() => {
    if (originalJob && !visibleOriginalJob) setOriginalJob(null);
  }, [originalJob, visibleOriginalJob]);
  const selectedProfileReference = useAssistantProfileReference()?.reference;
  const materialReference = useAssistantMaterialReference();
  const selectedMaterialReference = materialReference?.reference;
  const selectedKnowledgeReference = useAssistantKnowledgeReference()?.reference;
  const replyTransferRequests = useRef(new Map<string, string>());
  const editCommand = assistantConversation.draftText;
  // This identity belongs to an actual input event, including retyping the same text.
  // Exact parameter previews carry no chat-input write permission.
  const draftInput = useRef<DraftInput>({ taskId: task.id, conversationId: assistantConversation.conversation?.id, text: editCommand });
  if (draftInput.current.taskId !== task.id || draftInput.current.conversationId !== assistantConversation.conversation?.id || draftInput.current.text !== editCommand) {
    draftInput.current = { taskId: task.id, conversationId: assistantConversation.conversation?.id, text: editCommand };
  }
  function setEditCommand(text: string) {
    generationReadOwner.current = null;
    draftInput.current = { taskId: task.id, conversationId: assistantConversation.conversation?.id, text };
    assistantConversation.setDraftText(text);
  }
  function ownsDraftInput(input: DraftInput) {
    return input === draftInput.current && input.taskId === currentTaskId.current
      && Boolean(input.conversationId && assistantConversation.isCurrentConversation(input.conversationId));
  }
  const [sharingOpen, setSharingOpen] = useState(false);
  const [visibilityBusy, setVisibilityBusy] = useState(false);
  const [visibilityError, setVisibilityError] = useState<string | null>(null);
  // 方案可见范围回读值：接口返回什么就显示什么。
  const [planVisibility, setPlanVisibility] = useState<"private" | "shared" | null>(null);

  // 方案可见范围以方案自身的读取结果为准；读不到就显示未知，不假装是私有。
  useEffect(() => {
    let cancelled = false;
    void getCreationPlan(task.plan_id)
      .then((plan) => { if (!cancelled) setPlanVisibility(plan.visibility); })
      .catch(() => { if (!cancelled) setPlanVisibility(null); });
    return () => { cancelled = true; };
  }, [task.plan_id]);

  async function changePlanVisibility(next: "private" | "shared") {
    setVisibilityBusy(true);
    setVisibilityError(null);
    try {
      const saved = await setCreationPlanVisibility(task.plan_id, next);
      setPlanVisibility(saved.visibility);
    } catch (err) {
      setVisibilityError(err instanceof Error ? err.message : "方案共享设置没有保存成功，请再试一次。");
    } finally {
      setVisibilityBusy(false);
    }
  }

  const latestScript = workspace.scripts[0] ?? null;
  const retainedCheckKey = activeView === "script" && task.stage === "script" && task.stage_status === "not_started" &&
    latestScript?.selection_status === "draft"
    ? `${task.id}:${latestScript.id}:${latestScript.updated_at}:${workspace.plan.updated_at}` : null;
  const [retainedCheck, setRetainedCheck] = useState<{ key: string; scriptId?: string; error?: string } | null>(null);
  useEffect(() => {
    if (!retainedCheckKey) return;
    let active = true;
    void getAssistantScriptContext(task.id).then(context => {
      if (active) setRetainedCheck({ key: retainedCheckKey, scriptId: context.retained_draft?.id });
    }).catch(cause => {
      if (active) setRetainedCheck({ key: retainedCheckKey,
        error: cause instanceof Error ? cause.message : "没有读回已采用的资料。" });
    });
    return () => { active = false; };
  }, [task.id, retainedCheckKey]);
  const retainedScript = retainedCheckKey && retainedCheck?.key === retainedCheckKey &&
    retainedCheck.scriptId === latestScript?.id ? latestScript : null;
  const [manualScriptOpen, setManualScriptOpen] = useWorkspaceViewState("manual-script-open", false);
  const manualForGeneration = useRef(manualScriptOpen); manualForGeneration.current = manualScriptOpen;
  const generationReadOwner = useRef<{ workspace: WorkspaceState; navigation: number; revision: number } | null>(null);
  const scriptGeneration = useScriptGenerationRequest({
    taskId: task.id, visible: activeView === "script",
    onStart: () => {
      navigationReadRevision.current += 1; pendingNavigationRead.current = null;
      generationReadOwner.current = { workspace: currentWorkspace.current, navigation: navigationReadRevision.current, revision: editContextRevision.current };
    },
    getContextKey: () => {
      const owner = generationReadOwner.current;
      return owner && owner.workspace === currentWorkspace.current
        && owner.navigation === navigationReadRevision.current && owner.revision === editContextRevision.current
        && !manualForGeneration.current && !currentEditorDraft.current ? owner : null;
    },
    onDraftReady: async (receipt, stillCurrent) => {
      await refresh(true, next => stillCurrent() && next.task.id === receipt.task_id && next.scripts.some(script =>
        script.id === receipt.script_id && script.run_id === receipt.run_id
        && script.updated_at.replace(/\+00:00$/, "Z") === receipt.script_updated_at?.replace(/\+00:00$/, "Z")));
    },
  });
  const windowScript = latestScript?.selection_status === "draft" && (!latestScript.draft_complete || latestScript.sections_total_count > 20);
  const boundVoice = workspace.plan.selected_voice;
  const boundVoiceKey = boundVoice && voiceVersionKey(boundVoice);
  const voiceOptions = workspace.available_voices.filter(voice => voice.runnable);
  const selectedVoice = selectedVoiceKey === null && !boundVoice
    ? voiceOptions[0]
    : voiceOptions.find(voice => voiceVersionKey(voice) === selectedVoiceKey && selectedVoiceKey !== boundVoiceKey);
  const voiceSelectionBlockedReason = task.stage === "narration" && task.stage_status === "running"
    ? "配音正在运行，暂不能更换声音。"
    : task.stage !== "narration" || !["not_started", "failed"].includes(task.stage_status)
      ? "配音待开始或失败时可以更换声音。"
      : null;
  const scriptAuditionLanguage = workspace.plan.language === "zh-CN" ? "zh"
    : workspace.plan.language === "en-US" ? "en" : null;
  const scriptAuditionVoice = workspace.plan.selected_voice;
  const scriptAudition: AuditionVoice | undefined = scriptAuditionVoice && scriptAuditionLanguage &&
    (scriptAuditionVoice.language === scriptAuditionLanguage || scriptAuditionVoice.language === "zh-en")
    ? { language: scriptAuditionLanguage, profileId: scriptAuditionVoice.profile_id, version: scriptAuditionVoice.version }
    : undefined;
  const zhSubtitleValid = workspace.subtitle_tracks.some((track) => track.language === "zh-CN" && track.status === "valid");
  const enSubtitleValid = workspace.subtitle_tracks.some((track) => track.language === "en-US" && track.status === "valid");
  const coverValid = workspace.cover_asset?.status === "valid";
  const zhSubtitleVisible = workspace.subtitle_tracks.some(track => track.language === "zh-CN" && track.status === "valid" && track.style.enabled !== false);
  const enSubtitleVisible = workspace.subtitle_tracks.some(track => track.language === "en-US" && track.status === "valid" && track.style.enabled !== false);
  const subtitleSummary = zhSubtitleVisible ? enSubtitleVisible ? "中英双语轨已就绪" : "中文轨已就绪"
    : enSubtitleVisible ? "英文轨已就绪" : zhSubtitleValid || enSubtitleValid ? "当前成片已关闭字幕" : "当前没有有效字幕轨";
  const durationReceipt = execution?.duration_consistency;
  const duration = execution?.task_id === task.id && task.current_timeline_version_id
    && durationReceipt?.timeline_version_id === task.current_timeline_version_id ? durationReceipt : null;
  const originalDuration = duration?.target_adjusted && duration.adjustment_event_id ? duration.original_target_seconds : null;
  const durationRange = duration?.target_range_seconds;
  const durationText = (seconds: number | null | undefined) => seconds == null ? "未知" : `${Number(seconds.toFixed(3))} 秒`;
  const durationDetails = (videoSeconds: number | null) => [
    ...(duration?.status === "mismatch" ? ["时间线时长未满足交付约定"] : []),
    `原目标：${durationText(originalDuration)}`,
    `当前目标：${durationText(duration?.target_seconds)}`,
    ...(durationRange ? [`约定范围：${durationText(durationRange[0])}–${durationText(durationRange[1])}`] : []),
    `时间线时长：${durationText(duration?.timeline_seconds)}`,
    videoSeconds == null ? "成片视频时长未测量" : `成片视频时长：${durationText(videoSeconds)}`,
    ...(originalDuration != null ? ["已按旁白时长调整目标"] : []),
  ].join(" · ");
  const reviewChecks = [
    { title: "字幕", ready: zhSubtitleVisible || enSubtitleVisible, detail: subtitleSummary },
    { title: "讲解与音乐音量", ready: false, detail: "需人工试听确认，当前无自动音量校验" },
    { title: "封面", ready: coverValid, detail: coverValid ? "封面已生成" : "封面尚未生成或待确认" },
  ];
  const shellTasks = useMemo(() => [task, ...tasks.filter((item) => item.id !== task.id)], [task, tasks]);
  const selectedClipIndex = workspace.montage?.clips.findIndex((clip) => clip.id === selectedClipId) ?? -1;
  const activeSubtitleTrack = workspace.subtitle_tracks.find((track) => track.id === activeSubtitleTrackId)
    ?? workspace.subtitle_tracks.find((track) => track.language === "zh-CN")
    ?? workspace.subtitle_tracks[0]
    ?? null;
  const subtitleSelection = useRef({ track: activeSubtitleTrack, cueId: selectedCueId });
  subtitleSelection.current = { track: activeSubtitleTrack, cueId: selectedCueId };
  const selectedCueIndex = activeSubtitleTrack?.cues.findIndex((cue) => cue.id === selectedCueId) ?? -1;
  const selectedSubtitleCue = selectedCueIndex >= 0 ? activeSubtitleTrack?.cues[selectedCueIndex] ?? null : null;
  const selectedNarrationSegmentIndex = workspace.narration?.segments.findIndex((segment) => segment.id === selectedNarrationSegmentId) ?? -1;
  const selectedAudioTrack = workspace.montage?.audio_timeline?.tracks.find(track => track.id === selectedAudioId || track.clips.some(clip => clip.id === selectedAudioId));
  const selectedAudioClip = selectedAudioTrack?.clips.find(clip => clip.id === selectedAudioId) ?? null;
  const selectedOverlayIndex = workspace.montage?.graphic_overlays?.findIndex(item=>item.id===selectedOverlayId) ?? -1;
  const selectedOverlay = selectedOverlayIndex>=0 ? workspace.montage!.graphic_overlays![selectedOverlayIndex] : null;
  const selectedEditContext = activeView === "montage" && selectedOverlay
    ? {kind:"overlay" as const,id:selectedOverlay.id,label:`${selectedOverlay.kind==="image"?"图片":selectedOverlay.kind==="arrow"?"箭头":selectedOverlay.kind==='template'?'动画':"标题"}${selectedOverlayIndex+1}`,
       placeholder:selectedOverlay.kind==="image"?"例如：当前图片不透明度改为50%":selectedOverlay.kind==="arrow"?"例如：当前箭头颜色改为红":selectedOverlay.kind==='template'?"例如：当前动画的标题改为现场分享":"例如：当前标题字号改为96",ref:`overlay:${selectedOverlay.id}`}
    : activeView === "montage" && selectedAudioTrack
    ? { kind: "audio" as const, id: selectedAudioId!, label: selectedAudioClip?.name ?? selectedAudioTrack.name,
        placeholder: "例如：音量小一点，或指定淡出秒数", ref: `audio:${selectedAudioId}` }
    : activeView === "narration" && selectedNarrationSegmentIndex >= 0
    ? {
        kind: "narration" as const,
        id: selectedNarrationSegmentId!,
        label: `配音 ${selectedNarrationSegmentIndex + 1}`,
        placeholder: "例如：这句读慢一点",
        ref: `narration:${selectedNarrationSegmentId}`,
      }
    : ["montage", "review", "subtitle_cover"].includes(activeView) && selectedCueIndex >= 0
      ? {
          kind: "cue" as const,
          id: selectedCueId!,
          label: `字幕 ${selectedCueIndex + 1}`,
          placeholder: "例如：把这句字幕改得更简洁",
          ref: `cue:${selectedCueId}`,
        }
      : activeView === "subtitle_cover" && selectedCover
        ? {
            kind: "cover" as const,
            id: workspace.cover_asset?.id ?? task.id,
            label: "封面",
            placeholder: "例如：用第三个镜头做封面，标题写“别只讲概念”",
            ref: `cover:${workspace.cover_asset?.id ?? task.id}`,
          }
      : (activeView === "montage" || activeView === "review") && selectedClipIndex >= 0
        ? {
            kind: "clip" as const,
            id: selectedClipId!,
            label: `镜头 ${selectedClipIndex + 1}`,
            placeholder: "例如：换成另一个镜头",
            ref: `clip:${selectedClipId}`,
          }
        : null;
  const selectedCommandStage = selectedEditContext?.kind === "cue" ? "subtitle_cover" : activeView;
  const selectedCommandRefs = selectedEditContext
    ? [selectedEditContext.ref, ...(selectedCommandStage === "subtitle_cover" && activeSubtitleTrack ? [`subtitle-track:${activeSubtitleTrack.id}`] : [])]
    : [];

  const selectionState = useAssistantSelection();
  const referenceStatus = useAssistantReferenceStatus();
  const replacementTarget = useRef<string | null>(null);
  replacementTarget.current = selectedEditContext?.kind === "clip" ? selectedEditContext.id : null;
  const selectionSnapshot = JSON.stringify([selectionState?.version, selectionState?.items]);
  const latestSelectionSnapshot = useRef(selectionSnapshot);
  latestSelectionSnapshot.current = selectionSnapshot;
  const locateSearch = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const templateId = locateSearch.get("visual_template_id");
  const templateVersionParam = locateSearch.get("visual_template_version");
  const visualTemplateVersion = Number(templateVersionParam);
  const hasVisualTemplateLink = templateId !== null || templateVersionParam !== null;
  const visualTemplatePin = templateId && templateId.length <= 120
    && templateVersionParam && /^[1-9][0-9]*$/.test(templateVersionParam) && Number.isSafeInteger(visualTemplateVersion)
    ? { id: templateId, version: visualTemplateVersion } : null;
  const [dismissedVisualTemplateLink, setDismissedVisualTemplateLink] = useState<string | null>(null);
  const [visualAdoptionBusy, setVisualAdoptionBusy] = useState(false);
  const visualTemplateLinkKey = JSON.stringify([task.id, templateId, templateVersionParam]);
  const showVisualTemplateLink = hasVisualTemplateLink && visualTemplateLinkKey !== dismissedVisualTemplateLink
    && workbenchPage?.active !== false && pathname === `/tasks/${encodeURIComponent(task.id)}`;
  useEffect(() => {
    if (!hasVisualTemplateLink) setDismissedVisualTemplateLink(null);
  }, [hasVisualTemplateLink]);

  function closeVisualTemplateLink() {
    if (visualAdoptionBusy) return;
    setDismissedVisualTemplateLink(visualTemplateLinkKey);
    const nextSearch = new URLSearchParams(locateSearch);
    nextSearch.delete("visual_template_id");
    nextSearch.delete("visual_template_version");
    const query = nextSearch.toString();
    router.replace(`${pathname}${query ? `?${query}` : ""}${window.location.hash}`, { scroll: false });
  }
  const refreshVoicesOnReturn = locateSearch.get("refresh") === "voices";
  const refreshedVoiceCatalogTask = useRef<string | null>(null);
  function referenceSelectedObject() {
    if (!task.current_timeline_version_id || !selectedEditContext || selectedEditContext.kind === "cover") return;
    const kinds = {clip:"shot", cue:"subtitle", overlay:"effect", audio:"audio", narration:"narration"} as const;
    const clip = workspace.montage?.clips[selectedClipIndex];
    const range = selectedEditContext.kind === "clip" && clip ? [clip.timeline_start_seconds, clip.timeline_end_seconds]
      : selectedEditContext.kind === "cue" && selectedSubtitleCue ? [selectedSubtitleCue.start_seconds, selectedSubtitleCue.end_seconds]
      : selectedEditContext.kind === "overlay" && selectedOverlay ? [selectedOverlay.start_seconds, selectedOverlay.end_seconds] : null;
    referenceAssistantSelection([{kind:kinds[selectedEditContext.kind], object_id:selectedEditContext.id,
      task_id:task.id, version:task.current_timeline_version_id,
      label:selectedEditContext.kind === "cue" && selectedSubtitleCue
        ? `${selectedEditContext.label} · ${Array.from(selectedSubtitleCue.text).slice(0, 80).join("")}`
        : selectedEditContext.label,
      ...(range && Math.round(range[0] * 1000) < Math.round(range[1] * 1000)
        ? { start_ms: Math.round(range[0] * 1000), end_ms: Math.round(range[1] * 1000) } : {})}], true);
  }
  const locateFromUrl = useRef<string | null>(null);
  const locateTimeline = useRef<(item: SelectedAssistantReference) => boolean>(() => false);
  locateTimeline.current = item => {
    if (workbenchPage?.active === false || !("task_id" in item) || item.task_id !== task.id) return false;
    if (item.version !== task.current_timeline_version_id) {
      setNotice("此引用来自较早的作品版本，请重新选择引用。");
    } else if (item.kind === "shot" || item.kind === "subtitle") {
      const message = locateSavedEdit(workspace, { kind: item.kind, id: item.object_id },
        item.start_ms == null ? undefined : item.start_ms / 1000);
      if (message) setNotice(message);
    } else {
      openEditingView(item.kind === "narration" ? "narration" : "montage");
      setSelectedClipId(null);
      setSelectedCueId(null);
      setSelectedCover(false);
      setSelectedNarrationSegmentId(item.kind === "narration" ? item.object_id : null);
      setSelectedOverlayId(item.kind === "effect" ? item.object_id : null);
      setSelectedAudioId(item.kind === "audio" ? item.object_id : null);
      if (item.start_ms != null) seekTimeline(item.start_ms / 1000);
    }
    return true;
  };
  useEffect(() => {
    const locate = (event: Event) => {
      if (locateTimeline.current((event as CustomEvent<SelectedAssistantReference>).detail)) event.preventDefault();
    };
    window.addEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, locate);
    return () => window.removeEventListener(ASSISTANT_LOCATE_REFERENCE_EVENT, locate);
  }, []);
  useEffect(() => {
    if (workbenchPage?.active === false) return;
    const raw = locateSearch.get("locate_ref");
    if (raw === locateFromUrl.current) return;
    locateFromUrl.current = raw;
    try {
      const item = readAssistantLocateReference(locateSearch);
      if (item) locateTimeline.current(item);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "引用定位不可用。");
    }
  }, [locateSearch, workbenchPage?.active]);
  const fixedTimelineReferences = selectionState?.items.filter(item => "task_id" in item) ?? [];
  const pinned = fixedTimelineReferences.length === 1 ? fixedTimelineReferences[0] : null;
  const currentPinned = pinned?.task_id === task.id && pinned.version === task.current_timeline_version_id
    && !referenceStatus.pending && !referenceStatus.reason ? pinned : null;
  const pinnedCueTrack = currentPinned?.kind === "subtitle" ? workspace.subtitle_tracks.find(track => track.status === "valid"
    && track.timeline_version_id === currentPinned.version && track.cues.some(cue => cue.id === currentPinned.object_id)) : null;
  const pinnedPrefixes = { shot: "clip", narration: "narration", effect: "overlay", audio: "audio" } as const;
  const pinnedCommandTarget = currentPinned && currentPinned.kind !== "subtitle" ? {
    stage: currentPinned.kind === "narration" ? "narration" as const : "montage" as const,
    refs: [`${pinnedPrefixes[currentPinned.kind]}:${currentPinned.object_id}`],
    playhead: currentPinned.kind === "shot" ? currentPinned.start_ms ?? null : null,
  } : currentPinned && pinnedCueTrack ? {
    stage: "subtitle_cover" as const,
    refs: [`cue:${currentPinned.object_id}`, `subtitle-track:${pinnedCueTrack.id}`],
    playhead: null,
  } : null;
  const hasFixedTimelineReference = fixedTimelineReferences.length > 0;

  function invalidateEditPreview() {
    mediaController.current?.abort();
    mediaController.current = null;
    setPendingMediaJob(null);
    editContextRevision.current += 1;
    setEditPreview(null);
    setAssistantPreview(false);
  }

  function markReplayEditorInteraction() {
    interruptTitleReplay();
    invalidateEditPreview();
  }

  const interruptTitleReplay = useCallback((message = "自动回放已取消。成片就绪后可手动回放。") => {
    replayEditorRevision.current += 1;
    if (waitingTitleReplay) {
      setWaitingTitleReplay(null);
      setTitleReplayNotice({ editVersionId: waitingTitleReplay.editVersionId, message });
    }
  }, [waitingTitleReplay]);

  function handlePlaybackInteraction() {
    keepCurrentEditorPosition();
    interruptTitleReplay();
  }

  function changeEditorDraft(changed: boolean) {
    markReplayEditorInteraction();
    setEditorDraft(changed);
  }

  async function resolveEditMedia(response: CreationTaskEditPreviewResponse | TaskMediaJob, revision: number, conversationId?: string) {
    const baseVersionId = task.current_timeline_version_id;
    if (currentTaskId.current !== task.id || currentWorkspace.current.task.current_timeline_version_id !== baseVersionId
      || editContextRevision.current !== revision || (conversationId && !assistantConversation.isCurrentConversation(conversationId))) {
      throw new DOMException("预览范围已变化", "AbortError");
    }
    const controller = new AbortController();
    mediaController.current?.abort(); mediaController.current = controller;
    const stillCurrent = () => !controller.signal.aborted && currentTaskId.current === task.id
      && currentWorkspace.current.task.current_timeline_version_id === baseVersionId
      && editContextRevision.current === revision
      && (!conversationId || assistantConversation.isCurrentConversation(conversationId));
    return resolveCreationTaskMediaResponse(task.id, response, "edit_preview", {
      signal: controller.signal, baseVersionId,
      onUpdate: value => { if (stillCurrent()) setPendingMediaJob({ taskId: task.id, value }); },
    });
  }

  async function cancelMediaPreview() {
    const pending = pendingMediaJob;
    if (!pending || pending.taskId !== currentTaskId.current) return;
    const controller = mediaController.current;
    try {
      const result = await cancelCreationTaskMediaJob(pending.taskId, pending.value.job_id);
      if (currentTaskId.current !== pending.taskId || pendingMediaJobRef.current?.value.job_id !== pending.value.job_id || mediaController.current !== controller) return;
      if (result.status === "cancelled") {
        mediaController.current?.abort(); setPendingMediaJob({ taskId: pending.taskId, value: result });
        setNotice("预览已取消，当前草稿保持不变。");
      }
    } catch (cause) { if (currentTaskId.current === pending.taskId) setError(errorDetails(cause)); }
  }

  async function restoreMediaPreview(candidate: TaskMediaJob, detailsSignal?: AbortSignal) {
    if (busy !== null || !taskMediaJobMatchesContext(candidate, task.current_timeline_version_id, selectedCommandRefs)) return;
    const revision = ++editContextRevision.current;
    const sequence = ++previewRequestSequence.current;
    const controller = new AbortController();
    mediaController.current?.abort(); mediaController.current = controller;
    const signal = detailsSignal ? AbortSignal.any([controller.signal, detailsSignal]) : controller.signal;
    const baseVersionId = task.current_timeline_version_id;
    const conversationId = assistantConversation.conversation?.id;
    const stillCurrent = () => !signal.aborted && currentTaskId.current === task.id
      && currentWorkspace.current.task.current_timeline_version_id === baseVersionId
      && editContextRevision.current === revision
      && (!conversationId || assistantConversation.isCurrentConversation(conversationId));
    let publishedProgress: TaskMediaJob | undefined;
    setBusy("edit-preview"); setError(null); setNotice(null);
    try {
      const response = await getCreationTaskMediaJob(task.id, candidate.job_id, signal);
      if (!stillCurrent()) return;
      if (response.job_id !== candidate.job_id || response.result_kind !== candidate.result_kind
        || !taskMediaJobMatchesContext(response, baseVersionId, selectedCommandRefs)) {
        setNotice("这次预览已不符合当前输入与选择，未恢复；请重新预览。");
        return;
      }
      let settledJob = response;
      const usesRecordedVersion = response.result_kind === "media_output"
        || response.result_kind === "graphic_source" && response.status === "succeeded";
      const result = await resolveCreationTaskMediaResponse(task.id, response, response.result_kind, {
        signal, baseVersionId: usesRecordedVersion ? response.base_version_id : baseVersionId,
        onUpdate: value => {
          settledJob = value;
          if (stillCurrent()) {
            publishedProgress = value;
            setPendingMediaJob({ taskId: task.id, value });
          }
        },
      });
      if (!stillCurrent()) return;
      if (response.result_kind === "edit_preview") {
        setEditPreview(result as CreationTaskEditPreviewResponse, null, true);
        setAssistantPreview(true);
      } else {
        if (response.result_kind === "graphic_source") {
          const source = result as TaskMediaResultMap["graphic_source"];
          const registered = (await getCreationTaskGraphicSources(task.id, signal)).find(item =>
            item.source_ref === source.source_ref && item.artifact_id === source.artifact_id
            && item.sha256 === source.sha256 && item.size_bytes === source.size_bytes);
          if (!stillCurrent()) return;
          if (!registered) throw new Error("图片来源尚未登记或修订已变化，未恢复。");
          setNotice("已恢复原图片预览。");
        }
        setRecoveredMedia({ taskId: task.id, job: settledJob, result });
        if (response.result_kind === "recording") {
          const recording = result as CreationTaskRecording;
          setRecordings(current => [recording, ...current.filter(item => item.source_ref !== recording.source_ref)]);
          setNotice("录音结果已读取；尚未采用，当前配音与草稿保持不变。");
        }
      }
    } catch (cause) {
      if (stillCurrent() && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError(errorDetails(cause));
    } finally {
      if (currentTaskId.current === task.id && sequence === previewRequestSequence.current) {
        if (detailsSignal?.aborted && publishedProgress) {
          setPendingMediaJob(current => current?.taskId === task.id && current.value === publishedProgress ? null : current);
        }
        setBusy(null);
      }
    }
  }

  function retainWorkspaceView(next: WorkspaceState, preserveActiveView: boolean) {
    // 保留原视图只在该视图按既有门禁仍可呈现时成立。字幕确认会作废 output_url，
    // 使 subtitle_cover 不可呈现；此时保留它会让主区没有任何视图命中（空白且丢失撤销入口）。
    // 这里按既有可用/默认规则回落，不新增视图、不放开任何门禁。
    setActiveView(current => preserveActiveView && canOpenStage(current, next) ? current : defaultWorkspaceView(next));
    setSelectedClipId((current) => next.montage?.clips.some((clip) => clip.id === current) ? current : null);
    setSelectedAudioId(current => next.montage?.audio_timeline?.tracks.some(track => track.id === current || track.clips.some(clip => clip.id === current)) ? current : null);
    // A new version clones tracks under new IDs. Only carry a cue into its own unambiguous successor.
    const { track: previous, cueId } = subtitleSelection.current;
    const tracks = next.subtitle_tracks.filter(track => track.timeline_version_id === next.task.current_timeline_version_id);
    const matches = tracks.filter(track => track.status === "valid" && track.language === previous?.language
      && track.source_language === previous.source_language && (!cueId || track.cues.some(cue => cue.id === cueId)));
    const retained = tracks.find(track => track.id === previous?.id) ?? (matches.length === 1 ? matches[0] : null);
    setActiveSubtitleTrackId(retained?.id ?? tracks.find(track => track.language === "zh-CN")?.id ?? tracks[0]?.id ?? null);
    setSelectedCueId(retained?.cues.some(cue => cue.id === cueId) ? cueId : null);
    setSelectedCover((current) => current && (Boolean(next.cover_asset) || next.cover_frame_capability.available));
    setSelectedNarrationSegmentId((current) => next.narration?.segments.some((segment) => segment.id === current) ? current : null);
  }

  async function refresh(preserveActiveView = false, stillCurrent?: (next: WorkspaceState) => boolean, retainProposal = false) {
    const contextRevision = editContextRevision.current;
    const readRevision = workspaceReceiptRevision.current;
    const next = await getCreationTaskWorkspace(task.id);
    if (stillCurrent && !stillCurrent(next)) return;
    if (!acceptWorkspace(next, readRevision)) return;
    const selectionChanged = contextRevision !== editContextRevision.current;
    pendingNavigationRead.current = null;
    const proposal = currentEditPreview.current?.proposal;
    const sameProposalBase = retainProposal && proposal?.status === "proposed"
      && proposal.task_id === next.task.id && proposal.workspace_id === next.task.workspace_id
      && proposal.operation.payload.base_version_id === next.task.current_timeline_version_id
      && !selectionChanged;
    if (!sameProposalBase) invalidateEditPreview();
    setReplacementClipId(null);
    setReplacementCandidates([]);
    setEditorDraft(false);
    setSelectedOverlayId(current=>next.montage?.graphic_overlays?.some(item=>item.id===current)?current:null);
    retainWorkspaceView(next, preserveActiveView);
    if (next.task.stage === "topic") {
      const appliedRevision = editContextRevision.current;
      const nextTopics = await getCreationTaskTopics(task.id);
      if (task.id !== currentTaskId.current || appliedRevision !== editContextRevision.current) return;
      setTopics(nextTopics);
      setSelectedTopicId(nextTopics.selected_topic_id ?? nextTopics.candidates[0]?.id ?? null);
    }
  }

  useEffect(() => {
    if (pendingNavigationRead.current?.taskId !== task.id || busy !== null) return;
    let active = true;
    const entered = currentWorkspace.current;
    const readRevision = pendingNavigationRead.current.inputRevision;
    const unchanged = () => active && currentTaskId.current === task.id
      && currentWorkspace.current === entered && readRevision === navigationReadRevision.current
      && currentBusy.current === null && !currentEditorDraft.current;
    void refresh(true, next => {
      const current = unchanged() && next.task.id === task.id
        && Date.parse(next.task.updated_at) >= Date.parse(entered.task.updated_at);
      if (current && next === entered) pendingNavigationRead.current = null;
      return current && next !== entered;
    }, true).catch(cause => {
      if (unchanged()) setError(errorDetails(cause));
    });
    return () => { active = false; };
    // Selection and view changes retain their latest state while facts refresh. Unsaved
    // input still owns its old version; a busy action either refreshes facts itself or
    // lets this pending entry read resume when it settles.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [task.id, busy]);

  useEffect(() => {
    if (!refreshVoicesOnReturn || workbenchPage?.active === false) {
      refreshedVoiceCatalogTask.current = null;
      return;
    }
    if (task.stage !== "narration" || busy !== null || refreshedVoiceCatalogTask.current === task.id) return;
    let active = true;
    const taskId = task.id;
    const readRevision = workspaceReceiptRevision.current;
    const stillCurrent = () => active && currentTaskId.current === taskId
      && workspaceReceiptRevision.current === readRevision;
    getCreationTaskWorkspace(taskId).then(next => {
      const current = currentWorkspace.current;
      if (stillCurrent() && next.task.id === taskId && next.task.workspace_id === current.task.workspace_id) {
        refreshedVoiceCatalogTask.current = taskId;
        const updated = { ...current, available_voices: next.available_voices };
        currentWorkspace.current = updated;
        setWorkspace(updated);
      }
    }).catch(cause => {
      if (stillCurrent()) setError(errorDetails(cause));
    });
    return () => { active = false; };
    // Only refresh catalog choices. A return from the voice library does not adopt a voice or discard edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshVoicesOnReturn, workbenchPage?.active, task.id, task.stage, busy]);

  async function run(action: BusyAction, operation: () => Promise<unknown>, success?: string) {
    setBusy(action);
    setError(null);
    setNotice(null);
    if (action === "clip") {
      invalidateEditPreview();
    }
    try {
      await operation();
      await refresh(activeView === "montage");
      if (success) setNotice(success);
    } catch (cause) {
      const failure = errorDetails(cause);
      setError(action === "topics" ? { ...failure, topicGeneration: true } : failure);
      await refresh().catch(() => undefined);
    } finally {
      setBusy(null);
    }
  }

  async function changeExecution(operation: () => Promise<CreationExecutionStatus>, publishes = false) {
    setBusy("execution");
    await executionController.changeExecution(async () => {
      try {
        const result = await operation();
        if (publishes && waitingTitleReplay?.isCurrent() && result.task_id === task.id
          && result.job && ["failed", "cancelled", "interrupted"].includes(result.job.status)) {
          interruptTitleReplay("本次合成未完成。可在制作与检查中核对，成片就绪后手动回放。");
        }
        return result;
      } catch (cause) {
        if (publishes && waitingTitleReplay?.isCurrent()) {
          interruptTitleReplay("本次合成未能开始。可在制作与检查中核对，再手动回放成片。");
        }
        throw cause;
      }
    }, operation === executionController.recheckRequirements);
    if (currentTaskId.current === task.id) setBusy(null);
  }

  async function changeStoryboard(query = false) {
    if (busy !== null || (!query && !storyboardInput)) return;
    setBusy("execution");
    try {
      if (query) await executionController.readStoryboard();
      else if (storyboardInput) await executionController.regenerateStoryboard(storyboardInput);
    } finally { if (currentTaskId.current === task.id) setBusy(null); }
  }

  async function handleNarrationVoice(mode: "select" | "query" | "replay" = "select") {
    if (busy !== null) return;
    if (mode === "select" && (!selectedVoice || voiceSelectionBlockedReason || workspace.narration || pendingVoiceSelection)) return;
    if (mode === "select" && !workspace.plan.updated_at) {
      setError({message:"方案修订尚未读回，请重新打开当前任务后选择声音。", impact:"没有提交声音采用。", repairAction:null, code:null});
      return;
    }
    const input = mode !== "select" ? pendingVoiceSelection : {
      request_id: crypto.randomUUID(), voice_profile_id: selectedVoice!.profile_id, voice_version: selectedVoice!.version,
      expected_plan_updated_at: workspace.plan.updated_at!, expected_task_updated_at: task.updated_at,
    };
    if (!input) return;
    if (mode === "replay" && voiceSelectionNotFound !== input.request_id) return;
    const targetId = task.id;
    const current = () => currentTaskId.current === targetId;
    setPendingVoiceSelection(input); setVoiceSelectionNotFound(null); setBusy("voice-select"); setError(null); setNotice(null);
    let querying = mode === "query";
    let selectionRecorded = false;
    try {
      if (mode === "query") await getCreationTaskNarrationVoiceSelection(targetId, input.request_id);
      else {
        try { await selectCreationTaskNarrationVoice(targetId, input); }
        catch (cause) {
          if (cause instanceof CreationPlanApiError && cause.status > 0 && cause.status < 500) {
            if (current()) setPendingVoiceSelection(null);
            throw cause;
          }
          querying = true;
          await getCreationTaskNarrationVoiceSelection(targetId, input.request_id);
        }
      }
      if (!current()) return;
      selectionRecorded = true;
      setPendingVoiceSelection(null);
      await refresh(true, next => current() && next.task.id === targetId);
      if (current()) setNotice("声音采用请求已查明，请确认文案和要求后开始连续制作。");
    } catch (cause) {
      if (!current()) return;
      if (querying && cause instanceof CreationPlanApiError && cause.status === 404) setVoiceSelectionNotFound(input.request_id);
      setError(selectionRecorded ? {message:"声音采用已记录，任务状态尚未回读，请重新打开当前任务。", impact:"没有重复采用声音。",
        repairAction:errorDetails(cause).message, code:null} : querying ? {message:"声音采用结果尚未查明，请查询原请求。", impact:"没有重发声音采用请求。",
        repairAction:errorDetails(cause).message, code:null} : errorDetails(cause));
    } finally { if (current()) setBusy(null); }
  }

  async function saveOutput(operation: () => Promise<SaveFeedback>, onNotice: (message: string | null) => void = setNotice) {
    setBusy("save"); setError(null); setNotice(null);
    setEditorSaveNotice(null);
    try {
      const result = await operation();
      if (currentTaskId.current === task.id) { setError(result.error); onNotice(result.notice); }
    } finally { if (currentTaskId.current === task.id) setBusy(null); }
  }
  function saveVideo() { return saveOutput(() => saveTaskVideo(task.id, task.current_timeline_version_id)); }
  function saveVideoFromEditor() {
    const { id: taskId, current_timeline_version_id: versionId } = task;
    return saveOutput(() => saveTaskVideo(taskId, versionId), message => {
      if (message) setEditorSaveNotice({ taskId, versionId, message });
    });
  }
  function saveCover() { const coverId = workspace.cover_asset?.id; if (coverId) return saveOutput(() => saveTaskCover(task.id, coverId)); }
  function saveSubtitle(mode: "zh" | "en" | "zh-en") { return saveOutput(() => saveTaskSubtitles(task.id, mode, task.current_timeline_version_id, workspace.subtitle_tracks, activeSubtitleTrack)); }

  async function showInsertCandidates(clipId: string, atPlayhead = false) {
    const revision = editContextRevision.current;
    const version = task.current_timeline_version_id;
    setBusy("clip");
    setError(null);
    setInserting(false);
    try {
      const clip = workspace.montage?.clips.find(item => item.id === clipId);
      const candidates = await getCreationTaskMontageClipCandidates(task.id, clipId, atPlayhead);
      if (currentTaskId.current !== task.id || currentWorkspace.current.task.current_timeline_version_id !== version
          || editContextRevision.current !== revision) return;
      // 播放头编辑允许从当前镜头的同一来源重新选择入点和出点。
      setReplacementCandidates(atPlayhead ? candidates : candidates.filter(item => item.asset_id !== clip?.asset_id || item.segment_id !== clip?.segment_id));
      setInserting(true);
      return candidates;
    } catch (cause) {
      if (currentTaskId.current === task.id) setError(errorDetails(cause));
    } finally {
      if (currentTaskId.current === task.id) setBusy(null);
    }
  }

  async function restoreSourceRange() {
    const saved = sourceRangeDraft;
    const version = task.current_timeline_version_id;
    if (!saved || !version || busy !== null) return;
    const clip = workspace.montage?.clips.find(item => item.id === saved.clipId);
    if (!clip || clip.locked) {
      setNotice("原镜头已移除或锁定，保留的源区间仍可查看。");
      return;
    }
    selectClip(clip.id, false);
    setActiveView("montage");
    const candidates = await showInsertCandidates(clip.id, true);
    if (!candidates) return;
    const candidate = candidates.find(item => `${item.asset_id}:${item.segment_id}` === saved.input.range.candidateKey);
    if (!candidate) {
      setInserting(false);
      setNotice("当前版本无法使用原候选素材，已保留输入。");
      return;
    }
    saveSourceRangeDraft({ ...saved, candidateName: candidate.file_name, versionId: version, held: false });
    changeEditorDraft(true);
    setNotice("已恢复源区间，请核对播放头和素材范围后应用。");
  }

  async function showReplacementCandidates(clipId: string) {
    setBusy("clip");
    setError(null);
    try {
      const candidates = await getCreationTaskMontageClipCandidates(task.id, clipId);
      const clip = workspace.montage?.clips.find((item) => item.id === clipId);
      setReplacementCandidates(candidates.filter((candidate) => candidate.asset_id !== clip?.asset_id || candidate.segment_id !== clip?.segment_id));
      setReplacementClipId(clipId);
    } catch (cause) {
      setError(errorDetails(cause));
    } finally {
      setBusy(null);
    }
  }

  function requireSavedSubtitle() {
    if (speechPending) {
      changeEditorMode("simple");
      setEditorSaveNotice({taskId:task.id,versionId:task.current_timeline_version_id,message:speechReminder});
      return true;
    }
    if (!subtitleDraft) return false;
    changeEditorMode("pro");
    setSubtitleDraft("blocked");
    return true;
  }

  function revealProfessionalInspector() {
    if (isEditor && editorMode === "pro" && !panel.inspectorOpen) setResultInspectorRequest(request => request + 1);
  }

  function selectOverlay(id: string|null, movePlayhead = true) {
    if (requireSavedSubtitle()) return;
    if (id) revealProfessionalInspector();
    keepCurrentEditorPosition();
    changeEditorDraft(false); setSelectedOverlayId(id); setSelectedAudioId(null);
    if (id) setSelectedCueId(null);
    const item=workspace.montage?.graphic_overlays?.find(value=>value.id===id);
    if (item && movePlayhead) positionAudioListen((item.start_seconds + item.end_seconds) / 2);
  }

  function selectClip(clipId: string, movePlayhead = true) {
    if (requireSavedSubtitle()) return false;
    revealProfessionalInspector();
    keepCurrentEditorPosition();
    interruptTitleReplay();
    if(selectedOverlayId){setEditorDraft(false);invalidateEditPreview();}
    setSelectedOverlayId(null);
    setSelectedAudioId(null);
    setInserting(false);
    if (selectedClipId !== clipId || selectedCueId || selectedNarrationSegmentId || selectedAudioId) { setEditorDraft(false); invalidateEditPreview(); }
    setSelectedClipId(clipId);
    setSelectedCueId(null);
    setSelectedNarrationSegmentId(null);
    setSelectedCover(false);
    const clip = workspace.montage?.clips.find((item) => item.id === clipId);
    if (clip && movePlayhead && workspace.montage?.output_url) {
      seekTimeline((clip.timeline_start_seconds + clip.timeline_end_seconds) / 2);
    }
  }

  function locateQualityFinding(finding: CreationTaskQualityCheck["findings"][number]) {
    const clip = workspace.montage?.clips.find(item => finding.clip_ids.includes(item.id));
    if (clip) selectClip(clip.id, false);
    montageVideoRef.current?.pause();
    seekTimeline(finding.start_seconds);
  }

  function updatePlayhead(seconds: number) {
    if (!workspace.montage) return;
    const time = Math.min(seconds, workspace.montage.duration_seconds);
    playheadRef.current = time;
    setAudioPlayhead(time);
  }

  function editShotAtPlayhead() {
    openView("montage");
    const time = playheadRef.current ?? 0;
    const clips = workspace.montage?.clips ?? [];
    const clip = clips.find((item, index) => time >= item.timeline_start_seconds
      && (time < item.timeline_end_seconds
        || (index === clips.length - 1 && time === item.timeline_end_seconds)));
    if (clip) selectClip(clip.id, false);
  }

  function selectCue(cueId: string) {
    keepCurrentEditorPosition();
    setSelectedAudioId(null);
    setSelectedOverlayId(null);
    if (selectedCueId !== cueId || selectedClipId || selectedNarrationSegmentId || selectedAudioId) invalidateEditPreview();
    setSelectedClipId(null);
    setSelectedCueId(cueId);
    setSelectedNarrationSegmentId(null);
    setSelectedCover(false);
  }

  function selectTimelineCue(cueId: string, trackId: string) {
    if ((selectedCueId !== cueId || activeSubtitleTrack?.id !== trackId) && requireSavedSubtitle()) return false;
    interruptTitleReplay();
    if (selectedCueId !== cueId || activeSubtitleTrack?.id !== trackId) setEditorDraft(false);
    setInserting(false);
    setActiveSubtitleTrackId(trackId);
    selectCue(cueId);
    revealProfessionalInspector();
  }

  function selectNarrationSegment(segmentId: string) {
    keepCurrentEditorPosition();
    if (selectedNarrationSegmentId !== segmentId || selectedClipId || selectedCueId) invalidateEditPreview();
    setSelectedClipId(null);
    setSelectedCueId(null);
    setSelectedNarrationSegmentId(segmentId);
    setSelectedCover(false);
  }

  function selectCover() {
    keepCurrentEditorPosition();
    if (!selectedCover || selectedClipId || selectedCueId || selectedNarrationSegmentId) invalidateEditPreview();
    setSelectedClipId(null);
    setSelectedCueId(null);
    setSelectedNarrationSegmentId(null);
    setSelectedCover(true);
  }

  function selectSubtitleTrack(trackId: string) {
    keepCurrentEditorPosition();
    if (activeSubtitleTrackId !== trackId) invalidateEditPreview();
    setActiveSubtitleTrackId(trackId);
    setSelectedCueId(null);
    setSelectedCover(false);
  }

  function openView(view: WorkspaceView) {
    keepCurrentEditorPosition();
    if (view === activeView || requireSavedSubtitle()) return;
    if (activeView === "subtitle_cover") setSubtitleFocusRequest(0);
    setSavingTemplate(false);
    setActiveView(view);
    markReplayEditorInteraction();
  }

  function savePresenterSelection(sectionId: string | null, scriptUpdatedAt: string) {
    if (!confirmedScript || !workspace.plan.updated_at || busy !== null) return;
    void run("presenter-selection", () => saveCreationTaskPresenterSelection(task.id, {
      section_id: sectionId,
      script_id: confirmedScript.id,
      expected_script_updated_at: scriptUpdatedAt,
      expected_plan_updated_at: workspace.plan.updated_at!,
    }), sectionId === null ? "已恢复按露脸比例选段。" : "已保存出镜段落。");
  }

  function generatePersonRender(segmentId: string) {
    const selectedPerson = workspace.plan.selected_person;
    if (!selectedPerson) return;
    void run(
      "person-render",
      () => generateCreationTaskPersonRender(task.id, {
        narration_segment_id: segmentId,
        person_profile_id: selectedPerson.profile_id,
        person_version: selectedPerson.version,
        motion: "natural",
        expression: "neutral",
      }),
      "人物口型预览已生成；尚未写入成片时间线。",
    );
  }

  function preparePersonEdit(clipId: string, command: string) {
    selectClip(clipId, false);
    setEditCommand(command);
    invalidateEditPreview();
  }

  async function previewEdit(commandOverride?: string) {
    const rawCommand = (commandOverride ?? editCommand).trim();
    const usePinnedTarget = commandOverride === undefined && hasFixedTimelineReference;
    const target = usePinnedTarget ? pinnedCommandTarget : selectedEditContext && {
      stage: selectedCommandStage,
      refs: selectedCommandRefs,
      playhead: selectedEditContext.kind === "clip" && playheadRef.current !== null ? Math.round(playheadRef.current * 1000) : null,
    };
    if (!target || !rawCommand || busy !== null) return;
    if(commandOverride === undefined && editPreview?.proposal.operation.operation_type==="EditCompoundTimeline" && editPreview.proposal.operation.payload.selection_enabled){
      await reviseCompoundSelection(rawCommand);return;
    }
    const input = commandOverride === undefined ? draftInput.current : null;
    const fixedSnapshot = latestSelectionSnapshot.current;
    invalidateEditPreview();
    const revision = editContextRevision.current;
    const sequence = ++previewRequestSequence.current;
    const ownsRequest = () => sequence === previewRequestSequence.current && currentTaskId.current === task.id;
    const stillCurrent = () => ownsRequest() && revision === editContextRevision.current
      && (!usePinnedTarget || fixedSnapshot === latestSelectionSnapshot.current);
    setBusy("edit-preview");
    setError(null);
    setNotice(null);
    try {
      let draftBinding;
      if (input && selectionState?.items.some(item => item.kind === "knowledge" && item.locator)) {
        const referenceVersion = selectionState.version;
        const timelineVersion = task.current_timeline_version_id;
        if (referenceStatus.pending || referenceStatus.reason || referenceVersion === undefined || !timelineVersion)
          throw new Error("固定资料正在核验，请等引用就绪后重新预览。");
        const saved = await assistantConversation.flushDraft();
        if (!stillCurrent() || !ownsDraftInput(input) || fixedSnapshot !== latestSelectionSnapshot.current) return;
        if (!saved || saved.id !== input.conversationId || saved.draft_text.trim() !== rawCommand)
          throw new Error("当前修改草稿已变化，请重新预览。");
        draftBinding = {
          conversation_id: saved.id, expected_draft_version: saved.draft_version,
          expected_reference_version: referenceVersion, expected_timeline_version_id: timelineVersion,
          expected_timeline_sequence: task.timeline_sequence,
        };
      }
      const response = await previewCreationTaskEdit(task.id, {
        raw_command: rawCommand,
        context_stage: target.stage,
        selected_object_refs: target.refs,
        playhead_ms: target.playhead,
        ...(draftBinding ? { draft_binding: draftBinding } : {}),
      });
      const preview = await resolveEditMedia(response, revision);
      if (stillCurrent()) {
        setEditPreview(preview, input);
        if (draftBinding && !editSourcePages(preview.intent)?.length) {
          setNotice("固定资料页保留在草稿中，本次候选未关联资料。");
        }
      }
    } catch (cause) {
      if (stillCurrent() && !mediaController.current?.signal.aborted && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError(errorDetails(cause));
    } finally {
      if (ownsRequest()) setBusy(null);
    }
  }

  const localAssistantEditAvailable = modelAccess.connectionUnavailable
    && (activeView === "montage" || activeView === "review" || activeView === "subtitle_cover")
    && !selectedEditContext && hasSavedTimeline(workspace) && task.timeline_sequence >= 1
    && Boolean(editorMemberTaskScope) && editRequestRecoveryReady
    && !manualDraftEditBlock && !pendingMetadataSave && !pendingTimelineRestore && !editorDraft
    && !selectedMaterialReference?.selection && !selectedKnowledgeReference && !selectedProfileReference;
  const latestLocalAssistantEditAvailable = useRef(localAssistantEditAvailable);
  latestLocalAssistantEditAvailable.current = localAssistantEditAvailable;

  async function askAssistant(text = editCommand, taskModel?: TaskLlmSendAttempt, localOnly = false) {
    const message = text.trim();
    if (!message || taskModel?.isCurrent() === false) return;
    const base = currentWorkspace.current;
    const referenceSnapshot = latestSelectionSnapshot.current;
    const taskReferences = selectionState?.items.filter(item => "task_id" in item) ?? [];
    const materialSnapshot = taskReferences.length ? null : selectedMaterialReference?.selection ?? null;
    if (taskModel && materialSnapshot) return;
    if (localOnly && (!localAssistantEditAvailable || taskModel || materialSnapshot)) return;
    const attempt = taskModel || localOnly ? null : modelAccess.reserve();
    if (!taskModel && !localOnly && !attempt) return;
    const snapshotPlayhead = taskReferences.length === 1 && taskReferences[0].kind === "shot" ? taskReferences[0].start_ms ?? null : null;
    const editorSelection = selectionState?.version === 0 && selectionState.items.length === 0
      && task.current_timeline_version_id && selectedEditContext?.kind === "clip"
      ? { selected_object_refs: [selectedEditContext.ref],
        playhead_ms: playheadRef.current === null ? null : Math.round(playheadRef.current * 1000),
        use_current_editor_selection: true }
      : null;
    invalidateEditPreview();
    const revision = editContextRevision.current;
    const requestSequence = ++assistantRequestSequence.current;
    const ownsRequest = () => requestSequence === assistantRequestSequence.current && task.id === currentTaskId.current;
    const releaseBusy = () => {
      setBusy(current => ownsRequest() && current === "assistant" ? null : current);
    };
    let requestConversationId: string | null = null;
    let requestLocalTurnId: string | null = null;
    let responseReceived = false;
    let turnStarted = false;
    let handledWithoutModel = false;
    let sendOutcome: AssistantSendOutcome = "not-dispatched";
    setBusy("assistant");
    setError(null);
    try {
      if (!assistantConversation.conversation) await assistantConversation.createNew();
      const turn = assistantConversation.beginTurn(message);
      requestConversationId = turn.conversationId;
      requestLocalTurnId = turn.localTurnId;
      const onConversationEvent = assistantConversation.bindTurnEvents(turn.conversationId, turn.localTurnId);
      const ownsTurn = () => ownsRequest() && assistantConversation.isCurrentConversation(turn.conversationId);
      const savedEventIds = new Set<string>();
      let savedReadSequence = 0;

      async function readSavedWorkspace() {
        const sequence = ++savedReadSequence;
        const ownsRead = () => ownsTurn() && sequence === savedReadSequence;
        try {
          while (ownsRead()) {
            const readRevision = workspaceReceiptRevision.current;
            const next = await getCreationTaskWorkspace(task.id);
            if (!ownsRead() || next.task.id !== task.id || next.task.workspace_id !== task.workspace_id) return;
            // Another entry or save read may have landed while this read was in flight.
            if (readRevision !== workspaceReceiptRevision.current) continue;
            if (acceptWorkspace(next, readRevision)) {
              pendingNavigationRead.current = null;
              retainWorkspaceView(next, true);
            }
            return;
          }
        } catch (cause) {
          if (ownsRead()) setError(errorDetails(cause));
        }
      }
      const expectedDraftVersion = await turn.draftCheckpoint;
      // The reference CAS and original workspace version own this request even
      // when browsing has moved the selection or playhead.
      if (attempt?.isCurrent() === false || taskModel?.isCurrent() === false || !ownsRequest()
        || (localOnly && (!latestLocalAssistantEditAvailable.current || revision !== editContextRevision.current))
        || referenceSnapshot !== latestSelectionSnapshot.current || !assistantConversation.isCurrentConversation(turn.conversationId)) {
        await assistantConversation.failUnpersistedTurn(turn.conversationId, turn.localTurnId,
          "编辑范围已切换；本轮没有发送，原要求已保留为草稿。");
        releaseBusy();
        return;
      }
      if (taskModel && !taskModel.dispatch(turn.clientRequestId, expectedDraftVersion)) {
        await assistantConversation.failUnpersistedTurn(turn.conversationId, turn.localTurnId,
          "本轮请求未发送，原要求已保留为草稿。");
        return;
      }
      sendOutcome = "dispatched";
      if (materialSnapshot) {
        await sendMaterialAssistantTurn(message, turn.conversationId, materialSnapshot, turn.clientRequestId, expectedDraftVersion, onConversationEvent, selectionState?.version);
        if (assistantConversation.isCurrentConversation(turn.conversationId)) await assistantConversation.refresh();
        return;
      }
      const result = await sendCreationTaskAssistantTurn(task.id, {
        conversation_id: turn.conversationId,
        client_request_id: turn.clientRequestId,
        ...(taskModel ? { llm_connection: taskModel.connection } : {}),
        ...(localOnly ? { local_only: true } : {}),
        ...(manualDraftEditBlock ? { protect_manual_timeline_draft: true } : {}),
        expected_draft_version: expectedDraftVersion,
        expected_reference_version: selectionState?.version,
        expected_timeline_version_id: task.current_timeline_version_id,
        expected_timeline_sequence: task.timeline_sequence,
        ...(selectedKnowledgeReference ? { selected_knowledge_reference: { knowledge_item_id: selectedKnowledgeReference.knowledge_item_id, version: selectedKnowledgeReference.version, ...(selectedKnowledgeReference.locator ? { locator: selectedKnowledgeReference.locator } : {}) } } : {}),
        ...(selectedProfileReference ? {selected_profile_reference:{kind:selectedProfileReference.kind,profile_id:selectedProfileReference.profile_id,version:selectedProfileReference.version}} : {}),
        message,
        context_stage: pinnedCommandTarget?.stage ?? selectedCommandStage,
        // The API derives object refs from the frozen selection CAS, including multi-select.
        ...(editorSelection ?? { selected_object_refs: [], playhead_ms: snapshotPlayhead }),
      }, event => {
        if (event.type !== "workspace_saved") {
          onConversationEvent(event);
          if (event.type === "turn_started") turnStarted = true;
          return;
        }
        if (!ownsTurn() || event.status !== "saved" || event.task_id !== task.id
          || !event.event_id || savedEventIds.has(event.event_id)) return;
        savedEventIds.add(event.event_id);
        void readSavedWorkspace();
      });
      responseReceived = true;
      handledWithoutModel = result.provider === "local";
      taskModel?.settle(handledWithoutModel ? "model-not-used" : "accepted");
      if (assistantConversation.isCurrentConversation(turn.conversationId)) await assistantConversation.refresh();
      if (!ownsTurn()) return;
      // Some saved effects are reported only in the final result.
      const { script_draft: draft, script_window_request: window, segment_revision: segment, timeline_restore: restore } = result;
      const savedEdit = assistantSavedEdit(task.id, result);
      const titleTarget = savedEdit?.operation ? savedTitleEditTarget(base, savedEdit) : undefined;
      const titleVersion = titleTarget ? savedEdit?.operation.result_version_id : undefined;
      const savedScript = draft?.task_id === task.id ? { id: draft.id, updatedAt: draft.updated_at }
        : window?.task_id === task.id && (window.status === "saved" || window.status === "confirmed")
          ? { id: window.script_id, updatedAt: window.updated_at } : null;
      const workspaceAlreadyHasScript = savedScript && currentWorkspace.current.scripts.some(script =>
        script.id === savedScript.id && savedScript.updatedAt?.replace(/\+00:00$/, "Z") === script.updated_at.replace(/\+00:00$/, "Z"));
      const currentVersion = currentWorkspace.current.task.current_timeline_version_id;
      const savedVersion = restore?.receipt?.task_id === task.id && restore.receipt.status === "applied"
        ? restore.receipt.result_version_id
        : segment?.revision?.task_id === task.id && segment.revision.status === "succeeded" && segment.revision.adoption.status === "current"
          ? segment.revision.adoption.current_timeline_version_id : null;
      if ((savedScript && !workspaceAlreadyHasScript) || (savedVersion && savedVersion !== currentVersion)
        || (titleVersion && titleVersion !== currentVersion) || result.timeline_action) {
        await readSavedWorkspace();
      }
      if (ownsTurn() && titleTarget && titleVersion === currentWorkspace.current.task.current_timeline_version_id && titleVersion) {
        setLastLocalEdit({ versionId: titleVersion, target: titleTarget, conversationId: turn.conversationId });
      }
      if (!ownsTurn() || revision !== editContextRevision.current) return;
      if (result.execution_status) executionController.acceptExecution(result.execution_status);
      executionController.pollExecution();
      if (ownsRequest() && revision === editContextRevision.current && assistantConversation.isCurrentConversation(turn.conversationId)) {
        const preview = result.media_job ? await resolveEditMedia(result.media_job, revision, turn.conversationId) : result.edit_preview;
        if (!ownsRequest() || revision !== editContextRevision.current || !assistantConversation.isCurrentConversation(turn.conversationId)) return;
        setEditPreview(preview);
        if (preview) setAssistantPreview(true);
      }
    } catch (cause) {
      const validationFeedback = !turnStarted && !responseReceived ? localEditValidationFeedback(cause) : null;
      if (sendOutcome === "dispatched" && validationFeedback) handledWithoutModel = true;
      if (!turnStarted && sendOutcome === "dispatched" && !materialSnapshot && cause instanceof CreationPlanApiError
        && cause.status === 409 && cause.code === "creation_task_timeline_version_conflict") {
        sendOutcome = "rejected-before-credential";
      }
      const refusal = taskModel && sendOutcome === "dispatched" && !responseReceived
        ? taskLlmRefusal(cause, turnStarted) : null;
      const needsReadback = taskModel && sendOutcome === "dispatched" && !responseReceived
        && !taskLlmRejectedBeforeTurn(cause, turnStarted);
      let draftRecovered = false;
      let failureConfirmed = false;
      if (needsReadback && requestConversationId && requestLocalTurnId) {
        assistantConversation.forgetUnconfirmedLocalTurn(requestConversationId, requestLocalTurnId);
      } else if (requestConversationId && requestLocalTurnId && !(cause instanceof DOMException && cause.name === "AbortError") && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) {
        const failure = errorDetails(cause);
        draftRecovered = await assistantConversation.failUnpersistedTurn(requestConversationId, requestLocalTurnId,
          [failure.message, failure.impact, failure.repairAction].filter(Boolean).join(" "), turn => {
            failureConfirmed = assistantTurnBudgetBlocked(turn) || assistantTurnMediaEditAuthorizationRefused(turn);
          });
      }
      if (!needsReadback && !responseReceived) taskModel?.settle(refusal ?? (handledWithoutModel ? "model-not-used" : "rejected"));
      if (!needsReadback && !refusal && ownsRequest() && revision === editContextRevision.current && !mediaController.current?.signal.aborted && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status)) && (!requestConversationId || assistantConversation.isCurrentConversation(requestConversationId))) {
        if (validationFeedback) {
          if (draftRecovered) throw cause;
          return;
        }
        if (localOnly && !turnStarted && draftRecovered && isLocalEditNotResolved(cause)) throw cause;
        if (!failureConfirmed) setError(errorDetails(cause));
        if (activeView === "script") {
          await refresh(false, () => ownsRequest() && revision === editContextRevision.current && (!requestConversationId || assistantConversation.isCurrentConversation(requestConversationId))).catch(() => undefined);
        }
      }
    } finally {
      attempt?.finish(handledWithoutModel ? "not-dispatched" : sendOutcome);
      releaseBusy();
    }
  }

  async function openSavedEditProposal(turn: AssistantConversationTurn) {
    const saved = turn.result?.response as CreationTaskAssistantTurnResponse | undefined;
    const proposal = saved?.edit_preview?.proposal;
    if (!proposal || proposal.task_id !== task.id) {
      setError(errorDetails(new Error("这份修改属于另一个任务，请在原任务查看。")));
      return;
    }
    const conversationId = assistantConversation.conversation?.id;
    if (!conversationId) return;
    const revision = editContextRevision.current;
    const ownsRead = () => currentTaskId.current === task.id && editContextRevision.current === revision
      && assistantConversation.isCurrentConversation(conversationId);
    setBusy("edit-preview");
    setError(null);
    try {
      const latest = await getCreationTaskEditPreview(task.id, proposal.id);
      if (!ownsRead()) return;
      setEditPreview(latest);
      setAssistantPreview(true);
    } catch (cause) {
      if (!ownsRead()) return;
      const message = cause instanceof CreationPlanApiError && cause.status === 409
        ? "这份修改方案已处理或作品版本已变化。请查看当前作品版本。"
        : "暂时无法读取这份修改方案。未发送的草稿已保留，可从原消息重新查看。";
      setError(errorDetails(new Error(message)));
    } finally {
      if (currentTaskId.current === task.id) setBusy(null);
    }
  }

  async function transferReplyToDraft(turn: AssistantConversationTurn, replace: boolean) {
    const conversationId = assistantConversation.conversation?.id;
    if (!conversationId || !assistantConversation.isCurrentConversation(conversationId)
      || turn.status !== "completed" || !turn.assistant_text.trim()) return;
    if (latestScript?.selection_status === "confirmed") {
      setError(errorDetails(new Error("当前文案已确认，不能被对话回复替换。")));
      return;
    }
    if (latestScript?.selection_status === "draft" && !replace) {
      setError(errorDetails(new Error("当前已有待确认文案，请明确选择替换后再带入。")));
      return;
    }
    if (replace && latestScript?.selection_status !== "draft") {
      setError(errorDetails(new Error("没有可替换的待确认文案。")));
      return;
    }
    const requestKey = `${conversationId}:${turn.id}:${replace ? latestScript?.id : "new"}`;
    const requestId = replyTransferRequests.current.get(requestKey) ?? crypto.randomUUID();
    replyTransferRequests.current.set(requestKey, requestId);
    setBusy("reply-transfer");
    setError(null);
    setNotice(null);
    try {
      const plan = await getCreationPlan(task.plan_id);
      if (!assistantConversation.isCurrentConversation(conversationId)) return;
      await transferAssistantReplyToScript(task.id, {
        conversation_id: conversationId,
        turn_id: turn.id,
        request_id: requestId,
        expected_plan_updated_at: plan.updated_at,
        expected_task_updated_at: task.updated_at,
        ...(replace && latestScript ? {
          replace_existing_script_id: latestScript.id,
          expected_script_updated_at: latestScript.updated_at,
        } : {}),
      });
      replyTransferRequests.current.delete(requestKey);
      await refresh(true);
      setNotice("回复已保存为待确认文案草稿；请补充来源和画面建议，再确认文案。");
    } catch (cause) {
      setError(errorDetails(cause));
    } finally {
      setBusy(null);
    }
  }

  async function localEditSettled(jobId: string, status: string) {
    const pending = pendingLocalEditRef.current;
    if (!pending || pending.jobId !== jobId || pending.taskId !== currentTaskId.current) return;
    const stillCurrent = () => pendingLocalEditRef.current === pending && pending.taskId === currentTaskId.current;
    await refresh(true, stillCurrent);
    if (!stillCurrent()) return;
    setPendingLocalEdit(null);
    if (pending.operationType === "RegenerateNarrationSegment") {
      setNotice(status === "succeeded"
        ? "配音修改已完成，目标配音段和当前版本已更新；成片尚未重新生成。"
        : status === "cancelled"
          ? "配音修改已取消，当前版本和音频保持不变；请查看作业原因。"
          : "配音修改未完成，当前版本和音频保持不变；请查看作业原因。");
    } else {
      setNotice(status === "succeeded" ? "人物修改已完成，目标镜头和当前版本已更新；成片尚未重新生成。"
        : "人物修改未完成，当前版本保持不变；请查看作业原因。");
    }
  }

  async function confirmEdit() {
    if (!editPreview) return;
    if (manualDraftEditBlock) {
      setNotice(manualDraftEditBlock);
      return;
    }
    const base = currentWorkspace.current;
    const proposal = editPreview.proposal;
    const inputOwner = previewInputOwner.current;
    const preserveNextDraft = assistantPreview;
    const conversationId = preserveNextDraft ? assistantConversation.conversation?.id : undefined;
    const originalTurnId = preserveNextDraft
      ? [...(assistantConversation.conversation?.turns ?? [])].reverse().find(turn => turn.user_message.trim() !== "")?.id
      : undefined;
    const assistantOwner = assistantRequestSequence.current;
    const previewOwner = previewRequestSequence.current;
    const taskIsCurrent = () => currentTaskId.current === task.id;
    const conversationIsCurrent = () => !conversationId || assistantConversation.isCurrentConversation(conversationId);
    const ownsBusy = () => taskIsCurrent() && assistantRequestSequence.current === assistantOwner
      && previewRequestSequence.current === previewOwner;
    setBusy("edit-confirm");
    setError(null);
    setNotice(null);
    try {
      const result = await confirmCreationTaskEdit(task.id, proposal.id);
      if (!taskIsCurrent()) return;
      if (conversationIsCurrent()) {
        const consumesInput = ownsBusy() && inputOwner?.proposalId === proposal.id
          && previewInputOwner.current === inputOwner && ownsDraftInput(inputOwner.input);
        if ("status" in result) {
          setPendingLocalEdit({ taskId: task.id, jobId: result.job_id,
            operationType: proposal.operation.operation_type, targetRefs: [...proposal.target_refs] });
          setNotice(queuedEditNotice(proposal.operation.operation_type));
        } else {
          showLocalEditResult(result, base);
          if (result.operation.proposal_id === proposal.id && result.operation.result_version_id) {
            setSavedEditSource({taskId: task.id, versionId: result.operation.result_version_id, intent: editPreview.intent});
          }
          setNotice('修改已保存，可撤销。' + (editExecutionReadinessMessage(result.execution_readiness) ?? ''));
        }
        invalidateEditPreview();
        if (consumesInput) setEditCommand("");
        if (conversationId && originalTurnId) await assistantConversation.refreshAfterTaskAdoption({
          conversation_id: conversationId, original_turn_id: originalTurnId, task_id: task.id, proposal_id: proposal.id,
        });
      }
      if (taskIsCurrent()) await refresh(true, () => taskIsCurrent());
    } catch (cause) {
      if (taskIsCurrent()) {
        if (ownsBusy()) setError(errorDetails(cause));
        await refresh(true, () => taskIsCurrent()).catch(() => undefined);
      }
    } finally {
      if (ownsBusy()) setBusy(null);
    }
  }

  function selectAudio(id: string, time?: number) {
    if (requireSavedSubtitle()) return;
    revealProfessionalInspector();
    keepCurrentEditorPosition();
    interruptTitleReplay();
    setSelectedOverlayId(null);
    setSelectedCueId(null);
    invalidateEditPreview(); setEditorDraft(false); setSelectedAudioId(id);
    if (time !== undefined) positionAudioListen(time);
  }

  function positionAudioListen(time: number) {
    montageVideoRef.current?.pause();
    seekTimeline(time);
  }

  function seekTimeline(seconds: number) {
    if (!Number.isFinite(seconds)) return;
    keepCurrentEditorPosition();
    interruptTitleReplay();
    const duration = currentWorkspace.current.montage?.duration_seconds ?? 0;
    seconds = Math.max(0, Math.min(seconds, duration));
    playheadRef.current = seconds;
    setAudioPlayhead(seconds);
    const versionId = currentWorkspace.current.task.current_timeline_version_id;
    setTimelineFocus({ versionId, seconds });
  }

  function showLocalEditResult(result: CreationTaskEditConfirmResponse, base: WorkspaceState, conversationId?: string) {
    const { operation } = result;
    const target = timelineEditTarget(operation) ?? savedTitleEditTarget(base, result);
    if (target && operation.task_id === task.id && operation.workspace_id === task.workspace_id
      && operation.status === "applied" && operation.result_version_id) {
      setLastLocalEdit({ versionId: operation.result_version_id, target, conversationId });
    }
  }

  async function saveVisualDraft(input: VisualEditInput) {
    if (speechPending) { setNotice(speechReminder); return; }
    setBusy("edit-preview"); setError(null); setNotice(null); invalidateEditPreview();
    const revision = editContextRevision.current;
    const sequence = ++previewRequestSequence.current;
    const ownsRequest = () => sequence === previewRequestSequence.current && currentTaskId.current === task.id;
    const stillCurrent = () => ownsRequest() && revision === editContextRevision.current;
    try {
      const response = await previewCreationTaskVisual(task.id,input);
      const preview = await resolveEditMedia(response, revision);
      if (stillCurrent()) {
        await confirmCreationTaskEdit(task.id, preview.proposal.id);
        if (!stillCurrent()) return;
        setEditorDraft(false);
        await refresh(true, stillCurrent);
      }
    } catch (cause) { if (stillCurrent() && !mediaController.current?.signal.aborted && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError(errorDetails(cause)); }
    finally { if (ownsRequest()) setBusy(null); }
  }

  async function previewAudio(input: AudioEditInput) {
    if (requireSavedSubtitle()) return;
    setBusy("edit-preview"); setError(null); setNotice(null); invalidateEditPreview();
    const revision = editContextRevision.current;
    const sequence = ++previewRequestSequence.current;
    const ownsRequest = () => sequence === previewRequestSequence.current && currentTaskId.current === task.id;
    const stillCurrent = () => ownsRequest() && revision === editContextRevision.current;
    try {
      const response = await previewCreationTaskAudio(task.id,input);
      const preview = await resolveEditMedia(response, revision);
      if (stillCurrent()) {
        if (input.action === "delete") setEditPreview(preview);
        else {
          await confirmCreationTaskEdit(task.id, preview.proposal.id);
          if (!stillCurrent()) return;
          setEditorDraft(false);
          await refresh(true, stillCurrent);
        }
      }
    } catch (cause) { if (stillCurrent() && !mediaController.current?.signal.aborted && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError(errorDetails(cause)); }
    finally { if (ownsRequest()) setBusy(null); }
  }

  async function submitRecordedVoice(blob: Blob): Promise<void> {
    let recording: CreationTaskRecording;
    const recordingRevision = editContextRevision.current;
    const baseVersionId = task.current_timeline_version_id;
    const controller = new AbortController();
    mediaController.current?.abort(); mediaController.current = controller;
    const stillCurrent = () => !controller.signal.aborted && currentTaskId.current === task.id
      && currentWorkspace.current.task.current_timeline_version_id === baseVersionId
      && editContextRevision.current === recordingRevision;
    try {
      const response = await saveCreationTaskRecording(task.id, blob);
      recording = await resolveCreationTaskMediaResponse(task.id, response, "recording", {
        signal: controller.signal, baseVersionId,
        onUpdate: value => { if (stillCurrent()) setPendingMediaJob({ taskId: task.id, value }); },
      });
      if (!stillCurrent()) return;
    } catch (cause) {
      const details = errorDetails(cause);
      if (stillCurrent() && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError(details);
      throw new Error([details.message, details.repairAction].filter(Boolean).join(" "));
    }
    setRecordings((current) => [recording, ...current.filter((item) => item.source_ref !== recording.source_ref)]);
    if (task.stage === "narration" && !workspace.narration) {
      setRecordingOpen(false);
      setNotice("录音已保存；尚未采用，选择“采用这段录音”后才会进入本任务配音。");
      return;
    }
    const narrationTrackId = workspace.montage?.audio_timeline?.tracks.find((track) => track.role === "narration")?.id ?? "audio-narration";
    setError(null);
    setNotice(null);
    invalidateEditPreview();
    const revision = editContextRevision.current;
    try {
      const response = await previewCreationTaskAudio(task.id, {
        base_version_id: task.current_timeline_version_id,
        action: "replace_narration",
        target_id: narrationTrackId,
        values: { source_ref: recording.source_ref },
        raw_command: "用本机录音替换整条旁白",
      });
      const preview = await resolveEditMedia(response, revision);
      if (currentTaskId.current === task.id && revision === editContextRevision.current) {
        await confirmCreationTaskEdit(task.id, preview.proposal.id);
        setEditorDraft(false);
        setRecordingOpen(false);
        await refresh(true);
      }
    } catch (cause) {
      const details = errorDetails(cause);
      setError(details);
      throw new Error(details.message);
    }
  }

  async function adoptRecordedVoice(recording: CreationTaskRecording): Promise<void> {
    const script = workspace.scripts.find((item) => item.id === task.confirmed_script_id);
    if (!script || script.selection_status !== "confirmed" || script.sections_total_count !== 1) {
      setError(errorDetails(new Error("当前文案不是单段已确认版本，不能确定录音对应关系。")));
      return;
    }
    setBusy("recording-adopt");
    try {
      const page = await getCreationTaskScriptSections(task.id, script.id, { expected_updated_at: script.updated_at });
      if (currentTaskId.current !== task.id) return;
      if (page.total_count !== 1 || page.items.length !== 1 || page.next_after_ordinal !== null) throw new Error("当前文案已不是单段版本，请重新核对后采用录音。");
      await run("recording-adopt", () => adoptCreationTaskRecording(task.id, {
        script_id: script.id,
        source_section_id: page.items[0].section.id,
        source_ref: recording.source_ref,
      }), "本机录音已采用为当前文案的配音来源；可以按原任务继续制作。 ");
    } catch (cause) {
      if (currentTaskId.current === task.id) setError(errorDetails(cause));
    } finally {
      if (currentTaskId.current === task.id) setBusy(null);
    }
  }

  async function reviseCompoundSelection(selection: number[] | string) {
    if (!editPreview) return;
    const proposalId = editPreview.proposal.id;
    const input = typeof selection === "string" ? draftInput.current : previewInputOwner.current?.input ?? null;
    setBusy("edit-preview"); setError(null);
    const revision = ++editContextRevision.current;
    const sequence = ++previewRequestSequence.current;
    const ownsRequest = () => sequence === previewRequestSequence.current && currentTaskId.current === task.id;
    try {
      const response = await previewCompoundSelection(task.id, proposalId, selection);
      const next = await resolveEditMedia(response, revision);
      if (ownsRequest() && editContextRevision.current === revision) {
        if (input && ownsDraftInput(input)) {
          setEditCommand(next.intent.raw_command);
          setEditPreview(next, draftInput.current, inRunDetails);
        } else {
          setEditPreview(next, input, inRunDetails);
        }
      }
    } catch (cause) { if (ownsRequest() && editContextRevision.current === revision && !mediaController.current?.signal.aborted) setError(errorDetails(cause)); }
    finally { if (ownsRequest()) setBusy(null); }
  }

  async function readMetadataSave(pending: PendingMetadataSave, owns: () => boolean) {
    const memberId = await editRequestMemberId();
    if (!owns()) return false;
    if (memberId !== pending.memberId) throw new Error("请切回原成员账号查询这次保存，未重新提交。");
    const receipt = await getCreationTaskEditRequest(pending.taskId, pending.input.request_id).catch(cause => {
      throw new Error("暂时无法查询这次保存结果。请稍后再查，先不要重复保存。", { cause });
    });
    if (!owns()) return false;
    if (receipt.task_id !== pending.taskId || receipt.request_id !== pending.input.request_id || receipt.phase !== "apply"
      || metadataInputKey(receipt.submitted_input) !== metadataInputKey(pending.input)) {
      throw new Error("保存记录与这次修改不一致，请先核对作品版本。");
    }
    if (receipt.status !== "recorded" || receipt.result_status_code === null) {
      if (pending.awaitingRefresh) {
        setNotice("暂时无法重新读取已保存的版本，请稍后再查。");
        return false;
      }
      const message = "保存结果尚未核实，请查询原保存结果，不要重新提交。";
      if (pending.submissionError) setError({ ...errorDetails(new Error(message)), metadataSave: { input: pending.input } });
      else setNotice(message);
      return false;
    }
    const detail = receipt.result && "detail" in receipt.result ? receipt.result.detail : null;
    if (receipt.result_status_code === 409 && detail && typeof detail === "object"
      && "error" in detail && detail.error === "source_revision_recovery_required"
      && "submission_effect" in detail && detail.submission_effect === "not_submitted") {
      sessionStorage.removeItem(`subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`);
      pendingMetadataSaveRef.current = null;
      setPendingMetadataSave(null);
      setNotice(null);
      setError({
        message: "原片登记已变化，原修改未保存。",
        code: detail.error,
        impact: "当前版本和未保存的编辑仍保留。",
        repairAction: "核对原片来源后继续编辑。",
        metadataSave: { input: pending.input, status: receipt.result_status_code, effect: "not_submitted" },
      });
      return false;
    }
    const canvasRefused = pending.input.operation_type === "ChangeCanvas"
      && (receipt.result_status_code === 409 || receipt.result_status_code === 422)
      && (typeof detail === "string" || detail !== null && typeof detail === "object"
        && "submission_effect" in detail && detail.submission_effect === "not_submitted");
    if (canvasRefused) {
      if (typeof detail === "string") {
        let baseStillCurrent = false;
        await refresh(true, next => {
          const current = owns();
          baseStillCurrent = current && next.task.current_timeline_version_id === pending.input.expected_timeline_version_id
            && next.task.timeline_sequence === pending.input.expected_timeline_sequence;
          return current;
        });
        if (!owns()) return false;
        if (!baseStillCurrent) {
          setNotice("画幅保存未能确认，当前版本已变化。请核对原请求和版本记录。");
          return false;
        }
      }
      sessionStorage.removeItem(`subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`);
      pendingMetadataSaveRef.current = null;
      setPendingMetadataSave(null);
      setNotice(null);
      const failure: WorkspaceIssue = {
        message: typeof detail === "string" ? detail : "reason" in detail && typeof detail.reason === "string"
          ? detail.reason : pending.submissionError?.message ?? "应用画幅被拒绝。",
        code: typeof detail === "object" && "error" in detail && typeof detail.error === "string" ? detail.error : null,
        impact: "画幅草稿已保留。",
        repairAction: typeof detail === "object" && "repair_action" in detail && typeof detail.repair_action === "string"
          ? detail.repair_action : null,
        metadataSave: { input: pending.input, status: receipt.result_status_code,
          effect: typeof detail === "string" ? "not_applied" : "not_submitted" },
      };
      setError(failure);
      if (typeof detail !== "string") {
        try {
          await refresh(true, () => owns());
        } catch {
          if (owns()) setError({ ...failure, message: failure.message + " 当前版本暂未刷新，请重新打开作品。" });
        }
      }
      return false;
    }
    const firstSubtitleRejected = pending.input.operation_type === "AddFirstSubtitleCue"
      && (receipt.result_status_code === 409 || receipt.result_status_code === 422)
      && detail && typeof detail === "object" && "error" in detail && detail.error === "first_subtitle_rejected"
      && "submission_effect" in detail && detail.submission_effect === "not_submitted";
    const subtitleCueRejected = pending.input.operation_type === "UpdateSubtitleCue"
      && receipt.result_status_code === 422
      && detail && typeof detail === "object" && "error" in detail && detail.error === "subtitle_cue_rejected"
      && "submission_effect" in detail && detail.submission_effect === "not_submitted";
    const subtitleTranslation = pending.input.operation_type === "ConfigureSubtitleTrack"
      && pending.input.target_language === "en-US";
    const subtitleTranslationRejected = subtitleTranslation
      && (receipt.result_status_code === 409 || receipt.result_status_code === 503)
      && detail && typeof detail === "object" && "submission_effect" in detail && detail.submission_effect === "not_applied";
    const playheadRejected = (pending.input.operation_type === "InsertClipAtPlayhead" || pending.input.operation_type === "OverwriteClipAtPlayhead")
      && detail && typeof detail === "object" && "error" in detail && detail.error === "playhead_edit_rejected"
      && "submission_effect" in detail && detail.submission_effect === "not_applied";
    // Only a recorded rejection of this exact request releases the write guard.
    if (pending.input.operation_type === "RemoveTimelineRanges" && [400,403,404,409,422].includes(receipt.result_status_code)
      && detail && !(typeof detail === "object" && "error" in detail && detail.error === "edit_request_result_unknown")) {
      sessionStorage.removeItem(`subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`);
      pendingMetadataSaveRef.current = null;
      setPendingMetadataSave(null);
      setNotice(null);
      setError({ message: "文稿剪辑未保存。请核对当前作品、轨道锁定状态和素材使用权限。",
        code: null, impact: "作品未剪短。", repairAction: "核对后再采用剪辑。",
        metadataSave: {input:pending.input,status:receipt.result_status_code,effect:"not_applied"} });
      return false;
    }
    const trackRejected = pending.input.operation_type === "EditVideoTrack" && detail && typeof detail === "object"
      && "error" in detail && detail.error === "video_track_edit_rejected"
      && "submission_effect" in detail && detail.submission_effect === "not_applied";
    if ((firstSubtitleRejected || subtitleCueRejected || subtitleTranslationRejected || playheadRejected || trackRejected) && detail && typeof detail === "object"
      && "reason" in detail && typeof detail.reason === "string") {
      if (firstSubtitleRejected || (subtitleTranslationRejected && receipt.result_status_code === 409)) {
        await refresh(true, () => owns());
        if (!owns()) return false;
      }
      sessionStorage.removeItem(`subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`);
      pendingMetadataSaveRef.current = null;
      setPendingMetadataSave(null);
      setNotice(null);
      setError({
        message: subtitleTranslationRejected && receipt.result_status_code === 503 ? "翻译服务暂时不可用。" : detail.reason,
        code: "error" in detail && typeof detail.error === "string" ? detail.error : null,
        impact: "impact" in detail && typeof detail.impact === "string" ? detail.impact : null,
        repairAction: "repair_action" in detail && typeof detail.repair_action === "string" ? detail.repair_action : null,
        metadataSave: { input: pending.input, status: receipt.result_status_code,
          effect: firstSubtitleRejected || subtitleCueRejected ? "not_submitted" : "not_applied" },
      });
      return false;
    }
    if (receipt.result_status_code < 200 || receipt.result_status_code >= 300 || !receipt.result || !("operation" in receipt.result)) {
      const target = pending.input.operation_type === "RemoveTimelineRanges" ? "文稿剪辑" : subtitleTranslation || ["AddFirstSubtitleCue", "UpdateSubtitleCue"].includes(pending.input.operation_type) ? "字幕" : pending.input.operation_type==='EditGraphicOverlay'?'动画图层':"镜头";
      setNotice(`${target}是否已保存还不能确定。请查询原保存结果，再核对作品版本。`);
      await refresh(true, () => owns());
      return false;
    }
    const base = currentWorkspace.current;
    const operation = receipt.result.operation;
    if (operation.operation_type !== pending.input.operation_type || operation.status !== "applied" ||
        operation.task_id !== pending.taskId || operation.workspace_id !== pending.workspaceId ||
        operation.base_version_id !== pending.input.expected_timeline_version_id ||
        !operation.result_version_id || operation.result_version_id === operation.base_version_id) {
      throw new Error("保存记录与这次修改不一致，请先核对作品版本。");
    }
    const matchesSave = (current: WorkspaceState["task"]) => current.workspace_id === pending.workspaceId
      && current.id === pending.taskId && (current.current_timeline_version_id === operation.result_version_id
        || current.timeline_sequence > pending.input.expected_timeline_sequence + 1);
    const keepForRefresh = () => {
      if (!owns()) return false;
      const saved = { ...pending, awaitingRefresh: true };
      pendingMetadataSaveRef.current = saved;
      setPendingMetadataSave(saved);
      const key = `subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`;
      try {
        const stored = sessionStorage.getItem(key);
        if (stored && (JSON.parse(stored) as PendingMetadataSave).input.request_id === pending.input.request_id) {
          sessionStorage.setItem(key, JSON.stringify(saved));
          setNotice(null);
        } else {
          setNotice("本机保存记录已变化，请在关闭前核对作品版本。");
        }
      } catch {
        setNotice("本机无法记录这次保存结果，请在关闭前核对作品版本。");
      }
      return false;
    };
    try { await refresh(true, next => owns() && matchesSave(next.task)); }
    catch { return keepForRefresh(); }
    if (!owns()) return false;
    const updated = currentWorkspace.current.task;
    if (!matchesSave(updated)) return keepForRefresh();
    if (pending.input.operation_type === "UpdateSubtitleCue") setSubtitleDraft(null);
    sessionStorage.removeItem(`subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`);
    pendingMetadataSaveRef.current = null;
    setPendingMetadataSave(null);
    setError(null);
    if (pending.input.operation_type === "RemoveTimelineRanges" && updated.current_timeline_version_id !== operation.result_version_id) {
      setEditorSaveNotice({ taskId: updated.id, versionId: updated.current_timeline_version_id,
        message: "文稿剪辑已保存，作品已有后续修改。请在历史版本中核对。" });
      return true;
    }
    if (pending.input.operation_type === "ChangeCanvas") {
      if (updated.current_timeline_version_id === operation.result_version_id && operation.base_version_id) {
        setVerifiedCanvas({ taskId: pending.taskId, baseVersionId: operation.base_version_id, resultVersionId: operation.result_version_id });
        setNotice("画幅已保存为新版本，成片和封面需要重新制作。");
      } else {
        setNotice("原画幅已保存，作品已有更新版本。可在历史版本中核对。");
      }
      return true;
    }
    if (sourceRangeDraft && (pending.input.operation_type === "InsertClipAtPlayhead" || pending.input.operation_type === "OverwriteClipAtPlayhead")
        && pending.input.expected_timeline_version_id === sourceRangeDraft.versionId
        && sourceRangeDraft.input.range.candidateKey === `${pending.input.asset_id}:${pending.input.segment_id}`
        && Number(sourceRangeDraft.input.range.start) === pending.input.source_start_seconds
        && Number(sourceRangeDraft.input.range.end) === pending.input.source_end_seconds
        && sourceRangeDraft.input.target.seconds === pending.input.playhead_seconds
        && (pending.input.operation_type === "InsertClipAtPlayhead" ? sourceRangeDraft.input.target.operation === "insert"
          : sourceRangeDraft.input.target.operation === "overwrite" && Number(sourceRangeDraft.input.overwriteEnd) === pending.input.overwrite_end_seconds)
    ) saveSourceRangeDraft(null);
    if (clipSplitDraft && !clipSplitDraft.held && pending.input.operation_type === "SplitClip"
        && pending.input.clip_id === clipSplitDraft.clipId && pending.input.expected_timeline_version_id === clipSplitDraft.versionId
        && Number(clipSplitDraft.seconds) === pending.input.split_time_seconds) saveClipSplitDraft(null);
    showLocalEditResult(receipt.result, base);
    if ('clip_id' in pending.input) {
      const draftKey = `${pending.taskId}:${pending.input.clip_id}`;
      setClipDrafts(current => { const next = { ...current }; delete next[draftKey]; return next; });
    }
    const savedSubject = pending.input.operation_type === "RemoveTimelineRanges" ? "文稿剪辑" : subtitleTranslation ? "英文字幕" : pending.input.operation_type === "AddFirstSubtitleCue"
      ? "首条字幕" : pending.input.operation_type === "UpdateSubtitleCue" ? "字幕修改"
      : pending.input.operation_type === "EditGraphicOverlay" ? "动画修改" : "镜头修改";
    setNotice(savedSubject + "已保存，可撤销。" + (editExecutionReadinessMessage(receipt.result.execution_readiness) ?? ""));
    return true;
  }

  async function queryMetadataSave() {
    const pending = pendingMetadataSaveRef.current;
    if (!pending || editRequestOperation.current || busy !== null) return;
    const operation = { taskId: pending.taskId, memberId: pending.memberId };
    editRequestOperation.current = operation;
    const owns = () => currentTaskId.current === pending.taskId && editRequestOperation.current === operation
      && editRequestScope.current === `subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`;
    setBusy("edit-confirm"); setError(null); setNotice(null);
    try { await readMetadataSave(pending, owns); }
    catch (cause) {
      if (!owns()) return;
      if (pending.awaitingRefresh) setNotice("暂时无法重新读取已保存的版本，请稍后再查。");
      else setError({ ...errorDetails(cause), metadataSave: { input: pending.input } });
    }
    finally {
      // Release only this operation's busy slot; an old response cannot clear a successor's slot.
      if (editRequestOperation.current === operation) {
        editRequestOperation.current = null;
        if (currentTaskId.current === operation.taskId) setBusy(null);
      }
    }
  }

  function timelineWriteInProgress() {
    return busy !== null || Boolean(editRequestRecoveryError.current
      || editRequestOperation.current || pendingMetadataSaveRef.current || pendingTimelineRestoreRef.current);
  }

  function baseStillCurrent(base: WorkspaceState["task"]) {
    const current = currentWorkspace.current.task;
    if (current.workspace_id === base.workspace_id && current.id === base.id
      && current.current_timeline_version_id === base.current_timeline_version_id
      && current.timeline_sequence === base.timeline_sequence) return true;
    setNotice("作品已更新，请核对最新版本后再操作。");
    return false;
  }

  async function saveMetadataEdit(input: MetadataEditInput, expectedVersionId?: string) {
    if (timelineWriteInProgress()) return false;
    const savesSelectedCue = input.operation_type === "UpdateSubtitleCue" && input.cue_id === selectedCueId
      && input.track_id === activeSubtitleTrack?.id && !input.confirm_review;
    if (input.operation_type === "RemoveTimelineRanges") {
      if (!speechPending || otherManualBlock || subtitleDraft || otherEditorDraft || timelineWriteBlocked) return false;
    } else if (!savesSelectedCue && requireSavedSubtitle()) return false;
    const taskSnapshot = currentWorkspace.current.task;
    if (expectedVersionId !== undefined && taskSnapshot.current_timeline_version_id !== expectedVersionId) return false;
    // Do not create a request locator for a command known to lack its required base.
    // Existing pending requests above still require their original receipt.
    if (taskSnapshot.current_timeline_version_id === null) {
      setError({ message: "当前故事板还没有可撤销的初始版本。", code: "timeline_version_required",
        impact: "修改没有提交，当前草稿已保留。", repairAction: "保留当前故事板并建立版本，再保存修改。" });
      return false;
    }
    const operation: { taskId: string; memberId: string | null } = { taskId: taskSnapshot.id, memberId: null };
    editRequestOperation.current = operation;
    const owns = () => currentTaskId.current === taskSnapshot.id && editRequestOperation.current === operation
      && (operation.memberId === null || editRequestScope.current === `subtitle-save:${taskSnapshot.workspace_id}:${taskSnapshot.id}:${operation.memberId}`);
    setBusy("edit-confirm"); setError(null); setNotice(null); invalidateEditPreview();
    try {
      const memberId = await editRequestMemberId();
      operation.memberId = memberId;
      if (!owns() || !baseStillCurrent(taskSnapshot) || recoverEditingRequests(memberId)) return false;
      const subtitleStorageKey = `subtitle-save:${taskSnapshot.workspace_id}:${taskSnapshot.id}:${memberId}`;
      const pending: PendingMetadataSave = { memberId, taskId: taskSnapshot.id, workspaceId: taskSnapshot.workspace_id,
        input: JSON.parse(JSON.stringify({ ...input, request_id: crypto.randomUUID(),
          expected_timeline_version_id: taskSnapshot.current_timeline_version_id,
          expected_timeline_sequence: taskSnapshot.timeline_sequence })) };
      const serialized = JSON.stringify(pending);
      sessionStorage.setItem(subtitleStorageKey, serialized);
      if (sessionStorage.getItem(subtitleStorageKey) !== serialized) throw new Error("无法保留原保存请求，本次没有提交。");
      pendingMetadataSaveRef.current = pending;
      setPendingMetadataSave(pending);
      // A failed POST response is not evidence that the write did not happen.
      try { await applyCreationTaskExactEdit(pending.taskId, pending.input); }
      catch (cause) {
        const stored = sessionStorage.getItem(subtitleStorageKey);
        if (!stored || (JSON.parse(stored) as PendingMetadataSave).input.request_id !== pending.input.request_id) return false;
        pending.submissionError = errorDetails(cause);
        sessionStorage.setItem(subtitleStorageKey, JSON.stringify(pending));
        if (!owns()) return false;
        setPendingMetadataSave({ ...pending });
      }
      return await readMetadataSave(pending, owns);
    } catch (cause) {
      if (owns()) {
        const pending = pendingMetadataSaveRef.current;
        const failure = errorDetails(cause);
        setError(pending ? { ...failure, metadataSave: { input: pending.input } } : failure);
      }
      return false;
    }
    finally {
      // Release only this operation's busy slot; an old response cannot clear a successor's slot.
      if (editRequestOperation.current === operation) {
        editRequestOperation.current = null;
        if (currentTaskId.current === operation.taskId) setBusy(null);
      }
    }
  }

  async function previewExactEdit(input: CreationTaskExactEditInput, media = false) {
    if (isMetadataSaveInput(input) && !media) return saveMetadataEdit(input);
    if (requireSavedSubtitle()) return false;
    if (busy !== null) return false;
    const base = currentWorkspace.current;
    setBusy("edit-confirm"); setError(null); setNotice(null); invalidateEditPreview();
    const revision = editContextRevision.current;
    const sequence = ++previewRequestSequence.current;
    let saved = false;
    try {
      if (media || input.operation_type.startsWith("Delete") || (input.operation_type === "EditGraphicOverlay" && input.overlay_action === "delete")) {
        const submitted = media ? {...input,request_id:crypto.randomUUID(),
          expected_timeline_version_id:task.current_timeline_version_id,expected_timeline_sequence:task.timeline_sequence} : input;
        const response = await (media ? previewCreationTaskExactEdit(task.id, submitted, {draftOnly:false}) : previewCreationTaskExactEdit(task.id, submitted));
        const preview = await resolveEditMedia(response, revision);
        if (currentTaskId.current !== task.id || revision !== editContextRevision.current) return false;
        setEditPreview(preview);
        saved = true;
      } else {
        const result = await applyCreationTaskExactEdit(task.id, input);
        if ("status" in result) {
          setPendingLocalEdit({ taskId: task.id, jobId: result.job_id,
            operationType: input.operation_type, targetRefs: input.operation_type === "RegenerateNarrationSegment"
              ? [`narration:${input.narration_segment_id}`] : selectedEditContext ? [selectedEditContext.ref] : [] });
          setNotice(queuedEditNotice(input.operation_type));
          await refresh(true);
          return false;
        }
        saved = true;
        showLocalEditResult(result, base);
        setNotice('修改已保存，可撤销。' + (editExecutionReadinessMessage(result.execution_readiness) ?? ''));
        setClipDrafts(current => {
          const next = { ...current };
          if (selectedClipId) delete next[`${task.id}:${selectedClipId}`];
          return next;
        });
        setEditorDraft(false);
        await refresh(true);
      }
    } catch (cause) {
      if (currentTaskId.current === task.id && revision === editContextRevision.current && !mediaController.current?.signal.aborted && !(cause instanceof TaskMediaJobError && ["cancelled", "stale"].includes(cause.job.status))) setError(errorDetails(cause));
      return saved;
    } finally { if (currentTaskId.current === task.id && sequence === previewRequestSequence.current) setBusy(null); }
    return saved;
  }

  function clearTimelineRestore(pending: PendingTimelineRestore, owns: () => boolean) {
    sessionStorage.removeItem(`timeline-restore:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`);
    if (owns()) { pendingTimelineRestoreRef.current = null; setPendingTimelineRestore(null); }
  }

  async function readTimelineRestore(pending: PendingTimelineRestore, owns: () => boolean) {
    if (await editRequestMemberId() !== pending.memberId) throw new Error("请切回原成员账号查询撤销重做结果。");
    const receipt = await readCreationTaskTimelineRestore(pending.taskId, pending.input.request_id);
    if (!owns()) return;
    if (receipt.task_id !== pending.taskId || receipt.request_id !== pending.input.request_id || receipt.action !== pending.action
      || (pending.input.target_operation_id !== undefined && receipt.target_operation_id !== pending.input.target_operation_id))
      throw new Error("撤销重做回执与原请求不一致");
    await refresh(true, () => owns());
    if (!owns()) return;
    if (receipt.status === "applied" || receipt.status === "refused") clearTimelineRestore(pending, owns);
    if (receipt.status === "applied") {
      setClipDrafts({}); setSelectedNarrationSegmentId(null); setSelectedCover(false);
      setNotice("原修改的撤销或重做已保存。" + (editExecutionReadinessMessage(receipt.execution_readiness) ?? ""));
    } else {
      setNotice(receipt.failure?.reason ?? (receipt.status === "refused" ? "原操作因冲突被拒绝。" : "原结果尚未核实，请继续查询原请求。"));
    }
  }

  function restoreReadIssue(action: PendingTimelineRestore["action"]) {
    return errorDetails(new Error(`暂时无法查询${action === "undo" ? "撤销" : "重做"}结果。请稍后再查，先不要重复操作。`));
  }

  async function queryTimelineRestore() {
    const pending = pendingTimelineRestoreRef.current;
    if (!pending || pending.taskId !== task.id || editRequestOperation.current || busy !== null) return;
    const operation = { taskId: pending.taskId, memberId: pending.memberId };
    editRequestOperation.current = operation;
    const owns = () => currentTaskId.current === pending.taskId && editRequestOperation.current === operation
      && editRequestScope.current === `subtitle-save:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`;
    setBusy("undo"); setError(null);
    try { await readTimelineRestore(pending, owns); }
    catch { if (owns()) setError(restoreReadIssue(pending.action)); }
    finally {
      if (editRequestOperation.current === operation) {
        editRequestOperation.current = null;
        if (currentTaskId.current === pending.taskId) setBusy(null);
      }
    }
  }

  async function undoTimeline(redo = false, targetOperationId?: string) {
    if (timelineWriteInProgress() || requireSavedSubtitle()) return;
    const taskSnapshot = currentWorkspace.current.task;
    const operation: { taskId: string; memberId: string | null } = { taskId: taskSnapshot.id, memberId: null };
    editRequestOperation.current = operation;
    const owns = () => currentTaskId.current === taskSnapshot.id && editRequestOperation.current === operation
      && (operation.memberId === null || editRequestScope.current === `subtitle-save:${taskSnapshot.workspace_id}:${taskSnapshot.id}:${operation.memberId}`);
    setBusy("undo"); setError(null); setNotice(null); invalidateEditPreview();
    let writeReturned = false;
    let postStarted = false;
    let pending: PendingTimelineRestore | null = null;
    try {
      const memberId = await editRequestMemberId();
      operation.memberId = memberId;
      if (!owns() || !baseStillCurrent(taskSnapshot) || recoverEditingRequests(memberId)) return;
      const key = `timeline-restore:${taskSnapshot.workspace_id}:${taskSnapshot.id}:${memberId}`;
      pending = { taskId: taskSnapshot.id, workspaceId: taskSnapshot.workspace_id, memberId, action: redo ? "redo" : "undo",
        input: { request_id: crypto.randomUUID(), ...(targetOperationId ? { target_operation_id: targetOperationId } : {}),
          expected_timeline_version_id: taskSnapshot.current_timeline_version_id, expected_timeline_sequence: taskSnapshot.timeline_sequence } };
      const serialized = JSON.stringify(pending);
      sessionStorage.setItem(key, serialized);
      if (sessionStorage.getItem(key) !== serialized) throw new Error("无法保留撤销重做原请求，本次没有提交。");
      pendingTimelineRestoreRef.current = pending; setPendingTimelineRestore(pending);
      postStarted = true;
      await (redo ? redoCreationTaskTimeline : undoCreationTaskTimeline)(pending.taskId, pending.input);
      writeReturned = true;
      await readTimelineRestore(pending, owns);
    } catch (cause) {
      const action = redo ? "重做" : "撤销";
      let issue = writeReturned ? restoreReadIssue(redo ? "redo" : "undo")
        : errorDetails(new Error(`本次${action}未提交。请检查登录状态和本机可用空间后重试。`));
      if (pending && postStarted && !writeReturned) {
        try {
          if (cause instanceof CreationPlanApiError && ["not_submitted", "rejected"].includes(cause.submissionEffect ?? "")) {
            clearTimelineRestore(pending, owns);
            const outcome = cause.submissionEffect === "not_submitted" ? "未提交" : "未应用";
            issue = errorDetails(new Error(`本次${action}${outcome}。请核对作品版本后重试。`));
          } else {
            issue = errorDetails(new Error(`${action}结果尚未核实，请先查询结果。`));
            pending.submissionError = errorDetails(cause);
            sessionStorage.setItem(`timeline-restore:${pending.workspaceId}:${pending.taskId}:${pending.memberId}`, JSON.stringify(pending));
          }
        } catch {
          issue = errorDetails(new Error(`无法在本机更新${action}记录。请先核对作品版本，避免重复操作。`));
        }
      }
      if (owns()) {
        setError(issue);
        try { await refresh(true, () => owns()); }
        catch { if (owns()) setError({ ...issue, message: issue.message + " 作品暂时无法刷新，请稍后重新打开。" }); }
      }
    } finally {
      if (editRequestOperation.current === operation) {
        editRequestOperation.current = null;
        if (currentTaskId.current === taskSnapshot.id) setBusy(null);
      }
    }
  }

  const hasReviewOutput = hasCurrentReviewOutput(workspace);
  const workspaceStatus = task.stage_status === "failed"
    ? { label: "需要处理" }
    : task.stage_status === "waiting_for_user"
      ? { label: "等待确认" }
      : { label: task.stage_status === "running"
        ? "正在处理"
        : executionError?.code === "device_budget_unavailable"
          ? "设备资源待处理"
          : hasReviewOutput && task.current_timeline_version_id
            ? "成片已就绪"
            : task.output_ready
              ? "成片输出待核对"
              : "尚未生成成片" };

  const [segmentsOpen, setSegmentsOpen] = useState(false);
  const isEditor = activeView === "montage";
  const [editorMode, setEditorMode] = useWorkspaceViewState<"simple" | "pro">(
    `task:${editorMemberTaskScope ?? task.id}.editorMode`, "simple");
  const timelineWriteBlocked = !editRequestRecoveryReady || Boolean(pendingMetadataSave || pendingTimelineRestore);
  const visibleEditorSaveNotice = subtitleDraft === "blocked" ? "这句字幕还没保存。请先保存或还原本句，再继续操作。"
    : editorSaveNotice?.taskId === task.id
    && editorSaveNotice.versionId === task.current_timeline_version_id ? editorSaveNotice.message : null;
  const hasTimeline = Boolean(workspace.montage);
  const selectedClip = selectedClipIndex >= 0 ? workspace.montage?.clips[selectedClipIndex] : undefined;
  const cutBaseId = task.current_timeline_version_id;
  const cutAssetId = selectedClip?.asset_id;
  const currentSourceCut = sourceCut?.target.taskId === task.id && sourceCut.memberScope === editorMemberTaskScope ? sourceCut : null;
  const sourceCutTarget = currentSourceCut?.target;
  const sourceCutOpen = Boolean(currentSourceCut?.open);
  const selectedCutKey = selectedClip && editorMemberTaskScope && cutBaseId
    ? JSON.stringify([editorMemberTaskScope, cutBaseId, selectedClip.id, selectedClip.asset_id,
      selectedClip.source_reference, selectedClip.source_start_seconds, selectedClip.source_end_seconds]) : null;
  useEffect(() => {
    setSourceCut(current => current && (current.target.taskId !== task.id || current.memberScope !== editorMemberTaskScope) ? null : current);
  }, [task.id, editorMemberTaskScope]);
  function hideSourceCut() {
    setSourceCut(current => current?.open ? { ...current, open: false } : current);
  }
  function closeSourceCut() {
    hideSourceCut();
    const source = sourceCutTrigger.current;
    const focusTarget = source?.isConnected && !source.closest("[hidden]")
      ? source : persistentStage.current?.querySelector<HTMLElement>('[role="slider"]');
    focusTarget?.focus({ preventScroll: true });
  }
  function escapeSourceCut(event: KeyboardEvent<HTMLElement>) {
    if (!sourceCutOpen || event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    closeSourceCut();
  }
  const sourceCutControl = selectedClip && selectedCutKey && editorMemberTaskScope && cutBaseId && task.timeline_sequence >= 1
    && cutAssetId && !selectedClip.person_render_id && selectedClip.source_end_seconds > selectedClip.source_start_seconds
    ? {
      "aria-controls": currentSourceCut?.key === selectedCutKey ? sourceCutPanelId : undefined,
      "aria-expanded": sourceCutOpen && currentSourceCut?.key === selectedCutKey,
      onKeyDown: escapeSourceCut,
      onClick: (event: MouseEvent<HTMLButtonElement>) => {
        if (sourceCutOpen && currentSourceCut?.key === selectedCutKey) {
          closeSourceCut();
          return;
        }
        sourceCutTrigger.current = event.currentTarget;
        setCanvasOpenTask(null);
        setHistoryTask(null);
        setSourceCut({ key: selectedCutKey, memberScope: editorMemberTaskScope, open: true,
          target: { taskId: task.id, baseVersionId: cutBaseId, baseSequence: task.timeline_sequence,
            assetId: cutAssetId, clipNumber: selectedClipIndex + 1,
            sourceName: selectedClip.source_reference.split("/").pop() || "当前素材",
            start: selectedClip.source_start_seconds, end: selectedClip.source_end_seconds },
        });
      },
    } : undefined;
  const clipDraftKey = selectedClip ? `${task.id}:${selectedClip.id}` : undefined;
  const savedClipDraft = selectedClip ? createVideoClipDraft(selectedClip) : undefined;
  const clipDraft = clipDraftKey && savedClipDraft ? clipDrafts[clipDraftKey] ?? savedClipDraft : undefined;
  const clipDraftChanged = Boolean(clipDraft && savedClipDraft && (
    clipDraft.start !== savedClipDraft.start || clipDraft.mode !== savedClipDraft.mode
    || clipDraft.x !== savedClipDraft.x || clipDraft.y !== savedClipDraft.y
  ));
  function updateClipDraft(next: VideoClipDraft) {
    if (!clipDraftKey || !savedClipDraft) return;
    setClipDrafts(current => ({ ...current, [clipDraftKey]: next }));
    setEditorDraft(next.start !== savedClipDraft.start || next.mode !== savedClipDraft.mode
      || next.x !== savedClipDraft.x || next.y !== savedClipDraft.y);
  }
  const splitDraftClip = clipSplitDraft && workspace.montage?.clips.find(clip => clip.id === clipSplitDraft.clipId);
  const selectedClipSplitDraft = clipSplitDraft && clipSplitDraft.clipId === selectedClip?.id ? clipSplitDraft : null;
  const canEditSelectedSplitPoint = Boolean(editorMemberTaskScope) && (!clipSplitDraft
    || (selectedClipSplitDraft !== null && !selectedClipSplitDraft.held
      && selectedClipSplitDraft.versionId === task.current_timeline_version_id));
  function updateClipSplitDraft(seconds: string) {
    if (!selectedClip || !canEditSelectedSplitPoint) return;
    markReplayEditorInteraction();
    saveClipSplitDraft({ clipId: selectedClip.id, seconds, versionId: task.current_timeline_version_id, held: false });
  }
  function restoreClipSplitDraft() {
    if (!clipSplitDraft || !splitDraftClip) return;
    selectClip(splitDraftClip.id, false);
    saveClipSplitDraft({ ...clipSplitDraft, versionId: task.current_timeline_version_id, held: false });
  }
  const quickInspector = isEditor && selectedClip && clipDraft && !selectedOverlay && !selectedAudioId
    ? (openDetails: () => void) => <VideoClipQuickEditor
      key={clipDraftKey}
      clip={selectedClip}
      index={selectedClipIndex}
      busy={busy !== null}
      draft={clipDraft}
      onDraftStateChange={updateClipDraft}
      onDraftChange={markReplayEditorInteraction}
      onPreview={input => void previewExactEdit(input)}
      onOpenDetails={openDetails}
      sourceCutControl={sourceCutControl}
    />
    : undefined;
  function openSubtitleWorkspace(id: string, trackId: string) {
    const message = locateSavedEdit(workspace, { kind: "subtitle", id, trackId });
    if (message) setNotice(message);
  }
  const subtitleInspector = isEditor && editorMode === "pro" && selectedSubtitleCue && activeSubtitleTrack?.status === "valid"
    && activeSubtitleTrack.timeline_version_id === task.current_timeline_version_id
    ? <SubtitleCueEditor compact key={`${task.id}:${task.current_timeline_version_id}:${activeSubtitleTrack.id}:${selectedSubtitleCue.id}`}
        versionId={task.current_timeline_version_id} cue={selectedSubtitleCue} index={selectedCueIndex}
        track={activeSubtitleTrack} tracks={workspace.subtitle_tracks} busy={busy !== null || timelineWriteBlocked}
        onSeek={positionAudioListen} onOpenWorkspace={() => openSubtitleWorkspace(selectedSubtitleCue.id, activeSubtitleTrack.id)}
        onDraftChange={(dirty = true) => {
          markReplayEditorInteraction();
          setSubtitleDraft(dirty ? "editing" : null);
        }} onPreview={input => void previewExactEdit(input)} />
    : selectedSubtitleCue || selectedCover
    ? <SubtitleCoverInspector selectedCover={selectedCover} selectedCue={selectedSubtitleCue} selectedTrack={activeSubtitleTrack} cover={workspace.cover_asset} translationCapability={workspace.subtitle_translation_capability} frameCapability={workspace.cover_frame_capability} imageCapability={workspace.image_generation_capability} />
    : undefined;
  const pendingClipTrim = hasPendingClipTrim(task.id, workspace.montage?.clips ?? [], clipDrafts);
  const otherDraft = Boolean(subtitleDraft || otherEditorDraft || otherManualBlock || clipDraftChanged || pendingClipTrim || editPreview || timelineWriteBlocked);
  const pictureEditBlocked = speechPending || otherDraft;
  const selectedLane = workspace.montage?.video_tracks?.find(track=>track.id===(selectedClip?.video_track_id??"v1"));
  const inspector = isEditor
    ? selectedOverlay ? <GraphicOverlayEditor onMediaPreview={input=>void previewExactEdit(input,true)} taskId={task.id} versionId={task.current_timeline_version_id} items={workspace.montage!.graphic_overlays??[]} selectedId={selectedOverlay.id} onSelect={selectOverlay} duration={workspace.montage!.duration_seconds} busy={busy!==null} onPreview={input=>void previewExactEdit(input)} onDraftChange={() => changeEditorDraft(true)} />
    : selectedAudioTrack ? <AudioTimelineInspector track={selectedAudioTrack} clip={selectedAudioClip} versionId={task.current_timeline_version_id} playhead={audioPlayhead} busy={busy !== null} onPreview={input=>void previewAudio(input)} onDraftChange={() => changeEditorDraft(true)} />
    : selectedClip ? <VideoClipInspector
      layoutControls={selectedLane && workspace.montage?.picture_spans?.length && task.current_timeline_version_id ?
        <LayoutInspector key={`${task.current_timeline_version_id}:${selectedClip.id}`} clip={selectedClip}
          disabled={Boolean(busy || pictureEditBlocked || selectedClip.locked || selectedLane.locked || !selectedLane.visible)}
          save={input=>void previewExactEdit(input)}/> : null}
      activeRangeDraft={sourceRangeDraft && !sourceRangeDraft.held && sourceRangeDraft.clipId === selectedClip.id
        && sourceRangeDraft.versionId === task.current_timeline_version_id ? sourceRangeDraft.input : undefined}
      activeSplitDraft={selectedClipSplitDraft?.seconds}
      splitDraftReady={canEditSelectedSplitPoint}
      onSplitDraftChange={updateClipSplitDraft}
      canStartInsert={() => {
        if (!sourceRangeDraft) return true;
        setNotice("已有手动源区间，请先恢复、完成或放弃这份草稿。");
        return false;
      }}
      onRangeDraft={(input, candidateName) => {
        if (input.target && input.range && task.current_timeline_version_id)
          saveSourceRangeDraft({ clipId: selectedClip.id, versionId: task.current_timeline_version_id, candidateName,
            held: false, input: { ...input, target: input.target, range: input.range } });
      }} sourceCutControl={sourceCutControl} onTemplatePreview={input=>void previewExactEdit(input,true)} onSelectOverlay={selectOverlay} getPlayhead={() => playheadRef.current} onVisualSave={input=>void saveVisualDraft(input)} onVisualPreview={input=>void previewExactEdit(input,true)} clip={selectedClip} index={selectedClipIndex} count={workspace.montage!.clips.length} taskId={task.id} versionId={task.current_timeline_version_id} subtitleTracks={workspace.subtitle_tracks} personRender={workspace.person_renders.find(item => item.id === selectedClip.person_render_id)} personRenderCapability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} graphicOverlays={workspace.montage!.graphic_overlays} durationSeconds={workspace.montage!.duration_seconds} allClipIds={workspace.montage!.clips.map(item => item.id)} hasOutput={Boolean(workspace.montage!.output_url)} busy={busy !== null} initialDraft={clipDraft} onDraftStateChange={updateClipDraft} onPreview={input => void previewExactEdit(input)} onDraftChange={changeEditorDraft} onReplace={() => { setInserting(false); void showReplacementCandidates(selectedClip.id); }} candidates={replacementCandidates} replacing={replacementClipId === selectedClip.id} onAddSegment={atPlayhead => { setReplacementClipId(null); void showInsertCandidates(selectedClip.id, atPlayhead); }} inserting={inserting} onPerson={command => preparePersonEdit(selectedClip.id, command)} onAddOriginal={() => void previewEdit("提取当前镜头原声")} /> : selectedSubtitleCue ? subtitleInspector : undefined
    : activeView === "subtitle_cover" ? subtitleInspector
    : <Inspector activeView={activeView} busy={busy !== null} onPreparePersonEdit={preparePersonEdit} selectedContext={selectedEditContext} task={task} plan={workspace.plan} topic={workspace.selected_topic} scripts={workspace.scripts} narration={workspace.narration} montage={workspace.montage} personRenders={workspace.person_renders} personRenderCapability={workspace.person_render_capability} />;

  // target_refs is the actual proposal scope; external_effects is explanatory
  // copy (even a local crop includes it), not a boolean permission/fee flag.
  const operation = editPreview?.proposal.operation;
  const previewCommand = editPreview && !previewInputOwner.current ? editPreview.intent.raw_command : editCommand;
  const ordinaryObjectEdit = operation && (["ReplaceClip", "ChangeCrop", "TrimClip", "ChangeClipSpeed", "SetClipLock", "ConfirmClip", "SetClipTransition", "AdjustVisualEffects", "UpdateSubtitleCue"].includes(operation.operation_type)
    || (operation.operation_type === "EditGraphicOverlay" && operation.payload.overlay_action === "update"));
  const localConfirmation = Boolean(!inRunDetails && (inspector || quickInspector) && ordinaryObjectEdit && selectedEditContext && editPreview
    && editPreview.proposal.task_id === task.id && editPreview.proposal.workspace_id === task.workspace_id
    && editPreview.proposal.target_refs.length > 0
    && editPreview.proposal.target_refs.every(ref => ref === selectedEditContext.ref));
  const inspectorConfirmation = localConfirmation && editPreview ? <EditPreviewCard key={editPreview.proposal.id} preview={editPreview} busy={busy} compact command={previewCommand} kind="config" onCancel={invalidateEditPreview} onConfirm={() => void confirmEdit()} /> : null;
  const sharingControls = (
    <div className={styles.sharingControls}>
      <div className={styles.taskVisibility}>
        <span>{task.visibility === "shared" ? "任务：团队共享" : "任务：仅自己可见"}</span>
        {task.visibility === "shared"
          ? <button disabled={visibilityBusy || busy !== null} onClick={() => void changeTaskVisibility("private")} type="button">收回</button>
          : <button disabled={visibilityBusy || busy !== null} onClick={() => void changeTaskVisibility("shared")} type="button">共享给团队</button>}
      </div>
      <div className={styles.taskVisibility}>
        <span>方案：{planVisibility === null ? "状态未知" : planVisibility === "shared" ? "团队共享" : "仅自己可见"}</span>
        {planVisibility === "shared"
          ? <button disabled={visibilityBusy || busy !== null} onClick={() => void changePlanVisibility("private")} type="button">方案收回</button>
          : planVisibility === "private"
            ? <button disabled={visibilityBusy || busy !== null} onClick={() => void changePlanVisibility("shared")} type="button">方案共享给团队</button>
            : null}
      </div>
      {visibilityError ? <p role="alert">{visibilityError}</p> : null}
    </div>
  );

  const reviewPane = !hasReviewOutput ? "prepare" : reviewChoice?.taskId === task.id ? reviewChoice.pane : "result";
  function selectReviewPane(pane: "prepare" | "result") {
    keepCurrentEditorPosition();
    setReviewChoice({ taskId: task.id, pane });
  }
  const reviewTabKey = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    if (!hasReviewOutput) return;
    const pane = event.key === "Home" ? "prepare" : event.key === "End" ? "result" : reviewPane === "prepare" ? "result" : "prepare";
    selectReviewPane(pane);
    document.getElementById(`review-${pane}-${task.id}`)?.focus();
  };

  const hasContextConversation = !savingTemplate && (
    (activeView === "script" && task.stage === "script" && !task.confirmed_script_id)
    || ((activeView === "montage" || activeView === "review") && workspace.montage)
    || (activeView === "narration" && workspace.narration)
    || (activeView === "subtitle_cover" && activeSubtitleTrack)
  );
  const legacyHistory = <TaskConversationHistory key={task.id} taskId={task.id} />;
  const materialUsage = workspace.montage && task.current_timeline_version_id
    ? { taskId: task.id, taskName: task.name, versionId: task.current_timeline_version_id, clips: workspace.montage.clips, selectedClipId }
    : undefined;
  const taskModelMember = editorMemberTaskScope
    ? (JSON.parse(editorMemberTaskScope) as [string, string, string])[2] : null;
  const taskAssistantProps: HomeCommandComposerProps = { task, legacyHistory, sendAccess: modelAccess, taskModelMember, onTaskUpdated: () => refresh(true), taskContext: {
      timelinePresent: hasTimeline,
      localEditAvailable: localAssistantEditAvailable,
      editConfirmationBlocked: manualDraftEditBlock,
      materialUsage,
      onReplaceClipFromMaterial: selectedEditContext?.kind === "clip" ? async source => {
        if (currentTaskId.current !== task.id || currentWorkspace.current.task.current_timeline_version_id !== source.versionId ||
          replacementTarget.current !== source.clipId) return false;
        return saveMetadataEdit({ operation_type: "ReplaceClip", clip_id: source.clipId,
          asset_id: source.assetId, segment_id: source.segmentId, source_start_seconds: source.startSeconds });
      } : undefined,
      stage: selectedCommandStage,
      selectedObjectRefs: selectedCommandRefs,
      getPlayheadMs: () => playheadRef.current === null ? null : Math.round(playheadRef.current * 1000),
      onTransferReply: activeView === "script" ? transferReplyToDraft : undefined,
      transferDraftState: latestScript?.selection_status === "confirmed" ? "confirmed" : latestScript?.selection_status === "draft" ? "draft" : "none",
      onOpenResultStage: openAssistantResult,
      onTaskEditSaved: (result, conversationId) => showLocalEditResult(result, workspace, conversationId),
      prepareTitleReplay,
      onOpenEditProposal: turn => void openSavedEditProposal(turn),
      onPreviewPinnedEdit: pinnedCommandTarget && (currentPinned?.kind === "shot" || currentPinned?.kind === "subtitle") && busy === null
        ? () => void previewEdit() : undefined,
    } };
  const selectedContextLabel = hasFixedTimelineReference || !selectedEditContext ? null
    : isEditor && selectedOverlay ? `${selectedEditContext.label} · ${editorTime(selectedOverlay.start_seconds)}–${editorTime(selectedOverlay.end_seconds)}`
    : isEditor && selectedClip && !selectedAudioId ? `${selectedEditContext.label} · ${editorTime(selectedClip.timeline_start_seconds)}–${editorTime(selectedClip.timeline_end_seconds)}`
    : selectedEditContext.label;
  const canPreviewCommand = hasFixedTimelineReference ? Boolean(pinnedCommandTarget) : Boolean(selectedContextLabel);
  const conversation = hasContextConversation
    ? <ContextCommandBar key={task.id} compact localConfirmation={localConfirmation} scriptMode={activeView === "script"}
      busy={busy} command={editCommand} previewCommand={previewCommand} preview={inRunDetails ? null : editPreview}
      onCancel={invalidateEditPreview} onConfirm={() => void confirmEdit()} onExactPreview={canPreviewCommand ? () => void previewEdit() : undefined}
      onSelectionPreview={indices => void reviseCompoundSelection(indices)}
      onCommandChange={value => {
        setEditCommand(value);
        if (!assistantPreview && (editPreview?.proposal.operation.operation_type !== "EditCompoundTimeline"
          || !editPreview.proposal.operation.payload.selection_enabled)) invalidateEditPreview();
      }}
      assistantState={assistantConversation} assistantConfigured={modelAccess.configured} legacyHistory={legacyHistory}
      taskModelAvailable={Boolean(selectionState?.items.some(item => "task_id" in item)) || !selectedMaterialReference?.selection}
      taskModelMember={taskModelMember}
      onAssistantSend={askAssistant} onOpenEditProposal={turn => void openSavedEditProposal(turn)} onOpenResultStage={openAssistantResult}
      onAssistantSendLocalEdit={localAssistantEditAvailable ? text => askAssistant(text, undefined, true) : undefined}
      onTransferReply={activeView === "script" ? transferReplyToDraft : undefined}
      transferDraftState={latestScript?.selection_status === "confirmed" ? "confirmed" : latestScript?.selection_status === "draft" ? "draft" : "none"}
      onConversationChange={() => {
        generationReadOwner.current = null;
        assistantRequestSequence.current += 1;
        previewRequestSequence.current += 1;
        invalidateEditPreview();
        setBusy(null);
        setError(null);
      }}
      materialUsage={materialUsage}
      materialContextLabel={hasFixedTimelineReference || selectedEditContext ? null : selectedMaterialReference?.label ?? null}
      selectedContextLabel={selectedContextLabel}
      selectedContextPlaceholder={hasFixedTimelineReference || selectedEditContext ? "说说怎么改" : selectedMaterialReference
        ? "说说想怎样整理这条素材" : activeView === "script" ? "说说文案想怎么写" : "想问什么？"} />
    : <HomeCommandComposer {...taskAssistantProps} />;

  const selectedReferenceAction = hasContextConversation ? <SelectedObjectReferenceAction onReference={referenceSelectedObject} referenceLabel={selectedEditContext && selectedEditContext.kind !== "cover" ? `引用${selectedEditContext.label}到对话` : undefined} /> : undefined;
  const comparisonClip = workspace.montage?.clips[selectedClipIndex];
  const formalVersionId = task.current_timeline_version_id;
  const comparing = isEditor && candidateComparison?.taskId === task.id;
  useLayoutEffect(() => {
    if (!candidateComparison && comparisonTrigger.current) {
      comparisonTrigger.current.focus({ preventScroll: true });
      comparisonTrigger.current = null;
    }
  }, [candidateComparison]);
  const compareSelectedClip = comparisonClip && !comparisonClip.locked && !comparisonClip.person_render_id && formalVersionId && task.timeline_sequence >= 1
    ? (event: MouseEvent<HTMLButtonElement>) => {
      comparisonTrigger.current = event.currentTarget;
      hideSourceCut();
      montageVideoRef.current?.pause();
      setCandidateComparison({
        taskId: task.id, clipId: comparisonClip.id, clipNumber: selectedClipIndex + 1,
        base: { id: formalVersionId, sequence: task.timeline_sequence },
      });
    }
    : undefined;
  const historyScope = `${task.workspace_id}:${task.id}`;
  const historyOpen = historyTask === historyScope;
  function closeHistory() {
    setHistoryTask(null);
    historyTrigger.current?.focus({ preventScroll: true });
  }
  function escapeHistory(event: KeyboardEvent<HTMLElement>) {
    if (!historyOpen || event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    closeHistory();
  }
  function toggleHistory(event: MouseEvent<HTMLButtonElement>) {
    if (historyOpen) {
      closeHistory();
      return;
    }
    historyTrigger.current = event.currentTarget;
    hideSourceCut();
    setCanvasOpenTask(null);
    setHistoryTask(historyScope);
  }
  const historyControl = {
    "aria-controls": historyPanelId, "aria-expanded": historyOpen, onClick: toggleHistory, onKeyDown: escapeHistory,
  };
  const timelineActions = isEditor ? <TimelineEditingActions busy={busy !== null} blockedReason={speechPending ? speechReminder : undefined} canUndo={!timelineWriteBlocked && Boolean(task.can_undo)} canRedo={!timelineWriteBlocked && Boolean(task.can_redo)} onUndo={() => { void undoTimeline(); }} onRedo={() => { void undoTimeline(true); }} onRecord={() => setRecordingOpen(true)} historyControl={historyControl} onCompare={compareSelectedClip} referenceAction={selectedReferenceAction} /> : undefined;
  function openEditingView(view: WorkspaceView) {
    panel.revealTaskPanel();
    openView(view);
  }
  const requestedReviewTask = locateSearch.get("view") === "review" && workbenchPage?.active !== false
    && task.id === initialWorkspace.task.id && canOpenStage("review", workspace) ? task.id : null;
  useEffect(() => {
    if (!requestedReviewTask) return;
    openEditingView("review");
    setReviewChoice({ taskId: requestedReviewTask, pane: "result" });
    // Apply the entry once. In-page stage and pane selections remain under the user's control.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedReviewTask]);

  const [resultInspectorRequest, setResultInspectorRequest] = useState(0);
  const [dismissInspector, setDismissInspector] = useState(0);
  function changeEditorMode(mode: "simple" | "pro") {
    setEditorMode(mode);
    if (mode === "pro") setResultInspectorRequest(request => request + 1);
    else if (!localConfirmation) {
      panel.revealTaskPanel();
      setResultInspectorRequest(0);
      setDismissInspector(request => request + 1);
    }
  }
  const [stageDetailsRequest, setStageDetailsRequest] = useState<object | null>(null);

  const [scriptResultFocus, setScriptResultFocus] = useState<{ id: string; request: number } | null>(null);

  function locateSavedEdit(current: WorkspaceState, target: TimelineEditTarget, seconds?: number) {
    if (requireSavedSubtitle()) return;
    if (target.kind === "title") {
      const overlay = current.montage?.graphic_overlays?.find(item => item.id === target.id);
      if (!overlay) return "当前版本找不到这次修改的标题，请在版本历史中核对。";
      openView("montage");
      selectOverlay(overlay.id, false);
      seekTimeline(overlay.start_seconds);
      setResultInspectorRequest(request => request + 1);
      return;
    }
    if (target.kind === "shot") {
      const clip = current.montage?.clips.find(item => item.id === target.id);
      if (!clip) return "当前时间线找不到这个镜头，请在版本历史中核对。";
      openView("montage");
      selectClip(clip.id, false);
      seekTimeline(seconds !== undefined && seconds >= clip.timeline_start_seconds && seconds < clip.timeline_end_seconds
        ? seconds : clip.timeline_start_seconds);
      setResultInspectorRequest(request => request + 1);
      return;
    }
    const cueTrack = current.subtitle_tracks.find(track => track.timeline_version_id === current.task.current_timeline_version_id
      && (!target.trackId || track.id === target.trackId) && track.cues.some(cue => cue.id === target.id));
    const cue = cueTrack?.cues.find(item => item.id === target.id);
    if (!cue || !cueTrack || !canOpenStage("subtitle_cover", current)) return "当前版本找不到这条字幕，请在版本历史中核对。";
    openEditingView("subtitle_cover");
    setActiveSubtitleTrackId(cueTrack.id);
    selectCue(cue.id);
    seekTimeline(seconds !== undefined && seconds >= cue.start_seconds && seconds < cue.end_seconds
      ? seconds : cue.start_seconds);
    setSubtitleFocusRequest(request => request + 1);
  }

  function openAssistantResult(...[stage, turn, trigger]: Parameters<OpenAssistantResult>) {
    const current = currentWorkspace.current;
    if (stage === "original-job") {
      const conversation = assistantConversation.conversation;
      const target = conversation ? originalProductionJob(conversation, turn.id) : null;
      if (workbenchPage?.active === false || !target
        || target.taskId !== current.task.id || target.workspaceId !== current.task.workspace_id) {
        return "当前对话没有可核验的原作业记录。";
      }
      jobDetailsAnchor.current = trigger ?? null;
      setOriginalJob(target);
      return;
    }
    const location = savedAssistantResultLocation(turn, current.task.id);
    if (workbenchPage?.active === false || !location || location.stage !== stage) {
      return "请回到这次操作所属的作品查看结果。";
    }
    if (location.stage === "script") {
      const editable = current.task.stage === "script" || current.task.can_revise_script;
      const shown = current.scripts.find(script => script.id === location.scriptId);
      const accessible = shown && (shown.id === current.scripts[0]?.id || !editable && shown.id === current.task.confirmed_script_id);
      if (!accessible || location.updatedAt && shown.updated_at.replace(/\+00:00$/, "Z") !== location.updatedAt.replace(/\+00:00$/, "Z")) {
        return "这条回复对应较早的文案版本。可在本轮回执中核对当时的修改。";
      }
      setScriptResultFocus(previous => ({ id: shown.id, request: (previous?.request ?? 0) + 1 }));
      openEditingView("script");
      return;
    }
    const audioResult = stage === "montage" ? savedAssistantAudioResult(turn) : null;
    if (!audioResult) {
      if (location.stage === "montage" && location.workspaceId === current.task.workspace_id
        && lastLocalEdit?.versionId === location.versionId && visibleLocalEdit?.kind === "title") {
        return locateSavedEdit(current, visibleLocalEdit);
      }
      if (current.task.current_timeline_version_id !== location.versionId) {
        return "这次修改保存在另一个时间线版本中，请在原作品的版本历史中查看。";
      }
      if (location.stage === "montage" && location.target) {
        if (location.workspaceId !== current.task.workspace_id) return "这次修改属于原作品，请回到该作品查看。";
        return locateSavedEdit(current, location.target);
      }
      if (location.stage === "narration" && (location.segmentId || location.sectionId)) {
        const segment = current.narration?.segments.find(item => location.segmentId
          ? item.id === location.segmentId : item.source_section_id === location.sectionId);
        if (!segment) return "当前配音中找不到这次修改的段落，请重新读取原作品。";
        openEditingView("narration");
        selectNarrationSegment(segment.id);
        return;
      }
      openEditingView(stage);
      return;
    }
    if (audioResult.taskId !== current.task.id || audioResult.workspaceId !== current.task.workspace_id) {
      return "这条音频修改属于原作品，请回到该作品查看。";
    }
    if (audioResult.versionId !== current.task.current_timeline_version_id) {
      return "这条音频修改保存在另一个时间线版本中，请在原作品的版本历史中查看。";
    }
    if (!audioResult.targetId) {
      openEditingView("montage");
      return;
    }
    const track = current.montage?.audio_timeline?.tracks.find(item =>
      item.id === audioResult.targetId || item.clips.some(clip => clip.id === audioResult.targetId));
    if (!track || !canOpenStage("montage", current)) {
      return "当前时间线找不到本次修改的音频对象，请在原作品的版本历史中核对。";
    }
    const clip = track.clips.find(item => item.id === audioResult.targetId);
    const seconds = (clip?.timeline_start_ms ?? track.clips[0]?.timeline_start_ms ?? 0) / 1000;
    openEditingView("montage");
    selectAudio(audioResult.targetId);
    seekTimeline(seconds);
    setResultInspectorRequest(request => request + 1);
  }
  const metadataError = error?.metadataSave;
  const metadataSubject = metadataError ? metadataSaveSubject(metadataError.input) : null;
  const metadataErrorTitle = metadataSubject ? metadataSubject.action + (metadataError?.effect ? "未完成" : "结果待核对") : undefined;
  const taskFailure = task.stage_status === "failed" && (task.stage_reason || task.stage_impact);
  const topicRun = topics?.latest_run;
  const failedTopicRun = task.stage === "topic" && task.stage_status === "failed"
    && topicRun?.status === "failed" && topicRun.task_id === task.id ? topicRun : null;
  const topicRecovered = task.stage_status === "waiting_for_user" && topics?.task.id === task.id && topics.candidates.length > 0;
  const topicError = task.stage === "topic" && error?.topicGeneration && !topicRecovered ? error : null;
  const topicFailure = topicError || (task.stage === "topic" && (taskFailure || failedTopicRun) ? {
    message: task.stage_reason ?? failedTopicRun?.reason ?? null,
    impact: task.stage_impact ?? failedTopicRun?.impact,
    repairAction: task.stage_repair_action ?? failedTopicRun?.repair_action,
    code: null,
  } : null);
  const workspaceIssue = error?.topicGeneration ? topicError : error;
  const automaticDetailsReason = workspaceIssue ?? executionError ?? pendingMetadataSave ?? pendingTimelineRestore;
  const failureDetailsReason = useMemo(() => {
    const status = execution?.job?.status;
    if (!taskFailure && !["failed", "cancelled", "interrupted"].includes(status ?? "")) return null;
    return { kind: "execution_failure", taskId: task.id, jobId: execution?.job?.id ?? null };
  }, [execution?.job?.id, execution?.job?.status, task.id, taskFailure]);
  const detailsRevealReason = useMemo(() => stageDetailsRequest
    ? { request: stageDetailsRequest, reason: automaticDetailsReason ?? failureDetailsReason }
    : automaticDetailsReason ?? failureDetailsReason, [stageDetailsRequest, automaticDetailsReason, failureDetailsReason]);
  function openCurrentStage() {
    openEditingView(task.stage);
    if (task.stage === "montage" && hasTimeline) setStageDetailsRequest({});
  }
  const auxiliaryHidden = comparing || (hasTimeline && !isEditor && (panel.resourceOpen || panel.inspectorOpen || panel.conversationFocused));
  const [stageScrollNode, setStageScrollNode] = useState<HTMLDivElement | null>(null);
  const stageScrollKey = `task:${task.id}:stage:${activeView}:scroll`;
  const stageViewState = workbenchPage?.viewState;
  const stageVisible = workbenchPage?.active !== false && !auxiliaryHidden;
  const pendingStageScroll = useRef<(() => void) | null>(null);
  useLayoutEffect(() => {
    if (!stageScrollNode || !stageViewState || !stageVisible) return;
    const saved = stageViewState.get(stageScrollKey) as { top: number; left: number } | undefined;
    const { top, left } = saved ?? { top: 0, left: 0 };
    const restore = () => {
      if (!stageScrollNode.clientHeight) return false;
      stageScrollNode.scrollTop = top;
      stageScrollNode.scrollLeft = left;
      return Math.abs(stageScrollNode.scrollTop - top) <= 1 && Math.abs(stageScrollNode.scrollLeft - left) <= 1;
    };
    if (restore()) return;
    const stop = () => { observer.disconnect(); pendingStageScroll.current = null; };
    const observer = new ResizeObserver(() => { if (restore()) stop(); });
    pendingStageScroll.current = stop;
    observer.observe(stageScrollNode);
    // Async stage content can grow inside a scrollport whose own size stays fixed.
    for (const child of stageScrollNode.children) observer.observe(child);
    return stop;
  }, [stageScrollNode, stageScrollKey, stageViewState, stageVisible, hasTimeline]);
  const titleEditVersionId = lastLocalEdit?.target.kind === "title" ? lastLocalEdit.versionId : null;
  const candidatePublication = titleEditVersionId && task.output_ready && workspace.montage?.status === "rendered"
    && workspace.montage.output_url ? titlePublicationCandidate(task, execution, titleEditVersionId) : undefined;
  const publicationKey = candidatePublication ? `${task.id}:${titleEditVersionId}:${candidatePublication.timeline_version_id}` : null;
  const [verifiedPublicationKey, setVerifiedPublicationKey] = useState<string | null>(null);
  const titlePublicationReady = Boolean(titleEditVersionId && task.output_ready
    && workspace.montage?.status === "rendered" && workspace.montage.output_url
    && verifiedPublicationKey === `${task.id}:${titleEditVersionId}:${task.current_timeline_version_id}`);
  const currentVersionId = task.current_timeline_version_id;
  const uncheckedReplayVersion = waitingTitleReplay && currentVersionId !== waitingTitleReplay.editVersionId
    && currentVersionId !== waitingTitleReplay.baseVersionId ? currentVersionId : null;
  const versionToVerify = candidatePublication?.timeline_version_id ?? uncheckedReplayVersion;
  useEffect(() => {
    if (!versionToVerify || !titleEditVersionId || titlePublicationReady || workbenchPage?.active === false) return;
    let active = true;
    // Both reads must identify the same current child, and only the production
    // receipt proves the input version. A history artifact alone is insufficient.
    void getCreationTaskTimelineVersion(task.id, versionToVerify).then(detail => {
      if (!active) return;
      if (candidatePublication && publicationKey && matchesTitlePublication(detail, task.id, titleEditVersionId, candidatePublication)) {
        setVerifiedPublicationKey(publicationKey);
      } else if (uncheckedReplayVersion === versionToVerify && detail.task_id === task.id
        && detail.version.id === versionToVerify && detail.version.is_current) {
        if (detail.version.parent_version_id !== titleEditVersionId || detail.version.operation_id !== null) {
          interruptTitleReplay("剪辑版本已变化，已取消原片段的自动回放。");
        } else if (candidatePublication) {
          interruptTitleReplay("已取消自动回放。请在制作与检查中核对成片。");
        }
      }
    }).catch(() => {
      // A later execution read can retry the history lookup.
    });
    return () => { active = false; };
  }, [candidatePublication, execution, interruptTitleReplay, publicationKey, task.id, titleEditVersionId,
    titlePublicationReady, uncheckedReplayVersion, versionToVerify, workbenchPage?.active]);
  const visibleLocalEdit = lastLocalEdit && (lastLocalEdit.versionId === task.current_timeline_version_id || titlePublicationReady)
    ? lastLocalEdit.target : null;
  const titleRenderJob = execution?.task_id === task.id && execution.job?.kind === "creation_task_execution" ? execution.job : null;
  const titleRenderRunning = execution?.current_stage === "render"
    && (titleRenderJob?.status === "queued" || titleRenderJob?.status === "running");

  useEffect(() => {
    if (!waitingTitleReplay) return;
    const waiting = waitingTitleReplay;
    if (waiting.taskId !== task.id || workbenchPage?.active === false || !waiting.isCurrent() || !waiting.canStart()) {
      interruptTitleReplay();
      return;
    }
    if (titleEditVersionId !== waiting.editVersionId) {
      interruptTitleReplay("剪辑版本已变化，已取消原片段的自动回放。");
      return;
    }
    if (currentVersionId === waiting.editVersionId && titleRenderRunning && titleRenderJob) {
      replayRenderJob.current = { turnId: waiting.turnId, jobId: titleRenderJob.id };
    }
    const observed = replayRenderJob.current;
    const renderAfterSave = execution?.stages.some(stage => stage.stage === "render" && Date.parse(stage.at) >= waiting.savedAt);
    if (titleRenderJob && ["failed", "cancelled", "interrupted"].includes(titleRenderJob.status)
      && (renderAfterSave || (observed?.turnId === waiting.turnId && observed.jobId === titleRenderJob.id))) {
      interruptTitleReplay("本次合成未完成。可在制作与检查中核对，成片就绪后手动回放。");
      return;
    }
    if (titlePublicationReady && currentVersionId) {
      setWaitingTitleReplay(null);
      setTitleReplayRequest({ turnId: waiting.turnId, versionId: currentVersionId,
        isCurrent: () => waiting.canStart() && currentWorkspace.current.task.current_timeline_version_id === currentVersionId });
    }
  }, [waitingTitleReplay, task.id, workbenchPage?.active, titleEditVersionId, currentVersionId, titleRenderRunning,
    titleRenderJob, titlePublicationReady, execution?.stages, interruptTitleReplay, busy, editorDraft, editPreview,
    assistantConversation.conversation?.id]);

  const waitingOnCurrentTask = waitingTitleReplay?.taskId === task.id && waitingTitleReplay.isCurrent();
  const replayStatus = waitingOnCurrentTask
    ? currentVersionId !== waitingTitleReplay.editVersionId ? "正在核对本次修改的成片版本。"
      : titleRenderRunning ? "合成进行中，完成后回放本次修改。"
        : "本次修改待合成。成片就绪后将回放修改片段。"
    : titleReplayNotice?.editVersionId === titleEditVersionId ? titleReplayNotice.message : undefined;
  const replayProductionAction = waitingOnCurrentTask && currentVersionId === waitingTitleReplay.editVersionId && !titleRenderRunning
    ? <Button variant="outline" type="button" onClick={() => { panel.revealTaskPanel(); setStageDetailsRequest({}); }}>查看制作与检查</Button>
    : null;

  function prepareTitleReplay(intent: TitleReplayIntent) {
    const editorRevision = replayEditorRevision.current;
    const playerPermission = replayPermissionRef.current?.();
    const editing = () => Boolean(currentBusy.current && currentBusy.current !== "execution"
      || currentEditorDraft.current || currentEditPreview.current);
    const initiallyEditing = editing();
    const previousTitle = lastLocalEdit?.target.kind === "title" ? lastLocalEdit : null;
    return async (input: TitleReplayInput, isCurrent: () => boolean) => {
      const saved = "saved" in input ? input.saved : undefined;
      const title = intent === "after-title-edit" && saved
        ? { versionId: saved.operation.result_version_id, target: savedTitleEditTarget(workspace, saved) }
        : previousTitle && (!previousTitle.conversationId || previousTitle.conversationId === input.conversationId)
          ? previousTitle : null;
      const current = currentWorkspace.current;
      const versionId = current.task.current_timeline_version_id;
      const ownsScope = () => isCurrent() && currentTaskId.current === task.id
        && currentWorkspace.current.task.workspace_id === task.workspace_id;
      const ownsVersion = () => ownsScope() && currentWorkspace.current.task.current_timeline_version_id === versionId;
      if (!ownsVersion()) return;
      if (!title || title.target?.kind !== "title" || !versionId
        || intent === "last-title-edit" && versionId !== task.current_timeline_version_id) return "当前版本没有可核验的修改片段。";
      const canStart = () => ownsScope() && !initiallyEditing && !editing()
        && replayEditorRevision.current === editorRevision && Boolean(playerPermission?.());
      if (intent === "after-title-edit" && saved && title.versionId) {
        if (!canStart()) return "已保留当前播放位置，成片就绪后可手动回放。";
        setTitleReplayNotice(null);
        setWaitingTitleReplay({ taskId: task.id, baseVersionId: saved.operation.base_version_id, editVersionId: title.versionId,
          turnId: input.turnId, savedAt: Date.parse(saved.operation.applied_at ?? saved.operation.created_at),
          isCurrent: ownsScope, canStart });
        executionController.pollExecution();
        return;
      }
      if (!current.task.output_ready || current.montage?.status !== "rendered" || !current.montage.output_url) {
        return versionId === title.versionId ? "当前修改版本待合成，成片就绪后可手动回放。"
          : "当前版本没有可核验的修改片段。";
      }
      let published = titlePublicationCandidate(current.task, execution, title.versionId);
      if (!published) {
        const status = await getCreationExecution(task.id).catch(() => null);
        published = titlePublicationCandidate(current.task, status, title.versionId);
        if (status && published && ownsVersion()) executionController.acceptExecution(status);
      }
      if (!ownsVersion()) return;
      if (!published) return "当前成片未能核实为这次修改的发布版本。";
      const key = `${task.id}:${title.versionId}:${versionId}`;
      if (verifiedPublicationKey !== key) {
        const detail = await getCreationTaskTimelineVersion(task.id, versionId).catch(() => null);
        if (!ownsVersion()) return;
        if (!detail || !matchesTitlePublication(detail, task.id, title.versionId, published)) {
          return "当前成片未能核实为这次修改的发布版本。";
        }
        setVerifiedPublicationKey(key);
      }
      if (!canStart()) return "已保留当前播放位置，可在右侧点击「回放刚才的修改」。";
      setTitleReplayRequest({ turnId: input.turnId, versionId, isCurrent: () => canStart() && ownsVersion() });
    };
  }
  const localEditResultAction = visibleLocalEdit ? <Button variant="ghost" type="button"
    aria-label={timelineEditTargetLabel(visibleLocalEdit)} title="修改已保存，可在当前版本核对"
    onClick={() => {
      const message = locateSavedEdit(currentWorkspace.current, visibleLocalEdit);
      if (message) setNotice(message);
    }}>定位修改</Button> : null;
  const [previewSteps, setPreviewSteps] = useState<{ proposalId: string; chosen: number[] } | null>(null);
  const sourceRecovery = task.current_timeline_version_id && task.timeline_sequence > 0 ? {
    taskId: task.id, planId: task.plan_id, versionId: task.current_timeline_version_id, sequence: task.timeline_sequence,
    memberScope: editRequestRecoveryReady ? editorMemberTaskScope : null, active: workbenchPage?.active ?? true,
    disabled: busy !== null || pendingTimelineRestore !== null, onRecovered: readRecoveredSource,
  } : null;
  const inlineTray = hasTimeline && isEditor;
  const activeEditingDetails = editingDetails?.taskId === task.id ? editingDetails.pane : null;
  const editingDisclosure = (pane: "requirements" | "quality") => ({
    open: activeEditingDetails === pane,
    onOpenChange: (open: boolean) => setEditingDetails(open ? { taskId: task.id, pane } : null),
  });
  const [requirementsDetailsContainer, setRequirementsDetailsContainer] = useState<HTMLDivElement | null>(null);
  const [jobDetailsContainer, setJobDetailsContainer] = useState<HTMLDivElement | null>(null);
  const renderQualityCheck = () => <FinalVideoQualityCheck
    taskId={task.id} versionId={task.current_timeline_version_id} outputUrl={workspace.montage?.output_url ?? null}
    onLocate={locateQualityFinding}
    renderInlineDetails={inlineTray ? (renderContent, summary) => (
      <InlineEditingDetails title="成片检查" actionLabel="成片检查" closeLabel="收起成片检查"
        summary={summary} {...editingDisclosure("quality")}>
        {renderContent}
      </InlineEditingDetails>
    ) : undefined}
    renderReview={activeView === "review" && task.stage === "review" && workspace.montage?.output_url ? measurement => {
      const videoSeconds = measurement?.taskId === task.id && measurement.versionId === task.current_timeline_version_id
        && measurement.outputUrl === workspace.montage?.output_url ? measurement.seconds : null;
      return <ReviewOutputView subtitleSummary={subtitleSummary} coverValid={coverValid} canEditSubtitle={Boolean(activeSubtitleTrack) || canAddFirstSubtitle(workspace)}
        durationDetail={durationDetails(videoSeconds)} reviewChecks={reviewChecks}
        busy={busy} onEditMontage={editShotAtPlayhead} onRecord={() => setRecordingOpen(true)} onEditSubtitles={() => openView("subtitle_cover")} onSave={() => void saveVideo()} />;
    } : undefined} />;
  const visualAdoptionResolving = !editRequestRecoveryReady || !editorMemberTaskScope;
  const visualAdoptionBlocked = Boolean(manualDraftEditBlock || editorDraft || clipDraftChanged
    || pendingClipTrim || editPreview || pendingMetadataSave
    || pendingTimelineRestore || busy !== null || recordingOpen || sharingOpen || segmentsOpen || comparing);
  const fixedAnimationPanel = showVisualTemplateLink ? (
    !visualTemplatePin || !hasSavedTimeline(workspace) || visualAdoptionResolving || visualAdoptionBlocked
      ? <div role="status">
          <p>{!visualTemplatePin ? "无法识别所选动画版本，请从视频模板重新选择。"
            : !hasSavedTimeline(workspace) ? "当前作品还没有可编辑的时间线，请先准备视频剪辑。"
            : visualAdoptionResolving ? "正在核对当前作品和编辑状态…"
            : "请先保存或结束当前编辑，再准备所选动画。"}</p>
          <button type="button" onClick={closeVisualTemplateLink}>关闭动画采用提示</button>
        </div>
      : <HomeCardDialog key={visualTemplateLinkKey} title="在此作品中添加动画" kind="config" onClose={closeVisualTemplateLink}>
          <p>当前作品：{task.name}</p>
          {visualAdoptionBusy ? <p role="status">正在处理本次修改，完成后可以关闭。</p> : null}
          <ResourceVisualAdoption taskId={task.id} templatePin={visualTemplatePin}
            playheadMs={taskAssistantProps.taskContext?.getPlayheadMs() ?? 0}
            onBusyChange={setVisualAdoptionBusy}
            onTaskUpdated={() => void refresh(true, next => next.task.id === task.id
              && currentTaskId.current === task.id && !currentEditorDraft.current, true).catch(() => {
                if (currentTaskId.current === task.id) setNotice("暂时无法读取更新后的作品版本。请返回作品重新查看。");
              })} />
        </HomeCardDialog>
  ) : null;
  const editConfirmationCard = editPreview ? <EditPreviewCard key={inRunDetails ? "run-details" : editPreview.proposal.id}
    preview={editPreview} busy={busy} compact command={previewCommand} kind={inRunDetails ? "inline" : "modal"} onCancel={invalidateEditPreview}
    onConfirm={() => void confirmEdit()}
    chosen={previewSteps?.proposalId === editPreview.proposal.id ? previewSteps.chosen : null}
    onChosen={chosen => setPreviewSteps({ proposalId: editPreview.proposal.id, chosen })}
    onSelectionPreview={indices => void reviseCompoundSelection(indices)} /> : null;
  return (
    <AppShell editingPane={hasTimeline && !isEditor ? activeView : undefined} closeBlockedReason={speechPending ? speechReminder : recordingOpen ? "录音窗口仍打开，请先保存或结束录音，再关闭作品页签。" : undefined} assistantContext={taskAssistantProps} inspectorOpenKey={resultInspectorRequest ? `edit-result:${resultInspectorRequest}` : undefined} inspectorConfirmation={inspectorConfirmation} inspectorConfirmationKey={localConfirmation ? editPreview?.proposal.id : undefined} conversation={conversation} creationTasks={shellTasks} inspector={inspector} quickInspector={quickInspector} quickInspectorKey={quickInspector ? `${clipDraftKey}:${dismissInspector}` : undefined} quickInspectorLabel={quickInspector ? `镜头 ${String(selectedClipIndex + 1).padStart(2, "0")} 快速编辑` : undefined} editorLayout={hasTimeline} toolbar={<div className={editorUi.toolbarTitle}><h1>{task.name}</h1><span aria-label="当前作品版本">{task.current_timeline_version_id ? `作品版本 #${task.timeline_sequence}` : "作品版本尚未建立"}</span></div>}
      toolbarActions={<><TaskSaveState busy={busy !== null} pending={Boolean(editPreview)} dirty={Boolean(editorDraft || splitDraftPending || quickInspector && clipDraftChanged)} saved={isEditor} /><TaskOutputActions shareOpen={sharingOpen} onShare={() => setSharingOpen(true)} onSave={isEditor ? () => { void saveVideoFromEditor(); } : undefined} busy={busy !== null} blockedReason={speechPending ? speechReminder : undefined} canSave={Boolean(task.output_ready && workspace.montage?.output_url)} /></>} inspectorTitle={isEditor ? selectedSubtitleCue ? "字幕详情" : selectedOverlay ? selectedEditContext?.label : selectedAudioTrack ? selectedAudioClip?.name ?? selectedAudioTrack.name : `镜头 ${String(selectedClipIndex + 1).padStart(2, "0")}` : activeView === "subtitle_cover" ? "当前选择" : "任务详情"} workspaceStatus={workspaceStatus}>
      {fixedAnimationPanel}
      {recordingOpen ? <HomeCardDialog title="电脑录音" onClose={() => setRecordingOpen(false)}>
        {confirmedScript ? <><p>录音提词：以下按页显示已确认文案，不是全文载入。</p><ConfirmedScriptView script={confirmedScript}/></> : null}
        {recordingsError ? <p role="alert">{recordingsError}</p> : null}
        <DesktopVoiceRecorder
          currentTake={recordings.find(take => workspace.montage?.audio_timeline?.tracks.some(track =>
            track.role === "narration" && track.clips.some(clip => clip.source_ref === take.source_ref)))}
          timelineSeconds={workspace.montage?.duration_seconds}
          onRecorded={submitRecordedVoice} onCancel={() => setRecordingOpen(false)} />
      </HomeCardDialog> : null}
      <HomeCardDialog kind="config" open={sharingOpen} title="任务与方案共享" onClose={() => setSharingOpen(false)}>{sharingControls}</HomeCardDialog>
      <Tabs value={activeView} onValueChange={(value, details) => {
        const view = value as WorkspaceView;
        if (details.reason === "none" && canOpenStage(view, workspace)) openEditingView(view);
      }} onChangeCapture={() => { navigationReadRevision.current += 1; }} data-editor-workspace="" data-active-view={activeView} className={[hasTimeline ? `${editorUi.workspace} ${styles.timelineWorkspace}` : styles.workspace, activeView === "subtitle_cover" ? styles.subtitleWorkspace : ""].filter(Boolean).join(" ")}>
        {workbenchPage?.active && !localConfirmation && !inRunDetails ? editConfirmationCard : null}
        <TaskViewNavigation editingActions={<>{isEditor ? (!hasTimeline ? timelineActions : undefined) : selectedReferenceAction}{localEditResultAction}</>}
          workspace={workspace} execution={execution} activeView={activeView} onOpen={openEditingView} onLocateStage={openCurrentStage} />
        <div role="status" className={visibleEditorSaveNotice ? editorUi.feedback : undefined}>{visibleEditorSaveNotice}</div>
        {candidateComparison?.taskId === task.id ? <CandidateComparisonView {...candidateComparison}
          active={comparing && workbenchPage?.active !== false} currentFormalId={task.current_timeline_version_id}
          onClose={() => setCandidateComparison(null)}
          onAdopted={async (result) => {
            if (currentTaskId.current !== result.task_id) return;
            await refresh(true, (next) => next.task.id === result.task_id && next.task.timeline_sequence >= result.result_sequence);
          }} /> : null}
        {workspace.montage ? <div className={styles.persistentStage} ref={persistentStage} hidden={comparing}><MediaVisibility visible={!comparing}><VideoEditingStage
          mode={isEditor ? editorMode : undefined} onModeChange={isEditor ? changeEditorMode : undefined}
          speechDraft={{cuts:speechCuts,change:next=>{ setEditorSaveNotice(null); setSpeechCuts(next); },blocked:otherDraft || !editorMemberTaskScope}}
          draftPending={pictureEditBlocked} narrationReference={workspace.narration?.audio_reference}
          replayStatus={replayStatus} onReplayInterruption={handlePlaybackInteraction} replayRequest={titleReplayRequest} replayPermissionRef={replayPermissionRef} titleReplay={visibleLocalEdit?.kind === "title" ? { ...visibleLocalEdit.replay, mediaReady: titlePublicationReady } : undefined} seekRequest={timelineFocus?.versionId === task.current_timeline_version_id ? timelineFocus : undefined} audioSelection={selectedAudioTrack ? { id: selectedAudioId!, seconds: selectedAudioClip ? selectedAudioClip.timeline_start_ms / 1000 : undefined } : undefined} selectedSubtitle={selectedEditContext?.kind === "cue" && activeSubtitleTrack ? { cueId: selectedEditContext.id, trackId: activeSubtitleTrack.id } : undefined} onSelectSubtitle={selectTimelineCue} onEditSubtitle={openSubtitleWorkspace} timelineActions={timelineActions} canvasOpen={isEditor && canvasOpenTask === task.id} onCanvasOpenChange={open => {
          if (open) { setHistoryTask(null); hideSourceCut(); }
          setCanvasOpenTask(open ? task.id : null);
        }}
          canvasMemberScope={editorMemberTaskScope} canvasSaveBlocked={!editRequestRecoveryReady || !editorMemberTaskScope || Boolean(pendingMetadataSave || pendingTimelineRestore)
            || (error?.code === "canvas_version_changed" && metadataError?.input.expected_timeline_version_id === task.current_timeline_version_id)}
          canvasSaveError={metadataError?.input.operation_type === "ChangeCanvas" ? error?.message : undefined}
          canvasPending={pendingMetadataSave?.input.operation_type === "ChangeCanvas"} onReadCanvas={() => void queryMetadataSave()}
          appliedCanvas={verifiedCanvas?.taskId === task.id ? verifiedCanvas : null}
          onApplyCanvas={isEditor ? saveMetadataEdit : undefined} selectedOverlayId={selectedOverlayId} onSelectOverlay={selectOverlay} onDraftChange={() => markReplayEditorInteraction()} busy={busy !== null} onPreview={input=>previewExactEdit(input)} audioTracks={workspace.montage.audio_timeline ? (solo,setSolo) => <AudioTimelineTracks soloIds={solo} onSolo={setSolo} sharedTimeScale onListenPosition={positionAudioListen} key={`${task.id}:${task.current_timeline_version_id}`} taskId={task.id} versionId={task.current_timeline_version_id} audioTimeline={workspace.montage!.audio_timeline!} durationSeconds={workspace.montage!.duration_seconds} selectedId={selectedAudioId} playhead={audioPlayhead} onSelect={selectAudio} onPreview={input=>void previewAudio(input)} busy={busy !== null} /> : undefined} taskId={task.id} versionId={task.current_timeline_version_id} narrationCacheKey={task.narration_cache_key}
          montage={isEditor && task.current_timeline_version_id && workspace.montage.picture_spans?.length && !hasReviewOutput ? { ...workspace.montage, output_url: null } : workspace.montage} planAspectRatio={workspace.plan.aspect_ratio} subtitleTracks={workspace.subtitle_tracks} selectedId={selectedClipId} onSelect={selectClip} onPosition={updatePlayhead} videoRef={montageVideoRef} initialTime={playheadRef.current ?? 0} renderAction={comparing ? null : replayProductionAction} /></MediaVisibility></div> : null}
        {sourceCutTarget && currentSourceCut ? <SourceClipCutPanel draftKey={currentSourceCut.key} id={sourceCutPanelId}
          open={sourceCutOpen} active={isEditor && !comparing && workbenchPage?.active !== false}
          onClose={closeSourceCut} onKeyDown={escapeSourceCut} target={sourceCutTarget} currentVersionId={task.current_timeline_version_id}
            onJob={(job) => {
              if (currentTaskId.current === sourceCutTarget.taskId) setSourceCutJobKey(`${job.job_id}:${job.status}`);
            }}
            onPublished={async (versionId, signal) => {
              const isCurrentTask = () => !signal.aborted && currentTaskId.current === sourceCutTarget.taskId;
              if (!isCurrentTask()) return null;
              if (currentWorkspace.current.task.current_timeline_version_id !== versionId) {
                await refresh(true, next => isCurrentTask() && next.task.id === sourceCutTarget.taskId
                  && next.task.current_timeline_version_id === versionId);
              }
              const published = currentWorkspace.current.task;
              return isCurrentTask() && published.current_timeline_version_id === versionId ? published.timeline_sequence : null;
            }} /> : null}
        <TimelineHistoryPanel key={historyScope} id={historyPanelId} open={historyOpen}
          active={!comparing && workbenchPage?.active !== false && (isEditor || activeView === "review")}
          taskId={task.id} currentVersionId={task.current_timeline_version_id} onClose={closeHistory} onKeyDown={escapeHistory}
          restoreBusy={busy !== null || timelineWriteBlocked} onRestore={(operationId, redo) => void undoTimeline(redo, operationId)} />
        {sourceRangeDraft && <section aria-label="手动源区间草稿">
          <strong>{sourceRangeDraft.input.target.operation === "insert" ? "插入" : "覆盖"}草稿 · {sourceRangeDraft.candidateName}</strong>
          <p>源入点 {sourceRangeDraft.input.range.start || "待填写"} 秒 · 源出点 {sourceRangeDraft.input.range.end || "待填写"} 秒 · 播放头 {sourceRangeDraft.input.target.seconds} 秒
            {sourceRangeDraft.input.target.operation === "overwrite" && ` · 覆盖结束 ${sourceRangeDraft.input.overwriteEnd || "待填写"} 秒`}</p>
          {rangeStorageError && <p role="alert">浏览器暂时无法保存本地草稿，请保持页面打开。</p>}
          {!sourceRangeDraft.held && <p>可继续与助手讨论。要让助手修改时间线，请先保留或完成这份草稿。</p>}
          {sourceRangeDraft.versionId !== task.current_timeline_version_id && <p>时间线版本已变化，原输入已保留。恢复后可核对当前素材与位置。</p>}
          {!sourceRangeDraft.held && sourceRangeDraft.versionId === task.current_timeline_version_id && inserting && selectedClipId === sourceRangeDraft.clipId
            ? <Button variant="outline" disabled={busy !== null} onClick={() => { saveSourceRangeDraft({ ...sourceRangeDraft, held: true }); setInserting(false); }}>保留草稿，允许助手修改</Button>
            : <Button variant="outline" disabled={busy !== null} onClick={() => void restoreSourceRange()}>恢复源区间草稿</Button>}
          <Button variant="ghost" disabled={busy !== null} onClick={() => { saveSourceRangeDraft(null); setInserting(false); changeEditorDraft(false); }}>放弃源区间草稿</Button>
        </section>}
        {clipSplitDraft && <section aria-label="手动分割点草稿">
          <strong>分割点草稿{splitDraftClip && workspace.montage ? ` · 镜头 ${workspace.montage.clips.indexOf(splitDraftClip) + 1}` : ""}</strong>
          <p>{clipSplitDraft.seconds ? `${clipSplitDraft.seconds} 秒` : "分割点待填写"}</p>
          {splitStorageError && <p role="alert">本机暂时无法保存分割点草稿，请保持页面打开。</p>}
          {splitDraftPending && <p>可继续与助手讨论。要让助手修改时间线，请先保留或完成这份草稿。</p>}
          {clipSplitDraft.versionId !== task.current_timeline_version_id && <p>时间线版本已变化，原分割点已保留。</p>}
          {!splitDraftClip && <p>镜头已不在当前版本，原分割点仍可查看。</p>}
          {splitDraftPending && <Button variant="outline" disabled={busy !== null}
            onClick={() => saveClipSplitDraft({ ...clipSplitDraft, held: true })}>保留分割点，允许助手修改</Button>}
          {(clipSplitDraft.held || clipSplitDraft.versionId !== task.current_timeline_version_id) && splitDraftClip
            && <Button variant="outline" disabled={busy !== null} onClick={restoreClipSplitDraft}>恢复分割点草稿</Button>}
          <Button variant="ghost" disabled={busy !== null} onClick={() => saveClipSplitDraft(null)}>放弃分割点草稿</Button>
        </section>}
        <EditorPaneMount docked={hasTimeline && !isEditor} hidden={auxiliaryHidden} homeClassName={styles.taskPaneHome} mountClassName={hasTimeline && !isEditor ? styles.taskPaneDock : styles.taskPaneHome}><EditingStatusTray paused={isEditor && (canvasOpenTask === task.id || historyOpen || sourceCutOpen)} onActivate={() => {
          setCanvasOpenTask(null);
          setHistoryTask(null);
          hideSourceCut();
        }} actionLabel={workspaceIssue || executionError ? "查看原因" : localConfirmation ? "查看修改" : execution?.job?.status === "running" || execution?.job?.status === "queued" ? "查看进度" : task.output_ready ? "检查成片" : "制作与检查"} revealReason={detailsRevealReason} compact={hasTimeline && isEditor} attention={Boolean(workspaceIssue || executionError || task.stage_status === "failed" || task.stage_status === "waiting_for_user" || localConfirmation || pendingMetadataSave || pendingTimelineRestore)} status={executionError?.readIssue && !taskFailure ? "制作信息待核对" : taskFailure || executionError ? "制作未完成" : workspaceIssue ? metadataErrorTitle ?? "修改未完成" : (pendingMetadataSave?.awaitingRefresh ? "已保存，作品尚未刷新" : pendingMetadataSave || pendingTimelineRestore ? "操作结果待核对" : execution?.job?.status === "running" ? "后台制作中" : execution?.job?.status === "queued" ? "制作已排队" : localConfirmation ? "修改方案待确认" : task.stage_status === "failed" ? task.stage_reason ?? "制作未完成" : creationTaskShortStatus(task.stage_status, task.stage))}>
        <MediaVisibility visible={!auxiliaryHidden}><TabsContent value={activeView} hidden={auxiliaryHidden} ref={setStageScrollNode}
          onWheelCapture={() => pendingStageScroll.current?.()}
          onPointerDownCapture={event => {
            if (event.pointerType === "touch" || event.target === event.currentTarget) pendingStageScroll.current?.();
          }}
          onKeyDownCapture={event => {
            if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) pendingStageScroll.current?.();
          }}
          onScroll={event => {
            const node = event.currentTarget;
            if (stageVisible && node.clientHeight && !pendingStageScroll.current) {
              stageViewState?.set(stageScrollKey, { top: node.scrollTop, left: node.scrollLeft });
            }
          }} className={hasTimeline ? [styles.auxiliaryBody, isEditor ? styles.editingAuxiliary : ""].filter(Boolean).join(" ") : styles.workspaceBody}>
        <header className={hasTimeline ? styles.stageRuntime : styles.stageHeading} data-timeline-version={task.timeline_sequence}>
          {!hasTimeline ? <div><h2>{productStages.find(stage => stage.id === activeView)?.title}</h2><span className={styles.stateBadge}>{activeView === task.stage ? creationTaskStatusPresentation(task.stage_status, task.stage).label : productStageState(activeView, workspace, workspace.subtitle_tracks.some(track => track.status === "valid") && workspace.cover_asset?.status === "valid").detail}</span></div> : null}
          <JobProgressPanel graphicEditor={<GraphicOverlayEditor onMediaPreview={input=>void previewExactEdit(input,true)} taskId={task.id} versionId={task.current_timeline_version_id} items={workspace.montage?.graphic_overlays ?? []}
            selectedId={null} duration={workspace.montage?.duration_seconds ?? 0} busy={busy !== null}
            onPreview={input => void previewExactEdit(input)} onDraftChange={() => changeEditorDraft(true)} />}
            selectedRefs={selectedCommandRefs} originalJob={visibleOriginalJob} detailsAnchor={jobDetailsAnchor}
            onCloseOriginalJob={() => setOriginalJob(null)}
            appliedGraphicRefs={(workspace.montage?.graphic_overlays ?? []).flatMap(item => item.kind === "image" ? [item.source_ref] : [])}
            restoreBusy={busy !== null} onRestoreMedia={(candidate, signal) => void restoreMediaPreview(candidate, signal)}
            restoredProposal={inRunDetails ? editConfirmationCard : null} onCloseRestoredProposal={invalidateEditPreview} inlineDetailsContainer={inlineTray ? jobDetailsContainer : undefined} recoveredMedia={recoveredMedia?.taskId === task.id
              && taskMediaJobMatchesContext(recoveredMedia.job, task.current_timeline_version_id, selectedCommandRefs)
              ? recoveredMedia : null} mediaJob={pendingMediaJob?.taskId === task.id ? pendingMediaJob.value : null} onCancelMedia={() => void cancelMediaPreview()} showLiveStatus={!execution?.job || !["queued", "running"].includes(execution.job.status)} key={task.id} task={task} taskId={task.id} pendingEditJobId={pendingLocalEdit?.taskId === task.id ? pendingLocalEdit.jobId : null} onEditSettled={localEditSettled} refreshToken={`${execution?.job?.id ?? "none"}:${execution?.job?.status ?? "none"}:${execution?.stages.length ?? 0}:${sourceCutJobKey}:${assistantJobReadKey ?? ""}`} />
        </header>
        {inlineTray && <div className={styles.flowContents} ref={setJobDetailsContainer} />}
        {!hasReviewOutput && (isEditor || activeView === "review") && duration?.status === "mismatch" ? (
          <p className={styles.durationWarning} role="status"><strong>时长说明：</strong>{durationDetails(null)}</p>
        ) : null}
        {notice ? <div className={isEditor ? editorUi.feedback : styles.notice} role="status">{!pendingMetadataSave ? <CheckCircle2 size={17} aria-hidden /> : null}{notice}</div> : null}
        {savedEditSource?.taskId === task.id && savedEditSource.versionId === task.current_timeline_version_id
          ? <EditSourcePages intent={savedEditSource.intent}/> : null}
        {pendingMetadataSave?.taskId === task.id ? <div role="status">
          {pendingMetadataSave.awaitingRefresh ? "修改已保存，作品尚未刷新。请稍后再查询，无需重复保存。" : "保存结果待核对。原输入已保留，不会重复提交。"}
          <Button variant="outline" disabled={busy !== null} onClick={() => void queryMetadataSave()}>查询原保存结果</Button></div> : null}
        {pendingTimelineRestore?.taskId===task.id ? <p role="status">撤销或重做请求等待核对。<Button variant="outline" disabled={busy!==null} onClick={()=>void queryTimelineRestore()}>查询原撤销重做结果</Button></p> : null}
        {error && !error.topicGeneration ? <TaskIssue stage={metadataSubject?.view ?? activeView} title={metadataErrorTitle} label={metadataErrorTitle} reason={error.message} impact={error.impact} repair={error.repairAction} code={error.code}>
          {metadataSubject && activeView !== metadataSubject.view && canOpenStage(metadataSubject.view, workspace) ? <Button variant="outline" type="button" onClick={() => {
            openEditingView(metadataSubject.view);
            if (metadataSubject.view === "subtitle_cover") setSubtitleFocusRequest(request => request + 1);
          }}>前往{stageLabels[metadataSubject.view]}</Button> : null}
          {metadataError ? <details className={styles.traceDetails}><summary>原请求{metadataError.status ? "回执" : "详情"}</summary>
            <p>修改前的作品版本 #{metadataError.input.expected_timeline_sequence}</p>
            {metadataError.effect ? <p>原操作结果：{metadataError.effect === "not_submitted" ? "未提交" : "未应用"}</p> : null}
          </details> : null}
          {error.code === "timeline_version_required" ? <button className={editorUi.button} disabled={!editRequestRecoveryReady || busy !== null || pendingMetadataSave !== null || pendingTimelineRestore !== null} onClick={() => { if (!editRequestRecoveryReady || editRequestOperation.current || pendingMetadataSaveRef.current || pendingTimelineRestoreRef.current) return; void run("clip", async () => { const clips = clipDrafts; const dirty = editorDraft; const saved = await initializeCreationTaskTimeline(task.id); if (currentTaskId.current === task.id && currentWorkspace.current.task.current_timeline_version_id === null) initializedDraft.current = { versionId: saved.version_id, clips, dirty }; }, "已为当前故事板建立初始版本，可继续预览裁剪。"); } } type="button">保留当前故事板并建立版本</button> : null}</TaskIssue> : null}
        {error?.clipPreviewPreparation && "base_version_id" in error.clipPreviewPreparation
          && error.clipPreviewPreparation.task_id === task.id
          && error.clipPreviewPreparation.base_version_id === task.current_timeline_version_id
          ? <ClipPreviewPreparationPanel key={JSON.stringify(error.clipPreviewPreparation)} shape={error.clipPreviewPreparation} /> : null}
        {executionError ? <TaskIssue stage={task.stage} reason={executionError.code === "device_budget_unavailable" ? "这台电脑尚未完成制作准备，请先检查运行情况。" : executionError.readIssue ?? executionError.message} impact={executionError.readIssue ? null : executionError.impact} repair={executionError.readIssue ? null : executionError.repairAction} code={executionError.code}>{executionError.code === "device_budget_unavailable" ? <Link href="/health">检查运行情况</Link> : null}{task.confirmed_script_id || workspace.plan.source_media ? <button className={styles.secondaryButton} disabled={busy !== null} onClick={() => void changeExecution(executionController.recheckRequirements)} type="button">{workspace.plan.source_media ? "重新核对原片制作要求" : "重新核对文案和制作要求"}</button> : null}</TaskIssue> : null}
        {topicFailure ? <TaskIssue stage="topic" label="选题失败" reason={topicFailure.message} impact={topicFailure.impact}
          repair={topicFailure.repairAction} code={topicFailure.code} showRecovery={activeView === "topic"}>
          {activeView === "topic" ? <p>确认选题后才能编写文案。</p>
            : <Button variant="outline" type="button" onClick={() => openEditingView("topic")}>前往选题恢复</Button>}
        </TaskIssue> : null}
        {taskFailure && !topicFailure ? <TaskIssue stage={task.stage} reason={task.stage_reason} impact={task.stage_impact} repair={task.stage_repair_action} showRecovery label={`${stageLabels[task.stage]}失败`}>
          {activeView !== task.stage ? <Button variant="outline" type="button" onClick={openCurrentStage}>前往{stageLabels[task.stage]}恢复</Button> : null}
        </TaskIssue> : null}
        {sourceRecovery && workspace.plan.source_media ? ("selections" in workspace.plan.source_media
          ? <AdoptedSourceClips key={task.id} clips={workspace.plan.source_media.selections} recovery={sourceRecovery} />
          : <SourceRevisionRecovery key={task.id} {...sourceRecovery} source={workspace.plan.source_media} />) : null}
        {activeView === "narration" && confirmedScript && workspace.plan.updated_at &&
          workspace.plan.selected_person && (workspace.plan.selected_voice || presenterSelection) &&
          (workspace.plan.presenter_share_target ?? 0) > 0 &&
          !workspace.montage && !task.current_timeline_version_id ? (
          <details className={styles.requirementDetails}>
            <summary>出镜段落 · {presenterSelectionCurrent ? "已指定单段" : presenterSelection ? "需重新选择" : "按露脸比例选段"}</summary>
            {presenterSelection && !presenterSelectionCurrent ? <p role="status">确认文案或声音版本已更新，请重新指定出镜段落。</p> : null}
            <ConfirmedScriptView script={confirmedScript} presenterSelection={{
              currentSectionId: presenterSelectionCurrent ? presenterSelection!.section_id : null,
              busy: busy !== null || ["queued", "running", "interrupted"].includes(execution?.job?.status ?? ""),
              onSelect: savePresenterSelection,
            }} />
            {presenterSelection ? <Button variant="outline" type="button"
              disabled={busy !== null || ["queued", "running", "interrupted"].includes(execution?.job?.status ?? "")}
              onClick={() => savePresenterSelection(null, confirmedScript.updated_at)}>恢复按露脸比例选段</Button> : null}
          </details>
        ) : null}
        {(task.confirmed_script_id || workspace.plan.source_media) && (executionPreview || execution?.job) && ["script", "narration", "montage"].includes(activeView) ? <CreationExecutionPanel storyboard={{ ...executionController.storyboard,
          canSubmit: executionController.storyboard.canSubmit && storyboardInput !== null }}
          template={workspace.plan} compositionDurationSeconds={workspace.montage?.duration_seconds}
          onRegenerateStoryboard={() => void changeStoryboard()} onReadStoryboard={() => void changeStoryboard(true)} visualDecision={executionController.visualDecision} visualBusy={executionController.visualBusy}
          visualError={executionController.visualError} visualReadRequired={executionController.visualReadRequired} onReadVisualDecision={executionController.readVisualDecision}
          onAdoptVisualDecision={executionController.adoptVisualDecision} onCloseVisualDecision={executionController.closeVisualDecision} taskStage={task.stage} taskReason={task.stage_reason} sourceMedia={workspace.plan.source_media} voice={workspace.plan.selected_voice} availableVoices={workspace.available_voices} compact inlineDetails={inlineTray ? { ...editingDisclosure("requirements"), detailsContainer: requirementsDetailsContainer } : undefined} preview={executionPreview} execution={execution} busy={busy !== null} onRefreshPreview={() => void changeExecution(executionController.recheckRequirements)} onStart={() => executionPreview && void changeExecution(() => startCreationExecution(task.id, executionPreview), true)} onResume={() => void changeExecution(() => resumeCreationExecution(task.id), true)} onCancel={() => { interruptTitleReplay("制作已请求停止，成片就绪后可手动回放。"); void changeExecution(() => cancelCreationExecution(task.id)); }} onOpenMontage={() => openView("montage")} /> : null}
        <NativeOperationsPanel key={`native-${task.id}`} taskId={task.id}
          adoptedRefs={(workspace.montage?.graphic_overlays ?? []).flatMap(overlay=>overlay.kind==='image'?[overlay.source_ref]:[])}
          canPrepare={busy===null && Boolean(task.current_timeline_version_id && workspace.montage && workspace.montage.duration_seconds>0)}
          onPreviewImage={artifact=>void previewExactEdit({operation_type:'EditGraphicOverlay',overlay_action:'add',graphic_overlay:{kind:'image',
            id:`native-${crypto.randomUUID()}`,source_ref:artifact.source_ref,name:'工作图片',start_seconds:0,
            end_seconds:Math.min(3,workspace.montage?.duration_seconds ?? 0),x:0.5,y:0.5,width:0.4,opacity:1}})}/>
        {task.confirmed_script_id && ["narration", "montage", "review"].includes(activeView) ? <><Button variant="ghost" aria-haspopup="dialog" aria-expanded={segmentsOpen} onClick={()=>setSegmentsOpen(true)}>分段产物与修改</Button><HomeCardDialog kind="detail" title="分段产物与修改" open={segmentsOpen} onClose={()=>setSegmentsOpen(false)}><SegmentProductionPanel key={task.id} taskId={task.id}
          onAdopted={()=>refresh(true,next=>currentTaskId.current===task.id && next.task.id===task.id)}/></HomeCardDialog></> : null}
        {activeView === "review" ? <div className={styles.reviewTabs} role="tablist" aria-label="成片工作区">
          {([ ["prepare", "制作准备"], ["result", "成片检查"] ] as const).map(([pane, label]) => <button key={pane} id={`review-${pane}-${task.id}`} role="tab" disabled={pane === "result" && !hasReviewOutput} aria-selected={reviewPane === pane} aria-controls={`review-panel-${pane}-${task.id}`} tabIndex={reviewPane === pane ? 0 : -1} onKeyDown={reviewTabKey} onClick={() => selectReviewPane(pane)} type="button">{label}</button>)}
        </div> : null}
        <div className={activeView === "review" ? styles.reviewPane : styles.flowContents} role={activeView === "review" ? "tabpanel" : undefined} id={`review-panel-prepare-${task.id}`} aria-labelledby={activeView === "review" ? `review-prepare-${task.id}` : undefined} hidden={activeView === "review" && reviewPane !== "prepare"}>
        {activeView === "review" && hasSavedTimeline(workspace) && !hasReviewOutput ? <Button variant="outline" type="button" {...historyControl}>查看历史版本</Button> : null}
        {(task.confirmed_script_id || workspace.plan.source_media) && (executionPreview || execution?.job) && activeView === "review" ? <CreationExecutionPanel storyboard={{ ...executionController.storyboard,
          canSubmit: executionController.storyboard.canSubmit && storyboardInput !== null }}
          template={workspace.plan} compositionDurationSeconds={workspace.montage?.duration_seconds}
          onRegenerateStoryboard={() => void changeStoryboard()} onReadStoryboard={() => void changeStoryboard(true)} visualDecision={executionController.visualDecision} visualBusy={executionController.visualBusy}
          visualError={executionController.visualError} visualReadRequired={executionController.visualReadRequired} onReadVisualDecision={executionController.readVisualDecision}
          onAdoptVisualDecision={executionController.adoptVisualDecision} onCloseVisualDecision={executionController.closeVisualDecision} taskStage={task.stage} taskReason={task.stage_reason} sourceMedia={workspace.plan.source_media} voice={workspace.plan.selected_voice} availableVoices={workspace.available_voices} compact={activeView !== "review"} preview={executionPreview} execution={execution} busy={busy !== null} onRefreshPreview={() => void changeExecution(executionController.recheckRequirements)} onStart={() => executionPreview && void changeExecution(() => startCreationExecution(task.id, executionPreview), true)} onResume={() => void changeExecution(() => resumeCreationExecution(task.id), true)} onCancel={() => { interruptTitleReplay("制作已请求停止，成片就绪后可手动回放。"); void changeExecution(() => cancelCreationExecution(task.id)); }} onOpenMontage={() => openView("montage")} /> : null}{activeView === "review" && !executionPreview && !execution?.job ? <p className={styles.notice}>还没有制作安排。可以先查看文案、配音与剪辑。</p> : null}
        </div>

        {activeView === "topic" && task.stage === "topic" ? <TopicSelection topics={topics} selectedTopicId={selectedTopicId} topicTitleDraft={topicTitleDraft} knowledgeCount={workspace.plan.knowledge_references.length} sourceCount={workspace.plan.source_references.length} busy={busy} stageStatus={task.stage_status}
          onSelect={(id, title) => { setSelectedTopicId(id); setTopicTitleDraft(title); }} onTitleChange={setTopicTitleDraft}
          onGenerate={() => void run("topics", () => generateCreationTaskTopics(task.id), "选题已生成，等待选择。")}
          onUseProvided={title => void run("topic-confirm", () => confirmProvidedCreationTaskTopic(task.id, {
            title, expected_task_updated_at: task.updated_at,
          }), "已有选题已确认，可以编写文案。")}
          onRefresh={() => void refresh(true).catch(cause => setError(errorDetails(cause)))}
          onConfirm={() => { if (selectedTopicId) void run("topic-confirm", async () => {
            const saved = await confirmCreationTaskTopic(task.id, selectedTopicId, { title: topicTitleDraft.trim() });
            const confirmed = saved.candidates.find(candidate => candidate.id === saved.selected_topic_id);
            setNotice(confirmed ? `选题「${confirmed.title}」已确认，下一步生成文案。` : "选题已确认，下一步生成文案。");
          }); }} /> : null}
        {activeView === "topic" && task.stage !== "topic" ? <ConfirmedTopicView topic={workspace.selected_topic} evidence={workspace.topic_evidence} /> : null}

        {activeView === "script" && scriptGeneration.input ? <section className={styles.workSection}><ScriptGenerationStatus key={scriptGeneration.input.requestId}
          requestId={scriptGeneration.input.requestId} receipt={scriptGeneration.receipt} working={scriptGeneration.working}
          stopping={scriptGeneration.stopping} error={scriptGeneration.error} onRead={() => void scriptGeneration.query()} onStop={() => void scriptGeneration.stop()}/></section> : null}
        {activeView === "script" && !scriptGeneration.input && scriptGeneration.error ? <p role="alert">{scriptGeneration.error}</p> : null}
        {activeView === "script" && task.stage === "script" && !latestScript ? manualScriptOpen ? <ScriptWindowStart taskId={task.id} onSaved={async () => { await refresh(true); setManualScriptOpen(false); }}/> : <>
          <PlanReplyDraftAction busy={busy !== null} task={task} onComplete={async () => { await refresh(true); setNotice("已保存对话回复为待确认文案草稿；请补充当前资料引用和画面建议。"); }} />
          <section className={styles.workSection}><div className={styles.emptyAction}><FileText size={28} /><h2>生成文案</h2><p>使用已确认选题与固定资料。</p><button className="modern-primary-button" disabled={busy !== null || scriptGeneration.blocked} onClick={() => void scriptGeneration.generate()} type="button">{scriptGeneration.working ? <LoaderCircle className="is-spinning" size={16} /> : <FileText size={16} />}生成文案</button></div></section>
          <Button variant="outline" disabled={busy !== null} onClick={() => setManualScriptOpen(true)}>手动编写文案</Button>
        </> : null}
        {retainedCheckKey && retainedCheck?.key !== retainedCheckKey ? <p role="status">正在核对原稿与新资料…</p> : null}
        {retainedCheckKey && retainedCheck?.key === retainedCheckKey && retainedCheck.error ? <p role="alert">{retainedCheck.error}</p> : null}
        {retainedScript ? manualScriptOpen
          ? <ScriptWindowStart taskId={task.id} retainedScript={retainedScript}
              onSaved={async () => { await refresh(true); setManualScriptOpen(false); }} />
          : <section className={styles.workSection}>
              <h2>资料已更新</h2>
              <p>原稿《{retainedScript.title}》及其核查记录已保存。使用本次资料可另存新稿。</p>
              <Button type="button" variant="outline" disabled={busy !== null}
                onClick={() => setManualScriptOpen(true)}>基于新资料另存文案</Button>
              <details className={styles.requirementDetails}><summary>查看原稿</summary>
                <ConfirmedScriptView script={retainedScript} />
              </details>
            </section> : null}
        {activeView === "script" && (task.stage === "script" || task.can_revise_script) && latestScript &&
          !retainedScript && (!retainedCheckKey || retainedCheck?.key === retainedCheckKey && !retainedCheck.error) ? <ScriptEditor taskId={task.id} auditionVoice={scriptAudition} busy={busy !== null} key={windowScript ? `${task.id}:${latestScript.id}` : `${task.id}:${latestScript.id}:${latestScript.updated_at}`} onWindowSaved={async () => { await refresh(true); }} onConfirm={(draft) => run("script-confirm", () => confirmCreationTaskScript(task.id, draft.id, { title: draft.title, sections: draft.sections, expected_updated_at: draft.updated_at, edit_mode: "replace_all" }), "文案已确认，可以生成配音。") } repairing={task.stage_status === "failed" && latestScript.selection_status === "confirmed"} script={latestScript} /> : null}
        {activeView === "script" && task.stage !== "script" && !task.can_revise_script && latestScript ? <ReadonlyScriptsView key={scriptResultFocus?.request} initialScriptId={scriptResultFocus?.id} scripts={workspace.scripts} confirmedScriptId={task.confirmed_script_id} /> : null}

        {activeView === "script" && latestScript?.selection_status === "confirmed" ? <details className={styles.runDetails}><summary>保存到文案库</summary><ScriptLibrarySave key={latestScript.id} script={latestScript} onReloadSource={async () => { await refresh(true); }} /></details> : null}

        {pendingVoiceSelection ? <p role="status">声音采用请求等待核对。<Button variant="outline" type="button" disabled={busy !== null} onClick={() => void handleNarrationVoice("query")}>查询声音采用结果</Button>{voiceSelectionNotFound === pendingVoiceSelection.request_id ? <Button variant="outline" type="button" disabled={busy !== null} onClick={() => void handleNarrationVoice("replay")}>继续原声音采用请求</Button> : null}</p> : null}
        {activeView === "narration" && task.stage === "narration" && !workspace.narration && scriptAudition && latestScript?.id === task.confirmed_script_id && latestScript?.selection_status === "confirmed" ?
          <NarrationAuditionPicker key={JSON.stringify([task.id, latestScript.id, latestScript.updated_at, scriptAudition])}
            script={latestScript} disabled={busy !== null || task.stage_status === "running"} /> : null}
        {activeView === "narration" && task.stage === "narration" && !workspace.narration ? (
          <NarrationPreparation taskId={task.id} canReviseScript={Boolean(task.can_revise_script)} scriptConfirmed={latestScript?.selection_status === "confirmed"} scriptSectionCount={workspace.scripts.find(script => script.id === task.confirmed_script_id)?.sections_total_count ?? 0} boundVoice={boundVoice} deliveryLanguage={workspace.plan.language} voices={workspace.available_voices} selectedVoice={selectedVoice} voiceSelectionBlockedReason={voiceSelectionBlockedReason} recordings={recordings} recordingsError={recordingsError} busy={busy ?? (pendingVoiceSelection ? "voice-select" : null)}
            onRecord={() => setRecordingOpen(true)} onReviseScript={() => openView("script")} onAdoptRecording={recording => void adoptRecordedVoice(recording)} onVoiceChange={setSelectedVoiceKey}
            onUseVoice={() => void handleNarrationVoice()} />
        ) : null}
        {activeView === "narration" && task.stage === "narration" && task.confirmed_script_id && !workspace.narration ?
          <NarrationDurationReviewPanel key={`${task.id}:${task.confirmed_script_id}`} taskId={task.id} onSaved={() => {
            if (currentTaskId.current !== task.id) return;
            void refresh(true).catch(cause => {
              if (currentTaskId.current === task.id) setError(errorDetails(cause));
            });
          }} /> : null}
        {activeView === "narration" && boundVoice && (task.stage !== "narration" || workspace.narration) ?
          <p role="status">{voiceSelectionBlockedReason ?? "当前作品已有配音结果。已采用的声音随结果保留。"}</p> : null}
        {activeView === "narration" && workspace.narration ? <NarrationResultView busy={busy !== null} onGeneratePersonRender={generatePersonRender} onSelect={selectNarrationSegment} selectedSegmentId={selectedNarrationSegmentId} narration={workspace.narration} personRenders={workspace.person_renders} hasPerson={Boolean(workspace.plan.selected_person)} taskId={task.id} /> : null}

        {activeView === "montage" && task.stage === "montage" && !workspace.montage ? <section className={styles.workSection}><div className={styles.emptyAction}><Clapperboard size={30} /><h2>准备视频剪辑</h2><p>在上方核对文案与要求后继续制作。</p></div></section> : null}

        {activeView === "subtitle_cover" && activeSubtitleTrack && workspace.montage ? <SubtitleWorkspace focusRequest={subtitleFocusRequest} onSeekPreview={positionAudioListen} activeTrack={activeSubtitleTrack} busy={busy !== null || Boolean(pendingMetadataSave || pendingTimelineRestore)} onDraftChange={markReplayEditorInteraction} onPreviewExact={(input) => void previewExactEdit(input)} onSelectCover={selectCover} onSelectCue={selectCue} onSelectTrack={selectSubtitleTrack} onSaveCover={() => void saveCover()} onSaveSubtitle={(mode) => void saveSubtitle(mode)} onUndo={() => void undoTimeline()} onRedo={() => void undoTimeline(true)} selectedCover={selectedCover} selectedCueId={selectedCueId} taskId={task.id} versionId={task.current_timeline_version_id} canUndo={task.can_undo} canRedo={task.can_redo} cover={workspace.cover_asset} montage={workspace.montage} planAspectRatio={workspace.plan.aspect_ratio} subtitleTracks={workspace.subtitle_tracks} translationCapability={workspace.subtitle_translation_capability} frameCapability={workspace.cover_frame_capability} /> : null}

        {activeView === "subtitle_cover" && canAddFirstSubtitle(workspace) && workspace.montage && task.current_timeline_version_id ?
          <FirstSubtitleCueEditor key={task.current_timeline_version_id} versionId={task.current_timeline_version_id}
            duration={workspace.montage.duration_seconds} language={workspace.plan.language === "en-US" ? "en-US" : "zh-CN"}
            busy={busy !== null || Boolean(pendingMetadataSave) || Boolean(pendingTimelineRestore)}
            canRedo={Boolean(task.can_redo)} onRedo={() => void undoTimeline(true)}
            onSave={input => void previewExactEdit(input)} /> : null}

        <div className={activeView === "review" ? styles.reviewPane : styles.flowContents} role={activeView === "review" ? "tabpanel" : undefined} id={`review-panel-result-${task.id}`} aria-labelledby={activeView === "review" ? `review-result-${task.id}` : undefined} hidden={activeView === "review" && reviewPane !== "result"}>
        {(activeView === "review" || activeView === "montage") && workspace.montage
          ? renderQualityCheck() : null}
        {(activeView === "review" || activeView === "montage") && workspace.montage?.status === "rendered" && task.current_timeline_version_id ? <SaveVideoTemplateForm key={task.current_timeline_version_id} taskId={task.id} onEditingChange={setSavingTemplate} /> : null}
        </div>
        {/* Long requirements follow the check entry in both reading and keyboard order. */}
        {inlineTray && <div className={styles.flowContents} ref={setRequirementsDetailsContainer} />}
        {activeView === "prepare" ? <PrepareMaterialsView matches={workspace.plan.material_matches}
          approvedAssetCount={workspace.plan.approved_asset_count} approvedClipCount={workspace.plan.approved_clip_count}
          selectedAssetIds={workspace.plan.selected_material_asset_ids}>
          {!workspace.plan.source_media && workspace.plan.updated_at && workspace.plan.selected_material_asset_ids &&
            <MaterialScopePicker key={task.id} taskId={task.id} planUpdatedAt={workspace.plan.updated_at}
              selectedAssetIds={workspace.plan.selected_material_asset_ids}
              selectionMode={workspace.plan.material_selection_mode}
              sourceStarts={workspace.plan.material_source_start_seconds}
              disabled={busy !== null || task.stage_status === "running" || Boolean(task.montage_plan_id || task.current_timeline_version_id)}
              onSaved={receipt => {
                const current = currentWorkspace.current;
                if (receipt.task_id !== current.task.id) return;
                if (current.plan.updated_at === workspace.plan.updated_at) {
                  acceptWorkspace({ ...current, plan: { ...current.plan, updated_at: receipt.plan_updated_at,
                    selected_material_asset_ids: receipt.selected_material_asset_ids,
                    material_selection_mode: receipt.selection_mode ?? current.plan.material_selection_mode,
                    material_source_start_seconds: receipt.source_start_seconds_by_asset ?? current.plan.material_source_start_seconds } }, workspaceReceiptRevision.current);
                }
                void refresh(true).catch(cause => {
                  if (currentTaskId.current === receipt.task_id) setError(errorDetails(cause));
                });
              }} />}
        </PrepareMaterialsView> : null}
        {activeView === "person" ? <PersonStageView busy={busy !== null} onGenerate={generatePersonRender} onOpenNarration={() => openView("narration")} onSelect={selectNarrationSegment} selectedSegmentId={selectedNarrationSegmentId} narration={workspace.narration} renders={workspace.person_renders} selectedPerson={workspace.plan.selected_person} lipsyncQuality={workspace.plan.lipsync_quality} presenterShareTarget={workspace.plan.presenter_share_target ?? workspace.montage?.presenter_share_target ?? null} presenterShareActual={workspace.montage?.presenter_share_actual} capability={workspace.person_render_capability} portraitAvailable={workspace.portrait_available} /> : null}
        {activeView === "publish" ? <PublishStageView ready={Boolean(workspace.montage?.output_url)} onOpenReview={() => openView("review")} /> : null}
        </TabsContent></MediaVisibility></EditingStatusTray></EditorPaneMount>
      </Tabs>
    </AppShell>
  );
}

export { PreviewVideo } from "./creation-task/EditPreviewCard";
export { PlanReplyDraftAction } from "./creation-task/ScriptStage";
export { FinalVideoQualityCheck } from "./creation-task/FinalVideoQualityCheck";
