\set ON_ERROR_STOP on
begin;
insert into auth.users (id) values
  ('00000000-0000-0000-0000-00000000000a'),
  ('00000000-0000-0000-0000-00000000000b'),
  ('00000000-0000-0000-0000-00000000000c');
insert into public.ytdl_members (user_id) values
  ('00000000-0000-0000-0000-00000000000a'),
  ('00000000-0000-0000-0000-00000000000b');

create function pg_temp.fails(p_sql text, p_what text) returns void language plpgsql as $$
begin
  begin
    execute p_sql;
  exception when others then
    return;
  end;
  raise exception 'debía fallar: %', p_what;
end $$;

create function pg_temp.ok(p_value boolean, p_what text) returns void language plpgsql as $$
begin
  if p_value is not true then raise exception 'falló: %', p_what; end if;
end $$;

set local role anon;
select pg_temp.fails('select * from public.ytdl_jobs', 'anon lee');
select pg_temp.fails($$select public.ytdl_cancel_job(gen_random_uuid())$$, 'anon cancela');

set local role authenticated;
set local request.jwt.claims = '{"sub":"00000000-0000-0000-0000-00000000000c"}';
select pg_temp.fails($$insert into public.ytdl_jobs (video_id, format, rights_confirmed) values ('aaaaaaaaaaa','mp3',true)$$, 'no miembro crea');

set local request.jwt.claims = '{"sub":"00000000-0000-0000-0000-00000000000a"}';
select pg_temp.fails($$insert into public.ytdl_jobs (video_id, format, rights_confirmed) values ('aaaaaaaaaaa','mp3',false)$$, 'sin derechos');
select pg_temp.fails($$insert into public.ytdl_jobs (video_id, format, rights_confirmed) values ('../../etc/x','mp3',true)$$, 'id inválido');
select pg_temp.fails($$insert into public.ytdl_jobs (video_id, format, rights_confirmed, download_url) values ('aaaaaaaaaaa','mp3',true,'x')$$, 'columna ajena');
insert into public.ytdl_jobs (video_id, format, rights_confirmed)
  select 'aaaaaaaaaaa', 'mp3', true from generate_series(1, 5);
select pg_temp.fails($$insert into public.ytdl_jobs (video_id, format, rights_confirmed) values ('aaaaaaaaaaa','mp3',true)$$, 'sexto activo');
select pg_temp.fails($$update public.ytdl_jobs set status = 'done'$$, 'usuario actualiza');
select pg_temp.fails($$select * from public.ytdl_claim_job('x')$$, 'usuario reclama');
delete from public.ytdl_jobs;
select pg_temp.ok((select count(*) = 5 from public.ytdl_jobs), 'no borra activos');

set local request.jwt.claims = '{"sub":"00000000-0000-0000-0000-00000000000b"}';
select pg_temp.ok((select count(*) = 0 from public.ytdl_jobs), 'aislamiento entre usuarios');
reset role;
create temp table target as select id from public.ytdl_jobs limit 1;
grant select on target to authenticated;
set local role authenticated;
select public.ytdl_cancel_job((select id from target));
reset role;
select pg_temp.ok((select count(*) = 0 from public.ytdl_jobs where status = 'canceled'), 'no cancela ajenos');
set local role authenticated;
set local request.jwt.claims = '{"sub":"00000000-0000-0000-0000-00000000000a"}';
select public.ytdl_cancel_job((select id from target));
select pg_temp.ok((select status = 'canceled' from public.ytdl_jobs where id = (select id from target)), 'cancela propio');

set local role service_role;
select pg_temp.ok((select count(*) = 1 from public.ytdl_claim_job('w1')), 'worker reclama');
update public.ytdl_jobs set heartbeat_at = now() - interval '10 minutes' where worker_id = 'w1';
select pg_temp.ok((select attempts = 2 or worker_id = 'w2' from public.ytdl_claim_job('w2')), 'recupera caído');
select pg_temp.ok((select count(*) = 1 from public.ytdl_jobs where status = 'downloading'), 'uno activo');
update public.ytdl_jobs set status = 'uploading', attempts = 3, heartbeat_at = now() - interval '10 minutes' where status = 'downloading';
select public.ytdl_claim_job('w3');
select pg_temp.ok((select count(*) = 1 from public.ytdl_jobs where status = 'error'), 'falla tras 3 intentos');
rollback;
\echo RLS OK
