---
title: Bio Nexus API
emoji: 🧬
colorFrom: blue
colorTo: green
sdk: docker
app_port: 7860
pinned: false
---

# Bio Nexus 🧬

[![Security Scan](https://github.com/Samadsaifi14/bio-nexus-/actions/workflows/security.yml/badge.svg)](https://github.com/Samadsaifi14/bio-nexus-/actions/workflows/security.yml)
[![Deploy](https://github.com/Samadsaifi14/bio-nexus-/actions/workflows/deploy.yml/badge.svg)](https://github.com/Samadsaifi14/bio-nexus-/actions/workflows/deploy.yml)

**Bioinformatics analysis with traceable scientific evidence.**

Live: [bio-nexus-ebon.vercel.app](https://bio-nexus-ebon.vercel.app) · [bionexus-phi.vercel.app](https://bionexus-phi.vercel.app) · Backend API: `https://samad14-bio-nexus-api.hf.space`

> Last verified against the live site and code: 24 December 2026.

Start from a biological question, then choose from **26 methods** across Genomics, Sequence Biology, Structural Biology, Drug Discovery, and Systems Biology & Utilities. Each method opens a dedicated workspace with its own inputs, quality checks, provenance, and interpretation limits — measured values, model estimates, and AI interpretation are kept distinct.

```
NCBI → paste sequence → BLAST → confusing output → copy accession →      (the old way)
open UniProt → new tab → scroll → open AlphaFold → download PDB → ...

Paste sequence → press Run → read one page that explains everything.    (Bio Nexus)
```

## Contents

- [Features](#features)
- [Pipeline architecture](#pipeline-architecture)
- [Repository layout](#repository-layout)
- [Stack](#stack)
- [Getting started](#getting-started)
- [Usage](#usage)
- [Limitations](#limitations)
- [Status](#status)
- [Contributing](#contributing)
- [License](#license)

## Features

### Sequence & alignment
- **BLAST** — DNA and protein similarity search with database/program selection and E-value/bit-score/identity explained inline
- **Pairwise alignment** — global & local (Needleman-Wunsch / Smith-Waterman), standalone tool or "Align pair" from any BLAST hit
- **MSA** — ClustalOmega, MUSCLE, Kalign, MAFFT, T-Coffee with method selector and color-coded viewer
- **Primer design** — Primer3 with configurable product size, Tm, GC content

### Somatic variant report (research use only)
- **Somatic Variant Report** (`/analyze/clinical-report`) — targeted-panel VCF → clinical-style report: Ensembl VEP annotation (HGVS, exon, consequence), CIViC somatic evidence, AMP-ASCO-CAP-style tier rule engine with fired rules shown, therapy evidence and recruiting-trial tables, HTML/JSON export. **Research use only — not for clinical decisions**; roadmap to clinical grade in `docs/CLINICAL_NGS_ROADMAP.md`. VCF processed in-request, never stored.

### Evolution & annotation
- **Phylogenetic tree** — NJ / UPGMA / ML methods, bootstrap colour scale, rectangular/circular layouts, SVG/PNG/Newick export
- **Domain & motif analysis** — InterProScan (Pfam, SMART, PROSITE…) plus raw-sequence PROSITE scanning
- **Pathway enrichment** — Reactome + KEGG with statistical enrichment
- **UniProt / function prediction / protein interactions** — annotation, function inference, interaction lookup

### Structure & drug discovery
- **Structure viewer** — PDB retrieval + AlphaFold prediction, in-browser Mol* (PDBe) and 3Dmol.js rendering
- **Structure analysis** — Ramachandran plot, secondary-structure assignment, Foldseek structure comparison
- **Molecular docking** — self-hosted AutoDock Vina 1.2.7, full log (RMSD l.b./u.b.), RMSD table, run-config UI; status polling tolerates transient backend outages (reconnecting with backoff for ~2 min instead of failing on the first blip), and job errors are plain messages, never tracebacks
- **MD simulation** — Amber-style implicit solvent, verified force-field × solvent matrix (ff14SB/ff15ipq/ff19SB/amberfb15/CHARMM36 × OBC1/OBC2/GBN2), integrity startup probe
- **ADMET** — RDKit descriptor computation with traffic-light property readout

### Sequencing & RNA-seq
- **NGS platform (unified hub)** — one search-first entry at `/analyze/ngs` (and `/analyze/ngs-v2`) with four input routes — GEO accession, raw count matrix upload, FASTQ reads, sample sheet/metadata — a stepper (Input → Confirm groups & design → Run → Results), a per-route pipeline diagram with honest provider labels (read QC/trimming and quantification are marked not-run on deposited-count routes, where they genuinely do not execute), and one results workspace with sticky tabs (Overview / QC / Differential expression / Heatmap / Enrichment / Downloads) holding the heatmap, volcano/MA plots, log2 fold-change tables and download package together. GEO raw-count retrieval (submitter supplementary matrices labelled raw counts, plus the NCBI-generated BETA count matrix when NCBI serves one for the series — verified for human series such as GSE164073; mouse coverage not verified and only used if NCBI actually serves it; clear stop when none is available — every GEO prepare outcome is a structured finding instead of a generic error (`unsupported_assay` for a non-RNA-seq Series such as GSE28 microarray, `no_counts`, `no_clear_comparison` when counts exist but GEO metadata describes no single replicated two-group comparison, `not_found`, `invalid_accession`, retryable `upstream_timeout` after the prepare deadline, `invalid_count_matrix` when the deposited matrix is fractional/normalised rather than raw integer counts (e.g. GSE176078's misnamed tar.gz of fractional estimated counts — rounding is refused and the slow ENA fallback is not triggered); GEO prepare runs as an async job (start → poll → result) with a 10-minute NCBI budget and stage/elapsed progress, so large studies finish instead of timing out and no proxy can kill one long-held request), each naming the study where known with alternatives, Retry and the NCBI GEO link; accession input accepts whitespace, lowercase and pasted GEO URLs, series/prepared results are cached in-process so repeat searches are instant, retrieval shows elapsed progress, the 200-sample cap warning appears at matrix/comparison choice as well as ready, and DESeq2 is never applied to microarray intensities or guessed groups; ENA raw-read recovery route when GEO supplements are missing), metadata-suggested sample groups that the user must confirm before anything runs, R/DESeq2 differential expression with library-size/PCA/sample-distance QC, volcano/MA plots and expression heatmaps, with a verified GEO example (GSE60450) that prepares live. The FASTQ tab shows only the current truth: the seven-process Nextflow DSL2 demo (demo_only, free) and production user FASTQ gated pending a budget cap — the legacy Docker variant-calling runner and nf-core admin planning panels were removed from the hub on 2026-12-23. A disease/condition classifier panel inside the workflow trains the gated ANN+XAI engine on log-CPM expression with the confirmed labels (≥10 samples/group or it refuses; held-out metrics vs baselines; permutation importance + integrated gradients). It predicts the label for unseen samples from the same study only — not a clinical diagnosis, and cross-study generalisation is not established. Phase 2 adds: optional LLM group suggestion from sample descriptions (sample IDs validated server-side; user confirmation still required, deterministic metadata grouping remains the fallback), a grounded AI explanation of the computed QC/DE/enrichment/classifier values (citation-validated — invented genes, pathways or numbers are refused, honest unavailable state when no LLM provider is reachable; the deterministic 'What this means biologically' panel — generated only from the run's computed DESeq2/GO/classifier values with traceable numbers, gene cards, GO fold-enrichment, classifier genes grouped by labelled annotation source, and QC/confounder caveats — is always shown and is the interpretation of record when no LLM is configured), and HTML/PDF report export. A clinic-style AI result page opens from the RNA results workspace (full-page plain-language report: research-use-only banner, key findings with traceable numbers, key genes, pathways, classifier result with baselines when trained, caveats, optional citation-validated AI summary, HTML/PDF download — group-level association in one study, never an individual diagnosis). Enrichment is GO/custom-GMT with ORA, ranked Wilcoxon or fgsea preranked GSEA; KEGG is available via a supplied GMT, not a built-in database. Entrez-keyed NCBI matrices are annotated with official gene symbols (DE tables from local org.*.eg.db annotation; classifier top features via NCBI Gene), keeping the Entrez ID alongside and labelling unmapped IDs. Large-study artifacts are stored under a per-object size cap: oversized tables are gzipped and oversized figure SVGs omitted with PNG/PDF renditions retained, each degradation labelled in the manifest rather than losing the completed result. Multi-factor designs are handled explicitly: orthogonal GEO factors (e.g. developmental stage in GSE60450, cell line in GSE130437) are auto-modelled as DESeq2 covariates with the design formula and per-sample metadata shown at confirmation, while confounded/collinear/continuous factors are reported as unmodelled with one-line summaries (continuous variables labelled with their range, values expandable) instead of silently ignored or dumped as walls of levels. Execution is free-tier and temporary by design (see [`docs/NGS_EXECUTION_ARCHITECTURE.md`](docs/NGS_EXECUTION_ARCHITECTURE.md)): GEO DESeq2 runs on the existing HF Space queue with per-owner concurrency/daily caps, a queue-depth cap, a 200-sample cap (raised 2026-12-23 after the 126-sample GSE157103 study, which had completed hosted DESeq2 in ~5 min, hit the old 100 cap; cap state is disclosed at prepare stage before group confirmation, never as a post-confirmation dead-end) and a rate-limited public prepare route (HTTP 429 with actionable messages); queued inputs are deleted after completion or cancellation (running jobs cancel via flag + R process-group kill), GEO matrices are not duplicated in result bundles (re-fetchable by accession + SHA-256), and result packages expire after 24 h by default and are then deleted by a sweeper, with the expiry shown in the UI and manifest. FASTQ → counts is implemented as a seven-process Nextflow DSL2 pipeline (validate → fastp QC/trim → Salmon index/quant per sample → tximport gene counts → existing DESeq2 core with length offsets → provenance package) and executed end-to-end on a capped synthetic positive-control demo (all seven processes in trace, planted signal recovered, evidence committed); production user FASTQ remains gated behind a budget-capped compute decision, labelled demo-only in API/UI, with no paid provisioning enabled
- **Sequencing pipeline** — FASTQ QC → trimming → assembly/consensus → variant calling → annotation

### Machine learning (backend)
- **ANN + explainable AI (XAI)** — gated NumPy neural network for user-supplied labelled tabular data at `POST /api/ann-xai/classify`, with leakage-controlled cross-validation, held-out metrics against baselines, permutation importance, and integrated gradients. The first frontend panel ships inside the RNA-seq workflow (disease/condition classifier, above); the API remains available for other labelled data. It refuses too-small/invalid data and is not biologically or clinically validated. See [`docs/ANN_XAI.md`](docs/ANN_XAI.md). ADMET remains RDKit descriptors plus rule/empirical models — it is not an ANN prediction.

### Platform
- **AI interpretation** — Google Gemini (`gemini/gemini-3.5-flash-lite` by default, overridable with the `DEFAULT_MODEL` env var; an explicitly set `PRO_MODEL` is tried as a backup) via direct generativelanguage REST primary with LiteLLM fallback — direct REST is what works with new-format Google API keys, proven live in NutriScan while the LiteLLM route returned unavailable for NGS explain/suggest-groups; honest visible banner / unavailable state when no provider is configured or reachable, citation/numeric validation unchanged
- **Pipeline wizard** — one 8-step run: BLAST → UniProt → MSA → Phylo → Domains → Pathway → AlphaFold → AI, with progressive reveal
- **Jobs & sharing** — persistent job history, token-based share links, PDF/JSON report export
- **Accounts** — guest → Google account upgrade with zero data migration
- **API keys** — `sk_bio_` scoped keys with `X-API-Key` auth
- **Caching & monitoring** — polyglot persistence sized honestly (see [`docs/DATABASE_ARCHITECTURE.md`](docs/DATABASE_ARCHITECTURE.md)): Postgres ACID system of record, JSONB documents, Postgres full-text + pg_trgm fuzzy job search (ILIKE fallback until the migration runs), append-only `job_events`, local TF-IDF method search/recommendations with a pgvector-ready schema, Supabase Storage artifacts, Postgres-backed job queue, and a cache layer that uses Upstash Redis REST / `REDIS_URL` when configured and a bounded, labelled in-process TTL cache otherwise (`cache_provider` in `/health`, `from_cache` flags, `/api/admin/cache-stats`), Sentry
- **Learning** — `/learn` documentation, glossary, inline help popovers, first-run tutorial

## Pipeline architecture

```
User input (sequence / FASTQ / SMILES / PDB ID)
        │
        ▼
Pipeline selector — "What do you have?" → "What do you want to know?"
        │
        ▼
Pipeline engine — task DAG · async workers · Postgres-backed queue · job status polling
        │
        ├── BLAST (EBI)          ├── MSA / Phylo / Domains
        ├── UniProt              ├── Pathway enrichment
        ├── AlphaFold / PDB      ├── Docking / MD / ADMET
        └── Sequencing           └── Function / Interactions
        │
        ▼
Results aggregator — normalises + cross-references every tool output
        │
        ├── Visualisation layer (in-browser, nothing downloads)
        └── AI interpretation (LiteLLM · streaming)
        │
        ▼
Unified result page — one URL · shareable · exportable (PDF/JSON)
```

## Repository layout

```
├── bioai-platform/
│   ├── frontend/          # Next.js + TypeScript + Tailwind (dual-theme token system)
│   └── backend/           # FastAPI · async workers · Supabase · cache layer · OpenMM · RDKit
├── bio-nexus/phase0/      # Student validation / outreach playbooks
├── MASTER_PLAN.md         # Product master plan (v4.0) — status of every phase
├── BioFlow_AI_PRD.md      # Product requirements (v3.0) — feature specs + roadmap
├── implementationplan.md  # Sprint plan with shipped markers
├── design.md              # Design system reference
├── appflow.md             # Application flow / sitemap
├── schema.md              # Database schema
└── techspec.md            # Technical specification
```

## Stack

- **Frontend** — Next.js 16.3.8 (App Router), React 19.2, TypeScript 5.7, Tailwind CSS 3.4, Phosphor icons, Three.js, Framer Motion, GSAP, Lenis, Recharts, IGV.js, Mol*/3Dmol.js viewers
- **Backend** — FastAPI, Uvicorn, async/thread + durable workers, LiteLLM, Biopython ≥1.80, OpenMM ≥8, RDKit 2026.9.1, NumPy, Primer3, OpenBabel, PyMOL, reportlab
- **Data** — Supabase Postgres (ACID + JSONB + FTS/pg_trgm search + event log + queue) and Storage artifacts, Redis-compatible cache layer with in-process TTL fallback, local TF-IDF method vectors (pgvector-ready), external APIs: EMBL-EBI, NCBI, UniProt, RCSB PDB, AlphaFold DB, InterProScan, Reactome, KEGG, PubChem

## Getting started

**Frontend:**
```bash
cd bioai-platform/frontend
npm install
npm run dev          # http://localhost:3000
```

**Backend:**
```bash
cd bioai-platform/backend
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Environment variables are documented in `techspec.md` (§ Environment Variables). The backend serves `/api/pipeline/v2`, `/api/alignment`, `/api/docking`, `/api/md`, `/api/sequencing`, and the rest under `/api/*` — full list in `bioai-platform/backend/app/main.py`.

## Usage

Authenticate with a Supabase session token (`Authorization: Bearer …`) or an
API key (`X-API-Key: sk_bio_…`).

Run a docking job (AutoDock Vina 1.2.7, pocket-detected grid):

```bash
curl -X POST https://samad14-bio-nexus-api.hf.space/api/docking/run \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "pdb_id": "1STP",
        "smiles": "OC(=O)c1cc(ccc1)N2C=C(C)CC2(C)O",
        "exhaustiveness": 32,
        "num_modes": 9,
        "seed": 42
      }'
```

The response carries `poses[].affinity`, `box_center`, `grid_source`, and the
full Vina log. With `seed: 42` runs are reproducible; the grid center comes
from fpocket detection on the receptor unless you pass `grid_center`
explicitly.

Run the full pipeline (BLAST → annotation → structure → AI summary):

```bash
curl -X POST .../api/pipeline/v2/run \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"sequence": "MALWMRLLPLLALLALWGPDPAAAF...", "fast_mode": true}'
```

`steps`, `database`, `program`, and `alignment_mode` are optional overrides;
by default the wizard runs every step. Progress streams over SSE; the
finished job is pollable at `/api/jobs/{id}` and shareable via `/api/share`.
The interactive equivalents live in the frontend under `/analyze/*`.

## Limitations

- Some sequencing paths remain reference- and executor-dependent; RNA-seq results require raw counts and reviewed sample groups, and the bundled teaching fixture is not a substitute for full-study inference.
- ANN+XAI trains per-request on labelled data only (RNA-seq panel or API); there is no pretrained model and no biological/clinical validation. The RNA-seq classifier predicts same-study labels only.
- MD simulation uses OpenMM implicit solvent — fast and useful for teaching,
  not a substitute for explicit-solvent production runs.
- AI interpretation depends on third-party model availability (Google
  Gemini by default); when no provider is configured or every provider
  fails, results still render with a visible
  notice instead of a fabricated summary.
- Docking runs on CPU; exhaustiveness above 64 is capped by the API.
- Guest sessions share a quota pool until upgraded to an account.

## Status

- **December 2026** — live Vercel deployments serve the question-led landing page and 25-method catalog; GEO/RNA-seq DESeq2 workflows and the gated ANN+XAI backend endpoint are in production code. Earlier milestone history is in `MASTER_PLAN.md` and `IMPLEMENTATION_LOG.md`.

## Privacy & compliance

BioNexus is free (no paid plans, subscriptions or payments). Sign-in and guest
entry require an 18-or-over / guardian-consent declaration; see the live
`/privacy` notice and `/terms` page. A DPDP Act self-audit (children's data,
frontend secrets, session replay, subscription cancellation, auto-renewal
notice) is recorded in [`docs/COMPLIANCE_DPDP.md`](docs/COMPLIANCE_DPDP.md) —
an engineering record, not legal advice.

## Website polish

Every public and workspace route carries its own page title and meta
description (per-segment `layout.tsx` metadata), the site ships a favicon
(`src/app/icon.svg`) and a custom 404 page, the landing header has a mobile
menu, and horizontal overflow is clipped at the document level with wide
tables/figures scrolling inside their own containers. Internal links are
checked against the route tree; there is no phone number or public contact
email on the site, so click-to-call/mailto do not apply yet.

A 17-item design-polish pass (2026-12-26) audited the interface against the
live site and implemented the genuinely missing items in the sea-glass
identity: a generated 1200×630 Open Graph/Twitter preview card and
`theme-color`, full screens in `svh` instead of `dvh`/`vh`, slashed-zero
tabular figures in code/mono, one-line buttons, a guaranteed visible focus
ring, a small-text floor (10px→11.5px, 11px→12px), sea-glass-tinted neutral
and shadow tokens, eased gradient fades, active states that no longer shift
layout, and one shared page-gutter token. Overlapping avatars do not exist
in the product and status was already labelled in words; the per-item audit
table is in [`design.md`](design.md#design-polish-pass-26-december-2026).

## Performance

Batched queries (no per-ancestor N+1 in the history graph, summary-only job
lists), composite user+date indexes (migration
`supabase/migrations/20261223183000_performance_indexes.sql`, run once in the
Supabase SQL Editor), public caching only for static catalogs (job data is
`private, no-store`), lazy-loaded 3D viewer/charts/result images, and
optimistic delete/API-key-revoke with rollback. Detail and measured bundle
numbers: [`docs/PERFORMANCE.md`](docs/PERFORMANCE.md).

Database workloads are matched to store types without running extra
clusters for show — relational/ACID, JSONB documents, full-text + fuzzy
search, append-only events, TF-IDF vectors, object-storage artifacts,
Postgres queue, and a Redis-compatible cache with labelled in-process
fallback. Design, rejected alternatives, and the optional migration
(`supabase/migrations/20261227220000_polyglot_persistence.sql`, run once in
the Supabase SQL Editor; search/event features degrade honestly until then):
[`docs/DATABASE_ARCHITECTURE.md`](docs/DATABASE_ARCHITECTURE.md).

## Contributing

PRs welcome. Setup, test commands, and conventions are in
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
