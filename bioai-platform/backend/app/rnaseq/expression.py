"""Authenticated DESeq2 execution and private artifact storage for RNA-seq count matrices."""
from __future__ import annotations

from functools import lru_cache
import gzip
import hashlib
import csv
import io
import json
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

def get_supabase():
    # Local numerical controls do not need storage or storage credentials.
    from app.services.supabase import get_supabase as connected_client
    return connected_client()

BUCKET = "rnaseq-artifacts"
MAX_COUNTS_BYTES = 60 * 1024 * 1024
MAX_METADATA_BYTES = 5 * 1024 * 1024
R_SCRIPT = Path(__file__).with_name("deseq2_analysis.R")
SAFE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.]*$")
ARTIFACT_CONTENT_TYPES = {
    ".tsv": "text/tab-separated-values; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".gz": "application/gzip",
    ".zip": "application/zip",
}
# Per-object storage cap. The private bucket rejected ~15-22 MB objects
# (413 Payload too large) after a 126-sample DESeq2 run had fully computed,
# losing the whole result. Keep every stored object below this bound:
# compressible tables are gzipped, oversized figure SVGs are omitted with
# their PNG/PDF renditions retained, and every degradation is labelled in
# the manifest instead of failing the run.
DEFAULT_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
_COMPRESSIBLE_SUFFIXES = {".tsv", ".json", ".txt", ".log", ".csv"}
_FIGURE_SUFFIXES = {".svg", ".pdf"}


def max_artifact_bytes() -> int:
    try:
        value = int(os.environ.get("BIONEXUS_ARTIFACT_MAX_BYTES", ""))
    except ValueError:
        return DEFAULT_MAX_ARTIFACT_BYTES
    return value if value >= 1024 * 1024 else DEFAULT_MAX_ARTIFACT_BYTES


def _is_too_large_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "413" in text or "payload too large" in text or "maximum allowed size" in text or "entity too large" in text


