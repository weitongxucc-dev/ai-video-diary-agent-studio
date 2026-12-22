import type { AssistantConversation, AssistantConversationTurn, CreationExecutionStatus, CreationTask, CreationTaskAssistantTurnResponse,
  CreationTaskEditConfirmResponse, CreationTaskEditOperation, CreationTaskTimelineVersionDetail, CreationTaskWorkspace } from "@/lib/types";
import type { AudioEditInput, AudioTimeline } from "@/lib/types/timeline";
import { assistantConversationGoal, assistantTaskTurnResult, assistantTurnGoalRefreshState, assistantTurnHasUnknownRequest,
  assistantTurnScriptWindowRequest } from "../useAssistantConversation";

export type TimelineEditTarget =
  | { kind: "shot"; id: string }
  | { kind: "subtitle"; id: string; trackId?: string }
  | { kind: "title"; id: string; replay: { startSeconds: number; endSeconds: number } };

export type TitleReplayIntent = "after-title-edit" | "last-title-edit";

export function titleReplayIntent(message: string): TitleReplayIntent | undefined {
  const text = message.trim().replace(/[。！!]+$/, "");
  if (text === "回放刚才修改的片段") return "last-title-edit";
  // Match the existing title timing command and the explicit replay suffix as
  // a whole. Quotes, questions, and playback restrictions are separate inputs.
  const title = /^(?:把)?(?:当前|这个|选中的)?标题\s*(?:[1-9]\d*|[“「][^”」]+[”」])?(?:的?入场(?:时间)?)?\s*/;
  const timing = /^(?:(?:提前|推迟)\s*(?:半|\d+(?:\.\d+)?)\s*(?:秒|帧)|(?:改到|移到|设为)\s*第\s*\d+\s*帧)[，,]\s*改完后回放$/;
  const prefix = title.exec(text);
  if (prefix && timing.test(text.slice(prefix[0].length))) return "after-title-edit";
}

export function persistedTitleReplayInput(conversation: AssistantConversation | null, task: CreationTask, conversationId: string,
  message: string, result: CreationTaskAssistantTurnResponse, intent: TitleReplayIntent) {
  if (conversation?.id !== conversationId || conversation.workspace_id !== task.workspace_id
    || conversation.scope_kind !== "task" || conversation.scope_id !== task.id) return;
  const index = conversation.turns.findIndex(turn => turn.id === result.turn_id);
  const turn = conversation.turns[index];
  if (!turn || turn.status !== "completed" || turn.user_message !== message) return;
  const successors = conversation.turns.slice(index + 1);
  // A saved edit can start its own background continuation before the client reads the receipt.
  if (successors.some(next => intent !== "after-title-edit" || next.user_message !== ""
    || next.status === "stopped" || next.status === "failed"
    || !next.events.some(event => event.type === "goal_continuation_started"
      && event.original_turn_id === turn.id))) return;
  if ([turn, ...successors].some(item => item.events.some(event => event.type === "assistant_input"
    && ["consumed", "completed", "interrupted"].includes(event.status)))) return;
  const persisted = assistantTaskTurnResult(turn)?.response;
  if (persisted?.turn_id !== turn.id) return;
  const origin = { turnId: turn.id, conversationId };
  if (intent === "last-title-edit") {
    if (persisted.provider === "local" && persisted.model === "本地回放") return origin;
    return;
  }
  const saved = assistantSavedEdit(task.id, persisted);
  const input = persisted.edit_request?.submitted_input;
  if (saved?.operation.operation_type === "EditGraphicOverlay"
    && saved.operation.id === assistantSavedEdit(task.id, result)?.operation.id
    && input?.assistant_turn_id === turn.id && input.expected_timeline_version_id === task.current_timeline_version_id) {
    return { ...origin, saved };
  }
}

export type TitleReplayInput = NonNullable<ReturnType<typeof persistedTitleReplayInput>>;

type ResultLocation =
  | { stage: "script"; scriptId: string; updatedAt?: string | null }
  | { stage: "narration"; versionId: string; sectionId?: string; segmentId?: string }
  | { stage: "montage"; versionId: string; workspaceId?: string; target?: TimelineEditTarget };

