import type { SupabaseClient } from '@supabase/supabase-js';

type WorkspaceMembership = { workspace_id: string; role: 'owner' | 'member' };
type WorkspaceReadClient = Pick<SupabaseClient, 'from'>;

export class WorkspaceAccessDeniedError extends Error {}

function isWorkspaceMembership(value: unknown): value is WorkspaceMembership {
  if (!value || typeof value !== 'object') return false;
  const { workspace_id, role } = value as Partial<WorkspaceMembership>;
  return typeof workspace_id === 'string' && workspace_id.length > 0
    && (role === 'owner' || role === 'member');
}

export async function readWorkspaceMembership(
  supabase: WorkspaceReadClient, userId: string, accessToken: string | null,
): Promise<{ membership: WorkspaceMembership | null; selectedByDevice: boolean }> {
  const { data, error } = await supabase
    .from('workspace_members')
    .select('workspace_id, role')
    .eq('user_id', userId)
    .order('created_at', { ascending: true });
  if (error || !Array.isArray(data) || !data.every(isWorkspaceMembership)) {
    throw new Error('Unable to read the verified account memberships');
  }
  const port = process.env.API_PORT;
  if (data.length === 0 || !port) {
    return { membership: data.find(row => row.role === 'owner') ?? data[0] ?? null, selectedByDevice: false };
  }

  if (!accessToken || !/^[1-9][0-9]{0,4}$/.test(port) || Number(port) > 65535) {
    throw new Error('Unable to confirm the current device workspace');
  }
  const response = await fetch(`http://127.0.0.1:${port}/api/device-workspace`, {
    method: 'GET',
    headers: { Authorization: `Bearer ${accessToken}` },
    cache: 'no-store',
    redirect: 'error',
    signal: AbortSignal.timeout(10_000),
  });
  if (response.status === 403) throw new WorkspaceAccessDeniedError();
  if (!response.ok) throw new Error('Unable to confirm the current device workspace');
  const selection: { workspace_id?: unknown } | null = await response.json();
  const membership = data.find(row => row.workspace_id === selection?.workspace_id);
  if (!membership) throw new Error('Unable to confirm the current device workspace');
  return { membership, selectedByDevice: true };
}

export async function readWorkspaceOnboarding(
  supabase: WorkspaceReadClient, userId: string, workspaceId: string,
): Promise<boolean> {
  const { data, error } = await supabase
    .from('onboarding_states')
    .select('workspace_id, completed_at')
    .eq('user_id', userId)
    .eq('workspace_id', workspaceId)
    .maybeSingle();
  if (error || (data !== null && (
    data.workspace_id !== workspaceId || (data.completed_at !== null
      && (typeof data.completed_at !== 'string' || !Number.isFinite(Date.parse(data.completed_at))))
  ))) {
    throw new Error('Unable to read onboarding for the selected workspace');
  }
  return data !== null && data.completed_at !== null;
}

/** One server-side projection shared by middleware and desktop UI startup. */
export async function readVerifiedWorkspaceSession(supabase: SupabaseClient) {
  const { data: sessionData } = await supabase.auth.getSession();
  const accessToken = sessionData.session?.access_token;
  const { data, error } = accessToken ? await supabase.auth.getClaims(accessToken) : { data: null, error: null };
  if (!accessToken || error || !data?.claims?.sub) {
    return { userId: null, accessToken: null, workspaceId: null, onboardingComplete: false,
      onboardingReadFailed: false, workspaceAccessDenied: false };
  }
  const account = { userId: data.claims.sub, accessToken };
  try {
    const { membership } = await readWorkspaceMembership(supabase, account.userId, account.accessToken);
    const workspaceId = membership?.workspace_id ?? null;
    const onboardingComplete = workspaceId === null ? false : await readWorkspaceOnboarding(supabase, account.userId, workspaceId);
    return { ...account, workspaceId, onboardingComplete, onboardingReadFailed: false, workspaceAccessDenied: false };
  } catch (cause) {
    const workspaceAccessDenied = cause instanceof WorkspaceAccessDeniedError;
    return { ...account, workspaceId: null, onboardingComplete: false,
      onboardingReadFailed: !workspaceAccessDenied, workspaceAccessDenied };
  }
}
