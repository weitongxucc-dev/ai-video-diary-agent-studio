import type {TaskVersion,ActionSource} from './contracts.ts';
import {randomUUID} from 'node:crypto';
import type {EventEmitter} from 'node:events';

export type ScriptCandidateLocation = {
  candidate_section_index: number;
  candidate_field: "title" | "content" | "visual_prompt";
  candidate_fragment_index: number;
  candidate_field_digest: string;
};

export type ScriptReviewIssue = ScriptCandidateLocation & {
  error: "script_fact_unsupported" | "script_goal_conflict";
  reason_code: "unsupported_fact" | "goal_conflict";
  section_index: number;
  review_explanation: string;
};

export type ScriptDraftFailure = Partial<ScriptCandidateLocation> & {
  error: "script_review_invalid" | "script_fact_unsupported" | "script_goal_conflict";
  reason?: string;
  repair_action?: string;
  reason_code: string;
  section_index: number | null;
  retryable: boolean;
  review_issues?: ScriptReviewIssue[];
};

export function safeScriptCandidateLocation(value: any): ScriptCandidateLocation | undefined {
  if (!["script_fact_unsupported", "script_goal_conflict"].includes(value?.error)) return undefined;
  const section = value.candidate_section_index, field = value.candidate_field;
  const fragment = value.candidate_fragment_index, digest = value.candidate_field_digest;
  if (!Number.isSafeInteger(value.section_index) || value.section_index < 1
      || !Number.isSafeInteger(section) || section < 0
      || !["title", "content", "visual_prompt"].includes(field)
      || (section === 0 ? field !== "title" : section !== value.section_index)
      || !Number.isInteger(fragment) || fragment < 0
      || fragment > (field === "title" ? 0 : field === "visual_prompt" ? 4 : 19)
      || typeof digest !== "string" || !/^[a-f0-9]{64}$/.test(digest)) return undefined;
  return {candidate_section_index: section, candidate_field: field,
    candidate_fragment_index: fragment, candidate_field_digest: digest};
}

export type BusinessFailure = Record<string, string | number | boolean | null | ScriptReviewIssue[]> & {
  error: string; reason: string; repair_action: string;
  stage: string; submission_effect?: "not_submitted" | "rejected" | "unknown";
};

export function credentialSecrets(credentials: {authorization?: string; cookie?: string; localMemberToken?: string}): string[] {
  return Object.values(credentials).filter((value): value is string => !!value)
    .flatMap(value => [value, value.replace(/^Bearer\s+/i, ""), ...value.split(";").map(part => part.slice(part.indexOf("=") + 1).trim())]);
}

export function safeFailureText(value: unknown, secrets: string[] = []): string | undefined {
  if (typeof value !== "string") return undefined;
  let text = value;
  for (const secret of secrets.filter(Boolean)) text = text.replaceAll(secret, "[已隐藏]");
  text = text.replace(/\bBearer\s+\S+|\bsk-[A-Za-z0-9_-]+|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/gi, "[已隐藏]")
    .replace(/\b(?:authorization|cookie|api[_-]?key|token|secret|password)\s*[:=]\s*[^\s,;]+/gi, "[已隐藏]")
    .replace(/https?:\/\/[^\s）)；;]+|(?:[A-Za-z]:\\|\/(?!api\/)[A-Za-z0-9_.~-]+\/)[^\s）)；;]+/g, "[已隐藏]")
    .replace(/[\u0000-\u001f\u007f]/g, " ");
  return Array.from(text).slice(0, 500).join("");
}

export function safeScriptReviewIssues(value: any, secrets: string[] = []): ScriptReviewIssue[] | undefined {
  const issues = value?.review_issues;
  if (!["script_fact_unsupported", "script_goal_conflict"].includes(value?.error)
      || !Array.isArray(issues) || issues.length < 1) return undefined;
  const safe: ScriptReviewIssue[] = [];
  for (const issue of issues) {
    const location = safeScriptCandidateLocation(issue);
    if (!location || issue.reason_code !== (issue.error === "script_fact_unsupported" ? "unsupported_fact" : "goal_conflict")
        || typeof issue.review_explanation !== "string" || !issue.review_explanation.trim()
        || Array.from(issue.review_explanation).length > 300) continue;
    const explanation = safeFailureText(issue.review_explanation, secrets)!;
    safe.push({error: issue.error, reason_code: issue.reason_code, section_index: issue.section_index,
      ...location, review_explanation: Array.from(explanation).slice(0, 300).join("")});
  }
  if (!safe.length) return undefined;
  // Keep already-clean receipts stable through the existing runtime decorator.
  if (safe.length === issues.length && safe.every((item, index) => Object.keys(item).length === Object.keys(issues[index]).length
      && Object.entries(item).every(([key, value]) => issues[index][key] === value))) return issues;
  return safe;
}

