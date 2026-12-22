suppressPackageStartupMessages({
  library(DESeq2)
  library(ComplexHeatmap)
  library(ggplot2)
  library(jsonlite)
  library(grid)
  library(circlize)
})

args <- commandArgs(trailingOnly = TRUE)
if (!length(args) %in% c(11L, 12L)) {
  stop("Expected 11 arguments: counts metadata outdir condition reference test covariates alpha lfc min_count min_samples:top_heatmap_genes")
}

counts_path <- args[[1]]
metadata_path <- args[[2]]
outdir <- args[[3]]
condition_col <- args[[4]]
reference_level <- args[[5]]
test_level <- args[[6]]
covariates_raw <- args[[7]]
alpha <- as.numeric(args[[8]])
lfc_threshold <- as.numeric(args[[9]])
min_count <- as.integer(args[[10]])
min_samples_top <- strsplit(args[[11]], ":", fixed = TRUE)[[1]]
min_samples <- as.integer(min_samples_top[[1]])
top_heatmap_genes <- as.integer(min_samples_top[[2]])

if (length(min_samples_top) != 2) stop("min_samples:top_heatmap_genes must contain two integers")
if (is.na(alpha) || alpha <= 0 || alpha >= 1) stop("alpha must be between 0 and 1")
if (is.na(lfc_threshold) || lfc_threshold < 0) stop("lfc threshold must be >= 0")
if (is.na(min_count) || min_count < 0) stop("min_count must be >= 0")
if (is.na(min_samples) || min_samples < 0) stop("min_samples must be >= 0 (use 0 for automatic smallest-group filtering)")
if (is.na(top_heatmap_genes) || top_heatmap_genes < 2) stop("top_heatmap_genes must be >= 2")

stage <- Sys.getenv("BIONEXUS_EXPRESSION_STAGE", "full")
input_kind <- Sys.getenv("BIONEXUS_EXPRESSION_INPUT", "raw_counts")
checkpoint <- Sys.getenv("BIONEXUS_EXPRESSION_CHECKPOINT", "")
if (!stage %in% c("full", "qc", "infer")) stop("Invalid expression stage")
dir.create(outdir, recursive = TRUE, showWarnings = FALSE)
packages_used <- c("DESeq2", "ComplexHeatmap", "ggplot2", "jsonlite", "circlize")
if (input_kind == "salmon") packages_used <- c(packages_used, "tximport")
write(toJSON(list(R = as.character(getRversion()), packages = setNames(as.list(vapply(packages_used, function(p) as.character(packageVersion(p)), character(1))), packages_used)), auto_unbox = TRUE, pretty = TRUE), file.path(outdir, "execution_versions.json"))
capture.output(sessionInfo(), file = file.path(outdir, "sessionInfo.txt"))


safe_name <- function(x) grepl("^[A-Za-z][A-Za-z0-9_.]*$", x)
if (!safe_name(condition_col)) stop("condition column has unsupported characters")

covariates <- character(0)
if (nzchar(covariates_raw)) {
  covariates <- trimws(strsplit(covariates_raw, ",", fixed = TRUE)[[1]])
  covariates <- covariates[nzchar(covariates)]
  if (any(!vapply(covariates, safe_name, logical(1)))) stop("covariate name has unsupported characters")
}

