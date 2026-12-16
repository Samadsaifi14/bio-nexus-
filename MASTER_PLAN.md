# Bio Nexus — Master Plan

**Version:** 4.1
**Last Updated:** 16 December 2026 (status note verified against the live site and code; roadmap/pricing sections remain plans, not current offers)

> A bioinformatics pipeline engine that removes the need for expertise to get expert results.
> User arrives with a biological question and raw data. Leaves with a complete, interpreted answer — having touched nothing in between.
>
> Solo founder · Indian M.Sc. bioinformatics grad · Product-first

**Current status (December 2026):** The live site (bio-nexus-ebon.vercel.app) presents a question-led workspace with a 25-method catalog, GEO/RNA-seq DESeq2 workflows, and traceable-evidence result views; a gated ANN+XAI backend endpoint shipped in December 2026 (no frontend UI yet, not biologically validated). See [`IMPLEMENTATION_LOG.md`](./IMPLEMENTATION_LOG.md) for build history. This document covers *why* the product exists and *how* it's architected — it does not track sprint status.

---

## 1. What the Product Actually Is

Not a tool aggregator. Not a BLAST wrapper with AI on top.

The current experience:

```
NCBI → paste sequence → BLAST → confusing output → copy accession →
open UniProt → new tab → scroll entry → open AlphaFold → new tab →
download PDB → open PyMOL → read 3 papers → give up or ask a senior
```

Bio Nexus:

```
Paste sequence → press Run → read one comprehensive page that explains everything
```

This is a **pipeline engine**. Every tool output flows into a results aggregator that normalizes, cross-references, and passes the complete picture to both the visualization layer and the AI interpretation layer simultaneously. The AI doesn't just see BLAST output — it sees what the sequence is, what homologs exist with statistical confidence, what the function annotation says, and what the structure looks like.

**New bioinformatics tools become new modules. The architecture never changes — only the pipeline library grows.**

---

## 2. Target User

**NOT** IIT computational biology faculty (they already have workflows).

The real users:
- **M.Sc. bioinformatics student at JMI or central university** — learning but doesn't know the toolchain
- **PhD student in biochemistry** — suddenly needs to analyze a protein sequence, uncomfortable with CLI
- **MBBS researcher at AIIMS** — found an interesting variant, doesn't know what to do
- **M.Sc. biotechnology final-year project student** — needs results, not tool expertise

These people exist in enormous numbers. They have severe unmet need. You can reach them directly because you **are** one of them.

Pricing reflects this reality:

| Tier | Price | Verification | Users |
|------|-------|--------------|-------|
| Student | ₹0 | `.edu.in` email | Current students |
| Individual | ₹299/mo | — | Early-career researchers |
| Lab | ₹999/mo (3–5 seats) | — | Small research groups |
| Institution | Custom | — | University-wide license |

The free student tier is not a loss — it's the growth strategy. Students graduate, become postdocs, become faculty, become the people who approve institutional licenses.

---

## 3. Competitive Moat

Galaxy Project: free, open-source, 15 years old, hundreds of tools, trusted by reviewers.

You cannot beat Galaxy on **breadth** or **reputation**.

Product directions to evaluate under matched workloads:

1. **Evidence-grounded interpretation** — Galaxy and Seqera also offer AI assistance. Evaluate BioNexus on claim grounding, provenance and usability; no superiority has been established.
2. **Guided access** — Public Galaxy servers already provide hosted analysis. BioNexus offers guided workflows; account and compute requirements must be assessed for the actual deployment.
3. **Plain language output** — designed explicitly for people who aren't bioinformatics experts. This is the real differentiation.

---

## 4. Architecture

