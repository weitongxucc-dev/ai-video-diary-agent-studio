import type { CompanionContext } from "@/lib/api/companion";

export type DeviceInvite = {
  id: string;
  token: string;
  expires_at: string;
  target_workspace_id: string;
};

export class InvitationRequestError extends Error {
  constructor(readonly outcome: "rejected" | "unknown", readonly status?: number) {
    super();
  }
}

export function isUuid(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value);
}

async function invitationRequest(
  context: CompanionContext,
  scope: AbortSignal,
  path: string,
  method: "POST" | "DELETE",
  body?: object,
): Promise<Record<string, unknown>> {
  scope.throwIfAborted();
  let response: Response;
  try {
    response = await fetch(path, {
      method, credentials: "same-origin", redirect: "error", cache: "no-store",
      signal: AbortSignal.any([scope, AbortSignal.timeout(30_000)]),
      headers: {
        Authorization: `Bearer ${context.accessToken}`,
        "X-Workspace-Id": context.workspace_id,
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new InvitationRequestError("unknown");
  }
  if (!response.ok) {
    const rejected = [400, 401, 403, 409, 422].includes(response.status);
    throw new InvitationRequestError(rejected ? "rejected" : "unknown", response.status);
  }
  try {
    const result: unknown = await response.json();
    if (result && typeof result === "object" && !Array.isArray(result)) {
      return result as Record<string, unknown>;
    }
  } catch {
    // A response we can't read does not establish that the write failed.
  }
  throw new InvitationRequestError("unknown");
}

export async function reserveMemberSpace(context: CompanionContext, scope: AbortSignal, name: string) {
  const { workspace_id } = await invitationRequest(context, scope, "/api/device-member-spaces", "POST", { name });
  if (!isUuid(workspace_id) || workspace_id === context.workspace_id) throw new InvitationRequestError("unknown");
  return workspace_id;
}

export async function issueDeviceInvite(context: CompanionContext, scope: AbortSignal, target: string): Promise<DeviceInvite> {
  const { id, token, expires_at, target_workspace_id } = await invitationRequest(context, scope, "/api/device-invites", "POST", {
    target_workspace_id: target,
  });
  if (!isUuid(id) || typeof token !== "string" || !/^[0-9a-f]{64}$/.test(token) ||
      typeof expires_at !== "string" || !Number.isFinite(Date.parse(expires_at)) || target_workspace_id !== target) {
    throw new InvitationRequestError("unknown");
  }
  return { id, token, expires_at, target_workspace_id };
}

export async function revokeDeviceInvite(context: CompanionContext, scope: AbortSignal, id: string) {
  const receipt = await invitationRequest(context, scope, `/api/device-invites/${encodeURIComponent(id)}`, "DELETE");
  // Either result confirms the original invite is revoked: false means it was already revoked.
  if (receipt.id !== id || typeof receipt.revoked !== "boolean") throw new InvitationRequestError("unknown");
}
