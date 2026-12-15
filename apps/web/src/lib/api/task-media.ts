import type { ResourceAdmissionCheck, TaskMediaJob, TaskMediaResultMap, TaskMediaJobPage } from '../types/task-edits';
import type { AudioEditInput, CreationTaskRecording } from '../types/timeline';
import type { CreationTaskNarration } from '../types/creation-tasks';
import type { CreationTaskEditPreviewResponse } from '../types/task-edits';
import { API_BASE, apiUrl, authorizedFetch } from './transport';
import { CreationPlanApiError, creationPlanRequest } from './creation-transport';
export function readCreationTaskResourceAudioRequestId(taskId: string, resourceId: string, version: number, retryOf: string | undefined, signal: AbortSignal): Promise<{ request_id: string; original_request_id: string | null }> {
    const query = new URLSearchParams({ resource_id: resourceId, version: String(version) });
    if (retryOf !== undefined) query.set("retry_of", retryOf);
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/resources/request-id?${query}`, { signal });
}
export function importCreationTaskResourceAudio(taskId: string, resourceId: string, version: number, requestId: string, retryOf?: string): Promise<TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/resources`, {
        method: "POST", body: JSON.stringify({ resource_id: resourceId, version, request_id: requestId, retry_of: retryOf }),
        signal: AbortSignal.timeout(30_000),
    });
}
type ResourceAudioImportReceipt = { task_id: string; request_id: string; submitted_input: { resource_id: string; version: number } } & (
    | { status: "recorded"; job_id: string }
    | { status: "rejected"; job_id: null; submission_effect: "not_submitted"; status_code: number }
    | { status: "unknown"; job_id: null }
);
export function readCreationTaskResourceAudioRequest(taskId: string, requestId: string, signal?: AbortSignal): Promise<ResourceAudioImportReceipt> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/resource-requests/${encodeURIComponent(requestId)}`, { signal });
}
export function previewCreationTaskAudio(taskId: string, input: AudioEditInput): Promise<CreationTaskEditPreviewResponse | TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/preview?draft=true`, { method: "POST", body: JSON.stringify(input) });
}
export function listCreationTaskRecordings(taskId: string): Promise<{
    items: CreationTaskRecording[];
}> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/recordings`);
}
export function adoptCreationTaskRecording(taskId: string, input: {
    script_id: string;
    source_section_id: string;
    source_ref: string;
}): Promise<CreationTaskNarration> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/recordings/adopt`, {
        method: "POST", body: JSON.stringify(input),
    });
}
export async function saveCreationTaskRecording(taskId: string, recording: Blob): Promise<CreationTaskRecording | TaskMediaJob> {
    const mediaType = recording.type.split(";")[0].trim().toLowerCase();
    const suffix = ({ "audio/webm": "webm", "audio/mp4": "m4a", "audio/x-m4a": "m4a",
        "audio/ogg": "ogg", "audio/wav": "wav", "audio/x-wav": "wav" } as Record<string, string>)[mediaType];
    if (!suffix)
        throw new Error("当前录音格式无法保存，请换一个支持录音的浏览器重试。");
    const body = new FormData();
    body.append("audio", recording, `本机录音.${suffix}`);
    const response = await authorizedFetch(apiUrl(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/recordings`), { method: "POST", body, cache: "no-store" });
    const payload = await response.json();
    if (!response.ok)
        throw new Error(typeof payload.detail === "string" ? payload.detail : "电脑录音未保存");
    return payload as CreationTaskRecording | TaskMediaJob;
}
export function listenCreationTaskAudio(taskId: string, input: {
    base_version_id: string | null;
    start_seconds: number;
    end_seconds: number;
    solo_track_ids: string[];
}): Promise<{
    audio_url: string;
} | TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/listen`, { method: "POST", body: JSON.stringify(input) });
}
export async function importCreationTaskAudio(taskId: string, file: File): Promise<TaskMediaResultMap["audio_source"] | TaskMediaJob> {
    const body = new FormData();
    body.append("audio", file);
    const response = await authorizedFetch(apiUrl(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/import`), { method: "POST", body });
    const payload = await response.json();
    if (!response.ok)
        throw new Error(typeof payload.detail === "string" ? payload.detail : "音频导入失败");
    return payload;
}
export function previewCreationTaskVisual(taskId: string, input: import("../types").VisualEditInput): Promise<CreationTaskEditPreviewResponse | TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/visual/preview?draft=true`, { method: "POST", body: JSON.stringify(input) });
}
export async function importCreationTaskGraphic(taskId: string, file: File): Promise<import("../types").GraphicSource> {
    const body = new FormData();
    body.append("image", file);
    const response = await authorizedFetch(apiUrl(`/api/creation-tasks/${encodeURIComponent(taskId)}/graphics/import`), { method: "POST", body });
    const payload = await response.json();
    if (!response.ok)
        throw new Error(typeof payload.detail === "string" ? payload.detail : "图片导入失败");
    return payload;
}
export function getCreationTaskGraphicSources(taskId: string, signal?: AbortSignal): Promise<import("../types").GraphicSource[]> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/graphics/sources`, { signal });
}
export async function readCreationTaskGraphicSource(taskId: string, artifactId: string, signal?: AbortSignal): Promise<Blob> {
    const response = await authorizedFetch(`${API_BASE}/api/creation-tasks/${encodeURIComponent(taskId)}/graphics/source/${encodeURIComponent(artifactId)}`, {
        signal, cache: "no-store",
    });
    if (!response.ok)
        throw new CreationPlanApiError(response.status, null, "当前任务图片来源无法读取。");
    return response.blob();
}
export function getCreationTaskMediaJob(taskId: string, jobId: string, signal?: AbortSignal): Promise<TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/media-jobs/${encodeURIComponent(jobId)}`, { signal });
}
export type SourceClipCutInput = {
    request_id: string;
    base_version_id: string;
    asset_id: string;
    start_seconds: number;
    end_seconds: number;
    preparation_request_id: string;
};
export type SourceClipCutResult = TaskMediaResultMap["media_output"] & { output_urls: string[] };

