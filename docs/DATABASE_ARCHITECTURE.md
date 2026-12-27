# BioNexus database architecture — polyglot persistence, honestly sized

*27 December 2026. Companion migration:
`supabase/migrations/20261227220000_polyglot_persistence.sql`.*

The principle (from the polyglot-persistence reel Samad shared): different
workloads want different database types — a cache is not a search index is
not a document store. The honest version for BioNexus: each workload gets
the right *kind* of store, but at current scale (single-instance free-tier
backend on Hugging Face Spaces, one Supabase project, single-digit
concurrent jobs) most of those kinds are served by facilities already paid
for (₹0) inside Postgres/Supabase or in-process, instead of running five
extra clusters for show. Every provider is labelled where its output is
shown, and every optional piece degrades gracefully until Samad enables it.

## Workload map

| Workload | Reel's pick | BioNexus implementation | Why |
|---|---|---|---|
| Relational / ACID (users, jobs, API keys, quotas) | PostgreSQL | **Supabase Postgres** — system of record (`profiles`, `jobs`, `api_keys`, tool job tables, `rnaseq_expression_queue`) | Already the store; transactions, FKs, row locks (`FOR UPDATE SKIP LOCKED` queue claims) are exactly what job state needs. |
| Cache with TTL (hot lookups) | Redis | **Cache layer** (`app/services/cache.py`): Upstash Redis REST if `UPSTASH_REDIS_REST_URL`/`UPSTASH_REDIS_REST_TOKEN` are set, else Redis if `REDIS_URL` is set, else a bounded in-process TTL cache (512 entries / 32 MiB). Provider named in `/health` (`cache_provider`), `/api/admin/cache-stats`, and `from_cache`/`cache_provider` result flags. | Redis semantics (TTL, key/value) without provisioning: the free default is per-process memory on the single HF instance, labelled `in-process-ttl`, never presented as Redis. Setting two env vars upgrades to shared Redis with no code change. |
| Fuzzy / full-text search (job history) | Elasticsearch | **Postgres FTS + pg_trgm**: generated `jobs.search_tsv` (GIN), trigram GIN indexes, ranked owner-scoped `search_jobs_fuzzy` RPC; `GET /api/jobs/search` with the Jobs-page search box. Falls back to owner-scoped ILIKE (provider labelled `postgres-ilike-fallback`) until the migration runs. | Typo-tolerant ranked search is the Elasticsearch job; a separate search cluster for one user's job list would be cost/ops with no measured benefit. Postgres does this natively in the database already running. |
| Flexible documents (per-tool params/results) | MongoDB | **Postgres JSONB** (`jobs.result`/`context_json`, queue `payload`/`result`, cache `result_json`, …) + GIN `jsonb_path_ops` indexes (migration). | The shapes already differ per tool and already live in JSONB with transactional consistency next to the relational row. MongoDB would add a second system of record to keep in sync for the same document model. |
| High-write append-only events / metrics | Cassandra | **`job_events` table**: identity PK, `created_at`, indexes on `(created_at)`, `(job_id, created_at)`, `(event_type, created_at)`; RLS on, service-role only; `prune_job_events(days)` retention (default 90). Emitted fail-open from GEO prepare completion and job deletion; paused automatically until the migration runs. | Append-only time-series is the wide-column workload, but BioNexus writes events at human speed, not millions/sec. One indexed table is partition-ready (monotonic id + timestamp) if volume ever justifies range partitioning. |
| Vector similarity / recommendations (method search, "similar methods") | Vector DB | **Deterministic local TF-IDF vectors** over the method cards (`app/services/method_vectors.py`): `GET /api/tools/search?q=`, `GET /api/tools/{id}/similar`, provider labelled `local-tfidf`. Migration makes the DB **pgvector-ready** (`method_embeddings`, deliberately unpopulated, dimension-less until a real embedding model is chosen). | The corpus is ~26 method cards; TF-IDF cosine is real, inspectable, reproducible vector search at ₹0 with no API key. No fake/neural embeddings are stored or claimed; pgvector schema waits for a genuine model decision. |
| Large artifacts / blobs (result bundles, figures, reports) | Object storage | **Supabase Storage** private buckets `job-artifacts` / `rnaseq-artifacts`; rows keep `storage_url`/manifest only. Per-object cap with gzip/omit-with-label degradation; RNA-seq results expire after 24 h (sweeper). | Blobs do not belong in relational rows; already implemented and retention-bounded. |
| Job queue | (Redis/Celery in the old docs) | **Postgres-backed queue**: `rnaseq_expression_queue` + `claim_rnaseq_expression_job` (`SKIP LOCKED`, leases/heartbeats, attempts cap, expiry) and the durable worker over `jobs`. | The queue state must survive restarts and agree transactionally with job rows; a separate broker would be another moving part on free tiers. |

