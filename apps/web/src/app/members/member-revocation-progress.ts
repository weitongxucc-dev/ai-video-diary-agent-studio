import type { CompanionIdentity } from "@/lib/api/companion";
import { isUuid } from "./device-account-request";
import type { DeviceMemberGrant } from "./device-members";

export class MemberRevocationProgressError extends Error {}

export type PendingMemberRevocation = DeviceMemberGrant & { waiting: boolean };

export function memberRevocationKey(identity: CompanionIdentity) {
  return `yaohe:device-member-removal:v1:${JSON.stringify([identity.member_id, identity.device_id, identity.workspace_id])}`;
}

export function readMemberRevocations(identity: CompanionIdentity): PendingMemberRevocation[] {
  try {
    const raw = localStorage.getItem(memberRevocationKey(identity));
    if (raw === null) return [];
    const stored: unknown = JSON.parse(raw);
    const entries = Array.isArray(stored) ? stored : [stored];
    const pending = entries.map((entry: Partial<PendingMemberRevocation> | null) => {
      const waiting = Array.isArray(stored) ? entry?.waiting : true;
      if (!isUuid(entry?.member_id) || typeof entry.revision !== "string" || !entry.revision || typeof waiting !== "boolean") {
        throw new MemberRevocationProgressError();
      }
      return { member_id: entry.member_id, revision: entry.revision, waiting };
    });
    if (new Set(pending.map(entry => entry.member_id)).size === pending.length) return pending;
  } catch {
    // Missing and unreadable records have different effects on authorization actions.
  }
  throw new MemberRevocationProgressError();
}

export function withMemberRevocation<T>(
  identity: CompanionIdentity,
  scope: AbortSignal,
  action: (pending: PendingMemberRevocation[], save: (pending: PendingMemberRevocation[]) => void) => Promise<T>,
) {
  if (!navigator.locks) throw new MemberRevocationProgressError();
  const key = memberRevocationKey(identity);
  return navigator.locks.request(key, { ifAvailable: true }, async lock => {
    scope.throwIfAborted();
    if (!lock) throw new MemberRevocationProgressError();
    return action(readMemberRevocations(identity), pending => {
      try {
        if (pending.length) localStorage.setItem(key, JSON.stringify(pending));
        else localStorage.removeItem(key);
      } catch {
        throw new MemberRevocationProgressError();
      }
    });
  });
}
