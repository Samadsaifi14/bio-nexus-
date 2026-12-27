-- Polyglot persistence, Postgres edition (2026-12-27).
--
-- HOW TO RUN (Samad): Supabase dashboard -> SQL Editor -> paste this whole
-- file -> Run. It is idempotent and guarded: every object is created only
-- when its table/columns/extension exist, so re-running is safe and a
-- missing optional table skips instead of erroring. The app works before
-- this runs (ILIKE search fallback, event emission paused); running it
-- upgrades search to full-text + fuzzy, indexes the JSONB document columns,
-- and enables the append-only job event log. Design + rationale:
-- docs/DATABASE_ARCHITECTURE.md. No paid service is provisioned by this file.
--
-- RLS note: this migration does NOT touch RLS on existing tables (the open
-- Supabase advisor warning about a publicly accessible table must be fixed
-- by identifying that table first — enabling RLS blindly can break the
-- guest flow). New tables created here get RLS enabled with no public
-- policies and service-role-only grants, like rnaseq_expression_queue.

-- ---------------------------------------------------------------------------
-- 1. Search: pg_trgm (fuzzy) + tsvector full-text on jobs.
--    This is the Elasticsearch workload served inside existing Postgres.
-- ---------------------------------------------------------------------------
do $$
begin
  begin
    create extension if not exists pg_trgm with schema public;
  exception when others then
    raise notice 'pg_trgm not created (%); fuzzy search will be skipped', sqlerrm;
  end;
end $$;

do $$
declare
  trgm_schema text;
  text_cols text[];
  tsv_expr text;
  col text;
