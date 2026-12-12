-- Persistent owner-controlled "Approve all" mode.
-- The 10-hour window remains available; allow_forever is a separate explicit
-- switch that remains enabled until the owner turns it off.
create table if not exists public.kxko_permission_mode (
  owner_id uuid primary key references auth.users(id) on delete cascade,
  allow_until timestamptz not null default now(),
  allow_forever boolean not null default false,
  updated_at timestamptz not null default now()
);

alter table public.kxko_permission_mode
  add column if not exists allow_forever boolean not null default false;
alter table public.kxko_permission_mode
  add column if not exists updated_at timestamptz not null default now();

create unique index if not exists kxko_permission_mode_owner
  on public.kxko_permission_mode(owner_id);

alter table public.kxko_permission_mode enable row level security;

drop policy if exists kxko_permission_mode_owner_select on public.kxko_permission_mode;
create policy kxko_permission_mode_owner_select
  on public.kxko_permission_mode for select to authenticated
  using ((select auth.uid()) = owner_id);

drop policy if exists kxko_permission_mode_owner_insert on public.kxko_permission_mode;
create policy kxko_permission_mode_owner_insert
  on public.kxko_permission_mode for insert to authenticated
  with check ((select auth.uid()) = owner_id);

drop policy if exists kxko_permission_mode_owner_update on public.kxko_permission_mode;
create policy kxko_permission_mode_owner_update
  on public.kxko_permission_mode for update to authenticated
  using ((select auth.uid()) = owner_id)
  with check ((select auth.uid()) = owner_id);