export function timelineEditTarget(operation: CreationTaskEditOperation): TimelineEditTarget | undefined {
  const payload = operation.payload;
  if (operation.operation_type === "UpdateSubtitleCue" && payload && "cue_id" in payload && typeof payload.cue_id === "string") {
    return { kind: "subtitle", id: payload.cue_id, trackId: "track_id" in payload ? payload.track_id : undefined };
  }
  if ((operation.operation_type === "ChangeCrop" || operation.operation_type === "TrimClip"
    || operation.operation_type === "ReplaceClip" || operation.operation_type === "SetClipLock")
    && payload && "clip_id" in payload && typeof payload.clip_id === "string") {
    return { kind: "shot", id: payload.clip_id };
  }
}

export function timelineEditTargetLabel(target: TimelineEditTarget) {
  if (target.kind === "title") return "定位修改的标题";
  return target.kind === "shot" ? "定位修改的镜头" : "定位修改的字幕";
}

export function savedTitleEditTarget(base: CreationTaskWorkspace, result: CreationTaskEditConfirmResponse): TimelineEditTarget | undefined {
  const { operation, montage } = result;
  if (operation.operation_type !== "EditGraphicOverlay" || !montage
    || operation.task_id !== base.task.id || operation.workspace_id !== base.task.workspace_id
    || operation.status !== "applied" || !operation.result_version_id
    || operation.base_version_id !== base.task.current_timeline_version_id) return;
  const moved = montage.graphic_overlays?.flatMap(overlay => {
    if (overlay.kind !== "text" && overlay.kind !== "template") return [];
    const previous = base.montage?.graphic_overlays?.find(item => item.id === overlay.id && item.kind === overlay.kind);
    if (!previous || previous.start_seconds === overlay.start_seconds) return [];
    const first = Math.min(previous.start_seconds, overlay.start_seconds);
    const last = Math.max(previous.start_seconds, overlay.start_seconds);
    return [{ kind: "title" as const, id: overlay.id,
      replay: { startSeconds: Math.max(0, first - 1), endSeconds: Math.min(montage.duration_seconds, last + 1) } }];
  }) ?? [];
  if (moved.length === 1) return moved[0];
}

export function assistantSavedEdit(taskId: string, result: CreationTaskAssistantTurnResponse) {
  const receipt = result.edit_request;
  if (receipt?.task_id !== taskId || receipt.phase !== "apply" || receipt.status !== "recorded") return;
  const saved = receipt.result as CreationTaskEditConfirmResponse | undefined;
  const operation = saved?.operation;
  if (saved && operation?.task_id === taskId && operation.status === "applied" && operation.result_version_id) {
    return { ...saved, operation: { ...operation, result_version_id: operation.result_version_id } };
  }
}

const exactEditRequiredParameters: Readonly<Record<string, readonly string[]>> = {
  ChangeCanvas: ["aspect_ratio"],
  ConfigureSubtitleTrack: ["subtitle_display"],
  SetClipLock: ["clip_id", "locked"],
  ConfirmClip: ["clip_id"],
  ChangeCrop: ["clip_id", "fit_mode"],
  ReorderClip: ["clip_id", "position"],
};

function matchesSavedAudioTrackEdit(proposed: unknown, payload: object, baseVersionId: string | null) {
  if (!proposed || typeof proposed !== "object" || !baseVersionId) return false;
  const {action, target_id: targetId, values} = proposed as Partial<AudioEditInput>;
  const saved = payload as {base_version_id?: string; edit?: Partial<AudioEditInput>; audio_timeline?: Partial<AudioTimeline>};
  const {edit, audio_timeline: timeline} = saved;
  if (action !== "track" || typeof targetId !== "string" || !targetId || !values || typeof values !== "object"
    || saved.base_version_id !== baseVersionId || edit?.action !== action || edit.target_id !== targetId
    || (edit.base_version_id !== undefined && edit.base_version_id !== baseVersionId)
    || !edit.values || typeof edit.values !== "object" || !Array.isArray(timeline?.tracks)) return false;

  const parameters = Object.entries(values);
  if (parameters.length !== 1 || Object.keys(edit.values).length !== 1) return false;
  const [[field, value]] = parameters;
  if (field !== "gain_db" && field !== "muted" && field !== "locked") return false;
  if (field === "gain_db" ? typeof value !== "number" || !Number.isFinite(value) : typeof value !== "boolean") return false;
  const matchingTracks = timeline.tracks.filter(track => track?.id === targetId);
  return edit.values[field] === value && matchingTracks.length === 1 && matchingTracks[0][field] === value;
}

