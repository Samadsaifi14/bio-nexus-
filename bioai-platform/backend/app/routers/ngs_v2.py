"""
Multi-assay NGS platform router.

The v2 route provides two deliberately separate paths:
- an exploratory, sampled/surrogate evidence preview; and
- production launch contracts submitted to configured durable Nextflow compute.

Demonstration data is always labelled. User-supplied server-local FASTQ paths
require authentication and must resolve beneath the configured NGS input root.
"""

from __future__ import annotations

import gzip
import logging
import os
import random
import tempfile
import json
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.ngs.assays import AssayRouter, SMALL_RNA_PATTERN, SMALL_RNA_GUIDANCE
from app.ngs.orchestrator import build_dag, wgs_wes_germline_stages
from app.ngs.production import build_production_plan, evaluate_clinical_evidence
from app.ngs.execution import artifact_manifest, executor_capabilities, get_run, submit_run
from app.ngs import fastq_runner, nextflow_runner
from app.services.auth import get_user_id, require_user_id
from app.ngs.visualization import build_visualization
from app.models.responses import (
    NgsClinicalEvidenceRequest,
    NgsClinicalEvidenceResponse,
    NgsProductionPlanRequest,
    NgsProductionPlanResponse,
    NgsProductionRunResponse,
    NgsProductionSubmitResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ngs/v2", tags=["ngs-v2"])
FASTQ_RECORD_CAP_PER_FILE = 2000
_ALLOWED_FASTQ_SUFFIXES = (".fastq", ".fq", ".fastq.gz", ".fq.gz")

_DETECTOR = AssayRouter()

_STAGE_INTRO = {
    "input_validation": "Verify file existence, gzip integrity, FASTQ structure, R1/R2 pairing and metadata.",
    "raw_read_qc": "Per-base Q20/Q30, GC content, adapter content, duplication and N content.",
    "multiqc": "Cohort anomaly detection vs. robust median/MAD baseline.",
    "preprocessing": "Adaptor trimming and quality filtering; read-retention and post-trim quality.",
    "reference_validation": "Resolve the reference build and refuse GRCh38/GRCh37 mismatch.",
    "alignment": "Preview alignment evidence selected by assay/length; production alignment is a separate workflow requirement.",
    "bam_processing": "Preview BAM-equivalent processing evidence; production requires real indexed BAM/CRAM artifacts.",
    "alignment_qc": "Mapping, pairing, MAPQ, insert-size, duplicate and coverage evidence when evaluated.",
    "coverage": "Genome/target depth summaries when evaluated.",
    "contamination": "Contamination evidence when the required markers are available.",
    "identity": "Genotype concordance and sex/ploidy evidence when available; unresolved identity blocks production release.",
    "variant_calling": "Exploratory candidate calling only; production claims require caller-generated VCF/gVCF artifacts.",
    "variant_normalization": "Normalize exploratory variant representation.",
    "variant_qc": "Tiered depth / allele-balance / homopolymer / genotype-quality evidence when available.",
    "variant_filter": "Evidence filtering of exploratory candidates.",
    "structural_variant": "Exploratory pair-orientation evidence only.",
    "copy_number": "Exploratory read-depth evidence only.",
    "annotation": "Exploratory consequence annotation where evidence is available.",
    "knowledge": "Cross-reference external knowledge where identifiers are available.",
    "prioritization": "Evidence-linked exploratory prioritization; not a clinical classification.",
    "final_gate": "Analysis-readiness gate for the preview, never a clinical release decision.",
}

_DEMO_PROFILES = {
    "wgs-truth-control": {
        "label": "Truth-bearing WGS functional control",
        "assay": "WGS",
        "description": "Compact paired-end synthetic control with one declared heterozygous SNV for observed-versus-expected pipeline testing.",
        "read_pairs": 16,
        "low_quality_fraction": 0.0,
        "duplicate_fraction": 0.0,
        "truth_bearing": True,
    },
    "wgs-clean": {
        "label": "Clean paired-end WGS",
        "assay": "WGS",
        "description": "High-quality 2x150 bp Illumina-like reads intended to exercise the exploratory evidence DAG.",
        "read_pairs": 180,
        "low_quality_fraction": 0.0,
        "duplicate_fraction": 0.03,
    },
    "wgs-mixed-quality": {
        "label": "Mixed-quality WGS",
        "assay": "WGS",
        "description": "Paired-end reads with a low-quality tail and modest duplicate burden to demonstrate WARN states.",
        "read_pairs": 180,
        "low_quality_fraction": 0.22,
        "duplicate_fraction": 0.12,
    },
    "wes-small": {
        "label": "Compact WES demo",
        "assay": "WES",
        "description": "Compact paired-end exome-style demonstration dataset for fast UI testing.",
        "read_pairs": 120,
        "low_quality_fraction": 0.05,
        "duplicate_fraction": 0.08,
    },
}


class AnalyzeRequest(BaseModel):
    file_paths: list[str] = []
    fastq_url: Optional[str] = None
    reference: Optional[str] = None
    assay: Optional[str] = None
    sample_type: Optional[str] = None
    metadata: dict = {}
    synthetic_reference: bool = False
    demo_profile: Optional[str] = None


class DetectRequest(BaseModel):
    file_paths: list[str] = []
    fastq_url: Optional[str] = None
    reference: Optional[str] = None
    assay: Optional[str] = None
    metadata: dict = {}


class NextflowRunRequest(BaseModel):
    fixture: str = "tiny-positive-control"
    min_qual: float = Field(20.0, ge=0, le=1000)
    min_dp: int = Field(10, ge=0, le=10000)
    threads: int = Field(1, ge=1, le=8)
    sample_name: Optional[str] = Field(None, max_length=80)


def _safe_local_fastq(path: str) -> str:
    """Resolve a server-local FASTQ below NGS_INPUT_ROOT or fail closed."""
    if not path.lower().endswith(_ALLOWED_FASTQ_SUFFIXES):
        raise HTTPException(status_code=400, detail="NGS preview accepts FASTQ/FQ inputs only")
    root = Path(settings.NGS_INPUT_ROOT).expanduser().resolve()
    try:
        candidate = Path(path).expanduser().resolve(strict=True)
    except (FileNotFoundError, OSError):
        raise HTTPException(status_code=400, detail="NGS input is unavailable") from None
    try:
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="NGS input is outside the configured import root") from None
    if not candidate.is_file():
        raise HTTPException(status_code=400, detail="NGS input is unavailable")
    return str(candidate)


