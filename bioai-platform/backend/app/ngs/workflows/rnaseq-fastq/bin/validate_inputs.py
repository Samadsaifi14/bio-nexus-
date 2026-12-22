#!/usr/bin/env python3
"""Validate RNA-seq FASTQ inputs before any compute is spent.

Fails closed on: duplicate samples, missing/unpaired FASTQ, malformed
FASTQ records, fewer than 2 samples per compared condition, transcriptome
IDs that do not match tx2gene. Writes the validated sample sheet, DESeq2
metadata and SHA-256 checksums for every input file.
"""
import argparse
import csv
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

SAMPLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def open_text(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt")
    return path.open("rt")


def check_fastq(path: Path, mate: str) -> int:
    records = 0
    with open_text(path) as handle:
        while True:
            header = handle.readline()
            if not header:
                break
            seq = handle.readline()
            plus = handle.readline()
            qual = handle.readline()
            if not (seq and plus and qual):
                raise SystemExit(f"{path}: truncated FASTQ record at {records + 1}")
            if not header.startswith("@") or not plus.startswith("+"):
                raise SystemExit(f"{path}: malformed FASTQ record {records + 1}")
            if len(seq.strip()) != len(qual.strip()):
                raise SystemExit(f"{path}: sequence/quality length mismatch at record {records + 1}")
            records += 1
    if records == 0:
        raise SystemExit(f"{path}: no FASTQ records ({mate})")
    return records


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samplesheet", required=True)
    parser.add_argument("--transcriptome", required=True)
    parser.add_argument("--tx2gene", required=True)
    parser.add_argument("--reference-level", required=True)
    parser.add_argument("--test-level", required=True)
    args = parser.parse_args()

    sheet = Path(args.samplesheet)
    rows = list(csv.DictReader(sheet.open(newline="")))
    required = {"sample", "condition", "fastq_1", "fastq_2"}
    if not rows or not required.issubset(rows[0].keys()):
        raise SystemExit(f"samplesheet must have columns {sorted(required)}")

    seen = set()
    counts = {}
    checksums = {}
    validated = []
    for row in rows:
        sample = (row["sample"] or "").strip()
        condition = (row["condition"] or "").strip()
        if not SAMPLE_RE.match(sample):
            raise SystemExit(f"unsupported sample name: {sample!r}")
        if sample in seen:
            raise SystemExit(f"duplicate sample: {sample}")
        seen.add(sample)
        if not condition:
            raise SystemExit(f"{sample}: missing condition")
        counts[condition] = counts.get(condition, 0) + 1
        resolved = {}
        for mate in ("fastq_1", "fastq_2"):
            raw = (row[mate] or "").strip()
            path = Path(raw)
            if not path.is_absolute():
                # Resolve relative to the samplesheet location, then cwd.
                candidate = sheet.parent / raw
                path = candidate if candidate.exists() else Path.cwd() / raw
            if not path.is_file():
                raise SystemExit(f"{sample}: {mate} not found: {raw}")
            records = check_fastq(path, mate)
            resolved[mate] = str(path.resolve())
            checksums[f"{sample}:{mate}"] = {
                "path": raw, "sha256": sha256(path), "bytes": path.stat().st_size,
                "records": records,
            }
        validated.append({"sample": sample, "condition": condition, **resolved})

    for level in (args.reference_level, args.test_level):
        if counts.get(level, 0) < 2:
            raise SystemExit(
                f"condition {level!r} has {counts.get(level, 0)} sample(s); "
                "DESeq2 comparison requires at least 2 biological replicates per condition"
            )

    transcriptome = Path(args.transcriptome)
    tx_ids = []
    with open_text(transcriptome) as handle:
        for line in handle:
            if line.startswith(">"):
                tx_ids.append(line[1:].split()[0])
    if not tx_ids or len(tx_ids) != len(set(tx_ids)):
        raise SystemExit("transcriptome FASTA has no records or duplicate transcript IDs")

    mapping = {}
    for line in Path(args.tx2gene).read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise SystemExit("tx2gene must be two tab-separated columns: transcript_id, gene_id")
        if parts[0] in {"transcript_id", "transcript"} and parts[1] in {"gene_id", "gene"}:
            continue  # header row, as the DESeq2 core expects
        mapping[parts[0]] = parts[1]
    missing = [tx for tx in tx_ids if tx not in mapping]
    if missing:
        raise SystemExit(f"tx2gene is missing {len(missing)} transcriptome IDs, e.g. {missing[:3]}")

    checksums["transcriptome"] = {"path": str(transcriptome), "sha256": sha256(transcriptome),
                                   "bytes": transcriptome.stat().st_size, "transcripts": len(tx_ids)}
    checksums["tx2gene"] = {"path": args.tx2gene, "sha256": sha256(Path(args.tx2gene)),
                             "bytes": Path(args.tx2gene).stat().st_size, "mappings": len(mapping)}
    checksums["samplesheet"] = {"path": str(sheet), "sha256": sha256(sheet),
                                 "bytes": sheet.stat().st_size, "samples": len(validated)}

    with open("validated_samplesheet.csv", "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["sample", "condition", "fastq_1", "fastq_2"])
        writer.writeheader()
        writer.writerows(validated)
    with open("metadata.tsv", "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["sample", "condition"], delimiter="\t")
        writer.writeheader()
        for row in validated:
            writer.writerow({"sample": row["sample"], "condition": row["condition"]})
    Path("input_checksums.json").write_text(json.dumps(
        {"conditions": counts, "files": checksums}, indent=2, sort_keys=True))
    print(f"validated {len(validated)} samples; conditions={counts}; transcripts={len(tx_ids)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