function taskMediaPath(taskId: string, jobId?: string) {
    const collection = `/api/creation-tasks/${encodeURIComponent(taskId)}/media-jobs`;
    return jobId === undefined ? collection : `${collection}/${encodeURIComponent(jobId)}`;
}

export function requireSourceClipCutJob(taskId: string, job: TaskMediaJob, baseVersionId: string, jobId = job.job_id) {
    if (!jobId || job.job_id !== jobId || job.result_url !== taskMediaPath(taskId, jobId)
        || job.operation !== "ffmpeg_execution" || job.result_kind !== "media_output"
        || job.base_version_id !== baseVersionId) {
        throw new Error("截取作业回执与原作品或版本不一致。");
    }
}

export async function prepareSourceClipCutSource(taskId: string, baseVersionId: string, assetId: string, signal: AbortSignal) {
    const query = new URLSearchParams({ base_version_id: baseVersionId, asset_id: assetId });
    return creationPlanRequest<{ request_id: string }>(
        `/api/creation-tasks/${encodeURIComponent(taskId)}/media-cut-source?${query}`, { method: "POST", signal });
}

export async function checkSourceClipCutSource(taskId: string, baseVersionId: string, assetId: string, signal: AbortSignal) {
    const query = new URLSearchParams({ base_version_id: baseVersionId, asset_id: assetId });
    const result = await creationPlanRequest<{ ready: boolean }>(
        `/api/creation-tasks/${encodeURIComponent(taskId)}/media-cut-source?${query}`, { signal });
    if (result?.ready !== true) throw new Error("未能核对原片的截取探测记录。");
}

export async function submitSourceClipCut(taskId: string, input: SourceClipCutInput): Promise<TaskMediaJob> {
    if (!/^[0-9a-f]{32}$/.test(input.preparation_request_id)) throw new Error("请选择已核对的截取准备回执。");
    const job = await creationPlanRequest<TaskMediaJob>(taskMediaPath(taskId), {
        method: "POST", body: JSON.stringify(input),
        signal: AbortSignal.timeout(30_000),
    });
    requireSourceClipCutJob(taskId, job, input.base_version_id);
    return job;
}