// Only business locators and finite diagnostics cross into model input/events.
export function safeBusinessFailure(value: any, secrets: string[] = []): Partial<BusinessFailure> {
  const safe: Record<string, string | number | boolean | null | ScriptReviewIssue[]> = {};
  for (const key of ["reason", "impact", "repair_action"]) {
    const text = safeFailureText(value?.[key], secrets);
    if (text) safe[key] = text;
  }
  for (const key of ["error", "code", "stage", "object_type", "query_tool", "reason_code", "failure_category"])
    if (typeof value?.[key] === "string" && /^[a-z][a-z0-9_]{0,79}$/.test(value[key])) safe[key] = value[key];
  for (const key of ["request_id", "window_id", "current_window_id", "plan_id", "task_id", "object_id", "job_id"])
    if (typeof value?.[key] === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(value[key])
        && !secrets.some(secret => secret && value[key].includes(secret))) safe[key] = value[key];
  if (typeof value?.request_key === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.request_key))
    safe.request_key = value.request_key;
  for (const key of ["expected_revision", "current_revision"])
    if (Number.isSafeInteger(value?.[key]) && value[key] >= 0) safe[key] = value[key];
  for (const key of ["expected_input_fingerprint", "current_input_fingerprint"])
    if (typeof value?.[key] === "string" && /^[a-f0-9]{64}$/.test(value[key])) safe[key] = value[key];
  if (["not_submitted", "rejected", "unknown"].includes(value?.submission_effect)) safe.submission_effect = value.submission_effect;
  if (typeof value?.query_url === "string" && /^\/api\/(?:creation-requests|creation-tasks|source-tasks)\/[A-Za-z0-9_/-]{1,350}(?:\?phase=(?:apply|preview))?$/.test(value.query_url))
    safe.query_url = value.query_url;
  // Existing script-review consumers use these exact fields.
  if (typeof value?.retryable === "boolean") safe.retryable = value.retryable;
  if (value?.section_index === null || (Number.isSafeInteger(value?.section_index) && value.section_index >= 1))
    safe.section_index = value.section_index;
  Object.assign(safe, safeScriptCandidateLocation(value));
  const issues = safeScriptReviewIssues(value, secrets);
  if (issues) safe.review_issues = issues;
  for (const [key, text] of Object.entries(safe))
    if (typeof text === "string" && secrets.some(secret => secret && text.includes(secret))) delete safe[key];
  return safe;
}

const reviewReasons = new Set(["envelope", "length", "tool_finish", "tool_call_count", "tool_type", "tool_name",
  "tool_arguments", "tool_arguments_shape", "section_count", "section_shape", "index", "bool", "support_shape",
  "support_quote", "source_quote", "support_reference", "issue_shape", "issue_quote", "issue_reference", "issue_flags", "issue_count"]);

function scriptDraftFailure(detail: any, secrets: string[]): ScriptDraftFailure | undefined {
  const error = detail?.error;
  if (!["script_review_invalid", "script_fact_unsupported", "script_goal_conflict"].includes(error)) return undefined;
  const reason = detail.reason_code;
  const validReason = error === "script_review_invalid" ? reviewReasons.has(reason)
    : reason === (error === "script_fact_unsupported" ? "unsupported_fact" : "goal_conflict");
  const issues = safeScriptReviewIssues(detail, secrets);
  return {error, reason_code: validReason ? reason : "unavailable",
    ...(safeFailureText(detail.reason, secrets) ? {reason: safeFailureText(detail.reason, secrets)} : {}),
    ...(safeFailureText(detail.repair_action, secrets) ? {repair_action: safeFailureText(detail.repair_action, secrets)} : {}),
    section_index: Number.isSafeInteger(detail.section_index) && detail.section_index >= 1
      ? detail.section_index : null,
    retryable: detail.retryable === true, ...safeScriptCandidateLocation(detail), ...(issues ? {review_issues: issues} : {})};
}

export class BusinessRequestError extends Error {
  httpStatus: number;
  repairAction?: string;
  scriptFailure?: ScriptDraftFailure;
  businessFailure?: BusinessFailure;
  constructor(message: string, status: number, repairAction?: string, scriptFailure?: ScriptDraftFailure, businessFailure?: BusinessFailure) {
    super(message); this.httpStatus = status; this.repairAction = repairAction; this.scriptFailure = scriptFailure;
    this.businessFailure = businessFailure;
  }
}

export class RequestNotSubmitted extends Error {
  businessFailure?: BusinessFailure;
  constructor(message: string, failure?: BusinessFailure) {super(message); this.businessFailure = failure;}
}

export class BusinessResultUnknown extends Error {
  businessFailure: BusinessFailure;
  constructor(failure: BusinessFailure) {super(failure.reason); this.businessFailure = failure;}
}

export type AuthorizeWrite = (inputId: string | null, operation: string) => Promise<boolean>;
export type HostBusinessCall = (operation: string, arguments_: Record<string, any>, options: {
  callId: string; toolCallId?: string; signal: AbortSignal;
}) => Promise<{ok: boolean; value?: any; failure?: any}>;

