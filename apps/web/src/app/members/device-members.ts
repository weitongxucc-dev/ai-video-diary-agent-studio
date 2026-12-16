import type { CompanionContext } from "@/lib/api/companion";
import { DeviceAccountRequestError, isUuid, requestDeviceAccount } from "./device-account-request";

export type DeviceMember = {
  member_id: string;
  name: string | null;
  role: "owner" | "member";
  revision: string;
};

export type DeviceMemberGrant = Pick<DeviceMember, "member_id" | "revision">;
const path = "/api/device-members";

function isDeviceMember(value: unknown): value is DeviceMember {
  if (!value || typeof value !== "object") return false;
  const { member_id, name, role, revision } = value as Partial<DeviceMember>;
  return isUuid(member_id) && (typeof name === "string" || name === null)
    && (role === "owner" || role === "member") && typeof revision === "string" && revision.length > 0;
}

export async function listDeviceMembers(context: CompanionContext, scope: AbortSignal): Promise<DeviceMember[]> {
  const { items } = await requestDeviceAccount(context, scope, path, "GET");
  if (!Array.isArray(items) || !items.every(isDeviceMember)
      || new Set(items.map(member => member.member_id)).size !== items.length
      || context.role !== "owner"
      || items.filter(member => member.role === "owner").length !== 1
      || !items.some(member => member.role === "owner" && member.member_id === context.member_id)) {
    throw new DeviceAccountRequestError("unknown");
  }
  return items;
}

export async function revokeDeviceMember(context: CompanionContext, scope: AbortSignal, grant: DeviceMemberGrant) {
  const result = await requestDeviceAccount(context, scope, `${path}/${encodeURIComponent(grant.member_id)}/revoke`,
    "POST", { revision: grant.revision });
  if (result.member_id !== grant.member_id || typeof result.revoked !== "boolean") {
    throw new DeviceAccountRequestError("unknown");
  }
  return result.revoked;
}