progress_path <- Sys.getenv("BIONEXUS_EXPRESSION_PROGRESS", "")
progress <- function(step, status) {
  if (nzchar(progress_path)) cat(toJSON(list(step = as.integer(step), status = status), auto_unbox = TRUE), "\n", file = progress_path, append = TRUE, sep = "")
}
progress(1, "running")
txi <- NULL
if (input_kind == "salmon") {
  suppressPackageStartupMessages(library(tximport))
  manifest <- read.delim(counts_path, check.names = FALSE, stringsAsFactors = FALSE)
  if (!all(c("sample", "quant_file") %in% names(manifest)) || anyNA(manifest) || anyDuplicated(manifest$sample)) stop("Invalid quantification manifest")
  files <- setNames(manifest$quant_file, manifest$sample)
  if (anyDuplicated(normalizePath(files, mustWork = TRUE))) stop("Samples share quantification files")
  mapping <- read.delim(Sys.getenv("BIONEXUS_TX2GENE"), colClasses = "character", check.names = FALSE)
  if (ncol(mapping) != 2 || anyNA(mapping) || any(!nzchar(unlist(mapping))) || anyDuplicated(mapping[[1]])) stop("Invalid transcript-to-gene mapping")
  for (file in files) {
    q <- read.delim(file, check.names = FALSE)
    fields <- c("Length", "EffectiveLength", "TPM", "NumReads")
    if (!all(c("Name", fields) %in% names(q)) || anyDuplicated(q$Name) || any(!q$Name %in% mapping[[1]])) stop("Quantification and transcript mapping do not match")
    if (!all(vapply(q[fields], is.numeric, logical(1))) || any(!is.finite(as.matrix(q[fields]))) || any(q$Length <= 0) || any(q$EffectiveLength <= 0) || any(q$TPM < 0) || any(q$NumReads < 0)) stop("Invalid Salmon quantification values")
  }
  txi <- tximport(files, type = "salmon", tx2gene = mapping, countsFromAbundance = "no")
  counts <- txi$counts
} else {
  raw <- read.delim(counts_path, check.names = FALSE, stringsAsFactors = FALSE)
  if (ncol(raw) < 3 || anyNA(raw[[1]]) || any(!nzchar(as.character(raw[[1]])))) stop("Missing gene identifiers or sample columns")
  if (anyDuplicated(raw[[1]]) > 0) stop("count matrix contains duplicate gene identifiers")
  counts <- as.matrix(raw[, -1, drop = FALSE])
  mode(counts) <- "numeric"
  rownames(counts) <- as.character(raw[[1]])
  if (any(!is.finite(counts))) stop("count matrix contains non-finite values")
  if (any(counts < 0) || any(counts > .Machine$integer.max)) stop("Counts outside R integer range")
  if (any(abs(counts - round(counts)) > 1e-8)) stop("DESeq2 requires raw integer counts; non-integer values were detected")
  storage.mode(counts) <- "integer"
}
if (anyDuplicated(colnames(counts)) > 0) stop("count matrix contains duplicate sample names")

progress(1, "complete")
progress(2, "running")
meta <- read.delim(metadata_path, check.names = FALSE, stringsAsFactors = FALSE)
if (!("sample" %in% names(meta))) stop("metadata must contain a 'sample' column")
if (!(condition_col %in% names(meta))) stop(paste0("metadata is missing condition column '", condition_col, "'"))
if (anyDuplicated(meta$sample) > 0) stop("metadata contains duplicate sample names")
if (!setequal(meta$sample, colnames(counts))) stop("metadata sample IDs do not match count-matrix columns")
meta <- meta[match(colnames(counts), meta$sample), , drop = FALSE]
if (!identical(as.character(meta$sample), colnames(counts))) stop("metadata order could not be aligned to count columns")
rownames(meta) <- meta$sample
meta$sample <- NULL

if (!(reference_level %in% meta[[condition_col]])) stop("reference level is absent from metadata")
if (!(test_level %in% meta[[condition_col]])) stop("test level is absent from metadata")
if (identical(reference_level, test_level)) stop("reference and test levels must differ")
meta[[condition_col]] <- factor(meta[[condition_col]], levels = unique(c(reference_level, test_level, setdiff(unique(meta[[condition_col]]), c(reference_level, test_level)))))

for (term in covariates) {
  if (!(term %in% names(meta))) stop(paste0("metadata is missing covariate '", term, "'"))
  if (is.character(meta[[term]])) meta[[term]] <- factor(meta[[term]])
}

# -------------------------------------------------------------------------
# Experimental-design audit: run BEFORE DESeq2 so invalid designs fail closed
# rather than producing a plausible-looking table from unidentifiable effects.
# -------------------------------------------------------------------------
comparison_levels <- c(reference_level, test_level)
comparison_rows <- meta[[condition_col]] %in% comparison_levels
comparison_counts <- table(droplevels(meta[[condition_col]][comparison_rows]))
if (any(comparison_counts < 2)) {
  stop("each compared condition requires at least two sample rows; biological replication cannot be replaced by sequencing depth or technical repeats")
}

min_samples_requested <- min_samples
if (min_samples == 0) {
  min_samples <- as.integer(min(comparison_counts))
}

design_warnings <- character(0)
if (any(comparison_counts < 6)) {
  design_warnings <- c(
    design_warnings,
    "One or more compared groups has fewer than 6 sample rows. This is a power warning, not a universal invalidity rule; justify biological replication for the organism, variability, effect size and study design."
  )
}

