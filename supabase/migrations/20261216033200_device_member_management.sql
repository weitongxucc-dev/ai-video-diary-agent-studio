-- Only the current device owner with native device proof may manage its roster.
-- Directory access does not grant access to member workspaces or their contents.
create function public.device_list_members(
  target_device_id uuid, device_proof text
)
returns table (member_id uuid, name text, role text, status text, joined_at timestamptz)
language plpgsql stable security definer set search_path = ''
as $$
begin
  perform app_private.require_trusted_device(target_device_id, device_proof, auth.uid(), true);

  return query
    select member.user_id, profile.display_name, member.role, member.status, member.joined_at
    from public.device_members as member
    left join public.profiles as profile on profile.id = member.user_id
    where member.device_id = target_device_id and member.status = 'active'
    order by (member.role = 'owner') desc, member.joined_at, member.user_id;
end;
$$;

create function public.device_revoke_member_access(
  target_device_id uuid, device_proof text, target_member_id uuid, expected_joined_at timestamptz
)
returns boolean
language plpgsql security definer set search_path = ''
as $$
declare
  caller_id uuid := auth.uid();
  current_joined_at timestamptz;
  current_status text;
begin
  perform app_private.require_trusted_device(target_device_id, device_proof, caller_id, true);
  if expected_joined_at is null then
    raise exception 'original device membership required' using errcode = '22023';
  end if;
  if target_member_id = caller_id then
    raise exception 'device owner cannot revoke their own access' using errcode = '42501';
  end if;

  -- Use the same lock as invite acceptance and seat accounting.
  perform 1 from public.devices as device where device.id = target_device_id for update;
  perform app_private.require_trusted_device(target_device_id, device_proof, caller_id, true);

  select member.joined_at, member.status into current_joined_at, current_status
  from public.device_members as member
  where member.device_id = target_device_id and member.user_id = target_member_id
    and member.role = 'member'
  for update;
  if not found then
    raise exception 'device member not found' using errcode = '42501';
  end if;
  if current_joined_at <> expected_joined_at then
    raise exception 'device membership has changed' using errcode = '23514';
  end if;
  if current_status = 'left' then
    return false;
  end if;

  update public.device_members as member
  set status = 'left', updated_at = now()
  where member.device_id = target_device_id and member.user_id = target_member_id;
  return true;
end;
$$;

revoke all on function public.device_list_members(uuid, text) from public, anon, authenticated;
revoke all on function public.device_revoke_member_access(uuid, text, uuid, timestamptz) from public, anon, authenticated;
grant execute on function public.device_list_members(uuid, text) to authenticated;
grant execute on function public.device_revoke_member_access(uuid, text, uuid, timestamptz) to authenticated;

-- The legacy personal bootstrap has no native proof. It must never finish a
-- reserved member space even if a self-service identity row already exists.
create or replace function public.complete_own_onboarding(target_workspace_id uuid)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
declare
  caller_id uuid := auth.uid();
begin
  if caller_id is null then
    raise exception 'authentication required' using errcode = '42501';
  end if;

  if not exists (
    select 1
    from public.workspace_members as member
    join public.workspaces as workspace on workspace.id = member.workspace_id
    where member.workspace_id = target_workspace_id
      and member.user_id = caller_id
      and workspace.provisioning_state = 'ready'
      and workspace.kind <> 'member_private'
  ) then
    raise exception 'ready workspace membership required' using errcode = '42501';
  end if;

  update public.onboarding_states as state
  set local_paths_complete = true,
      ai_connection_complete = true,
      health_check_complete = true,
      first_episode_complete = true,
      completed_at = now()
  where state.workspace_id = target_workspace_id
    and state.user_id = caller_id;

  return found;
end;
$$;

create function public.device_complete_onboarding(
  target_device_id uuid, device_proof text, target_workspace_id uuid
)
returns boolean
language plpgsql security definer set search_path = ''
as $$
declare
  caller_id uuid := auth.uid();
begin
  if caller_id is null or not public.device_creation_permit(
    target_device_id, device_proof, caller_id, target_workspace_id
  ) then
    raise exception 'active device membership required' using errcode = '42501';
  end if;
  if not exists (
    select 1 from public.workspaces
    where id = target_workspace_id and kind = 'member_private'
  ) then
    return public.complete_own_onboarding(target_workspace_id);
  end if;

  -- The trusted host calls only after local storage preflight. Acceptance
  -- alone never completes onboarding or creates a second personal workspace.
  insert into public.onboarding_states as state (
    workspace_id, user_id, identity_complete, local_paths_complete,
    ai_connection_complete, health_check_complete, first_episode_complete, completed_at
  )
  select id, caller_id, true, true, true, true, true, now()
  from public.workspaces
  where id = target_workspace_id and owner_id = caller_id
    and provisioned_device_id = target_device_id and provisioning_state = 'ready'
  on conflict on constraint onboarding_states_pkey do update
    set identity_complete = true, local_paths_complete = true,
        ai_connection_complete = true, health_check_complete = true,
        first_episode_complete = true, completed_at = coalesce(state.completed_at, now())
    where state.user_id = caller_id;
  return found;
end;
$$;

revoke all on function public.device_complete_onboarding(uuid, text, uuid) from public, anon, authenticated;
grant execute on function public.device_complete_onboarding(uuid, text, uuid) to authenticated;
