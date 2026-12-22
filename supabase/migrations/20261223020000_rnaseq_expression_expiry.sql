-- Temporary free-tier retention for RNA-seq expression jobs.
-- OPTIONAL / phased: application code records expires_at inside the job
-- payload and the result manifest, so it works before this migration runs.
-- Running it adds a queryable column, allows the EXPIRED state, and gives
-- every pre-existing (legacy) row a 24-hour grace expiry instead of
-- deleting historical results at deploy time.
alter table public.rnaseq_expression_queue
  add column if not exists expires_at double precision;

alter table public.rnaseq_expression_queue
  drop constraint if exists rnaseq_expression_queue_state_check;
alter table public.rnaseq_expression_queue
  add constraint rnaseq_expression_queue_state_check
  check (state in ('QUEUED','RUNNING','QC_REVIEW','SUCCEEDED','FAILED','CANCELLED','EXPIRED'));

-- Backfill: payload expiry wins; legacy rows get now + 24 h grace.
update public.rnaseq_expression_queue
set expires_at = coalesce(
      nullif(payload->>'expires_at', '')::double precision,
      extract(epoch from clock_timestamp()) + 86400)
where expires_at is null;

create index if not exists rnaseq_expression_queue_expiry_idx
  on public.rnaseq_expression_queue (expires_at)
  where state not in ('QUEUED','RUNNING');

-- Claim guard: never start a queued job whose inputs have expired.
create or replace function public.claim_rnaseq_expression_job(worker_id text)
returns setof public.rnaseq_expression_queue
language plpgsql security invoker set search_path = '' as $$
declare claimed uuid; now_seconds double precision := extract(epoch from clock_timestamp());
begin
  update public.rnaseq_expression_queue
    set state=case when attempts<3 then 'QUEUED' else 'FAILED' end,
        error='Worker lease expired', lease=null, updated=now_seconds
    where state='RUNNING' and (heartbeat is null or heartbeat<now_seconds-120);
  update public.rnaseq_expression_queue
    set state='EXPIRED', error='Queued inputs expired before execution', lease=null, updated=now_seconds
    where state='QUEUED' and expires_at is not null and expires_at < now_seconds;
  select id into claimed from public.rnaseq_expression_queue
    where state='QUEUED' and attempts<3 order by created,id
    for update skip locked limit 1;
  if claimed is null then return; end if;
  return query update public.rnaseq_expression_queue
    set state='RUNNING',lease=gen_random_uuid(),claimed_by=worker_id,
        heartbeat=now_seconds,attempts=attempts+1,error=null,updated=now_seconds,progress='[]'::jsonb
    where id=claimed returning *;
end;
$$;
revoke all on function public.claim_rnaseq_expression_job(text) from public,anon,authenticated;
grant execute on function public.claim_rnaseq_expression_job(text) to service_role;
