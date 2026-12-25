# NGS execution architecture — free-tier plan and limits

Status: implemented for the GEO count-matrix path (2026-12-23) and for the
FASTQ -> Salmon -> tximport -> DESeq2 Nextflow pipeline as a capped
synthetic demo (2026-12-23, see section 11). Production user FASTQ remains
gated behind a budget-capped compute decision; nothing here provisions
paid compute. Research use only — outputs are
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
  -> choose_matrix | choose_comparison | no_counts | unsupported_assay | raw_reads_available | ready
     | invalid_accession | not_found | no_clear_comparison | upstream_timeout | upstream_error
     (every prepare outcome is a structured finding, never a bare error: unsupported_assay =
      the Series exists but its assay is not RNA-seq, e.g. GSE28 microarray; no_clear_comparison =
      counts retrieved but GEO metadata describes no single replicated two-group comparison, so
      no groups are guessed; not_found/invalid_accession name the problem; upstream_timeout =
      the prepare deadline elapsed at NCBI, retryable. Prepare is an async job
      (POST /prepare/jobs → poll) with a 10-minute budget and stage progress;
      invalid_count_matrix = deposited matrix retrieved but fractional/normalised,
      not raw integer counts (GSE176078), refused without rounding or ENA fallback. Input is normalised — whitespace,
      lowercase and pasted NCBI GEO URLs (acc=GSE…) are accepted. Series metadata is cached
      ~15 min and prepared results ~10 min in-process, so repeat searches are instant; the
      200-sample cap warning is shown on choose_matrix/choose_comparison as well as ready.
      The UI shows elapsed retrieval progress and renders every status as an informative
      card with alternatives, Retry where retryable, and the NCBI GEO link.)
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
| **HF Space cpu-basic (current)** | Free | GEO DESeq2 ≤200 samples (raised 2026-12-23; 126-sample GSE157103 verified ~5 min; cap disclosed at prepare stage), Salmon-scale work | 2 vCPU/16 GB; no Docker-in-Docker |
| Nextflow on the Space | Free | Demo/teaching pipelines | Docker executor impossible; workaround = "fat image" with all tools preinstalled + Nextflow **local executor**. CI demo path: run the same fat-image/local-executor pipeline on test data in GitHub Actions for verification only |
| HF Jobs cpu-basic | ~$0.01/h | Burst DESeq2 / Salmon | Prepaid balance = natural budget cap; set cap before enabling |
| HF Jobs cpu-upgrade | ~$0.03/h | Larger Salmon/Nextflow local-executor runs | Same prepaid cap; still no STAR-human memory class at low tiers |
| Modal | $30/mo free credit | Best free-ish backend later | Credit exhaustion must degrade to queue-closed, never surprise billing |
| Oracle Cloud ARM free tier | Free with asterisks | Always-on worker | Capacity/availability and account-reclamation caveats; not relied on |
| Vercel / Supabase functions | Free tiers | Orchestration, metadata, webhooks only | Timeouts/memory rule out DESeq2/FASTQ compute |

Production user FASTQ at scale remains the paid step: human references,
persistent scratch and reference indexes (STAR would need ≥32 GB RAM per
alignment and is not the route; Salmon quantification is). Decision for
Samad: pick a monthly budget cap (e.g. HF Jobs prepaid $5–10, or Modal
$30/mo credit with credit-exhaustion degrading to queue-closed) before
`BIONEXUS_FASTQ_USER_JOBS=enabled` is set; until then only the capped
synthetic demo runs, labelled as such in API and UI.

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


## 11. FASTQ pipeline — implemented and executed (2026-12-23)

