"""InterPro domain fetch regressions (audit failures, 2026-12-26).

page_size=50 made InterPro's server-side query time out (HTTP 408) for
P00698, failing every TestDomains/full-analysis audit case. The fetch now
uses page_size=20, follows cursor pagination, and retries transient
provider statuses instead of failing the whole analysis on one 408.
"""
import httpx
import pytest

from app.tools import domain_analysis


def _result(acc, db, start, end):
    return {
        "metadata": {"accession": acc, "name": acc, "source_database": db},
        "proteins": [{
            "accession": "p00698", "protein_length": 147,
            "entry_protein_locations": [{
                "score": None,
                "fragments": [{"start": start, "end": end}],
            }],
        }],
    }


class _FakeClient:
    """Stand-in for httpx.AsyncClient serving queued responses by URL."""

    pages: dict = {}
    requested: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url):
        type(self).requested.append(url)
        payload = type(self).pages[url]
        return httpx.Response(200, json=payload,
                              request=httpx.Request("GET", url))


@pytest.mark.asyncio
async def test_interpro_paginates_at_page_size_20(monkeypatch):
    first = domain_analysis.INTERPRO_API.format(accession="P00698")
    assert "page_size=20" in first
    second = first + "&cursor=abc"
    _FakeClient.pages = {
        first: {"count": 2, "next": second,
                "results": [_result("PF00062", "pfam", 40, 120)]},
        second: {"count": 2, "next": None,
                 "results": [_result("cd16897", "cdd", 19, 129)]},
    }
    _FakeClient.requested = []
    monkeypatch.setattr(domain_analysis.httpx, "AsyncClient", _FakeClient)

    data = await domain_analysis.fetch_interpro_domains("P00698")

    assert _FakeClient.requested == [first, second]
    assert [d["accession"] for d in data["domains"]] == ["cd16897", "PF00062"]
    assert data["sequence_length"] == 147


@pytest.mark.asyncio
async def test_transient_408_is_retried(monkeypatch):
    calls = {"n": 0}

    class FlakyClient:
        async def get(self, url):
            calls["n"] += 1
            status = 408 if calls["n"] == 1 else 200
            return httpx.Response(status, json={},
                                  request=httpx.Request("GET", url))

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(domain_analysis.asyncio, "sleep", no_sleep)
    resp = await domain_analysis._get_json_with_retry(FlakyClient(), "https://x.test/")
    assert resp.status_code == 200
    assert calls["n"] == 2
