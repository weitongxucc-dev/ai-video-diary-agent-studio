import type { CompanionIdentity } from "@/lib/api/companion";
import { isUuid } from "./device-account-request";
import type { DeviceMemberGrant } from "./device-members";

export class MemberRevocationProgressError extends Error {}

export function memberRevocationKey(identity: CompanionIdentity) {
  return `yaohe:device-member-removal:v1:${JSON.stringify([identity.member_id, identity.device_id, identity.workspace_id])}`;
}

export function readMemberRevocation(identity: CompanionIdentity): DeviceMemberGrant | null {
  try {
    const raw = localStorage.getItem(memberRevocationKey(identity));
    if (raw === null) return null;
    const value = JSON.parse(raw) as Partial<DeviceMemberGrant> | null;
    if (isUuid(value?.member_id) && typeof value?.revision === "string" && value.revision.length > 0) {
      return { member_id: value.member_id, revision: value.revision };
    }
  } catch {
    // Missing and unreadable records have different effects on authorization actions.
  }
  throw new MemberRevocationProgressError();
}

export function withMemberRevocation<T>(
  identity: CompanionIdentity,
  scope: AbortSignal,
  action: (pending: DeviceMemberGrant | null, save: (grant: DeviceMemberGrant | null) => void) => Promise<T>,
) {
  if (!navigator.locks) throw new MemberRevocationProgressError();
  const key = memberRevocationKey(identity);
  return navigator.locks.request(key, { ifAvailable: true }, async lock => {
    scope.throwIfAborted();
    if (!lock) throw new MemberRevocationProgressError();
    return action(readMemberRevocation(identity), grant => {
      try {
        if (grant) localStorage.setItem(key, JSON.stringify({ member_id: grant.member_id, revision: grant.revision }));
        else localStorage.removeItem(key);
      } catch {
        throw new MemberRevocationProgressError();
      }
    });
  });
}
