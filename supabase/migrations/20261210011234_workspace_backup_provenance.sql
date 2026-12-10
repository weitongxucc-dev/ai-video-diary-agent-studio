-- The portable archive has no authority. This catalogue is outside the
-- archive and can only be accessed through device-authenticated operations.
create table app_private.workspace_backup_receipts (
  receipt_id uuid primary key default gen_random_uuid(),
  member_id uuid not null references auth.users(id) on delete restrict,
  workspace_id uuid not null references public.workspaces(id) on delete restrict,
  source_device_id uuid not null references public.devices(id) on delete restrict,
  scope text not null default 'single_member_workspace_v1' check (scope = 'single_member_workspace_v1'),
  snapshot_sha256 text not null check (snapshot_sha256 ~ '^[0-9a-f]{64}$'),
  manifest_sha256 text not null check (manifest_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  constraint workspace_backup_receipt_identity unique (member_id, workspace_id, snapshot_sha256, manifest_sha256)
);
alter table app_private.workspace_backup_receipts enable row level security;
revoke all on app_private.workspace_backup_receipts from public, anon, authenticated;

create function app_private.workspace_backup_receipt(
  target_device_id uuid, device_proof text, target_workspace_id uuid,
  backup_snapshot_sha256 text, backup_manifest_sha256 text, register_backup boolean
)
returns table (receipt_id uuid, member_id uuid, workspace_id uuid, source_device_id uuid,
               scope text, snapshot_sha256 text, manifest_sha256 text)
language plpgsql security definer set search_path = ''
as $$
declare
  caller_id uuid := auth.uid();
begin
  if caller_id is null or not public.device_creation_permit(
    target_device_id, device_proof, caller_id, target_workspace_id
  ) then
    raise exception 'active device and workspace membership required' using errcode = '42501';
  end if;
  if backup_snapshot_sha256 is null or backup_snapshot_sha256 !~ '^[0-9a-f]{64}$'
      or backup_manifest_sha256 is null or backup_manifest_sha256 !~ '^[0-9a-f]{64}$' then
    raise exception 'invalid backup fingerprint' using errcode = '22023';
  end if;
  if register_backup then
    insert into app_private.workspace_backup_receipts
      (member_id, workspace_id, source_device_id, snapshot_sha256, manifest_sha256)
    values (caller_id, target_workspace_id, target_device_id, backup_snapshot_sha256, backup_manifest_sha256)
    on conflict on constraint workspace_backup_receipt_identity do nothing;
  end if;
  return query
    select receipt.receipt_id, receipt.member_id, receipt.workspace_id, receipt.source_device_id,
      receipt.scope, receipt.snapshot_sha256, receipt.manifest_sha256
    from app_private.workspace_backup_receipts as receipt
    where receipt.member_id = caller_id and receipt.workspace_id = target_workspace_id
      and receipt.snapshot_sha256 = backup_snapshot_sha256 and receipt.manifest_sha256 = backup_manifest_sha256;
end;
$$;

-- Invoker wrappers expose only the bounded RPC, never the catalogue.
grant usage on schema app_private to authenticated;
revoke all on function app_private.workspace_backup_receipt(uuid, text, uuid, text, text, boolean)
  from public, anon, authenticated;
grant execute on function app_private.workspace_backup_receipt(uuid, text, uuid, text, text, boolean)
  to authenticated;

create function public.register_workspace_backup(
  target_device_id uuid, device_proof text, target_workspace_id uuid,
  backup_snapshot_sha256 text, backup_manifest_sha256 text
)
returns table (receipt_id uuid, member_id uuid, workspace_id uuid, source_device_id uuid,
               scope text, snapshot_sha256 text, manifest_sha256 text)
language sql security invoker set search_path = ''
as $$
  select * from app_private.workspace_backup_receipt(
    target_device_id, device_proof, target_workspace_id,
    backup_snapshot_sha256, backup_manifest_sha256, true
  )
$$;

create function public.read_workspace_backup_receipt(
  target_device_id uuid, device_proof text, target_workspace_id uuid,
  backup_snapshot_sha256 text, backup_manifest_sha256 text
)
returns table (receipt_id uuid, member_id uuid, workspace_id uuid, source_device_id uuid,
               scope text, snapshot_sha256 text, manifest_sha256 text)
language sql security invoker set search_path = ''
as $$
  select * from app_private.workspace_backup_receipt(
    target_device_id, device_proof, target_workspace_id,
    backup_snapshot_sha256, backup_manifest_sha256, false
  )
$$;

revoke all on function public.register_workspace_backup(uuid, text, uuid, text, text)
  from public, anon, authenticated;
revoke all on function public.read_workspace_backup_receipt(uuid, text, uuid, text, text)
  from public, anon, authenticated;
grant execute on function public.register_workspace_backup(uuid, text, uuid, text, text) to authenticated;
grant execute on function public.read_workspace_backup_receipt(uuid, text, uuid, text, text) to authenticated;
