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
      and (workspace.kind <> 'member_private' or exists (
        select 1 from public.device_members as binding
        where binding.device_id = workspace.provisioned_device_id
          and binding.user_id = caller_id and binding.status = 'active'
      ))
  ) then
    raise exception 'ready workspace membership required' using errcode = '42501';
  end if;

  -- Invite acceptance transfers a reserved, empty workspace. It does not
  -- run personal workspace bootstrap and must not itself finish onboarding.
  -- Seed only the caller's own accepted space on explicit completion.
  insert into public.onboarding_states (workspace_id, user_id, identity_complete)
    select space.id, caller_id, true
    from public.workspaces as space
    where space.id = target_workspace_id and space.kind = 'member_private'
      and space.owner_id = caller_id and space.provisioning_state = 'ready'
  on conflict on constraint onboarding_states_pkey do nothing;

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
