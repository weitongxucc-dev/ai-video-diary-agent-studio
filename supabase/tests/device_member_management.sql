-- Run against an isolated database with the project migrations applied.
begin;

do $test$
declare
  qa_owner constant uuid := '10000000-0000-4000-8000-000000000001';
  qa_member constant uuid := '10000000-0000-4000-8000-000000000002';
  other_owner_id constant uuid := '10000000-0000-4000-8000-000000000003';
  qa_device constant uuid := '20000000-0000-4000-8000-000000000001';
  other_device_id constant uuid := '20000000-0000-4000-8000-000000000002';
  proof constant text := repeat('ab', 32);
  other_proof constant text := repeat('cd', 32);
  member_space uuid;
  other_space uuid;
  invite record;
  other_invite record;
  roster jsonb;
  original_joined_at timestamptz;
  new_joined_at timestamptz;
begin
  insert into auth.users (id, raw_user_meta_data) values
    (qa_owner, '{"display_name":"QA Owner"}'),
    (qa_member, '{"display_name":"QA Member"}'),
    (other_owner_id, '{}');
  insert into public.devices (id, owner_user_id, proof_digest) values
    (qa_device, qa_owner, sha256(decode(proof, 'hex'))),
    (other_device_id, other_owner_id, sha256(decode(other_proof, 'hex')));

  if has_table_privilege('authenticated', 'public.device_members', 'SELECT')
      or has_table_privilege('authenticated', 'public.device_members', 'UPDATE')
      or has_function_privilege('anon', 'public.device_list_members(uuid,text)', 'EXECUTE')
      or has_function_privilege('anon', 'public.device_revoke_member_access(uuid,text,uuid,timestamptz)', 'EXECUTE') then
    raise exception 'direct membership access or anonymous RPC was granted';
  end if;

  set local role authenticated;
  perform set_config('request.jwt.claim.sub', qa_owner::text, true);
  member_space := public.device_create_member_space(qa_device, proof, 'QA private space');
  select * into strict invite from public.device_create_invite(qa_device, proof, member_space, 3600);
  perform set_config('request.jwt.claim.sub', other_owner_id::text, true);
  other_space := public.device_create_member_space(other_device_id, other_proof, 'Other device space');
  select * into strict other_invite from public.device_create_invite(other_device_id, other_proof, other_space, 3600);
  perform set_config('request.jwt.claim.sub', qa_member::text, true);
  perform public.device_accept_invite(qa_device, proof, invite.invite_token);
  perform public.device_accept_invite(other_device_id, other_proof, other_invite.invite_token);
  perform public.device_member_context(qa_device, proof, member_space);
  if exists (select 1 from public.onboarding_states where workspace_id = member_space and completed_at is not null) then
    raise exception 'acceptance completed onboarding without a preflight';
  end if;
  begin
    perform public.complete_own_onboarding(member_space);
    raise exception 'personal setup completed a member workspace';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_complete_onboarding(qa_device, other_proof, member_space);
    raise exception 'invalid native proof completed a member workspace';
  exception when insufficient_privilege then null;
  end;
  if public.device_complete_onboarding(qa_device, proof, member_space) is distinct from true then
    raise exception 'completion did not update the accepted workspace';
  end if;
  if not exists (
      select 1 from public.onboarding_states where workspace_id = member_space
        and user_id = qa_member and completed_at is not null
  ) then
    raise exception 'member could not complete onboarding for their accepted workspace';
  end if;

  begin
    perform public.device_list_members(qa_device, proof);
    raise exception 'a regular member read the owner roster';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_revoke_member_access(qa_device, proof, qa_owner, now());
    raise exception 'a regular member could revoke the owner';
  exception when insufficient_privilege then null;
  end;

  perform set_config('request.jwt.claim.sub', qa_owner::text, true);
  select jsonb_agg(to_jsonb(listed)) into roster from public.device_list_members(qa_device, proof) as listed;
  if jsonb_array_length(roster) is distinct from 2 or
      not roster @> jsonb_build_array(
        jsonb_build_object('member_id', qa_owner, 'name', 'QA Owner', 'role', 'owner', 'status', 'active'),
        jsonb_build_object('member_id', qa_member, 'name', 'QA Member', 'role', 'member', 'status', 'active')
      ) then
    raise exception 'the owner roster does not match this device';
  end if;
  select listed.joined_at into strict original_joined_at
    from public.device_list_members(qa_device, proof) as listed where listed.member_id = qa_member;
  begin
    perform public.device_list_members(qa_device, other_proof);
    raise exception 'wrong native proof read the roster';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_list_members(other_device_id, other_proof);
    raise exception 'another device roster was exposed';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_revoke_member_access(other_device_id, other_proof, qa_member, original_joined_at);
    raise exception 'the owner of another device revoked this binding';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_revoke_member_access(qa_device, proof, qa_owner, original_joined_at);
    raise exception 'the owner revoked their own access';
  exception when insufficient_privilege then null;
  end;

  if public.device_revoke_member_access(qa_device, proof, qa_member, original_joined_at) is distinct from true then
    raise exception 'first revocation must change the binding';
  end if;
  if public.device_revoke_member_access(qa_device, proof, qa_member, original_joined_at) is distinct from false then
    raise exception 'a same-binding replay must be idempotent';
  end if;
  if (select count(*) from public.device_list_members(qa_device, proof)) <> 1 then
    raise exception 'the active roster still contains the revoked member';
  end if;
  if public.device_creation_permit(qa_device, proof, qa_member, member_space) or
      not public.device_creation_permit(other_device_id, other_proof, qa_member, other_space) then
    raise exception 'revocation did not isolate device-specific creation permits';
  end if;
  perform set_config('request.jwt.claim.sub', qa_member::text, true);
  begin
    perform public.device_complete_onboarding(qa_device, proof, member_space);
    raise exception 'revoked member could complete onboarding';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_member_context(qa_device, proof, member_space);
    raise exception 'the revoked member passed existing companion authorization';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.device_accept_invite(qa_device, proof, invite.invite_token);
    raise exception 'the originally accepted invite restored revoked access';
  exception when check_violation then null;
  end;
  perform public.device_member_context(other_device_id, other_proof, other_space);

  reset role;
  if not exists (
    select 1 from public.device_members as membership
    where membership.device_id = qa_device
      and membership.user_id = qa_member and membership.status = 'left'
      and membership.joined_at = original_joined_at
  ) or not exists (
    select 1 from public.workspace_members as membership
    where membership.workspace_id = member_space and membership.user_id = qa_member
  ) or not exists (
    select 1 from public.device_invites as accepted
    where accepted.id = invite.invite_id and accepted.accepted_by = qa_member and accepted.accepted_at is not null
  ) then
    raise exception 'the original binding, private workspace, or invite history was removed';
  end if;

  -- A later binding is simulated here. No rejoin operation is introduced by this migration.
  new_joined_at := original_joined_at + interval '1 microsecond';
  update public.device_members as membership set joined_at = new_joined_at, status = 'active'
    where membership.device_id = qa_device and membership.user_id = qa_member;
  set local role authenticated;
  perform set_config('request.jwt.claim.sub', qa_owner::text, true);
  begin
    perform public.device_revoke_member_access(qa_device, proof, qa_member, original_joined_at);
    raise exception 'a stale confirmation revoked the later binding';
  exception when check_violation then null;
  end;
  if not exists (
    select 1 from public.device_list_members(qa_device, proof) as listed
    where listed.member_id = qa_member and listed.joined_at = new_joined_at
  ) then
    raise exception 'the new binding must remain active after a stale request';
  end if;
  if public.device_revoke_member_access(qa_device, proof, qa_member, new_joined_at) is distinct from true then
    raise exception 'the new binding must be explicitly revocable';
  end if;
  reset role;
end;
$test$;

rollback;
