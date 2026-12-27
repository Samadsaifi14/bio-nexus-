"""Polyglot persistence: cache providers, job search, TF-IDF vectors, events.

Covers the honest-free design in docs/DATABASE_ARCHITECTURE.md: Redis is
used only when actually configured, the in-process TTL cache is the labelled
default, search falls back to ILIKE until the migration's RPC exists, method
vectors are deterministic local TF-IDF, and event emission fails open.
"""
import time

import pytest

from app.services import cache, job_events
from app.services.method_vectors import search_methods, similar_methods


@pytest.fixture(autouse=True)
def clean_cache(monkeypatch):
    monkeypatch.delenv("UPSTASH_REDIS_REST_URL", raising=False)
    monkeypatch.delenv("UPSTASH_REDIS_REST_TOKEN", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    cache.clear_cache()
    cache.reset_cache_stats()
    job_events._reset_for_tests()
    yield
    cache.clear_cache()


# --- cache layer -----------------------------------------------------------

def test_default_provider_is_labelled_in_process():
    assert cache.cache_provider() == "in-process-ttl"
    stats = cache.get_cache_stats()
    assert stats["provider"] == "in-process-ttl"
    assert stats["redis_connected"] is False


def test_in_process_ttl_roundtrip_and_expiry(monkeypatch):
    cache.cache_set("k", "v", ttl=60)
    assert cache.cache_get("k") == "v"
    # Force expiry without sleeping.
    with cache._lock:
        cache._memory["k"] = (time.monotonic() - 1, "v")
    assert cache.cache_get("k") is None


def test_in_process_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(cache, "_MAX_ENTRIES", 3)
    for i in range(6):
        cache.cache_set(f"k{i}", "x" * 10, ttl=60 + i)
    stats = cache.get_cache_stats()
    assert stats["in_process_entries"] <= 3
    assert stats["evictions"] >= 3


def test_oversized_value_not_cached_in_process(monkeypatch):
    monkeypatch.setattr(cache, "_MAX_VALUE_BYTES", 8)
    cache.cache_set("big", "x" * 100, ttl=60)
    assert cache.cache_get("big") is None


def test_json_helpers_and_corrupt_entry():
    assert cache.cache_set_json("j", {"a": [1, 2]}, ttl=60)
    assert cache.cache_get_json("j") == {"a": [1, 2]}
    assert cache.cache_set_json("bad", {"a": object()}, ttl=60) is False
    cache.cache_set("corrupt", "not-json", ttl=60)
    assert cache.cache_get_json("corrupt") is None
    assert cache.cache_get("corrupt") is None  # evicted, not served again


def test_upstash_provider_selected_and_used(monkeypatch):
    monkeypatch.setenv("UPSTASH_REDIS_REST_URL", "https://example.upstash.io")
    monkeypatch.setenv("UPSTASH_REDIS_REST_TOKEN", "test-token")
    calls = []

    def fake_command(config, command):
        calls.append(command)
        return "stored" if command[0] == "GET" else "OK"

    monkeypatch.setattr(cache, "_upstash_command", fake_command)
    assert cache.cache_provider() == "upstash-redis-rest"
    assert cache.cache_get("geo:series:GSE1") == "stored"
    cache.cache_set("geo:series:GSE1", "v", ttl=900)
    assert calls[0] == ["GET", "geo:series:GSE1"]
    assert calls[1] == ["SET", "geo:series:GSE1", "v", "EX", 900]


def test_cache_fails_open_on_provider_error(monkeypatch):
    monkeypatch.setenv("UPSTASH_REDIS_REST_URL", "https://example.upstash.io")
    monkeypatch.setenv("UPSTASH_REDIS_REST_TOKEN", "test-token")

    def boom(config, command):
        raise RuntimeError("provider down")

    monkeypatch.setattr(cache, "_upstash_command", boom)
    assert cache.cache_get("k") is None  # miss, not an exception
    cache.cache_set("k", "v")  # no-op, not an exception
    assert cache.get_cache_stats()["errors"] == 2


async def test_ttl_cache_decorator_labels_provider():
    calls = {"n": 0}

    class Tool:
        @cache.ttl_cache(ttl=60, prefix="test")
        async def run(self, input):
            calls["n"] += 1
            return {"value": input["x"]}

    tool = Tool()
    first = await tool.run({"x": 1})
    second = await tool.run({"x": 1})
    assert calls["n"] == 1
    assert first["from_cache"] is False
    assert second["from_cache"] is True
    assert second["cache_provider"] == "in-process-ttl"


async def test_geo_series_uses_shared_cache(monkeypatch):
    """Real-transport clients read/write geo:series:* through the cache layer."""
    import httpx
    from app.rnaseq import geo_counts

    fetches = {"n": 0}

    async def fake_uncached(client, accession):
        fetches["n"] += 1
        return {"accession": accession, "title": "Study", "samples": []}

    monkeypatch.setattr(geo_counts, "_fetch_series_uncached", fake_uncached)
    async with httpx.AsyncClient(trust_env=False) as client:  # real AsyncHTTPTransport
        first = await geo_counts.fetch_series(client, "GSE60450")
        second = await geo_counts.fetch_series(client, "gse60450")
    assert fetches["n"] == 1
    assert first == second == {"accession": "GSE60450", "title": "Study", "samples": []}


# --- method vectors (TF-IDF) ------------------------------------------------

def test_method_search_ranks_named_method_first():
    result = search_methods("BLAST similarity search")
    assert result["provider"] == "local-tfidf"
    assert result["results"], "expected ranked methods"
    assert result["results"][0]["id"] == "blast"
    scores = [r["score"] for r in result["results"]]
    assert scores == sorted(scores, reverse=True)


def test_method_search_empty_and_no_match():
    assert search_methods("")["results"] == []
    assert search_methods("zzzzqqqq")["results"] == []


def test_similar_methods_excludes_self_and_unknown():
    result = similar_methods("blast")
    assert result["provider"] == "local-tfidf"
    assert all(r["id"] != "blast" for r in result["results"])
    assert similar_methods("no-such-method") is None


# --- job search fallback ----------------------------------------------------

class _FakeQuery:
    def __init__(self, rows):
        self.rows = rows
        self.filters = []

    def select(self, *a, **k):
        return self

    def eq(self, col, val):
        self.filters.append((col, val))
        return self

    def or_(self, expr):
        self.filters.append(("or", expr))
        return self

    def order(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    def execute(self):
        class R:
            data = self.rows
        return R()


class _FakeSupabase:
    def __init__(self, rpc_rows=None, rpc_error=True):
        self.rpc_rows = rpc_rows
        self.rpc_error = rpc_error
        self.query = _FakeQuery([{"id": "1", "tool": "blast"}])

    def rpc(self, name, params):
        assert name == "search_jobs_fuzzy"
        assert params["p_user_id"] == "user-1"
        if self.rpc_error:
            raise RuntimeError("function does not exist")
        outer = self

        class RPC:
            def execute(self):
                class R:
                    data = outer.rpc_rows
                return R()
        return RPC()

    def table(self, name):
        assert name == "jobs"
        return self.query


def test_job_search_uses_rpc_when_migrated(monkeypatch):
    from app.routers import jobs as jobs_router
    fake = _FakeSupabase(rpc_rows=[{"id": "9", "tool": "blast", "rank": 0.9}],
                         rpc_error=False)
    monkeypatch.setattr(jobs_router, "get_supabase", lambda: fake)
    result = jobs_router.search_jobs("user-1", "blast")
    assert result["provider"] == "postgres-fts+pg_trgm"
    assert result["jobs"][0]["id"] == "9"


def test_job_search_falls_back_to_owner_scoped_ilike(monkeypatch):
    from app.routers import jobs as jobs_router
    fake = _FakeSupabase(rpc_error=True)
    monkeypatch.setattr(jobs_router, "get_supabase", lambda: fake)
    result = jobs_router.search_jobs("user-1", "bla%st,(x)")
    assert result["provider"] == "postgres-ilike-fallback"
    assert ("user_id", "user-1") in fake.query.filters
    or_expr = dict(fake.query.filters)["or"]
    # Wildcards / PostgREST metacharacters from user input are stripped.
    assert "%bla st x %" in or_expr or "bla st x" in or_expr
    assert "(x)" not in or_expr


def test_job_search_empty_query(monkeypatch):
    from app.routers import jobs as jobs_router
    result = jobs_router.search_jobs("user-1", "   ")
    assert result["jobs"] == []


# --- job events -------------------------------------------------------------

def test_job_events_fail_open_and_back_off(monkeypatch):
    import app.services.supabase as supabase_service

    def broken():
        raise RuntimeError("table job_events does not exist")

    monkeypatch.setattr(supabase_service, "get_supabase", broken)
    assert job_events.emit_job_event("geo_prepare_completed") is False
    # Second call is dropped by the cooldown without touching Supabase again.
    assert job_events.emit_job_event("geo_prepare_completed") is False
    stats = job_events.job_event_stats()
    assert stats["emitted"] == 0 and stats["dropped"] == 2
    assert stats["emission_paused"] is True


def test_job_events_insert_when_table_exists(monkeypatch):
    import app.services.supabase as supabase_service
    inserted = {}

    class FakeTable:
        def insert(self, row):
            inserted.update(row)
            return self

        def execute(self):
            return object()

    class FakeClient:
        def table(self, name):
            assert name == "job_events"
            return FakeTable()

    monkeypatch.setattr(supabase_service, "get_supabase", lambda: FakeClient())
    assert job_events.emit_job_event(
        "geo_prepare_completed", job_id="j1", source="geo_search",
        payload={"accession": "GSE60450", "status": "ready"}) is True
    assert inserted["event_type"] == "geo_prepare_completed"
    assert inserted["payload"]["accession"] == "GSE60450"
