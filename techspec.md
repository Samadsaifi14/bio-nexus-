# Bio Nexus — Technical Specification

**Version:** 3.1
**Repos:** Monorepo at `bioai-platform/` — `frontend/` (Next.js 16.3.8 App Router, React 19.2, TypeScript 5.7) · `backend/` (FastAPI, async + thread + durable workers)
**Last Updated:** 16 December 2026 (verified against the live site and code)
**Runtime status:** Live on Vercel (bio-nexus-ebon.vercel.app, bionexus-phi.vercel.app) with the FastAPI backend on Hugging Face Spaces; 25-method catalog, GEO/RNA-seq DESeq2 workflows, durable worker, light sea-glass design system (see `design.md`), a gated ANN+XAI backend endpoint (`POST /api/ann-xai/classify`, not biologically validated), and its first frontend panel inside the RNA-seq workflow (`POST /api/ngs/v2/geo/classify`: log-CPM counts + user-confirmed groups, ≥10 samples/group gate, same-study label prediction only). GEO group suggestions are deterministic from sample characteristics (optional LLM suggestion at `POST /api/ngs/v2/geo/suggest-groups`, sample IDs validated against the series) and require explicit user confirmation (`groups_confirmed`) before DESeq2 or classification runs. Phase 2: NCBI-generated BETA count matrix probed as an additional counts source (human verified live 2026-12-22, e.g. GSE164073 `GRCh38.p13`; mouse pattern only used if NCBI serves it, coverage not verified); grounded LLM explanation at `POST /api/ngs/v2/geo/explain` (compact JSON of computed QC/DE/enrichment/classifier values, citation validation refuses invented genes/pathways/numbers, honest unavailable state); HTML/PDF report at `POST /api/ngs/v2/geo/report`. The RNA results workspace also opens a clinic-style AI result page (`ClinicAiResultPage.tsx`, full-page view): deterministic plain-language key findings, key genes, pathways, classifier result with baselines, caveats and research-use-only banners from the run's own artifacts, plus the same citation-validated `/explain` AI summary and HTML/PDF download; no new backend endpoint. Enrichment: GO/custom GMT, ORA/ranked Wilcoxon/fgsea preranked GSEA; no built-in KEGG database (supplied GMT only), no GSEApy. Entrez IDs from NCBI matrices are annotated to official symbols (R org.*.eg.db for DE tables; NCBI Gene esummary, batched/cached, for classifier top features), Entrez ID retained, unmapped labelled. Artifact storage enforces a per-object cap (`BIONEXUS_ARTIFACT_MAX_BYTES`, default 8 MiB): oversized compressible tables stored gzipped, oversized figure SVGs omitted with PNG/PDF retained, other oversized objects omitted — all recorded in manifest `artifact_storage` so a completed large-study run is never lost to a single 413. FASTQ/nf-core execution out of scope (planning only).

---

## Repository Structure

### `bioai-platform/frontend` (Current Structure)

