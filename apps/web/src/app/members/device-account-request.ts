import type { CompanionContext } from "@/lib/api/companion";

export class DeviceAccountRequestError extends Error {
  constructor(readonly outcome: "rejected" | "unknown", readonly status?: number) {
    super();
  }
}

export function isUuid(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value);
}

export async function requestDeviceAccount(
  context: CompanionContext,
  scope: AbortSignal,
  path: string,
  method: "GET" | "POST" | "DELETE",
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
    throw new DeviceAccountRequestError("unknown");
  }
  if (!response.ok) {
    const rejected = [400, 401, 403, 409, 422].includes(response.status);
    throw new DeviceAccountRequestError(rejected ? "rejected" : "unknown", response.status);
  }
  try {
    const result: unknown = await response.json();
    if (result && typeof result === "object" && !Array.isArray(result)) {
      return result as Record<string, unknown>;
    }
  } catch {
    // A response we can't read does not establish the outcome.
  }
  throw new DeviceAccountRequestError("unknown");
}
