"""Free-tier lifecycle policy for RNA-seq expression jobs.

Single source of truth for retention, quotas and rate limits so the GEO,
upload and recovery entry points cannot drift apart. Everything here is
environment-configurable with conservative free-tier defaults; no paid
provisioning is implied by any value. See docs/NGS_EXECUTION_ARCHITECTURE.md.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone

from app.rnaseq.expression import RnaSeqExpressionError

ACTIVE_STATES = ("QUEUED", "RUNNING", "QC_REVIEW")
TERMINAL_STATES = ("SUCCEEDED", "FAILED", "CANCELLED")


class QuotaError(RnaSeqExpressionError):
    """A free-tier quota/rate limit was hit; routers map this to HTTP 429."""


class CancelledError(RnaSeqExpressionError):
    """The owner cancelled a running job and its R process was stopped."""


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if low <= value <= high else default


def result_ttl_seconds() -> int:
    """How long a finished result package (and its queue row) is retained."""
    return _env_int("BIONEXUS_RNASEQ_RESULT_TTL_HOURS", 24, 1, 720) * 3600


def queued_input_ttl_seconds() -> int:
    """How long queued/QC inputs may sit before the job expires unrun."""
    return _env_int("BIONEXUS_RNASEQ_QUEUED_TTL_HOURS", 24, 1, 720) * 3600


def max_concurrent_per_owner() -> int:
    return _env_int("BIONEXUS_RNASEQ_MAX_CONCURRENT_PER_OWNER", 2, 1, 20)


def max_jobs_per_owner_per_day() -> int:
    return _env_int("BIONEXUS_RNASEQ_MAX_JOBS_PER_OWNER_PER_DAY", 20, 1, 500)


def max_queue_depth() -> int:
    return _env_int("BIONEXUS_RNASEQ_MAX_QUEUE_DEPTH", 20, 1, 500)


def max_samples() -> int:
    """Free-tier GEO/upload sample cap (DESeq2 on 2 vCPU / 16 GB)."""
    # 200 default: the 126-sample GSE157103 study completed hosted DESeq2 in
    # ~5 min before this cap existed; per-object artifact caps bound storage.
    return _env_int("BIONEXUS_RNASEQ_MAX_SAMPLES", 200, 4, 1000)


def prepare_rate_limit() -> tuple[int, int]:
    """(requests, window seconds) per client for the public prepare route."""
    return (_env_int("BIONEXUS_GEO_PREPARE_PER_HOUR", 30, 1, 1000), 3600)


def iso(epoch: float | None) -> str | None:
    if not epoch:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(value) -> float | None:
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def recorded_expiry(row: dict) -> float | None:
    """Expiry recorded for a queue row, or None for legacy rows.

    New rows carry ``expires_at`` inside the payload (works before the
    optional schema migration) and, after the migration, in a column.
    Legacy rows deliberately return None: they are never auto-deleted by
    code that shipped after them; the migration backfills a grace expiry.
    """
    column = parse_iso(row.get("expires_at"))
    if column:
        return column
    payload = row.get("payload") or {}
    if isinstance(payload, dict):
        return parse_iso(payload.get("expires_at"))
    return None


def is_expired(row: dict, now: float | None = None) -> bool:
    expiry = recorded_expiry(row)
    return bool(expiry and (now or time.time()) >= expiry)


def check_quotas(*, owner_active: int, owner_last_day: int, queue_depth: int) -> None:
    """Raise QuotaError with a user-actionable message when a cap is hit."""
    if queue_depth >= max_queue_depth():
        raise QuotaError(
            f"Rate limit: the free analysis queue is full ({queue_depth} active jobs, "
            f"cap {max_queue_depth()}). Please retry in a few minutes; no job was created.")
    if owner_active >= max_concurrent_per_owner():
        raise QuotaError(
            f"Quota: you already have {owner_active} active RNA-seq jobs "
            f"(free-tier cap {max_concurrent_per_owner()} concurrent). "
            "Wait for one to finish or cancel it before submitting another.")
    if owner_last_day >= max_jobs_per_owner_per_day():
        raise QuotaError(
            f"Quota: daily free-tier cap of {max_jobs_per_owner_per_day()} RNA-seq jobs "
            "reached for this account. Try again tomorrow (UTC window).")


class SlidingWindowLimiter:
    """In-process per-key limiter for public, unauthenticated routes.

    The backend is a single free-tier container, so process-local state is
    the honest scope; it resets on restart and is labelled as such in docs.
    """

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window: int, now: float | None = None) -> None:
        moment = now or time.time()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if moment - t < window]
            if len(hits) >= limit:
                retry = max(1, int(window - (moment - hits[0])))
                raise QuotaError(
                    f"Rate limit: too many study-preparation requests "
                    f"({limit} per {window // 60} minutes per client). "
                    f"Retry in about {retry} seconds.")
            hits.append(moment)
            self._hits[key] = hits
            if len(self._hits) > 4096:  # bound memory under address churn
                self._hits = {k: v for k, v in self._hits.items() if v and moment - v[-1] < window}

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


prepare_limiter = SlidingWindowLimiter()


def source_label_for(source: dict | None) -> str:
    """Honest provenance label derived from the recorded source, never fixed."""
    source = source or {}
    accession = source.get("accession")
    if accession and source.get("classification") == "deposited_raw_counts":
        return f"GEO deposited raw counts ({accession}, user-confirmed groups)"
    if accession:
        return f"GEO-derived count matrix ({accession}, reviewed import)"
    if source.get("production_run_id"):
        return "nf-core/rnaseq Salmon quantification (reviewed import)"
    if source.get("kind") == "salmon" or source.get("count_origin", {}).get("kind") == "salmon":
        return "user-supplied Salmon quantification"
    return "user-supplied count matrix (reviewed recovery import)"


def retention_notice(expires_at_epoch: float | None) -> str:
    if expires_at_epoch:
        return (f"Temporary free-tier storage: this result package expires at "
                f"{iso(expires_at_epoch)} and is then deleted. Download anything "
                "you need before then; GEO inputs can be re-fetched by accession.")
    return ("Legacy result without a recorded expiry; it will be assigned the "
            "standard retention window by the storage migration.")
