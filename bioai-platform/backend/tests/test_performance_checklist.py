"""Performance-checklist guards: batched history graph, light job list,
and cache headers that never mark personal data as publicly cacheable."""

from __future__ import annotations

import asyncio

from fastapi import Response

from app.routers import history as history_router
from app.routers import jobs as jobs_router
from app.services.http_cache import PRIVATE_NO_STORE_HEADERS, STATIC_CATALOG_HEADERS


class _Result:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count


class _Query:
    """Minimal chainable stand-in for the Supabase query builder."""

    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.selected = None
        self.filters = {}

    def select(self, fields, **kwargs):
        self.selected = fields
        self.client.selects.append(fields)
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def gte(self, column, value):
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, value):
        return self

    def execute(self):
        self.client.executes += 1
        rows = self.client.rows
        for column, value in self.filters.items():
            rows = [r for r in rows if r.get(column) == value]
        return _Result(rows, count=len(rows))


class _Client:
    def __init__(self, rows):
        self.rows = rows
        self.executes = 0
        self.selects = []

    def table(self, name):
        assert name == "jobs"
        return _Query(self, name)


def _row(job_id, parent=None):
    return {
        "id": job_id, "tool": "blast", "query_preview": "q", "status": "complete",
        "parent_job_id": parent, "created_at": "2026-12-23T00:00:00Z",
        "completed_at": None, "error": None, "user_id": "user-1",
    }


def test_history_graph_batches_ancestry_into_one_query(monkeypatch):
    # A 5-deep ancestry chain plus one child: the old code issued one query
    # per ancestor plus one for children (7 total). Now: focus + one batch.
    rows = [_row("a"), _row("b", "a"), _row("c", "b"), _row("d", "c"),
            _row("e", "d"), _row("f", "e")]
    client = _Client(rows)
    monkeypatch.setattr(history_router, "get_supabase", lambda: client)
    monkeypatch.setattr(
        history_router, "fetch_owned_job",
        lambda job_id, user_id, fields: next(r for r in rows if r["id"] == job_id),
    )
    result = asyncio.run(history_router.get_job_graph("e", user_id="user-1"))
    assert [n.id for n in result["nodes"]] == ["a", "b", "c", "d", "e", "f"]
    assert client.executes == 1  # the single batched query


def test_job_list_selects_summary_fields_only_and_is_no_store(monkeypatch):
    client = _Client([_row("a")])
    monkeypatch.setattr(jobs_router, "get_supabase", lambda: client)
    response = Response()
    result = asyncio.run(jobs_router.list_jobs(response, user_id="user-1"))
    assert len(result["jobs"]) == 1
    selected = client.selects[0]
    for heavy in ("context_json", "result", "storage_url", "share_token", "*"):
        assert heavy not in selected
    assert response.headers["cache-control"] == "private, no-store"


def test_job_count_reports_exact_total(monkeypatch):
    client = _Client([_row("a"), _row("b")])
    monkeypatch.setattr(jobs_router, "get_supabase", lambda: client)
    response = Response()
    result = asyncio.run(jobs_router.job_count(response, user_id="user-1"))
    assert result["total"] == 2
    assert response.headers["cache-control"] == "private, no-store"


def test_cache_policy_constants():
    assert STATIC_CATALOG_HEADERS["Cache-Control"].startswith("public, max-age=3600")
    assert PRIVATE_NO_STORE_HEADERS["Cache-Control"] == "private, no-store"