// Only these existing task consumers can cross the background host boundary.
// Paths remain an internal tool implementation detail, never a host command.
function hostOperation(path: string, method: string, payload: any): {operation: string; arguments: Record<string, any>} | null {
  const [pathname, search = '', extra] = path.split('?');
  if (extra !== undefined) return null;
  const query = new URLSearchParams(search);
  const only = (...keys: string[]) => [...query.keys()].every(key => keys.includes(key) && query.getAll(key).length === 1);
  const result = (operation: string, args: Record<string, any> = {}) => ({operation, arguments: args});
  if (method === 'GET') {
    const knowledge = pathname.match(/^\/api\/assistant\/knowledge-references\/([^/]+)$/);
    if (knowledge && only('version', 'locator') && query.get('version'))
      return result('read_selected_knowledge', {knowledge_item_id: decodeURIComponent(knowledge[1]),
        version: query.get('version'), locator: query.get('locator')});
    if (pathname === '/api/creation-candidates/search' && only('q', 'limit_per_domain', 'task_id'))
      return result('search_creation_candidates', {query: query.get('q') || '',
        limit_per_domain: Number(query.get('limit_per_domain') || 5),
        ...(query.has('task_id') ? {task_id: query.get('task_id')} : {})});
    const candidate = pathname.match(/^\/api\/creation-candidates\/(material|knowledge|person|voice)\/([^/]+)$/);
    if (candidate && only('version', 'task_id') && query.get('version'))
      return result('read_creation_candidate', {domain: candidate[1], object_id: decodeURIComponent(candidate[2]),
        version: query.get('version'), ...(query.has('task_id') ? {task_id: query.get('task_id')} : {})});
    const trace = pathname.match(/^\/api\/assistant\/turns\/([^/]+)\/trace$/);
    if (trace && !search) return result('read_agent_run_trace', {assistant_turn_id: decodeURIComponent(trace[1])});
    if (pathname === '/api/video-templates' && !search) return result('read_video_templates');
    const template = pathname.match(/^\/api\/video-templates\/([^/]+)$/);
    if (template && only('version') && /^[1-9]\d*$/.test(query.get('version') || ''))
      return result('read_visual_template', {template_id:decodeURIComponent(template[1]),version:Number(query.get('version'))});
    if (pathname === '/api/assistant/memory' && !search) return result('read_creator_memory');
    if (pathname === '/api/media-script-tools/capabilities' && !search) return result('read_media_script_tool_capabilities');
    const evidence = pathname.match(/^\/api\/production\/materials\/([^/]+)\/evidence$/);
    if (evidence && only('kind','expected_updated_at','start_seconds','end_seconds','offset','limit')) {
      const args:Record<string,any> = {asset_id:decodeURIComponent(evidence[1])};
      for (const [key,value] of query) args[key]=['start_seconds','end_seconds','offset','limit'].includes(key)?Number(value):value;
      return result('read_material_evidence',args);
    }
    if (pathname === '/api/production/materials/search' && only('q', 'limit', 'purpose', 'include_eligibility'))
      return result('search_task_materials', {query: query.get('q') || '', limit: Number(query.get('limit') || 8),
        purpose: query.get('purpose') || 'manual', include_eligibility: query.get('include_eligibility') === 'true'});
    const material = pathname.match(/^\/api\/production\/materials\/([^/]+)$/);
    if (material && !search) return result('read_task_material', {asset_id: decodeURIComponent(material[1])});
  }
  if (pathname === '/api/device/resource-preparations' && method === 'POST' && !search
      && payload && typeof payload === 'object' && !Array.isArray(payload))
    return result('prepare_device_resources',{payload});
  if (pathname === '/api/video-templates' && method === 'POST' && !search)
    return result('save_visual_template',{payload});
  const templateVersion=pathname.match(/^\/api\/video-templates\/([^/]+)\/versions$/);
  if (templateVersion && method === 'POST' && !search)
    return result('update_visual_template',{template_id:decodeURIComponent(templateVersion[1]),payload});
  const preparation=pathname.match(/^\/api\/device\/resource-preparations\/([^/]+)(\/finalize)?$/);
  if (preparation && !search) {
    if (method==='GET' && !preparation[2]) return result('read_device_preparation',{request_id:decodeURIComponent(preparation[1])});
    if (method==='POST' && preparation[2]) return result('finalize_device_preparation',{request_id:decodeURIComponent(preparation[1])});
  }
  const task = pathname.match(/^\/api\/creation-tasks\/([^/]+)(.*)$/);
  if (!task) return null;
  const args = {task_id: decodeURIComponent(task[1])};
  const suffix = task[2];
  const resourceHistory=suffix.match(/^\/audio\/resources\/([^/]+)\/history$/);
  if(method==='GET'&&resourceHistory&&only('version')&&query.has('version'))return result('read_audio_resource_history',{...args,resource_id:decodeURIComponent(resourceHistory[1]),version:Number(query.get('version'))});
  const audioResourceRequest=suffix.match(/^\/audio\/resource-requests\/([^/]+)$/);
  if(method==='GET'&&audioResourceRequest&&!search)return result('read_audio_resource_request',{...args,request_id:decodeURIComponent(audioResourceRequest[1])});
  if (method === 'POST' && suffix === '/scripts/windows' && !search) return result('start_script_window',{...args,payload});
  const patchScriptSections=suffix.match(/^\/scripts\/([^/]+)\/sections$/);
  if (method === 'PATCH' && patchScriptSections && !search)
    return result('patch_script_sections',{...args,script_id:decodeURIComponent(patchScriptSections[1]),payload});
  const confirmSaved=suffix.match(/^\/scripts\/([^/]+)\/confirm-saved$/);
  if (method === 'POST' && confirmSaved && !search)
    return result('confirm_saved_script',{...args,script_id:decodeURIComponent(confirmSaved[1]),payload});
  if (method === 'GET') {
    const scriptWindowRequest=suffix.match(/^\/script-window-requests\/([^/]+)$/);
    if (scriptWindowRequest && query.has('operation') && only('operation','script_id','include_input'))
      return result('read_script_window_request',{...args,request_id:decodeURIComponent(scriptWindowRequest[1]),
        operation:query.get('operation'),...(query.has('script_id')?{script_id:query.get('script_id')}:{}),
        ...(query.has('include_input')?{include_input:query.get('include_input')==='true'?true:query.get('include_input')==='false'?false:query.get('include_input')}:{})});
    if (suffix === '/timeline/versions' && only('limit', 'before_sequence')) return result('read_timeline_history',
      {...args, limit: Number(query.get('limit') || 20), ...(query.has('before_sequence') ? {before_sequence: Number(query.get('before_sequence'))} : {})});
    const restoreRequest = suffix.match(/^\/timeline\/restore-requests\/([^/]+)$/);
    if (restoreRequest && !search) return result('read_timeline_restore_request', {...args, request_id: decodeURIComponent(restoreRequest[1])});
    if (suffix === '/segments' && only('offset', 'limit')) return result('read_narration_segments',
      {...args, offset: Number(query.get('offset') || 0), limit: Number(query.get('limit') || 24)});
    if (!suffix && !search) return result('read_task_workspace', args);
    const clipCandidates = suffix.match(/^\/montage\/clips\/([^/]+)\/candidates$/);
    if (clipCandidates && only('for_automation') && query.get('for_automation') === 'true')
      return result('read_clip_candidates', {...args, clip_id: decodeURIComponent(clipCandidates[1])});
    if (suffix === '/execution' && only('job_id')) return result('read_creation_execution',
      {...args, ...(query.has('job_id') ? {job_id: query.get('job_id')} : {})});
    const scriptSections = suffix.match(/^\/scripts\/([^/]+)\/sections$/);
    if (scriptSections && only('after_ordinal','limit','expected_updated_at')) {
      const ordinal = (name: string) => {
        const raw = query.get(name)!;
        return /^-?\d+$/.test(raw) && Number.isSafeInteger(Number(raw)) ? Number(raw) : raw;
      };
      return result('read_script_sections', {
        ...args, script_id:decodeURIComponent(scriptSections[1]),
        ...(query.has('after_ordinal') ? {after_ordinal:ordinal('after_ordinal')} : {}),
        ...(query.has('limit') ? {limit:ordinal('limit')} : {}),
        ...(query.has('expected_updated_at') ? {expected_updated_at:query.get('expected_updated_at')} : {}),
      });
    }
    if (suffix === '/quality-check/continuation' && only('job_id', 'failed_request_id')
        && query.has('job_id') && query.has('failed_request_id'))
      return result('read_task_quality_continuation', {...args,
        job_id: query.get('job_id'), failed_request_id: query.get('failed_request_id')});
    if (suffix === '/observations' && query.has('font_query') && only('font_query', 'family', 'text', 'prefix', 'offset')) {
      const {font_query: mode, ...fields} = Object.fromEntries(query);
      return result('read_task_observations', {...args, font_query: {mode, ...fields}});
    }
    if (suffix === '/observations' && query.size === 1 && query.has('source_after'))
      return result('read_task_observations', {...args, source_after: query.get('source_after')});
    if (suffix === '/observations' && query.size === 2 && query.getAll('observation_job_id').length === 2)
      return result('read_task_observations', {...args, observation_job_ids: query.getAll('observation_job_id')});
    const reads: Record<string, string> = {
      '/edit-controls': 'read_edit_control_context',
      '/execution/preview': 'read_creation_execution_preview',
      '/assistant/script-context': 'read_assistant_script_context',
      '/assistant/edit-capabilities': 'read_task_edit_capabilities',
      '/assistant/execution-capabilities': 'read_execution_capabilities',
      '/assistant/media-script-capabilities': 'read_media_script_capabilities',
      '/skills/compact-speech-document': 'build_compact_speech_document',
      '/observations': 'read_task_observations',
      '/quality-check': 'read_task_quality_check',
    };
    if (reads[suffix] && !search) return result(reads[suffix], args);
    const segmentContext=suffix.match(/^\/segments\/([^/]+)\/context$/);
    if (segmentContext && !search) return result('read_narration_segment_context',{...args,segment_id:decodeURIComponent(segmentContext[1])});
    const segmentSources=suffix.match(/^\/segments\/([^/]+)\/sources$/);
    if (segmentSources && only('offset','limit','text_offset','max_chars')) return result('read_narration_segment_sources',
      {...args,segment_id:decodeURIComponent(segmentSources[1]),offset:Number(query.get('offset')||0),limit:Number(query.get('limit')||8),
        text_offset:Number(query.get('text_offset')||0),max_chars:Number(query.get('max_chars')||3000)});
    const segmentRequest=suffix.match(/^\/segment-requests\/([^/]+)$/);
    if (segmentRequest && !search) return result('read_narration_revision',{...args,request_id:decodeURIComponent(segmentRequest[1])});
    const observationRequest = suffix.match(/^\/assistant\/edit-requests\/([^/]+)$/);
    if (observationRequest && only('phase') && query.get('phase') === 'observation')
      return result('read_task_observation_request', {...args, request_id: decodeURIComponent(observationRequest[1])});
    if (observationRequest && only('phase') && ['preview','apply'].includes(query.get('phase') || 'preview'))
      return result('read_task_edit_request', {...args, request_id: decodeURIComponent(observationRequest[1]), phase: query.get('phase') || 'preview'});
    const voiceRequest = suffix.match(/^\/narration\/voice\/requests\/([^/]+)$/);
    if (voiceRequest && !search) return result('read_narration_voice_request', {...args, request_id: decodeURIComponent(voiceRequest[1])});
    if (suffix === '/media-jobs' && only('cursor','limit')) return result('read_task_media_jobs',
      {...args, ...(query.has('cursor') ? {cursor:query.get('cursor')} : {}), limit:Number(query.get('limit') || 20)});
    const visualDecision=suffix.match(/^\/execution\/jobs\/([^/]+)\/sections\/([^/]+)\/visual-decision$/);
    if (visualDecision && only('offset','limit')) return result('read_segment_visual_decision', {...args,
      job_id:decodeURIComponent(visualDecision[1]),section_id:decodeURIComponent(visualDecision[2]),
      offset:Number(query.get('offset') || 0),limit:Number(query.get('limit') || 8)});
    const mediaJob = suffix.match(/^\/media-jobs\/([^/]+)$/);
    if (mediaJob && !search) return result('read_task_media_job', {...args, job_id: decodeURIComponent(mediaJob[1])});
  }
  if (method !== 'POST' || !payload || typeof payload !== 'object' || Array.isArray(payload)) return null;
  if(suffix==='/audio/resources'&&!search)return result('import_audio_resource',{...args,payload});
  if (['/execution/start', '/execution/resume'].includes(suffix) && only('assistant_turn_id'))
    return result(suffix.endsWith('/start') ? 'start_creation_execution' : 'resume_creation_execution',
      {...args, assistant_turn_id: query.get('assistant_turn_id'), payload});
  if (suffix === '/edits/exact/preview' && only('draft') && (!query.has('draft') || ['true','false'].includes(query.get('draft')!)))
    return result('preview_task_edit', {...args,payload,...(query.has('draft') ? {draft_only:query.get('draft') === 'true'} : {})});
  const selection = suffix.match(/^\/edits\/([^/]+)\/selection\/preview$/);
  if (selection && only('draft') && (!query.has('draft') || ['true','false'].includes(query.get('draft')!)))
    return result('preview_edit_selection', {...args, proposal_id:decodeURIComponent(selection[1]), payload,
      draft_only:query.get('draft') === 'true'});
  if (search) return null;
  if (suffix === '/skills/semantic-trim') return result('run_semantic_trim', {...args, payload});
  const discard = suffix.match(/^\/edits\/([^/]+)\/reject$/);
  if (discard) return result('discard_edit_proposal', {...args, proposal_id:decodeURIComponent(discard[1]), payload});
  if (suffix === '/timeline/undo' || suffix === '/timeline/redo') return result('restore_timeline',
    {...args, action: suffix.endsWith('/undo') ? 'undo' : 'redo', payload});
  const segmentResume = suffix.match(/^\/segment-requests\/([^/]+)\/resume$/);
  if (segmentResume) return result('resume_narration_revision', {...args,
    request_id: decodeURIComponent(segmentResume[1]), assistant_turn_id: payload.assistant_turn_id});
  const writes: Record<string, string> = {
    '/assistant/input-understanding':'record_input_understanding',
    '/assistant/narration-semantic-review':'record_narration_semantic_review',
    '/assistant/script-draft': 'save_assistant_script_draft',
    '/execution/cancel': 'cancel_creation_execution',
    '/topics/generate': 'generate_creation_task_topics',
    '/observations': 'observe_task_output',
    '/quality-check/continue': 'continue_task_quality_check',
    '/edits/exact': 'apply_task_edit',
    '/narration/voice': 'select_narration_voice',
  };
  if (writes[suffix]) return result(writes[suffix], {...args, payload});
  const segmentRevision=suffix.match(/^\/segments\/([^/]+)\/revision$/);
  if (segmentRevision) return result('revise_narration_segment',{...args,segment_id:decodeURIComponent(segmentRevision[1]),payload});
  const script = suffix.match(/^\/scripts\/([^/]+)\/confirm$/);
  if (script) return result('confirm_creation_task_script', {...args, script_id: decodeURIComponent(script[1]), payload});
  const topic = suffix.match(/^\/topics\/([^/]+)\/confirm$/);
  return topic ? result('confirm_creation_task_topic', {...args, candidate_id: decodeURIComponent(topic[1]), payload}) : null;
}