experimental_unit_candidates <- c("experimental_unit", "biological_unit", "subject_id", "subject")
experimental_unit_col <- experimental_unit_candidates[experimental_unit_candidates %in% names(meta)]
experimental_unit_status <- "NOT_DECLARED"
if (length(experimental_unit_col) > 0) {
  experimental_unit_col <- experimental_unit_col[[1]]
  units <- as.character(meta[[experimental_unit_col]])
  if (anyNA(units) || any(!nzchar(trimws(units)))) stop("Missing experimental unit identifiers")
  repeated_units <- unique(units[duplicated(units) & !is.na(units) & nzchar(units)])
  if (length(repeated_units) > 0 && !(experimental_unit_col %in% covariates)) {
    stop(paste0(
      "metadata column '", experimental_unit_col,
      "' contains repeated experimental units but is absent from the model. ",
      "Technical/repeated measurements must not be treated as independent biological replicates; ",
      "declare the unit/block in the design when scientifically appropriate."
    ))
  }
  independent_counts <- vapply(comparison_levels, function(level) length(unique(units[as.character(meta[[condition_col]]) == level])), integer(1))
  if (any(independent_counts < 2)) stop("Each compared condition requires at least two independent experimental units")
  if (length(repeated_units) > 0 && anyDuplicated(data.frame(unit = units, condition = as.character(meta[[condition_col]])))) {
    stop("Repeated observations of the same experimental unit within a condition require technical-replicate aggregation or an appropriate repeated-measures model; a fixed unit effect alone is insufficient")
  }
  if (experimental_unit_col %in% covariates) meta[[experimental_unit_col]] <- factor(units)
  experimental_unit_status <- if (length(repeated_units) > 0) "REPEATED_AND_MODELLED" else "UNIQUE"
}

technical_pattern <- "(^|_)(batch|run|lane|plate|operator|site|processing_day|extraction_batch|kit_lot|flowcell|flow_cell)($|_)"
technical_covariates_detected <- names(meta)[grepl(technical_pattern, tolower(names(meta)), perl = TRUE)]
technical_covariates_in_model <- intersect(technical_covariates_detected, covariates)

is_nested_in_condition <- function(term) {
  technical <- as.character(meta[[term]])
  condition <- as.character(meta[[condition_col]])
  keep_rows <- !is.na(technical) & nzchar(technical) & !is.na(condition) & nzchar(condition)
  if (sum(keep_rows) < 2 || length(unique(technical[keep_rows])) < 2) return(FALSE)
  conditions_per_technical_level <- tapply(condition[keep_rows], technical[keep_rows], function(x) length(unique(x)))
  all(conditions_per_technical_level == 1)
}

confounded_columns <- technical_covariates_detected[vapply(technical_covariates_detected, is_nested_in_condition, logical(1))]
if (length(confounded_columns) > 0) {
  design_warnings <- c(design_warnings, paste0(
    "Recorded technical variable(s) nested within condition: ",
    paste(confounded_columns, collapse = ", "),
    ". A condition-only model does not separate these technical effects from biology. ",
    "Review the study design before inference; including a perfectly confounded term will fail the model-rank check."
  ))
}
not_modelled <- setdiff(technical_covariates_detected, covariates)
if (length(not_modelled) > 0) {
  design_warnings <- c(
    design_warnings,
    paste0(
      "Recorded technical variable(s) not included in the statistical model: ",
      paste(not_modelled, collapse = ", "),
      ". Review PCA and study design before deciding whether adjustment is required."
    )
  )
}

design_terms <- unique(c(covariates, condition_col))
design_formula <- as.formula(paste("~", paste(design_terms, collapse = " + ")))
if (anyNA(meta[, design_terms, drop = FALSE])) stop("Missing values in requested model terms")
design_matrix <- model.matrix(design_formula, data = meta)
design_rank <- qr(design_matrix)$rank
design_columns <- ncol(design_matrix)
if (design_rank < design_columns) {
  stop(paste0(
    "design matrix is not full rank (rank ", design_rank, " of ", design_columns,
    "). The requested condition/covariates are linearly dependent or confounded, so DESeq2 cannot identify the requested effect."
  ))
}

if (nrow(design_matrix) <= design_rank) stop("Design has no residual degrees of freedom")

