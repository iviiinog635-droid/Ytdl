create table public.ytdl_members (
  user_id uuid primary key references auth.users (id) on delete cascade,
  created_at timestamptz not null default now()
);

create table public.ytdl_jobs (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
  video_id text not null check (video_id ~ '^[A-Za-z0-9_-]{11}$'),
  format text not null check (format in ('mp4_1080', 'mp4_720', 'mp4_480', 'm4a', 'mp3')),
  rights_confirmed boolean not null check (rights_confirmed),
  status text not null default 'queued' check (
    status in ('queued', 'downloading', 'processing', 'uploading', 'done', 'error', 'canceled', 'expired')
  ),
  progress smallint not null default 0 check (progress between 0 and 100),
  title text,
  duration_seconds integer,
  size_bytes bigint,
  object_key text,
  download_url text,
  expires_at timestamptz,
  error text,
  attempts integer not null default 0,
  worker_id text,
  cancel_requested boolean not null default false,
  heartbeat_at timestamptz,
  created_at timestamptz not null default now()
);

create index ytdl_jobs_user_idx on public.ytdl_jobs (user_id, created_at desc);
create index ytdl_jobs_status_idx on public.ytdl_jobs (status, created_at);

create table public.ytdl_workers (
  id text primary key,
  last_seen timestamptz not null default now(),
  ytdlp_version text
);

alter table public.ytdl_members enable row level security;
alter table public.ytdl_jobs enable row level security;
alter table public.ytdl_workers enable row level security;

revoke all on public.ytdl_members, public.ytdl_jobs, public.ytdl_workers from public, anon, authenticated;

grant select on public.ytdl_members, public.ytdl_jobs, public.ytdl_workers to authenticated;
grant insert (video_id, format, rights_confirmed) on public.ytdl_jobs to authenticated;
grant delete on public.ytdl_jobs to authenticated;
grant select, insert, update, delete on public.ytdl_members, public.ytdl_jobs, public.ytdl_workers to service_role;

create policy ytdl_members_select on public.ytdl_members
  for select to authenticated
  using (user_id = (select auth.uid()));

create policy ytdl_jobs_select on public.ytdl_jobs
  for select to authenticated
  using (user_id = (select auth.uid()));

create policy ytdl_jobs_insert on public.ytdl_jobs
  for insert to authenticated
  with check (
    user_id = (select auth.uid())
    and exists (select 1 from public.ytdl_members m where m.user_id = (select auth.uid()))
  );

create policy ytdl_jobs_delete on public.ytdl_jobs
  for delete to authenticated
  using (user_id = (select auth.uid()) and status in ('error', 'canceled', 'expired'));

create policy ytdl_workers_select on public.ytdl_workers
  for select to authenticated
  using (exists (select 1 from public.ytdl_members m where m.user_id = (select auth.uid())));

create function public.ytdl_limit_active_jobs() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  perform pg_advisory_xact_lock(hashtextextended(new.user_id::text, 0));
  if (
    select count(*) from public.ytdl_jobs j
    where j.user_id = new.user_id
      and j.status in ('queued', 'downloading', 'processing', 'uploading')
  ) >= 5 then
    raise exception 'ytdl_queue_full' using errcode = 'P0001';
  end if;
  return new;
end;
$$;

create trigger ytdl_jobs_limit before insert on public.ytdl_jobs
  for each row execute function public.ytdl_limit_active_jobs();

create function public.ytdl_cancel_job(p_id uuid) returns void
language sql security definer set search_path = ''
as $$
  update public.ytdl_jobs
  set status = case when status = 'queued' then 'canceled' else status end,
      cancel_requested = true
  where id = p_id
    and user_id = (select auth.uid())
    and status in ('queued', 'downloading', 'processing', 'uploading');
$$;

create function public.ytdl_claim_job(p_worker text) returns setof public.ytdl_jobs
language plpgsql security definer set search_path = ''
as $$
begin
  update public.ytdl_jobs j
  set status = case
        when j.cancel_requested then 'canceled'
        when j.attempts >= 3 then 'error'
        else 'queued'
      end,
      error = case
        when not j.cancel_requested and j.attempts >= 3 then 'El worker se cayó 3 veces con este video.'
        else j.error
      end,
      progress = 0,
      worker_id = null
  where j.status in ('downloading', 'processing', 'uploading')
    and j.heartbeat_at < now() - interval '5 minutes';

  return query
  update public.ytdl_jobs j
  set status = 'downloading',
      progress = 0,
      error = null,
      attempts = j.attempts + 1,
      worker_id = p_worker,
      heartbeat_at = now()
  where j.id = (
    select q.id from public.ytdl_jobs q
    where q.status = 'queued'
    order by q.created_at
    for update skip locked
    limit 1
  )
  returning j.*;
end;
$$;

revoke all on function public.ytdl_limit_active_jobs() from public, anon, authenticated;
revoke all on function public.ytdl_cancel_job(uuid) from public, anon, authenticated;
revoke all on function public.ytdl_claim_job(text) from public, anon, authenticated;
grant execute on function public.ytdl_cancel_job(uuid) to authenticated;
grant execute on function public.ytdl_claim_job(text) to service_role;

alter publication supabase_realtime add table public.ytdl_jobs;