```
User input
├── Sequence (FASTA)
├── Gene list
├── FASTQ files
└── Structure (PDB ID)
       │
       ▼
Pipeline selector
  "What do you have?" → "What do you want to know?" → pipeline chosen
       │
       ▼
Pipeline engine
  Task DAG · async workers · Redis queue · Supabase Realtime progress
       │
       ├── BLAST (EBI REST API: nr, swissprot, pdb)
       ├── UniProt (REST lookup, 24h Redis cache)
       ├── AlphaFold DB (3Dmol.js render, in-browser only, no downloads)
       ├── MSA · Phylogenetic tree · Pfam domains
       ├── KEGG/Reactome pathways · Primer3
       ├── Docking (AutoDock Vina) · MD simulation · ADMET
       ├── Function prediction · protein interactions
       └── Sequencing (FASTQ QC → variant calling)
       │
       ▼
Results aggregator        ◄── THE KEY PIECE A TOOL AGGREGATOR WOULD MISS
  Merges all tool outputs into structured JSON
  Normalises formats · resolves cross-references (accession→UniProt→PDB)
  Hands complete picture to AI + visualisation simultaneously
       │
       ├── Visualisation layer
       │     MSA viewer · 3D structure · Phylogenetic tree
       │     All in-browser · nothing downloads
       │
       └── AI interpretation (Groq → Gemini → Ollama fallback, streaming)
             Plain language report · confidence indicators
       │
       ▼
Unified result page
  One URL · shareable · exportable (PDF) · explainable to a first-year M.Sc. student
```

---

## 5. Roadmap Phases

Full build history and what's shipped in each phase lives in `IMPLEMENTATION_LOG.md`. This is the phase *definition* only:

| Phase | Scope | Status |
|---|---|---|
| 1 | Prove the pipeline engine: sequence → BLAST → UniProt → AlphaFold → AI report | ✅ Shipped |
| 2 | Expand the pipeline library: MSA/phylo, domains, pathways, primers, structure, docking, MD, ADMET, function prediction, sequencing MVP | ✅ Shipped |
| 2.5 | Platform hardening: docs, onboarding, monitoring, caching, design system | ✅ Shipped (ongoing) |
| 3 | Handle raw sequencing data at scale: RNA-seq differential expression, larger storage/compute | 🚧 In progress (MVP shipped, depth remaining) |
| 4 | Platform + collaboration: lab workspaces, custom pipeline builder, institution licensing, public API | 🔜 Not started |

---

## 6. Current Priorities

| Principle | Action |
|-----------|--------|
| Real user conversations | Two weeks without a user call → stop building, make calls |
| Student-first | `.edu.in` free tier, ₹299 individual, ₹999 lab |
| Honest AI | Fallback chain shows a visible banner on failure, never fake analysis |
| Outreach | Target M.Sc./PhD/MBBS students directly — "walk me through the last sequence you tried to analyze" |
| Architecture discipline | New tools become new pipeline modules; the aggregator/AI/viz layers never get bolted-on special cases |

### NGS evidence transparency acceptance criteria (September 2026)

- Results name the scientific operation, not a crowded list of possible tools.
- Every stage reports whether its output was directly measured, internally computed, inferred, or produced by a surrogate method.
- A tool/version is reported only when that implementation actually executed; candidate or compatible tools are never shown as executed.
- Synthetic demonstrations are permanently labelled and cannot support biological or accuracy claims.
- Accuracy is reported only after comparison with a recognized truth set in its benchmark regions, with precision, recall and F1 split by variant class.
- GIAB/GA4GH, precisionFDA and SEQC are registered as external comparison sources; an unexecuted comparison displays `NOT_EVALUATED`, never a fabricated score.
- “Same or better” is permitted only when an executed, reproducible benchmark supports the claim for the same sample, reference build, confident regions and metric.

### Production human WGS/WES and clinical-safeguard acceptance criteria (September 2026)

- Production WGS/WES plans use a pinned nf-core/sarek release and emit an argument array, reference/build declaration, caller choice, execution profile and required-artifact manifest.
- WES plans are blocked without a target BED; unsupported references, input types, sample models and container/executor profiles are rejected before launch.
- The web preview pipeline is never relabelled as a production Sarek execution. A production result becomes `EXECUTED` only after its trace, reports, checksums, QC and variant artifacts are imported from the actual run.
- Clinical intent is fail-closed. Missing assay-validation identity, sample identity, contamination, reference/checksum provenance, benchmark evidence, human review or signed release evidence blocks release.
- Passing the software gate is labelled `SOFTWARE_GATE_PASSED`, not “clinically validated”. Laboratory validation, accreditation, jurisdictional compliance and report authorization remain external responsibilities.
- Benchmark parity requires the same sample, reference, callable/confident regions, pipeline revision and variant-class metrics. Synthetic positive controls cannot satisfy the clinical benchmark gate.

### Portable workflow evidence export acceptance criteria (October 2026)