export function completedLocalEditReplyMatchesReceipt(turn: AssistantConversationTurn, taskId: string) {
  const proof = turn.result?.completed_local_edit;
  const response = assistantTaskTurnResult(turn)?.response;
  if (!response || turn.status !== "completed" || !proof || typeof proof !== "object"
    || !("scope" in proof)) return false;
  const op = assistantSavedEdit(taskId, response)?.operation;
  const payload = op?.payload;
  if (!op || !payload || !("task_id" in proof) || proof.task_id !== taskId
    || !("request_id" in proof) || proof.request_id !== response.edit_request?.request_id
    || !("operation_id" in proof) || proof.operation_id !== op.id
    || !("base_version_id" in proof) || proof.base_version_id !== op.base_version_id
    || !("result_version_id" in proof) || proof.result_version_id !== op.result_version_id
    || !("summary" in proof) || proof.summary !== turn.assistant_text || !turn.assistant_text.trim()) return false;

  if (proof.scope === "exact_edit") {
    if (response.provider !== "local" || !("action" in proof) || !proof.action || typeof proof.action !== "object"
      || !("operation_type" in proof.action)) return false;
    const { operation_type: operationType, ...parameters } = proof.action;
    if (typeof operationType !== "string" || operationType !== op.operation_type) return false;
    if (operationType === "EditAudioTimeline") {
      return Object.keys(parameters).length === 1 && "audio_edit" in parameters
        && matchesSavedAudioTrackEdit(parameters.audio_edit, payload, op.base_version_id);
    }
    if (!Object.prototype.hasOwnProperty.call(exactEditRequiredParameters, operationType)) return false;
    const savedParameters = new Map<string, unknown>(Object.entries(payload));
    return exactEditRequiredParameters[operationType].every(key => Object.prototype.hasOwnProperty.call(parameters, key))
      && Object.entries(parameters).every(([key, value]) => (typeof value === "string" || typeof value === "boolean" || typeof value === "number")
        && savedParameters.get(key) === value);
  }
  if (proof.scope === "subtitle_position") {
    return response.provider === "local" && op.operation_type === "ConfigureSubtitleTrack"
      && "position" in proof && (proof.position === "top" || proof.position === "middle" || proof.position === "bottom")
      && "style" in payload && payload.style?.position === proof.position;
  }
  if (proof.scope === "subtitle_style") {
    if (response.provider !== "local" || op.operation_type !== "ConfigureSubtitleTrack"
      || !("style" in proof) || !proof.style || typeof proof.style !== "object"
      || !("style" in payload) || !payload.style || typeof payload.style !== "object") return false;
    const requested = Object.entries(proof.style);
    const saved = Object.entries(payload.style);
    if (requested.length !== 1 || saved.length !== 1) return false;
    const [[field, value]] = requested;
    const [[savedField, savedValue]] = saved;
    if (field !== savedField || value !== savedValue) return false;
    if (field === "font_size" || field === "stroke_width" || field === "background_opacity") return typeof value === "number";
    return (field === "primary_color" || field === "stroke_color" || field === "background_color" || field === "emphasis_color")
      && typeof value === "string";
  }
  return proof.scope === "single_subtitle_text_edit" && op.operation_type === "UpdateSubtitleCue"
    && "cue_id" in payload && "text" in payload
    && "target_id" in proof && proof.target_id === payload.cue_id
    && "text_after" in proof && proof.text_after === payload.text;
}

type RenderVersion = { timeline_version_id: string; timeline_sequence: number };
// The existing execution endpoint supplies this only for a verified publication.
type RenderExecution = CreationExecutionStatus & {
  output_version?: { job_id: string; base_version: RenderVersion; result_version: RenderVersion };
};

export function titlePublicationCandidate(task: CreationTask, execution: RenderExecution | null, editVersionId: string) {
  const output = execution?.output_version;
  if (execution?.task_id === task.id && execution.video_ready && execution.job?.status === "succeeded"
    && output?.job_id === execution.job.id && output.base_version.timeline_version_id === editVersionId
    && output.result_version.timeline_version_id === task.current_timeline_version_id
    && output.result_version.timeline_sequence === task.timeline_sequence
    && output.base_version.timeline_sequence < output.result_version.timeline_sequence) {
    return output.result_version;
  }
}

