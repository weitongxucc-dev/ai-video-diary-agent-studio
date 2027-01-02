import { createInterface } from "node:readline";
import { openCreationSession } from "./session.mjs";
import { creationInputExtension } from "./input-delivery.mjs";
import { createSessionResult } from "./result.mjs";
import { inspectContext, lastContextSource } from "./context-capacity.mjs";
import {
  homeEvidenceContinuationDecision,
  homeEvidenceContinuationMessage,
} from "./home-evidence-continuation.mjs";
import { createOutputReviewBoundary, outputReviewContinuationMessage } from "./output-review-continuation.mjs";
import { pathToFileURL } from "node:url";

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const iterator = lines[Symbol.asyncIterator]();
const initial = await iterator.next();
if (initial.done) throw new Error("缺少宿主发送快照。");
const input = JSON.parse(initial.value);
const originalInputId = process.env.AI_VIDEO_DIARY_AGENT_TURN_ID || null;
if (input.inputEnabled && !originalInputId) throw new Error("原始当前输入未绑定，未启动创作会话。");
const emit = event => process.stdout.write(JSON.stringify(event) + "\n");
// Host stdout is an event protocol. Standalone tool CLI stdout remains one JSON result.
process.env.AI_VIDEO_DIARY_AGENT_HOST_PROTOCOL = "phase-v1";
const responses = new Map();
const businessResponses = new Map();
const cancelledCalls = new Set();
const modelDecisions = new Map();
const cancelledReservations = new Set();
const modelBudgetEnabled = input.modelBudgetEnabled === true;
let invalidModelDecisions = false;
let checkpoint = 0;
let inputClosed = false;
let session;
let abortRequested = false;
let abortRun;
let continuationAttempted = false;
let outputReviewBoundary;
let failure;
let modelCalls = 0;
let toolCalls = 0;
const maxTurns = 6;
const maxTools = 12;
const businessFailureMessage = "这一步因服务异常中止。请先查看作品中已保存的内容，再决定是否继续。";
const stepLimitMessage = "这次创作已到处理上限。请查看已保存的内容，再分步继续。";
function closeModelDecisions() {
  for (const decide of modelDecisions.values()) decide(false);
  cancelledReservations.clear();
}

async function reserveModel(reservation, signal) {
  if (abortRequested || signal?.aborted) return false;
  if (modelBudgetEnabled && (inputClosed || invalidModelDecisions)) return false;
  if (modelCalls >= maxTurns) {
    stopWithFailure("step_limit", stepLimitMessage);
    return false;
  }
  modelCalls += 1;
  if (!modelBudgetEnabled) return true;
  const id = reservation.attempt.id;
  const allowed = await new Promise(resolve => {
    const abort = () => {
      cancelledReservations.add(id);
      decide(false);
    };
    const decide = allow => {
      modelDecisions.delete(id);
      signal?.removeEventListener("abort", abort);
      resolve(allow);
    };
    modelDecisions.set(id, decide);
    signal?.addEventListener("abort", abort, {once: true});
    emit({type: "diary_model_reserve", ...reservation});
  });
  return allowed && !abortRequested && !inputClosed && !invalidModelDecisions;
}