def _read_fastq(path: str, cap: int = FASTQ_RECORD_CAP_PER_FILE) -> tuple[list[tuple[str, str, str]], bool]:
    reads: list[tuple[str, str, str]] = []
    try:
        opener = gzip.open(path, "rt", encoding="utf-8", errors="replace") if path.endswith(".gz") else open(path, "r", encoding="utf-8", errors="replace")
        with opener as fh:
            while len(reads) < cap:
                name = fh.readline()
                if not name:
                    break
                seq = fh.readline().strip()
                plus = fh.readline().strip()
                qual = fh.readline().strip()
                if not name.startswith("@") or not plus.startswith("+"):
                    continue
                reads.append((name[1:].split()[0], seq, qual))
            truncated = bool(fh.readline())
    except Exception as exc:
        logger.warning("NGS FASTQ preview read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="NGS FASTQ input could not be parsed") from None
    return reads, truncated


def _demo_sequence(rng: random.Random, length: int = 150) -> str:
    return "".join(rng.choice("ACGT") for _ in range(length))


def _write_truth_control_fastqs(profile_name: str, profile: dict) -> tuple[list[str], dict, dict]:
    rng = random.Random(20260902)
    reference = "".join(rng.choice("ACGT") for _ in range(5000))
    position = 1001
    ref = reference[position - 1]
    alt = next(base for base in "ACGT" if base != ref)
    directory = tempfile.mkdtemp(prefix=f"bionexus-{profile_name}-")
    paths = [os.path.join(directory, f"BN_TRUTH_WGS_R{mate}.fastq") for mate in (1, 2)]
    starts = list(range(position - 56, position - 24))
    for mate_index, path in enumerate(paths):
        with open(path, "w", encoding="utf-8") as handle:
            for local_index, start in enumerate(starts[mate_index::2]):
                sequence = reference[start:start + 150]
                carries_alt = local_index % 2 == mate_index % 2
                if carries_alt:
                    offset = position - 1 - start
                    sequence = sequence[:offset] + alt + sequence[offset + 1:]
                qname = f"BNTRUTH:{mate_index + 1}:{local_index:04d}:{'ALT' if carries_alt else 'REF'}"
                handle.write(f"@{qname}/{mate_index + 1}\n{sequence}\n+\n{'I' * len(sequence)}\n")
    truth = [{"chrom": "chrSynthetic", "pos": position, "ref": ref, "alt": alt, "genotype": "0/1"}]
    public = {
        "profile": profile_name, "label": profile["label"], "description": profile["description"],
        "synthetic": True, "read_pairs": profile["read_pairs"], "truth_set": truth,
        "truth_scope": "Synthetic functional control only; not GIAB, GA4GH, clinical, or production validation.",
    }
    runtime = {"reference_seq": reference, "contig": "chrSynthetic", "truth_set": truth}
    return paths, public, runtime


def _write_demo_fastqs(profile_name: str) -> tuple[list[str], dict, dict]:
    if profile_name not in _DEMO_PROFILES:
        raise HTTPException(status_code=400, detail=f"unknown demo_profile: {profile_name}")
    profile = _DEMO_PROFILES[profile_name]
    if profile.get("truth_bearing"):
        return _write_truth_control_fastqs(profile_name, profile)
    rng = random.Random(20260830 + list(_DEMO_PROFILES).index(profile_name))
    directory = tempfile.mkdtemp(prefix=f"bionexus-{profile_name}-")
    r1_path = os.path.join(directory, f"BN_DEMO_{profile['assay']}_R1.fastq")
    r2_path = os.path.join(directory, f"BN_DEMO_{profile['assay']}_R2.fastq")
    unique_pairs: list[tuple[str, str]] = []
    duplicate_fraction = float(profile["duplicate_fraction"])
    low_quality_fraction = float(profile["low_quality_fraction"])
    n_pairs = int(profile["read_pairs"])
    with open(r1_path, "w", encoding="utf-8") as r1, open(r2_path, "w", encoding="utf-8") as r2:
        for i in range(n_pairs):
            duplicate = bool(unique_pairs) and rng.random() < duplicate_fraction
            if duplicate:
                seq1, seq2 = rng.choice(unique_pairs)
            else:
                seq1, seq2 = _demo_sequence(rng), _demo_sequence(rng)
                unique_pairs.append((seq1, seq2))
            low_quality = rng.random() < low_quality_fraction
            if low_quality:
                qual1 = "I" * 100 + "+" * 50
                qual2 = "I" * 95 + "+" * 55
            else:
                qual1 = "I" * len(seq1)
                qual2 = "I" * len(seq2)
            qname = f"BNDEMO:{profile_name}:{i:05d}"
            r1.write(f"@{qname}/1\n{seq1}\n+\n{qual1}\n")
            r2.write(f"@{qname}/2\n{seq2}\n+\n{qual2}\n")
    return [r1_path, r2_path], {
        "profile": profile_name,
        "label": profile["label"],
        "description": profile["description"],
        "synthetic": True,
        "read_pairs": n_pairs,
    }, {}


def _synthetic_truth_benchmark(expected: list[dict], observed: list[dict]) -> dict:
    key = lambda item: (item.get("chrom"), int(item.get("pos", 0)), item.get("ref"), item.get("alt"))
    expected_keys = {key(item) for item in expected}
    observed_keys = {key(item) for item in observed}
    tp = len(expected_keys & observed_keys)
    fp = len(observed_keys - expected_keys)
    fn = len(expected_keys - observed_keys)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {
        "classification": "SYNTHETIC_FUNCTIONAL_CONTROL",
        "status": "PASS" if fp == 0 and fn == 0 else "FAIL",
        "tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall,
        "expected": expected, "observed": observed,
        "claim": "This checks deterministic functional behavior on one synthetic SNV only. It does not establish biological accuracy or parity with Sarek, Galaxy, GIAB, or GA4GH benchmarks.",
    }


def _synthetic_reference(reads: list[tuple[str, str, str]], seed: int = 11, min_len: int = 5000) -> str:
    rng = random.Random(seed)
    seen: list[str] = []
    for _q, seq, _qual in reads:
        s = seq.upper()
        if s and s not in seen and all(c in "ACGT" for c in s):
            seen.append(s)
    if not seen:
        return "".join(rng.choice("ACGT") for _ in range(min_len))
    filler = lambda: "".join(rng.choice("ACGT") for _ in range(25))  # noqa: E731
    body = "".join([filler(), *seen, filler()])
    if len(body) < min_len:
        body += "".join(rng.choice("ACGT") for _ in range(min_len - len(body)))
    return body[:max(min_len, len(body))]


def _detection(payload, files: Optional[list[str]] = None) -> dict:
    chosen_files = files if files is not None else (payload.file_paths or [])
    return _DETECTOR.detect(
        files=chosen_files,
        reference=payload.reference,
        metadata={**(payload.metadata or {}), **({"assay": payload.assay} if payload.assay else {})},
        fastq_url=payload.fastq_url,
    ).to_dict()


@router.get("/stages")
def list_stages():
    contracts = wgs_wes_germline_stages()
    return {"pipeline": "wgs-wes-germline", "stages": [
        {"step": c.step, "operation": c.step.replace("_", " "), "implementation": c.tool,
         "evidence_level": c.evidence_level, "inputs": c.inputs, "outputs": c.outputs,
         "fail_blocks": c.fail_blocks, "expectation": _STAGE_INTRO.get(c.step, "")}
        for c in contracts
    ]}


@router.get("/demos")
def list_demos():
    return {"demos": [{"id": key, **value} for key, value in _DEMO_PROFILES.items()]}


@router.get("/benchmarks/portable")
def portable_benchmark():
    report_path = Path(__file__).resolve().parents[1] / "ngs" / "portable_benchmark_report.json"
    with report_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


@router.post("/production/plan", response_model=NgsProductionPlanResponse)
def production_plan(payload: NgsProductionPlanRequest):
    return build_production_plan(payload)


@router.get("/production/capabilities")
def production_capabilities():
    return executor_capabilities()


@router.get("/nextflow/capabilities")
def nextflow_capabilities():
    """Honest capability report for the in-app Nextflow Docker runner."""
    return nextflow_runner.capabilities()


@router.get("/nextflow/evidence")
def nextflow_evidence():
    """Committed evidence from a real executed Nextflow run.

    Served without authentication so the hosted UI can show the executed run
    even though the hosted backend cannot run Docker itself.
    """
    return nextflow_runner.evidence_report()


@router.get("/nextflow/evidence/files/{name}")
def nextflow_evidence_file(name: str):
    try:
        path, media_type = nextflow_runner.evidence_file(name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="evidence file not found") from exc
    return FileResponse(path, media_type=media_type, filename=name)


@router.post("/nextflow/runs")
def nextflow_submit(payload: NextflowRunRequest, user_id: str = Depends(require_user_id)):
    try:
        run = nextflow_runner.submit_run(
            user_id=user_id,
            fixture=payload.fixture,
            min_qual=payload.min_qual,
            min_dp=payload.min_dp,
            threads=payload.threads,
            sample_name=payload.sample_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Nextflow run submission failed")
        raise HTTPException(status_code=502, detail=f"nextflow submission failed: {type(exc).__name__}") from exc
    return {
        "run_id": run["run_id"],
        "state": run["state"],
        "workflow": run["workflow"],
        "engine": run["engine"],
        "message": "Real Nextflow DSL2 run submitted to the local Docker executor; no exploratory fallback was used.",
    }


@router.get("/nextflow/runs/{run_id}")
def nextflow_run_status(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return nextflow_runner.get_run(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Nextflow run not found") from exc


@router.get("/nextflow/runs/{run_id}/artifacts")
def nextflow_run_artifacts(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return nextflow_runner.artifact_manifest(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Nextflow run not found") from exc


@router.get("/nextflow/runs/{run_id}/artifacts/{artifact_id}")
def nextflow_run_artifact(run_id: str, artifact_id: str, user_id: str = Depends(require_user_id)):
    try:
        path, spec = nextflow_runner.artifact_path(run_id, user_id, artifact_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="artifact not found") from exc
    return FileResponse(path, media_type=spec["media_type"], filename=path.name)


@router.get("/rnaseq-fastq/capabilities")
def rnaseq_fastq_capabilities():
    """Honest FASTQ capability: demo vs gated production user FASTQ."""
    return fastq_runner.capabilities()


@router.post("/rnaseq-fastq/demo")
def rnaseq_fastq_demo(user_id: str = Depends(require_user_id)):
    """Run the capped synthetic FASTQ demo through the real Nextflow pipeline."""
    try:
        run = fastq_runner.submit_demo(user_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "run_id": run["run_id"], "state": run["state"], "workflow": run["workflow"],
        "mode": run["mode"], "dataset_label": run["dataset_label"],
        "expires_at": run["expires_at"],
        "message": "Real Nextflow DSL2 FASTQ demo submitted (fastp -> Salmon -> "
                   "tximport -> DESeq2). Synthetic positive control; no fallback was used.",
    }


@router.get("/rnaseq-fastq/runs/{run_id}")
def rnaseq_fastq_run(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return fastq_runner.get_run(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="FASTQ run not found") from exc


@router.post("/rnaseq-fastq/runs/{run_id}/cancel")
def rnaseq_fastq_cancel(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return fastq_runner.cancel_run(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="FASTQ run not found") from exc


@router.get("/rnaseq-fastq/runs/{run_id}/artifacts")
def rnaseq_fastq_artifacts(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return fastq_runner.artifact_manifest(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="FASTQ run not found") from exc


@router.post("/production/submit", response_model=NgsProductionSubmitResponse)
def production_submit(payload: NgsProductionPlanRequest, user_id: str = Depends(require_user_id)):
    plan = build_production_plan(payload)
    if not plan["ready_to_launch"]:
        raise HTTPException(status_code=422, detail={"message": "production launch contract is blocked", "blockers": plan["blockers"]})
    executor = "awsbatch" if payload.execution_profile == "awsbatch" else "slurm" if payload.execution_profile == "slurm" else "local"
    try:
        run = submit_run(
            executor,
            plan["command_argv"],
            payload.outdir,
            user_id,
            workflow=plan["workflow"]["name"],
            revision=plan["workflow"]["revision"],
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Production Sarek submission failed")
        raise HTTPException(status_code=502, detail=f"executor submission failed: {type(exc).__name__}") from exc
    return {
        "run_id": run["run_id"], "state": "SUBMITTED", "executor": executor,
        "executor_job_id": run["executor_job_id"], "message": "Real nf-core/sarek run submitted; no exploratory fallback was used.",
    }


@router.get("/production/runs/{run_id}", response_model=NgsProductionRunResponse)
def production_run_status(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return get_run(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="production run not found") from exc


@router.get("/production/runs/{run_id}/artifacts")
def production_run_artifacts(run_id: str, user_id: str = Depends(require_user_id)):
    try:
        return artifact_manifest(run_id, user_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="production run not found") from exc
    except Exception as exc:
        logger.exception("Production artifact import failed")
        raise HTTPException(status_code=502, detail=f"artifact import failed: {type(exc).__name__}") from exc


@router.post("/clinical/evaluate", response_model=NgsClinicalEvidenceResponse)
def clinical_evidence(payload: NgsClinicalEvidenceRequest):
    return evaluate_clinical_evidence(payload)


@router.post("/detect")
async def detect(payload: DetectRequest, user_id: Optional[str] = Depends(get_user_id)):
    files = list(payload.file_paths or [])
    if files:
        if not user_id:
            raise HTTPException(status_code=401, detail="Authentication required for server-local NGS inputs")
        files = [_safe_local_fastq(path) for path in files]
    return _detection(payload, files=files)


@router.post("/analyze")
async def analyze(payload: AnalyzeRequest, user_id: Optional[str] = Depends(get_user_id)):
    files = list(payload.file_paths or [])
    demo: Optional[dict] = None
    demo_runtime: dict = {}
    if payload.demo_profile:
        files, demo, demo_runtime = _write_demo_fastqs(payload.demo_profile)
    elif files:
        if not user_id:
            raise HTTPException(status_code=401, detail="Authentication required for server-local NGS inputs")
        files = [_safe_local_fastq(path) for path in files]
    elif payload.fastq_url:
        # URL ingestion was previously accepted by the request model but never
        # actually read by this endpoint. Reject it rather than implying a
        # remote FASTQ was analysed or introducing an SSRF-prone fetch path.
        raise HTTPException(status_code=422, detail="Remote URL ingestion is not supported by the exploratory preview; stage the FASTQ in the configured import root or use a demo")
    else:
        raise HTTPException(status_code=400, detail="provide file_paths or demo_profile")

    reads_all: dict[str, list[tuple[str, str, str]]] = {}
    truncated_inputs: list[str] = []
    for f in files:
        got, truncated = _read_fastq(f)
        reads_all[f] = got
        if truncated:
            truncated_inputs.append(os.path.basename(f))
        if not got:
            raise HTTPException(status_code=400, detail="no FASTQ records were available for analysis")

    detection = _detection(payload, files=files)
    demo_assay = _DEMO_PROFILES[payload.demo_profile]["assay"] if payload.demo_profile else None
    assay = (payload.assay or demo_assay or detection["assay"] or "").upper()
    if SMALL_RNA_PATTERN.search(assay) or detection["assay"] == "Small-RNA-seq":
        raise HTTPException(status_code=422, detail=SMALL_RNA_GUIDANCE)
    if assay in ("RNA-SEQ", "RNASEQ", "RNA"):
        assay = "RNA-SEQ"
    if assay in ("UNKNOWN", ""):
        raise HTTPException(status_code=422, detail="Assay could not be determined; explicitly choose WGS, WES, or RNA-seq")
    if assay in ("AMPLICON", "PANEL", "TARGETED"):
        raise HTTPException(status_code=422, detail="Targeted amplicon analysis is not implemented in the current evidence pipeline")
    if assay not in {"WGS", "WES", "RNA-SEQ"}:
        raise HTTPException(status_code=422, detail="Unsupported assay for the current evidence pipeline")
    if payload.demo_profile:
        detection["sample_type"] = "synthetic-positive-control"

    combined_reads = [read for f in files for read in reads_all.get(f, [])]
    sample: dict = {
        "files": files,
        "reference": payload.reference or "grch38",
        "assay": assay,
        "sample_type": payload.sample_type or detection["sample_type"],
        "metadata": {
            **({"platform": "illumina-simulated"} if payload.demo_profile else {}),
            **(payload.metadata or {}),
            **({"demo_profile": payload.demo_profile} if payload.demo_profile else {}),
        },
        "demonstration_data": bool(payload.demo_profile or (payload.metadata or {}).get("demonstration_data")),
        "synthetic_reference": bool(payload.synthetic_reference or payload.demo_profile),
        "reads": combined_reads,
    }
    use_synthetic_reference = sample["synthetic_reference"]
    if use_synthetic_reference and combined_reads:
        sample["reference_seq"] = demo_runtime.get("reference_seq") or _synthetic_reference(combined_reads)
        sample["contig"] = demo_runtime.get("contig") or "chr1"

    pipe = build_dag(assay)
    report = pipe.run(sample)
    report["validation"]["input_sampling"] = {
        "mode": "SAMPLED_PREVIEW" if truncated_inputs else "COMPLETE_FOR_SUPPLIED_FILES",
        "record_cap_per_file": FASTQ_RECORD_CAP_PER_FILE,
        "truncated_files": truncated_inputs,
        "all_records_processed": not truncated_inputs,
    }
    complete_input = next((item for item in report["validation"]["production_requirements"] if item["id"] == "complete_input"), None)
    if complete_input and not truncated_inputs:
        complete_input["status"] = "DEMO_ONLY" if payload.demo_profile else "OBSERVED_FOR_SUPPLIED_FILES"
        complete_input["evidence"] = (
            "Every record in this compact demonstration was processed; this does not represent full-scale FASTQ ingestion."
            if payload.demo_profile else "Every record in the supplied server-local FASTQ files was processed."
        )
    if demo_runtime.get("truth_set"):
        observed = pipe.state.get("variants", {}).get("call", {}).get("variants", [])
        benchmark = _synthetic_truth_benchmark(demo_runtime["truth_set"], observed)
        demo["functional_benchmark"] = benchmark
        report["validation"]["synthetic_functional_control"] = benchmark
    if truncated_inputs:
        report["warnings"].append(
            f"Only the first {FASTQ_RECORD_CAP_PER_FILE} records per FASTQ were analyzed; "
            "this result is a sampled preview and cannot support whole-run QC or variant conclusions."
        )
    return {
        "detection": detection,
        "requested": {
            "assay": assay,
            "reference": "synthetic-positive-control" if use_synthetic_reference else sample["reference"],
            "reference_template_requested": sample["reference"] if use_synthetic_reference else None,
            "synthetic_reference": use_synthetic_reference,
            "demo_profile": payload.demo_profile,
            "reads_loaded": {os.path.basename(f): len(reads_all[f]) for f in files},
            "reads_analyzed": len(combined_reads),
            "record_cap_per_file": FASTQ_RECORD_CAP_PER_FILE,
            "truncated_files": truncated_inputs,
            "all_records_processed": not truncated_inputs,
        },
        "demo": demo,
        "pipeline": report,
        "visualization": build_visualization(pipe.state),
    }
