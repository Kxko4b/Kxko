create table if not exists public.kxko_nvidia_supervisor_events (
  id uuid primary key default gen_random_uuid(),
  event_type text not null check (event_type in (
    'heartbeat','incident_detected','diagnosis_completed','repair_completed','repair_failed','escalation_failed'
  )),
  status text not null,
  task_id text,
  reason text,
  model text,
  cycle_id uuid,
  details jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists idx_kxko_nvidia_supervisor_events_created_at
  on public.kxko_nvidia_supervisor_events (created_at desc);
create index if not exists idx_kxko_nvidia_supervisor_events_task
  on public.kxko_nvidia_supervisor_events (task_id, created_at desc);

alter table public.kxko_nvidia_supervisor_events enable row level security;
revoke all on table public.kxko_nvidia_supervisor_events from anon, authenticated;
grant all on table public.kxko_nvidia_supervisor_events to service_role;
