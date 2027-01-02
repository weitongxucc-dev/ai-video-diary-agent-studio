import { ensureLocalMemberIdentity, readLocalMemberToken } from "../local-member-auth";
import { isLocalAuthMode } from "../auth/routing";
import type { AssistantStreamEvent } from '../types/assistant';
import { API_BASE, authorizedFetch } from './transport';
import { parseClipPreviewPreparationDetail } from './device-preparation';
export class CreationPlanApiError extends Error {
    constructor(public readonly status: number, public readonly code: string | null, message: string, public readonly impact: string | null = null, public readonly repairAction: string | null = null, public readonly reason: string | null = null,
        public readonly submissionEffect: "not_submitted" | "rejected" | "unknown" | null = null,
        public readonly clipPreviewPreparation: ReturnType<typeof parseClipPreviewPreparationDetail> = null) {
        super(message);
        this.name = "CreationPlanApiError";
    }
}
const localEditNotResolvedCode = "local_edit_not_resolved";
export const localEditNotResolvedMessage = "未能直接修改，原要求已保留。请说明要改的对象和具体改法，或在剪辑区手动调整。";
const localEditValidationMessages = {
    local_edit_invalid_style: "请检查字幕字号、描边宽度或透明度的取值，原要求已保留。",
    local_edit_invalid_parameters: "请检查修改对象和参数，原要求已保留。",
    local_edit_speed_sync: "这个镜头需要保持声画同步，不能只改画面速度。原要求已保留，请改选其他镜头。",
    local_edit_source_range: "原片可用范围不足，镜头未修改。请调整原片起点或画面速度，原要求已保留。",
};

export function isLocalEditNotResolved(cause: unknown): cause is CreationPlanApiError {
    return cause instanceof CreationPlanApiError && cause.status === 422 && cause.code === localEditNotResolvedCode
        && cause.submissionEffect === "not_submitted";
}

function isLocalEditValidationCode(code: unknown): code is keyof typeof localEditValidationMessages {
    return typeof code === "string" && Object.prototype.hasOwnProperty.call(localEditValidationMessages, code);
}

export function localEditValidationFeedback(cause: unknown) {
    return cause instanceof CreationPlanApiError && cause.status === 422 && cause.submissionEffect === "not_submitted"
        && isLocalEditValidationCode(cause.code) ? localEditValidationMessages[cause.code] : null;
}

function localEditRefusal(status: number, code: unknown, effect: unknown) {
    const notSubmitted = status === 422 && effect === "not_submitted";
    if (notSubmitted && code === localEditNotResolvedCode) {
        return new CreationPlanApiError(status, code, localEditNotResolvedMessage, null, null, null, effect);
    }
    if (isLocalEditValidationCode(code)) {
        const message = notSubmitted ? localEditValidationMessages[code] : "暂时无法确认本次发送。请先查看当前对话中的结果。";
        return new CreationPlanApiError(status, code, message, null, null, null, notSubmitted ? "not_submitted" : "unknown");
    }
    return null;
}