library_sizes <- colSums(counts)
if (any(library_sizes <= 0)) stop("one or more samples has zero total library size")
library_size_fold_range <- max(library_sizes) / min(library_sizes)
library_size_df <- data.frame(
  sample = names(library_sizes),
  total_counts = as.numeric(library_sizes),
  detected_genes = as.integer(colSums(counts > 0)),
  condition = as.character(meta[names(library_sizes), condition_col]),
  row.names = NULL
)
write.table(library_size_df, file.path(outdir, "library_sizes.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)

replicate_counts <- setNames(as.list(as.integer(comparison_counts)), names(comparison_counts))
design_audit <- list(
  status = "PASS_WITH_WARNINGS",
  comparison = paste0(test_level, " vs ", reference_level),
  replicate_counts = replicate_counts,
  biological_replication_note = "Sample-row counts are reported here; independence must follow the declared experimental unit. Technical repeats are not biological replicates.",
  experimental_unit_column = if (length(experimental_unit_col) > 0) experimental_unit_col else NULL,
  experimental_unit_status = experimental_unit_status,
  covariates = as.list(covariates),
  technical_covariates_detected = as.list(technical_covariates_detected),
  technical_covariates_in_model = as.list(technical_covariates_in_model),
  confounded_columns = as.list(confounded_columns),
  design = paste(deparse(design_formula), collapse = ""),
  design_rank = design_rank,
  design_columns = design_columns,
  design_full_rank = design_rank == design_columns,
  min_samples_requested = min_samples_requested,
  min_samples_effective = min_samples,
  library_size_min = min(library_sizes),
  library_size_max = max(library_sizes),
  library_size_fold_range = library_size_fold_range,
  warnings = as.list(design_warnings)
)
if (length(design_warnings) == 0) design_audit$status <- "PASS"
write(toJSON(design_audit, auto_unbox = TRUE, pretty = TRUE, null = "null", digits = 10), file.path(outdir, "design_audit.json"))

progress(2, "complete")
progress(3, "running")
dds <- if (is.null(txi)) {
  DESeqDataSetFromMatrix(countData = counts, colData = meta, design = design_formula)
} else {
  DESeqDataSetFromTximport(txi, colData = meta, design = design_formula)
}
progress(3, "complete")
progress(4, "running")
genes_input <- nrow(dds)
keep <- rowSums(counts(dds) >= min_count) >= min_samples
dds <- dds[keep, ]
genes_kept <- nrow(dds)
if (genes_kept < 2) stop("pre-filtering retained fewer than two genes")

progress(4, "complete")
progress(5, "running")
dds <- estimateSizeFactors(dds)
normalized <- counts(dds, normalized = TRUE)
size_factors <- sizeFactors(dds)
if (is.null(size_factors)) {
  # tximport uses a gene-by-sample normalization matrix, including length offsets.
  nf <- normalizationFactors(dds)
  write.table(data.frame(gene = rownames(nf), nf, check.names = FALSE), file.path(outdir, "normalization_factors.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)
  size_factors <- setNames(exp(colMeans(log(nf))), colnames(dds))
}

size_factor_library_correlation <- suppressWarnings(cor(
  as.numeric(size_factors),
  as.numeric(library_sizes[names(size_factors)]),
  method = "pearson"
))
if (!is.finite(size_factor_library_correlation)) size_factor_library_correlation <- NA_real_
design_audit$size_factor_library_correlation <- size_factor_library_correlation
write(toJSON(design_audit, auto_unbox = TRUE, pretty = TRUE, null = "null", digits = 10), file.path(outdir, "design_audit.json"))

size_factor_df <- data.frame(sample = names(size_factors), size_factor = as.numeric(size_factors), row.names = NULL)
write.table(size_factor_df, file.path(outdir, "size_factors.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)
write.table(data.frame(gene = rownames(normalized), normalized, check.names = FALSE), file.path(outdir, "normalized_counts.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)

progress(5, "complete")
progress(6, "running")
# vst() is fast for ordinary whole-transcriptome matrices but requires enough rows
# for its trend subsampling. varianceStabilizingTransformation() is the exact
# DESeq2 transform and is robust for small deterministic validation subsets.
vst_method <- if (sum(rowMeans(normalized) > 5) >= 1000) "vst" else "varianceStabilizingTransformation"
vsd <- if (vst_method == "vst") {
  vst(dds, blind = TRUE)
} else {
  varianceStabilizingTransformation(dds, blind = TRUE)
}
pca <- plotPCA(vsd, intgroup = condition_col, returnData = TRUE)
percent_var <- round(100 * attr(pca, "percentVar"), 3)
pca_out <- data.frame(sample = rownames(pca), pca, row.names = NULL, check.names = FALSE)
# Retain the actual model metadata for interactive batch/subject colouring.
for (term in setdiff(names(meta), names(pca_out))) pca_out[[term]] <- meta[rownames(pca), term]
write.table(pca_out, file.path(outdir, "pca_coordinates.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)

sample_dists <- as.matrix(dist(t(assay(vsd))))
write.table(data.frame(sample = rownames(sample_dists), sample_dists, check.names = FALSE), file.path(outdir, "sample_distance_matrix.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)

plot_svg_pdf_png <- function(name, width, height, draw_fun) {
  svg(file.path(outdir, paste0(name, ".svg")), width = width, height = height, onefile = TRUE)
  draw_fun(); dev.off()
  pdf(file.path(outdir, paste0(name, ".pdf")), width = width, height = height, onefile = TRUE)
  draw_fun(); dev.off()
  png(file.path(outdir, paste0(name, ".png")), width = width, height = height, units = "in", res = 300)
  draw_fun(); dev.off()
}

if (stage == "infer") {
  if (!nzchar(checkpoint) || !file.exists(checkpoint)) stop("Reviewed QC checkpoint is missing")
  saved <- readRDS(checkpoint)
  if (!identical(saved$deseq2_version, as.character(packageVersion("DESeq2")))) stop("DESeq2 version changed since QC; submit a new reviewed run")
  dds <- saved$dds; vsd <- saved$vsd
}
if (stage == "qc") {
  if (!nzchar(checkpoint)) stop("QC checkpoint destination is required")
  saveRDS(list(dds = dds, vsd = vsd, deseq2_version = as.character(packageVersion("DESeq2"))), checkpoint)
  qc_pca <- ggplot(pca, aes(x = PC1, y = PC2, label = name)) + geom_point() + geom_text(check_overlap = TRUE) + theme_minimal()
  plot_svg_pdf_png("pca", 8, 6, function() print(qc_pca))
  plot_svg_pdf_png("sample_distance_heatmap", 8, 7, function() draw(Heatmap(sample_dists, name = "VST distance")))
  summary <- list(stage = "qc", genes_input = genes_input, genes_kept = genes_kept, samples = ncol(dds),
    design = paste(deparse(design_formula), collapse = ""), input_kind = input_kind,
    min_count = min_count, min_samples = min_samples,
    pca_percent_variance = list(PC1 = percent_var[[1]], PC2 = percent_var[[2]]),
    vst_method = vst_method,
    design_warnings = as.list(design_warnings), inference_performed = FALSE)
  write(toJSON(summary, auto_unbox = TRUE, pretty = TRUE, null = "null"), file.path(outdir, "analysis_summary.json"))
  quit(save = "no", status = 0)
}

progress(6, "complete")
progress(7, "running")
dds <- DESeq(dds)
res <- results(dds, contrast = c(condition_col, test_level, reference_level), alpha = alpha)
res_df <- as.data.frame(res)
res_df$gene <- rownames(res_df)
res_df <- res_df[, c("gene", setdiff(names(res_df), "gene")), drop = FALSE]
res_df <- res_df[order(res_df$padj, na.last = TRUE), , drop = FALSE]

shrink_status <- "normal"
shrunk_df <- NULL
shrunk <- tryCatch(
  lfcShrink(dds, contrast = c(condition_col, test_level, reference_level), res = res, type = "normal"),
  error = function(e) {
    shrink_status <<- paste0("unavailable: ", conditionMessage(e))
    NULL
  }
)
if (!is.null(shrunk)) {
  shrunk_df <- as.data.frame(shrunk)
  shrunk_df$gene <- rownames(shrunk_df)
  shrink_map <- setNames(shrunk_df$log2FoldChange, shrunk_df$gene)
  res_df$log2FoldChange_shrunk <- unname(shrink_map[res_df$gene])
} else {
  res_df$log2FoldChange_shrunk <- NA_real_
}

sig <- !is.na(res_df$padj) & res_df$padj < alpha & abs(res_df$log2FoldChange) > lfc_threshold
res_df$significant <- sig
res_df$direction <- ifelse(sig & res_df$log2FoldChange > 0, "UP", ifelse(sig & res_df$log2FoldChange < 0, "DOWN", "NS"))

# Gene-symbol annotation: NCBI count matrices key rows by Entrez ID, which
# is unreadable for users. Map to official symbols from the local
# org.*.eg.db annotation when the organism is declared; keep the Entrez
# ID alongside, and label unmapped IDs instead of inventing symbols.
annotate_symbols <- function(ids, organism) {
  entrez <- ifelse(grepl("^[0-9]+$", ids), ids, NA_character_)
  symbol <- rep(NA_character_, length(ids))
  status <- ifelse(is.na(entrez), "not_entrez_id", "unmapped")
  pkg <- if (identical(organism, "human")) "org.Hs.eg.db" else if (identical(organism, "mouse")) "org.Mm.eg.db" else ""
  if (nzchar(pkg) && any(!is.na(entrez)) &&
      all(vapply(c("AnnotationDbi", pkg), requireNamespace, logical(1), quietly = TRUE))) {
    db <- get(pkg, envir = asNamespace(pkg))
    valid <- intersect(unique(entrez[!is.na(entrez)]), AnnotationDbi::keys(db, keytype = "ENTREZID"))
    if (length(valid)) {
      m <- AnnotationDbi::select(db, keys = valid, keytype = "ENTREZID", columns = "SYMBOL")
      groups <- lapply(split(m$SYMBOL, m$ENTREZID), function(x) unique(x[!is.na(x) & nzchar(x)]))
      for (i in which(!is.na(entrez))) {
        values <- groups[[entrez[i]]]
        if (length(values) == 1L) { symbol[i] <- values; status[i] <- paste0("mapped_", pkg) }
        else if (length(values) > 1L) status[i] <- "ambiguous"
      }
    }
  } else if (any(!is.na(entrez))) {
    status[!is.na(entrez)] <- "unmapped_organism_not_declared"
  }
  data.frame(entrez_id = entrez, gene_symbol = symbol, symbol_status = status,
             stringsAsFactors = FALSE)
}
symbol_annotation <- annotate_symbols(as.character(res_df$gene),
                                      if (length(args) >= 12L) args[[12]] else "auto")
res_df$entrez_id <- symbol_annotation$entrez_id
res_df$gene_symbol <- symbol_annotation$gene_symbol
res_df$symbol_status <- symbol_annotation$symbol_status
res_df <- res_df[, c("gene", "gene_symbol", "entrez_id", "symbol_status",
                     setdiff(names(res_df), c("gene", "gene_symbol", "entrez_id", "symbol_status"))), drop = FALSE]
deg_df <- res_df[sig, , drop = FALSE]
write.table(res_df, file.path(outdir, "deseq2_all_results.tsv"), sep = "\t", quote = FALSE, row.names = FALSE, na = "")
write.table(deg_df, file.path(outdir, "deseq2_significant.tsv"), sep = "\t", quote = FALSE, row.names = FALSE, na = "")


progress(7, "complete")
progress(8, "running")
pca$.condition <- pca[[condition_col]]
pca_plot <- ggplot(pca, aes(x = PC1, y = PC2, label = name, shape = .condition)) +
  geom_point(size = 3.2) +
  geom_text(nudge_y = 0.35, check_overlap = TRUE, size = 2.7) +
  labs(title = "RNA-seq PCA on variance-stabilized counts", subtitle = paste0("PC1: ", percent_var[[1]], "% · PC2: ", percent_var[[2]], "%"), shape = condition_col) +
  theme_minimal(base_size = 11) + theme(legend.position = "bottom")
plot_svg_pdf_png("pca", 8, 6, function() print(pca_plot))

sample_ann <- data.frame(condition = as.character(meta[[condition_col]]), row.names = rownames(meta))
condition_levels <- levels(meta[[condition_col]])
condition_palette <- c("#2F6B75", "#B35C44", "#75644C", "#5B6573", "#7B627A", "#486B5A")
if (length(condition_levels) > length(condition_palette)) {
  condition_palette <- grDevices::hcl.colors(length(condition_levels), palette = "Dark 3")
}
condition_colors <- setNames(condition_palette[seq_along(condition_levels)], condition_levels)
condition_colormap <- list(condition = condition_colors)
ha <- HeatmapAnnotation(condition = sample_ann$condition, col = condition_colormap)
ra <- rowAnnotation(condition = sample_ann$condition, col = condition_colormap, show_legend = FALSE)
sd_col <- colorRamp2(c(min(sample_dists), median(sample_dists), max(sample_dists)), c("#F8FAFC", "#94A3B8", "#0F172A"))
plot_svg_pdf_png("sample_distance_heatmap", 8, 7, function() draw(Heatmap(sample_dists, name = "distance", col = sd_col, top_annotation = ha, left_annotation = ra, cluster_rows = TRUE, cluster_columns = TRUE, column_title = "Sample-to-sample distance (VST)", row_names_gp = gpar(fontsize = 7), column_names_gp = gpar(fontsize = 7))))

plot_svg_pdf_png("ma_plot", 8, 6, function() {
  plotMA(res, alpha = alpha, main = paste0(test_level, " vs ", reference_level, " · DESeq2 MA"))
  abline(h = c(-lfc_threshold, lfc_threshold), lty = 3)
})
plot_svg_pdf_png("dispersion_plot", 8, 6, function() {
  plotDispEsts(dds, main = "DESeq2 mean-dispersion fit")
})

volcano_df <- res_df[!is.na(res_df$padj) & !is.na(res_df$pvalue) & is.finite(res_df$log2FoldChange), , drop = FALSE]
volcano_df$minus_log10_padj <- -log10(pmax(volcano_df$padj, .Machine$double.xmin))
write.table(volcano_df, file.path(outdir, "volcano_plot_data.tsv"), sep = "\t", quote = FALSE, row.names = FALSE, na = "")
volcano_df$category <- factor(volcano_df$direction, levels = c("DOWN", "NS", "UP"))
volcano_plot <- ggplot(volcano_df, aes(x = log2FoldChange, y = minus_log10_padj, shape = category)) +
  geom_point(alpha = 0.55, size = 1.5) +
  geom_vline(xintercept = c(-lfc_threshold, lfc_threshold), linetype = 3) +
  geom_hline(yintercept = -log10(alpha), linetype = 3) +
  labs(title = paste0("DESeq2 volcano: ", test_level, " vs ", reference_level), x = "log2 fold change", y = "-log10 adjusted p-value", shape = "Call") +
  theme_minimal(base_size = 11) + theme(legend.position = "bottom")
plot_svg_pdf_png("volcano", 8, 6, function() print(volcano_plot))

progress(8, "complete")
progress(9, "running")
heatmap_written <- FALSE
heatmap_basis <- "none"
heatmap_gene_count <- 0L
vst_matrix <- assay(vsd)
gene_variance <- apply(vst_matrix, 1, var)

if (nrow(deg_df) >= 2) {
  ordered <- deg_df[order(deg_df$padj, -abs(deg_df$log2FoldChange), na.last = TRUE), , drop = FALSE]
  selected_genes <- head(ordered$gene, top_heatmap_genes)
  heatmap_basis <- "significant_DE_genes"
} else {
  variance_order <- names(sort(gene_variance, decreasing = TRUE, na.last = NA))
  selected_genes <- head(variance_order, min(top_heatmap_genes, length(variance_order)))
  heatmap_basis <- "top_variable_genes_QC"
}

invalid_genes <- selected_genes[!is.finite(gene_variance[selected_genes]) | gene_variance[selected_genes] <= 0]
write.table(data.frame(gene = invalid_genes, reason = rep("zero_or_nonfinite_VST_variance", length(invalid_genes))), file.path(outdir, "heatmap_exclusions.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)
selected_genes <- setdiff(selected_genes, invalid_genes)
if (length(selected_genes) >= 2) {
  hm <- vst_matrix[selected_genes, , drop = FALSE]
  hm_z <- t(scale(t(hm)))
  if (any(!is.finite(hm_z))) stop("Unexpected nonfinite heatmap values")
  heatmap_gene_count <- nrow(hm_z)
  write.table(data.frame(gene = rownames(hm_z), hm_z, check.names = FALSE), file.path(outdir, "heatmap_matrix_zscore.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)
  result_index <- match(selected_genes, res_df$gene)
  selection_annotation <- symbol_annotation[match(selected_genes, res_df$gene), , drop = FALSE]
  selection_df <- data.frame(
    gene = selected_genes,
    gene_symbol = selection_annotation$gene_symbol,
    entrez_id = selection_annotation$entrez_id,
    symbol_status = selection_annotation$symbol_status,
    selection_basis = rep(heatmap_basis, length(selected_genes)),
    rank = seq_along(selected_genes),
    vst_variance = as.numeric(gene_variance[selected_genes]),
    padj = res_df$padj[result_index],
    log2FoldChange = res_df$log2FoldChange[result_index],
    row.names = NULL
  )
  write.table(selection_df, file.path(outdir, "heatmap_gene_selection.tsv"), sep = "\t", quote = FALSE, row.names = FALSE, na = "")
  expr_col <- colorRamp2(c(-2, 0, 2), c("#1E3A5F", "#F8FAFC", "#9A3412"))
  heatmap_title <- if (heatmap_basis == "significant_DE_genes") {
    paste0("Top ", nrow(hm_z), " significant DE genes by adjusted p-value")
  } else {
    paste0("Top ", nrow(hm_z), " variable genes (VST QC; not DEG calls)")
  }
  plot_svg_pdf_png("expression_heatmap", 9, max(6, min(12, 4 + nrow(hm_z) * 0.12)), function() draw(Heatmap(hm_z, name = "row z-score", col = expr_col, top_annotation = ha, cluster_rows = TRUE, cluster_columns = TRUE, column_title = heatmap_title, row_names_gp = gpar(fontsize = 7), column_names_gp = gpar(fontsize = 7))))
  heatmap_written <- TRUE
}

progress(9, if (heatmap_written) "complete" else "unavailable")
progress(10, "running")
script_arg <- grep("^--file=", commandArgs(), value = TRUE)[[1]]
source(file.path(dirname(sub("^--file=", "", script_arg)), "go_enrichment.R"))
enrichment <- tryCatch(
  run_go_enrichment(res_df, if (length(args) >= 12L) args[[12]] else "auto", outdir, alpha, plot_svg_pdf_png),
  error = function(e) {
    status <- list(status = "ERROR", organism = if (length(args) >= 12L) args[[12]] else "auto",
      message = paste("GO enrichment failed:", conditionMessage(e)))
    write(toJSON(status, auto_unbox = TRUE, pretty = TRUE), file.path(outdir, "go_enrichment_summary.json"))
    status
  }
)

saveRDS(dds, file.path(outdir, "dds_fitted.rds"))
progress(10, if (enrichment$status == "SUCCEEDED") "complete" else "unavailable")
summary <- list(
  input_kind = input_kind,
  normalization_method = if (is.null(txi)) "median_of_ratios" else "tximport_length_offsets",
  enrichment = enrichment,
  genes_input = genes_input,
  genes_kept = genes_kept,
  genes_removed = genes_input - genes_kept,
  samples = ncol(dds),
  reference_level = reference_level,
  test_level = test_level,
  condition_column = condition_col,
  covariates = as.list(covariates),
  design = paste(deparse(design_formula), collapse = ""),
  min_count = min_count,
  min_samples_requested = min_samples_requested,
  min_samples = min_samples,
  replicate_counts = replicate_counts,
  design_full_rank = design_rank == design_columns,
  design_rank = design_rank,
  design_columns = design_columns,
  design_warnings = as.list(design_warnings),
  experimental_unit_status = experimental_unit_status,
  technical_covariates_detected = as.list(technical_covariates_detected),
  technical_covariates_in_model = as.list(technical_covariates_in_model),
  library_size_min = min(library_sizes),
  library_size_max = max(library_sizes),
  library_size_fold_range = library_size_fold_range,
  size_factor_library_correlation = size_factor_library_correlation,
  alpha = alpha,
  lfc_threshold = lfc_threshold,
  significant = nrow(deg_df),
  up = sum(deg_df$log2FoldChange > 0),
  down = sum(deg_df$log2FoldChange < 0),
  pca_percent_variance = list(PC1 = percent_var[[1]], PC2 = percent_var[[2]]),
  vst_method = vst_method,
  size_factor_min = min(size_factors),
  size_factor_max = max(size_factors),
  lfc_shrinkage = shrink_status,
  expression_heatmap_generated = heatmap_written,
  expression_heatmap_basis = heatmap_basis,
  expression_heatmap_genes = heatmap_gene_count,
  package_versions = list(
    R = R.version.string,
    DESeq2 = as.character(packageVersion("DESeq2")),
    ComplexHeatmap = as.character(packageVersion("ComplexHeatmap")),
    ggplot2 = as.character(packageVersion("ggplot2")),
    circlize = as.character(packageVersion("circlize"))
  )
)
write(toJSON(summary, auto_unbox = TRUE, pretty = TRUE, null = "null", digits = 10), file.path(outdir, "analysis_summary.json"))