// Object selection does not supply a missing action. Match complete generic
// feedback, so an instruction with a concrete edit in another clause can pass.
export function needsEditDirection(instruction?: string): boolean {
  const text = instruction?.trim();
  if (!text) return false;
  const [feedback, followUp, ...remaining] = text.split(/[，。,.、！？!?]+/)
    .map(part => part.trim()).filter(Boolean);
  if (!feedback || remaining.length) return false;
  const genericRequest = /^(?:请\s*)?(?:帮我)?(?:改好|优化|调整|改|弄好)(?:一?点|一下)?$/u;
  const shotFeedback = /^(?:当前(?:选中)?(?:这(?:一)?个)?|这(?:一)?个|这个选中的)?镜头(?:总)?(?:感觉|觉得|看着)?(?:有点|有些)?(?:不太对劲|不太对|不对劲|不自然|怪怪的|怪|别扭)$/u;
  if (shotFeedback.test(feedback)) return !followUp || genericRequest.test(followUp);
  if (!followUp && genericRequest.test(feedback)) return true;
  const englishFeedback = /^(?:this|the selected|the current) (?:shot|clip) (?:feels|looks) (?:a (?:bit|little) )?(?:off|odd|weird)$/i;
  return englishFeedback.test(feedback) && (!followUp || /^(?:please )?(?:make it better|fix it up)$/i.test(followUp));
}

