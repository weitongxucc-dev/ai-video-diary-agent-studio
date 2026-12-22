import type {ActionSource, BusinessRequest, ToolRegistrar} from './contracts.ts';
import {typedRequestId} from './request-identity.ts';
import {BusinessRequestError, BusinessResultUnknown, RequestNotSubmitted} from './transport.ts';
import {evidenceCoordinatesKey, evidenceReference, type EvidenceCoordinates, type EvidenceCutReader} from '../materials/evidence-cuts.ts';

const deliveryIntents = ['render_adopted', 'pending_edits', 'save_only'] as const;
type DeliveryIntent = (typeof deliveryIntents)[number];
const deliveryIntentParam = {type: 'string', enum: [...deliveryIntents], description:
  '按原用户完整委托填写。render_adopted：用户明确要出片，已采用粗剪即为要出片的内容，无额外待做编辑。pending_edits：仍有用户要求的字幕、图层或其他修改待执行，完成后按原委托决定是否出片。save_only：用户明确只保存作品或暂不出片。意图不明确时省略。'};

type EvidenceCut = EvidenceCoordinates & {preserve_audio: boolean; reason: string; minimum_end_ms?: number};

type EvidenceReferenceCut = Pick<EvidenceCut, 'preserve_audio' | 'reason'> & {evidence_ref: string; lock_end?: boolean};
type EvidenceSelection = {
  name: string; aspect_ratio: string; cuts: (EvidenceCut | EvidenceReferenceCut)[];
  duration_range_seconds?: [number, number] | null;
  delivery_intent?: DeliveryIntent;
};
type ResolvedEvidenceSelection = Omit<EvidenceSelection, 'cuts'> & {cuts: EvidenceCut[]};

function evidenceCutKey(params: EvidenceSelection) {
  return JSON.stringify(['evidence', params.name, params.aspect_ratio, params.duration_range_seconds ?? null,
    params.delivery_intent ?? null, params.cuts.map(cut =>
      'evidence_ref' in cut ? [cut.evidence_ref, cut.preserve_audio, cut.reason, cut.lock_end === true]
        : [...evidenceCoordinatesKey(cut), cut.preserve_audio, cut.reason, cut.minimum_end_ms ?? null])]);
}

function requireFeasibleEvidenceDuration(params: ResolvedEvidenceSelection, requestId: string) {
  const reject = (reason: string, repair_action: string) => {
    throw new RequestNotSubmitted(reason, {reason, error: 'source_duration_mismatch', stage: 'source_creation',
      submission_effect: 'not_submitted', request_id: requestId, repair_action});
  };
  let totalMs = 0, flexibleMs = 0;
  for (const cut of params.cuts) {
    if (!Number.isSafeInteger(cut.start_ms) || !Number.isSafeInteger(cut.end_ms) || cut.start_ms < 0 || cut.end_ms <= cut.start_ms)
      reject('明确区间须使用有效的整数毫秒。', '直接引用 find_evidence_cuts 返回的 evidence_ref，或原样复制其整数毫秒区间。');
    totalMs += cut.end_ms - cut.start_ms;
    if (cut.minimum_end_ms === undefined) continue;
    if (cut.preserve_audio || !Number.isSafeInteger(cut.minimum_end_ms)
        || cut.minimum_end_ms < cut.start_ms + 34 || cut.minimum_end_ms > cut.end_ms)
      reject('自动缩短只能用于静音镜头，最早结束点须在原建议内并至少保留一帧。',
        '核对已读证据，在确有可省略末尾的静音镜头填写 minimum_end_ms；其他镜头不填。');
    flexibleMs += cut.end_ms - cut.minimum_end_ms;
  }
  if (!params.duration_range_seconds) return;
  const [lower, upper] = params.duration_range_seconds;
  const seconds = totalMs / 1000;
  const reason = `所选片段合计 ${seconds} 秒，超出约定 ${lower}–${upper} 秒。`;
  if (seconds < lower)
    reject(reason, '从已回读的证据重新选取足够的画面区间，用同一委托重试。不能自动延长原声或画面。');
  if ((totalMs - flexibleMs) / 1000 > upper) {
    const excessMs = Math.ceil((seconds - upper) * 1000 - 1e-9);
    reject(reason, `需缩短至少 ${excessMs} 毫秒。检查所选 evidence_ref 和必要片尾；若无足够可裁余量，重新选择已读片段。明确自订静音区间时可填写有证据支持的 minimum_end_ms。`);
  }
}

