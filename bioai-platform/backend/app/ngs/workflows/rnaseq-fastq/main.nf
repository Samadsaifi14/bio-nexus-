#!/usr/bin/env nextflow
/*
 * BioNexus RNA-seq FASTQ -> counts -> DESeq2 workflow (DSL2).
 *
 * Seven processes:
 *   1 VALIDATE_INPUTS    sample sheet, FASTQ structure, checksums, design gate
 *   2 FASTP_QC_TRIM      per-sample QC + adapter/quality trimming (parallel)
 *   3 SALMON_INDEX       transcriptome index (Salmon selective-alignment index)
 *   4 SALMON_QUANT       per-sample quantification (parallel)
 *   5 TXIMPORT_COUNTS    gene-level estimated counts / TPM / length offsets
 *   6 DESEQ2_CORE        existing BioNexus DESeq2 core (Salmon/tximport mode)
 *   7 PACKAGE_PROVENANCE manifest, checksums, versions, cleanup inventory
 *
 * Scientific contract: DESeq2 receives Salmon estimated counts through
 * tximport with length offsets (countsFromAbundance="no"). TPM/FPKM are
 * reported for inspection only and are never rounded into counts.
 * A run may be described as a Nextflow execution only when `nextflow run`
 * exited 0 and produced pipeline_info/trace.txt containing all seven
 * processes. Research use only; not a clinical diagnosis.
 */
nextflow.enable.dsl = 2

params.samplesheet     = null   // CSV: sample,condition,fastq_1,fastq_2
params.transcriptome   = null   // transcript FASTA matching tx2gene
params.tx2gene         = null   // TSV with header: transcript_id <tab> gene_id
params.outdir          = 'results'
params.deseq2_script   = null   // path to app/rnaseq/deseq2_analysis.R
params.reference_level = 'control'
params.test_level      = 'treated'
params.covariates      = ''
params.alpha           = 0.05
params.lfc_threshold   = 1
params.min_count       = 10
params.organism        = 'human'
params.threads         = 2

process VALIDATE_INPUTS {
    tag "validate"
    publishDir "${params.outdir}/validation", mode: 'copy'

    input:
    path samplesheet
    path transcriptome
    path tx2gene

    output:
    path 'validated_samplesheet.csv'
    path 'metadata.tsv'
    path 'input_checksums.json'
    path 'versions_validate.txt'

    script:
    """
    validate_inputs.py \\
        --samplesheet ${samplesheet} \\
        --transcriptome ${transcriptome} \\
        --tx2gene ${tx2gene} \\
        --reference-level ${params.reference_level} \\
        --test-level ${params.test_level}
    python3 --version > versions_validate.txt
    """
}

process FASTP_QC_TRIM {
    tag "${sample}"
    publishDir "${params.outdir}/fastp", mode: 'copy', pattern: '*.{html,json}'

    input:
    tuple val(sample), val(condition), path(fastq_1), path(fastq_2)

    output:
    tuple val(sample), val(condition), path("${sample}_trimmed_R1.fastq.gz"), path("${sample}_trimmed_R2.fastq.gz")
    path "${sample}_fastp.html"
    path "${sample}_fastp.json"
    path "versions_fastp_${sample}.txt"

    script:
    """
    fastp \\
        --in1 ${fastq_1} --in2 ${fastq_2} \\
        --out1 ${sample}_trimmed_R1.fastq.gz \\
        --out2 ${sample}_trimmed_R2.fastq.gz \\
        --html ${sample}_fastp.html \\
        --json ${sample}_fastp.json \\
        --thread ${params.threads} \\
        --detect_adapter_for_pe
    fastp --version 2>&1 | head -1 > versions_fastp_${sample}.txt
    """
}

process SALMON_INDEX {
    tag "salmon-index"
    publishDir "${params.outdir}/salmon_index", mode: 'copy', pattern: 'versions_salmon_index.txt'

    input:
    path transcriptome

    output:
    path 'salmon_index'
    path 'versions_salmon_index.txt'

    script:
    """
    salmon index \\
        --transcripts ${transcriptome} \\
        --index salmon_index \\
        --threads ${params.threads}
    salmon --version > versions_salmon_index.txt
    """
}

process SALMON_QUANT {
    tag "${sample}"
    publishDir "${params.outdir}/salmon/${sample}", mode: 'copy'

    input:
    tuple val(sample), val(condition), path(trimmed_1), path(trimmed_2)
    path salmon_index

    output:
    tuple val(sample), val(condition), path("${sample}_quant")
    path "versions_salmon_quant_${sample}.txt"

    script:
    """
    salmon quant \\
        --index ${salmon_index} \\
        --libType A \\
        --mates1 ${trimmed_1} \\
        --mates2 ${trimmed_2} \\
        --threads ${params.threads} \\
        --validateMappings \\
        --output ${sample}_quant
    salmon --version > versions_salmon_quant_${sample}.txt
    """
}

