-- Kxko phone communication. This is additive: existing Kxko and briefing data is untouched.
create table if not exists public.kxko_conversations (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (owner_id, id)
);

create table if not exists public.kxko_messages (
  id uuid primary key default gen_random_uuid(),
  client_id uuid not null,
  owner_id uuid not null references auth.users(id) on delete cascade,
  conversation_id uuid not null,
  sender text not null check (sender in ('user', 'kxko')),
  message_type text not null check (message_type in ('message', 'question', 'answer')),
  body text not null check (char_length(btrim(body)) between 1 and 4000),
  reply_to uuid,
  status text not null default 'posted' check (status in ('posted', 'pending', 'answered', 'dismissed', 'expired')),
  created_at timestamptz not null default now(),
  agent_received_at timestamptz,
  unique (owner_id, id),
  unique (owner_id, client_id),
  foreign key (owner_id, conversation_id) references public.kxko_conversations(owner_id, id) on delete cascade,
  foreign key (owner_id, reply_to) references public.kxko_messages(owner_id, id),
  check ((message_type = 'question' and status in ('pending', 'answered', 'dismissed', 'expired')) or
         (message_type <> 'question' and status = 'posted'))
);

create table if not exists public.kxko_thoughts (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users(id) on delete cascade,
  category text not null check (category in ('idea', 'reflection', 'discovery', 'investigation', 'diary')),
  body text not null check (char_length(btrim(body)) between 1 and 8000),
  source_kind text not null check (source_kind in ('recorded', 'generated')),
  source_event_id text,
  created_at timestamptz not null default now(),
  unique (owner_id, source_event_id)
);

create table if not exists public.kxko_activities (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users(id) on delete cascade,
  source_event_id text not null,
  kind text not null check (char_length(kind) between 1 and 80),
  summary text not null check (char_length(summary) between 1 and 2000),
  details jsonb not null default '{}'::jsonb,
  outcome text not null check (outcome in ('succeeded', 'failed', 'blocked', 'paused')),
  occurred_at timestamptz not null default now(),
  unique (owner_id, source_event_id)
);

create table if not exists public.kxko_notifications (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users(id) on delete cascade,
  dedupe_key text not null check (char_length(dedupe_key) between 1 and 200),
  kind text not null check (kind in ('permission', 'question', 'thought', 'discovery', 'activity', 'problem')),
  title text not null check (char_length(title) between 1 and 120),
  body text not null check (char_length(body) between 1 and 500),
  created_at timestamptz not null default now(),
  read_at timestamptz,
  push_attempted_at timestamptz,
  push_status text not null default 'pending' check (push_status in ('pending', 'sent', 'failed', 'skipped')),
  unique (owner_id, dedupe_key)
);

create table if not exists public.kxko_permission_requests (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references auth.users(id) on delete cascade,
  dedupe_key text not null,
  action jsonb not null,
  action_hash text not null,
  summary text not null check (char_length(summary) between 1 and 200),
  reason text not null check (char_length(reason) between 1 and 1000),
  status text not null default 'pending' check (status in ('pending', 'approved', 'rejected', 'expired', 'consumed')),
  requested_at timestamptz not null default now(),
  expires_at timestamptz not null,
  decided_at timestamptz,
  consumed_at timestamptz,
  agent_seen_at timestamptz,
  unique (owner_id, dedupe_key)
);
alter table public.kxko_permission_requests add column if not exists agent_seen_at timestamptz;

create table if not exists public.kxko_permission_audit (
  id bigint generated always as identity primary key,
  owner_id uuid not null references auth.users(id) on delete cascade,
  request_id uuid not null references public.kxko_permission_requests(id) on delete cascade,
  from_status text,
  to_status text not null,
  actor text not null check (actor in ('owner', 'agent', 'system')),
  created_at timestamptz not null default now()
);

alter table public.fcm_devices add column if not exists owner_id uuid references auth.users(id) on delete cascade;
alter table public.fcm_devices add column if not exists app_id text not null default 'kxko-brief';
do $$ begin
  if not exists (select 1 from pg_constraint where conrelid = 'public.fcm_devices'::regclass and conname = 'fcm_devices_app_id_check') then
    alter table public.fcm_devices add constraint fcm_devices_app_id_check check (app_id = 'kxko-brief');
  end if;
end $$;
create unique index if not exists kxko_fcm_devices_owner_token on public.fcm_devices(owner_id, token) where owner_id is not null;

create index if not exists kxko_messages_owner_created on public.kxko_messages(owner_id, created_at);
create index if not exists kxko_messages_agent_inbox on public.kxko_messages(owner_id, created_at) where sender = 'user' and agent_received_at is null;
create index if not exists kxko_thoughts_owner_created on public.kxko_thoughts(owner_id, created_at desc);
create index if not exists kxko_activities_owner_time on public.kxko_activities(owner_id, occurred_at desc);
create index if not exists kxko_notifications_owner_time on public.kxko_notifications(owner_id, created_at desc);
create index if not exists kxko_permissions_owner_status on public.kxko_permission_requests(owner_id, status, expires_at);

alter table public.kxko_conversations enable row level security;
alter table public.kxko_messages enable row level security;
alter table public.kxko_thoughts enable row level security;
alter table public.kxko_activities enable row level security;
alter table public.kxko_notifications enable row level security;
alter table public.kxko_permission_requests enable row level security;
alter table public.kxko_permission_audit enable row level security;
alter table public.fcm_devices enable row level security;