```
bioai-platform/frontend/
├── src/
│   ├── app/
│   │   ├── (auth)/                       # auth, auth/callback
│   │   ├── (dashboard)/
│   │   │   ├── layout.tsx                # App shell: collapsible sidebar + header
│   │   │   ├── dashboard/page.tsx        # Stats, quick-tools grid, recent jobs
│   │   │   ├── analyze/page.tsx          # Operation hub (all tools listed)
│   │   │   ├── analyze/{tool}/page.tsx   # 27 analyze route dirs; catalog lists 26 methods (see appflow.md)
│   │   │   │   │                         #   tools uniprot
│   │   │   ├── wizard/page.tsx           # 8-step guided pipeline wizard
│   │   │   ├── jobs/page.tsx             # Job list with filter tabs
│   │   │   ├── jobs/[jobId]/page.tsx     # Job detail + share
│   │   │   ├── results/[jobId]/page.tsx  # Unified results page
│   │   │   ├── report/[jobId]/page.tsx   # Print-to-PDF report
│   │   │   ├── history/page.tsx
│   │   │   ├── retrieve/page.tsx         # Fetch-by-accession
│   │   │   ├── settings/page.tsx         # API keys, profile, guest upgrade, tutorial replay
│   │   │   ├── learn/                    # Docs: page.tsx + [topic]/page.tsx
│   │   │   └── shared/[token]/page.tsx   # Public share link viewer
│   │   ├── layout.tsx                    # Root layout (Geist fonts, providers)
│   │   ├── providers.tsx                 # Auth + toast providers
│   │   └── globals.css                   # Tailwind + light sea-glass semantic tokens (legacy class names retained)
│   ├── components/
│   │   ├── ui/                           # Design-system kit: GlassPanel, HudPanel, HudLegend,
│   │   │   │                             #   ClaySegmented, ClaySlider, ClayToggle, CriticalButton,
│   │   │   │                             #   FlatInput, DataCard, TiltCard, PageHeader, BackButton,
│   │   │   │                             #   ResultsReadyBanner, index.ts
│   │   ├── results/                      # PipelineResults, AIInterpretation, BlastPanel, ScoreBars,
│   │   │   │                             #   AlignmentView, PairwiseAlignView, UniprotPanel,
│   │   │   │                             #   PathwayDiagram, PathwayEnrichment
│   │   ├── structure/                    # RamachandranPlot, SecondaryStructure, StructureComparison
│   │   ├── phylo/PhyloTreeViewer.tsx
│   │   ├── alignment/                    # ConservationTrack, PairwiseResultDisplay
│   │   ├── domains/DomainArchitecture.tsx
│   │   ├── interactions/StringDBViewer.tsx
│   │   ├── primers/PrimerDesigner.tsx
│   │   ├── pipeline/                     # JobProgress, PipelineSelector, SequenceInput
│   │   ├── wizard/AnalysisWizard.tsx
│   │   ├── three/DNAHelix.tsx            # Landing hero background (three.js)
│   │   ├── AlphaFoldViewer.tsx · DockingViewer.tsx · StructureViewer.tsx
│   │   ├── learn/LearnPopover.tsx        # Inline help popover
│   │   ├── TutorialWalkthrough.tsx       # First-run onboarding modal
│   │   ├── SequenceTypewriter.tsx · SequenceRetrieval.tsx · AuditInsightPanel.tsx
│   │   ├── InteractionPanel.tsx · GuestBanner.tsx · ErrorBoundary.tsx
│   │   └── SmoothScrollProvider.tsx      # lenis smooth scroll
│   ├── contexts/auth.tsx                 # Supabase session context
│   ├── hooks/useAuditTrail.ts
│   ├── lib/
│   │   ├── api.ts                        # axios client (baseURL /api/backend, 30s/660s timeouts)
│   │   ├── supabase.ts                   # Supabase browser client (PKCE)
│   │   ├── confidence.ts                 # 4-band confidence token logic
│   │   ├── share.ts · errors.ts · export-utils.ts · status-colors.ts
│   │   └── animations.ts
│   ├── types/                            # pipeline.ts, results.ts, audit.ts
├── sentry.client.config.ts · sentry.server.config.ts
├── next.config.mjs                      # /api/backend rewrite → backend (HF Space fallback on Vercel) + Sentry wrapper
└── package.json                         # next 16.3.8, react 19.2, tailwindcss 3.4.17,
                                          #   @phosphor-icons/react, @sentry/nextjs, @supabase/*,
                                          #   axios, framer-motion, gsap, geist, igv, lenis,
                                          #   recharts, three, react-hot-toast
```

### `bioai-platform/backend` (Current Structure)

