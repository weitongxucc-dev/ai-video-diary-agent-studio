import type { SupabaseClient } from '@supabase/supabase-js';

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
  try {
    const { data: onboardingState, error } = await supabase
      .from('onboarding_states')
      .select('workspace_id, completed_at, workspaces!inner(owner_id)')
      .eq('user_id', account.userId)
      .eq('workspaces.owner_id', account.userId)
      .maybeSingle();
    if (!error) return {
      ...account,
      workspaceId: typeof onboardingState?.workspace_id === 'string' ? onboardingState.workspace_id : null,
      onboardingComplete: Boolean(onboardingState?.completed_at),
      onboardingReadFailed: false,
    };
  } catch {
    // A rejected lookup also leaves readiness unverified.
  }
  return { ...account, workspaceId: null, onboardingComplete: false, onboardingReadFailed: true };
}