- Owned experiment records expose a downloadable JSON workflow evidence manifest; anonymous and other-tenant requests are rejected.
- The manifest preserves recorded input/output hashes, parameters, engine/version and database/version identities and actual dependency edges; absent values remain null.
- Completed, failed, skipped, running and unrecorded states remain distinguishable. Export never launches a tool or implies an unexecuted step ran.
- Missing identities and unresolved dependencies are reported as reproducibility gaps. A stable SHA-256 covers the canonical manifest payload.
- The export is explicitly a BioNexus evidence format, not an executable Galaxy, CWL, Nextflow or commercial workflow; no compatibility or parity claim is made without a tested adapter.

---

### Restriction map acceptance criteria (October 2026)

- DNA restriction analysis supports selected curated enzymes, both motif orientations, overlapping recognition sites and circular origin-spanning matches.
- Every hit declares 1-based recognition coordinates, strand and top/bottom strand cleavage boundaries. Circular cleavage boundaries are modulo sequence length; linear incomplete cuts are explicitly excluded from the digest.
- Combined complete-digest fragment lengths sum to input length. Circular no-cut DNA stays circular; one cut linearizes it.
- Enzyme definitions identify Biopython and its installed version. Ambiguous DNA is rejected rather than interpreted as a definite site.
- The UI uses backend site/cut/fragment evidence, allows enzyme and topology selection and exports JSON. It claims an in-silico restriction map, not experimental digestion, cloning simulation or SnapGene/Geneious equivalence.

### Protein collection acceptance criteria (October 2026)

- Validate all multi-FASTA records before any queue write: unique bounded identifiers, 1–10 canonical protein records, explicit molecule checks and sequence bounds.
- Authenticate every submission and retain private owner-scoped jobs in the existing durable queue; enforce per-account daily capacity before queueing.
- Return per-record queued or submission-failed evidence; never describe queued jobs as completed. UI prevents repeated clicks while a request is pending.
- A stable submission UUID and deterministic owner/item job IDs reconcile retries without duplicate insertion; collection and input hashes are persisted in job context, and changed-content retries are rejected. Capacity preflight applies only to new items; cross-request quota reservation remains non-atomic.
- Preserve single-run recipe/replay behavior. This is a BioNexus collection feature, without Galaxy format compatibility or reconstruction claims.

### Alignment-column filtering acceptance criteria (October 2026)

- Independent deterministic filtering accepts aligned FASTA with unique IDs, equal widths and explicit canonical DNA/RNA/protein alphabets plus hyphen gaps.
- Default removes only all-gap columns; any-gap and percentage modes explicitly disclose residue deletion. Empty outputs fail.
- Export preserved headers, trimmed FASTA, 1-based kept/dropped position maps, residue deletion counts and input/output SHA-256. No new alignment or competitor parity claim.
- UI keeps original alignment results intact and exports backend evidence only.

## 7. Weekly Rhythm

```
Mon–Thu    Build (one module or hardening item at a time)
Fri        2–3 user calls (students, not faculty)
Sat        Feedback → incorporate → build-in-public post
Sun        Plan next week — no coding
```

---

## 8. The Honest Challenges

1. **Working AI key** — Groq is installed and tested. If API calls fail, the user sees a visible yellow banner, not fake analysis.
2. **Real user conversations** — need a steady cadence of conversations with students who tried to analyze a sequence: "What did you open, what went wrong, how long did it take?"
3. **GPU budgeting** — deep-learning docking (e.g. DiffDock) requires a paid inference API. Student tier won't include it; Lab tier covers the cost if/when added.
4. **Galaxy comparison** — Galaxy gives power users flexibility. Bio Nexus gives non-experts answers. The markets barely overlap.

---

*Bio Nexus Master Plan*
*Pipeline engine · Student-first · India-built*

### 2026-10-18 attached-audit repair scope

Repair the observed PPI count/provenance and cross-tool copy defects, private sequence handoffs, stale ADMET results, heterogeneous descriptor charts, DNS-dependent mocked regressions and redocking pose-coordinate conversion. Make webpack the default verified build and isolate full-suite module execution, including an R-enabled CI runtime. Acceptance criteria are in the audit repair manifest in `FEATURE_VERIFICATION_CHECKLIST.md`. Retain original failures and report every remaining scientific gap; neither page loads nor passing regressions establish all-roadmap completion.
