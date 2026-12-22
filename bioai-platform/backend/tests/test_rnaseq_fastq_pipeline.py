"""FASTQ -> Salmon -> tximport -> DESeq2 pipeline contract tests.

These tests verify the workflow definition, honest capability gating and
input validation without requiring Nextflow/fastp/Salmon/R in CI. The real
end-to-end execution evidence is the committed trace from the synthetic
demo run (see docs/NGS_EXECUTION_ARCHITECTURE.md).
"""
import csv
import gzip
import json
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
WORKFLOW = BACKEND / "app" / "ngs" / "workflows" / "rnaseq-fastq"
sys.path.insert(0, str(BACKEND))

from app.ngs import fastq_runner  # noqa: E402


def test_workflow_has_seven_dsl2_processes():
    main = (WORKFLOW / "main.nf").read_text()
    assert "nextflow.enable.dsl = 2" in main
    for process in fastq_runner.PROCESSES:
        assert f"process {process}" in main, process
    # Scientific contract wording must stay in the definition.
    assert 'countsFromAbundance="no"' in main or "countsFromAbundance" in (
        WORKFLOW / "bin" / "tximport_counts.R").read_text()
    assert "never rounded into counts" in main


def test_capabilities_gate_user_fastq_by_default(monkeypatch):
    monkeypatch.setattr(fastq_runner, "USER_JOBS_ENABLED", False)
    cap = fastq_runner.capabilities()
    assert cap["mode"] == "demo_only"
    assert cap["user_fastq"]["gated"] is True
    assert cap["user_fastq"]["available"] is False
    assert "budget-capped" in cap["user_fastq"]["reason"]
    assert cap["workflow"]["processes"] == fastq_runner.PROCESSES
    assert cap["user_fastq"]["caps"]["max_samples"] >= 6


def test_submit_demo_fails_closed_without_tools(monkeypatch):
    monkeypatch.setattr(fastq_runner.shutil, "which", lambda name: None)
    try:
        fastq_runner.submit_demo("user-1")
    except RuntimeError as exc:
        assert "unavailable" in str(exc)
        assert "No fallback was run" in str(exc)
    else:
        raise AssertionError("submit_demo must fail closed when tools are missing")


def _write_fastq(path: Path, records: int = 4) -> None:
    with gzip.open(path, "wt") as fh:
        for i in range(records):
            fh.write(f"@read{i}\nACGTACGTAC\n+\nIIIIIIIIII\n")


def _dataset(tmp_path: Path, samples: list[tuple[str, str]]) -> Path:
    (tmp_path / "transcriptome.fa").write_text(">TX1\n" + "ACGT" * 50 + "\n>TX2\n" + "TGCA" * 50 + "\n")
    (tmp_path / "tx2gene.tsv").write_text("transcript_id\tgene_id\nTX1\tGENE1\nTX2\tGENE2\n")
    rows = []
    for sample, condition in samples:
        _write_fastq(tmp_path / f"{sample}_R1.fastq.gz")
        _write_fastq(tmp_path / f"{sample}_R2.fastq.gz")
        rows.append({"sample": sample, "condition": condition,
                     "fastq_1": f"{sample}_R1.fastq.gz", "fastq_2": f"{sample}_R2.fastq.gz"})
    sheet = tmp_path / "samplesheet.csv"
    with sheet.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["sample", "condition", "fastq_1", "fastq_2"])
        writer.writeheader()
        writer.writerows(rows)
    return sheet


def _validate(tmp_path: Path, sheet: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(WORKFLOW / "bin" / "validate_inputs.py"),
         "--samplesheet", str(sheet),
         "--transcriptome", str(tmp_path / "transcriptome.fa"),
         "--tx2gene", str(tmp_path / "tx2gene.tsv"),
         "--reference-level", "control", "--test-level", "treated"],
        cwd=tmp_path, capture_output=True, text=True, timeout=120)


def test_validate_inputs_accepts_replicated_design(tmp_path):
    sheet = _dataset(tmp_path, [("C1", "control"), ("C2", "control"),
                                 ("T1", "treated"), ("T2", "treated")])
    result = _validate(tmp_path, sheet)
    assert result.returncode == 0, result.stderr
    checksums = json.loads((tmp_path / "input_checksums.json").read_text())
    assert checksums["conditions"] == {"control": 2, "treated": 2}
    assert all(entry["sha256"] for entry in checksums["files"].values())
    assert (tmp_path / "metadata.tsv").is_file()


def test_validate_inputs_rejects_unreplicated_design(tmp_path):
    sheet = _dataset(tmp_path, [("C1", "control"), ("T1", "treated"), ("T2", "treated")])
    result = _validate(tmp_path, sheet)
    assert result.returncode != 0
    assert "at least 2 biological replicates" in (result.stderr + result.stdout)


def test_trace_parser_requires_numeric_task_rows(tmp_path):
    trace = tmp_path / "trace.txt"
    trace.write_text("task_id\tname\tstatus\texit\trealtime\n"
                     "1\tVALIDATE_INPUTS\tCOMPLETED\t0\t1s\n"
                     "x\tcontinuation\t-\t-\t-\n")
    rows = fastq_runner._trace_processes(trace)
    assert [row["name"] for row in rows] == ["VALIDATE_INPUTS"]