export async function readSourceClipCutRequest(taskId: string, input: SourceClipCutInput, signal: AbortSignal): Promise<TaskMediaJob | null> {
    const query = new URLSearchParams({ request_id: input.request_id });
    let receipt: { request_id: string; items: TaskMediaJob[]; submitted_input: {
        base_version_id: string; asset_id: string; start_seconds: number; duration_seconds: number; preparation_request_id: string | null;
    } };
    try {
        receipt = await creationPlanRequest(`${taskMediaPath(taskId)}?${query}`, { signal });
    } catch (cause) {
        if (cause instanceof CreationPlanApiError && cause.status === 404) return null;
        throw cause;
    }
    const saved = receipt?.submitted_input;
    if (receipt?.request_id !== input.request_id || !Array.isArray(receipt.items) || receipt.items.length !== 1
        || !saved || saved.base_version_id !== input.base_version_id || saved.asset_id !== input.asset_id
        || saved.start_seconds !== input.start_seconds || saved.duration_seconds !== input.end_seconds - input.start_seconds
        || saved.preparation_request_id !== input.preparation_request_id || !receipt.items[0]?.job_id) {
        throw new Error("截取回执与原请求不一致，原截取请求已保留。");
    }
    const job = receipt.items[0];
    requireSourceClipCutJob(taskId, job, input.base_version_id);
    return job;
}

export function retryCreationTaskMediaJob(taskId: string, jobId: string): Promise<TaskMediaJob> {
    return creationPlanRequest(`${taskMediaPath(taskId, jobId)}/retry`, { method: "POST" });
}

export function requireSourceClipCutResult(taskId: string, jobId: string, input: SourceClipCutInput,
    result: TaskMediaResultMap["media_output"]): SourceClipCutResult {
    const saved = result as SourceClipCutResult;
    if (saved.request_id !== input.request_id || saved.base_version_id !== input.base_version_id
        || !saved.timeline_version_id || saved.timeline_version_id === input.base_version_id
        || !Array.isArray(saved.output_refs) || saved.output_refs.length !== 1 || !saved.output_refs[0]
        || !Array.isArray(saved.output_urls) || saved.output_urls.length !== 1
        || saved.output_urls[0] !== `${taskMediaPath(taskId, jobId)}/outputs/1`) {
        throw new Error("截取回执缺少与原请求匹配的版本或 MP4 产物。");
    }
    return saved;
}

export function sourceClipCutPublishedVersion(job: TaskMediaJob, input: SourceClipCutInput): string | null {
    if (job.status !== "stale" || !("published_version" in job) || job.published_version == null) return null;
    const publication = job.published_version;
    if (typeof publication !== "object" || !("request_id" in publication) || publication.request_id !== input.request_id
        || !("base_version_id" in publication) || publication.base_version_id !== input.base_version_id
        || !("timeline_version_id" in publication) || typeof publication.timeline_version_id !== "string"
        || !publication.timeline_version_id || publication.timeline_version_id === input.base_version_id) {
        throw new Error("截取发布记录与原请求不一致，原截取请求已保留。");
    }
    return publication.timeline_version_id;
}

export async function readSourceClipCutOutput(taskId: string, jobId: string, signal: AbortSignal) {
    const response = await authorizedFetch(`${API_BASE}${taskMediaPath(taskId, jobId)}/outputs/1`, {
        signal, cache: "no-store",
    });
    if (!response.ok) throw new CreationPlanApiError(response.status, null, "原截取文件无法读取，请核对作业和作品版本。");
    return response.blob();
}

