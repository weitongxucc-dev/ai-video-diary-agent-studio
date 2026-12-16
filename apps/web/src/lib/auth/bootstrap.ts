import type { SupabaseClient } from "@supabase/supabase-js";
import { readWorkspaceMembership, readWorkspaceOnboarding, WorkspaceAccessDeniedError } from "../supabase/workspace-session";

type BootstrapRpcResult = {
  workspace_id: string;
  onboarding_complete: boolean;
};

type BootstrapClient = {
  rpc(
    name: "bootstrap_personal_workspace",
    args: { workspace_name: string },
  ): PromiseLike<{ data: BootstrapRpcResult[] | null; error: { message: string } | null }>;
};

export type BootstrapResult =
  | { ok: true; workspaceId: string; nextPath: "/" | "/onboarding" }
  | { ok: false; message: string };

export const WORKSPACE_BOOTSTRAP_ERROR =
  "账号已登录，但个人工作区初始化失败。请稍后重试；问题持续时请联系内测管理员。";

export const WORKSPACE_LOOKUP_ERROR =
  "账号已登录，但暂时无法核验工作区。请稍后重试；问题持续时请联系内测管理员。";

export const WORKSPACE_ACCESS_DENIED =
  "当前账号无权使用这台电脑。请联系主账号核对访问权限，或换一个账号登录。";

function personalWorkspaceName(account: string | undefined): string {
  const ownerName = account?.split("@")[0]?.trim() || "我的";
  return `${ownerName.slice(0, 68)}的创作空间`;
}

export async function bootstrapPersonalWorkspace(
  client: BootstrapClient,
  account?: string,
): Promise<BootstrapResult> {
  const { data, error } = await client.rpc("bootstrap_personal_workspace", {
    workspace_name: personalWorkspaceName(account),
  });

  const bootstrap = data?.[0];
  if (error || !bootstrap?.workspace_id) {
    return {
      ok: false,
      message: WORKSPACE_BOOTSTRAP_ERROR,
    };
  }

  return {
    ok: true,
    workspaceId: bootstrap.workspace_id,
    nextPath: bootstrap.onboarding_complete ? "/" : "/onboarding",
  };
}

export async function resolveLoginWorkspace(
  client: Pick<SupabaseClient, "from"> & BootstrapClient,
  verifiedUserId: string,
  accessToken: string | null,
  account?: string,
): Promise<BootstrapResult> {
  try {
    const { membership, selectedByDevice } = await readWorkspaceMembership(client, verifiedUserId, accessToken);
    if (membership && (selectedByDevice || membership.role === "owner")) {
      const workspaceId = membership.workspace_id;
      const complete = await readWorkspaceOnboarding(client, verifiedUserId, workspaceId);
      return { ok: true, workspaceId, nextPath: complete ? "/" : "/onboarding" };
    }
  } catch (cause) {
    return { ok: false, message: cause instanceof WorkspaceAccessDeniedError ? WORKSPACE_ACCESS_DENIED : WORKSPACE_LOOKUP_ERROR };
  }

  return bootstrapPersonalWorkspace(client, account);
}