const creationPlanErrorTitles: Record<string, string> = {
    creation_plan_preflight_stale: "预检结果已变化",
    creation_plan_confirmation_rejected: "无法确认创建创作任务",
    content_sources_missing: "缺少可用于选题的资料",
    capability_unavailable: "当前文字模型不可用",
    creation_task_topic_stage_conflict: "当前创作任务不能重复开始选题",
    creation_task_topic_confirmation_conflict: "当前选题不能被确认",
    confirmed_topic_missing: "请先确认选题",
    creation_task_script_stage_conflict: "当前任务不能生成文案",
    creation_task_script_confirmation_conflict: "当前文案不能被确认",
    creation_task_narration_conflict: "当前任务不能生成配音",
    voice_identity_missing: "缺少已授权的声音版本",
    voice_reference_wav_unavailable: "授权声音的 WAV 不可用",
    narration_generation_failed: "中文配音生成失败",
    creation_task_montage_conflict: "当前任务不能生成故事板",
    montage_plan_failed: "故事板生成失败",
    provider_output_invalid: "文字模型返回的选题无法使用",
};
export function parseJson(value: string): unknown {
    try {
        return JSON.parse(value);
    }
    catch {
        return value;
    }
}
export async function creationPlanRequest<T>(path: string, init?: RequestInit): Promise<T> {
    let response: Response;
    try {
        response = await authorizedFetch(`${API_BASE}${path}`, {
            ...init,
            headers: {
                "Content-Type": "application/json",
                ...(init?.headers ?? {}),
            },
            cache: "no-store",
        });
    }
    catch {
        throw new CreationPlanApiError(0, null, "本地服务未接通。");
    }
    const text = await response.text();
    const payload = text ? parseJson(text) : null;
    if (!response.ok) {
        const detail = payload && typeof payload === "object" && "detail" in payload
            ? (payload as {
                detail: unknown;
            }).detail
            : payload;
        const details = detail && typeof detail === "object" ? detail as Record<string, unknown> : {};
        const localRefusal = localEditRefusal(response.status, details.error, details.submission_effect);
        if (localRefusal) throw localRefusal;
        const preparation = response.status === 503 ? parseClipPreviewPreparationDetail(detail) : null;
        const code = typeof details.error === "string" ? details.error : preparation ? "clip_preview_preparation_required" : null;
        const reason = typeof details.reason === "string" ? details.reason : preparation?.message ?? null;
        throw new CreationPlanApiError(response.status, code, reason && reason !== code ? reason : (code && creationPlanErrorTitles[code]
            ? creationPlanErrorTitles[code]
            : typeof detail === "string"
                ? detail
                : typeof details.detail === "string"
                    ? details.detail
                    : code === "creation_task_timeline_version_conflict" && typeof details.message === "string"
                        ? details.message
                        : typeof payload === "string"
                            ? payload
                            : `请求失败：${response.status}`), typeof details.impact === "string" ? details.impact : null, typeof details.repair_action === "string" ? details.repair_action : null, reason,
            details.submission_effect === 'not_submitted' || details.submission_effect === 'rejected' || details.submission_effect === 'unknown' ? details.submission_effect : null,
            preparation);
    }
    return payload as T;
}
export async function assistantStreamRequest<T>(path: string, body: unknown, onEvent: (event: AssistantStreamEvent) => void): Promise<T> {
    if (typeof window !== "undefined" && isLocalAuthMode() && !readLocalMemberToken()) {
        await ensureLocalMemberIdentity();
    }
    let response: Response;
    try {
        response = await authorizedFetch(`${API_BASE}${path}`, {
            method: "POST",
            body: JSON.stringify(body),
            headers: {
                "Content-Type": "application/json",
                Accept: "text/event-stream",
            },
            cache: "no-store",
        });
    }
    catch {
        throw new CreationPlanApiError(0, null, "本地服务未接通。");
    }
    if (!response.ok) {
        const text = await response.text();
        const payload = text ? parseJson(text) : null;
        const detail = payload && typeof payload === "object" && "detail" in payload
            ? (payload as {
                detail: unknown;
            }).detail
            : payload;
        const details = detail && typeof detail === "object" ? detail as Record<string, unknown> : {};
        const localRefusal = localEditRefusal(response.status, details.error, details.submission_effect);
        if (localRefusal) throw localRefusal;
        throw new CreationPlanApiError(response.status, typeof details.error === "string" ? details.error : null, typeof details.reason === "string" ? details.reason : typeof detail === "string" ? detail
            : typeof details.detail === "string" ? details.detail
                : details.error === "creation_task_timeline_version_conflict" && typeof details.message === "string" ? details.message
                : `请求失败：${response.status}`, typeof details.impact === "string" ? details.impact : null, typeof details.repair_action === "string" ? details.repair_action : null, typeof details.reason === "string" ? details.reason : null,
            details.submission_effect === "not_submitted" || details.submission_effect === "rejected" || details.submission_effect === "unknown"
                ? details.submission_effect : null);
    }
    const reader = response.body?.getReader();
    if (!reader)
        throw new CreationPlanApiError(0, null, "对话连接中断，未收到完整结果。");
    const decoder = new TextDecoder();
    let buffer = "";
    let result: T | undefined;
    let turnStarted = false;
    const processFrame = (frame: string) => {
        const data = frame.split(/\r?\n/).filter(line => line.startsWith("data:"))
            .map(line => line.slice(5).replace(/^ /, "")).join("\n");
        if (!data)
            return;
        const event = parseJson(data);
        if (!event || typeof event !== "object")
            return;
        const value = event as Record<string, unknown>;
        if (value.type === "result") {
            result = value.result as T;
            return;
        }
        if (value.type === "error" && typeof value.status === "number") {
            const failure = value.failure && typeof value.failure === "object" ? value.failure as Record<string, unknown> : null;
            const localRefusal = localEditRefusal(value.status, failure?.code, turnStarted ? "unknown" : failure?.submission_effect);
            if (localRefusal) throw localRefusal;
            if (failure?.code === "llm_device_access_unavailable" && failure.submission_effect === "not_submitted") {
                throw new CreationPlanApiError(value.status, failure.code, "暂时无法核实设备权限，要求未发送。请稍后再试。",
                    null, null, null, "not_submitted");
            }
            if (failure?.code === "llm_connection_unavailable" && failure.submission_effect === "not_submitted") {
                throw new CreationPlanApiError(value.status, failure.code, "所选连接暂时不可用，请重新选择或到设置中核对。",
                    null, null, null, "not_submitted");
            }
            const code = failure?.code === "creation_task_timeline_version_conflict" ? failure.code : null;
            throw new CreationPlanApiError(typeof value.status === "number" ? value.status : 0, code, typeof value.message === "string" ? value.message : "对话没有完成，请检查任务状态。");
        }
        if (value.type === "turn_started" && typeof value.turn_id === "string") {
            turnStarted = true;
            const turnState = value.turn_state === "completed" || value.turn_state === "failed" || value.turn_state === "stopped"
                ? value.turn_state : "running";
            const draftVersion = typeof value.draft_version === "number" && Number.isInteger(value.draft_version)
                && value.draft_version >= 0 ? value.draft_version : undefined;
            onEvent({ type: "turn_started", turn_id: value.turn_id, turn_state: turnState,
                ...(draftVersion === undefined ? {} : { draft_version: draftVersion }) });
        }
        else if (value.type === "agent_run_attached" && typeof value.turn_id === "string"
            && typeof value.agent_run_id === "string" && value.agent_run_id.length > 0) {
            onEvent({ type: "agent_run_attached", turn_id: value.turn_id, agent_run_id: value.agent_run_id });
        }
        else if (value.type === "turn_status" && typeof value.turn_id === "string"
            && (value.turn_state === "completed" || value.turn_state === "failed" || value.turn_state === "stopped")) {
            onEvent({ type: "turn_status", turn_id: value.turn_id, turn_state: value.turn_state });
        }
        else if (value.type === "workspace_saved" && value.status === "saved"
            && typeof value.task_id === "string" && typeof value.event_id === "string") {
            onEvent({ type: "workspace_saved", status: "saved", task_id: value.task_id, event_id: value.event_id });
        }
        else {
            const time = typeof value.at === "string" ? { at: value.at } : {};
            const phase = typeof value.final_answer === "boolean" ? {final_answer: value.final_answer} : {};
            if (value.type === "agent_start" || value.type === "agent_end") {
                onEvent({ type: value.type, ...time });
            } else if (value.type === "text_delta" && typeof value.delta === "string") {
                onEvent({ type: "text_delta", delta: value.delta, ...phase, ...time });
            } else if (value.type === "assistant_text" && typeof value.text === "string") {
                onEvent({ type: "assistant_text", text: value.text, ...phase, ...time });
            } else if ((value.type === "unknown" || value.type === "error") && typeof value.message === "string") {
                onEvent({ type: value.type, message: value.message, ...time });
            } else if (typeof value.tool_id === "number" && typeof value.label === "string") {
                const tool = { tool_id: value.tool_id, label: value.label, ...time,
                    ...(typeof value.display_target === "string" ? { display_target: value.display_target } : {}) };
                const activity = typeof value.activity_label === "string" ? { activity_label: value.activity_label } : {};
                if (value.type === "tool_start") {
                    onEvent({ type: "tool_start", ...tool, ...activity });
                } else if (value.type === "tool_progress") {
                    const progress = value.progress;
                    onEvent({ type: "tool_progress", ...tool,
                        ...(typeof progress === "number" && progress >= 0 && progress <= 1 ? { progress } : {}) });
                } else if (value.type === "confirmation_wait" && typeof value.message === "string") {
                    onEvent({ type: "confirmation_wait", ...tool, message: value.message });
                } else if (value.type === "tool_end" && typeof value.ok === "boolean" && typeof value.summary === "string") {
                    const failure = value.failure && typeof value.failure === "object"
                        ? value.failure as Record<string, unknown> : null;
                    const effect = failure?.submission_effect;
                    onEvent({ type: "tool_end", ...tool, ...activity, ok: value.ok, summary: value.summary,
                        ...(!value.ok && typeof failure?.reason === "string" ? { failure: { reason: failure.reason,
                            ...(effect === "not_submitted" || effect === "rejected" || effect === "unknown" ? { submission_effect: effect } : {}),
                            ...(typeof failure.failure_category === "string" ? { failure_category: failure.failure_category } : {}),
                            ...(typeof failure.impact === "string" ? { impact: failure.impact } : {}),
                            ...(typeof failure.repair_action === "string" ? { repair_action: failure.repair_action } : {}) } } : {}) });
                }
            }
        }
    };
    try {
        while (true) {
            const { done, value } = await reader.read();
            buffer += decoder.decode(value, { stream: !done });
            let boundary = buffer.search(/\r?\n\r?\n/);
            while (boundary >= 0) {
                const frame = buffer.slice(0, boundary);
                const delimiter = buffer.slice(boundary).match(/^\r?\n\r?\n/)?.[0] ?? "\n\n";
                buffer = buffer.slice(boundary + delimiter.length);
                processFrame(frame);
                boundary = buffer.search(/\r?\n\r?\n/);
            }
            if (done)
                break;
        }
        if (buffer.trim())
            processFrame(buffer);
    }
    catch (error) {
        if (error instanceof CreationPlanApiError)
            throw error;
        throw new CreationPlanApiError(0, null, "对话连接中断，未收到完整结果。");
    }
    finally {
        reader.releaseLock();
    }
    if (result === undefined)
        throw new CreationPlanApiError(0, null, "连接已结束，但没有收到完整的对话结果。");
    return result;
}
