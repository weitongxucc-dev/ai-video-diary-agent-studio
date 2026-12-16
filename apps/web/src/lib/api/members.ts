import type { LocalMember, LocalMemberListResponse } from '../types/members';
export type { LocalMember, LocalMemberListResponse } from '../types/members';
import { ApiRequestError, request } from './transport';
// Only known member refusals have safe, actionable copy. A transport failure
// does not tell us whether a write took effect.
const memberRefusals = new Map([
    ["成员名已存在", "成员名已存在，请换一个名称。"],
    ["成员名不能为空", "请填写成员名称。"],
    ["邀请码无效或已使用", "邀请码无效或已使用，请向邀请人索取新邀请码。"],
    ["使用名额已满：包含主账号在内上限五人", "使用名额已满，当前空间最多容纳 5 人。"],
    ["至少保留一个 owner", "请至少保留一位空间所有者。"],
    ["成员不存在", "这位成员已不在列表中，请刷新成员列表。"],
]);

export function membersErrorMessage(cause: unknown, operation: "join" | "invite" | "change" = "change"): string {
    if (cause instanceof ApiRequestError && (cause.status === 401 || cause.status === 403)) {
        return "当前无法操作，请核对身份和空间权限。";
    }
    if (cause instanceof ApiRequestError && [400, 404, 409, 422].includes(cause.status)) {
        try {
            const detail = JSON.parse(cause.message)?.detail;
            const message = memberRefusals.get(detail);
            if (message) return message;
        } catch {
            // An unreadable response gives no evidence about the operation.
        }
        return "成员操作被拒绝，请刷新列表并核对空间权限。";
    }
    if (operation === "join") return "还不能确认是否已加入，请先联系邀请人核对成员列表。";
    if (operation === "invite") return "还不能确认是否已生成新邀请码，请先与受邀人核对加入情况。";
    return "还不能确认更改是否生效，请先刷新成员列表。";
}
export function listLocalMembers(): Promise<LocalMemberListResponse> {
    return request<LocalMemberListResponse>("/api/members");
}
export function addLocalMember(input: {
    name: string;
    role?: "owner" | "member";
}): Promise<LocalMember> {
    return request<LocalMember>("/api/members", { method: "POST", body: JSON.stringify(input) });
}
export function removeLocalMember(memberId: string): Promise<{
    deleted: string;
}> {
    return request<{
        deleted: string;
    }>(`/api/members/${encodeURIComponent(memberId)}`, { method: "DELETE" });
}
export function setLocalMemberRole(memberId: string, role: "owner" | "member"): Promise<LocalMember> {
    return request<LocalMember>(`/api/members/${encodeURIComponent(memberId)}`, { method: "PATCH", body: JSON.stringify({ role }) });
}
export function createLocalInviteCode(): Promise<{
    invite_code: string;
}> {
    return request<{
        invite_code: string;
    }>("/api/members/invite-code", { method: "POST" });
}
/**
 * 加入空间。后端 `POST /api/members/join` 返回 `MemberWithTokenResponse`，其
 * `member_token` 是调用方唯一能拿到本人令牌的时机（main.py 的注释：token 只在
 * join 与 whoami 两处暴露）。所以这里如实返回带令牌的类型，调用方必须立刻落盘，
 * 否则后续请求会一直匿名（方案 A 下按 owner 放行，多成员形同虚设）。
 */
export function joinLocalMember(input: {
    code: string;
    name: string;
}): Promise<LocalMember & {
    member_token: string;
}> {
    return request<LocalMember & {
        member_token: string;
    }>("/api/members/join", { method: "POST", body: JSON.stringify(input) });
}
