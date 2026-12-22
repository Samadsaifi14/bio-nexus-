"""FASTQ -> Salmon -> tximport -> DESeq2 Nextflow runner (RNA-seq).

Honest capability contract
--------------------------
The seven-process DSL2 workflow in ``workflows/rnaseq-fastq`` is real and
executes wherever Nextflow + Java + fastp + Salmon + R/DESeq2/tximport are
installed (fat tool image, local executor; the HF Space has no
Docker-in-Docker). A run is labelled a Nextflow execution only when
``nextflow run`` exited 0 and ``pipeline_info/trace.txt`` contains all seven
processes.

Free-tier gating: by default only the capped synthetic demo dataset may run
(``mode="demo_only"``). Arbitrary user FASTQ jobs stay gated behind
``BIONEXUS_FASTQ_USER_JOBS=enabled`` plus the size/sample caps below, which
Samad enables only with a budget-capped compute decision. The API/UI must
say so precisely and never claim production execution that did not happen.

Temporary data: each job lives in its own workspace under NGS_RUN_ROOT.
Raw/trimmed FASTQ and the Salmon index are deleted on success, failure and
cancel; the result package expires after the recorded TTL (default 24 h)
and is swept. Only metadata, checksums, parameters, versions, state and
expiry are retained in the run record.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.config import settings

WORKFLOW_ID = "bionexus-rnaseq-fastq"
WORKFLOW_NAME = "bionexus/rnaseq-fastq"
WORKFLOW_DIR = Path(__file__).resolve().with_name("workflows") / "rnaseq-fastq"
DESEQ2_SCRIPT = Path(__file__).resolve().parents[1] / "rnaseq" / "deseq2_analysis.R"
PROCESSES = ["VALIDATE_INPUTS", "FASTP_QC_TRIM", "SALMON_INDEX", "SALMON_QUANT",
             "TXIMPORT_COUNTS", "DESEQ2_CORE", "PACKAGE_PROVENANCE"]
RUN_ID_PATTERN = re.compile(r"^[0-9a-f-]{36}$")

# Free-tier caps (env-configurable). Demo dataset is ~6 samples x 6k pairs.
MAX_SAMPLES = int(os.getenv("BIONEXUS_FASTQ_MAX_SAMPLES", "12"))
MAX_TOTAL_FASTQ_BYTES = int(os.getenv("BIONEXUS_FASTQ_MAX_TOTAL_BYTES", str(200 * 1024 * 1024)))
MAX_CONCURRENT = int(os.getenv("BIONEXUS_FASTQ_MAX_CONCURRENT", "1"))
RESULT_TTL_HOURS = float(os.getenv("BIONEXUS_FASTQ_RESULT_TTL_HOURS", "24"))
JOB_TIMEOUT_SECONDS = int(os.getenv("BIONEXUS_FASTQ_TIMEOUT_SECONDS", "1800"))
USER_JOBS_ENABLED = os.getenv("BIONEXUS_FASTQ_USER_JOBS", "demo_only") == "enabled"

_lock = threading.Lock()
_processes: dict[str, subprocess.Popen] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _run_root() -> Path:
    return Path(settings.NGS_RUN_ROOT).resolve() / "rnaseq-fastq"


def _run_dir(run_id: str) -> Path:
    return _run_root() / run_id


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _tool_version(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (done.stdout or done.stderr or "").strip().splitlines()
    return text[0].strip() if text else None


def capabilities() -> dict[str, Any]:
    """Report exactly what this deployment can execute, and what is gated."""
    tools = {
        "nextflow": _tool_version(["nextflow", "-version"]) if shutil.which("nextflow") else None,
        "java": _tool_version(["java", "-version"]) if shutil.which("java") else None,
        "fastp": _tool_version(["fastp", "--version"]) if shutil.which("fastp") else None,
        "salmon": _tool_version(["salmon", "--version"]) if shutil.which("salmon") else None,
        "Rscript": _tool_version(["Rscript", "--version"]) if shutil.which("Rscript") else None,
    }
    missing = [name for name, version in tools.items() if not version]
    workflow_present = (WORKFLOW_DIR / "main.nf").is_file() and DESEQ2_SCRIPT.is_file()
    if not workflow_present:
        missing.append("workflow definition")
    available = not missing
    mode = "user_jobs_enabled" if USER_JOBS_ENABLED else "demo_only"
    return {
        "workflow_id": WORKFLOW_ID,
        "workflow": {"name": WORKFLOW_NAME, "processes": PROCESSES,
                     "definition": "app/ngs/workflows/rnaseq-fastq/main.nf"},
        "executor": {"name": "nextflow-local (fat tool image)", "available": available,
                     "missing": missing, "tool_versions": tools},
        "mode": mode,
        "demo": {
            "available": available,
            "dataset": "synthetic positive control (240 synthetic genes, 6 samples, "
                       "planted fold changes; generated in-repo, not biological data)",
            "label": "DEMO — capped synthetic dataset",
        },
        "user_fastq": {
            "available": available and USER_JOBS_ENABLED,
            "gated": not USER_JOBS_ENABLED,
            "reason": None if USER_JOBS_ENABLED else
                      "Production user FASTQ is gated behind a budget-capped compute "
                      "decision (HF Jobs prepaid cap or Modal credit). The capped "
                      "synthetic demo runs free wherever the tools are installed.",
            "caps": {"max_samples": MAX_SAMPLES,
                     "max_total_fastq_bytes": MAX_TOTAL_FASTQ_BYTES,
                     "max_concurrent": MAX_CONCURRENT,
                     "result_ttl_hours": RESULT_TTL_HOURS,
                     "job_timeout_seconds": JOB_TIMEOUT_SECONDS},
        },
        "temporary_data_policy": {
            "raw_fastq": "deleted after successful processing or failed/cancelled cleanup",
            "intermediates": "trimmed FASTQ + Salmon index deleted after result verification",
            "result_package": f"retained {RESULT_TTL_HOURS:g} h download window, then swept",
            "database": "job ID, checksums, parameters, versions, state, expiry only",
        },
        "claim": ("A run is labelled a Nextflow execution only when nextflow run exited 0 "
                  "and trace.txt contains all seven processes. Research use only; "
                  "not a clinical diagnosis."),
    }


def _persist(record: dict[str, Any]) -> None:
    _write_json(_run_dir(record["run_id"]) / "run_meta.json", record)


def _load(run_id: str, user_id: str) -> dict[str, Any]:
    if not RUN_ID_PATTERN.match(run_id or ""):
        raise FileNotFoundError(run_id)
    path = _run_dir(run_id) / "run_meta.json"
    if not path.is_file():
        raise FileNotFoundError(run_id)
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("user_id") != user_id:
        raise FileNotFoundError(run_id)
    return record


def _active_count() -> int:
    with _lock:
        return sum(1 for proc in _processes.values() if proc.poll() is None)


def _cleanup_workspace(run_dir: Path) -> list[str]:
    """Delete raw/trimmed FASTQ, Salmon index and Nextflow work dir."""
    removed = []
    for target in (run_dir / "inputs", run_dir / "work",
                   run_dir / "results" / "salmon_index"):
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
            removed.append(str(target.relative_to(run_dir)))
    return removed


def _trace_processes(trace: Path) -> list[dict[str, Any]]:
    if not trace.is_file():
        return []
    lines = trace.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        row = dict(zip(header, line.split("\t")))
        if str(row.get("task_id", "")).strip().isdigit():
            rows.append({"name": row.get("name"), "status": row.get("status"),
                         "exit": row.get("exit"), "realtime": row.get("realtime")})
    return rows


def _execute(record: dict[str, Any], command: list[str]) -> None:
    run_dir = _run_dir(record["run_id"])
    log_path = run_dir / "nextflow.log"
    record["state"] = "RUNNING"
    record["updated_at"] = _now().isoformat()
    _persist(record)
    try:
        with log_path.open("w", encoding="utf-8") as log:
            proc = subprocess.Popen(command, cwd=str(run_dir), stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            with _lock:
                _processes[record["run_id"]] = proc
            try:
                exit_code = proc.wait(timeout=JOB_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    exit_code = proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    exit_code = proc.wait()
                record["message"] = f"job exceeded {JOB_TIMEOUT_SECONDS}s cap and was stopped"
    except OSError as exc:
        exit_code = -1
        record["message"] = f"failed to launch nextflow: {exc}"
    finally:
        with _lock:
            _processes.pop(record["run_id"], None)

    trace = run_dir / "results" / "pipeline_info" / "trace.txt"
    rows = _trace_processes(trace)
    seen = {str(row["name"]).split(" ")[0] for row in rows}
    record["exit_code"] = exit_code
    record["processes"] = rows
    record["nextflow_executed"] = bool(exit_code == 0 and set(PROCESSES).issubset(seen))
    if record.get("state") == "CANCELLING":
        record["state"] = "CANCELLED"
    elif record["nextflow_executed"]:
        record["state"] = "SUCCEEDED"
    else:
        record["state"] = "FAILED"
        if not record.get("message"):
            record["message"] = ("nextflow did not complete all seven processes; "
                                 "see nextflow.log and trace.txt")
    record["cleanup_removed"] = _cleanup_workspace(run_dir)
    record["updated_at"] = _now().isoformat()
    _persist(record)


def submit_demo(user_id: str) -> dict[str, Any]:
    """Run the capped synthetic demo end-to-end. Free wherever tools exist."""
    cap = capabilities()
    if not cap["executor"]["available"]:
        raise RuntimeError(
            "FASTQ Nextflow executor unavailable on this deployment: missing "
            + ", ".join(cap["executor"]["missing"])
            + ". Build app/ngs/workflows/rnaseq-fastq/Dockerfile (fat tool image) "
              "or install Nextflow/Java/fastp/Salmon/R. No fallback was run.")
    if _active_count() >= MAX_CONCURRENT:
        raise RuntimeError(f"FASTQ job cap reached ({MAX_CONCURRENT} concurrent); try again shortly")

    run_id = str(uuid.uuid4())
    run_dir = _run_dir(run_id)
    inputs = run_dir / "inputs" / "synthetic"
    inputs.mkdir(parents=True, exist_ok=False)
    generator = WORKFLOW_DIR / "bin" / "generate_test_data.py"
    gen = subprocess.run([sys.executable, str(generator), str(inputs)],
                         capture_output=True, text=True, timeout=300, check=False)
    if gen.returncode != 0:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise RuntimeError(f"synthetic demo data generation failed: {gen.stderr[-500:]}")

    command = [
        "nextflow", "run", str(WORKFLOW_DIR / "main.nf"),
        "-c", str(WORKFLOW_DIR / "nextflow.config"),
        "--samplesheet", str(inputs / "samplesheet.csv"),
        "--transcriptome", str(inputs / "transcriptome.fa"),
        "--tx2gene", str(inputs / "tx2gene.tsv"),
        "--deseq2_script", str(DESEQ2_SCRIPT),
        "--outdir", str(run_dir / "results"),
        "-work-dir", str(run_dir / "work"),
        "-ansi-log", "false",
    ]
    submitted = _now()
    record = {
        "run_id": run_id, "user_id": user_id, "state": "SUBMITTED",
        "workflow_id": WORKFLOW_ID, "workflow": WORKFLOW_NAME,
        "mode": "demo", "dataset_label": "SYNTHETIC POSITIVE CONTROL — not biological data",
        "submitted_at": submitted.isoformat(), "updated_at": submitted.isoformat(),
        "expires_at": (submitted + timedelta(hours=RESULT_TTL_HOURS)).isoformat(),
        "exit_code": None, "nextflow_executed": False, "message": None,
        "command_sha256": hashlib.sha256(json.dumps(command).encode()).hexdigest(),
        "caps": {"max_samples": MAX_SAMPLES, "max_total_fastq_bytes": MAX_TOTAL_FASTQ_BYTES},
    }
    _persist(record)
    threading.Thread(target=_execute, args=(record, command), daemon=True).start()
    return record


def get_run(run_id: str, user_id: str) -> dict[str, Any]:
    record = _load(run_id, user_id)
    if record["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
        expires = datetime.fromisoformat(record["expires_at"])
        if _now() > expires:
            record["state"] = "EXPIRED"
    return record


def cancel_run(run_id: str, user_id: str) -> dict[str, Any]:
    record = _load(run_id, user_id)
    with _lock:
        proc = _processes.get(run_id)
    if proc is not None and proc.poll() is None:
        record["state"] = "CANCELLING"
        record["updated_at"] = _now().isoformat()
        _persist(record)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    elif record["state"] in {"SUBMITTED", "RUNNING"}:
        record["state"] = "CANCELLED"
        record["cleanup_removed"] = _cleanup_workspace(_run_dir(run_id))
        record["updated_at"] = _now().isoformat()
        _persist(record)
    return record


def artifact_manifest(run_id: str, user_id: str) -> dict[str, Any]:
    record = get_run(run_id, user_id)
    run_dir = _run_dir(run_id)
    artifacts = []
    results = run_dir / "results"
    if results.is_dir():
        for path in sorted(p for p in results.rglob("*") if p.is_file()):
            digest = hashlib.sha256(path.read_bytes()).hexdigest() \
                if path.stat().st_size <= 50 * 1024 * 1024 else None
            artifacts.append({"path": str(path.relative_to(run_dir)),
                              "bytes": path.stat().st_size, "sha256": digest})
    return {"run_id": run_id, "state": record["state"],
            "nextflow_executed": bool(record.get("nextflow_executed")),
            "expires_at": record.get("expires_at"), "artifacts": artifacts,
            "claim": "Observed artifact inventory only; execution evidence is trace.txt."}


def sweep_expired() -> list[str]:
    """Delete result packages past their recorded expiry. Returns run IDs."""
    removed = []
    root = _run_root()
    if not root.is_dir():
        return removed
    for meta in root.glob("*/run_meta.json"):
        try:
            record = json.loads(meta.read_text(encoding="utf-8"))
            if _now() > datetime.fromisoformat(record["expires_at"]):
                shutil.rmtree(meta.parent, ignore_errors=True)
                removed.append(record["run_id"])
        except (ValueError, KeyError, json.JSONDecodeError):
            continue
    return removed