export function registerSourceTasks(pi: ToolRegistrar, {request, readActionSource, evidenceCuts, taskId, hasPreview = () => false, markPreview = () => {}}: {
  request: BusinessRequest; readActionSource: () => ActionSource; taskId?: string;
  evidenceCuts: EvidenceCutReader;
  hasPreview?: () => boolean; markPreview?: () => void;
}) {
  const attempts = new Map<string, {paramsKey: string; payload: Promise<Record<string, unknown>>}>();
  function locator() {
    const source = readActionSource();
    if (taskId || !source.turnId) throw new Error('原片新建只用于真实首页输入，已有作品请沿原任务修改');
    return {turnId: source.turnId, input: source.inputId ?? source.turnId,
      requestId: typedRequestId(undefined, source.turnId, `source-task:${source.inputId ?? source.turnId}`)};
  }
  const render = (receipt: any) => {
    const delivery = receipt.delivery_intent === 'render_adopted' ? '宿主会核对原委托与已采用版本，再走正式出片和质检。'
      : receipt.delivery_intent === 'pending_edits' ? '宿主会把完整原委托接续到该作品，先执行已要求的修改，再按原委托处理出片。'
      : receipt.delivery_intent === 'save_only' ? '向用户回报作品已保存。原委托要求暂不出片。'
      : '宿主会把原要求接续到该作品，后续按原委托和设备许可执行。';
    const details = {kind: 'source_task_created', receipt,
      instruction: `原片作品已持久保存。首页本回合回报此回执后结束。${delivery} 当前回执只证明已保存的作品与时间线。`};
    return {content: [{type: 'text', text: JSON.stringify(details)}], details};
  };
  async function submit(original: ReturnType<typeof locator>, payload: Record<string, unknown>) {
    if (locator().input !== original.input) throw new Error('用户输入已变化，没有提交旧原片请求');
    try {
      markPreview();
      const receipt = await request(`/api/source-tasks?assistant_turn_id=${encodeURIComponent(original.turnId)}`,
        {method: 'POST', body: JSON.stringify(payload)});
      const result = render(receipt);
      // Pi stops only if every tool in this batch can finish. The host still
      // verifies the adoption and owns any subsequent render, not this tool.
      if (receipt.status === 'created' && receipt.request_id === original.requestId
          && receipt.task_id && receipt.timeline_version_id && receipt.plan_id
          && receipt.delivery_intent === payload.delivery_intent
          && (receipt.delivery_intent === 'render_adopted' || receipt.delivery_intent === 'save_only')
          && locator().input === original.input) {
        return {...result, terminate: true};
      }
      return result;
    } catch (error) {
      if (error instanceof BusinessRequestError || error instanceof RequestNotSubmitted) throw error;
      throw new BusinessResultUnknown({error: 'source_task_result_unknown', stage: 'source_creation',
        submission_effect: 'unknown', request_id: original.requestId, query_url: `/api/source-tasks/${original.requestId}`,
        reason: '原片创建结果待核对，保留原请求；不能另建作品冒充重试。', repair_action: '调用read_source_task核对原回执。'});
    }
  }
  function resolveEvidenceCuts(params: EvidenceSelection, original: ReturnType<typeof locator>, saved?: EvidenceCut[]) {
    return params.cuts.map((cut, index): EvidenceCut => {
      if (!('evidence_ref' in cut)) return cut;
      const frozen = saved?.[index];
      if (frozen && evidenceReference(frozen) === cut.evidence_ref
          && frozen.preserve_audio === cut.preserve_audio && frozen.reason === cut.reason
          && (cut.preserve_audio || (cut.lock_end === true) === (frozen.minimum_end_ms === frozen.end_ms)))
        return frozen;
      if (saved) throw new Error('原片请求已有持久输入，不能改绑证据段或片尾约定；先查询原回执');
      const read = evidenceCuts.lookup(original.turnId, original.input, cut.evidence_ref);
      if (!read) {
        const reason = '本轮未回读所选证据段，原片任务未提交。';
        throw new RequestNotSubmitted(reason, {reason, error: 'source_evidence_reference_unavailable',
          stage: 'source_creation', submission_effect: 'not_submitted', request_id: original.requestId,
          repair_action: '调用 find_evidence_cuts 回读本轮候选，再提交其中的 evidence_ref。'});
      }
      const minimumEnd = cut.preserve_audio ? undefined : cut.lock_end ? read.coordinates.end_ms : read.safeEndMs;
      return {...read.coordinates, preserve_audio: cut.preserve_audio, reason: cut.reason,
        ...(minimumEnd === undefined ? {} : {minimum_end_ms: minimumEnd})};
    });
  }
  pi.registerTool({name: 'find_evidence_cuts', label: '检索原片选段证据',
    description: '自主原片粗剪优先使用。检索少量候选并从正式素材时间证据回读固定片段。优先展示不同资产，再补充其他区间。匹配度和片段描述用于比较，不代表选用；不创建、不改写素材。',
    parameters: {type: 'object', properties: {query: {type: 'string', minLength: 1, maxLength: 120}},
      required: ['query'], additionalProperties: false},
    execute: async (_id: string, params: {query: string}) => {
      const search = evidenceCuts.forCurrentInput();
      const details = await search(params.query);
      return {content: [{type: 'text', text: JSON.stringify(details)}], details};
    }});
  pi.registerTool({name: 'read_source_task', label: '核对原片任务',
    description: '回读本轮原片创建的固定请求；未知结果先查这里，不换请求身份重建作品。404仅表示当前尚无已提交回执。',
    parameters: {type: 'object', properties: {request_id: {type: 'string', format: 'uuid',
      description: '原失败或回执里的固定UUID；用户已追加输入或重启后仍使用原值。'}}, additionalProperties: false},
    execute: async (_id: string, params: {request_id?: string} = {}) => {
      const requestId = params.request_id ?? locator().requestId;
      try { return render(await request(`/api/source-tasks/${encodeURIComponent(requestId)}`)); }
      catch (error) {
        if (!(error instanceof BusinessRequestError) || error.httpStatus !== 404) throw error;
        const details = {request_id: requestId, status: 'not_found',
          instruction: '尚未查到原回执；若要续交，沿本轮同请求与原参数，不能换ID。'};
        return {content: [{type: 'text', text: JSON.stringify(details)}], details};
      }
    }});
  pi.registerTool({name: 'create_source_task', label: '从原片创建作品',
    description: '用户要求用已导入视频继续剪辑时，先回读固定引用。一个原片区间按 source_window 的毫秒起止换算成秒。同一已就绪原片有多个固定区间，且用户要求依引用顺序剪接时，传最早起点、最晚终点和统一 preserve_audio，宿主按固定引用顺序只采用各区间，间隔不入片。不得混用不同资产、版本或保留原声设置。单区间可核对实际场景检查点。整片不传区间则使用实际完整时长；保留原声无需生成声音。只讨论不创建，已有任务不可另建；未知先read_source_task。',
    parameters: {type: 'object', properties: {
      asset_id: {type: 'string', minLength: 1}, name: {type: 'string', minLength: 1, maxLength: 200},
      aspect_ratio: {type: 'string', enum: ['9:16', '16:9', '1:1']}, preserve_audio: {type: 'boolean'},
      source_start_seconds: {type: 'number', minimum: 0}, source_end_seconds: {type: 'number', exclusiveMinimum: 0},
      delivery_intent: deliveryIntentParam,
    }, required: ['asset_id', 'name', 'aspect_ratio', 'preserve_audio'], additionalProperties: false},
    execute: async (_id: string, params: {asset_id: string; name: string; aspect_ratio: string; preserve_audio: boolean;
      source_start_seconds?: number; source_end_seconds?: number; delivery_intent?: DeliveryIntent}) => {
      const original = locator();
      const paramsKey = JSON.stringify([params.asset_id, params.name, params.aspect_ratio, params.preserve_audio,
        params.source_start_seconds ?? 0, params.source_end_seconds ?? null, params.delivery_intent ?? null]);
      let attempt = attempts.get(original.input);
      if (attempt && attempt.paramsKey !== paramsKey) throw new Error('原片请求已绑定原参数，先查询原结果，不能用同UUID改绑另一区间或要求');
      if (hasPreview() && !attempt) throw new Error('本轮已有新建或修改动作，先核对原结果，未另建原片任务');
      if (!attempt) {
        attempt = {paramsKey, payload: (async () => {
          const frozen = await request(`/api/source-tasks/${original.requestId}/input`);
          if (frozen !== null) {
            const saved = frozen.payload;
            if (saved.request_id !== original.requestId || saved.asset_id !== params.asset_id || saved.name !== params.name
                || saved.aspect_ratio !== params.aspect_ratio || saved.preserve_audio !== params.preserve_audio
                || (saved.delivery_intent ?? null) !== (params.delivery_intent ?? null)
                || saved.source_start_seconds !== (params.source_start_seconds ?? 0)
                || params.source_end_seconds !== undefined && saved.source_end_seconds !== params.source_end_seconds)
              throw new Error('原片请求已有持久输入，不能改绑新的参数；先查询原回执');
            return saved;
          }
          const asset = await request(`/api/production/materials/${encodeURIComponent(params.asset_id)}`);
          if (locator().input !== original.input) throw new Error('用户输入已变化，没有创建原片任务');
          const end = params.source_end_seconds ?? asset.duration_seconds;
          if (asset.media_type !== 'video' || !Number.isFinite(end) || end <= 0)
            throw new Error('原视频实际时长不可用，未猜测区间或创建任务');
          return {...params, request_id: original.requestId, expected_asset_updated_at: asset.updated_at,
            source_start_seconds: params.source_start_seconds ?? 0, source_end_seconds: end};
        })()};
        attempts.set(original.input, attempt);
      }
      let payload;
      try { payload = await attempt.payload; }
      catch (error) { if (attempts.get(original.input) === attempt) attempts.delete(original.input); throw error; }
      return submit(original, payload);
    }});

  pi.registerTool({name: 'create_evidence_source_task', label: '按证据选片建作品',
    description: '首页明确委托自主选片时使用。按成片顺序直接传本轮已回读片段的 evidence_ref、preserve_audio 和 reason，无须重填版本或换算时间。整段纯画面只有超时且末样本后有余量时自动裁尾；片尾必要时填 lock_end。需要自订子区间才填写完整来源与整数毫秒坐标。用户已固定区间时使用 create_source_task。结果未知先 read_source_task。',
    parameters: {type: 'object', properties: {
      name: {type: 'string', minLength: 1, maxLength: 200},
      aspect_ratio: {type: 'string', enum: ['9:16', '16:9', '1:1']},
      delivery_intent: deliveryIntentParam,
      duration_range_seconds: {type: ['array', 'null'], minItems: 2, maxItems: 2, items: {type: 'number', exclusiveMinimum: 0},
        description: '用户明确要求的总时长上下限（秒）。原样填写这次明确给出的范围；未指定范围时传 null。'},
      cuts: {type: 'array', minItems: 1, maxItems: 12, items: {oneOf: [{type: 'object', properties: {
        evidence_ref: {type: 'string', minLength: 1, description: '取自本轮 find_evidence_cuts 的 candidates，或 search_material_library 的 segment_evidence.candidates。'},
        preserve_audio: {type: 'boolean'}, reason: {type: 'string', minLength: 1, maxLength: 500},
        lock_end: {type: 'boolean', description: '仅片尾对表达必不可少时填 true，否则省略。保留原声的镜头自动锁定。'},
      }, required: ['evidence_ref', 'preserve_audio', 'reason'], additionalProperties: false}, {type: 'object', properties: {
        asset_id: {type: 'string', minLength: 1}, expected_asset_updated_at: {type: 'string', minLength: 1},
        segment_id: {type: 'string', minLength: 1}, segment_version: {type: 'integer', minimum: 1},
        start_ms: {type: 'integer', minimum: 0}, end_ms: {type: 'integer', minimum: 1},
        preserve_audio: {type: 'boolean'}, reason: {type: 'string', minLength: 1, maxLength: 500},
        minimum_end_ms: {type: 'integer', minimum: 1,
          description: '仅静音镜头可填。根据已读证据确定的最早可用结束点（毫秒），须保留必须画面和原区间内的时间证据。省略表示此镜头不能自动缩短。'},
      }, required: ['asset_id', 'expected_asset_updated_at', 'segment_id', 'segment_version', 'start_ms',
        'end_ms', 'preserve_audio', 'reason'], additionalProperties: false}]}},
    }, required: ['name', 'aspect_ratio', 'cuts', 'duration_range_seconds'], additionalProperties: false},
    execute: async (_id: string, params: EvidenceSelection) => {
      const original = locator();
      const paramsKey = evidenceCutKey(params);
      let attempt = attempts.get(original.input);
      if (attempt && attempt.paramsKey !== paramsKey)
        throw new Error('原片请求已绑定原参数，不能改绑其他资产或区间');
      if (hasPreview() && !attempt) throw new Error('本轮已有新建或修改动作，先核对原结果，未另建原片任务');
      if (!attempt) {
        attempt = {paramsKey, payload: (async () => {
          const saved = await request(`/api/source-tasks/${original.requestId}/input`);
          if (saved === null) {
            const proposal = {...params, cuts: resolveEvidenceCuts(params, original)};
            requireFeasibleEvidenceDuration(proposal, original.requestId);
            return {...proposal, request_id: original.requestId};
          }
          const payload = saved.payload;
          if (payload.request_id !== original.requestId || !Array.isArray(payload.cuts)
              || evidenceCutKey(payload) !== evidenceCutKey({...params, cuts: resolveEvidenceCuts(params, original, payload.cuts)}))
            throw new Error('原片请求已有持久输入，不能改绑新的参数；先查询原回执');
          return payload;
        })()};
        attempts.set(original.input, attempt);
      }
      let payload;
      try { payload = await attempt.payload; }
      catch (error) { if (attempts.get(original.input) === attempt) attempts.delete(original.input); throw error; }
      return submit(original, payload);
    }});
}
