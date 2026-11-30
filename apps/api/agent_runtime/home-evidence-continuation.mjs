const SOURCE_TASK_TOOLS = new Set(["create_source_task", "create_evidence_source_task"]);
const SOURCE_TASK_READ_TOOLS = new Set(["read_source_task"]);
const EVIDENCE_READ_TOOLS = new Set(["find_evidence_cuts", "search_material_library"]);

function nestedToolEvents(event) {
  const receipts = event?.result?.details?.business_receipts;
  if (!Array.isArray(receipts)) return [];
  return receipts
    .filter(receipt => receipt && typeof receipt === "object" && typeof receipt.tool_name === "string")
    .map(receipt => {
      const value = receipt.result && typeof receipt.result === "object" ? receipt.result : {};
      const details = value.details && typeof value.details === "object" ? value.details : value;
      return {
        type: "tool_execution_end",
        toolName: receipt.tool_name,
        toolCallId: receipt.tool_call_id,
        isError: receipt.is_error === true,
        result: {details},
      };
    });
}

function allToolEvents(toolResults) {
  return toolResults.flatMap(event => [event, ...nestedToolEvents(event)]);
}

function hasUnknownSubmission(value, depth = 0) {
  if (!value || typeof value !== "object" || depth > 5) return false;
  if (value.submission_effect === "unknown") return true;
  return Object.values(value).some(item => hasUnknownSubmission(item, depth + 1));
}

function evidenceCandidates(details) {
  const direct = Array.isArray(details?.candidates) ? details.candidates : [];
  const nested = Array.isArray(details?.segment_evidence?.candidates)
    ? details.segment_evidence.candidates : [];
  return [...direct, ...nested].filter(candidate =>
    candidate && typeof candidate === "object" && typeof candidate.evidence_ref === "string"
  );
}

function hasExistingSourceTask(event) {
  if (!SOURCE_TASK_READ_TOOLS.has(event?.toolName)) return false;
  return event?.result?.details?.kind === "source_task_created";
}

/**
 * Decide whether the home host may ask the model for one internal execution
 * check. The host never chooses a cut or constructs a write request.
 */
export function homeEvidenceContinuationDecision({
  policy,
  inputEnabled,
  abortRequested,
  consumedInputId,
  inputFailure,
  toolResults = [],
  continuationAttempted = false,
}) {
  if (policy?.kind !== "home_evidence_source_task" || policy.maxTurns !== 1) {
    return {run: false, reason: "policy_disabled"};
  }
  if (!inputEnabled || abortRequested || inputFailure || consumedInputId || continuationAttempted) {
    return {run: false, reason: "input_or_lifecycle_changed"};
  }

  const events = allToolEvents(toolResults);
  if (!events.length) return {run: false, reason: "no_tool_evidence"};
  if (events.some(event => event?.isError || hasUnknownSubmission(event?.result))) {
    return {run: false, reason: "tool_failure_or_unknown"};
  }
  if (events.some(event => SOURCE_TASK_TOOLS.has(event?.toolName))) {
    return {run: false, reason: "source_task_already_attempted"};
  }
  if (events.some(hasExistingSourceTask)) {
    return {run: false, reason: "source_task_already_exists"};
  }

  const candidates = events.flatMap(event =>
    EVIDENCE_READ_TOOLS.has(event?.toolName) ? evidenceCandidates(event?.result?.details) : []
  );
  if (!candidates.length) return {run: false, reason: "no_verified_evidence_candidates"};
  return {run: true, candidateCount: candidates.length};
}

export function homeEvidenceContinuationMessage(candidateCount) {
  return [
    "这是本轮内部的一次有限动作核实，不是新的用户消息。原始用户委托、当前授权以及本轮已经读取的工具结果仍在同一会话中。",
    `本轮已回读 ${candidateCount} 个带 evidence_ref 的候选片段，但尚未出现原片创建工具调用。`,
    "请只根据原始用户委托和当前会话事实判断下一步。",
    "如果原始委托只是咨询、讨论、明确暂不制作或只保存，或者事实不足，请直接如实结束，不调用写工具。",
    "如果原始委托明确授权自主选片创建原片作品，请由你沿已读候选和现有工具契约完成选择并调用合适的 create_source_task 或 create_evidence_source_task。",
    "只能使用本轮已经回读且仍在上下文中的证据引用，不能让宿主代选、代写或从自然语言猜参数。不能重复任何已经提交、未知或成功的请求。",
  ].join("\n");
}
