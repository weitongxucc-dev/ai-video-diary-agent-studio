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