## Rejected, with reasons

- **Elasticsearch/OpenSearch cluster** — rejected for now: no corpus large
  enough to need sharding/analyzers beyond Postgres FTS+trgm; would need
  hosting (no honest free always-on tier wired here) and index sync.
  Revisit if searching *inside* result documents across users becomes a
  feature.
- **MongoDB** — rejected: JSONB already provides the document model with
  ACID next to the owning row; a second database means dual-write
  consistency problems for zero query capability gained.
- **Cassandra/Scylla** — rejected: designed for multi-datacenter
  millions-of-writes/sec; BioNexus event volume is orders of magnitude
  below one Postgres table's comfort zone.
- **Hosted vector DB (Pinecone etc.) / embedding API** — rejected for now:
  26 documents do not need ANN infrastructure, and an embedding API key
  would be a new paid/secret dependency. TF-IDF now, pgvector-ready schema
  for a future real model.
- **Paid Redis** — not provisioned. Upstash's free tier can be enabled by
  Samad by setting two env vars on the HF Space; until then the labelled
  in-process cache is the truth.
- **A database for show** — anything above that cannot name its workload,
  its provider label, and its fallback does not ship.

## What runs where today (audit, 27 Dec 2026)

- Supabase Postgres: users/profiles, jobs + history, API keys, usage,
  cached_queries/sequence/structure caches, RNA-seq expression queue,
  guest sessions. Backend uses the service-role client (bypasses RLS), so
  every user-facing query carries the owner predicate in SQL — search
  included.
- Supabase Storage: private artifact buckets (above).
- In-process: GEO series metadata now goes through the shared cache layer
  (15-min TTL); the GEO *prepared* cache (10-min TTL, max 4) deliberately
  stays in-process because it holds the parsed count-matrix object, which
  is large and not JSON-serialised into a remote cache. Async GEO prepare
  jobs are in-process with a 30-min result TTL.
- HF Space backend: stateless apart from those caches; a restart starts
  cold and re-fetches from NCBI — correct, just slower once.

## Enabling the optional pieces (Samad)

1. **Migration** (search upgrade + JSONB indexes + job_events +
   pgvector-ready table): Supabase dashboard → SQL Editor → paste
   `supabase/migrations/20261227220000_polyglot_persistence.sql` → Run.
   Idempotent and guarded; safe to re-run. Until then: job search uses
   the labelled ILIKE fallback and event emission stays paused — nothing
   breaks. (The earlier expiry and performance-index migrations are
   separate and still apply on their own schedule.)
2. **Shared Redis cache** (optional, free tier): create an Upstash Redis
   database, then set `UPSTASH_REDIS_REST_URL` and
   `UPSTASH_REDIS_REST_TOKEN` as HF Space secrets. `/health` then reports
   `cache_provider: upstash-redis-rest`. Or set `REDIS_URL` to any Redis.
   No code change either way.
3. **Event retention**: `select public.prune_job_events(90);` manually, or
   schedule it if pg_cron is enabled. Nothing auto-schedules it.

## RLS / security notes

- New tables (`job_events`, `method_embeddings`) ship with RLS enabled, no
  public policies, and service-role-only grants, matching
  `rnaseq_expression_queue`. The search RPC is `SECURITY INVOKER`,
  service-role-execute only, with the owner predicate inside.
- The open Supabase advisor warning (a publicly accessible table without
  RLS) is **not** touched by this migration: the table must be identified
  in the dashboard first, because enabling RLS blindly can break the guest
  flow. That remains a separate, named follow-up.
- Event payloads are statuses/accessions/durations only — never sequences,
  query text, or identifying data.

## Costs

₹0 added. Everything runs on the existing Supabase project, the HF Space,
and in-process memory. The only optional external account is Upstash's
free tier, enabled solely by Samad setting env vars.