```
bioai-platform/backend/
├── app/
│   ├── main.py                    # FastAPI app, CORS, Sentry init, startup resume sweeps,
│   │                              #   MD probe, in-process durable worker launch
│   ├── config.py                  # Settings loaded from .env.deploy → .env → env vars
│   ├── deps.py                    # slowapi Limiter (per-user JWT sub, else IP)
│   ├── logging_config.py          # JSON logging + request_id var
│   ├── middleware.py              # RequestIDMiddleware (X-Request-Id)
│   ├── worker.py                  # Durable job worker: python -m app.worker
│   ├── routers/                   # 58 routers mounted in main.py (see API surface below)
│   ├── services/
│   │   ├── auth.py                # get_user_id / require_user_id (Supabase JWT),
│   │   │                          #   X-API-Key auth (SHA-256 hashed keys)
│   │   ├── supabase.py            # get_supabase() service-role client (+ get_client alias)
│   │   ├── cache.py               # Cache layer: Upstash REST / Redis / in-process TTL
│   │   ├── job_events.py          # Append-only job event log (fail-open)
│   │   ├── method_vectors.py      # Local TF-IDF method search/recommendations
│   │   ├── artifact_storage.py    # Large-result offload to private Supabase Storage bucket
│   │   ├── audit_engine.py        # Usage/audit event capture
│   │   ├── export.py              # PDF/JSON report generation (reportlab)
│   │   ├── ncbi_service.py        # NCBI Entrez fetch/search (@ttl_cache)
│   │   ├── pathway_enrichment.py  # Reactome enrichment (cached)
│   │   ├── ssrf.py                # SSRF validation for user-supplied URLs
│   │   ├── rate_limit.py · sequence_utils.py · validators.py · blast_config.py
│   ├── tools/                     # Tool classes (many @ttl_cache on run()):
│   │   ├── blast.py · uniprot.py · alphafold.py · sequence_fetch.py
│   │   ├── ebi_msa.py · pairwise_alignment.py · domain_analysis.py
│   │   ├── admet.py (RDKit) · docking.py (AutoDock Vina) · md_sim.py + md_config.py (OpenMM)
│   │   ├── function_predict.py · sequencing.py
│   │   ├── base.py · registration.py
│   ├── ai/
│   │   ├── interpreter.py · llm_client.py (Gemini default model, env-overridable) · prompts.py
│   ├── pipeline/                  # assembler.py, registry.py, definitions/protein_analysis.py
│   ├── workers/pipeline_worker.py # process_job(): runs `jobs`-table pipelines (heartbeat, live status PATCH)
│   ├── integrations/ncbi/         # blast.py (submit/poll), parser.py
│   ├── data/demo_results.py
│   ├── models/responses.py
│   └── core/storage.py            # (kept; artifacts now go to Supabase Storage)
├── migrations/                    # 001_docking_jobs_columns, 004_auth_user_id,
│                                  #   005_worker_durable (claim RPCs), 006_artifact_storage
├── requirements.txt               # fastapi, uvicorn, slowapi, redis, httpx, biopython,
│                                  #   litellm, sentry-sdk, supabase, reportlab, rdkit,
│                                  #   openmm, pytest
├── Dockerfile · render.yaml
└── supabase/                      # canonical DB migrations (001–007)
```

---

## Authentication Architecture

Auth is Supabase-native (no NextAuth, no custom JWT signing).

```
[Browser]
  1. getSupabase() creates a Supabase client (anon key, PKCE flow).
  2. First visit: signInAnonymously() → guest session.
  3. "Sign in with Google" → supabase.auth.signInWithOAuth('google').

[Guest → Account upgrade]
  4. Guest upgrades via linkIdentity({ provider: 'google' }) — same user_id,
     zero data migration.

[Frontend → Backend API call]
  5. lib/api.ts axios interceptor attaches Authorization: Bearer {access_token}
     (from supabase.auth.getSession()) on every request.
  6. Backend deps (app/services/auth.py) decode the Supabase JWT payload
     (base64url, unverified signature — trusted because requests arrive over
     the private service-role backend and Supabase is the source of truth),
     and return claims['sub'] as user_id.
```

### Guest Flow

- Anonymous Supabase session from first visit.
- Guests can run jobs; the guest banner invites conversion.
- `get_user_id` returns `None` for anonymous requests → routes use `get_user_id` (optional auth) or `require_user_id` (401 if absent).
- **API keys** are an alternative auth path: `X-API-Key` header → SHA-256 hashed → `api_keys.key_hash` lookup → user_id (`get_user_id_from_api_key`, `require_user_or_api_key`).

### Environment Variables

**`bioai-platform/frontend/.env.local`**

```env
NEXT_PUBLIC_API_URL=http://localhost:8000   # backend origin; /api/backend rewrites to it
NEXT_PUBLIC_SUPABASE_URL=
NEXT_PUBLIC_SUPABASE_ANON_KEY=
NEXT_PUBLIC_SENTRY_DSN=
```

**`bioai-platform/backend/.env.deploy`** (loaded first by `config.py`)

