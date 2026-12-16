import type { CreationTaskNarrationSegment, CreationTaskPersonRender } from "@/lib/types";
import type { CreationTaskSegmentRevision } from "@/lib/types/creation-tasks";
export function editExecutionReadinessMessage(readiness: unknown) {
    if (!readiness || typeof readiness !== 'object' || !('status' in readiness)) return null;
    if (readiness.status === 'not_ready') {
        const reason = 'reason_code' in readiness ? readiness.reason_code : null;
        switch (reason) {
            case 'task_authorization_unavailable':
                return '保存时还没有制作权限。请先确认这部作品的制作授权。';
            case 'task_authorization_expired':
                return '保存时制作授权已过期。继续制作前，请重新授权。';
            case 'task_authorization_revoked':
                return '保存时制作授权已撤销。请联系作品负责人确认权限。';
            case 'task_authorization_outside_scope':
                return '保存时原授权未覆盖当前制作。请核对作品的制作授权。';
            case 'original_execution_identity_differs':
                return '保存时使用的账号与原制作账号不同。请核对当前账号。';
            case 'original_execution_identity_unverified':
                return '保存时无法确认原制作账号。请先核对账号和作品权限。';
            default:
                return '保存时未能确认制作权限。继续制作前，请核对作品权限。';
        }
    }
    if (readiness.status === 'authorization_ready') return '保存时已确认制作权限，尚未检查电脑是否能开始制作。';
    return null;
}
const previousReadinessReasons = new Map([
    ["task_authorization_unavailable", "原任务尚无后台执行授权"],
    ["task_authorization_unverified", "原任务授权尚未核验"],
    ["task_authorization_expired", "原授权已过期"],
    ["task_authorization_revoked", "原授权已撤销"],
    ["task_authorization_outside_scope", "修改超出原授权范围"],
    ["original_execution_identity_differs", "原执行身份已变化"],
    ["original_execution_identity_unverified", "原执行身份尚未核验"],
]);

// Older saved replies ended with a host-generated notice. Match only the
// exact suffix for this applied receipt, without rewriting stored history.
export function displaySavedReadiness(reply: string, readiness: unknown, message: string | null) {
    if (!message || !readiness || typeof readiness !== "object" || !("status" in readiness)) return reply;
    const code = "reason_code" in readiness ? readiness.reason_code : null;
    const reason = typeof code === "string" ? previousReadinessReasons.get(code) : undefined;
    const prior = readiness.status === "authorization_ready"
        ? "本次保存时后台执行授权已核验；设备准入尚未检查。"
        : "本次保存时后台执行授权未就绪" + (reason ? `（${reason}）` : "") + "；修改已保留。";
    return reply.endsWith(prior) ? reply.slice(0, -prior.length) + message : reply;
}

export function segmentRevisionStatus(receipt: CreationTaskSegmentRevision) {
    const adoption = receipt.adoption?.status;
    if (adoption === 'current') return '本段结果已被当前作品采用；整片输出仍须核对';
    if (adoption === 'candidate') return '本段产物已登记，尚未采用';
    if (adoption === 'superseded' || adoption === 'invalidated') return '原段产物仅保留为历史，当前作品未采用';
    return ({queued:'本段修改已排队',running:'正在处理本段修改',interrupted:'本段修改已中断',
        failed:'本段修改未完成',cancelled:'本段修改已取消',succeeded:'本段执行已完成，采用关系待核对'} as Record<string,string>)[receipt.status] ?? '本段修改状态待核对';
}
export function segmentAdoptionReason(reason: string | null | undefined) {
    if (!reason) return null;
    return ({section_render_inputs_changed:'当前片段的画面、声音或字幕已变化，原视频仅供历史查看。',
        current_section_adopts_other_publication:'当前片段已采用另一个版本，原视频仅供历史查看。',
        candidate_not_adopted:'本段候选已保留，尚未被当前作品采用。',
        original_request_has_no_publication:'原请求尚未登记可采用的段产物。'} as Record<string,string>)[reason]
        ?? '当前片段的采用关系已变化，请查询原修改回执后处理。';
}
export function capabilityLabel(available: boolean) {
    return available ? "可用" : "不可用";
}
export function lipsyncLabel(modelId: string | null | undefined) {
    if (modelId === "latentsync-1.6-512") return "高精度 · LatentSync 1.6 · 512";
    if (modelId === "latentsync-1.5-mlx-fidelity-brow") return "高精度 · LatentSync 1.5";
    return modelId?.startsWith("latentsync-")
        ? "高精度 · LatentSync"
        : modelId?.toLowerCase().includes("musetalk") ? "低精度 · MuseTalk" : modelId ? "其他口型" : "未配置";
}
export function narrationSegmentStatus(status: CreationTaskNarrationSegment["status"]) {
    if (status === "ready")
        return "可试听";
    if (status === "generating")
        return "正在生成";
    if (status === "pending")
        return "等待生成";
    return "生成失败";
}
export function personRenderStageDetail(status: CreationTaskPersonRender["status"]) {
    if (status === "ready")
        return "口型已生成";
    if (status === "failed")
        return "口型生成失败";
    return "口型生成中";
}
