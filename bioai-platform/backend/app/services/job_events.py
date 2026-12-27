"""Append-only job event log (time-series workload) on Postgres.

Job lifecycle/metrics events are high-write, append-only, and read by time
range — the workload a wide-column store (Cassandra) is marketed for. At
BioNexus scale (single-digit concurrent jobs on free tiers) Postgres serves
this with one indexed table; a separate Cassandra cluster would be cost and
operations for no measured benefit. See docs/DATABASE_ARCHITECTURE.md.

The table is created by
``supabase/migrations/20261227220000_polyglot_persistence.sql``. Until Samad
runs that migration the table does not exist, so emission is fail-open: the
first failure disables emission for a cooldown period instead of erroring
(or spamming) every request. Events never block or fail the user action
that produced them, and payloads must stay small and non-identifying
(accessions, statuses, durations — never sequences or patient data).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_disabled_until = 0.0
_COOLDOWN_SECONDS = 600.0
_stats = {"emitted": 0, "dropped": 0}


def _disabled() -> bool:
    return time.monotonic() < _disabled_until


def emit_job_event(event_type: str, *, job_id: str | None = None,
                   user_id: str | None = None, source: str = "backend",
                   payload: dict[str, Any] | None = None) -> bool:
    """Insert one event row. Returns True if stored; never raises."""
    global _disabled_until
    if _disabled():
        _stats["dropped"] += 1
        return False
    try:
        from app.services.supabase import get_supabase

        get_supabase().table("job_events").insert({
            "event_type": str(event_type)[:80],
            "job_id": str(job_id)[:80] if job_id else None,
            "user_id": user_id,
            "source": str(source)[:40],
            "payload": payload or {},
        }).execute()
        _stats["emitted"] += 1
        return True
    except Exception as exc:
        # Table not migrated yet (or Supabase unreachable): back off so a
        # missing optional table costs one failed insert per cooldown, not
        # one per request.
        with _lock:
            _disabled_until = time.monotonic() + _COOLDOWN_SECONDS
        _stats["dropped"] += 1
        logger.info("job_events unavailable (%s); event emission paused", type(exc).__name__)
        return False


def job_event_stats() -> dict:
    return {**_stats, "emission_paused": _disabled()}


def _reset_for_tests() -> None:
    global _disabled_until
    with _lock:
        _disabled_until = 0.0
    _stats["emitted"] = 0
    _stats["dropped"] = 0
