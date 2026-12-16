import type { SupabaseClient } from '@supabase/supabase-js';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
const mocks = vi.hoisted(() => ({ createClient: vi.fn() }));
vi.mock('@/lib/supabase/server', () => ({ createClient: mocks.createClient }));
import { readVerifiedWorkspaceSession } from '../supabase/workspace-session';
import { readWorkspaceSession } from '@/app/auth/workspace-session';

const invited = 'invited-space';
const personal = 'personal-space';
const userId = 'user-a';
const lookupError = { message: 'private database diagnostic' };
type Membership = { role: 'owner' | 'member'; workspace_id: string };
type OnboardingRow = { workspace_id: string; completed_at: string | null };

function selfOwner(workspace_id: string): Membership {
  return { workspace_id, role: 'owner' };
}

function fixture({
  subject = userId as string | null,
  token = 'server-only-token' as string | null,
  memberships = [selfOwner(invited)],
  onboarding = [{ workspace_id: invited, completed_at: '2026-10-18' }] as OnboardingRow[],
  readError = false,
} = {}) {
  const membershipQuery = {
    select: vi.fn().mockReturnThis(),
    eq: vi.fn().mockReturnThis(),
    order: vi.fn(async () => ({ data: memberships, error: null as typeof lookupError | null })),
  };
  const onboardingQuery = {
    select: vi.fn().mockReturnThis(),
    eq: vi.fn().mockReturnThis(),
    maybeSingle: vi.fn(async () => {
      const selected = onboardingQuery.eq.mock.calls.find(([column]) => column === 'workspace_id')?.[1];
      return { data: onboarding.find(row => row.workspace_id === selected) ?? null, error: readError ? lookupError : null };
    }),
  };
  const client = {
    auth: {
      getClaims: vi.fn(async () => ({ data: { claims: subject ? { sub: subject } : null }, error: null })),
      getSession: vi.fn(async () => ({ data: { session: token ? { access_token: token } : null } })),
    },
    from: vi.fn((table: string) => table === 'workspace_members' ? membershipQuery : onboardingQuery),
  };
  return { client: client as unknown as SupabaseClient, auth: client.auth, membershipQuery, onboardingQuery, from: client.from };
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubEnv('API_PORT', undefined);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it('selects the oldest owner membership and reads only that workspace onboarding row for the verified subject', async () => {
  const current = fixture({
    memberships: [{ workspace_id: 'older-shared-space', role: 'member' }, selfOwner(invited), selfOwner(personal)],
    onboarding: [{ workspace_id: personal, completed_at: null }, { workspace_id: invited, completed_at: '2026-10-18' }],
  });

  expect(await readVerifiedWorkspaceSession(current.client)).toMatchObject({
    userId, workspaceId: invited, onboardingComplete: true, onboardingReadFailed: false,
  });
  expect(current.from.mock.calls).toEqual([['workspace_members'], ['onboarding_states']]);
  expect(current.membershipQuery.eq).toHaveBeenCalledExactlyOnceWith('user_id', userId);
  expect(current.membershipQuery.order).toHaveBeenCalledExactlyOnceWith('created_at', { ascending: true });
  expect(current.onboardingQuery.eq.mock.calls).toEqual([['user_id', userId], ['workspace_id', invited]]);
});

it('matches the API fallback to the oldest member when no owner exists', async () => {
  const current = fixture({
    memberships: [{ workspace_id: invited, role: 'member' }, { workspace_id: personal, role: 'member' }],
  });
  expect(await readVerifiedWorkspaceSession(current.client)).toMatchObject({ workspaceId: invited, onboardingComplete: true });
});

it('does not use another workspace completion when the selected workspace has no onboarding row', async () => {
  const current = fixture({
    memberships: [selfOwner(invited), selfOwner(personal)],
    onboarding: [{ workspace_id: personal, completed_at: '2026-10-18' }],
  });
  expect(await readVerifiedWorkspaceSession(current.client)).toMatchObject({
    workspaceId: invited, onboardingComplete: false, onboardingReadFailed: false,
  });
});

it.each([
  { port: '49151', workspaceId: invited, complete: true },
  { port: '49152', workspaceId: personal, complete: false },
])('reads only the workspace selected by device $port for the same account', async ({ port, workspaceId, complete }) => {
  vi.stubEnv('API_PORT', port);
  const selectDevice = vi.fn().mockResolvedValue(Response.json({ workspace_id: workspaceId }));
  vi.stubGlobal('fetch', selectDevice);
  const current = fixture({
    memberships: [selfOwner(invited), selfOwner(personal)],
    onboarding: [{ workspace_id: invited, completed_at: '2026-10-18' }],
  });

  expect(await readVerifiedWorkspaceSession(current.client)).toMatchObject({
    userId, workspaceId, onboardingComplete: complete, onboardingReadFailed: false,
  });
  expect(current.auth.getClaims).toHaveBeenCalledExactlyOnceWith('server-only-token');
  expect(current.onboardingQuery.eq.mock.calls).toEqual([['user_id', userId], ['workspace_id', workspaceId]]);
  expect(selectDevice).toHaveBeenCalledExactlyOnceWith(`http://127.0.0.1:${port}/api/device-workspace`, {
    method: 'GET',
    headers: { Authorization: 'Bearer server-only-token' },
    cache: 'no-store',
    redirect: 'error',
    signal: expect.any(AbortSignal),
  });
});

it('checks the sole membership on this computer before reading its completed onboarding', async () => {
  vi.stubEnv('API_PORT', '49151');
  const selectDevice = vi.fn().mockResolvedValue(Response.json({ workspace_id: invited }));
  vi.stubGlobal('fetch', selectDevice);
  expect(await readVerifiedWorkspaceSession(fixture().client)).toMatchObject({
    workspaceId: invited, onboardingComplete: true, onboardingReadFailed: false, workspaceAccessDenied: false,
  });
  expect(selectDevice).toHaveBeenCalledOnce();
});

it('preserves the verified identity when the only workspace belongs to another computer', async () => {
  vi.stubEnv('API_PORT', '49151');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 403 })));
  const current = fixture();

  expect(await readVerifiedWorkspaceSession(current.client)).toEqual({
    userId, accessToken: 'server-only-token', workspaceId: null,
    onboardingComplete: false, onboardingReadFailed: false, workspaceAccessDenied: true,
  });
  expect(current.onboardingQuery.maybeSingle).not.toHaveBeenCalled();
});

