"""Owner-scoped statistical queue on an explicitly mounted persistent volume.

SQLite transactions serialize claims. Workers heartbeat leases and can resume
bounded attempts after a restart. API processes never start a worker implicitly.
Use one shared local volume (not NFS) for API and worker containers.
"""
from __future__ import annotations

import hashlib
import functools
import logging
import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict
from contextlib import contextmanager
from pathlib import Path

from app.rnaseq.expression import (ExpressionParameters, RnaSeqExpressionError,
    execute_expression_analysis, expression_readiness, load_manifest, sha256_file, R_SCRIPT)

LEASE_SECONDS = 120
MAX_ATTEMPTS = 3
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_CANCEL_LOCK = threading.Lock()
_LAST_SWEEP = 0.0


def root() -> Path:
    value = os.environ.get("BIONEXUS_EXPRESSION_ROOT", "")
    if not value or not Path(value).is_absolute() or str(Path(value).resolve()).startswith(("/tmp/", "/var/tmp/")):
        raise RnaSeqExpressionError("Durable expression storage is unavailable: configure an absolute persistent BIONEXUS_EXPRESSION_ROOT outside /tmp.")
    path = Path(value).resolve()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


@contextmanager
def db():
    connection = sqlite3.connect(root() / "queue.sqlite", timeout=15, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL,
        phase TEXT NOT NULL, payload TEXT NOT NULL, result TEXT, error TEXT,
        attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, heartbeat REAL,
        created REAL NOT NULL, updated REAL NOT NULL)""")
    connection.execute("CREATE TABLE IF NOT EXISTS workers (id TEXT PRIMARY KEY, heartbeat REAL NOT NULL)")
    try:
        yield connection
    finally:
        if connection.in_transaction:
            connection.rollback()
        connection.close()


def owner_key(user: str) -> str:
    return hashlib.sha256(user.encode()).hexdigest()


def readiness(salmon: bool = False) -> dict:
    status = expression_readiness(salmon)
    try:
        with db() as connection:
            active = connection.execute("SELECT 1 FROM workers WHERE heartbeat > ? LIMIT 1", (time.time() - 30,)).fetchone()
        if not active:
            status["missing"].append("dedicated expression worker heartbeat")
    except (RnaSeqExpressionError, OSError, sqlite3.Error) as exc:
        status["missing"].append(str(exc))
    status["available"] = not status["missing"]
    return status


def enqueue(user: str, counts: Path, metadata: Path, params: ExpressionParameters,
            source: dict, *, input_kind: str = "raw_counts", extras: dict[str, bytes] | None = None,
            full_analysis: bool = False) -> dict:
    status = readiness(input_kind == "salmon")
    if not status["available"]:
        raise RnaSeqExpressionError("Durable execution unavailable: " + ", ".join(status["missing"]))
    params.validate()
    from app.rnaseq.lifecycle import check_quotas
    now_q = time.time()
    with db() as connection:
        owner_rows = connection.execute(
            "SELECT state, created FROM jobs WHERE owner=? AND created > ?",
            (owner_key(user), now_q - 86400)).fetchall()
        depth = connection.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE state IN ('QUEUED','RUNNING','QC_REVIEW')").fetchone()["n"]
    check_quotas(owner_active=sum(r["state"] in ("QUEUED", "RUNNING", "QC_REVIEW") for r in owner_rows),
                 owner_last_day=len(owner_rows), queue_depth=depth)
    job_id = str(uuid.uuid4())
    folder = root() / job_id
    folder.mkdir(mode=0o700)
    try:
        shutil.copyfile(counts, folder / "counts.tsv")
        shutil.copyfile(metadata, folder / "metadata.tsv")
        for name, body in (extras or {}).items():
            if Path(name).name != name:
                raise RnaSeqExpressionError("Invalid prepared input filename")
            (folder / name).write_bytes(body)
        if input_kind == "salmon":
            # Prepared manifest uses portable basenames; only the worker writes absolute paths.
            import csv, io
            rows = list(csv.DictReader(io.StringIO((folder / "counts.tsv").read_text()), delimiter="\t"))
            text = io.StringIO(); writer = csv.writer(text, delimiter="\t", lineterminator="\n")
            writer.writerow(["sample", "quant_file"])
            for row in rows:
                name = row["quant_file"]
                if Path(name).name != name or not (folder / name).is_file():
                    raise RnaSeqExpressionError("Quantification manifest refers to an absent file")
                writer.writerow([row["sample"], str(folder / name)])
            (folder / "counts.tsv").write_text(text.getvalue())
        checksums = {p.name: sha256_file(p) for p in folder.iterdir() if p.is_file()}
        from app.rnaseq.lifecycle import queued_input_ttl_seconds
        payload = {"params": asdict(params), "source": source, "input_kind": input_kind, "checksums": checksums, "engine_sha256": sha256_file(R_SCRIPT),
                   "expires_at": time.time() + queued_input_ttl_seconds()}
        now = time.time()
        (folder / "owner.txt").write_text(user)
        (folder / "owner.txt").chmod(0o600)
        with db() as connection:
            connection.execute("INSERT INTO jobs (id,owner,state,phase,payload,created,updated) VALUES (?,?, 'QUEUED',?,?,?,?)",
                               (job_id, owner_key(user), "full" if full_analysis else "qc", json.dumps(payload), now, now))
    except Exception:
        shutil.rmtree(folder)
        raise
    return {"job_id": job_id, "state": "QUEUED", "expires_at": payload["expires_at"]}


def _owned(connection, job_id: str, user: str):
    row = connection.execute("SELECT * FROM jobs WHERE id=? AND owner=?", (job_id, owner_key(user))).fetchone()
    if not row:
        raise FileNotFoundError("Expression job not found")
    return row


def status(job_id: str, user: str) -> dict:
    from app.rnaseq.lifecycle import is_expired, recorded_expiry, retention_notice
    with db() as connection:
        row = _owned(connection, job_id, user)
    row = dict(row)
    try:
        row["payload"] = json.loads(row["payload"])
    except (TypeError, ValueError):
        row["payload"] = {}
    if is_expired(row) and row["state"] not in ("QUEUED", "RUNNING"):
        return {"job_id": job_id, "state": "EXPIRED", "phase": row["phase"],
                "attempts": row["attempts"], "error": "Temporary result expired and was deleted.",
                "result": None, "progress": [], "expires_at": recorded_expiry(row),
                "retention_notice": retention_notice(recorded_expiry(row)), **_monitor(row)}
    result = json.loads(row["result"]) if row["result"] else None
    if result:
        digest = result.get("checkpoint_sha256")
        result = load_manifest(user, result["run_id"])
        if digest:
            result["checkpoint_sha256"] = digest
    return {"job_id": job_id, "state": row["state"], "phase": row["phase"],
            "attempts": row["attempts"], "error": row["error"], "result": result,
            "progress": read_progress(root() / job_id / f"progress_{row['attempts']}.jsonl"),
            "expires_at": recorded_expiry(row),
            "retention_notice": retention_notice(recorded_expiry(row)),
            **_monitor(row)}


def read_progress(path: Path) -> list[dict]:
    """Only complete, bounded engine events from the current attempt are public."""
    if not path.is_file():
        return []
    events = []
    with path.open("rb") as stream:
        body = stream.read(65536)
    for line in body.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            continue
        try:
            event = json.loads(line)
            if (isinstance(event, dict) and type(event.get("step")) is int
                    and 1 <= event["step"] <= 10
                    and event.get("status") in {"running", "complete", "unavailable", "failed"}):
                events.append({"step": event["step"], "status": event["status"]})
        except (ValueError, UnicodeDecodeError):
            continue
    return events[-64:]


def _monitor(row) -> dict:
    age = max(0.0, time.time() - row["heartbeat"]) if row["heartbeat"] else None
    return {"created_at": row["created"], "updated_at": row["updated"],
            "heartbeat_age_seconds": age if row["state"] == "RUNNING" else None,
            "lease_stale": row["state"] == "RUNNING" and (age is None or age > LEASE_SECONDS),
            "max_attempts": MAX_ATTEMPTS,
            "can_cancel": row["state"] in {"QUEUED", "QC_REVIEW", "RUNNING"}}


def list_jobs(user: str, limit: int = 50) -> dict:
    """Bounded owner-scoped monitoring without loading scientific artifacts."""
    if not 1 <= limit <= 100:
        raise RnaSeqExpressionError("Job list limit must be between 1 and 100")
    with db() as connection:
        rows = connection.execute("SELECT * FROM jobs WHERE owner=? ORDER BY created DESC, id LIMIT ?",
                                  (owner_key(user), limit)).fetchall()
    from app.rnaseq.lifecycle import is_expired, recorded_expiry
    jobs = []
    for row in rows:
        record = dict(row)
        try:
            record["payload"] = json.loads(record["payload"])
        except (TypeError, ValueError):
            record["payload"] = {}
        jobs.append({"job_id": row["id"],
                     "state": "EXPIRED" if is_expired(record) and row["state"] not in ("QUEUED", "RUNNING") else row["state"],
                     "phase": row["phase"], "attempts": row["attempts"], "error": row["error"],
                     "expires_at": recorded_expiry(record), **_monitor(row)})
    return {"jobs": jobs}


def _delete_local_inputs(job_id: str, payload: dict | None = None) -> None:
    folder = root() / job_id
    names = list((payload or {}).get("checksums", {})) or ["counts.tsv", "metadata.tsv"]
    for name in names:
        if Path(name).name == name:
            (folder / name).unlink(missing_ok=True)
    for extra in folder.glob("qc_*.rds"):
        extra.unlink(missing_ok=True)


def cancel(job_id: str, user: str) -> dict:
    """Cancel queued/QC work immediately; running work via flag + R kill."""
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _owned(connection, job_id, user)
        if row["state"] == "CANCELLED":
            connection.commit()
            return {"job_id": job_id, "state": "CANCELLED"}
        if row["state"] == "RUNNING":
            payload = json.loads(row["payload"]); payload["cancel_requested"] = True
            connection.execute("UPDATE jobs SET payload=?, updated=? WHERE id=?",
                               (json.dumps(payload), time.time(), job_id))
            connection.commit()
            with _CANCEL_LOCK:
                event = _CANCEL_EVENTS.get(job_id)
            if event:
                event.set()
            (root() / job_id / "CANCEL_REQUESTED").write_text("1")
            return {"job_id": job_id, "state": "CANCELLING",
                    "message": "Cancellation requested; the running R process is being stopped."}
        if row["state"] not in {"QUEUED", "QC_REVIEW"}:
            raise RnaSeqExpressionError("Only queued, QC-review or running jobs can be cancelled")
        payload = json.loads(row["payload"])
        connection.execute("UPDATE jobs SET state='CANCELLED', updated=?, lease=NULL WHERE id=?",
                           (time.time(), job_id))
        connection.commit()
    _delete_local_inputs(job_id, payload)
    return {"job_id": job_id, "state": "CANCELLED"}

def approve(job_id: str, user: str, checkpoint_sha256: str) -> dict:
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _owned(connection, job_id, user)
        if row["state"] != "QC_REVIEW":
            raise RnaSeqExpressionError("This job is not awaiting QC review")
        path = root() / job_id / json.loads(row["result"])["checkpoint_file"]
        recorded = json.loads(row["result"])["checkpoint_sha256"]
        if checkpoint_sha256 != recorded or sha256_file(path) != recorded:
            raise RnaSeqExpressionError("QC checkpoint changed; inference cannot proceed")
        payload = json.loads(row["payload"])
        payload["qc_review"] = {"checkpoint_sha256": recorded, "reviewed_at": time.time(),
                                "qc_run_id": json.loads(row["result"])["run_id"],
                                "checkpoint_file": json.loads(row["result"])["checkpoint_file"]}
        connection.execute("UPDATE jobs SET state='QUEUED', phase='infer', attempts=0, payload=?, updated=? WHERE id=?",
                           (json.dumps(payload), time.time(), job_id))
        connection.commit()
    return {"job_id": job_id, "state": "QUEUED"}


def claim(worker_id: str) -> dict | None:
    now = time.time()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE jobs SET state=CASE WHEN attempts < ? THEN 'QUEUED' ELSE 'FAILED' END, error='Worker lease expired', lease=NULL WHERE state='RUNNING' AND heartbeat < ?",
                           (MAX_ATTEMPTS, now - LEASE_SECONDS))
        row = connection.execute("SELECT * FROM jobs WHERE state='QUEUED' AND attempts < ? ORDER BY created LIMIT 1", (MAX_ATTEMPTS,)).fetchone()
        if not row:
            connection.commit(); return None
        lease = str(uuid.uuid4())
        connection.execute("UPDATE jobs SET state='RUNNING', lease=?, heartbeat=?, attempts=attempts+1, error=NULL, updated=? WHERE id=?",
                           (lease, now, now, row["id"]))
        connection.commit()
    return {**dict(row), "lease": lease}


def tick(worker_id: str, job: dict | None = None) -> None:
    with db() as connection:
        connection.execute("INSERT OR REPLACE INTO workers VALUES (?,?)", (worker_id, time.time()))
        if job:
            connection.execute("UPDATE jobs SET heartbeat=? WHERE id=? AND lease=? AND state='RUNNING'", (time.time(), job["id"], job["lease"]))


def run_job(job: dict) -> None:
    folder = root() / job["id"]
    payload = json.loads(job["payload"]) if isinstance(job["payload"], str) else job["payload"]
    cancel_event = threading.Event()
    if payload.get("cancel_requested") or (folder / "CANCEL_REQUESTED").exists():
        cancel_event.set()
    with _CANCEL_LOCK:
        _CANCEL_EVENTS[job["id"]] = cancel_event
    result = None
    state = "FAILED"
    error = None
    try:
        if sha256_file(R_SCRIPT) != payload["engine_sha256"]:
            raise RnaSeqExpressionError("Statistical implementation changed; submit a new reviewed run")
        for name, digest in payload["checksums"].items():
            if sha256_file(folder / name) != digest:
                raise RnaSeqExpressionError("Retained input checksum mismatch")
        checkpoint = (folder / payload["qc_review"]["checkpoint_file"] if job["phase"] == "infer"
                      else folder / f"qc_{job['lease']}.rds" if job["phase"] == "qc" else None)
        if job["phase"] == "infer" and sha256_file(checkpoint) != payload["qc_review"]["checkpoint_sha256"]:
            raise RnaSeqExpressionError("Reviewed QC checkpoint checksum mismatch")
        result = execute_expression_analysis(user_id=(folder / "owner.txt").read_text(),
            counts_path=folder / "counts.tsv", metadata_path=folder / "metadata.tsv",
            params=ExpressionParameters(**payload["params"]), source_label=__import__("app.rnaseq.lifecycle", fromlist=["source_label_for"]).source_label_for(payload["source"]),
            source_metadata={**payload["source"], "input_checksums": payload["checksums"], "qc_review": payload.get("qc_review")},
            stage=job["phase"], checkpoint_path=checkpoint, input_kind=payload["input_kind"],
            tx2gene_path=folder / "tx2gene.tsv" if payload["input_kind"] == "salmon" else None,
            progress_path=folder / f"progress_{job['attempts'] + 1}.jsonl", cancel_event=cancel_event)
        if job["phase"] == "qc":
            result["checkpoint_sha256"] = sha256_file(checkpoint)
            result["checkpoint_file"] = checkpoint.name
            state = "QC_REVIEW"
        else:
            state = "SUCCEEDED"
    except Exception as exc:
        from app.rnaseq.lifecycle import CancelledError
        error = str(exc)[:1000]
        if isinstance(exc, CancelledError) or cancel_event.is_set():
            state = "CANCELLED"
        # Invalid scientific inputs do not retry; infrastructure interruptions can.
        elif not isinstance(exc, RnaSeqExpressionError) and job["attempts"] + 1 < MAX_ATTEMPTS:
            state = "QUEUED"
    finally:
        with _CANCEL_LOCK:
            _CANCEL_EVENTS.pop(job["id"], None)
    if state in ("SUCCEEDED", "CANCELLED"):
        # Inputs are re-fetchable (GEO) or already captured in the expiring
        # result bundle (uploads); queued copies do not outlive the run.
        # QC_REVIEW keeps inputs for the inference phase.
        _delete_local_inputs(job["id"], payload)
    if state in ("SUCCEEDED", "QC_REVIEW"):
        from app.rnaseq.lifecycle import result_ttl_seconds
        payload["expires_at"] = time.time() + result_ttl_seconds()
    with db() as connection:
        connection.execute("UPDATE jobs SET state=?,result=?,error=?,payload=?,updated=?,lease=NULL WHERE id=? AND lease=?",
                           (state, json.dumps(result) if result else None, error, json.dumps(payload), time.time(), job["id"], job["lease"]))


def sweep_expired(now: float | None = None) -> int:
    """Delete expired local job folders/rows (recorded expiry only)."""
    from app.rnaseq.lifecycle import is_expired
    moment = now or time.time()
    removed = 0
    try:
        with db() as connection:
            rows = [dict(r) for r in connection.execute("SELECT * FROM jobs").fetchall()]
    except Exception:
        return 0
    for row in rows:
        try:
            row["payload"] = json.loads(row["payload"])
        except (TypeError, ValueError):
            row["payload"] = {}
        if row["state"] in ("QUEUED", "RUNNING") or not is_expired(row, moment):
            continue
        shutil.rmtree(root() / row["id"], ignore_errors=True)
        with db() as connection:
            connection.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
        removed += 1
    return removed


def main(stop: threading.Event | None = None) -> None:
    os.umask(0o077)
    worker_id = str(uuid.uuid4())
    stop = stop or threading.Event()
    while not stop.is_set():
        global _LAST_SWEEP
        if time.time() - _LAST_SWEEP > 900:
            _LAST_SWEEP = time.time()
            try:
                if storage_backend() == 'supabase':
                    from app.rnaseq import remote_queue
                    remote_queue.sweep_expired()
                else:
                    sweep_expired()
            except Exception:
                logging.getLogger(__name__).warning('Expired RNA-seq sweep failed; will retry')
        try:
            tick(worker_id)
            job = claim(worker_id)
        except Exception:
            logging.getLogger(__name__).warning('Expression queue unavailable; retrying without claiming work')
            stop.wait(5); continue
        if not job:
            stop.wait(3); continue
        done = threading.Event()
        def heartbeat():
            while not done.wait(5):
                tick(worker_id, job)
                try:
                    if storage_backend() != 'supabase' and (root() / job["id"] / "CANCEL_REQUESTED").exists():
                        with _CANCEL_LOCK:
                            event = _CANCEL_EVENTS.get(job["id"])
                        if event:
                            event.set()
                except Exception:
                    pass
        thread = threading.Thread(target=heartbeat, daemon=True); thread.start()
        try:
            run_job(job)
        except Exception:
            logging.getLogger(__name__).exception('Expression job interrupted; remote lease will recover')
        finally:
            done.set(); thread.join()


def storage_backend() -> str:
    selected = os.environ.get('BIONEXUS_EXPRESSION_BACKEND', 'auto').strip().lower()
    if selected not in {'auto', 'local', 'supabase'}:
        raise RnaSeqExpressionError('Choose auto, local or supabase expression storage backend')
    if selected == 'auto':
        if os.environ.get('BIONEXUS_EXPRESSION_ROOT'):
            return 'local'
        from app.config import settings
        return 'supabase' if settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY else 'local'
    return selected


def _dispatch(local):
    @functools.wraps(local)
    def call(*args, **kwargs):
        if storage_backend() == 'supabase':
            from app.rnaseq import remote_queue
            return getattr(remote_queue, local.__name__)(*args, **kwargs)
        return local(*args, **kwargs)
    return call


for _operation in ('readiness','enqueue','status','list_jobs','cancel','approve','claim','tick','run_job'):
    globals()[_operation] = _dispatch(globals()[_operation])


def start_expression_worker() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(target=main, args=(stop,), name='rnaseq-expression-worker', daemon=True)
    thread.start()
    return stop, thread


if __name__ == "__main__":
    main()