function abortSession() {
  abortRequested = true;
  closeModelDecisions();
  // Release an input checkpoint that cannot complete during cancellation.
  // A late response may resolve the same rejected promise, never consume anew.
  for (const callback of responses.values()) callback.reject(new Error("本轮已取消，追加输入未执行。"));
  for (const callback of businessResponses.values()) callback.abort();
  if (session && !abortRun) {
    abortRun = session.abort().then(() => emit({ type: "diary_abort_ack" }));
  }
  return abortRun;
}
function stopWithFailure(cause, message) {
  if (abortRequested) return;
  failure = {cause, message};
  emit({type: "diary_run_failure", ...failure});
  void abortSession();
}
function stopOnBusinessFailure() {
  stopWithFailure("server_error", businessFailureMessage);
}
process.on("yaohe:business-server-error", stopOnBusinessFailure);
function limitTools(agent) {
  agent.on("tool_call", () => {
    if (abortRequested) return {block:true, reason:failure?.message ?? "本轮已取消。"};
    if (toolCalls >= maxTools) {
      stopWithFailure("step_limit", stepLimitMessage);
      return {block:true, reason:stepLimitMessage};
    }
    toolCalls += 1;
  });
  agent.on("tool_result", event => {
    if (event.isError && event.details?.failure?.error === "server_error") stopOnBusinessFailure();
  });
}
void (async () => {
  for await (const line of iterator) {
    const response = JSON.parse(line);
    if (response.type === "diary_abort") {
      await abortSession();
      continue;
    }
    if (modelBudgetEnabled && response.type === "diary_model_decision") {
      if (abortRequested || cancelledReservations.delete(response.attempt_id)) continue;
      const decide = modelDecisions.get(response.attempt_id);
      if (!decide || typeof response.allowed !== "boolean") {
        invalidModelDecisions = true;
        closeModelDecisions();
      } else {
        decide(response.allowed);
      }
      continue;
    }
    if (response.type === 'diary_business_result') {
      const callback = businessResponses.get(response.call_id);
      if (!callback && cancelledCalls.has(response.call_id)) continue;
      if (!callback) throw new Error('业务回执身份不匹配。');
      callback.complete(response);
      continue;
    }
    if (response.type !== "diary_input_response") throw new Error("未知的宿主输入协议。");
    const callback = responses.get(response.checkpoint_id);
    if (!callback) throw new Error("追加输入回执身份不匹配。");
    responses.delete(response.checkpoint_id);
    callback.resolve(response.result);
  }
  inputClosed = true;
  closeModelDecisions();
  if (responses.size || businessResponses.size) throw new Error("宿主在调用核验完成前关闭了会话。");
})().catch(error => {
  inputClosed = true;
  closeModelDecisions();
  for (const callback of responses.values()) callback.reject(error);
  responses.clear();
  for (const callback of businessResponses.values()) callback.fail(error);
});
function callBusiness(operation, arguments_, {callId, toolCallId, signal}) {
  if (abortRequested || inputClosed || signal.aborted) return Promise.reject(new Error('本轮业务调用已停止。'));
  const boundary = outputReviewBoundary;
  const forwarded = boundary ? boundary.arguments(operation, arguments_) : arguments_;
  if (!forwarded) return Promise.resolve({ok: false, failure: {status_code: 403,
    error: 'output_review_scope', submission_effect: 'not_submitted',
    reason: '本次内部接续仅允许检查原版本成片一次及回查该观察，请求未提交。'}});
  return new Promise((resolve, reject) => {
    const cleanup = () => { businessResponses.delete(callId); signal.removeEventListener('abort', abort); };
    const abort = () => {
      cleanup();
      cancelledCalls.add(callId);
      emit({type: 'diary_business_cancel', call_id: callId});
      reject(new Error('业务调用已停止，已提交结果须回读原请求。'));
    };
    businessResponses.set(callId, {
      abort,
      complete: result => {
        cleanup();
        const status = result.failure?.status_code;
        if (result.ok === false && Number.isInteger(status) && status >= 500 && status < 600) {
          stopOnBusinessFailure();
        } else {
          boundary?.record(operation, result, toolCallId);
        }
        resolve(result);
      },
      fail: error => { cleanup(); reject(error); },
    });
    signal.addEventListener('abort', abort, {once: true});
    emit({type: 'diary_business_call', call_id: callId, tool_call_id: toolCallId ?? null, operation, arguments: forwarded});
  });
}
function ask(phase, inputId = null, mode = null) {
  if (abortRequested) return Promise.reject(new Error("本轮已取消，不接收追加输入。"));
  if (!input.inputEnabled) return Promise.resolve(null);
  if (inputClosed) return Promise.reject(new Error("宿主输入连接已关闭，追加输入未执行。"));
  const id = ++checkpoint;
  return new Promise((resolve, reject) => {
    responses.set(id, {resolve, reject});
    emit({ type: "diary_input_checkpoint", checkpoint_id: id, phase, input_id: inputId, mode });
  });
}
const businessCall = input.businessEnabled ? callBusiness : undefined;
if (input.capacityMode === "inspect") {
  try {
    emit({ type: "diary_context_snapshot", ...await inspectContext(input) });
  } finally { lines.close(); }
} else if (input.factMode) {
  try {
    if (!businessCall || !['task', 'memory'].includes(input.factMode)) throw new Error('前置事实读取未绑定宿主业务管道。');
    const {createDiaryTools} = await import(pathToFileURL(input.extensionPath).href);
    const tools = createDiaryTools(process.env, undefined, businessCall);
    const value = input.factMode === 'memory' ? await tools.readCreatorMemoryFacts() : {
      ...await tools.readCurrentTaskFacts(),
      _edit_capabilities: await tools.readTaskEditCapabilities(),
      _media_script_capabilities: await tools.readMediaScriptCapabilities(),
      _script_tool_capabilities: await tools.readMediaScriptToolCapabilities(),
    };
    emit({type: 'diary_preflight_result', kind: input.factMode, ok: true, value});
  } catch (error) {
    let failure = {error: 'preflight_failed', reason: '发送前宿主事实读取未完成。',
      repair_action: '核对原任务授权和当前对象后继续，不重复提交业务操作。', stage: 'preflight', submission_effect: 'not_submitted'};
    if (error?.businessFailure) {
      const {safeBusinessFailure} = await import(new URL('./diary/transport.ts', pathToFileURL(input.extensionPath)).href);
      failure = {...failure, ...safeBusinessFailure(error.businessFailure)};
    }
    emit({type: 'diary_preflight_result', kind: input.factMode, ok: false,
      failure: {...failure, status_code: Number.isInteger(error?.httpStatus) ? error.httpStatus : 500}});
    process.exitCode = 1;
  } finally { lines.close(); }
} else {
const result = createSessionResult(input.sessionId, input.modelProvider, input.modelId,
  (attempt, usageSource) => emit({type:"diary_model_attempt",
    attempt: modelBudgetEnabled && usageSource ? {...attempt, usage_source: usageSource} : attempt}),
  input.modelConnectionOrigin, reserveModel);
let rebindTools;
const inputExtension = creationInputExtension({
  ask, getSession: () => session, rebind: async environment => {
    await rebindTools({ ...process.env, ...environment });
    outputReviewBoundary = undefined;
  },
});
const compacting = input.capacityMode === "compact";
if (compacting && (!modelBudgetEnabled || typeof input.contextBeforeEntryId !== "string")) {
  throw new Error("这次压缩缺少原对话或费用授权。");
}
const authorizeWrite = input.inputEnabled && !businessCall && process.env.AI_VIDEO_DIARY_AGENT_TASK_ID
  ? (inputId, operation) => ask("authorize_write", inputId, operation) : undefined;
const opened = await openCreationSession({ ...input, businessCall, authorizeWrite,
  nativeCall:input.nativeEnabled?callBusiness:undefined,instrumentRuntime:result.instrumentRuntime,
  extensionFactories:[limitTools, ...(input.inputEnabled ? [inputExtension] : [])] });
({ session, rebindTools } = opened);
const beforeSource = lastContextSource(opened.sessionManager)?.id;
if (compacting) {
  try {
    session.subscribe(emit);
    if (!abortRequested) await session.compact();
    const leaf = opened.sessionManager.getLeafEntry();
    if (leaf?.type !== "compaction" || leaf.parentId !== input.contextBeforeEntryId) {
      throw new Error("无法核实原对话的压缩结果。");
    }
    emit({ type: "diary_context_compacted", compaction_entry_id: leaf.id });
  } catch (error) {
    const current = opened.sessionManager.getLeafId();
    if (current === input.contextBeforeEntryId) {
      emit({ type: "diary_context_not_compacted", reason: error.message === "Nothing to compact (session too small)"
        ? "not_enough_history" : "failed" });
    }
    process.exitCode = 1;
  } finally {
    if (abortRun) await abortRun;
    session.dispose();
    lines.close();
  }
} else {
let reviewSettled = false;
if (input.continuationPolicy?.kind === "final_output_review" && input.continuationPolicy.finishOnSample === true) {
  const afterToolCall = session.agent.afterToolCall;
  session.agent.afterToolCall = async (call, signal) => {
    const after = await afterToolCall?.(call, signal);
    if (!abortRequested && !signal?.aborted && outputReviewBoundary?.canFinish({...call,
      result: {...call.result, details: after?.details ?? call.result.details}, isError: after?.isError ?? call.isError})
        && !result.value().tool_results.some(event => event.isError !== false)) {
      reviewSettled = true;
      return {...after, terminate:true};
    }
    return after;
  };
}
let authorizationRefusal = false;
function finalResult() {
  const collected = result.value();
  if (failure) return {...collected, status:"failed", answer:"", failure:failure.message, failure_cause:failure.cause};
  if (authorizationRefusal) return {...collected, status:"settled",
    answer:"服务端核实素材路径超出本次授权范围，未保存这次修改。请选择已授权素材，或完成授权并重新扫描后再继续。"};
  if (reviewSettled && outputReviewBoundary && collected.status === "settled" && !abortRequested) {
    return {...collected, answer:"已抽查当前成片的实际画面。请在作品中查看采样结果和检查范围。"};
  }
  const source = lastContextSource(opened.sessionManager);
  if (collected.status !== "settled" || !source || source.id === beforeSource) return collected;
  const attempt = collected.model_attempts.findLast(row => row.status === "succeeded");
  return { ...collected, context_source_entry_id: source.id,
    ...(attempt?.model === source.message.model && attempt.provider_usage?.totalTokens > 0
      ? { context_source_connection: attempt.connection } : {}) };
}
session.subscribe(event => {
  const observed = Number.isFinite(event.timestamp) ? event : {...event,timestamp:Date.now()};
  if (observed.type === "turn_start") reviewSettled = false;
  result.observe(observed);
  // The original turn's intent receipt is recorded by the business handler.
  // Keep this internal tool row out of the conversation without delaying assistant text.
  if (!(input.referencedShot === true && observed.toolName === "record_input_understanding")) {
    emit(observed.type === 'compaction_start'
      ? {...observed,contextUsage:session.getContextUsage()} : observed);
  }
  const failure = observed.result?.details?.failure;
  if (observed.type === "tool_execution_end" && observed.isError && failure?.error === "server_error") {
    stopOnBusinessFailure();
  }
  if (!abortRequested && observed.type === "tool_execution_end" && observed.toolName === "apply_typed_edit"
      && observed.isError && failure?.error === "edit_media_authorization_rejected"
      && failure.submission_effect === "rejected"
      && ["asset_outside_authorized_root", "media_reference_outside_authorized_root"].includes(failure.reason_code)) {
    authorizationRefusal = true;
    void abortSession();
  }
});
try {
  try {
    if (abortRequested) await abortSession();
    else await session.prompt(input.message, { source: "rpc" });
    if (inputExtension.getFailure()) throw inputExtension.getFailure();
    const settled = result.value();
    const continuationState = {
      policy: input.continuationPolicy,
      inputEnabled: input.inputEnabled === true,
      abortRequested,
      consumedInputId: inputExtension.getLastConsumedInputId(),
      inputFailure: inputExtension.getFailure(),
      toolResults: settled.tool_results,
      continuationAttempted,
    };
    const home = homeEvidenceContinuationDecision(continuationState);
    const outputReview = outputReviewContinuationMessage({
      ...continuationState, settled: settled.status === "settled", answer: settled.answer,
    });
    if (!abortRequested && (home.run || outputReview)) {
      continuationAttempted = true;
      const customType = home.run ? "home_evidence_continuation" : "final_output_review_continuation";
      if (outputReview) outputReviewBoundary = createOutputReviewBoundary(input.continuationPolicy.output);
      await session.sendCustomMessage({
        customType,
        content: home.run ? homeEvidenceContinuationMessage(home.candidateCount) : outputReview,
        display: false,
        details: {kind: customType, max_turns: 1, ...(home.run ? {candidate_count: home.candidateCount} : {})},
      }, { triggerTurn: true });
      if (inputExtension.getFailure()) throw inputExtension.getFailure();
    }
  } catch (error) {
    if (!authorizationRefusal && !failure) {
      emit({...result.value(), status: "failed", input_id: inputExtension.getLastConsumedInputId() ?? originalInputId});
      throw error;
    }
  }
  emit({...finalResult(),input_id:inputExtension.getLastConsumedInputId() ?? originalInputId});
  if (failure) process.exitCode = 1;
} finally {
  if (abortRun) await abortRun;
  session.dispose();
  lines.close();
}
}
}