```env
SUPABASE_URL=
SUPABASE_SERVICE_ROLE_KEY=        # backend uses service role (RLS bypass) — never exposed

GROQ_API_KEY=                     # primary AI provider (DEFAULT_MODEL)
GOOGLE_API_KEY=                   # fallback AI provider (gemini-2.0-flash, and pro model route)
SENTRY_DSN=

NCBI_EMAIL=                       # required by NCBI Entrez policy
NCBI_API_KEY=                     # optional, raises rate ceiling to 10 req/s
REDIS_URL=                        # optional — Redis cache if set+reachable
UPSTASH_REDIS_REST_URL=           # optional — Upstash Redis REST cache (free tier)
UPSTASH_REDIS_REST_TOKEN=         # optional — pair with the URL above; without either,
                                  # a bounded in-process TTL cache serves, labelled
                                  # cache_provider=in-process-ttl in /health

CORS_ORIGIN=https://bio-nexus-ebon.vercel.app
ENVIRONMENT=development
DEFAULT_MODEL=gemini/gemini-3.5-flash-lite   # optional; this is the code default
PRO_MODEL=                        # optional backup model; only used when explicitly set
DEMO_MODE=false
```

---

## API Surface

There is **no `/api/v1` prefix**. The frontend proxies every backend call through a Next.js rewrite:

```
Browser → /api/backend/{path}  →  {NEXT_PUBLIC_API_URL}/{path}
```

Routers are mounted in `app/main.py` (many declare their own `prefix`):

| Prefix | Module | Endpoints |
|---|---|---|
| `/api/pipelines` | pipelines | `POST /run`, `GET /definitions`, `GET /{pipeline_type}/definition` |
| `/api/pipeline/v2` | pipeline_v2 | `POST /run`, `GET /status/{job_id}` |
| `/api/ai` | ai | `POST /interpret`, `POST /interpret/stream` |
| `/api/jobs` | jobs | `GET /`, `GET /count`, `GET /{job_id}`, `DELETE /{job_id}` |
| `/api/share` | share | `POST /`, `GET /{token}` |
| `/api/profile` | profile | `GET/PUT /` |
| `/api/sequences` | sequences | `POST /fetch`, `POST /validate`, `POST /search` |
| `/api/uniprot` | uniprot | `POST /search`, `POST /detail`, `POST /cds` |
| `/api/alignment` | alignment | `POST /run` (MSA, 5 methods), `POST /pairwise` |
| `/api/structures` | structures | `POST /fetch`, `POST /search`, `POST /inventory` |
| `/api/pathways` | pathways | `POST /search`, `POST /detail`, `POST /kegg/search`, `POST /enrichment` |
| `/api/domains` | domains | `GET /{accession}` + `/features /sites /ptm /topology /motifs /variants /disulfide /composition /go /pathways /all`, `POST /scan` |
| `/api/interactions` | interactions | `GET /{gene_name}` |
| `/api/primers` | primers | `POST /design` |
| `/api/structure_analysis` | structure_analysis | `GET /ramachandran/{pdb_id}`, `GET /secondary_structure/{identifier}`, `GET /compare/{pdb_id}` |
| `/phylo` | phylo | `POST /run`, `GET /status/{job_id}`, `GET /models` |
| `/api/export` | export | `GET /job/{job_id}?format=pdf\|json` |
| `/api/keys` | api_keys | `GET /`, `POST /`, `DELETE /{key_id}` |
| `/api/admin` | cache_stats | `GET /cache-stats`, `POST /cache-stats/reset` |
| `/api/docking` | docking | `POST /run`, `GET /status/{job_id}`, `GET /result/{job_id}/pdb` |
| `/api/sequencing` | sequencing | `POST /run`, `GET /status/{job_id}`, `GET /references` |
| `/api/md` | md | `GET /forcefields`, `POST /run`, `GET /status/{job_id}` |
| `/api/function` | function_predict | `POST /predict`, `GET /status/{job_id}` |
| `/api/admet` | admet | `POST /descriptors` |
| `/api/audit` | audit | `POST /event`, `GET /insights` |
| `/api/ann-xai` | ann_xai | `POST /classify` — gated ANN + explainable AI on user-supplied labelled tabular data; see `docs/ANN_XAI.md` |
| `/api/ngs*`, `/api/rnaseq*`, `/api/geo*` | ngs / ngs_v2 / rnaseq_* / geo* | GEO retrieval, RNA-seq DESeq2, Nextflow NGS runner (see router modules) |
| `/health` | main | `GET /health` (cache stats, queue depth, OpenMM status) |

