"""Free-tier NGS lifecycle: multi-factor design, expiry, cancel, quotas."""
import copy
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from app.rnaseq import lifecycle, remote_queue as remote
from app.rnaseq.expression import ExpressionParameters, RnaSeqExpressionError
from app.rnaseq.geo_automatic import prepare
from app.rnaseq.lifecycle import QuotaError


def _study(samples, accession="GSE1"):
    series = {"accession": accession, "samples": samples, "design": "",
              "processing_methods": ["featureCounts"], "source_record_sha256": "h",
              "organisms": ["Mus musculus"]}
    matrix = {"matched_samples": [s["accession"] for s in samples],
              "columns": [s["accession"] for s in samples], "sha256": "x", "genes": 10}
    return series, matrix


def test_gse60450_factorial_stage_is_modelled():
    samples = []
    for immuno in ("luminal cell population", "basal cell population"):
        for stage in ("virgin", "18.5 day pregnancy", "2 day lactation"):
            for rep in (1, 2):
                samples.append({"accession": f"GSM{len(samples)+1}", "title": f"{immuno} {stage}",
                                "characteristics": {"immunophenotype": immuno,
                                                    "developmental stage": stage,
                                                    "gender": "female"}})
    result = prepare(*_study(samples, "GSE60450"), "raw_counts.tsv", "url")
    assert result["covariates"] == ["developmental_stage"]
    assert result["design_formula"] == "~developmental_stage + immunophenotype"
    assert result["metadata"][0]["developmental_stage"] == "virgin"
    assert len(result["sample_table"]) == 12
    assert result["sample_table"][0]["characteristics"]["developmental stage"] == "virgin"


def test_gse130437_cell_line_modelled_collinear_cell_type_reported():
    samples = []
    for line, ctype in (("MCF7", "ER+"), ("MDA-MB231", "ER-")):
        for resistance in ("none", "palbociclib"):
            for _ in range(3):
                samples.append({"accession": f"GSM{len(samples)+1}", "title": line,
                                "characteristics": {"cell line": line, "cell type": ctype,
                                                    "resistance": resistance}})
    result = prepare(*_study(samples, "GSE130437"), "raw_counts.tsv", "url", "resistance")
    assert result["covariates"] == ["cell_line"]
    assert result["design_formula"] == "~cell_line + resistance"
    cell_type = next(f for f in result["factors"] if f["key"] == "cell type")
    assert not cell_type["modelled"] and "collinear" in cell_type["reason"]


def test_confounded_factor_warned_not_modelled():
    samples = []
    for condition, site in (("control", "A"), ("disease", "B")):
        for _ in range(3):
            samples.append({"accession": f"GSM{len(samples)+1}", "title": condition,
                            "characteristics": {"condition": condition, "cohort": site}})
    result = prepare(*_study(samples), "raw_counts.tsv", "url")
    assert result["covariates"] == []
    cohort = next(f for f in result["factors"] if f["key"] == "cohort")
    assert not cohort["modelled"] and "confounded" in cohort["reason"]
    assert any("cohort" in warning for warning in result["design_warnings"])


def test_quotas_and_prepare_rate_limit():
    with pytest.raises(QuotaError, match="concurrent"):
        lifecycle.check_quotas(owner_active=2, owner_last_day=2, queue_depth=2)
    with pytest.raises(QuotaError, match="daily"):
        lifecycle.check_quotas(owner_active=0, owner_last_day=20, queue_depth=0)
    with pytest.raises(QuotaError, match="queue is full"):
        lifecycle.check_quotas(owner_active=0, owner_last_day=0, queue_depth=20)
    limiter = lifecycle.SlidingWindowLimiter()
    limiter.check("1.2.3.4", 2, 3600, now=1000.0)
    limiter.check("1.2.3.4", 2, 3600, now=1001.0)
    with pytest.raises(QuotaError, match="Rate limit"):
        limiter.check("1.2.3.4", 2, 3600, now=1002.0)
    limiter.check("5.6.7.8", 2, 3600, now=1002.0)  # other client unaffected


