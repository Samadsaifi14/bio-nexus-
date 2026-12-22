# NGS execution architecture — free-tier plan and limits

Status: implemented for the GEO count-matrix path (2026-12-23). FASTQ /
Nextflow production execution remains **planning-only**; nothing in this
document provisions paid compute. Research use only — outputs are
differential-expression statistics, **not a clinical diagnosis**, and no
medical/translational validity is claimed for any individual result.

## 1. Layers (what runs where, all free tier)

| Layer | Service | Role | Hard limits that shape the design |
|---|---|---|---|
| Frontend | Vercel (bio-nexus-ebon.vercel.app) | `/analyze/ngs(-v2)` `RnaSeqWorkflow`, confirmation UI, polling | No long compute; orchestration/metadata only |
| API + worker | Hugging Face Space `Samad14/bio-nexus-api`, cpu-basic (2 vCPU / 16 GB RAM / 50 GB ephemeral) | FastAPI, GEO fetch/prepare, Supabase queue worker thread in the **same container**, R/DESeq2 | No Docker-in-Docker; ephemeral disk; single container = single R job at a time is the safe assumption |
| Queue + artifacts | Supabase Postgres `rnaseq_expression_queue` + private bucket `rnaseq-artifacts` | Leased job queue, queued inputs, result packages, 1 h signed URLs | Per-object size cap (413s observed ~15–22 MB) — artifacts are gzipped/omitted-with-label under an 8 MB cap |
| Source data | NCBI GEO / ENA | Deposited raw-count supplements, sample characteristics | Re-downloaded per prepare (rate-limited, §5); SHA-256 pinned between prepare and run |

GEO DESeq2 therefore runs **free on the existing Space**. Human STAR
alignment needs ≥32 GB RAM and does not fit cpu-basic; the FASTQ route, if
ever enabled, is Salmon quantification (much lower memory) or a paid
executor (§7) — never STAR on the free Space.

## 2. Job lifecycle / state machine

```
prepare (public, rate-limited)
  -> choose_matrix | choose_comparison | no_counts | raw_reads_available | ready
ready --user confirms groups/design--> QUEUED --claim(lease)--> RUNNING
QUEUED/QC_REVIEW --cancel--> CANCELLED        (queued inputs deleted)
RUNNING --cancel flag + R process-group kill--> CANCELLING -> CANCELLED
RUNNING --success--> SUCCEEDED                (queued inputs deleted)
RUNNING --QC stage--> QC_REVIEW --approve--> QUEUED(phase=infer)
RUNNING --lease lost--> QUEUED (attempts < 3) | FAILED
any terminal/QC state --recorded expiry passes--> EXPIRED (sweeper deletes)
```

Invariants: groups are never run unconfirmed (422 gate); source and
metadata SHA-256 must match the prepared values at submit; the R design
matrix must be full-rank with residual degrees of freedom or the run fails
closed; owner scoping on every job/result read.

### Multi-factor design

`geo_automatic.prepare` surfaces **every varying GEO characteristic** as a
factor table. Orthogonal biological factors are auto-added as covariates
(e.g. GSE60450 `~developmental_stage + immunophenotype`, GSE130437
resistance `~cell_line + resistance`); confounded, collinear, incomplete,
identifier-like or degree-of-freedom-breaking factors are reported as
unmodelled with the reason — never silently ignored, never added if they
would break the rank check. The confirmation screen shows the per-sample
metadata table, the design formula and unmodelled-factor warnings before
anything runs, and the confirmation (groups, covariates, formula, sample
table, timestamp) is recorded in the result manifest.

## 3. Storage, expiry, deletion

Temporary by default — this is a free-tier product, not an archive.

- **Result package TTL: 24 h** (`BIONEXUS_RNASEQ_RESULT_TTL_HOURS`, 1–720).
  `created_at`/`expires_at`/retention notice are in the manifest, the queue
  status and the UI countdown. Signed artifact URLs remain 1 h.
- **Queued-input TTL: 24 h** (`BIONEXUS_RNASEQ_QUEUED_TTL_HOURS`). Queued
  inputs are deleted on success and on cancel; QC-review inputs are kept
  only until inference completes. GEO matrices are **not duplicated** in the
  reproducibility bundle (re-fetchable by accession + pinned SHA-256, see
  `inputs/RECOVERY.txt`); user uploads stay in the expiring bundle because
  they are not re-fetchable.
- **Sweeper**: a throttled thread in the worker loop (every 15 min) deletes
  expired Supabase prefixes (`{user}/queued/{job}` and `{user}/{run}`),
  queue rows (tombstone fallback), and local job folders. Status reports
  `EXPIRED` once the recorded expiry passes, before/after sweeping.
- **Legacy safety**: expiry is enforced only where it was *recorded*
  (payload/manifest). Pre-existing rows/results are never deleted by a
  deploy; the optional migration
  `supabase/migrations/20261223020000_rnaseq_expression_expiry.sql` adds an
  `expires_at` column + `EXPIRED` state and backfills legacy rows with a
  24 h grace expiry. **Code works before the migration runs** (payload- and
  manifest-based expiry); the migration only makes expiry queryable and
  starts the legacy clock. Decision for Samad: run it when ready to start
  legacy deletion.

## 4. Cancellation

Queued/QC jobs cancel immediately and their inputs are deleted. Running
jobs: cancel sets a flag (payload + in-process event); the worker heartbeat
observes it and the R subprocess is stopped via process-group
SIGTERM→SIGKILL; the job lands in `CANCELLED` and inputs are deleted. The
UI shows a cancel button for queued and running GEO jobs and an honest
"Cancelling…" state — no fake instant stop.

