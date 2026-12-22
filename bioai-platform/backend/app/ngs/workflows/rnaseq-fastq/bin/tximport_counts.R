#!/usr/bin/env Rscript
# Gene-level estimated counts + TPM from Salmon quantifications via tximport.
# countsFromAbundance="no": estimated counts keep the count model; TPM is
# written for inspection only and must never be rounded into DESeq2 counts.
args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 3) stop("Usage: tximport_counts.R tx2gene.tsv metadata.tsv quant_dir...")
suppressPackageStartupMessages(library(tximport))

tx2gene_path <- args[[1]]
metadata_path <- args[[2]]
quant_dirs <- args[-(1:2)]

meta <- read.delim(metadata_path, stringsAsFactors = FALSE)
samples <- meta$sample
files <- setNames(file.path(quant_dirs, "quant.sf"),
                  sub("_quant$", "", basename(quant_dirs)))
if (!setequal(names(files), samples)) {
  stop("quantification directories do not match metadata samples: ",
       paste(names(files), collapse = ","), " vs ", paste(samples, collapse = ","))
}
files <- files[samples]
if (any(!file.exists(files))) stop("missing quant.sf for: ",
                                    paste(names(files)[!file.exists(files)], collapse = ","))

mapping <- read.delim(tx2gene_path, header = TRUE, colClasses = "character")
colnames(mapping) <- c("transcript_id", "gene_id")
txi <- tximport(files, type = "salmon", tx2gene = mapping, countsFromAbundance = "no")

write_matrix <- function(mat, path) {
  df <- data.frame(gene_id = rownames(mat), mat, check.names = FALSE)
  write.table(df, path, sep = "\t", quote = FALSE, row.names = FALSE)
}
write_matrix(txi$counts, "gene_counts.tsv")
write_matrix(txi$abundance, "gene_tpm.tsv")

manifest <- data.frame(sample = samples,
                       quant_file = file.path(paste0(samples, "_quant"), "quant.sf"))
write.table(manifest, "quant_manifest.tsv", sep = "\t", quote = FALSE, row.names = FALSE)
cat(sprintf("tximport: %d genes x %d samples; total estimated counts %.0f\n",
            nrow(txi$counts), ncol(txi$counts), sum(txi$counts)))