def test_source_label_is_honest():
    assert "GEO deposited raw counts (GSE60450" in lifecycle.source_label_for(
        {"accession": "GSE60450", "classification": "deposited_raw_counts"})
    assert lifecycle.source_label_for({}) == "user-supplied count matrix (reviewed recovery import)"


class _Query:
    def __init__(self, sb, table):
        self.sb, self.name = sb, table
        self.filters, self.operation, self.payload, self.count = [], "select", None, None

    def select(self, *_): return self
    def insert(self, body): self.operation, self.payload = "insert", body; return self
    def upsert(self, body): self.operation, self.payload = "upsert", body; return self
    def update(self, body): self.operation, self.payload = "update", body; return self
    def delete(self): self.operation = "delete"; return self
    def eq(self, key, value): self.filters.append(lambda r: r.get(key) == value); return self
    def gt(self, key, value): self.filters.append(lambda r: r.get(key, 0) > value); return self
    def order(self, *_, **__): return self
    def limit(self, value): self.count = value; return self

    def execute(self):
        data = self.sb.tables.setdefault(self.name, [])
        if self.operation in ("insert", "upsert"):
            body = copy.deepcopy(self.payload)
            if self.name == remote.TABLE:
                body = {"attempts": 0, "heartbeat": None, "lease": None, "result": None,
                        "error": None, "progress": [], **body}
            data.append(body)
            return SimpleNamespace(data=copy.deepcopy([body]))
        found = [r for r in data if all(f(r) for f in self.filters)]
        if self.count is not None:
            found = found[: self.count]
        if self.operation == "update":
            for row in found:
                row.update(copy.deepcopy(self.payload))
        if self.operation == "delete":
            self.sb.tables[self.name] = [r for r in data if r not in found]
        return SimpleNamespace(data=copy.deepcopy(found))


class _Storage:
    def __init__(self): self.objects = {}
    def list_buckets(self): return [{"name": remote.BUCKET, "public": False}]
    def from_(self, _): return self
    def download(self, key): return self.objects[key]
    def upload(self, key, body, _): self.objects[key] = body
    def remove(self, keys):
        for key in keys:
            self.objects.pop(key, None)
    def list(self, prefix):
        return [{"name": key.rsplit("/", 1)[-1]} for key in self.objects
                if key.startswith(prefix + "/")]


class _Client:
    def __init__(self): self.tables, self.storage = {}, _Storage()
    def table(self, name): return _Query(self, name)


@pytest.fixture
def sb(monkeypatch):
    client = _Client()
    monkeypatch.setattr(remote, "get_supabase", lambda: client)
    monkeypatch.setattr(remote, "_upload_bytes",
                        lambda path, body, _: client.storage.upload(path, body, {}))
    monkeypatch.setattr(remote, "readiness", lambda *_: {"available": True, "missing": []})
    return client


def _enqueue(sb, tmp_path, user="alice"):
    counts = tmp_path / "counts.tsv"; counts.write_bytes(b"gene\ts1\ts2\ng1\t1\t2\n")
    meta = tmp_path / "meta.tsv"; meta.write_bytes(b"sample\tcondition\ns1\ta\ns2\tb\n")
    return remote.enqueue(user, counts, meta, ExpressionParameters(),
                          {"accession": "GSE60450", "classification": "deposited_raw_counts"},
                          full_analysis=True)


def test_enqueue_records_expiry_and_quota(sb, tmp_path, monkeypatch):
    job = _enqueue(sb, tmp_path)
    assert job["expires_at"] > time.time()
    row = sb.tables[remote.TABLE][0]
    assert row["payload"]["expires_at"] == job["expires_at"]
    _enqueue(sb, tmp_path)  # second concurrent job allowed
    with pytest.raises(QuotaError, match="concurrent"):
        _enqueue(sb, tmp_path)


def test_cancel_queued_deletes_inputs(sb, tmp_path):
    job = _enqueue(sb, tmp_path)
    assert any("queued" in key for key in sb.storage.objects)
    assert remote.cancel(job["job_id"], "alice")["state"] == "CANCELLED"
    assert not any("queued" in key for key in sb.storage.objects)