export function cancelCreationTaskMediaJob(taskId: string, jobId: string): Promise<TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/media-jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST", body: JSON.stringify({}) });
}
export function getCreationTaskAudioWaveform(taskId: string, clipId: string, signal?: AbortSignal): Promise<TaskMediaResultMap["waveform"] | TaskMediaJob> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/audio/waveform/${encodeURIComponent(clipId)}`, { signal });
}
export function taskMediaJobLabel(job: TaskMediaJob): string {
    if (job.status === "queued") {
        // Reuse the ordinary device-wait wording projected by creation execution.
        const waitingText: Record<string, string> = {
            dependency: "等待前一步或受许可执行能力就绪。",
            owner_unknown: "当前成员或任务归属暂不能核实。",
            authorization_lost: "当前任务授权已变化，请核对权限。",
            input_stale: "文案或制作要求已变化，请重新确认。",
            scheduled_time: "等待指定开始时间。",
            outside_window: "当前不在选择的执行时段内。",
            activity_unknown: "暂不能确认设备是否空闲。",
            device_active: "设备有人正在播放、录音或编辑。",
            resource_unknown: "暂不能确认设备资源是否足够。",
            resource_busy: "本机资源检查尚未通过，正在等待满足制作条件。",
            resource_pressure: "本机资源暂时不足，等待恢复。",
            retry_not_before: "等待下次可重试时间。",
            recovered: "设备恢复后等待重新核验。",
        };
        const reason = waitingText[job.waiting_reason ?? ""];
        return reason ? `等待处理：${reason}` : "已安排，等待设备空闲";
    }
    if (job.status === "running")
        return job.result_kind === "waveform" ? "正在读取波形…" : job.result_kind === "media_output" ? "正在处理媒体输出…" : ["audio_source", "recording"].includes(job.result_kind) ? "正在处理音频…" : "正在生成预览…";
    if (job.status === "interrupted")
        return "预览已中断，等待恢复";
    if (job.status === "cancelled")
        return "预览已取消";
    if (job.status === "stale")
        return "输入已变化，请重新预览";
    if (job.status === "failed")
        return job.failure_reason ? `预览未完成：${job.failure_reason}` : "预览未完成";
    return "预览已生成";
}
export function taskMediaResourceCheckLabel(check: ResourceAdmissionCheck): string {
    const metricLabels: Record<ResourceAdmissionCheck["metric"], string> = {
        cpu_percent: "CPU 使用率",
        available_memory_bytes: "可用内存",
        swap_used_bytes: "交换空间使用量",
        disk_free_bytes: "磁盘剩余空间",
        disk_io_bytes_per_second: "磁盘读写速度",
    };
    const value = (amount: number) => `${amount.toLocaleString("zh-CN", { maximumFractionDigits: 20 })}${check.unit === "percent" ? "%" : check.unit === "bytes" ? " 字节" : " 字节/秒"}`;
    return [
        `${metricLabels[check.metric]}：${check.actual === null ? "实测值未知" : `实测 ${value(check.actual)}`}`,
        check.minimum === null ? null : `至少 ${value(check.minimum)}`,
        check.maximum === null ? null : `不高于 ${value(check.maximum)}`,
        check.passed === null ? "检查结果未知" : check.passed ? "符合门限" : "检查未通过",
    ].filter(Boolean).join("；") + "。";
}
export class TaskMediaJobError extends Error {
    constructor(public readonly job: TaskMediaJob) {
        super(["cancelled", "stale"].includes(job.status) ? taskMediaJobLabel(job) : job.failure_reason || taskMediaJobLabel(job));
        this.name = "TaskMediaJobError";
    }
}
export async function resolveCreationTaskMediaResponse<K extends keyof TaskMediaResultMap>(taskId: string, response: TaskMediaResultMap[K] | TaskMediaJob, kind: K, options: {
    signal: AbortSignal;
    onUpdate: (job: TaskMediaJob) => void;
    baseVersionId: string | null;
}): Promise<TaskMediaResultMap[K]> {
    if (!("job_id" in response))
        return response;
    let job = response;
    let receiptResultPending = job.status === "succeeded" && !job.result;
    while (true) {
        options.signal.throwIfAborted();
        if (job.result_kind !== kind || job.base_version_id !== options.baseVersionId)
            throw new Error("预览结果与本次输入不一致，请重新预览。");
        options.onUpdate(job);
        if (job.status === "succeeded") {
            if (!job.result) {
                if (!receiptResultPending)
                    throw new Error("预览作业未返回可用结果，请重新读取。");
                receiptResultPending = false;
                job = await getCreationTaskMediaJob(taskId, job.job_id, options.signal);
                continue;
            }
            return job.result as TaskMediaResultMap[K];
        }
        if (["failed", "cancelled", "stale"].includes(job.status))
            throw new TaskMediaJobError(job);
        await new Promise<void>((resolve, reject) => {
            const abort = () => { clearTimeout(timer); reject(options.signal.reason); };
            const timer = setTimeout(() => { options.signal.removeEventListener("abort", abort); resolve(); }, 2500);
            options.signal.addEventListener("abort", abort, { once: true });
        });
        job = await getCreationTaskMediaJob(taskId, job.job_id, options.signal);
    }
}
export function listCreationTaskMediaJobs(taskId: string, cursor: string | null = null, signal?: AbortSignal): Promise<TaskMediaJobPage> {
    const query = new URLSearchParams({ limit: "20" });
    if (cursor)
        query.set("cursor", cursor);
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/media-jobs?${query}`, { signal });
}
export function taskMediaJobMatchesContext(job: TaskMediaJob, baseVersionId: string | null, selectedRefs: string[]): boolean {
    if (job.operation === "ffmpeg_execution" && job.result_kind === "media_output" && job.status === "succeeded" && job.result) {
        // Publication advances the formal head to this job's recorded child.
        return (job.result as TaskMediaResultMap["media_output"]).timeline_version_id === baseVersionId;
    }
    // A completed registered script PNG can be inspected after the timeline advances.
    if (job.operation === "media_script_preview" && job.result_kind === "graphic_source" && job.status === "succeeded" && job.result)
        return true;
    if (job.base_version_id !== baseVersionId || !["queued", "running", "interrupted", "succeeded"].includes(job.status))
        return false;
    if (job.result_kind === "edit_preview") {
        if (!(job.operation.endsWith("_edit_preview") || job.operation === "compound_selection_preview"))
            return false;
        return job.target_refs.length === selectedRefs.length && job.target_refs.every(ref => selectedRefs.includes(ref));
    }
    if (job.result_kind === "graphic_source")
        return ["media_script_preview", "media_script_tool_preview"].includes(job.operation);
    if (job.result_kind === "media_output")
        return job.operation === "ffmpeg_execution";
    if (job.target_refs.length !== 0)
        return false;
    return (job.operation === "audio_import" && job.result_kind === "audio_source")
        || (job.operation === "recording_save" && job.result_kind === "recording")
        || (job.operation === "audio_listen" && job.result_kind === "audio_listen")
        || (["audio_waveform", "narration_waveform"].includes(job.operation) && job.result_kind === "waveform");
}

