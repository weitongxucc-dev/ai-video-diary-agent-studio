import type { CompanionIdentity } from "@/lib/api/companion";
import { isUuid } from "./device-account-request";

export type IssuedInvitation = {
  step: "issued";
  name: string;
  id: string;
  expiresAt: string;
  revocation?: "unconfirmed" | "used" | "revoked";
};
export type InvitationProgress =
  | { step: "reserving"; name: string }
  | { step: "reserved" | "issuing"; name: string; target: string }
  | IssuedInvitation;

export class InvitationProgressError extends Error {}

export function invitationProgressKey(identity: CompanionIdentity) {
  return `yaohe:device-invitation:v1:${JSON.stringify([identity.member_id, identity.device_id, identity.workspace_id])}`;
}

function readProgress(key: string): InvitationProgress | null {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return null;
    const value = JSON.parse(raw) as Partial<InvitationProgress> | null;
    if (typeof value?.name === "string" && value.name.trim() && value.name.length <= 80) {
      if (value.step === "reserving") return { step: value.step, name: value.name };
      if ((value.step === "reserved" || value.step === "issuing") && isUuid(value.target)) {
        return { step: value.step, name: value.name, target: value.target };
      }
      if (value.step === "issued" && isUuid(value.id) && typeof value.expiresAt === "string" &&
          Number.isFinite(Date.parse(value.expiresAt)) && (value.revocation === undefined ||
            value.revocation === "unconfirmed" || value.revocation === "used" || value.revocation === "revoked")) {
        return { step: value.step, name: value.name, id: value.id, expiresAt: value.expiresAt, revocation: value.revocation };
      }
    }
  } catch {
    // Unreadable storage must not be treated as an empty history.
  }
  throw new InvitationProgressError();
}

export function readInvitationProgress(identity: CompanionIdentity) {
  return readProgress(invitationProgressKey(identity));
}

export function withInvitationProgress<T>(
  identity: CompanionIdentity,
  scope: AbortSignal,
  action: (current: InvitationProgress | null, save: (progress: InvitationProgress | null) => void) => Promise<T>,
) {
  const key = invitationProgressKey(identity);
  if (!navigator.locks) throw new InvitationProgressError();
  // Keep the read, before-send marker and receipt update exclusive across windows.
  // The marker survives even if the window closes before the response.
  return navigator.locks.request(key, { ifAvailable: true }, async lock => {
    scope.throwIfAborted();
    if (!lock) throw new InvitationProgressError();
    return action(readProgress(key), progress => {
      try {
        if (progress) localStorage.setItem(key, JSON.stringify(progress));
        else localStorage.removeItem(key);
      } catch {
        throw new InvitationProgressError();
      }
    });
  });
}
