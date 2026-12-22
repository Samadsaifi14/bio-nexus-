# Execution evidence — synthetic FASTQ demo run

Real `nextflow run` execution of the seven-process DSL2 workflow on the
in-repo synthetic positive-control dataset (240 synthetic genes, 6 samples,
6,000 read pairs/sample, planted x4 / /4 fold changes; not biological data).

- Exit code: 0; wall time ~52 s on the development VM (4 vCPU).
- Trace: all seven processes COMPLETED exit 0 (17 tasks: fastp and Salmon
  quant fan out per sample). See `trace.txt`.
- Tools: Nextflow 24.10.5, Java 17, fastp 1.4.0, Salmon 1.10.0,
  R 4.3.3, DESeq2 1.42.0, tximport 1.30.0.
- Signal recovery: 183 genes tested, 44 significant at padj<0.05 —
  30/30 planted up-regulated recovered, 14/30 planted down-regulated
  (low-count genes), 0 false positives.
- Count matrix: 240 genes x 6 samples via tximport
  (countsFromAbundance="no"); DESeq2 core ran in Salmon mode with length
  offsets, producing the standard figures/tables/report artifacts.
- API demo path (`fastq_runner.submit_demo`) also executed end-to-end:
  SUCCEEDED, nextflow_executed=true, inputs/work/index cleaned up,
  139 result artifacts retained until recorded 24 h expiry.

This proves pipeline execution and planted-signal recovery only. It does
not establish real-sample accuracy, clinical validity, or production
user-FASTQ capacity, which remains gated behind a budget-capped compute
decision.
