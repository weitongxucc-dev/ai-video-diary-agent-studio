import type {BusinessRequest, ToolRegistrar, ActionSource} from './contracts.ts';
import {BusinessRequestError, BusinessResultUnknown, RequestNotSubmitted} from './transport.ts';
import {boundedText} from '../task_facts.ts';
import {compareObservationFrames, type ObservationComparison} from './observation-comparison.ts';

export function registerObservationTools(pi: ToolRegistrar, {request, taskId, verifyTaskVersion, readActionSource, typedRequestId}: {
  request: BusinessRequest; taskId: string | undefined; verifyTaskVersion: (workspace: any) => void; readActionSource: () => ActionSource; typedRequestId: (turn: string, call: string) => string;
}) {
    pi.registerTool({
      name: "read_task_observations", label: "读取实际结果检查",
      description: "不传参时读取当前任务的技术检查、输出样本及版本/摘要。若目标来源图还未找到且有 next_source_after，原值传给 source_after 续读登记的来源图。font_query=installed 可按字体名称前缀查询本机可用字体，font_query=coverage 需要 family 和 text，检查指定字面的字符映射。映射不能证明实际画面易读。对照两次观察时，使用 comparison 指定原作业、同一对象和实际时间线时点。版本的先后由已记录的版本序号决定。",
      promptGuidelines: [
        "对照报告仅引用 comparison 给出的同一对象和实际时间线帧。写出对象、实际秒数、版本关系、预览或成片身份、各自产物及采样帧摘要，分别表述每侧测量和差值方向，再交代未检查的范围。",
        "comparison 为 unavailable 时说明缺少哪一侧的同对象同刻证据。跨镜头亮度和请求采样时点不能代替真实解码帧。",
      ],
      parameters: {type: "object", properties: {
        source_after: {type: "string", minLength: 1, maxLength: 120},
        font_query: {enum: ["installed", "coverage"]},
        family: {type: "string", maxLength: 120}, text: {type: "string", maxLength: 4000},
        prefix: {type: "string", maxLength: 120}, offset: {type: "integer", minimum: 0},
        comparison: {type: "object", properties: {
          before_job_id: {type: "string", minLength: 1, maxLength: 120},
          after_job_id: {type: "string", minLength: 1, maxLength: 120},
          object_ref: {type: "string", minLength: 1, maxLength: 180},
          timeline_timestamp_seconds: {type: "number", minimum: 0},
        }, required: ["before_job_id", "after_job_id", "object_ref", "timeline_timestamp_seconds"], additionalProperties: false},
      }, additionalProperties: false},
      execute: async (_id: string, params: {comparison?: ObservationComparison; font_query?: string; source_after?: string;
        family?: string; text?: string; prefix?: string; offset?: number}) => {
        const {comparison: selection, ...fields} = params ?? {};
        if ((selection && Object.keys(fields).length) ||
            (fields.source_after !== undefined && Object.keys(fields).length > 1))
          throw new Error("同一次只读查询请选择画面对比、来源续读或字体检查。");
        const query = new URLSearchParams(Object.entries(fields).map(([name, value]) => [name, String(value)]));
        if (selection) {
          query.append("observation_job_id", selection.before_job_id);
          query.append("observation_job_id", selection.after_job_id);
        }
        const search = query.size ? `?${query}` : "";
        try {
          const details = await request(`/api/creation-tasks/${encodeURIComponent(taskId!)}/observations${search}`);
          if (details.task_id !== taskId) throw new Error("结果观察不属于当前任务");
          if (selection) {
            const comparison = compareObservationFrames(details, selection);
            return {content: [{type: "text", text: JSON.stringify(comparison)}],
              details: {...details, comparison, comparison_job_ids: [selection.before_job_id, selection.after_job_id]}};
          }
          return {content: [{type: "text", text: JSON.stringify(details)}], details};
        } catch (error) {
          const mode = query.get("font_query");
          const sourcePage = query.has("source_after");
          if ((!sourcePage && mode !== "installed" && mode !== "coverage") ||
              !(error instanceof BusinessRequestError || error instanceof BusinessResultUnknown ||
                error instanceof RequestNotSubmitted)) throw error;
          const details = {task_id: taskId,
            ...(sourcePage ? {kind: "observation_source_targets"} : {font_query: mode}),
            failure: error.businessFailure ?? {reason: boundedText(error.message, 240)}};
          return {isError: true, content: [{type: "text", text: JSON.stringify(details)}], details};
        }
      },
    });
    const qualityRoot = `/api/creation-tasks/${encodeURIComponent(taskId!)}/quality-check`;
    type QualityPair = {job_id: string; failed_request_id: string};
    const qualityParameters = {type: "object", properties: {
      job_id: {type: "string", minLength: 1}, failed_request_id: {type: "string", minLength: 1},
    }, required: ["job_id", "failed_request_id"], additionalProperties: false};
    const originalQuality = async (pair: QualityPair) => {
      const result = await request(`${qualityRoot}/continuation?job_id=${encodeURIComponent(pair.job_id)}&failed_request_id=${encodeURIComponent(pair.failed_request_id)}`);
      if (result.job_id !== pair.job_id || result.failed_request_id !== pair.failed_request_id
          || !["recorded", "unknown"].includes(result.status)
          || (result.status === "recorded" && (!result.receipt?.request_id || result.receipt.job_id !== pair.job_id))
          || (result.status === "unknown" && result.receipt != null))
        throw new Error("原质检续作回执身份不一致");
      if (result.status === "recorded" && uncertainQuality?.job_id === pair.job_id
          && uncertainQuality.failed_request_id === pair.failed_request_id)
        uncertainQuality = null;
      return result;
    };
    const qualityDetails = (pair: QualityPair, status: string, receipt: any = null) => ({
      kind: "quality_continuation", task_id: taskId, ...pair, status, receipt,
    });
    const qualityResult = (details: any, isError = false) => ({
      ...(isError ? {isError: true} : {}), content: [{type: "text", text: JSON.stringify(details)}], details,
    });
    let uncertainQuality: QualityPair | null = null;
    pi.registerTool({
      name: "read_task_quality_check", label: "读取原成片质检",
      description: "只读当前成片质检和原失败阶段continuation。stale为历史，can_request只是条件声明，不代表已获设备许可；不启动检查、不外发媒体。",
      parameters: {type: "object", properties: {}, additionalProperties: false},
      execute: async () => {
        const details = await request(qualityRoot);
        return {content: [{type: "text", text: JSON.stringify(details)}], details};
      },
    });
    pi.registerTool({
      name: "read_task_quality_continuation", label: "查询原质检续作回执",
      description: "仅查询原job_id/failed_request_id对应的后继回执。unknown不表示未提交，继续只读核对，不能换前驱或另建观察Job。recorded仅表示已受理，不是质检通过。",
      parameters: qualityParameters,
      execute: async (_id: string, pair: QualityPair) => {
        const original = await originalQuality(pair);
        return qualityResult(qualityDetails(pair, original.status, original.receipt));
      },
    });
    pi.registerTool({
      name: "continue_task_quality_check", label: "接续原失败质检阶段",
      description: "沿原Job及明确失败前驱接续有限质检，保留已成功前缀。先查原回执；新续检必须匹配当前HEAD和continuation。只接受原标识，不接受预算。回包未知后仅查原回执，不能重试或改用observe。排队不代表质检完成。",
      parameters: qualityParameters,
      execute: async (_id: string, pair: QualityPair) => {
        if (uncertainQuality) {
          const pending = uncertainQuality;
          const original = await originalQuality(pending);
          return qualityResult(qualityDetails(pending, original.status, original.receipt), original.status === "unknown");
        }
        const original = await originalQuality(pair);
        if (original.status === "recorded") return qualityResult(qualityDetails(pair, original.status, original.receipt));
        const task = await request(`/api/creation-tasks/${encodeURIComponent(taskId!)}`);
        if (task.task?.id !== taskId) throw new Error("任务响应身份不一致");
        verifyTaskVersion(task);
        const facts = await request(qualityRoot);
        if (!facts.continuation?.can_request || facts.continuation.job_id !== pair.job_id
            || facts.continuation.failed_request_id !== pair.failed_request_id)
          throw new Error("当前质检没有匹配的可续作失败阶段；先读取原结果");
        uncertainQuality = {...pair};
        try {
          const receipt = await request(`${qualityRoot}/continue`, {method: "POST", body: JSON.stringify(pair)});
          if (receipt.job_id !== pair.job_id || !receipt.request_id || !receipt.check_id)
            throw new Error("续检未返回匹配的原Job回执；先查询原前驱");
          uncertainQuality = null;
          return qualityResult(qualityDetails(pair, "recorded", receipt));
        } catch (error) {
          const rejected = error instanceof BusinessRequestError && error.httpStatus < 500;
          const notSubmitted = error instanceof RequestNotSubmitted;
          if (rejected || notSubmitted) uncertainQuality = null;
          return qualityResult({...qualityDetails(pair, notSubmitted ? "not_submitted" : rejected ? "rejected" : "unknown"),
            failure_reason: boundedText(error instanceof Error ? error.message : String(error), 500)}, true);
        }
      },
    });
    const observationAttempts = new Set<string>();
    let observationBlocked = false;
    pi.registerTool({
      name: "observe_task_output", label: "检查实际输出",
      description: "沿当前成员/版本及设备许可安排一次实际输出检查。final检查当前成片；media_job仅检查本任务已成功登记的指定artifact_id。最多3个本地画面采样，返回技术测量及可用OCR；语义/听感无能力时明确unavailable。原委托分别要求来源图、预览或成片时，从read_task_observations.targets按角色取原ID并逐项核对回执；成片采样不能证明检查过来源图或预览。排队不是已观察，结果通过read_task_media_job回读；未知先按原请求查询，不重提交。",
      parameters: {type: "object", properties: {
        target: {oneOf: [
          {type: "object", properties: {kind: {const: "final"}}, required: ["kind"], additionalProperties: false},
          {type: "object", properties: {kind: {const: "media_job"}, job_id: {type: "string", minLength: 1, maxLength: 120},
            artifact_id: {type: "string", minLength: 1, maxLength: 120}}, required: ["kind", "job_id", "artifact_id"], additionalProperties: false},
        ]}, sample_times_seconds: {type: "array", maxItems: 3, items: {type: "number", minimum: 0}},
      }, required: ["target"], additionalProperties: false},
      execute: async (id: string, params: {target: {kind: "final"} | {kind: "media_job"; job_id: string; artifact_id: string}; sample_times_seconds?: number[]}) => {
        const signature = JSON.stringify([params.target.kind,
          params.target.kind === "media_job" ? params.target.job_id : null,
          params.target.kind === "media_job" ? params.target.artifact_id : null,
          params.sample_times_seconds?.length ? params.sample_times_seconds : null]);
        if (observationBlocked || observationAttempts.has(signature))
          throw new Error("本轮观察尚待核验或已提交相同观察；请回读原请求与实际结果，不重复提交");
        const task = await request(`/api/creation-tasks/${encodeURIComponent(taskId!)}`);
        if (task.task?.id !== taskId) throw new Error("任务响应身份不一致");
        // Observe the currently registered output, including one just produced
        // by this turn. Editing keeps its original selection and version gate.
        const turn = readActionSource().turnId;
        if (!turn) throw new Error("观察缺少宿主绑定的真实轮次，未提交操作");
        const requestId = typedRequestId(turn, id);
        const query = `/api/creation-tasks/${encodeURIComponent(taskId!)}/assistant/edit-requests/${requestId}?phase=observation`;
        observationAttempts.add(signature);
        let details: any;
        try {
          const media_job = await request(`/api/creation-tasks/${encodeURIComponent(taskId!)}/observations`, {method: "POST",
            body: JSON.stringify({...params, expected_timeline_version_id: task.task.current_timeline_version_id ?? null,
              expected_timeline_sequence: task.task.timeline_sequence, assistant_turn_id: turn, request_id: requestId})});
          if (!media_job.job_id || media_job.result_kind !== "observation") throw new Error("观察未返回可核验作业；请查原请求");
          details = {kind: "task_media_job", media_job: {...media_job, request_id: requestId, request_query_url: query},
            meaning: "这是实际输出检查作业；排队/运行未完成时不能声称已经检查。"};
        } catch (error) {
          const knownRejection = error instanceof BusinessRequestError && error.httpStatus < 500;
          observationBlocked = !(error instanceof BusinessRequestError && error.httpStatus === 422);
          details = {kind: "edit_request_status", task_id: taskId, request_id: requestId, query_url: query,
            phase: "observation", assistant_turn_id: turn, tool_call_id: id,
            base_version_id: task.task.current_timeline_version_id ?? null, base_sequence: task.task.timeline_sequence,
            status: error instanceof RequestNotSubmitted ? "not_submitted" : knownRejection ? "rejected" : "result_unknown",
            failure_reason: boundedText(error instanceof Error ? error.message : String(error), 500)};
          return {isError: true, content: [{type: "text", text: JSON.stringify(details)}], details};
        }
        return {content: [{type: "text", text: JSON.stringify(details)}], details};
      },
    });
    pi.registerTool({
      name: "read_task_observation_request", label: "查询原观察请求",
      description: "仅GET原phase=observation回执，不重POST、不换绑版本；recorded表示受理，须回读真实作业后才判断实际检查结果。",
      parameters: {type: "object", properties: {request_id: {type: "string", format: "uuid"}}, required: ["request_id"], additionalProperties: false},
      execute: async (_id: string, params: {request_id: string}) => {
        const query = `/api/creation-tasks/${encodeURIComponent(taskId!)}/assistant/edit-requests/${encodeURIComponent(params.request_id)}?phase=observation`;
        const receipt = await request(query);
        if (receipt.task_id !== taskId || receipt.request_id !== params.request_id || receipt.phase !== "observation") throw new Error("观察请求回执身份不一致");
        const details = receipt.status === "recorded" && receipt.result_status_code === 202
            && receipt.result?.result_kind === "observation" && receipt.result.job_id
          ? {kind: "task_media_job", task_id: taskId, request_id: receipt.request_id, media_job: receipt.result}
          : {kind: "edit_request_status", ...receipt, query_url: query};
        return {content: [{type: "text", text: JSON.stringify(details)}], details};
      },
    });
}
