# BioNexus RNA-seq FASTQ workflow

Nextflow DSL2 pipeline: FASTQ → counts → DESeq2, in seven processes.

| # | Process | Tool | Parallelism |
|---|---|---|---|
| 1 | `VALIDATE_INPUTS` | Python | — |
| 2 | `FASTP_QC_TRIM` | fastp | per sample |
| 3 | `SALMON_INDEX` | Salmon | — |
| 4 | `SALMON_QUANT` | Salmon (`--validateMappings`) | per sample |
| 5 | `TXIMPORT_COUNTS` | R tximport | — |
| 6 | `DESEQ2_CORE` | existing BioNexus `deseq2_analysis.R` (Salmon mode) | — |
| 7 | `PACKAGE_PROVENANCE` | Python | — |

## Scientific contract

- DESeq2 receives Salmon **estimated counts** through tximport with
  sample-dependent length offsets (`countsFromAbundance="no"`). TPM is
  written for inspection only and is never rounded into counts; FPKM is
  not produced or accepted as DESeq2 input.
- Per-sample steps (fastp, Salmon) parallelise across samples. DESeq2
  always runs once on the coherent gene-by-sample matrix with the declared
  design — samples are never split into independent DESeq2 analyses.
- Validation fails closed: duplicate samples, missing/unpaired/malformed
  FASTQ, transcriptome/tx2gene mismatch, or fewer than 2 biological
  replicates per compared condition stop the run before compute is spent.
- A run is a Nextflow execution only when `nextflow run` exited 0 and
  `results/pipeline_info/trace.txt` contains all seven processes.
- Research use only; not a clinical diagnosis.

## Run the synthetic demo (free)

```bash
python3 bin/generate_test_data.py /tmp/fastq-demo/inputs
nextflow run main.nf -c nextflow.config \
  --samplesheet /tmp/fastq-demo/inputs/samplesheet.csv \
  --transcriptome /tmp/fastq-demo/inputs/transcriptome.fa \
  --tx2gene /tmp/fastq-demo/inputs/tx2gene.tsv \
  --deseq2_script ../../rnaseq/deseq2_analysis.R \
  --outdir /tmp/fastq-demo/results -work-dir /tmp/fastq-demo/work
```

The demo dataset is a **synthetic positive control** (240 synthetic genes,
6 samples, planted ×4 / ÷4 fold changes, fixed seed, generated in-repo).
It proves execution and signal recovery, not biological accuracy.

## Run real data

Prepare a sample sheet (`sample,condition,fastq_1,fastq_2`), a transcriptome
FASTA and matching `tx2gene.tsv` from the same annotation release, then run
as above with `--reference_level` / `--test_level` / `--covariates` as
needed. In the hosted BioNexus deployment, production user FASTQ is gated
behind a budget-capped compute decision (`BIONEXUS_FASTQ_USER_JOBS`);
the capped synthetic demo is the free path. Caps, cancellation, expiry and
cleanup are enforced by `app/ngs/fastq_runner.py`.

## Container

`Dockerfile` builds the fat tool image (`bionexus/rnaseq-tools:1.0`):
Nextflow + Java 17 + fastp + Salmon 1.10.0 + R/DESeq2/tximport. The
Hugging Face Space has no Docker-in-Docker, so Nextflow uses its local
executor inside the image. STAR is intentionally absent (human alignment
needs ≥32 GB RAM; Salmon quantification is the free-tier route).

## Temporary data

Raw FASTQ is deleted after successful processing or failed/cancelled
cleanup; trimmed FASTQ and the Salmon index are deleted after result
verification; the result package is retained for the recorded download
window (default 24 h) and then swept. Only job ID, checksums, parameters,
versions, state and expiry are retained.