def test_cancel_running_sets_flag_and_event(sb, tmp_path):
    job = _enqueue(sb, tmp_path)
    row = sb.tables[remote.TABLE][0]
    row.update(state="RUNNING", lease=str(uuid.uuid4()), attempts=1)
    event = threading.Event()
    remote._CANCEL_EVENTS[job["job_id"]] = event
    try:
        result = remote.cancel(job["job_id"], "alice")
    finally:
        remote._CANCEL_EVENTS.pop(job["job_id"], None)
    assert result["state"] == "CANCELLING"
    assert row["payload"]["cancel_requested"] is True
    assert event.is_set()


def test_expired_status_and_sweeper(sb, tmp_path):
    job = _enqueue(sb, tmp_path)
    row = sb.tables[remote.TABLE][0]
    run_id = str(uuid.uuid4())
    row.update(state="SUCCEEDED", result={"run_id": run_id})
    row["payload"]["expires_at"] = time.time() - 10
    from app.rnaseq.expression import _safe_user_key
    sb.storage.objects[f"{_safe_user_key('alice')}/{run_id}/manifest.json"] = b"{}"
    assert remote.status(job["job_id"], "alice")["state"] == "EXPIRED"
    assert remote.sweep_expired() == 1
    assert sb.tables[remote.TABLE] == []
    assert sb.storage.objects == {}


def test_legacy_row_without_expiry_is_never_swept(sb, tmp_path):
    job = _enqueue(sb, tmp_path)
    row = sb.tables[remote.TABLE][0]
    row.update(state="SUCCEEDED", result={"run_id": str(uuid.uuid4())})
    del row["payload"]["expires_at"]  # legacy, pre-migration
    assert remote.sweep_expired(now=time.time() + 10 * 365 * 86400) == 0
    assert len(sb.tables[remote.TABLE]) == 1


def test_success_deletes_queued_inputs_and_labels_geo(sb, tmp_path, monkeypatch):
    job = _enqueue(sb, tmp_path)
    row = copy.deepcopy(sb.tables[remote.TABLE][0])
    row.update(state="RUNNING", lease=str(uuid.uuid4()), attempts=1)
    sb.tables[remote.TABLE][0].update(state="RUNNING", lease=row["lease"], attempts=1)
    captured = {}

    def execute(**kwargs):
        captured.update(kwargs)
        return {"run_id": str(uuid.uuid4()), "state": "SUCCEEDED"}

    monkeypatch.setattr(remote, "execute_expression_analysis", execute)
    remote.run_job(row)
    assert sb.tables[remote.TABLE][0]["state"] == "SUCCEEDED"
    assert "GEO deposited raw counts (GSE60450" in captured["source_label"]
    assert not any("queued" in key for key in sb.storage.objects)
    assert sb.tables[remote.TABLE][0]["payload"]["expires_at"] > time.time()


def test_manifest_expiry_enforced_on_read(monkeypatch):
    from app.rnaseq import expression
    manifest = {"run_id": "x", "expires_at": "2000-01-01T00:00:00Z", "artifacts": []}
    import json as _json
    fake = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: SimpleNamespace(
        download=lambda path: _json.dumps(manifest).encode())))
    monkeypatch.setattr(expression, "get_supabase", lambda: fake)
    with pytest.raises(RnaSeqExpressionError, match="expired"):
        expression.load_manifest("alice", str(uuid.uuid4()))


def test_run_r_cancel_kills_process_group(tmp_path, monkeypatch):
    import os
    import stat
    from app.rnaseq import expression
    from app.rnaseq.lifecycle import CancelledError
    fake = tmp_path / "Rscript"
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("BIONEXUS_RSCRIPT", str(fake))
    counts = tmp_path / "counts.tsv"; counts.write_text("gene\ts1\ng1\t1\n")
    meta = tmp_path / "meta.tsv"; meta.write_text("sample\tcondition\ns1\ta\n")
    event = threading.Event()
    threading.Timer(0.5, event.set).start()
    started = time.time()
    with pytest.raises(CancelledError):
        expression._run_r(counts, meta, tmp_path / "out", ExpressionParameters(),
                          timeout_seconds=60, cancel_event=event)
    assert time.time() - started < 10  # killed, did not sleep 30 s
