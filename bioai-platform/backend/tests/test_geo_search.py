"""GEO discovery retains source links without fabricating count data."""
import asyncio

import httpx

from app.routers import geo_search


def test_geo_series_search(monkeypatch):
    async def detail(client, accession):
        assert accession == "GSE336901"
        return {"accession": accession, "title": "RNA-seq study", "design": "Published data", "samples": [{}] * 8, "organisms": ["Mus musculus"]}

    monkeypatch.setattr(geo_search, "fetch_series", detail)
    response = asyncio.run(geo_search.search_geo("GSE336901"))
    assert response["results"] == [{
        "accession": "GSE336901", "title": "RNA-seq study", "summary": "Published data",
        "sample_count": 8, "organism": "Mus musculus", "url": "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE336901",
    }]


def test_geo_search_excludes_non_series(monkeypatch):
    original_client = httpx.AsyncClient

    def respond(request):
        if request.url.path.endswith("esearch.fcgi"):
            return httpx.Response(200, json={"esearchresult": {"idlist": ["123"]}})
        return httpx.Response(200, json={"result": {"123": {"accession": "GSM10", "title": "Sample"}}})

    monkeypatch.setattr(geo_search.httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(respond)))
    assert asyncio.run(geo_search.search_geo("RNA-seq"))["results"] == []


def test_prepare_microarray_series_is_a_finding_not_an_error(monkeypatch):
    """GSE28-style regression: a real GEO Series with a non-RNA-seq assay
    (2002 yeast microarray) must return a structured unsupported_assay
    result naming the study, not raise a bare 422 error."""
    async def detail(client, accession):
        assert accession == "GSE28"
        return {
            "accession": "GSE28", "title": "Diauxic shift",
            "experiment_types": ["Expression profiling by array"],
            "organisms": ["Saccharomyces cerevisiae"],
            "samples": [{"accession": f"GSM{887 + i}"} for i in range(7)],
            "files": [],
            "workflow_issue": (
                "This Series includes an assay outside the RNA-seq gene-expression "
                "workflow: Expression profiling by array. Use an analysis appropriate "
                "to the recorded assay. Choose an RNA-seq Series for this workflow."
            ),
        }

    monkeypatch.setattr(geo_search, "fetch_series", detail)
    prepared, matrix = asyncio.run(
        geo_search._prepare_automatic(geo_search.AutomaticSelection(accession="GSE28"))
    )
    assert matrix is None
    assert prepared["status"] == "unsupported_assay"
    assert prepared["accession"] == "GSE28"
    assert prepared["title"] == "Diauxic shift"
    assert prepared["assay"] == "Expression profiling by array"
    assert prepared["samples"] == 7
    assert prepared["organisms"] == ["Saccharomyces cerevisiae"]
    assert prepared["geo_url"].endswith("acc=GSE28")
    assert "not an RNA-seq study" in prepared["message"]
    assert "scientifically invalid" in prepared["message"]
    assert any("Counts tab" in item for item in prepared["alternatives"])


def test_prepare_no_counts_names_the_study_and_alternatives(monkeypatch):
    async def detail(client, accession):
        return {
            "accession": accession, "title": "RNA-seq study without counts",
            "experiment_types": ["Expression profiling by high throughput sequencing"],
            "organisms": ["Homo sapiens"],
            "samples": [{"accession": "GSM1"}, {"accession": "GSM2"}],
            "files": [], "workflow_issue": None,
        }

    monkeypatch.setattr(geo_search, "fetch_series", detail)
    prepared, matrix = asyncio.run(
        geo_search._prepare_automatic(geo_search.AutomaticSelection(accession="GSE999999"))
    )
    assert matrix is None
    assert prepared["status"] == "no_counts"
    assert prepared["samples"] == 2
    assert "was found on NCBI GEO" in prepared["message"]
    assert any("Counts tab" in item for item in prepared["alternatives"])
