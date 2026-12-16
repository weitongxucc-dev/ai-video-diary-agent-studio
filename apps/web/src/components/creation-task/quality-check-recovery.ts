import { isLocalAuthMode } from "@/lib/auth/routing";
import { readLocalMemberToken } from "@/lib/local-member-auth";
import { readPreflightDraftScope, validDraftId, type DraftScope } from "@/lib/preflight-draft";

export type QualityCheckBaseline = {
    previousCheckId: string | null;
    previousCheckKnown: boolean;
    previousRenderRef: string | null;
};
export type QualityCheckRecovery = { key: string; scope: DraftScope };
export type PendingQualityCheck = QualityCheckBaseline & { key: string; id: string; startedAt: number };
const fields = ["id", "key", "previousCheckId", "previousCheckKnown", "previousRenderRef", "startedAt"];
const locator = (value: unknown) => value === null || typeof value === "string" && value.length > 0 && value.length <= 128;

export async function verifiedQualityCheckScope() {
    const token = isLocalAuthMode() ? readLocalMemberToken() : undefined;
    if (token === null) throw new Error("当前成员未核验");
    const scope = await readPreflightDraftScope();
    if (token !== undefined && token !== readLocalMemberToken()) throw new Error("当前成员已变化");
    return scope;
}

export async function qualityCheckRecovery(scope: DraftScope, taskId: string, versionId: string, outputUrl: string): Promise<QualityCheckRecovery> {
    const bytes = new TextEncoder().encode(JSON.stringify([scope.memberId, scope.workspaceId, taskId, versionId, outputUrl]));
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const key = Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, "0")).join("");
    return { key: `quality-check-start:v1:${key}`, scope };
}

// Callers verify the current member and task access before touching storage.
export function readPendingQualityCheck(storage: Storage, recovery: QualityCheckRecovery): PendingQualityCheck | null {
    const raw = storage.getItem(recovery.key);
    if (raw === null) return null;
    const value = raw.length <= 1024 ? JSON.parse(raw) : null;
    if (!value || Object.keys(value).length !== fields.length || fields.some(field => !Object.hasOwn(value, field))
        || value.key !== recovery.key || typeof value.id !== "string" || !validDraftId(value.id)
        || typeof value.previousCheckKnown !== "boolean" || !locator(value.previousCheckId) || !locator(value.previousRenderRef)
        || !Number.isSafeInteger(value.startedAt) || value.startedAt < 0) throw new Error("原检查记录无法核对");
    return value;
}

export function rememberQualityCheck(storage: Storage, recovery: QualityCheckRecovery, baseline: QualityCheckBaseline): PendingQualityCheck | null {
    if (readPendingQualityCheck(storage, recovery)) return null;
    const pending = { ...baseline, key: recovery.key, id: crypto.randomUUID(), startedAt: Date.now() };
    storage.setItem(recovery.key, JSON.stringify(pending));
    return pending;
}

export function forgetQualityCheck(storage: Storage, recovery: QualityCheckRecovery, id: string): boolean {
    if (readPendingQualityCheck(storage, recovery)?.id !== id) return false;
    storage.removeItem(recovery.key);
    return true;
}
