-- Private image attachments for the dedicated Kxko Chat card.
-- Message rows remain owner-scoped by the existing kxko_messages RLS policy.

alter table public.kxko_messages
  add column if not exists attachments jsonb not null default '[]'::jsonb;

do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conname = 'kxko_messages_attachments_array_limit'
      and conrelid = 'public.kxko_messages'::regclass
  ) then
    alter table public.kxko_messages
      add constraint kxko_messages_attachments_array_limit
      check (
        case
          when jsonb_typeof(attachments) = 'array'
            then jsonb_array_length(attachments) <= 4
          else false
        end
      );
  end if;
end
$$;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'kxko-chat-attachments',
  'kxko-chat-attachments',
  false,
  8388608,
  array['image/jpeg', 'image/png', 'image/webp']::text[]
)
on conflict (id) do update
set public = false,
    file_size_limit = 8388608,
    allowed_mime_types = excluded.allowed_mime_types;

drop policy if exists kxko_chat_attachment_owner_insert on storage.objects;
create policy kxko_chat_attachment_owner_insert
on storage.objects
for insert
to authenticated
with check (
  bucket_id = 'kxko-chat-attachments'
  and (storage.foldername(name))[1] = auth.uid()::text
);

drop policy if exists kxko_chat_attachment_owner_select on storage.objects;
create policy kxko_chat_attachment_owner_select
on storage.objects
for select
to authenticated
using (
  bucket_id = 'kxko-chat-attachments'
  and (storage.foldername(name))[1] = auth.uid()::text
);

drop policy if exists kxko_chat_attachment_owner_delete on storage.objects;
create policy kxko_chat_attachment_owner_delete
on storage.objects
for delete
to authenticated
using (
  bucket_id = 'kxko-chat-attachments'
  and (storage.foldername(name))[1] = auth.uid()::text
);
