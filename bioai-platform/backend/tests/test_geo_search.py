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


def test_normalize_accession_whitespace_lowercase_and_url():
    from app.rnaseq.geo_counts import normalize_accession
    assert normalize_accession("  gse60450 ") == "GSE60450"
    assert normalize_accession("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE60450") == "GSE60450"
    assert normalize_accession("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=gse28&targ=self") == "GSE28"
    assert normalize_accession("XYZ") is None
    assert normalize_accession("GSE") is None
    assert normalize_accession("12345") is None
    assert normalize_accession("GSE157103x") is None


class _Req:
    class client:
        host = "test-client"


def test_prepare_invalid_and_not_found_are_structured(monkeypatch):
    from app.rnaseq.geo_counts import GeoNotFoundError
    geo_search._PREPARED_CACHE.clear()
    out = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession=" XYZ "), _Req()))
    assert out["status"] == "invalid_accession"

    async def missing(client, accession):
        raise GeoNotFoundError(f"NCBI GEO has no Series record for {accession}.")
    monkeypatch.setattr(geo_search, "fetch_series", missing)
    out = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession=" gse99999999 "), _Req()))
    assert out["status"] == "not_found"
    assert out["accession"] == "GSE99999999"
    assert out["geo_url"].endswith("acc=GSE99999999")
    assert out["alternatives"]


def test_prepare_url_input_and_cache(monkeypatch):
    geo_search._PREPARED_CACHE.clear()
    calls = []
    async def detail(client, accession):
        calls.append(accession)
        return {"accession": accession, "title": "T", "experiment_types": [],
                "organisms": ["Homo sapiens"], "samples": [{"accession": "GSM1"}],
                "files": [], "workflow_issue": None}
    monkeypatch.setattr(geo_search, "fetch_series", detail)
    url = "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE60450"
    first = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession=url), _Req()))
    second = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession=" GSE60450 "), _Req()))
    assert first["status"] == second["status"] == "no_counts"
    assert calls == ["GSE60450"]  # second served from prepared cache


def test_prepare_timeout_is_structured(monkeypatch):
    geo_search._PREPARED_CACHE.clear()
    async def slow(client, accession):
        await asyncio.sleep(5)
        raise AssertionError("unreachable")
    monkeypatch.setattr(geo_search, "fetch_series", slow)
    monkeypatch.setattr(geo_search, "PREPARE_DEADLINE_SECONDS", 0.05)
    out = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession="GSE176078"), _Req()))
    assert out["status"] == "upstream_timeout"
    assert out["retryable"] is True
    assert "retry" in out["message"].lower()


def test_prepare_no_clear_comparison_names_study(monkeypatch):
    geo_search._PREPARED_CACHE.clear()
    async def detail(client, accession):
        return {"accession": accession, "title": "Many groups study",
                "experiment_types": ["Expression profiling by high throughput sequencing"],
                "organisms": ["Homo sapiens"],
                "samples": [{"accession": f"GSM{i}", "title": f"s{i}",
                             "characteristics": {"condition": f"g{i}"}} for i in range(6)],
                "files": [{"name": "GSE48213_raw_counts.tsv", "url": "https://ftp.ncbi.nlm.nih.gov/x",
                           "analysis_eligible": True, "scope": "series"}],
                "workflow_issue": None, "processing_methods": ["raw counts"],
                "source_record_sha256": "x"}
    async def matrix(client, series, filename):
        return ({"rows": [["g1", 1, 2, 3, 4, 5, 6]], "columns": [f"GSM{i}" for i in range(6)],
                 "matched_samples": [f"GSM{i}" for i in range(6)], "genes": 1,
                 "sha256": "y", "sample_mapping": []}, "https://ftp.ncbi.nlm.nih.gov/x")
    monkeypatch.setattr(geo_search, "fetch_series", detail)
    monkeypatch.setattr(geo_search, "fetch_matrix", matrix)
    out = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession="GSE48213"), _Req()))
    assert out["status"] == "no_clear_comparison"
    assert out["title"] == "Many groups study"
    assert out["samples"] == 6
    assert out["files"]
    assert any("Counts tab" in item for item in out["alternatives"])


def test_prepare_cap_warning_on_choose_matrix(monkeypatch):
    geo_search._PREPARED_CACHE.clear()
    async def detail(client, accession):
        return {"accession": accession, "title": "Huge study", "experiment_types": [],
                "organisms": ["Homo sapiens"],
                "samples": [{"accession": f"GSM{i}"} for i in range(392)],
                "files": [{"name": f"m{i}_counts.tsv", "analysis_eligible": True, "scope": "series"}
                          for i in range(2)],
                "workflow_issue": None}
    monkeypatch.setattr(geo_search, "fetch_series", detail)
    out = asyncio.run(geo_search.prepare_geo_analysis(
        geo_search.AutomaticSelection(accession="GSE185263"), _Req()))
    assert out["status"] == "choose_matrix"
    assert out["samples"] == 392
    assert out["sample_cap"] == 200
    assert "392 samples exceeds" in out["cap_warning"]


def test_fractional_tar_matrix_is_invalid_count_matrix_not_download_failure():
    """GSE176078 regression: deposited 'bulkRNAseq_raw_counts.txt.gz' is a
    tar.gz whose values are fractional estimated counts. It must surface as
    invalid_count_matrix quickly, never as a download failure that triggers
    the slow ENA raw-read fallback."""
    import gzip, io, tarfile
    import pytest
    from app.rnaseq.geo_counts import GeoMatrixContentError, parse_matrix
    text = "gene\tCID1\tCID2\nDDX11L1\t0\t32.3900253069881\nWASH7P\t780.93\t32.3578\n"
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w") as archive:
        info = tarfile.TarInfo("GSE176078_bulkRNAseq_raw_counts.txt")
        data = text.encode()
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    payload = gzip.compress(tar_buffer.getvalue())
    with pytest.raises(GeoMatrixContentError) as caught:
        parse_matrix(payload, "GSE176078_Wu_etal_2021_bulkRNAseq_raw_counts.txt.gz", [])
    assert caught.value.kind == "invalid_count_matrix"
    assert "fractional estimated count" in str(caught.value)


def test_prepare_async_job_lifecycle(monkeypatch):
    geo_search._PREPARED_CACHE.clear()
    geo_search._PREPARE_JOBS.clear()
    async def detail(client, accession):
        return {"accession": accession, "title": "Atlas",
                "experiment_types": ["Expression profiling by high throughput sequencing"],
                "organisms": ["Homo sapiens"], "samples": [{"accession": "GSM1"}],
                "files": [], "workflow_issue": None}
    monkeypatch.setattr(geo_search, "fetch_series", detail)
    async def scenario():
        started = await geo_search.start_prepare_job(
            geo_search.AutomaticSelection(accession="GSE176078"), _Req())
        assert started["state"] == "running"
        assert started["deadline_seconds"] == 600.0
        for _ in range(50):
            status = await geo_search.prepare_job_status(started["job_id"])
            if status["state"] == "done":
                return status
            await asyncio.sleep(0.02)
        raise AssertionError("job never finished")
    status = asyncio.run(scenario())
    assert status["stage"] == "completed"
    assert status["result"]["status"] == "no_counts"
    assert status["result"]["title"] == "Atlas"
