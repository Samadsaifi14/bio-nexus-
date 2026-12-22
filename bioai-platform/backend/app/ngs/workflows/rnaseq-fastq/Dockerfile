# Fat tool image for the BioNexus RNA-seq FASTQ workflow.
# The Hugging Face Space cannot run Docker-in-Docker, so Nextflow runs with
# its local executor inside this image, which preinstalls every tool the
# seven DSL2 processes need: fastp, Salmon, R + DESeq2 + tximport, Python.
# STAR is intentionally absent: human STAR alignment needs >=32 GB RAM and
# does not fit the free cpu-basic tier; Salmon quantification is the route.
FROM nextflow/nextflow:24.10.5 AS nextflow

FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV NXF_HOME=/opt/nextflow
ENV NXF_ANSI_LOG=false

ARG SALMON_VERSION=1.10.0

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates coreutils curl python3 unzip \
        openjdk-17-jre-headless \
        r-base-core r-bioc-deseq2 r-bioc-tximport r-bioc-complexheatmap \
        r-cran-ggplot2 r-cran-jsonlite r-cran-circlize \
        r-bioc-go.db r-bioc-org.hs.eg.db \
    && rm -rf /var/lib/apt/lists/*

# fastp (official prebuilt binary; version recorded in run provenance)
RUN curl -fsSL -o /usr/local/bin/fastp "https://opengene.org/fastp/fastp" \
    && chmod +x /usr/local/bin/fastp \
    && fastp --version

# Salmon (official Linux release tarball)
RUN curl -fsSL -o /tmp/salmon.tar.gz \
      "https://github.com/COMBINE-lab/salmon/releases/download/v${SALMON_VERSION}/salmon-${SALMON_VERSION}_linux_x86_64.tar.gz" \
    && tar xzf /tmp/salmon.tar.gz -C /opt \
    && ln -s "/opt/salmon-latest_linux_x86_64/bin/salmon" /usr/local/bin/salmon \
    && rm /tmp/salmon.tar.gz \
    && salmon --version

COPY --from=nextflow /usr/local/bin/nextflow /usr/local/bin/nextflow

RUN mkdir -p "${NXF_HOME}" \
    && chmod 0755 /usr/local/bin/nextflow \
    && nextflow -version \
    && Rscript -e 'suppressPackageStartupMessages({library(DESeq2); library(tximport)}); cat("DESeq2", as.character(packageVersion("DESeq2")), "tximport", as.character(packageVersion("tximport")), "\n")'

WORKDIR /work
CMD ["bash"]