The missing FASTQ -> counts block is built:
`bioai-platform/backend/app/ngs/workflows/rnaseq-fastq/main.nf` is a
Nextflow DSL2 workflow with seven processes — `VALIDATE_INPUTS`,
`FASTP_QC_TRIM` (per sample), `SALMON_INDEX`, `SALMON_QUANT` (per sample,
`--validateMappings`), `TXIMPORT_COUNTS`, `DESEQ2_CORE` (the existing
BioNexus DESeq2 core in Salmon/tximport mode with length offsets,
`countsFromAbundance="no"`; TPM inspection-only, never rounded into
counts), `PACKAGE_PROVENANCE` (manifest, checksums, versions, cleanup
inventory). Per-sample steps parallelise; DESeq2 runs once on the coherent
gene-by-sample matrix. The fat tool image
(`workflows/rnaseq-fastq/Dockerfile`, also baked into the backend image)
carries Nextflow 24.10.5 + Java 17 + fastp + Salmon 1.10.0 + R/DESeq2/
tximport, with Nextflow's local executor (no Docker-in-Docker on the
Space). STAR remains documented-only (≥32 GB RAM).

Executed for real on the in-repo synthetic positive control (240 synthetic
genes, 6 samples, 6,000 read pairs/sample, planted ×4/÷4 fold changes,
fixed seed; licence-clean, not biological data): exit 0 in ~52 s, all
seven processes COMPLETED in `pipeline_info/trace.txt` (17 tasks), count
matrix 240×6, DESeq2 recovered 30/30 planted up-regulated and 14/30
planted down-regulated genes at padj<0.05 with 0 false positives.
Evidence is committed under `workflows/rnaseq-fastq/evidence/`. A CI
workflow definition that re-executes the demo on changes is prepared
locally but could not be pushed (the GitHub App lacks workflows
permission, HTTP 403); until Samad adds it, re-execution is by the demo
endpoint / local run above. Actions would be verification only — never a
user-job backend.

API/orchestrator (`app/ngs/fastq_runner.py`, routes
`/api/ngs/v2/rnaseq-fastq/*`): capabilities report tool availability and
mode precisely; default mode is `demo_only` — the capped synthetic demo
runs free wherever the tools are installed, arbitrary user FASTQ is gated
behind `BIONEXUS_FASTQ_USER_JOBS=enabled` plus caps (default 12 samples,
200 MB total FASTQ, 1 concurrent job, 30 min timeout, 24 h result TTL).
Jobs have a state machine (SUBMITTED/RUNNING/SUCCEEDED/FAILED/CANCELLING/
CANCELLED/EXPIRED), cancellation kills the process group, and raw/trimmed
FASTQ plus the Salmon index and Nextflow work dir are deleted on success,
failure and cancel; result packages expire and are swept. A run is
labelled a Nextflow execution only when exit 0 and the trace contains all
seven processes. The RNA-seq page shows the demo/gated labelling in the
advanced panel; GEO raw-read recovery text states the same gate.

Remaining paid decision (unchanged): enabling production user FASTQ at
real scale needs Samad's budget cap first — HF Jobs prepaid $5–10
(~$0.01–0.03/h class) or Modal credit-only. Until then the honest claim
is: GEO-to-report end-to-end free; FASTQ-to-report end-to-end proven on
the capped synthetic demo, gated for production user data.


## 12. Unified NGS hub (2026-12-23)

`/analyze/ngs` and `/analyze/ngs-v2` render one hub (`NgsWorkspace`):
segmented input routes (GEO accession / raw count matrix / FASTQ /
sample sheet), a four-step stepper, and a per-route stage diagram whose
provider labels state what actually runs — fastp/Salmon stages are marked
not-run on deposited-count routes. GEO mode embeds the existing workflow
(confirmation gate unchanged); counts mode is the expression workspace;
FASTQ mode holds the synthetic demo, Nextflow runner and production
planning together (previously scattered under an advanced fold); the
sample-sheet mode documents the shared metadata model. Results gain
sticky section tabs (Overview / QC / Differential expression / Heatmap /
Enrichment / Downloads). Whole-site harmony tokens (spacing, concentric
card/inner radii, pressed states, one card style, defined
`btn-secondary`) live in `globals.css`; sea-glass identity unchanged.
No execution semantics changed: GEO/counts free, FASTQ demo-only gated.
