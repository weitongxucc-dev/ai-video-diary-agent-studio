export type AgentRunHomeGroup =
  | "needs_user_decision"
  | "pending"
  | "running"
  | "recent_completed"
  | "automation_results"
  | "failed_unknown";

export type AgentRunHomeCard = {
  run_id: string;
  kind: string;
  source: string;
  title: string;
  goal_summary: string;
  state: string;
  display_state: string;
  stage: string;
  progress: number;
  needs_user_action: boolean;
  waiting_reason: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  conversation_id: string | null;
  automation_id: string | null;
  automation_run_id: string | null;
  creation_task_id: string | null;
  parent_run_id: string | null;
  current_attempt_id: string | null;
  current_step_id: string | null;
  current_job_id: string | null;
  current_device_request_id: string | null;
  current_timeline_version_id: string | null;
  attempt_count: number;
  recovery_count: number;
  output_count: number;
  failure_summary: Record<string, unknown> | null;
};

export type AgentRunResourceWait = {
  request_id: string;
  state: string;
  wait_reason: string | null;
  resource_wait: Record<string, unknown> | null;
};

export type AgentRunReference = {
  kind: string;
  id: string;
  label: string | null;
};

export type AgentRunEvent = {
  event_id: string;
  sequence: number;
  event_type: string;
  occurred_at: string;
  attempt_id: string | null;
  step_id: string | null;
  status: string | null;
  summary: Record<string, unknown>;
  references: AgentRunReference[];
};

export type AgentRunStep = {
  step_id: string;
  attempt_id: string;
  parent_step_id: string | null;
  sequence: number;
  kind: string;
  title: string;
  status: string;
  progress: number;
  summary: Record<string, unknown>;
  output_refs: string[];
  error: Record<string, unknown> | null;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  references: AgentRunReference[];
  tool: {
    tool_name: string;
    status: string;
    effect: string;
    duration_ms: number | null;
    failure_reason: string | null;
  } | null;
  children: AgentRunStep[];
};

export type AgentRunAttempt = {
  attempt_id: string;
  attempt_number: number;
  parent_attempt_id: string | null;
  status: string;
  steps: AgentRunStep[];
};

export type AgentRunJob = {
  job_id: string;
  task_id: string | null;
  status: string;
  progress: number | null;
  resource_wait: AgentRunResourceWait | null;
};

export type AgentRunHomeProjection = {
  projection_version: number;
  as_of: string;
  groups: Record<AgentRunHomeGroup, AgentRunHomeCard[]>;
  counts: Record<AgentRunHomeGroup, number>;
  next_cursor: string | null;
  has_more: boolean;
  limit: number;
  search: string | null;
  state: string | null;
  kind: string | null;
  updated_after: string | null;
};

export type AgentRunAttemptDiagnostics = {
  attempt_id: string;
  attempt_number: number;
  parent_attempt_id: string | null;
  trace_id: string;
  status: string;
  provider: string | null;
  model: string | null;
  usage_status: "known" | "estimated" | "unknown" | "mixed";
  model_request_count: number;
  model_retry_count: number;
  resumed_from_event_id: string | null;
  duration_ms: number | null;
  step_count: number;
  failed_step_count: number;
  unknown_step_count: number;
  failure_reason: string | null;
};

export type AgentRunDiagnostics = {
  run_id: string;
  status: "complete" | "partial" | "unknown";
  attempt_count: number;
  recovery_count: number;
  current_attempt_id: string | null;
  current_attempt_number: number | null;
  resource_wait: AgentRunResourceWait | null;
  usage_status_counts: Record<string, number>;
  model_request_count: number;
  model_retry_count: number;
  model_names: string[];
  tool_call_count: number;
  tool_failure_count: number;
  job_count: number;
  job_succeeded_count: number;
  job_failed_or_unknown_count: number;
  output_observed_count: number;
  timeline_version_count: number;
  failure_reasons: string[];
  attempts: AgentRunAttemptDiagnostics[];
};

export type AgentRunTrajectory = {
  reconcile_available: boolean;
  run: {
    state: string;
    stage: string;
    progress: number;
    waiting_reason: string | null;
  };
  attempts: AgentRunAttempt[];
  events: AgentRunEvent[];
  jobs: AgentRunJob[];
  consistency: {
    status: string;
    label: string;
    reason: string | null;
  };
  diagnostics: AgentRunDiagnostics;
};
