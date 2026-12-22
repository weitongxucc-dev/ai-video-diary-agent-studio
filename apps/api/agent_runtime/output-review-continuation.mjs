// Recognize the affirmative handoff or the observed standalone plan, not a mention
// in a refusal, quote, question or explanation of the tool.
const pendingObservation = /^(?:待执行检查：observe_task_output|(?:当前无实际观察回执，\s*)?(?:还)?(?:需|需要)调用\s+observe_task_output(?:\s+进行采样(?:质检)?)?[。.])$/u;

// Text can identify an unattempted next action, never authorize it or prove a result.
export function outputReviewContinuationMessage({policy, inputEnabled, abortRequested, consumedInputId,
  inputFailure, continuationAttempted, toolResults, answer, settled}) {
  if (policy?.kind !== "final_output_review" || policy.maxTurns !== 1 || !settled
      || !policy.output || !inputEnabled || abortRequested || inputFailure || consumedInputId || continuationAttempted
      || toolResults.length || !answer.split("\n").some(line => pendingObservation.test(line.trim()))) {
    return null;
  }
  return "同一原委托中，你刚指出还需调用观察工具；当前回合没有提交任何工具。"
    + "如果原委托明确授权检查当前已交付成片，请完成这一步，通过 observe_task_output 检查 final 目标。"
    + "如已有受理或未知回执，仅回查原观察请求；原要求未授权检查则如实结束。"
    + "保留原作业和成片，不重新生成。只有正式观察结果才能说明实际采样与检查范围。";
}

// The model sees the original tools. Only the original final output and its
// receipt are reachable through the business pipe during the internal reply.
export function createOutputReviewBoundary(frozen) {
  let requestId, observationJobId, confirmedRead;

  function confirmed(job) {
    const observed = job?.result;
    return observationJobId && job?.job_id === observationJobId && job.status === "succeeded" && job.result_kind === "observation"
      && observed?.observation_id === observationJobId && observed.output_role === "composed_output"
      && observed.target?.kind === "final" && observed.measurement_scope === "actual_output_bounded_frames"
      && ["task_id", "timeline_version_id", "timeline_sequence"].every(key => observed[key] === frozen[key])
      && ["artifact_id", "sha256", "producer_job_id"].every(key => observed.output?.[key] === frozen[key])
      && Array.isArray(observed.samples) && observed.samples.some(sample =>
        Number.isFinite(sample?.frame_timestamp_seconds) && sample.frame_timestamp_seconds >= 0);
  }

  return {
    arguments(operation, args) {
      if (args.task_id !== frozen.task_id) return null;
      if (operation === "read_task_workspace" || operation === "read_task_observations") return args;
      if (operation === "read_task_observation_request" && requestId && args.request_id === requestId) return args;
      if (operation === "read_task_media_job" && observationJobId && args.job_id === observationJobId) return args;
      if (operation !== "observe_task_output" || requestId) return null;
      const {target, request_id, expected_timeline_version_id, expected_timeline_sequence} = args.payload ?? {};
      if (target?.kind !== "final" || Object.keys(target).length !== 1 || !request_id
          || expected_timeline_version_id !== frozen.timeline_version_id
          || expected_timeline_sequence !== frozen.timeline_sequence) return null;
      requestId = request_id;
      const {artifact_id, sha256, producer_job_id} = frozen;
      return {...args, frozen_output: {artifact_id, sha256, producer_job_id}};
    },
    record(operation, receipt, toolCallId) {
      if (receipt.ok !== true) return;
      if (operation === "observe_task_output" && receipt.value?.result_kind === "observation") {
        observationJobId = receipt.value.job_id;
      }
      if (operation === "read_task_observation_request" && receipt.value?.request_id === requestId
          && receipt.value.status === "recorded" && receipt.value.result?.result_kind === "observation") {
        observationJobId = receipt.value.result.job_id;
      }
      // Only the verified host response for this particular read can end the
      // internal review. An accepted or still-running job is not a sample.
      if (operation === "read_task_media_job" && toolCallId && confirmed(receipt.value)) confirmedRead = toolCallId;
    },
    canFinish({assistantMessage, toolCall, args, result, isError}) {
      const calls = assistantMessage.content.filter(block => block.type === "toolCall");
      return assistantMessage.stopReason === "toolUse" && calls.length === 1 && isError === false
        && toolCall.name === "read_task_media_job" && toolCall.id === confirmedRead && args.job_id === observationJobId
        && result.details?.kind === "task_media_job" && confirmed(result.details.media_job);
    },
  };
}