**Response envelope:** plain JSON bodies per endpoint (no generic `{data, error}` wrapper). Errors return `{"detail": ..., "request_id": ...}`; the frontend normalizes them in `lib/errors.ts`.

### Representative contracts

**`POST /api/pipeline/v2/run`**
```jsonc
// Request
{ "sequence": ">id\nMKTAY...", "steps": ["blast","uniprot","msa","phylo","domains","pathway","alphafold","ai"] }
// Response
{ "job_id": "uuid" }
```

**`GET /api/pipeline/v2/status/{job_id}`**
```jsonc
{ "job_id": "uuid", "status": "running", "current_step": "blast",
  "steps": { "blast": {"status":"complete","progress":100,"data":{...}} } }
```
Pipeline v2 jobs are **in-memory** (`_jobs` dict, daemon thread executor) with best-effort persistence into the `jobs` table so wizard runs appear in history and are shareable.

**`GET /api/jobs`**
```jsonc
{ "jobs": [ { "id": "...", "tool": "blast", "status": "complete", "result": {...} } ] }
```

**`GET /api/docking/status/{job_id}`** returns `{ job_id, status, result?: { poses, vina_log, vina_version, rmsd_*, interactions, from_cache }, error? }`. A missing/foreign job returns `404` (lookup uses `maybe_single()`); `error` is a plain failure message — tracebacks stay in server logs. The docking page ensures a guest session before run/status calls, retries once on `401` after session refresh, surfaces the backend `detail` in error messages, and polls through transient failures with backoff (~2 min, "reconnecting…") instead of stopping on the first error.

**`GET /api/sequencing/status/{job_id}`** returns `{ job_id, status, result?: { qc, alignment, variants, consensus_sequence, report, steps_completed }, error? }`.

**`POST /api/md/run`** `{ pdb_id, mode, forcefield?, solvent?, run_length_ps? }` → `{ job_id }`; status returns the full OpenMM trajectory summary (energy, rmsd, rmsf, temperature, radius_of_gyration, sasa).

---

## Job Execution Architecture

Two execution paths coexist.

### 1. Durable worker (docking, sequencing, pipeline jobs) — `app/worker.py`

Runs as an **in-process background task launched in the FastAPI startup** (`await start_worker()`) and can also run standalone (`python -m app.worker`). See `durable-worker-design.md`.

- **Claim:** `claim_next_docking_job` / `claim_next_sequencing_job` / `claim_next_pipeline_job` RPCs use `FOR UPDATE SKIP LOCKED` against `status = 'queued' AND attempts < max_attempts`.
- **Tables:** `docking_jobs` (also carries `tool_type="md"` and `tool_type="function_predict"` jobs), `sequencing_jobs`, `jobs`.
- **Concurrency caps:** `docking: 2`, `sequencing: 1`, `pipeline: 1`, `md: 1`, `function_predict: 1`.
- **Retry:** `attempts` increments per claim; on failure, job is re-queued unless `attempts >= max_attempts` (→ `failed`).
- **Stuck-job sweep:** every 20 poll ticks (~60s), rows stuck in `running` with `claimed_at` older than 90 min are reset to `queued`.
- **Live progress:** `workers/pipeline_worker.process_job()` PATCHes job status to Supabase via a callback and heartbeats `claimed_at` so the sweep never reclaims a live job.

### 2. In-memory thread executor (pipeline v2 / interactive)

`pipeline_v2` runs each job in a daemon `threading.Thread` (`_run_pipeline`), storing progress in a process-local `_jobs` dict guarded by a lock. It persists a lightweight `jobs` row for history/share.

### Startup resilience (`app/main.py`)

- `_fail_stuck_jobs()` — non-terminal `jobs` left from a previous process are marked `failed` on boot.
- `_fail_stuck_dockseq_jobs()` — same for `docking_jobs` / `sequencing_jobs` older than a 30-min grace period.
- MD force-field/solvent matrix verified at startup (real alanine-dipeptide `createSystem` probe); OpenMM presence checked.

---

## External Service Wrappers

External calls live in `app/tools/*` and `app/services/*` as thin clients (httpx/async). Most `run()`/`fetch_*` methods are wrapped with `@ttl_cache` from `services/cache.py`.