it.each([
  ['unknown workspace', () => Response.json({ workspace_id: 'not-this-accounts-workspace' })],
  ['unavailable', () => new Response(null, { status: 503 })],
  ['redirected', () => Response.redirect('http://example.invalid/')],
  ['unreadable response', () => new Response('unreadable')],
  ['unreachable', () => { throw new Error('private transport detail'); }],
])('keeps device selection unavailable without using account defaults when %s', async (_name, response) => {
  vi.stubEnv('API_PORT', '49151');
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => response()));
  const current = fixture({ memberships: [selfOwner(invited), selfOwner(personal)] });

  expect(await readVerifiedWorkspaceSession(current.client)).toMatchObject({
    userId, workspaceId: null, onboardingComplete: false, onboardingReadFailed: true, workspaceAccessDenied: false,
  });
  expect(current.onboardingQuery.maybeSingle).not.toHaveBeenCalled();
});

it('returns a scoped ready snapshot without exposing credentials to the client', async () => {
  mocks.createClient.mockResolvedValue(fixture().client);
  const snapshot = await readWorkspaceSession();
  expect(snapshot).toEqual({ status: 'ready', userId, workspaceId: invited });
  expect(JSON.stringify(snapshot)).not.toContain('server-only-token');
});

it('does not enable workspace business before onboarding completion', async () => {
  mocks.createClient.mockResolvedValue(fixture({ onboarding: [{ workspace_id: invited, completed_at: null }] }).client);
  expect(await readWorkspaceSession()).toEqual({ status: 'onboarding', userId });
});

it.each([{ subject: null }, { token: null }])('does not accept an unverified subject or a missing token: %j', async identity => {
  const current = fixture(identity);
  mocks.createClient.mockResolvedValueOnce(current.client);
  expect(await readWorkspaceSession()).toEqual({ status: 'signed_out' });
  expect(current.from).not.toHaveBeenCalled();
});

it('treats membership read failures as unavailable without probing other workspaces', async () => {
  const current = fixture();
  current.membershipQuery.order.mockResolvedValueOnce({ data: [], error: lookupError });
  const result = await readVerifiedWorkspaceSession(current.client);
  expect(result).toMatchObject({ userId, workspaceId: null, onboardingComplete: false, onboardingReadFailed: true });
  expect(current.from).toHaveBeenCalledExactlyOnceWith('workspace_members');
});

it('keeps failed readiness reads unavailable without returning raw diagnostics', async () => {
  mocks.createClient.mockResolvedValue(fixture({ readError: true }).client);
  expect(await readWorkspaceSession()).toEqual({ status: 'unavailable' });
  mocks.createClient.mockRejectedValue(new Error('private configuration detail'));
  expect(await readWorkspaceSession()).toEqual({ status: 'unavailable' });
});

it('keeps the verified account when the workspace lookup itself rejects', async () => {
  const current = fixture();
  current.onboardingQuery.maybeSingle.mockRejectedValueOnce(new Error('private diagnostic'));
  const result = await readVerifiedWorkspaceSession(current.client);
  expect(result).toMatchObject({ userId, onboardingComplete: false, onboardingReadFailed: true });
  expect(JSON.stringify(result)).not.toContain('private diagnostic');
});