export function matchesTitlePublication(detail: CreationTaskTimelineVersionDetail, taskId: string, editVersionId: string, candidate: RenderVersion) {
  return detail.task_id === taskId && detail.version.id === candidate.timeline_version_id
    && detail.version.sequence === candidate.timeline_sequence && detail.version.is_current
    && detail.version.parent_version_id === editVersionId && detail.version.operation_id === null
    && detail.artifacts.some(artifact => artifact.kind === "video" && artifact.status === "available" && artifact.url);
}

export type OriginalProductionJob = {
  conversationId: string;
  taskId: string;
  workspaceId: string;
  turnId: string;
  jobId: string;
  versionId: string | null;
  outputNotChecked: boolean;
};

function executionJobForTurn(conversation: AssistantConversation, turn: AssistantConversationTurn,
  execution: unknown, inputId?: string | null): OriginalProductionJob | null {
  if (!execution || typeof execution !== "object" || !("task_id" in execution)
    || execution.task_id !== conversation.scope_id || !("job" in execution)) return null;
  const job = execution.job;
  if (!job || typeof job !== "object" || !("kind" in job) || job.kind !== "creation_task_execution"
    || !("id" in job) || typeof job.id !== "string" || !job.id) return null;
  // A status read may mention a different job. Only a host proof binds the job to this turn.
  const proofs = turn.result?.goal_business_actions;
  if (!Array.isArray(proofs) || !proofs.some(proof => proof?.kind === "execution_status"
    && proof.id === job.id && (inputId === undefined || (proof.input_id ?? null) === inputId))) return null;
  return { conversationId: conversation.id, taskId: conversation.scope_id, workspaceId: conversation.workspace_id,
    turnId: turn.id, jobId: job.id, versionId: null, outputNotChecked: false };
}

export function originalProductionJob(conversation: AssistantConversation, turnId: string): OriginalProductionJob | null {
  const { id: conversationId, scope_id: taskId, workspace_id: workspaceId } = conversation;
  const turn = conversation.turns.find(item => item.id === turnId);
  if (conversation.scope_kind !== "task" || !turn || turn.status === "running") return null;
  const goal = assistantTurnGoalRefreshState(turn);
  const sameGoal = goal && goal.task_id === taskId && goal.workspace_id === workspaceId && goal.conversation_id === conversationId;
  const production = sameGoal ? goal.production_result : undefined;
  const published = production ? {
    jobId: production.job_id,
    versionId: production.timeline_version_id,
    outputNotChecked: production.status === "succeeded" && production.video_ready
      && !goal?.completed_output_checkpoint && goal?.waiting_reason === "output_not_checked",
  } : null;
  const result = assistantTaskTurnResult(turn);
  if (!result) {
    if ((turn.result?.goal_continuation != null && !sameGoal) || goal?.status === "waiting_unknown") return null;
    const original = interruptedProductionJob(conversation, turn, true);
    // A replacement job in the current goal does not belong to this receipt.
    if (!original || (published && published.jobId !== original.jobId)) return null;
    return { ...original, ...published };
  }
  if (result.reference_edit_outcome === "no_candidate" || assistantTurnHasUnknownRequest(turn, taskId)) return null;
  if (published) return { conversationId, taskId, workspaceId, turnId: turn.id, ...published };

  return executionJobForTurn(conversation, turn, result.response?.execution_status);
}

/** A saved result can wake the existing task readers without changing the editor. */
export function assistantTaskJobReadKey(conversation: AssistantConversation | null, task: Pick<CreationTask, "id" | "workspace_id">) {
  if (!conversation || conversation.scope_kind !== "task" || conversation.scope_id !== task.id
    || conversation.workspace_id !== task.workspace_id) return null;
  const goal = assistantConversationGoal(conversation);
  const latest = [...conversation.turns].reverse().find(turn => turn.user_message.trim() !== "");
  const turns = goal?.goal.task_id === task.id ? goal.turns : latest ? [latest] : [];
  for (const turn of [...turns].reverse()) {
    const event = [...turn.events].reverse().find(item => item.type === "business_result" && item.task_id === task.id
      && Boolean(item.job_id) && (item.phase === "execution" || item.phase === "preview"));
    if (event?.type === "business_result") return JSON.stringify([conversation.id, turn.id, event.job_id, event.event_id]);
    const result = assistantTaskTurnResult(turn);
    const media = result?.response?.media_job;
    if (media?.job_id) return JSON.stringify([conversation.id, turn.id, media.job_id, media.status]);
    const job = result && originalProductionJob(conversation, turn.id);
    if (job) return JSON.stringify([conversation.id, turn.id, job.jobId]);
  }
  return null;
}

