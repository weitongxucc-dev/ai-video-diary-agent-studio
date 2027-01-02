import type { CreationPlanPreview } from './creation-plans';
import type { MaterialAssistantSelection } from './materials';
import type { CreationTaskTopicsResponse, CreationTaskScript, CreationExecutionStatus } from './creation-tasks';
import type { CreationTaskEditPreviewResponse, TaskMediaJob } from './task-edits';
import type { CreationRequest } from './creation-requests';
export type AssistantResultStage = "script" | "narration" | "montage";
export type OpenAssistantResult = (target: AssistantResultStage | "original-job", turn: AssistantConversationTurn,
    trigger?: HTMLButtonElement) => string | void;

export type AssistantEditRequest = {
    task_id: string;
    request_id: string;
    phase: "preview" | "apply" | "script" | "observation";
    status: "recorded" | "unknown" | "rejected" | "not_submitted";
    query_url: string;
    input_digest?: string | null;
    result?: CreationTaskEditPreviewResponse | TaskMediaJob | Record<string, unknown> | null;
    submitted_input?: Record<string, unknown> | null;
};
export type AssistantBusinessContinuation = {
    type: "business_result";
    event_id: string;
    status: string;
    actionable: boolean;
    phase?: string;
    task_id?: string;
    job_id?: string | null;
    proposal_id?: string | null;
    operation_id?: string | null;
    base_version_id?: string | null;
    result_version_id?: string | null;
    waiting_reason?: string | null;
};
export type AssistantScriptToolReceipt = {
    action: "save" | "query" | "update" | "revoke";
    status: "recorded" | "unknown" | "rejected" | "not_submitted";
    request_id?: string | null;
    tool_id?: string | null;
    tool_version?: number | null;
    expected_version?: number | null;
    query_url: string;
    submitted_input?: Record<string, unknown> | null;
    tool?: Record<string, unknown> | null;
};
export type AssistantStoryboardRegeneration = {
    kind: "storyboard_regeneration_receipt";
    action: "submit" | "query";
    receipt: {
        request_id: string;
        task_id: string;
        job_id: string;
        status: "queued" | "running" | "interrupted" | "succeeded" | "failed" | "cancelled";
        stage: "montage_plan";
        script_id: string;
        narration_cache_key: string;
        base_timeline_version_id: string;
        base_timeline_sequence: number;
        result: {
            request_id: string;
            montage_plan_id: string;
            timeline_version_id: string;
            timeline_sequence: number;
            operation_id: string;
        } | null;
        failure_reason: string | null;
        result_url: string;
    };
} | {
    kind: "storyboard_regeneration_unknown" | "storyboard_regeneration_rejected";
    action: "submit";
    request_id: string;
    query_url: string;
    failure: AssistantToolFailure & {repair_action: string};
};
export type AssistantScriptWindowRequest = {
    kind: "script_window_request";
    operation: "start" | "patch" | "confirm";
    task_id: string;
    request_id: string;
    script_id?: string | null;
    status: "saved" | "confirmed" | "unknown" | "failed" | "rejected" | "not_submitted";
    updated_at?: string | null;
    total_count?: number | null;
    affected_section_ids?: string[] | null;
    submission_effect?: "not_submitted" | "rejected" | "unknown" | null;
    failure?: (Partial<AssistantToolFailure> & { submission_effect?: "not_submitted" | "rejected" | "unknown" }) | null;
    input_id?: string | null;
    input_turn_id?: string | null;
};
export type CreationTaskAssistantTurnResponse = {
    script_window_request?: AssistantScriptWindowRequest | null;
    input_id?: string | null;
    input_turn_id?: string | null;
    reply: string;
    provider: string;
    model: string;
    edit_preview: CreationTaskEditPreviewResponse | null;
    media_job?: TaskMediaJob | null;
    edit_request?: AssistantEditRequest | null;
    script_tool?: AssistantScriptToolReceipt | null;
    storyboard_regeneration?: AssistantStoryboardRegeneration | null;
    segment_revision?: {
        kind: "segment_revision";
        action: "submit" | "query" | "resume";
        request_id: string;
        revision: import('./creation-tasks').CreationTaskSegmentRevision | null;
        failure?: AssistantToolFailure & {submission_effect?: "not_submitted" | "rejected" | "unknown"};
    } | null;
    timeline_restore?: {
        kind: "timeline_restore_request";
        action: "undo" | "redo" | "query";
        request_id: string;
        receipt: import('./timeline-history').TimelineRestoreReceipt | null;
        failure?: AssistantToolFailure & {submission_effect?: "not_submitted" | "rejected" | "unknown"};
    } | null;
    script_draft: CreationTaskScript | null;
    execution_action: "start" | "resume" | "cancel" | null;
    execution_status: CreationExecutionStatus | null;
    topic_candidates: CreationTaskTopicsResponse | null;
    timeline_action?: "apply" | "undo" | "redo" | "reject" | null;
    turn_id?: string | null;
    turn_status?: "running" | "completed" | "stopped";
    draft_version?: number | null;
};
export type AssistantTaskTurnResult = {
    kind: "task_turn";
    response?: CreationTaskAssistantTurnResponse;
    continuation?: AssistantBusinessContinuation;
    edit_preview?: boolean;
    reply_only?: true;
    reference_edit_outcome?: "no_candidate" | "no_registered_candidate";
};
/** Host checkpoints for one original user instruction; never a model progress estimate. */
export type AssistantGoalContinuation = {
    original_turn_id: string;
    current_turn_id: string;
    conversation_id: string;
    workspace_id: string;
    task_id: string;
    status: string;
    waiting_reason?: string;
    unfinished_steps?: string[];
    production_result?: {
        scope: "production";
        status: "succeeded" | "failed";
        job_id: string;
        timeline_version_id: string | null;
        video_ready: boolean;
    };
    completed_output_checkpoint?: {
        status: "completed";
        scope: "production_and_output_observation";
        job_id: string;
        observation_job_id: string;
        timeline_version_id: string;
        sha256: string;
        measurement_scope: string;
        unavailable: {
            scope: string;
            reason: string;
        }[];
    };
};
export type AssistantToolFailure = {
    submission_effect?: "not_submitted" | "rejected" | "unknown" | null;
    impact?: string;
    failure_category?: string;
    reason: string;
    repair_action?: string;
};
type AssistantToolEvent = {
    tool_id: number;
    label: string;
    display_target?: string;
};
type AssistantActivityEvent = (
    | { type: "agent_start" | "agent_end" }
    | { type: "text_delta"; delta: string }
    | { type: "assistant_text"; text: string }
    | { type: "unknown" | "error"; message: string }
    | (AssistantToolEvent & (
        | { type: "tool_start"; activity_label?: string }
        | { type: "tool_progress"; progress?: number }
        | { type: "confirmation_wait"; message: string }
        | { type: "tool_end"; ok: boolean; summary: string; activity_label?: string; failure?: AssistantToolFailure }
    ))
) & { at?: string; final_answer?: boolean };
export type AssistantStreamEvent = AssistantActivityEvent | {
    type: "workspace_saved";
    status: "saved";
    task_id: string;
    event_id: string;
} | {
    type: "agent_run_attached";
    turn_id: string;
    agent_run_id: string;
} | {
    type: "turn_started";
    turn_id: string;
    turn_state: "running" | "completed" | "failed" | "stopped";
    draft_version?: number;
} | {
    type: "turn_status";
    turn_id: string;
    turn_state: "running" | "completed" | "failed" | "stopped";
};
export type AssistantToolActivity = {
    tool_id: number;
    label: string;
    display_target?: string;
    at?: string;
    state: "running" | "succeeded" | "failed";
    summary?: string;
    failure?: AssistantToolFailure;
};
export type AssistantBusinessResultEvent = AssistantBusinessContinuation & {
    video_ready?: boolean;
};
export type AssistantTurnActivity = {
    text: string;
    tools: AssistantToolActivity[];
    events: (AssistantActivityEvent | AssistantBusinessResultEvent | AssistantInputReceipt | {
        type: "goal_continuation_started";
        source_kind: "business_event";
        original_turn_id: string;
        source_turn_id: string;
        event_id: string;
    })[];
};
export type AssistantContentPart = {type: "text"; text: string} | {type: "reference"; ref_index: number};
export type AssistantTurnContent = {
    execution_mode?: "normal" | "preview_only";
    content_parts?: AssistantContentPart[];
    selected_references?: AssistantSavedReferenceItem[];
};
export type AssistantInputReceipt = AssistantTurnContent & {
    type: "assistant_input";
    input_id: string;
    target_turn_id: string;
    message: string;
    mode: "steer" | "follow_up";
    /** Promoting a queued input never changes its original request mode. */
    delivery_mode?: "steer";
    status: "accepted" | "consumed" | "completed" | "withdrawn" | "rejected" | "interrupted";
    understanding?: {
        kind: "query" | "clarification" | "candidate" | "effective_modification" | "adoption" | "independent_goal";
        summary: string;
        target_refs: string[];
    } | null;
    business_effect?: { request_id: string; status: string } | null;
    catalog_references?: AssistantCatalogResourceReference[];
    reason: string | null;
    created_at: string;
    updated_at: string;
};
export type TaskLlmThinkingLevel = "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";
export type TaskLlmConnectionBinding = {
    revision: string;
    model: string;
} & (
    | { connection_id: "default"; provider: string; thinking_level?: TaskLlmThinkingLevel }
    | { connection_id: string; provider?: never; thinking_level?: TaskLlmThinkingLevel }
);
export type AssistantConversationTurn = AssistantTurnContent & {
    follow_up_questions?: string[];
    id: string;
    sequence: number;
    user_message: string;
    assistant_text: string;
    status: "running" | "completed" | "failed" | "stopped";
    events: AssistantTurnActivity["events"];
    result: Record<string, unknown> | null;
    turn_pdf?: AssistantTurnPdfReference | null;
    turn_video?: AssistantTurnVideoReference | null;
    skill_usage?: AssistantSkillUsage[];
    catalog_references?: AssistantCatalogResourceReference[];
    created_at: string;
    updated_at: string;
};
export type AssistantTraceEvent = {
    type: string;
    step?: number | null;
    event_id?: string | null;
    parent_event_id?: string | null;
    at?: string | null;
    duration_ms?: number | null;
    tool_id?: number | string | null;
    tool_call_ref?: string | null;
    tool_name?: string | null;
    label?: string | null;
    status?: string | null;
    ok?: boolean;
    trigger?: string | null;
    failure_origin?: string | null;
    failure_class?: string | null;
    failure?: AssistantToolFailure;
    associations?: { kind: string; ref: string }[];
};
export type AssistantTurnTrace = {
    turn_id: string;
    conversation_id: string;
    session_id?: string | null;
    provider?: string | null;
    model?: string | null;
    status: string;
    sequence: number;
    created_at: string;
    updated_at: string;
    events: AssistantTraceEvent[];
    event_count: number;
    events_returned?: number;
    next_before?: number | null;
    tool_counts: Record<string, number>;
    compaction_count: number;
    provider_usage: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number; totalTokens?: number } | null;
    usage_details?: {
        provider?: string | null;
        model?: string | null;
        input_tokens?: number | null;
        output_tokens?: number | null;
        latency_ms?: number | null;
        estimated_cost?: { amount: number; currency: string; status: "estimated"; source?: string } | null;
    } | null;
    input_tokens?: number | null;
    output_tokens?: number | null;
    latency_ms?: number | null;
    estimated_cost?: { amount: number; currency: string; status: "estimated"; source?: string } | null;
    usage_status: "known" | "estimated" | "unknown";
    usage_source?: string | null;
    associations: { kind: string; ref: string }[];
    business_status?: string | null;
    evidence_candidates: { reviewer_kind: string; candidate_ref: string; status: string; source_refs: string[] }[];
    started_at?: string | null;
    ended_at?: string | null;
    duration_ms?: number | null;
    failure_class?: string | null;
    retry_count?: number;
    model_attempts?: {
        id: string;
        status: "succeeded" | "failed" | "interrupted" | "unknown";
        started_at_ms?: number | null;
        first_text_ms?: number | null;
        latency_ms?: number | null;
    }[];
};
export type AssistantReferenceItem = {
    kind: "material";
    selection: MaterialAssistantSelection;
    source_window?: {start_ms: number; end_ms: number; preserve_audio: boolean} | null;
    label: string;
} | {
    kind: "person" | "voice";
    profile_id: string;
    version: string;
    label: string;
} | {
    kind: "knowledge";
    knowledge_item_id: string;
    version: string;
    locator?: string;
    label: string;
};
export type AssistantTimelineReference = {
    kind: "shot" | "narration" | "audio" | "subtitle" | "effect";
    object_id: string;
    task_id: string;
    version: string;
    label: string;
    start_ms?: number;
    end_ms?: number;
};
export type AssistantTurnPdfReference = {
    kind: "turn_pdf";
    attachment_id: string;
    label: string;
    size_bytes: number;
    page_count: number;
};
export type AssistantVideoRange = { start_ms: number; end_ms: number };
export type AssistantVideoProbe = AssistantVideoRange & {
    id: string;
    request_id: string;
    filename: string;
    state: "waiting" | "blocked" | "granted" | "yield_requested" | "done" | "cancelled" | "failed" | "superseded" | "attached";
    reason: string | null;
};
export type AssistantTurnVideoReference = AssistantVideoRange & {
    kind: "turn_video";
    attachment_id: string;
    label: string;
    size_bytes: number;
    duration_ms: number;
    width: number;
    height: number;
    has_audio: boolean;
    verification_status: "file_and_video_track_verified";
    analysis_status: "not_analyzed";
};
export type AssistantTurnAttachment = AssistantTurnPdfReference | AssistantTurnVideoReference;
export type AssistantSkillReference = { kind: "skill"; skill_name: string; version: string; label: string };
export type AssistantCatalogResourceReference = {
    kind: "catalog_resource";
    resource_id: string;
    version: number;
    label: string;
    provenance?: { repository: string; revision: string; path: string; license: string; source_sha256: string }[] | null;
};
export type AssistantSkillUsage = AssistantSkillReference & { status: "pending" | "read" | "not_read" };
type AssistantSavedReferenceItem = AssistantReferenceItem | AssistantTimelineReference | AssistantTurnAttachment | AssistantSkillReference | AssistantCatalogResourceReference;
export type AssistantSavedReference = AssistantSavedReferenceItem | {
    kind: "selection";
    items: AssistantSavedReferenceItem[];
};
export type AssistantConversationReferenceState = {
    selected_reference: AssistantSavedReference | null;
    reference_version: number;
    status: "ready" | "unavailable";
    reason: string | null;
};
export type AssistantConversation = {
    selected_reference?: AssistantSavedReference | null;
    reference_version?: number;
    id: string;
    workspace_id: string;
    scope_kind: "home" | "material" | "task";
    scope_id: string;
    title: string;
    draft_text: string;
    draft_version: number;
  draft_write_id?: string | null;
    created_at: string;
    updated_at: string;
    turns: AssistantConversationTurn[];
};
export type AssistantConversationScope = Pick<AssistantConversation, "scope_kind" | "scope_id">;
export type AssistantDefaultLlm = {
    provider: string;
    connection_id?: "default";
    revision?: string;
    model?: string;
    name?: string | null;
    thinking_level?: TaskLlmThinkingLevel | null;
    thinking_levels?: TaskLlmThinkingLevel[];
    configured?: boolean;
};

export type AssistantCapabilities = {
    application_commands: string[];
    runtime: { owner: "pi-coding-agent-sdk"; version: string | null; status: string; reason: string };
    default_llm?: AssistantDefaultLlm | null;
    pi_tui_commands: {
        available: boolean;
        reason: string;
        commands: string[];
    };
    extension_commands: {
        available: boolean;
        reason: string;
    };
    skills: {
        available: boolean;
        names: string[];
        reason: string;
    };
    prompt_templates: {
        available: boolean;
        names: string[];
        reason: string;
    };
    business_tools: Record<string, string[]>;
};
export type CreationTaskAssistantHistory = {
    items: {
        role: "user" | "assistant";
        message: string;
        stage: string;
        script_id: string | null;
        at: string;
    }[];
};
export type WorkspaceAssistantPlanTurnResponse = {
    reply: string;
    provider: string;
    model: string;
    plan_preview: CreationPlanPreview | null;
    creation_request?: CreationRequest | null;
    turn_id?: string | null;
    turn_status?: "running" | "completed" | "stopped";
    draft_version?: number | null;
};