process TXIMPORT_COUNTS {
    tag "tximport"
    publishDir "${params.outdir}/counts", mode: 'copy'

    input:
    path quant_dirs
    path tx2gene
    path metadata

    output:
    path 'gene_counts.tsv'
    path 'gene_tpm.tsv'
    path 'quant_manifest.tsv'
    path 'versions_tximport.txt'

    script:
    """
    tximport_counts.R ${tx2gene} ${metadata} ${quant_dirs}
    Rscript -e 'cat("R", as.character(getRversion()), "tximport", as.character(packageVersion("tximport")), "\\n")' > versions_tximport.txt
    """
}

process DESEQ2_CORE {
    tag "deseq2"
    publishDir "${params.outdir}/deseq2", mode: 'copy'

    input:
    path quant_dirs
    path quant_manifest
    path metadata
    path tx2gene
    path deseq2_script
    path go_enrichment_script

    output:
    path 'deseq2_out'
    path 'versions_deseq2.txt'

    script:
    """
    # quant_manifest.tsv lists quant_file paths relative to this work dir;
    # rewrite them to the staged quant.sf locations before the core reads it.
    python3 - <<'PYEOF'
    import csv, pathlib
    rows = list(csv.DictReader(open('${quant_manifest}'), delimiter='\\t'))
    with open('quant_manifest_local.tsv', 'w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=['sample', 'quant_file'], delimiter='\\t')
        writer.writeheader()
        for row in rows:
            writer.writerow({'sample': row['sample'],
                             'quant_file': str(pathlib.Path(row['quant_file']).resolve())})
    PYEOF
    mkdir -p deseq2_out
    BIONEXUS_EXPRESSION_INPUT=salmon \\
    BIONEXUS_TX2GENE=\$(readlink -f ${tx2gene}) \\
    Rscript ${deseq2_script} \\
        quant_manifest_local.tsv \\
        ${metadata} \\
        deseq2_out \\
        condition \\
        ${params.reference_level} \\
        ${params.test_level} \\
        "${params.covariates}" \\
        ${params.alpha} \\
        ${params.lfc_threshold} \\
        ${params.min_count} \\
        0:40 \\
        ${params.organism}
    Rscript -e 'cat("R", as.character(getRversion()), "DESeq2", as.character(packageVersion("DESeq2")), "\\n")' > versions_deseq2.txt
    """
}

process PACKAGE_PROVENANCE {
    tag "package"
    publishDir "${params.outdir}", mode: 'copy'

    input:
    path input_checksums
    path gene_counts
    path deseq2_out
    path version_files

    output:
    path 'provenance_manifest.json'

    script:
    """
    package_provenance.py \\
        --input-checksums ${input_checksums} \\
        --gene-counts ${gene_counts} \\
        --deseq2-dir ${deseq2_out} \\
        --versions ${version_files} \\
        --reference-level ${params.reference_level} \\
        --test-level ${params.test_level}
    """
}

workflow {
    if (!params.samplesheet)   error "Missing --samplesheet (CSV: sample,condition,fastq_1,fastq_2)"
    if (!params.transcriptome) error "Missing --transcriptome (transcript FASTA)"
    if (!params.tx2gene)       error "Missing --tx2gene (TSV transcript_id/gene_id)"
    if (!params.deseq2_script) error "Missing --deseq2_script (app/rnaseq/deseq2_analysis.R)"

    samplesheet   = file(params.samplesheet, checkIfExists: true)
    transcriptome = file(params.transcriptome, checkIfExists: true)
    tx2gene       = file(params.tx2gene, checkIfExists: true)
    deseq2_script = file(params.deseq2_script, checkIfExists: true)

    VALIDATE_INPUTS(samplesheet, transcriptome, tx2gene)

    reads_ch = VALIDATE_INPUTS.out[0]
        .splitCsv(header: true)
        .map { row -> tuple(row.sample, row.condition, file(row.fastq_1), file(row.fastq_2)) }

    FASTP_QC_TRIM(reads_ch)
    SALMON_INDEX(transcriptome)
    SALMON_QUANT(FASTP_QC_TRIM.out[0], SALMON_INDEX.out[0])

    quant_dirs_ch = SALMON_QUANT.out[0].map { sample, condition, quant -> quant }.collect()
    metadata_ch   = VALIDATE_INPUTS.out[1]

    TXIMPORT_COUNTS(quant_dirs_ch, tx2gene, metadata_ch)
    // deseq2_analysis.R sources go_enrichment.R from its own directory, so
    // stage the sibling script next to it in the process work dir.
    go_enrichment_script = file(deseq2_script.parent / 'go_enrichment.R', checkIfExists: true)
    DESEQ2_CORE(quant_dirs_ch, TXIMPORT_COUNTS.out[2], metadata_ch, tx2gene, deseq2_script, go_enrichment_script)

    version_files_ch = VALIDATE_INPUTS.out[3]
        .mix(FASTP_QC_TRIM.out[3], SALMON_INDEX.out[1], SALMON_QUANT.out[1],
             TXIMPORT_COUNTS.out[3], DESEQ2_CORE.out[1])
        .collect()

    PACKAGE_PROVENANCE(VALIDATE_INPUTS.out[2], TXIMPORT_COUNTS.out[0],
                       DESEQ2_CORE.out[0], version_files_ch)
}
