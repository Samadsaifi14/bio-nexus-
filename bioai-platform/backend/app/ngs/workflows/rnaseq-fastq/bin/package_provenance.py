#!/usr/bin/env python3
"""Assemble the provenance manifest for a completed FASTQ RNA-seq run.

Records input checksums, tool versions, artifact inventory with SHA-256,
and the temporary-data cleanup contract. Presence of this manifest alone
does not prove execution; the Nextflow trace is the execution evidence.
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROCESSES = ["VALIDATE_INPUTS", "FASTP_QC_TRIM", "SALMON_INDEX", "SALMON_QUANT",
             "TXIMPORT_COUNTS", "DESEQ2_CORE", "PACKAGE_PROVENANCE"]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-checksums", required=True)
    parser.add_argument("--gene-counts", required=True)
    parser.add_argument("--deseq2-dir", required=True)
    parser.add_argument("--versions", nargs="+", required=True)
    parser.add_argument("--reference-level", required=True)
    parser.add_argument("--test-level", required=True)
    args = parser.parse_args()

    versions = {}
    for name in args.versions:
        path = Path(name)
        if path.is_file():
            versions[path.name] = path.read_text().strip()

    artifacts = []
    for root in (Path(args.gene_counts), Path(args.deseq2_dir)):
        paths = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for path in paths:
            artifacts.append({"path": str(path), "bytes": path.stat().st_size,
                              "sha256": sha256(path)})

    manifest = {
        "workflow": "bionexus/rnaseq-fastq",
        "processes": PROCESSES,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "contrast": {"reference": args.reference_level, "test": args.test_level},
        "method": ("fastp QC/trim -> Salmon quantification -> tximport "
                   "(countsFromAbundance=no, length offsets) -> DESeq2 core. "
                   "TPM reported for inspection only; never rounded into counts."),
        "inputs": json.loads(Path(args.input_checksums).read_text()),
        "tool_versions": versions,
        "artifacts": artifacts,
        "temporary_data_policy": {
            "raw_fastq": "deleted after successful processing or failed-job cleanup",
            "intermediates": "trimmed FASTQ and Salmon index deleted after result verification",
            "result_package": "retained for the recorded download window (default 24 h), then swept",
            "database": "accession/job ID, checksums, parameters, versions, state and expiry only; "
                        "raw datasets are never stored permanently by default",
        },
        "claim": ("Execution is proven by pipeline_info/trace.txt showing all seven processes "
                  "with exit 0, not by this manifest. Research use only; not a clinical diagnosis."),
    }
    Path("provenance_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    print(f"provenance manifest: {len(artifacts)} artifacts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