## 5. Quotas and rate limits (free-tier guardrails)

All env-configurable (`app/rnaseq/lifecycle.py`), enforced at enqueue for
every entry point (GEO, upload, recovery), with HTTP 429 and an actionable
message; guest flow is unchanged (auth still required to run).

| Guardrail | Default | Env |
|---|---|---|
| Concurrent active jobs / owner | 2 | `BIONEXUS_RNASEQ_MAX_CONCURRENT_PER_OWNER` |
| Jobs / owner / rolling 24 h | 20 | `BIONEXUS_RNASEQ_MAX_JOBS_PER_OWNER_PER_DAY` |
| Global queue depth (queued+running+QC) | 20 | `BIONEXUS_RNASEQ_MAX_QUEUE_DEPTH` |
| Samples per hosted DESeq2 run | 100 | `BIONEXUS_RNASEQ_MAX_SAMPLES` |
| Public GEO prepare / client / hour | 30 | `BIONEXUS_GEO_PREPARE_PER_HOUR` |

The prepare limiter is in-process (single free container; resets on
restart) and exists because prepare re-downloads the matrix each call.
Counts come from the queue itself, so quotas survive restarts.

## 6. Cost guardrails

- No paid provisioning is enabled by this code. Every limit above exists to
  keep usage inside free tiers: HF cpu-basic Space, Supabase free
  storage/DB, Vercel hobby bandwidth.
- Storage growth is bounded by TTL + sweeper + per-object caps; compute is
  bounded by sample cap, queue depth, per-owner caps and the 600 s R
  timeout.
- GitHub Actions is used for CI/test data only. Its terms prohibit using
  it as a user-job backend, so it is **not** an execution option.
- Any future paid executor must ship with a hard budget cap and an
  automatic stop (see §7) before the first job runs.

## 7. Free vs paid execution options (decision table, not enabled)

| Option | Cost shape | Fits | Notes / caps |
|---|---|---|---|
| **HF Space cpu-basic (current)** | Free | GEO DESeq2 ≤100 samples, Salmon-scale work | 2 vCPU/16 GB; no Docker-in-Docker |
| Nextflow on the Space | Free | Demo/teaching pipelines | Docker executor impossible; workaround = "fat image" with all tools preinstalled + Nextflow **local executor**. CI demo path: run the same fat-image/local-executor pipeline on test data in GitHub Actions for verification only |
| HF Jobs cpu-basic | ~$0.01/h | Burst DESeq2 / Salmon | Prepaid balance = natural budget cap; set cap before enabling |
| HF Jobs cpu-upgrade | ~$0.03/h | Larger Salmon/Nextflow local-executor runs | Same prepaid cap; still no STAR-human memory class at low tiers |
| Modal | $30/mo free credit | Best free-ish backend later | Credit exhaustion must degrade to queue-closed, never surprise billing |
| Oracle Cloud ARM free tier | Free with asterisks | Always-on worker | Capacity/availability and account-reclamation caveats; not relied on |
| Vercel / Supabase functions | Free tiers | Orchestration, metadata, webhooks only | Timeouts/memory rule out DESeq2/FASTQ compute |

Production FASTQ (nf-core/rnaseq with STAR, human references) remains the
paid step: it needs ≥32 GB RAM per alignment, persistent scratch and
reference indexes. Decision for Samad: pick a monthly budget cap
(e.g. HF Jobs prepaid $5–10) before any of §7 is wired up; until then the
raw-reads path stays an honest "recovery route identified, not submitted".

## 8. Medical / translational limits

- Research and education use. Differential expression is a group-level
  statistic on deposited data; it is **not** a clinical diagnosis, risk
  score or treatment recommendation for any person.
- GEO metadata grouping is submitter-declared and user-confirmed, not
  independently verified; biological independence, batch structure beyond
  recorded factors, and count provenance limits are stated in the manifest.
- The ANN+XAI classifier panel predicts the confirmed label for unseen
  samples from the same study distribution only; cross-study and clinical
  generalisation are not established.
- Unmodelled/confounded factors (§2) bound interpretation: a confounded
  factor's effect cannot be separated from the group effect, and the UI
  says so instead of hiding it.

## 9. Acceptance tests

Backend (`bioai-platform/backend/tests/test_ngs_lifecycle.py` plus existing
GEO/queue suites): GSE60450-shape factorial auto-covariate; GSE130437-shape
cell-line covariate with collinear cell-type reported; confounded factor
warned, not modelled; quota/rate-limit 429 paths; cancel queued deletes
inputs; cancel running sets flag/kills R; expiry status + sweeper deletes
prefixes/rows; legacy rows untouched pre-migration; manifest
created/expires/confirmation/design; GEO source label (not
"reviewed-recovery"); bundle omits re-fetchable GEO counts.
Frontend: typecheck + production build. Live: `/health` revision matches
the pushed commit, capabilities report lifecycle limits, prepare
GSE60450 shows `developmental_stage` covariate and GSE130437 resistance
shows `cell_line`.

## 10. Phased rollout

1. **Now (this change)**: multi-factor design, recorded expiry + sweeper,
   cancellation, quotas/rate limit, confirmation UI, docs. No schema
   dependency; legacy data untouched.
2. **Samad runs the expiry migration** when ready: legacy grace clock
   starts; expiry becomes queryable; claim guard refuses expired inputs.
3. **Optional**: prepare response caching (matrix reuse) if prepare
   traffic grows; per-user (authenticated) prepare limits.
4. **Paid decision point**: budget-capped HF Jobs/Modal executor for
   FASTQ/Salmon/Nextflow production; fat-image + local-executor Nextflow
   demo in CI first. Nothing here auto-enables.