export function originalProductionJobForDiagnostics(conversation: AssistantConversation, turnId: string): OriginalProductionJob | null {
  const original = originalProductionJob(conversation, turnId);
  if (original || conversation.scope_kind !== "task") return original;
  const turn = conversation.turns.find(item => item.id === turnId);
  return turn ? interruptedProductionJob(conversation, turn, false) : null;
}

function interruptedProductionJob(conversation: AssistantConversation, turn: AssistantConversationTurn,
  isOriginalMessage: boolean): OriginalProductionJob | null {
  const failure = turn.result;
  if (turn.status !== "failed" || !failure || failure.submission_effect === "unknown") return null;
  const hostInterrupted = failure.kind == null && (failure.reason === "api_restarted" || failure.reason === "api_shutdown");
  if (failure.kind !== "failure" && !hostInterrupted) return null;
  const continuation = failure.continuation;
  if (continuation && typeof continuation === "object" && "status" in continuation
    && continuation.status === "unknown") return null;
  const response = failure.response;
  if (!response || typeof response !== "object" || !("execution_status" in response)) return null;
  if ("turn_id" in response && response.turn_id != null && response.turn_id !== turn.id) return null;
  // Finalization preserves the execution response for the same input even if a later model step fails.
  const input = [...turn.events].reverse().find(event => event.type === "assistant_input"
    && ["consumed", "completed", "interrupted"].includes(event.status));
  // Once an addition takes over, its receipt no longer belongs to the original message.
  if (isOriginalMessage && (!turn.user_message.trim() || input)) return null;
  const inputId = isOriginalMessage ? null : input?.type === "assistant_input" ? input.input_id : undefined;
  return executionJobForTurn(conversation, turn, response.execution_status, inputId);
}

export function savedAssistantResultLocation(turn: AssistantConversationTurn, taskId: string): ResultLocation | null {
  const result = assistantTaskTurnResult(turn);
  const response = result?.response;
  if (!response) return null;
  const window = assistantTurnScriptWindowRequest(turn, taskId);
  if (window?.script_id && (window.status === "saved" || window.status === "confirmed")) {
    return { stage: "script", scriptId: window.script_id, updatedAt: window.updated_at };
  }
  const draft = response.script_draft;
  if (draft?.task_id === taskId && draft.id && draft.updated_at) {
    return { stage: "script", scriptId: draft.id, updatedAt: draft.updated_at };
  }

  const revision = response.segment_revision?.revision;
  if (revision?.task_id === taskId && revision.status === "succeeded" && revision.adoption.status === "current"
    && revision.adoption.current_timeline_version_id) {
    return { stage: "narration", versionId: revision.adoption.current_timeline_version_id, sectionId: revision.section_id };
  }
  const saved = assistantSavedEdit(taskId, response);
  if (saved) {
    const { operation } = saved;
    if (operation.operation_type === "RegenerateNarrationSegment"
      || !operation.operation_type && saved.narration?.task.id === taskId && saved.narration.audio_reference) {
      const payload = operation.payload;
      return { stage: "narration", versionId: operation.result_version_id,
        segmentId: payload && "narration_segment_id" in payload ? payload.narration_segment_id : undefined };
    }
    return { stage: "montage", versionId: operation.result_version_id,
      workspaceId: operation.workspace_id, target: timelineEditTarget(operation) };
  }
  const restore = response.timeline_restore?.receipt;
  if (restore?.task_id === taskId && restore.status === "applied" && restore.result_version_id) {
    return { stage: "montage", versionId: restore.result_version_id };
  }
  const storyboard = response.storyboard_regeneration;
  if (storyboard?.kind === "storyboard_regeneration_receipt" && storyboard.receipt.task_id === taskId
    && storyboard.receipt.status === "succeeded" && storyboard.receipt.result?.timeline_version_id) {
    return { stage: "montage", versionId: storyboard.receipt.result.timeline_version_id };
  }
  const continuation = result.continuation;
  return continuation?.task_id === taskId && continuation.status === "confirmed" && continuation.result_version_id
    ? { stage: "montage", versionId: continuation.result_version_id } : null;
}