export function readCreationTaskSegments(taskId: string, offset = 0): Promise<import('../types/creation-tasks').CreationTaskSegments> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/segments?offset=${offset}&limit=30`);
}
export function readCreationTaskBudget(taskId: string): Promise<import('../types/creation-tasks').CreationTaskBudget> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/budget`);
}

export function readCreationTaskSegmentRevision(taskId: string, requestId: string): Promise<import('../types/creation-tasks').CreationTaskSegmentRevision> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/segment-requests/${encodeURIComponent(requestId)}`);
}
export function resumeCreationTaskSegmentRevision(taskId: string, requestId: string): Promise<import('../types/creation-tasks').CreationTaskSegmentRevision> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/segment-requests/${encodeURIComponent(requestId)}/resume`, {method: 'POST', body: '{}'});
}

export function readCreationTaskNativeOperations(taskId: string, offset = 0, signal?: AbortSignal): Promise<import('../types/creation-tasks').CreationTaskNativeOperations> {
    return creationPlanRequest(`/api/creation-tasks/${encodeURIComponent(taskId)}/native-operations?offset=${offset}&limit=30`, { signal });
}
export async function readCreationTaskNativeArtifact(taskId: string, artifactId: string, signal?: AbortSignal): Promise<Blob> {
    const response=await authorizedFetch(apiUrl(`/api/creation-tasks/${encodeURIComponent(taskId)}/native-artifacts/${encodeURIComponent(artifactId)}/content`),{ signal });
    if (!response.ok) throw new Error('工作产物预览读取失败，请按原产物重试。');
    return response.blob();
}
