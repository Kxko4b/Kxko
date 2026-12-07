create or replace function public.kxko_claim_permission(
  p_owner_id uuid,
  p_request_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_permission public.kxko_permission_requests%rowtype;
  v_latest record;
  v_retry_safe boolean := false;
begin
  -- Serialize all claimers for this request. The row lock prevents the
  -- background poller and inline executor from claiming the same approval.
  select *
    into v_permission
    from public.kxko_permission_requests
   where id = p_request_id
     and owner_id = p_owner_id
   for update;

  if not found
     or v_permission.status <> 'approved'
     or v_permission.expires_at <= now() then
    return jsonb_build_object('claimed', false);
  end if;

  if exists (
    select 1
      from public.kxko_permission_audit
     where owner_id = p_owner_id
       and request_id = p_request_id
       and actor = 'kxko'
       and to_status = 'completed'
  ) then
    return jsonb_build_object('claimed', false, 'reason', 'completed');
  end if;

  select to_status, created_at
    into v_latest
    from public.kxko_permission_audit
   where owner_id = p_owner_id
     and request_id = p_request_id
     and actor = 'kxko'
     and to_status = 'claimed'
   order by created_at desc, id desc
   limit 1;

  if found then
    v_retry_safe := coalesce(v_permission.action #>> '{action,type}', '') =
      any (array['read_file', 'list_files', 'list_external_files']);

    -- Only stale read-only claims can be retried. Shell commands and writes
    -- are never replayed after a claim, even if the original worker vanished.
    if not v_retry_safe or now() - v_latest.created_at < interval '2 minutes' then
      return jsonb_build_object('claimed', false, 'reason', 'already_claimed');
    end if;
  end if;

  insert into public.kxko_permission_audit (
    owner_id, request_id, from_status, to_status, actor
  ) values (
    p_owner_id, p_request_id, 'approved', 'claimed', 'kxko'
  );

  return jsonb_build_object(
    'claimed', true,
    'action', v_permission.action -> 'action',
    'action_hash', v_permission.action ->> 'hash'
  );
end;
$$;

revoke all on function public.kxko_claim_permission(uuid, uuid) from public, anon, authenticated;
grant execute on function public.kxko_claim_permission(uuid, uuid) to service_role;