begin
  if to_regclass('public.jobs') is null then
    raise notice 'public.jobs absent; search indexes skipped';
    return;
  end if;

  select n.nspname into trgm_schema
  from pg_extension e join pg_namespace n on n.oid = e.extnamespace
  where e.extname = 'pg_trgm';

  -- Full-text document built from whichever descriptive columns exist.
  select array_agg(column_name order by column_name) into text_cols
  from information_schema.columns
  where table_schema = 'public' and table_name = 'jobs'
    and column_name in ('tool','query_preview','title','description',
                        'pipeline_type','status');
  if text_cols is not null then
    select string_agg(format('coalesce(%I, '''')', c), ' || '' '' || ')
      into tsv_expr from unnest(text_cols) as c;
    if not exists (select 1 from information_schema.columns
                   where table_schema='public' and table_name='jobs'
                     and column_name='search_tsv') then
      execute format(
        'alter table public.jobs add column search_tsv tsvector '
        'generated always as (to_tsvector(''english'', %s)) stored', tsv_expr);
    end if;
    create index if not exists idx_jobs_search_tsv
      on public.jobs using gin (search_tsv);
  end if;

  -- Trigram indexes for typo-tolerant matching on the short fields.
  if trgm_schema is not null then
    foreach col in array array['tool','query_preview','title'] loop
      if exists (select 1 from information_schema.columns
                 where table_schema='public' and table_name='jobs'
                   and column_name=col) then
        execute format(
          'create index if not exists %I on public.jobs using gin (%I %I.gin_trgm_ops)',
          'idx_jobs_' || col || '_trgm', col, trgm_schema);
      end if;
    end loop;
  end if;
end $$;

-- Ranked, owner-scoped job search RPC. Returns jsonb rows (the job-list
-- field set + rank) so column-type drift cannot break the function.
-- SECURITY INVOKER + service-role-only execute: the backend calls it with
-- the authenticated user id in the predicate; browser roles cannot call it.
do $$
declare
  trgm_schema text;
  fields text;
  similarity_expr text;
  similarity_cond text;
begin
  if to_regclass('public.jobs') is null then
    return;
  end if;
  -- The RPC body references these columns; skip creation if the live table
  -- shape differs (the backend then keeps using its ILIKE fallback).
  if (select count(*) from information_schema.columns
      where table_schema='public' and table_name='jobs'
        and column_name in ('user_id','tool','query_preview','created_at',
                            'search_tsv')) < 5 then
    raise notice 'jobs columns incomplete; search_jobs_fuzzy skipped';
    return;
  end if;
  select n.nspname into trgm_schema
  from pg_extension e join pg_namespace n on n.oid = e.extnamespace
  where e.extname = 'pg_trgm';

  select string_agg(format('%L, j.%I', column_name, column_name), ', ')
    into fields
  from information_schema.columns
  where table_schema='public' and table_name='jobs'
    and column_name in ('id','tool','query_preview','status','pipeline_type',
                        'steps_completed','progress_pct','current_step_label',
                        'created_at','completed_at','error','parent_job_id');

  if trgm_schema is not null then
    similarity_expr := format(
      '%I.similarity(coalesce(j.tool,'''') || '' '' || coalesce(j.query_preview,''''), p_query)',
      trgm_schema);
    similarity_cond := format('or %s > 0.15', similarity_expr);
  else
    similarity_expr := '0';
    similarity_cond := '';
  end if;

  execute format($fn$
    create or replace function public.search_jobs_fuzzy(
      p_user_id uuid, p_query text, p_limit integer default 50)
    returns setof jsonb
    language sql stable security invoker set search_path = '' as $body$
      select jsonb_build_object(%s, 'rank',
               coalesce(ts_rank(j.search_tsv,
                                websearch_to_tsquery('english', p_query)), 0)
               + %s)
      from public.jobs j
      where j.user_id = p_user_id
        and (j.search_tsv @@ websearch_to_tsquery('english', p_query)
             %s
             or j.tool ilike '%%' || p_query || '%%'
             or j.query_preview ilike '%%' || p_query || '%%')
      order by coalesce(ts_rank(j.search_tsv,
                                websearch_to_tsquery('english', p_query)), 0)
               + %s desc,
               j.created_at desc
      limit least(greatest(p_limit, 1), 50)
    $body$;
  $fn$, fields, similarity_expr, similarity_cond, similarity_expr);

  revoke all on function public.search_jobs_fuzzy(uuid, text, integer)
    from public, anon, authenticated;
  grant execute on function public.search_jobs_fuzzy(uuid, text, integer)
    to service_role;
end $$;

-- ---------------------------------------------------------------------------
-- 2. Document store: GIN indexes on the JSONB payload columns.
--    Flexible per-tool params/results already live in JSONB (jobs.result /
--    context_json, queue payload/result, cache result_json) — that is the
--    MongoDB workload without a second database to run or pay for.
--    jsonb_path_ops: smaller/faster for containment (@>) queries.
-- ---------------------------------------------------------------------------
do $$
declare
  target record;
begin
  for target in
    select table_name, column_name
    from information_schema.columns
    where table_schema = 'public' and data_type = 'jsonb'
      and (table_name, column_name) in (
        ('jobs','result'), ('jobs','context_json'),
        ('rnaseq_expression_queue','payload'),
        ('rnaseq_expression_queue','result'),
        ('cached_queries','result'),
        ('sequence_cache','result_json'),
        ('structure_cache','result_json'),
        ('ai_interpretations','context_snapshot'),
        ('saved_analyses','result_json'),
        ('docking_jobs','result_json'),
        ('sequencing_jobs','result_json'))
  loop
    execute format(
      'create index if not exists %I on public.%I using gin (%I jsonb_path_ops)',
      'idx_' || target.table_name || '_' || target.column_name || '_gin',
      target.table_name, target.column_name);
  end loop;
end $$;

-- ---------------------------------------------------------------------------
-- 3. Time-series / high-write: append-only job event log.
--    One indexed Postgres table at BioNexus write volume; partition-ready
--    (monotonic id + created_at) if volume ever justifies range partitions.
--    Retention: prune_job_events() below (call manually or via pg_cron if
--    enabled; nothing schedules it automatically).
-- ---------------------------------------------------------------------------
create table if not exists public.job_events (
  id          bigint generated always as identity primary key,
  created_at  timestamptz not null default now(),
  event_type  text not null,
  job_id      text,
  user_id     text,
  source      text not null default 'backend',
  payload     jsonb not null default '{}'::jsonb
);
create index if not exists idx_job_events_created
  on public.job_events (created_at desc);
create index if not exists idx_job_events_job_created
  on public.job_events (job_id, created_at desc) where job_id is not null;
create index if not exists idx_job_events_type_created
  on public.job_events (event_type, created_at desc);
alter table public.job_events enable row level security;
revoke all on public.job_events from public, anon, authenticated;
grant select, insert, delete on public.job_events to service_role;
comment on table public.job_events is
  'Append-only job lifecycle/metrics events (time-series workload). '
  'Payloads: statuses/accessions/durations only, never sequences or '
  'identifying data. Retention via prune_job_events(days).';

create or replace function public.prune_job_events(keep_days integer default 90)
returns bigint
language plpgsql security invoker set search_path = '' as $$
declare deleted bigint;
begin
  delete from public.job_events
  where created_at < now() - make_interval(days => greatest(keep_days, 1));
  get diagnostics deleted = row_count;
  return deleted;
end $$;
revoke all on function public.prune_job_events(integer)
  from public, anon, authenticated;
grant execute on function public.prune_job_events(integer) to service_role;

-- ---------------------------------------------------------------------------
-- 4. Vector: pgvector-ready method embeddings, deliberately unpopulated.
--    Current method search/recommendation runs on deterministic local
--    TF-IDF vectors in the backend (provider label local-tfidf). This table
--    exists so a real embedding model can be adopted later without schema
--    churn; the dimension-less vector column and missing ANN index are
--    intentional until that model (and its dimension) is actually chosen.
--    Nothing writes placeholder/fake embeddings here.
-- ---------------------------------------------------------------------------
do $$
declare
  vector_schema text;
begin
  begin
    create extension if not exists vector with schema public;
  exception when others then
    raise notice 'pgvector not created (%); method_embeddings skipped', sqlerrm;
  end;
  select n.nspname into vector_schema
  from pg_extension e join pg_namespace n on n.oid = e.extnamespace
  where e.extname = 'vector';
  if vector_schema is null then
    return;
  end if;
  execute format($ddl$
    create table if not exists public.method_embeddings (
      method_id  text primary key,
      model      text not null,
      embedding  %I.vector not null,
      updated_at timestamptz not null default now()
    )$ddl$, vector_schema);
  alter table public.method_embeddings enable row level security;
  revoke all on public.method_embeddings from public, anon, authenticated;
  grant select, insert, update, delete on public.method_embeddings to service_role;
  comment on table public.method_embeddings is
    'pgvector-ready method embeddings. Intentionally unpopulated until a '
    'real embedding model is chosen; current provider is local TF-IDF in '
    'the backend. Add an HNSW/IVFFlat index only with a fixed dimension.';
end $$;
