import type { SupabaseClient } from '@supabase/supabase-js';

type WorkspaceMembership = { workspace_id: string; role: 'owner' | 'member' };
type WorkspaceReadClient = Pick<SupabaseClient, 'from'>;

function isWorkspaceMembership(value: unknown): value is WorkspaceMembership {
  if (!value || typeof value !== 'object') return false;
  const { workspace_id, role } = value as Partial<WorkspaceMembership>;
  return typeof workspace_id === 'string' && workspace_id.length > 0
    && (role === 'owner' || role === 'member');
}

/** Matches the API's default workspace for an authenticated subject. */
export async function readDefaultWorkspaceMembership(
  supabase: WorkspaceReadClient, userId: string,
): Promise<WorkspaceMembership | null> {
  const { data, error } = await supabase
    .from('workspace_members')
    .select('workspace_id, role')
    .eq('user_id', userId)
    .order('created_at', { ascending: true });
  if (error || !Array.isArray(data) || !data.every(isWorkspaceMembership)) {
    throw new Error('Unable to read the verified account memberships');
  }
  return data.find(row => row.role === 'owner') ?? data[0] ?? null;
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
  const { data, error } = await supabase.auth.getClaims();
  if (error || !data?.claims?.sub) {
    return { userId: null, accessToken: null, workspaceId: null, onboardingComplete: false, onboardingReadFailed: false };
  }
  const { data: sessionData } = await supabase.auth.getSession();
  const account = {
    userId: data.claims.sub,
    accessToken: sessionData.session?.access_token ?? null,
  };
  if (!account.accessToken) {
    return { ...account, workspaceId: null, onboardingComplete: false, onboardingReadFailed: false };
  }
  try {
    const membership = await readDefaultWorkspaceMembership(supabase, account.userId);
    const workspaceId = membership?.workspace_id ?? null;
    const onboardingComplete = workspaceId === null ? false : await readWorkspaceOnboarding(supabase, account.userId, workspaceId);
    return { ...account, workspaceId, onboardingComplete, onboardingReadFailed: false };
  } catch {
    return { ...account, workspaceId: null, onboardingComplete: false, onboardingReadFailed: true };
  }
}