drop policy if exists kxko_owner_conversations on public.kxko_conversations;
create policy kxko_owner_conversations on public.kxko_conversations for all to authenticated
  using ((select auth.uid()) = owner_id) with check ((select auth.uid()) = owner_id);

drop policy if exists kxko_owner_messages_read on public.kxko_messages;
create policy kxko_owner_messages_read on public.kxko_messages for select to authenticated using ((select auth.uid()) = owner_id);
drop policy if exists kxko_owner_messages_insert on public.kxko_messages;
create policy kxko_owner_messages_insert on public.kxko_messages for insert to authenticated
  with check ((select auth.uid()) = owner_id and sender = 'user' and message_type in ('message', 'answer'));
drop policy if exists kxko_owner_questions_update on public.kxko_messages;
create policy kxko_owner_questions_update on public.kxko_messages for update to authenticated
  using ((select auth.uid()) = owner_id and sender = 'kxko' and message_type = 'question' and status = 'pending')
  with check ((select auth.uid()) = owner_id and sender = 'kxko' and message_type = 'question' and status in ('answered', 'dismissed'));

drop policy if exists kxko_owner_thoughts_read on public.kxko_thoughts;
create policy kxko_owner_thoughts_read on public.kxko_thoughts for select to authenticated using ((select auth.uid()) = owner_id);
drop policy if exists kxko_owner_activities_read on public.kxko_activities;
create policy kxko_owner_activities_read on public.kxko_activities for select to authenticated using ((select auth.uid()) = owner_id);

drop policy if exists kxko_owner_notifications_read on public.kxko_notifications;
create policy kxko_owner_notifications_read on public.kxko_notifications for select to authenticated using ((select auth.uid()) = owner_id);
drop policy if exists kxko_owner_notifications_mark_read on public.kxko_notifications;
create policy kxko_owner_notifications_mark_read on public.kxko_notifications for update to authenticated
  using ((select auth.uid()) = owner_id) with check ((select auth.uid()) = owner_id);

drop policy if exists kxko_owner_permissions_read on public.kxko_permission_requests;
create policy kxko_owner_permissions_read on public.kxko_permission_requests for select to authenticated using ((select auth.uid()) = owner_id);
drop policy if exists kxko_owner_permissions_decide on public.kxko_permission_requests;
create policy kxko_owner_permissions_decide on public.kxko_permission_requests for update to authenticated
  using ((select auth.uid()) = owner_id and status = 'pending' and expires_at > now())
  with check ((select auth.uid()) = owner_id and status in ('approved', 'rejected') and expires_at > now());
drop policy if exists kxko_owner_permission_audit_read on public.kxko_permission_audit;
create policy kxko_owner_permission_audit_read on public.kxko_permission_audit for select to authenticated using ((select auth.uid()) = owner_id);
drop policy if exists kxko_owner_fcm_delete on public.fcm_devices;
create policy kxko_owner_fcm_delete on public.fcm_devices for delete to authenticated using ((select auth.uid()) = owner_id);

grant select, insert on public.kxko_conversations to authenticated;
grant select, insert on public.kxko_messages to authenticated;
grant update(status) on public.kxko_messages to authenticated;
grant select on public.kxko_thoughts, public.kxko_activities, public.kxko_permission_audit to authenticated;
grant select on public.kxko_notifications to authenticated;
grant update(read_at) on public.kxko_notifications to authenticated;
grant select on public.kxko_permission_requests to authenticated;
grant update(status, decided_at) on public.kxko_permission_requests to authenticated;
grant delete on public.fcm_devices to authenticated;
grant all on public.kxko_conversations, public.kxko_messages, public.kxko_thoughts,
  public.kxko_activities, public.kxko_notifications, public.kxko_permission_requests,
  public.kxko_permission_audit, public.fcm_devices to service_role;

create or replace function public.kxko_validate_question_status()
returns trigger language plpgsql set search_path = '' as $$
begin
  if new.status is distinct from old.status and
     (old.message_type <> 'question' or old.status <> 'pending' or new.status not in ('answered', 'dismissed', 'expired')) then
    raise exception 'Invalid Kxko question status transition';
  end if;
  return new;
end;
$$;
drop trigger if exists kxko_validate_question_status_trigger on public.kxko_messages;
create trigger kxko_validate_question_status_trigger before update on public.kxko_messages
  for each row execute function public.kxko_validate_question_status();

create or replace function public.kxko_audit_permission_status()
returns trigger language plpgsql security definer set search_path = '' as $$
declare v_actor text;
begin
  if new.status is distinct from old.status then
    if auth.uid() is not null and auth.uid() <> new.owner_id then
      raise exception 'Permission request owner mismatch';
    end if;
    v_actor := case when new.status = 'expired' then 'system'
                    when auth.uid() = new.owner_id then 'owner' else 'agent' end;
    insert into public.kxko_permission_audit(owner_id, request_id, from_status, to_status, actor)
      values (new.owner_id, new.id, old.status, new.status, v_actor);
  end if;
  return new;
end;
$$;
revoke all on function public.kxko_audit_permission_status() from public, anon, authenticated;
drop trigger if exists kxko_audit_permission_status_trigger on public.kxko_permission_requests;
create trigger kxko_audit_permission_status_trigger after update on public.kxko_permission_requests
  for each row execute function public.kxko_audit_permission_status();