| Service | Client | Notes |
|---|---|---|
| NCBI Entrez | `services/ncbi_service.py` | `tool` + `email` params, optional API key, cached |
| EMBL-EBI Tools | `tools/blast.py`, `tools/ebi_msa.py` | job-based submit/poll; BLAST honors program/db/max_hits, DNA queries, 65-min poll cap |
| UniProt REST | `tools/uniprot.py` | reviewed/organism filters, fast-path + debounce |
| AlphaFold DB | `tools/alphafold.py` | prediction retrieval via PDB/AlphaFold |
| RCSB PDB | `routers/structures.py`, `structure_analysis.py` | fetch, inventory, Ramachandran, DSSP, Foldseek compare |
| InterProScan / PROSITE | `tools/domain_analysis.py` | domains + raw-sequence scan |
| Reactome / KEGG | `services/pathway_enrichment.py`, `routers/pathways.py` | search, detail, enrichment (cached) |
| STRING | `routers/interactions.py` | interaction lookup |
| AutoDock Vina | `tools/docking.py` | local subprocess; parses 1.2.7 log (RMSD l.b./u.b., version, seed) |
| OpenMM | `tools/md_sim.py` | implicit-solvent MD; validated ff×solvent matrix |
| RDKit | `tools/admet.py` | in-process descriptor computation |
| Gemini REST + LiteLLM | `ai/interpreter.py` `_complete_text`, `ai/llm_client.py` | Google Gemini (`gemini/gemini-3.5-flash-lite` default, `DEFAULT_MODEL` env override) via direct generativelanguage `generateContent` primary (`x-goog-api-key` header, JSON mode for structured replies) with LiteLLM fallback for the same candidate, then explicitly configured `PRO_MODEL` backup; only configured providers are added, duplicate primary/fallback candidates are de-duplicated. Direct REST is primary because new-format Google keys work there (NutriScan live proof) while the LiteLLM route returned unavailable for NGS explain/suggest-groups |

### AI fallback chain (`ai/llm_client.py`)

```
provider list (in order):
  {DEFAULT_MODEL}               if GOOGLE_API_KEY set
                                (code default gemini/gemini-3.5-flash-lite;
                                 DEFAULT_MODEL env var overrides it)
  gemini/gemini-3.5-flash-lite  fallback entry, if GOOGLE_API_KEY set
  {PRO_MODEL}                   backup, only if PRO_MODEL is explicitly
                                set in the environment (never the built-in
                                default, which is not a Gemini model)
```
On provider failure the client advances to the next configured model. If none succeed the endpoint returns an honest error the UI surfaces as a visible banner — never fabricated analysis.

---

## Frontend API Client (`lib/api.ts`)

- Two axios instances: `api` (30s timeout) and `longApi` (660s) — both `baseURL: '/api/backend'`.
- Request interceptor attaches `Authorization: Bearer` from `supabase.auth.getSession()`.
- Typed function exports per resource: `runPipelineV2`, `getPipelineStatusV2`, `runBlast`, `runAlignment`, `runPairwiseAlignment`, `fetchStructure`, `runDocking`, `runSequencing`, `computeADMET`, `runMD`, `predictFunction`, `searchUniprot`, `scanPrositeSequence`, `searchPathways`, `runEnrichment`, `getApiKeys`, `createShareLink`, `getExportUrl`, etc.
- Streaming AI text uses `fetch('/api/backend/api/ai/interpret/stream')` directly.

## Job Status Polling (Frontend)

Tool pages poll their job-status endpoint with `setInterval` while `status` is non-terminal (`queued`, `running`, and the intermediate states like `submitted_to_ncbi`, `polling_ncbi`, `parsing`, `interpreting`, `pathway_enrichment`, `fetching_alphafold`), and stop on `complete` / `failed`. Terminal statuses are `complete` + `failed`.

## TypeScript Types

Types live in `src/types/` (`pipeline.ts`, `results.ts`, `audit.ts`) — e.g. `JobStatus`, `BlastResult`, `DockingResult` (poses, vina log, interactions), `SequencingResult` (QC, variants, consensus), `ADMETResult` (Lipinski/Veber/Ghose/Egan/MDDR, PAINS/Brenk, absorption/distribution/metabolism/toxicity), `MDSimulationResult` (energy/RMSD/RMSF/Rg/SASA), `FunctionPredictionResult` (GO terms, EC numbers). No `any` in new code; unknown external JSON is narrowed explicitly.

