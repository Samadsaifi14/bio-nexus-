-- Performance indexes for the queries the app actually runs.
--
-- HOW TO RUN (Samad): Supabase dashboard -> SQL Editor -> paste this file ->
-- Run. It is idempotent (IF NOT EXISTS everywhere) and guarded: each index
-- is created only when its table and columns exist, so it is safe to run
-- even if an optional table was never created in this project. Until it is
-- run, the app works exactly as before, just without these indexes.
--
-- Why these: list/count/history queries filter by user_id and sort by
-- created_at descending (GET /api/jobs, /api/jobs/count, history graph,
-- docking/sequencing lists). The existing single-column indexes
-- (idx_jobs_user, idx_jobs_status, ...) cannot serve the filter+sort
-- together, so Postgres still sorts the user's rows on every page load.

do $$
begin
  -- jobs: dashboard / jobs / history list + daily count + all-time total.
  if to_regclass('public.jobs') is not null then
    create index if not exists idx_jobs_user_created
      on public.jobs (user_id, created_at desc);
    -- Owner-scoped status lookups (active/complete/failed filtering).
    create index if not exists idx_jobs_user_status_created
      on public.jobs (user_id, status, created_at desc);
    -- History graph / children: parent lookup within one owner.
    if exists (select 1 from information_schema.columns
               where table_schema = 'public' and table_name = 'jobs'
                 and column_name = 'parent_job_id') then
      create index if not exists idx_jobs_user_parent
        on public.jobs (user_id, parent_job_id)
        where parent_job_id is not null;
    end if;
  end if;

  -- Tool job tables listed per user, newest first.
  if to_regclass('public.docking_jobs') is not null then
    create index if not exists idx_docking_jobs_user_created
      on public.docking_jobs (user_id, created_at desc);
  end if;
  if to_regclass('public.sequencing_jobs') is not null then
    create index if not exists idx_sequencing_jobs_user_created
      on public.sequencing_jobs (user_id, created_at desc);
  end if;
  -- ngs_jobs is claimed/pruned by status + age, not listed per user.
  if to_regclass('public.ngs_jobs') is not null then
    create index if not exists idx_ngs_jobs_status_created
      on public.ngs_jobs (status, created_at);
  end if;
  if to_regclass('public.structure_prep_jobs') is not null then
    create index if not exists idx_structure_prep_jobs_user_created
      on public.structure_prep_jobs (user_id, created_at desc);
  end if;

  -- Usage accounting per user over time.
  if to_regclass('public.usage_log') is not null then
    create index if not exists idx_usage_log_user_created
      on public.usage_log (user_id, created_at desc);
  end if;

  -- Cache expiry sweeps scan by expiry, not by hash.
  if to_regclass('public.cached_queries') is not null then
    create index if not exists idx_cached_queries_expires
      on public.cached_queries (expires_at);
  end if;

  -- Interpretations and benchmark runs are read per job, newest first.
  if to_regclass('public.ai_interpretations') is not null then
    create index if not exists idx_ai_interpretations_job_created
      on public.ai_interpretations (job_id, created_at desc);
  end if;
  if to_regclass('public.benchmark_runs') is not null
     and exists (select 1 from information_schema.columns
                 where table_schema = 'public' and table_name = 'benchmark_runs'
                   and column_name = 'job_id') then
    create index if not exists idx_benchmark_runs_job_created
      on public.benchmark_runs (job_id, created_at desc);
  end if;

  -- Audit insights are read per session, newest first.
  if to_regclass('public.audit_insights') is not null then
    create index if not exists idx_audit_insights_session_created
      on public.audit_insights (session_id, created_at desc);
  end if;

  -- API keys listed per user; saved analyses listed per user, newest first.
  if to_regclass('public.api_keys') is not null then
    create index if not exists idx_api_keys_user_created
      on public.api_keys (user_id, created_at desc);
  end if;
  if to_regclass('public.saved_analyses') is not null then
    create index if not exists idx_saved_analyses_user_created
      on public.saved_analyses (user_id, created_at desc);
  end if;
end $$;