export function createBusinessRequest({apiBase, taskId, selectedTaskVersion, verifyTaskVersion, readCredentials, readActionSource, getSignal, getToolCallId, fetchRequest, businessCall, authorizeWrite, onFailure}: {
  apiBase?: string; taskId?: string; selectedTaskVersion: TaskVersion | null;
  verifyTaskVersion: (workspace: any) => void;
  readCredentials: () => {authorization?: string; cookie?: string; localMemberToken?: string};
  readActionSource?:()=>ActionSource;
  getSignal: () => AbortSignal | undefined; fetchRequest: typeof fetch;
  businessCall?: HostBusinessCall;
  authorizeWrite?: AuthorizeWrite;
  getToolCallId?: () => string | undefined;
  onFailure?: (failure: BusinessFailure) => void;
}) {
  async function request(path: string, init?: RequestInit, reportFailure = true) {
    const credentials = businessCall ? {} : readCredentials();
    const secrets = credentialSecrets(credentials);
    const write = !["GET", "HEAD"].includes((init?.method || "GET").toUpperCase());
    const segments = path.split("?")[0].split("/");
    let requestBody: any;
    if (typeof init?.body === "string") {
      try { requestBody = JSON.parse(init.body); } catch { /* A malformed body is not a source of trusted locators. */ }
    }
    const locators = safeBusinessFailure({request_id: requestBody?.request_id, request_key: requestBody?.request_key,
      expected_revision: requestBody?.expected_revision, expected_input_fingerprint: requestBody?.input_fingerprint,
      ...(segments[2] === "creation-requests" && segments[3] ? {request_id: segments[3], query_url: `/api/creation-requests/${segments[3]}`,
        ...(segments[4] === "windows" ? {window_id: segments[5]} : {})} : {}),
      ...(segments[2] === "creation-tasks" ? {task_id: segments[3], query_url: `/api/creation-tasks/${segments[3]}`} : {})}, secrets);
    if (locators.request_key && path === "/api/creation-requests" && write) locators.query_tool = "read_creation_request";
    if (locators.task_id && locators.request_id) {
      const root = `/api/creation-tasks/${locators.task_id}`;
      if (path.split("?")[0] === `${root}/edits/exact` || path.split("?")[0] === `${root}/edits/exact/preview`)
        locators.query_url = `${root}/assistant/edit-requests/${locators.request_id}?phase=${path.split("?")[0].endsWith("/preview") ? "preview" : "apply"}`;
      if (path === `${root}/montage/plan` || path === `${root}/narration/voice`)
        locators.query_url = `${path}/requests/${locators.request_id}`;
    }
    const reject = (error: RequestNotSubmitted | BusinessRequestError | BusinessResultUnknown): never => {
      if (reportFailure && error.businessFailure) onFailure?.(error.businessFailure);
      throw error;
    };
    const serverError = (status: number): never => {
      const reason = "这一步因服务异常中止。";
      const repair_action = "请先查看作品中已保存的内容，再决定是否继续。";
      const failure: BusinessFailure = {...locators, error: "server_error", stage: "business_request",
        reason, repair_action, status_code: status};
      (process as EventEmitter).emit("yaohe:business-server-error");
      return reject(new BusinessRequestError(reason + repair_action, status, repair_action, undefined, failure));
    };
    const notSubmitted = (error: string, reason: string, stage: string) => reject(new RequestNotSubmitted(reason,
      {...locators, error, reason, repair_action: "重新读取当前对象和原请求，处理阻断后再提交。", stage, submission_effect: "not_submitted"}));
    const taskRoot = `/api/creation-tasks/${encodeURIComponent(taskId || '')}`;
    if (taskId && write && needsEditDirection(readActionSource?.().userInstruction)) {
      const recordsFeedback = path === `${taskRoot}/assistant/input-understanding`
        && ['clarification', 'candidate'].includes(requestBody?.kind);
      if (!recordsFeedback) return reject(new RequestNotSubmitted(
        '当前反馈没有指定修改方向，请先澄清具体想改什么。', {
          ...locators, error: 'edit_direction_missing', reason: '当前反馈没有指定修改方向，业务请求未提交。',
          repair_action: '读取已有信息，记录澄清或未采用的候选，请用户指出想改的地方。',
          stage: 'input_understanding', submission_effect: 'not_submitted',
        }));
    }
    const operation = businessCall || (write && authorizeWrite)
      ? hostOperation(path, (init?.method || 'GET').toUpperCase(), requestBody) : null;
    if (write && authorizeWrite && await authorizeWrite(readActionSource?.().inputId ?? null, operation?.operation ?? 'write') !== true)
      return notSubmitted('input_scope_conflict', '当前输入未授权这项操作，请检查预览模式和当前选择。', 'input_understanding');
    if (operation?.operation === 'read_task_workspace' && selectedTaskVersion)
      operation.arguments.expected_task_version = {...selectedTaskVersion};
    if (businessCall && !operation) return notSubmitted('business_operation_not_supported', '该操作未接入原目标后台执行，请求未提交。', 'capability');
    if (!businessCall && !apiBase) return notSubmitted("business_service_unavailable", "本地业务服务不可用，请求未提交。", "connection");
    const sectionWrite = path === `${taskRoot}/assistant/narration-semantic-review`
      || (path.startsWith(`${taskRoot}/segments/`) && /^\/segments\/[^/]+\/revision$/.test(path.slice(taskRoot.length)))
      || (path.startsWith(`${taskRoot}/segment-requests/`) && /^\/segment-requests\/[^/]+\/resume$/.test(path.slice(taskRoot.length)));
    const targetedRestore = (path === `${taskRoot}/timeline/undo` || path === `${taskRoot}/timeline/redo`)
      && typeof requestBody?.target_operation_id === 'string' && requestBody.target_operation_id.length > 0;
    // The section owner checks the original section and dependency digest.
    // The quality application reads an existing successor before checking HEAD for a new continuation.
    const qualityContinuation = path === `${taskRoot}/quality-check/continue`;
    // Observation freezes the current output version in its payload. Its owner
    // checks that version at admission; this does not rebase an edit selection.
    const outputObservation = path === `${taskRoot}/observations`;
    if (taskId && selectedTaskVersion && write && !sectionWrite && !targetedRestore && !qualityContinuation && !outputObservation && path.startsWith(`${taskRoot}/`)) {
      try {
        const current = await request(`/api/creation-tasks/${encodeURIComponent(taskId)}`, undefined, false);
        verifyTaskVersion(current);
      } catch (error) {
        if (error instanceof BusinessRequestError && error.businessFailure?.error === "server_error") {
          return reject(new BusinessRequestError(error.message, error.httpStatus, error.repairAction, undefined,
            {...error.businessFailure, ...locators, stage:"task_version_preflight", submission_effect:"not_submitted"}));
        }
        const original = error instanceof BusinessRequestError || error instanceof BusinessResultUnknown || error instanceof RequestNotSubmitted
          ? error.businessFailure : undefined;
        if (original) {
          const failure: BusinessFailure = {...original, ...locators, stage: "task_version_preflight", submission_effect: "not_submitted"};
          return reject(new RequestNotSubmitted(failure.reason, failure));
        }
        return notSubmitted("task_version_preflight_failed", "当前任务版本核验未通过，写入请求未提交。", "task_version_preflight");
      }
    }
    const activeSignal = getSignal();
    const timeoutMs = 120000;
    const timeout = AbortSignal.timeout(timeoutMs);
    const signal = AbortSignal.any([timeout, ...(activeSignal ? [activeSignal] : []), ...(init?.signal ? [init.signal] : [])]);
    if (signal.aborted) return notSubmitted("request_aborted_before_submit", "调用已停止，请求未提交。", "connection");
    const unknown = (error: string, stage: string) => reject(new BusinessResultUnknown({...locators, error, stage,
      reason: write ? "业务请求响应中断，写入结果未知。" : "业务读取未取得有效响应。", submission_effect: write ? "unknown" : "not_submitted",
      repair_action: write ? "先查询原请求及当前对象，确定未写入后才能修订并再次提交；不要盲重试。" : "重新读取原请求及当前对象状态。"}));
    const toolCallId = getToolCallId?.();
    const requestId = randomUUID();
    const phase = (value: "start" | "end") => {
      if (toolCallId) process.stdout.write(JSON.stringify({type: "diary_business_request", phase: value,
        tool_call_id: toolCallId, request_id: requestId, write, timeout_ms: timeoutMs}) + "\n");
    };
    phase("start");
    try {
      let status: number, detail: any;
      if (businessCall) {
        let receipt;
        try { receipt = await businessCall(operation!.operation, operation!.arguments, {callId: requestId, toolCallId, signal}); }
        catch { return unknown('business_host_response_lost', 'connection'); }
        if (receipt.ok === true) return receipt.value;
        if (receipt.ok !== false || !receipt.failure || !Number.isInteger(receipt.failure.status_code))
          return unknown('business_host_response_unreadable', 'response_decode');
        status = receipt.failure.status_code;
        if (status >= 500 && status < 600) return serverError(status);
        detail = receipt.failure;
      } else {
        const headers = new Headers(init?.headers);
        headers.set('Content-Type', 'application/json');
        const {authorization, cookie, localMemberToken} = credentials;
        if (authorization) headers.set('Authorization', authorization);
        if (cookie) headers.set('Cookie', cookie);
        if (localMemberToken) headers.set('X-Local-Member-Token', localMemberToken);
        const inputId = readActionSource?.().inputId;
        if (inputId) headers.set('X-Assistant-Input-ID', inputId);
        let response: Response;
        try { response = await fetchRequest(`${apiBase}${path}`, {...init, headers, signal}); }
        catch { return unknown('business_connection_lost', 'connection'); }
        status = response.status;
        if (status >= 500 && status < 600 && status !== 503) return serverError(status);
        let body: any;
        try { body = await response.json(); }
        catch {
          if (status === 503) return serverError(status);
          return unknown('business_response_unreadable', 'response_decode');
        }
        if (response.ok) return body;
        detail = typeof body?.detail === 'string' ? {reason: body.detail} : body?.detail;
        if (status === 503 && (detail?.submission_effect !== "not_submitted"
            || typeof detail.error !== "string" || !detail.error.trim())) return serverError(status);
      }
      {
        const scriptFailure = scriptDraftFailure(detail, secrets);
        const safe = safeBusinessFailure(detail, secrets);
        const effect = safe.submission_effect ?? "rejected";
        const failure: BusinessFailure = {...locators, ...safe, error: safe.error || (typeof safe.code === "string" ? safe.code : `http_${status}`),
          stage: safe.stage || "business_request", submission_effect: effect,
          ...(scriptFailure ? {failure_category: scriptFailure.error === "script_review_invalid" ? "protocol_invalid" : "content_rejected"} : {}),
          reason: safe.reason || (scriptFailure?.error === "script_review_invalid" ? "核查报告无效，尚不能判定正文是否通过；本次送审稿未保存。"
            : scriptFailure ? "本次送审稿未通过内容核查，未保存。" : `业务操作失败（${status}）。`),
          repair_action: effect === "unknown" ? ("先查询原请求及当前对象，确定未写入后才能修订并再次提交；不要盲重试。"
            + (safe.repair_action ? ` 确定未写入后再处理：${safe.repair_action}` : "")).slice(0, 500)
            : safe.repair_action || "读取当前对象和原请求，按拒绝原因修订后再提交。"};
        if (effect === "unknown") return reject(Object.assign(new BusinessResultUnknown(failure), {httpStatus: status}));
        if (effect === "not_submitted") return reject(Object.assign(new RequestNotSubmitted(failure.reason, failure), {httpStatus: status}));
        return reject(new BusinessRequestError(failure.reason, status, failure.repair_action, scriptFailure, failure));
      }
    } finally {
      phase("end");
    }
  }

  return (path: string, init?: RequestInit, reportFailure = true) => request(path, init, reportFailure);
}