## CORS Configuration

`app/main.py` uses `settings.CORS_ORIGINS` from `app/config.py`; the default single origin is `https://bio-nexus-ebon.vercel.app`, overridable via `CORS_ORIGIN` / comma-separated `CORS_ORIGINS`.

## Error Codes Reference

```
AUTH_REQUIRED        — missing/invalid Supabase JWT (401)
JOB_NOT_FOUND        — job_id does not exist or is not owned by the caller (404)
SEQUENCE_INVALID     — FASTA/sequence fails validation (400)
BLAST_TIMEOUT        — external BLAST job exceeded poll cap (65 min)
EXTERNAL_API_DOWN    — external service unavailable
RATE_LIMIT_EXCEEDED  — slowapi 429 (per-user by JWT sub, else IP)
WORKER_LOST_ON_RESTART — job stranded by a previous process (marked failed at boot)
```
Errors carry `request_id` (from `RequestIDMiddleware`) so support can correlate logs/Sentry.

## Deployment

### Frontend — Vercel
- Deployed from `bioai-platform/frontend/`; `NEXT_PUBLIC_API_URL` read at build time (rewrite forces clean rebuild).
- Sentry DSN as `NEXT_PUBLIC_SENTRY_DSN` (error reporting + tracing only; no session replay, `sendDefaultPii: false`).
- Per-route titles/meta descriptions via segment `layout.tsx` metadata (catalog, all method pages, workspace sections, auth); favicon `src/app/icon.svg`; custom `not-found.tsx`; landing mobile menu; `overflow-x: clip` on html/body with media capped at container width.
- Privacy/terms pages at `/privacy` and `/terms`; 18+/guardian-consent declaration gates sign-in and guest entry. DPDP self-audit: `docs/COMPLIANCE_DPDP.md`. No payments/subscriptions exist.
- Production URLs: https://bio-nexus-ebon.vercel.app and https://bionexus-phi.vercel.app (both Vercel projects deploy `main` to production)

### Backend — Hugging Face Spaces
- Space: `Samad14/bio-nexus-api` (SDK docker, `app_port: 7860`); Dockerfile installs OpenMM, RDKit, and pre-compiled PhyML from bioconda.
- Env vars set as Space secrets.

### Data — polyglot persistence (docs/DATABASE_ARCHITECTURE.md)
- Single Supabase project is the Postgres system of record (users, jobs, API keys, queue); migrations in `supabase/migrations/` (paste into the Supabase SQL Editor; idempotent/guarded). Backend uses the service-role client, so owner predicates live in every query. New tables ship RLS-enabled service-role-only; the open advisor warning about a public table is a separate named follow-up, not fixed blindly.
- Documents: per-tool params/results in JSONB (`jobs.result`/`context_json`, queue payload/result) with GIN `jsonb_path_ops` indexes — the MongoDB workload without a second database.
- Search: `GET /api/jobs/search` — Postgres FTS (`search_tsv` GIN) + pg_trgm fuzzy via `search_jobs_fuzzy` RPC after migration `20261227220000_polyglot_persistence.sql`; owner-scoped ILIKE fallback, provider labelled, until then. No Elasticsearch cluster at this scale.
- Events: append-only `job_events` (time-series workload; Cassandra rejected at this write volume), fail-open emission, `prune_job_events(90)` retention.
- Vectors: method search/recommendation (`/api/tools/search`, `/api/tools/{id}/similar`) on deterministic local TF-IDF, provider `local-tfidf`; pgvector-ready `method_embeddings` table deliberately unpopulated until a real embedding model is chosen.
- Large artifacts offloaded to private Supabase Storage buckets (`services/artifact_storage.py`, RNA-seq `rnaseq-artifacts`) with `storage_url`/manifest recorded on the row; RNA-seq results expire after 24 h.
- Cache: `app/services/cache.py` — Upstash Redis REST (`UPSTASH_REDIS_REST_URL`/`TOKEN`) or `REDIS_URL` when configured, else bounded in-process TTL (512 entries/32 MiB); all operations fail open; provider labelled in `/health` and cache-stats. GEO series metadata (15-min TTL) uses this layer; the GEO prepared matrix cache stays in-process by design.
- Queue: Postgres-backed (`rnaseq_expression_queue`, SKIP LOCKED claims with leases), not a separate broker.
