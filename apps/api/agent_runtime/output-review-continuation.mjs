// Text can identify an unattempted next action, never authorize it or prove a result.
export function outputReviewContinuationMessage({policy, inputEnabled, abortRequested, consumedInputId,
  inputFailure, continuationAttempted, toolResults, answer, settled}) {
  if (policy?.kind !== "final_output_review" || policy.maxTurns !== 1 || !settled
      || !inputEnabled || abortRequested || inputFailure || consumedInputId || continuationAttempted
      || toolResults.length || !/\bobserve_task_output\b/.test(answer)) {
    return null;
  }
  return "同一原委托中，你刚指出还需调用观察工具；当前回合没有提交任何工具。"
    + "如果原委托明确授权检查当前已交付成片，请完成这一步，通过 observe_task_output 检查 final 目标。"
    + "如已有受理或未知回执，仅回查原观察请求；原要求未授权检查则如实结束。"
    + "保留原作业和成片，不重新生成。只有正式观察结果才能说明实际采样与检查范围。";
}