def store_artifacts(outdir: Path, prefix: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Upload result artifacts under a per-object size cap.

    A single oversized artifact must never lose a completed analysis:
    compressible tables are stored gzipped, oversized figure renditions
    are omitted while sibling PNG/PDF renditions remain, and anything
    else oversized (e.g. the reproducibility bundle, fitted-model RDS)
    is omitted. Every omission/compression is recorded for the manifest.
    Upload failures other than size still abort, so real storage outages
    are not silently presented as success.
    """
    cap = max_artifact_bytes()
    artifacts: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    compressed: list[dict[str, Any]] = []
    for file_path in sorted(outdir.iterdir()):
        if not file_path.is_file() or file_path.name == "manifest.json":
            continue
        data = file_path.read_bytes()
        name = file_path.name
        if len(data) > cap and file_path.suffix.lower() in _COMPRESSIBLE_SUFFIXES:
            packed = gzip.compress(data, compresslevel=6)
            if len(packed) <= cap:
                entry = _artifact_entry(name + ".gz", packed)
                entry.update({"original_name": name, "original_bytes": len(data),
                              "stored_compressed": "gzip"})
                _upload_bytes(f"{prefix}/{name}.gz", packed, "application/gzip")
                artifacts.append(entry)
                compressed.append({"name": name, "stored_as": name + ".gz",
                                   "original_bytes": len(data), "stored_bytes": len(packed)})
                continue
        if len(data) > cap:
            reason = (f"{len(data)} bytes exceeds the {cap}-byte per-object storage limit; "
                      + ("PNG/PDF renditions of this figure are retained."
                         if file_path.suffix.lower() in _FIGURE_SUFFIXES
                         else "individual result artifacts are retained."))
            omitted.append({"name": name, "bytes": len(data), "reason": reason})
            continue
        try:
            _upload_bytes(f"{prefix}/{name}", data,
                          ARTIFACT_CONTENT_TYPES.get(file_path.suffix.lower(), "application/octet-stream"))
        except Exception as exc:
            if not _is_too_large_error(exc):
                raise
            omitted.append({"name": name, "bytes": len(data),
                            "reason": f"Storage rejected this object as too large ({exc}); "
                                      "the remaining result artifacts are retained."})
            continue
        artifacts.append(_artifact_entry(name, data))
    storage = {"max_artifact_bytes": cap, "omitted_artifacts": omitted,
               "compressed_artifacts": compressed,
               "degraded": bool(omitted or compressed)}
    return artifacts, storage


class RnaSeqExpressionError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExpressionParameters:
    organism: str = "auto"
    condition_column: str = "condition"
    reference_level: str = "healthy"
    test_level: str = "SALS"
    covariates: tuple[str, ...] = ()
    alpha: float = 0.05
    lfc_threshold: float = 1.0
    min_count: int = 10
    min_samples: int = 2
    top_heatmap_genes: int = 40

    def validate(self) -> None:
        if self.organism not in {"auto", "human", "mouse"}:
            raise RnaSeqExpressionError("Supported enrichment organisms: auto, human, mouse.")
        if not SAFE_NAME.fullmatch(self.condition_column):
            raise RnaSeqExpressionError("Condition column must use letters, numbers, underscore or dot and start with a letter.")
        for covariate in self.covariates:
            if not SAFE_NAME.fullmatch(covariate):
                raise RnaSeqExpressionError(f"Unsupported covariate name: {covariate}")
        if self.reference_level == self.test_level:
            raise RnaSeqExpressionError("Reference and test levels must differ.")
        if not 0 < self.alpha < 1:
            raise RnaSeqExpressionError("alpha must be between 0 and 1.")
        if self.lfc_threshold < 0:
            raise RnaSeqExpressionError("lfc_threshold must be non-negative.")
        if self.min_count < 0:
            raise RnaSeqExpressionError("min_count must be non-negative.")
        if self.min_samples < 0:
            raise RnaSeqExpressionError("min_samples must be non-negative; use 0 to select the smallest comparison group automatically.")
        if not 2 <= self.top_heatmap_genes <= 500:
            raise RnaSeqExpressionError("top_heatmap_genes must be between 2 and 500.")


def _safe_user_key(user_id: str) -> str:
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:32]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ensure_bucket() -> None:
    sb = get_supabase()
    try:
        buckets = sb.storage.list_buckets() or []
        names = {getattr(bucket, "name", None) or (bucket.get("name") if isinstance(bucket, dict) else None) for bucket in buckets}
        if BUCKET not in names:
            sb.storage.create_bucket(BUCKET, options={"public": False})
    except Exception as exc:
        raise RnaSeqExpressionError(f"Private RNA-seq artifact storage is unavailable ({type(exc).__name__}).") from exc


def _upload_bytes(path: str, data: bytes, content_type: str) -> None:
    sb = get_supabase()
    sb.storage.from_(BUCKET).upload(path, data, {"content-type": content_type, "upsert": "true"})


def _signed_url(path: str, expires_in: int = 3600) -> str:
    sb = get_supabase()
    response = sb.storage.from_(BUCKET).create_signed_url(path, expires_in)
    if isinstance(response, dict):
        return str(response.get("signedURL") or response.get("signedUrl") or response.get("signed_url") or "")
    return str(getattr(response, "signed_url", "") or getattr(response, "signedURL", ""))


def _artifact_entry(filename: str, data: bytes) -> dict[str, Any]:
    """Return durable artifact metadata only; access URLs are issued on read."""
    return {
        "name": filename,
        "kind": Path(filename).stem,
        "content_type": ARTIFACT_CONTENT_TYPES.get(Path(filename).suffix.lower(), mimetypes.guess_type(filename)[0] or "application/octet-stream"),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def methods_text(provenance: dict, summary: dict, stage: str) -> str:
    """Describe only the numerical operations represented by this run."""
    versions = provenance.get("runtime_versions", {})
    packages = versions.get("packages", {})
    source = provenance.get("source_label", "uploaded count matrix")
    normalization = "Salmon/tximport gene-length offsets" if summary.get("input_kind") == "salmon" else "DESeq2 median-of-ratios size factors"
    text = (
        f"RNA-seq analysis used {source} (input SHA-256: {provenance['counts_sha256']}) "
        f"and sample metadata (SHA-256: {provenance['metadata_sha256']}). "
        f"The analysis used R {versions.get('R', 'not recorded')} and DESeq2 {packages.get('DESeq2', 'not recorded')}. "
        f"The design was {summary.get('design', 'not recorded')}. Genes were retained with at least "
        f"{provenance['min_count']} counts in at least {summary.get('min_samples', provenance['min_samples'])} samples. "
        f"Normalization used {normalization}. PCA and sample distances used the blind variance-stabilizing "
        f"transformation ({summary.get('vst_method', 'DESeq2 VST')}). "
    )
    if stage == "qc":
        return text + "This run stopped at QC; differential-expression testing was not performed.\n"
    text += (
        f"A negative-binomial model and Wald test compared {provenance['test_level']} with "
        f"{provenance['reference_level']} as reference. Calls required Benjamini-Hochberg adjusted p-value "
        f"< {provenance['alpha']} and absolute unshrunk log2 fold change > {provenance['lfc_threshold']}. "
        f"Fold-change shrinkage status was {summary.get('lfc_shrinkage', 'not recorded')}. "
    )
    enrichment = summary.get("enrichment", {})
    text += f"Functional enrichment status: {enrichment.get('status', 'not recorded')}. "
    if enrichment.get("method"):
        text += f"Recorded method: {enrichment['method']}. "
    return text + "These methods describe computation; count origin and biological independence require source evidence.\n"


def write_reproducibility_bundle(outdir: Path, counts_path: Path, metadata_path: Path, provenance: dict, tx2gene_path: Path | None = None) -> None:
    """Keep inputs, exact R code, outputs and a checksum index together."""
    target = outdir / "reproducibility_bundle.zip"
    entries = {p.name: p for p in outdir.iterdir() if p.is_file() and p != target}
    entries.update({"inputs/metadata.tsv": metadata_path,
                    "code/deseq2_analysis.R": R_SCRIPT, "code/go_enrichment.R": R_SCRIPT.with_name("go_enrichment.R")})
    # GEO deposited counts are re-fetchable by accession + pinned SHA-256, so
    # the temporary result package does not keep a second copy of the matrix.
    # User uploads are not re-fetchable and stay in the (expiring) bundle.
    source_meta = provenance.get("source_metadata") or {}
    refetchable = bool(source_meta.get("accession") and source_meta.get("source_sha256"))
    recovery_note = None
    if refetchable:
        recovery_note = (
            f"Count matrix not duplicated in this temporary package.\n"
            f"Re-fetch GEO series {source_meta['accession']} supplement "
            f"{source_meta.get('filename') or '(see manifest source)'} and verify "
            f"SHA-256 {source_meta['source_sha256']} before re-running.\n")
    else:
        entries["inputs/counts.tsv"] = counts_path
    portable_manifest = None
    if provenance.get("input_kind") == "salmon":
        if not tx2gene_path:
            raise RnaSeqExpressionError("Salmon bundle requires its transcript-to-gene mapping")
        entries["inputs/tx2gene.tsv"] = tx2gene_path
        portable_manifest = io.StringIO()
        writer = csv.writer(portable_manifest, delimiter="\t", lineterminator="\n")
        writer.writerow(["sample", "quant_file"])
        with counts_path.open() as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                name = "inputs/quant/" + hashlib.sha256(row["sample"].encode()).hexdigest() + "/quant.sf"
                entries[name] = Path(row["quant_file"])
                writer.writerow([row["sample"], name])
    index = {"run_id": provenance["run_id"], "files": {name: {"sha256": sha256_file(path), "bytes": path.stat().st_size} for name, path in entries.items()}}
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(entries.items()):
            archive.write(path, name)
        archive.writestr("artifact_index.json", json.dumps(index, indent=2))
        if recovery_note:
            archive.writestr("inputs/RECOVERY.txt", recovery_note)
        if portable_manifest is not None:
            archive.writestr("portable_quant_manifest.tsv", portable_manifest.getvalue())
            archive.writestr("SALMON_README.txt", "inputs/counts.tsv preserves the original manifest bytes. portable_quant_manifest.tsv points to the bundled quant.sf files relative to the ZIP extraction directory. inputs/tx2gene.tsv preserves the annotation mapping.\n")


def _hydrate_manifest(manifest: dict[str, Any], prefix: str) -> dict[str, Any]:
    """Attach short-lived owner access URLs without mutating stored provenance."""
    hydrated = json.loads(json.dumps(manifest))
    for artifact in hydrated.get("artifacts", []):
        source_run = artifact.get("source_run_id")
        source_prefix = prefix
        if source_run:
            if not re.fullmatch(r"[0-9a-fA-F-]{36}", source_run):
                raise RnaSeqExpressionError("Invalid artifact source run.")
            source_prefix = f"{prefix.rsplit('/', 1)[0]}/{source_run}"
        artifact["url"] = _signed_url(f"{source_prefix}/{artifact['name']}")
    hydrated["manifest_url"] = _signed_url(f"{prefix}/manifest.json")
    return hydrated


@lru_cache(maxsize=8)
def _package_readiness(rscript: str, salmon: bool) -> list[str]:
    packages = ["DESeq2", "ComplexHeatmap", "ggplot2", "jsonlite", "circlize"] + (["tximport"] if salmon else [])
    code = 'p <- c(' + ','.join(json.dumps(p) for p in packages) + '); cat(p[!vapply(p, requireNamespace, logical(1), quietly=TRUE)], sep="\\n")'
    try:
        completed = subprocess.run([rscript, "-e", code], capture_output=True, text=True, timeout=30)
        if completed.returncode:
            return ["R package preflight failed"]
        return [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.TimeoutExpired):
        return ["R package preflight unavailable"]


def expression_readiness(salmon: bool = False) -> dict:
    rscript = shutil.which(os.environ.get("BIONEXUS_RSCRIPT", "Rscript"))
    missing = list(_package_readiness(rscript, salmon)) if rscript else ["Rscript"]
    from app.config import settings
    if not settings.SUPABASE_URL or not settings.SUPABASE_SERVICE_ROLE_KEY:
        missing = [*missing, "private artifact storage configuration"]
    return {"available": not missing, "rscript_available": bool(rscript), "missing": missing,
            "engine": "DESeq2", "quantifier_import": "Salmon/tximport" if salmon else None}


def validate_artifacts(outdir: Path, summary: dict, stage: str) -> None:
    required = {"analysis_summary.json", "pca.svg", "pca_coordinates.tsv", "sample_distance_heatmap.svg",
                "sample_distance_matrix.tsv", "design_audit.json", "normalized_counts.tsv", "size_factors.tsv",
                "execution_versions.json", "sessionInfo.txt"}
    if summary.get("input_kind") == "salmon":
        required.add("normalization_factors.tsv")
    if stage != "qc":
        required |= {"ma_plot.svg", "volcano.svg", "volcano_plot_data.tsv", "deseq2_all_results.tsv",
                     "deseq2_significant.tsv", "dispersion_plot.svg", "dds_fitted.rds"}
        if summary.get("expression_heatmap_generated"):
            required |= {"expression_heatmap.svg", "heatmap_matrix_zscore.tsv", "heatmap_gene_selection.tsv"}
    missing = sorted(name for name in required if not (outdir / name).is_file() or (outdir / name).stat().st_size == 0)
    if missing:
        raise RnaSeqExpressionError("Required output artifacts missing: " + ", ".join(missing))


def _kill_process_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            process.kill()


def _run_r(counts_path: Path, metadata_path: Path, outdir: Path, params: ExpressionParameters, timeout_seconds: int = 600, *, stage: str = "full", checkpoint_path: Path | None = None, input_kind: str = "raw_counts", tx2gene_path: Path | None = None, progress_path: Path | None = None, cancel_event: threading.Event | None = None) -> dict[str, Any]:
    rscript = shutil.which(os.environ.get("BIONEXUS_RSCRIPT", "Rscript"))
    if not rscript:
        raise RnaSeqExpressionError("Rscript is not installed in the backend runtime; DESeq2 execution is unavailable.")
    if not R_SCRIPT.exists():
        raise RnaSeqExpressionError("Bundled DESeq2 execution script is missing.")

    argv = [
        rscript,
        str(R_SCRIPT),
        str(counts_path),
        str(metadata_path),
        str(outdir),
        params.condition_column,
        params.reference_level,
        params.test_level,
        ",".join(params.covariates),
        str(params.alpha),
        str(params.lfc_threshold),
        str(params.min_count),
        f"{params.min_samples}:{params.top_heatmap_genes}",
        params.organism,
    ]
    try:
        environment = dict(os.environ, BIONEXUS_EXPRESSION_STAGE=stage, BIONEXUS_EXPRESSION_INPUT=input_kind,
                           BIONEXUS_EXPRESSION_CHECKPOINT=str(checkpoint_path or ""), BIONEXUS_TX2GENE=str(tx2gene_path or ""),
                           BIONEXUS_EXPRESSION_PROGRESS=str(progress_path or ""))
        process = subprocess.Popen(argv, env=environment, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True)
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                stdout, stderr = process.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                if cancel_event is not None and cancel_event.is_set():
                    _kill_process_group(process)
                    process.communicate()
                    from app.rnaseq.lifecycle import CancelledError
                    raise CancelledError("Analysis cancelled by its owner; the R process was stopped.")
                if time.monotonic() >= deadline:
                    _kill_process_group(process)
                    process.communicate()
                    raise RnaSeqExpressionError(f"DESeq2 execution exceeded {timeout_seconds} seconds.")
        completed = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    except (RnaSeqExpressionError, OSError) as exc:
        if isinstance(exc, RnaSeqExpressionError):
            raise
        raise RnaSeqExpressionError(f"DESeq2 execution could not start: {exc}") from exc
    (outdir / "R_stdout.log").write_text(completed.stdout or "", encoding="utf-8")
    (outdir / "R_stderr.log").write_text(completed.stderr or "", encoding="utf-8")
    if completed.returncode != 0:
        lines = (completed.stderr or completed.stdout or "DESeq2 failed").strip().splitlines()
        errors = [i for i, line in enumerate(lines) if line.startswith("Error")]
        detail = " ".join(lines[errors[-1]:errors[-1] + 3]) if errors else " ".join(lines[-3:])
        raise RnaSeqExpressionError(f"DESeq2 execution failed: {detail[:500]}")

    summary_path = outdir / "analysis_summary.json"
    if not summary_path.exists():
        raise RnaSeqExpressionError("DESeq2 completed without emitting analysis_summary.json.")
    try:
        return json.loads(summary_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RnaSeqExpressionError("DESeq2 summary artifact is invalid JSON.") from exc


def execute_expression_analysis(
    *,
    user_id: str,
    counts_path: Path,
    metadata_path: Path,
    params: ExpressionParameters,
    source_label: str,
    source_metadata: dict[str, Any] | None = None,
    stage: str = "full",
    checkpoint_path: Path | None = None,
    input_kind: str = "raw_counts",
    tx2gene_path: Path | None = None,
    progress_path: Path | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    params.validate()
    if counts_path.stat().st_size > MAX_COUNTS_BYTES:
        raise RnaSeqExpressionError("Count matrix exceeds the 60 MB analysis limit.")
    if metadata_path.stat().st_size > MAX_METADATA_BYTES:
        raise RnaSeqExpressionError("Metadata file exceeds the 5 MB analysis limit.")

    if stage not in {"full", "qc", "infer"} or input_kind not in {"raw_counts", "salmon"}:
        raise RnaSeqExpressionError("Unsupported statistical stage or input kind")
    if input_kind == "salmon" and (not tx2gene_path or not tx2gene_path.is_file()):
        raise RnaSeqExpressionError("Salmon import requires an annotation-matched transcript mapping")
    _ensure_bucket()
    run_id = str(uuid.uuid4())
    counts_sha256 = sha256_file(counts_path)
    metadata_sha256 = sha256_file(metadata_path)

    with tempfile.TemporaryDirectory(prefix="bionexus-rnaseq-") as tmp:
        outdir = Path(tmp) / "results"
        outdir.mkdir(parents=True, exist_ok=True)
        summary = _run_r(counts_path, metadata_path, outdir, params, stage=stage, checkpoint_path=checkpoint_path,
                         input_kind=input_kind, tx2gene_path=tx2gene_path,
                         **({"progress_path": progress_path} if progress_path else {}), cancel_event=cancel_event)
        validate_artifacts(outdir, summary, stage)

        provenance = {
            "run_id": run_id,
            "source_label": source_label,
            "source_metadata": source_metadata or {},
            "counts_sha256": counts_sha256,
            "analysis_script_sha256": sha256_file(R_SCRIPT),
            "enrichment_script_sha256": sha256_file(R_SCRIPT.with_name("go_enrichment.R")),
            "runtime_versions": json.loads((outdir / "execution_versions.json").read_text()),
            "metadata_sha256": metadata_sha256,
            "organism": params.organism,
            "condition_column": params.condition_column,
            "reference_level": params.reference_level,
            "test_level": params.test_level,
            "covariates": list(params.covariates),
            "alpha": params.alpha,
            "lfc_threshold": params.lfc_threshold,
            "min_count": params.min_count,
            "min_samples": params.min_samples,
            "top_heatmap_genes": params.top_heatmap_genes,
            "execution": "Rscript + DESeq2 + ComplexHeatmap",
            "stage": stage, "input_kind": input_kind,
            "claim_boundary": "Deterministic statistical output; biological interpretation and external validation remain separate.",
        }
        from app.rnaseq.lifecycle import iso as _iso, result_ttl_seconds, retention_notice
        created_epoch = time.time()
        expires_epoch = created_epoch + result_ttl_seconds()
        source_meta = source_metadata or {}
        manifest = {
            "run_id": run_id,
            "state": "QC_READY" if stage == "qc" else "SUCCEEDED",
            "created_at": _iso(created_epoch),
            "expires_at": _iso(expires_epoch),
            "retention": {"policy": "temporary_free_tier", "ttl_hours": result_ttl_seconds() // 3600,
                          "notice": retention_notice(expires_epoch)},
            "design_formula": source_meta.get("design_formula") or summary.get("design"),
            "factors": source_meta.get("factors", []),
            "confirmation": source_meta.get("confirmation"),
            "summary": summary,
            "provenance": provenance,
            "artifacts": [],
        }
        (outdir / "provenance.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
        (outdir / "methods.txt").write_text(methods_text(provenance, summary, stage), encoding="utf-8")
        write_reproducibility_bundle(outdir, counts_path, metadata_path, provenance, tx2gene_path)

        _ensure_bucket()
        prefix = f"{_safe_user_key(user_id)}/{run_id}"
        artifacts, storage = store_artifacts(outdir, prefix)
        manifest["artifacts"] = artifacts
        manifest["artifact_storage"] = storage
        manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")
        manifest_path = f"{prefix}/manifest.json"
        _upload_bytes(manifest_path, manifest_bytes, "application/json")
        return _hydrate_manifest(manifest, prefix)


def load_manifest(user_id: str, run_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", run_id):
        raise RnaSeqExpressionError("Invalid RNA-seq run identifier.")
    prefix = f"{_safe_user_key(user_id)}/{run_id}"
    sb = get_supabase()
    try:
        raw = sb.storage.from_(BUCKET).download(f"{prefix}/manifest.json")
    except Exception as exc:
        raise RnaSeqExpressionError("RNA-seq result was not found for this user.") from exc
    if not isinstance(raw, (bytes, bytearray)):
        raise RnaSeqExpressionError("RNA-seq manifest could not be read.")
    manifest = json.loads(bytes(raw).decode("utf-8"))
    from app.rnaseq.lifecycle import parse_iso
    expires = parse_iso(manifest.get("expires_at"))
    if expires and time.time() >= expires:
        raise RnaSeqExpressionError(
            "This temporary RNA-seq result package has expired and is being deleted. "
            "Re-run the analysis (GEO inputs can be re-fetched by accession) to regenerate it.")
    if not expires:
        manifest.setdefault("retention", {"policy": "legacy_unrecorded",
            "notice": "Legacy result without a recorded expiry; the storage migration assigns the standard retention window."})
    return _hydrate_manifest(manifest, prefix)
