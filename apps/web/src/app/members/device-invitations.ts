import type { CompanionContext } from "@/lib/api/companion";
import { DeviceAccountRequestError, isUuid, requestDeviceAccount } from "./device-account-request";

export type DeviceInvite = {
  id: string;
  token: string;
  expires_at: string;
  target_workspace_id: string;
};

export async function reserveMemberSpace(context: CompanionContext, scope: AbortSignal, name: string) {
  const { workspace_id } = await requestDeviceAccount(context, scope, "/api/device-member-spaces", "POST", { name });
  if (!isUuid(workspace_id) || workspace_id === context.workspace_id) throw new DeviceAccountRequestError("unknown");
  return workspace_id;
}

export async function issueDeviceInvite(context: CompanionContext, scope: AbortSignal, target: string): Promise<DeviceInvite> {
  const { id, token, expires_at, target_workspace_id } = await requestDeviceAccount(context, scope, "/api/device-invites", "POST", {
    target_workspace_id: target,
  });
  if (!isUuid(id) || typeof token !== "string" || !/^[0-9a-f]{64}$/.test(token) ||
      typeof expires_at !== "string" || !Number.isFinite(Date.parse(expires_at)) || target_workspace_id !== target) {
    throw new DeviceAccountRequestError("unknown");
  }
  return { id, token, expires_at, target_workspace_id };
}

export async function revokeDeviceInvite(context: CompanionContext, scope: AbortSignal, id: string) {
  const receipt = await requestDeviceAccount(context, scope, `/api/device-invites/${encodeURIComponent(id)}`, "DELETE");
  // Either result confirms the original invite is revoked: false means it was already revoked.
  if (receipt.id !== id || typeof receipt.revoked !== "boolean") throw new DeviceAccountRequestError("unknown");
}
