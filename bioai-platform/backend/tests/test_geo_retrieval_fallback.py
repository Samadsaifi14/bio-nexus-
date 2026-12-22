import asyncio
import gzip

import httpx
import pytest

from app.rnaseq.geo_counts import GeoCountsError, fetch_series


ACCESSION = "GSE336901"
FAMILY_SOFT = """^SERIES = GSE336901
!Series_title = ALS expression study
!Series_overall_design = Healthy versus SALS
!Series_type = Expression profiling by high throughput sequencing
!Series_sample_id = GSM900001
!Series_sample_id = GSM900002
!Series_supplementary_file = ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE336nnn/GSE336901/suppl/raw_counts.tsv.gz
^SAMPLE = GSM900001
!Sample_title = Healthy replicate 1
!Sample_organism_ch1 = Homo sapiens
!Sample_library_strategy = RNA-Seq
!Sample_characteristics_ch1 = condition: healthy
!Sample_supplementary_file_1 = ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM900nnn/GSM900001/suppl/raw_counts.tsv.gz
^SAMPLE = GSM900002
!Sample_title = SALS replicate 1
!Sample_organism_ch1 = Homo sapiens
!Sample_library_strategy = RNA-Seq
!Sample_characteristics_ch1 = condition: SALS
!Sample_supplementary_file_1 = ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM900nnn/GSM900002/suppl/raw_counts.tsv.gz
"""


def run_fetch(handler, accession=ACCESSION):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_series(client, accession)
    return asyncio.run(run())


def test_valid_acc_cgi_uses_documented_gsm_scope():
    series_text, sample_tail = FAMILY_SOFT.split("^SAMPLE = ", 1)
    sample_text = "^SAMPLE = " + sample_tail

    def respond(request):
        if "/geo/rnaseq_counts/" in request.url.path:
            return httpx.Response(404, text="No NCBI beta matrix")
        if request.url.host != "www.ncbi.nlm.nih.gov":
            pytest.fail(f"Unexpected fallback request: {request.url}")
        assert request.url.params.get("view") == "quick"
        assert request.headers.get("user-agent", "").startswith("BioNexus/1.0")
        scope = request.url.params.get("targ")
        if scope == "self":
            return httpx.Response(200, text=series_text)
        if scope == "gsm":
            return httpx.Response(200, text=sample_text)
        pytest.fail(f"Unexpected GEO scope: {scope}")

    result = run_fetch(respond)
    assert result["accession"] == ACCESSION
    assert [sample["accession"] for sample in result["samples"]] == ["GSM900001", "GSM900002"]


def test_ncbi_https_redirects_are_followed_within_allowlist():
    from app.rnaseq.geo_counts import _get_limited

    calls = []

    def respond(request):
        calls.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://ftp.ncbi.nlm.nih.gov/geo/series/test.txt"})
        return httpx.Response(200, content=b"machine-readable GEO text")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await _get_limited(client, "https://www.ncbi.nlm.nih.gov/start")

    assert asyncio.run(run()) == b"machine-readable GEO text"
    assert len(calls) == 2


def test_ncbi_redirect_to_untrusted_host_is_rejected():
    from app.rnaseq.geo_counts import _get_limited

    def respond(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://example.com/outside"})
        return httpx.Response(200, content=b"not trusted")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await _get_limited(client, "https://www.ncbi.nlm.nih.gov/start")

    with pytest.raises(GeoCountsError, match="outside the trusted NCBI HTTPS hosts"):
        asyncio.run(run())


def test_html_200_from_acc_cgi_falls_back_to_family_soft():
    archive = gzip.compress(FAMILY_SOFT.encode())

    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<!doctype html><html><title>Request rejected</title></html>")
        if request.url.path.endswith("_family.soft.gz"):
            return httpx.Response(200, content=archive)
        if "/geo/rnaseq_counts/" in request.url.path:
            return httpx.Response(404, text="No NCBI beta matrix")
        pytest.fail(f"Unexpected GEO request: {request.url}")

    result = run_fetch(respond)
    assert result["accession"] == ACCESSION
    assert result["title"] == "ALS expression study"
    assert [sample["accession"] for sample in result["samples"]] == ["GSM900001", "GSM900002"]
    assert [sample["characteristics"]["condition"] for sample in result["samples"]] == ["healthy", "SALS"]
    assert result["organisms"] == ["Homo sapiens"]
    assert result["files"][0]["name"] == "raw_counts.tsv.gz"
    assert result["files"][0]["analysis_eligible"] is True


def test_family_soft_html_200_is_rejected_as_non_metadata():
    def respond(request):
        return httpx.Response(200, text="<html><title>NCBI challenge</title></html>")

    with pytest.raises(GeoCountsError, match="both NCBI routes|HTML"):
        run_fetch(respond, "GSE999999")


def test_family_soft_gzip_with_malformed_soft_is_rejected():
    malformed = gzip.compress(b"this is not a GEO SOFT record")

    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<html>challenge</html>")
        return httpx.Response(200, content=malformed)

    with pytest.raises(GeoCountsError, match="recognised SOFT|both NCBI routes"):
        run_fetch(respond, "GSE999999")


def test_family_soft_wrong_accession_is_not_accepted():
    wrong = FAMILY_SOFT.replace("GSE336901", "GSE336902")
    archive = gzip.compress(wrong.encode())

    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<html>challenge</html>")
        return httpx.Response(200, content=archive)

    with pytest.raises(GeoCountsError, match="did not contain the requested Series"):
        run_fetch(respond, "GSE999999")


def test_missing_api_and_family_records_return_actionable_error():
    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<html>challenge</html>")
        return httpx.Response(404, text="Not found")

    with pytest.raises(GeoCountsError, match="accession API, family SOFT, Series Matrix, and Entrez routes"):
        run_fetch(respond, "GSE999999")


def test_series_matrix_metadata_fallback_and_supplement_listing():
    matrix_text = "!Series_title \"RNA-seq FFPE response study\"\n!Series_type \"Expression profiling by high throughput sequencing\"\n!Series_overall_design \"Five sensitive and five resistant FFPE samples\"\n!Series_contact_email \"research@example.org\"\n!Sample_geo_accession \"GSM900001\" \"GSM900002\"\n!Sample_title \"FFPE sensitive sample GZ23094742\" \"FFPE resistant sample GZ23094732\"\n!Sample_organism_ch1 \"Homo sapiens\" \"Homo sapiens\"\n!Sample_library_strategy \"RNA-Seq\" \"RNA-Seq\"\n!Sample_characteristics_ch1 \"treatment: sensitive\" \"treatment: resistant\"\n!Sample_characteristics_ch1 \"batch: FFPE\" \"batch: FFPE\"\n!series_matrix_table_begin\n\"ID_REF\"\t\"GSM900001\"\t\"GSM900002\"\n"
    matrix_archive = gzip.compress(matrix_text.encode())

    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<html>NCBI challenge</html>")
        if request.url.path.endswith("_family.soft.gz"):
            return httpx.Response(404, text="Not found")
        if request.url.path.endswith("_series_matrix.txt.gz"):
            return httpx.Response(200, content=matrix_archive)
        if request.url.path.endswith("/suppl/filelist.txt"):
            return httpx.Response(404, text="No manifest")
        if request.url.path.endswith("/suppl/"):
            return httpx.Response(200, text='<html><a href="GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz">raw counts</a></html>')
        if "/geo/rnaseq_counts/" in request.url.path:
            return httpx.Response(404, text="No NCBI beta matrix")
        pytest.fail(f"Unexpected request: {request.url}")

    result = run_fetch(respond)
    assert result["accession"] == ACCESSION
    assert len(result["samples"]) == 2
    assert result["samples"][0]["characteristics"]["treatment"] == "sensitive"
    assert result["samples"][1]["characteristics"]["treatment"] == "resistant"
    assert result["files"][0]["name"] == "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz"
    assert result["files"][0]["analysis_eligible"] is True


def test_entrez_metadata_fallback_and_filelist_manifest():
    search_result = {"esearchresult": {"idlist": ["200336901"]}}
    summary_result = {
        "result": {
            "uids": ["200336901"],
            "200336901": {
                "accession": ACCESSION,
                "title": "RNA-seq FFPE response study",
                "summary": "Five sensitive and five resistant FFPE samples",
                "gdstype": "Expression profiling by high throughput sequencing",
                "n_samples": "2",
                "taxon": "9606",
                "samples": [
                    {"accession": "GSM900001", "title": "FFPE sensitive sample GZ23094742"},
                    {"accession": "GSM900002", "title": "FFPE resistant sample GZ23094732"},
                ],
            },
        },
    }

    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<html>NCBI challenge</html>")
        if request.url.host == "ftp.ncbi.nlm.nih.gov":
            if request.url.path.endswith("_family.soft.gz") or request.url.path.endswith("_series_matrix.txt.gz"):
                return httpx.Response(404, text="Not found")
            if request.url.path.endswith("/suppl/filelist.txt") or request.url.path.endswith("/suppl/"):
                return httpx.Response(404, text="FTP manifest unavailable")
        if request.url.host == "eutils.ncbi.nlm.nih.gov":
            if request.url.path.endswith("/esearch.fcgi"):
                if "[ACCN]" in request.url.params.get("term", ""):
                    return httpx.Response(200, json={"esearchresult": {"idlist": []}})
                return httpx.Response(200, json=search_result)
            if request.url.path.endswith("/esummary.fcgi"):
                return httpx.Response(200, json=summary_result)
        if "/geo/rnaseq_counts/" in request.url.path:
            return httpx.Response(404, text="No NCBI beta matrix")
        pytest.fail(f"Unexpected request: {request.url}")

    result = run_fetch(respond)
    assert result["accession"] == ACCESSION
    assert len(result["samples"]) == 2
    assert result["samples"][0]["characteristics"]["treatment"] == "sensitive"
    assert result["samples"][1]["characteristics"]["treatment"] == "resistant"
    assert result["organisms"] == ["Homo sapiens"]
    assert result["files"][0]["name"] == "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz"
    assert result["files"][0]["analysis_eligible"] is True
    assert result["files"][0]["url"].startswith("https://www.ncbi.nlm.nih.gov/geo/download/")


def test_verified_gse336901_snapshot_is_used_only_after_live_routes_fail():
    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(200, text="<html>NCBI challenge</html>")
        if request.url.host == "ftp.ncbi.nlm.nih.gov":
            return httpx.Response(404, text="Not found")
        if request.url.host == "eutils.ncbi.nlm.nih.gov":
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "/geo/rnaseq_counts/" in request.url.path:
            return httpx.Response(404, text="No NCBI beta matrix")
        pytest.fail(f"Unexpected request: {request.url}")

    result = run_fetch(respond)
    assert result["metadata_source"] == "ncbi_geo_verified_snapshot"
    assert result["metadata_snapshot_date"] == "2026-11-08"
    assert len(result["samples"]) == 10
    assert sum(s["characteristics"]["treatment"] == "sensitive" for s in result["samples"]) == 5
    assert sum(s["characteristics"]["treatment"] == "resistant" for s in result["samples"]) == 5
    assert result["samples"][0]["characteristics_source"] == "GEO sample title"
    assert result["files"][0]["name"] == "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz"
    assert result["files"][0]["analysis_eligible"] is True
    assert result["files"][0]["url"].startswith("https://www.ncbi.nlm.nih.gov/geo/download/")


def test_gse336901_count_download_falls_back_to_canonical_series_supplement_path():
    import gzip
    from app.rnaseq.geo_counts import fetch_matrix

    filename = "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz"
    download_endpoint = "https://www.ncbi.nlm.nih.gov/geo/download/"
    ftp_url = (
        "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE336nnn/GSE336901/"
        f"suppl/{filename}"
    )
    count_text = (
        "gene_id,gene_symbol,GSM9844290,GSM9844291,GSM9844295,GSM9844296\n"
        "ENSG000001,GENE1,10,12,30,31\n"
        "ENSG000002,GENE2,5,8,17,19\n"
    )
    payload = gzip.compress(count_text.encode())

    def respond(request):
        if request.url.host == "www.ncbi.nlm.nih.gov" and request.url.path == "/geo/download/":
            return httpx.Response(404, text="download redirect unavailable")
        if str(request.url) == ftp_url:
            return httpx.Response(200, content=payload)
        pytest.fail(f"Unexpected GEO supplement request: {request.url}")

    series = {
        "accession": "GSE336901",
        "samples": [
            {"accession": "GSM9844290", "title": "sensitive sample"},
            {"accession": "GSM9844291", "title": "sensitive sample"},
            {"accession": "GSM9844295", "title": "resistant sample"},
            {"accession": "GSM9844296", "title": "resistant sample"},
        ],
        "files": [{
            "name": filename, "url": download_endpoint + "?acc=GSE336901&format=file&file=" + filename,
            "scope": "series", "analysis_eligible": True,
        }],
    }

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_matrix(client, series, filename)

    matrix, source = asyncio.run(run())
    assert source == ftp_url
    assert matrix["genes"] == 2
    assert matrix["columns"] == ["GSM9844290", "GSM9844291", "GSM9844295", "GSM9844296"]



def test_ena_run_fallback_maps_fastq_mates_to_every_geo_sample():
    from app.rnaseq.geo_counts import fetch_ena_read_runs

    rows = [
        "study_accession\trun_accession\texperiment_accession\texperiment_alias\texperiment_title\tsample_accession\tsample_alias\tsample_title\tfastq_ftp\tfastq_md5\tfastq_bytes\tlibrary_layout\tlibrary_strategy\tscientific_name",
        "PRJNA1483549\tSRR100001\tSRX100001\tGSM900001_r1\tRNA-seq GSM900001\tSAMN100001\tGSM900001\tSensitive sample 1\tftp.sra.ebi.ac.uk/vol1/fastq/SRR100/001/SRR100001/SRR100001_1.fastq.gz;ftp.sra.ebi.ac.uk/vol1/fastq/SRR100/001/SRR100001/SRR100001_2.fastq.gz\t" + "a" * 32 + ";" + "b" * 32 + "\t100;200\tPAIRED\tRNA-Seq\tHomo sapiens",
        "PRJNA1483549\tSRR100002\tSRX100002\tGSM900002_r1\tRNA-seq GSM900002\tSAMN100002\tGSM900002\tResistant sample 2\tftp.sra.ebi.ac.uk/vol1/fastq/SRR100/002/SRR100002/SRR100002_1.fastq.gz;ftp.sra.ebi.ac.uk/vol1/fastq/SRR100/002/SRR100002/SRR100002_2.fastq.gz\t" + "c" * 32 + ";" + "d" * 32 + "\t300;400\tPAIRED\tRNA-Seq\tHomo sapiens",
    ]
    payload = ("\n".join(rows) + "\n").encode()

    def respond(request):
        assert request.url.host == "www.ebi.ac.uk"
        assert request.url.path == "/ena/portal/api/filereport"
        assert request.url.params.get("accession") == "PRJNA1483549"
        assert request.url.params.get("result") == "read_run"
        return httpx.Response(200, content=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_ena_read_runs(client, "PRJNA1483549", ["GSM900001", "GSM900002"])

    result = asyncio.run(run())
    assert result["status"] == "available"
    assert result["sample_count"] == 2
    assert result["run_count"] == 2
    assert result["fastq_file_count"] == 4
    assert result["paired_end"] is True
    assert result["total_fastq_bytes"] == 1000
    assert result["runs"][0]["sample_accession"] == "GSM900001"
    assert result["runs"][0]["fastq_files"][0]["md5"] == "a" * 32



def test_count_matrix_recovers_consistent_undeclared_gene_annotation_column():
    from app.rnaseq.geo_counts import parse_matrix

    payload = (
        "gene_id\tGSM900001\tGSM900002\n"
        "ENSG000001\tGENE1\t10\t12\n"
        "ENSG000002\tGENE2\t5\t8\n"
    ).encode()
    matrix = parse_matrix(payload, "raw_counts.txt", [
        {"accession": "GSM900001"}, {"accession": "GSM900002"}
    ])
    assert matrix["rows"] == [["ENSG000001", "10", "12"], ["ENSG000002", "5", "8"]]
    assert matrix["columns"] == ["GSM900001", "GSM900002"]
    assert any("undeclared gene-annotation" in warning for warning in matrix["inspection_warnings"])


def test_count_matrix_accepts_numeric_undeclared_gene_annotation_prefix():
    from app.rnaseq.geo_counts import parse_matrix

    payload = (
        "gene_id\tGSM900001\tGSM900002\n"
        "ENSG000001\t7157\t10\t12\n"
        "ENSG000002\t672\t5\t8\n"
    ).encode()
    matrix = parse_matrix(payload, "raw_counts.txt", [
        {"accession": "GSM900001"}, {"accession": "GSM900002"}
    ])
    assert matrix["rows"] == [["ENSG000001", "10", "12"], ["ENSG000002", "5", "8"]]
    assert matrix["library_sizes"] == [15, 20]
    assert any("undeclared leading annotation" in warning for warning in matrix["inspection_warnings"])


def test_count_matrix_rejects_inconsistent_undeclared_prefix_width():
    from app.rnaseq.geo_counts import parse_matrix

    payload = (
        "gene_id\tGSM900001\tGSM900002\n"
        "ENSG000001\t7157\t10\t12\n"
        "ENSG000002\t5\t8\n"
    ).encode()
    with pytest.raises(GeoCountsError, match="consistent"):
        parse_matrix(payload, "raw_counts.txt", [
            {"accession": "GSM900001"}, {"accession": "GSM900002"}
        ])


def test_ena_sample_alias_search_recovers_runs_when_bioproject_report_is_empty():
    from app.rnaseq.geo_counts import fetch_ena_read_runs

    header = (
        "study_accession\trun_accession\texperiment_accession\texperiment_alias\texperiment_title\t"
        "sample_accession\tsample_alias\tsample_title\tfastq_ftp\tfastq_md5\tfastq_bytes\t"
        "library_layout\tlibrary_strategy\tscientific_name"
    )
    row = (
        "PRJNA786540\tSRR700001\tSRX700001\tRNA_GSM900001\tRNA-seq GSM900001\t"
        "SAMN700001\tSAMN700001\tGSM900001 sample\t"
        "ftp.sra.ebi.ac.uk/vol1/fastq/SRR700/001/SRR700001/SRR700001_1.fastq.gz\t"
        + "a" * 32 + "\t100\tSINGLE\tRNA-Seq\tHomo sapiens"
    )

    def respond(request):
        assert request.url.host == "www.ebi.ac.uk"
        if request.url.path.endswith("/filereport"):
            return httpx.Response(200, text=header + "\n")
        assert request.url.path.endswith("/search")
        assert "GSM900001" in request.url.params.get("query", "")
        return httpx.Response(200, text=header + "\n" + row + "\n")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_ena_read_runs(client, "PRJNA786540", ["GSM900001"])

    result = asyncio.run(run())
    assert result["sample_count"] == 1
    assert result["runs"][0]["sample_accession"] == "GSM900001"
    assert result["runs"][0]["run_accession"] == "SRR700001"




def test_ena_http_500_on_combined_alias_query_does_not_block_ncbi_recovery():
    from app.rnaseq.geo_counts import fetch_ena_read_runs

    header = (
        "study_accession\trun_accession\texperiment_accession\texperiment_alias\texperiment_title\t"
        "sample_accession\tsample_alias\tsample_title\tfastq_ftp\tfastq_md5\tfastq_bytes\t"
        "library_layout\tlibrary_strategy\tscientific_name"
    )
    ena_row = (
        "SRP700003\tSRR700003\tSRX700003\t\t\tSAMN700003\tSAMN700003\t\t"
        "ftp.sra.ebi.ac.uk/vol1/fastq/SRR700/003/SRR700003/SRR700003.fastq.gz\t"
        + "c" * 32 + "\t300\tSINGLE\tRNA-Seq\tHomo sapiens"
    )
    runinfo = (
        "Run,SampleName,SampleTitle,LibraryName,Experiment,BioSample,Sample\n"
        "SRR700003,GSM5718657,GSM5718657 sample,lib1,SRX700003,SAMN700003,SRS700003\n"
    )

    def respond(request):
        if request.url.host == "www.ebi.ac.uk":
            if request.url.path.endswith("/filereport") and request.url.params.get("accession") == "PRJNA786540":
                return httpx.Response(200, text=header + "\n")
            if request.url.path.endswith("/search"):
                return httpx.Response(500, text="ENA transient error")
            if request.url.path.endswith("/filereport"):
                return httpx.Response(200, text=header + "\n" + ena_row + "\n")
        if request.url.host == "eutils.ncbi.nlm.nih.gov":
            if request.url.path.endswith("/esearch.fcgi"):
                return httpx.Response(200, json={"esearchresult": {"idlist": ["67890"]}})
            if request.url.path.endswith("/efetch.fcgi"):
                return httpx.Response(200, text=runinfo)
        pytest.fail(f"Unexpected recovery request: {request.url}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_ena_read_runs(client, "PRJNA786540", ["GSM5718657"])

    result = asyncio.run(run())
    assert result["runs"][0]["run_accession"] == "SRR700003"
    assert result["runs"][0]["sample_accession"] == "GSM5718657"


def test_ena_sample_recovery_uses_ncbi_sra_when_ena_alias_search_is_empty():
    from app.rnaseq.geo_counts import fetch_ena_read_runs

    header = (
        "study_accession\trun_accession\texperiment_accession\texperiment_alias\texperiment_title\t"
        "sample_accession\tsample_alias\tsample_title\tfastq_ftp\tfastq_md5\tfastq_bytes\t"
        "library_layout\tlibrary_strategy\tscientific_name"
    )
    ena_row = (
        "SRP700001\tSRR700002\tSRX700002\t\t\tSAMN700002\tSAMN700002\t\t"
        "ftp.sra.ebi.ac.uk/vol1/fastq/SRR700/002/SRR700002/SRR700002.fastq.gz\t"
        + "b" * 32 + "\t200\tSINGLE\tRNA-Seq\tHomo sapiens"
    )
    runinfo = (
        "Run,SampleName,SampleTitle,LibraryName,Experiment,BioSample,Sample\n"
        "SRR700002,GSM900001,GSM900001 sample,lib1,SRX700002,SAMN700002,SRS700002\n"
    )

    def respond(request):
        if request.url.host == "www.ebi.ac.uk":
            if request.url.path.endswith("/filereport") and request.url.params.get("accession") == "PRJNA786540":
                return httpx.Response(200, text=header + "\n")
            if request.url.path.endswith("/search"):
                return httpx.Response(200, text=header + "\n")
            if request.url.path.endswith("/filereport"):
                return httpx.Response(200, text=header + "\n" + ena_row + "\n")
        if request.url.host == "eutils.ncbi.nlm.nih.gov":
            if request.url.path.endswith("/esearch.fcgi"):
                return httpx.Response(200, json={"esearchresult": {"idlist": ["12345"]}})
            if request.url.path.endswith("/efetch.fcgi"):
                return httpx.Response(200, text=runinfo)
        pytest.fail(f"Unexpected recovery request: {request.url}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_ena_read_runs(client, "PRJNA786540", ["GSM900001"])

    result = asyncio.run(run())
    assert result["runs"][0]["run_accession"] == "SRR700002"
    assert result["runs"][0]["sample_accession"] == "GSM900001"


def test_ena_run_fallback_rejects_untrusted_fastq_urls():
    from app.rnaseq.geo_counts import fetch_ena_read_runs

    payload = (
        "study_accession\trun_accession\texperiment_accession\texperiment_alias\texperiment_title\tsample_accession\tsample_alias\tsample_title\tfastq_ftp\tfastq_md5\tfastq_bytes\tlibrary_layout\tlibrary_strategy\tscientific_name\n"
        "PRJNA1483549\tSRR100001\tSRX100001\tGSM900001_r1\tRNA-seq\tSAMN100001\tGSM900001\tSensitive\tftp.sra.ebi.ac.uk/vol1/fastq/SRR100/001/SRR100001/SRR100001_1.fastq.gz;https://evil.example/SRR100001_2.fastq.gz\t" + "a" * 32 + ";" + "b" * 32 + "\t100;200\tPAIRED\tRNA-Seq\tHomo sapiens\n"
    ).encode()

    def respond(request):
        return httpx.Response(200, content=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_ena_read_runs(client, "PRJNA1483549", ["GSM900001"])

    with pytest.raises(GeoCountsError, match="untrusted or unexpected FASTQ URL"):
        asyncio.run(run())


def test_automatic_geo_prepare_returns_ena_fallback_instead_of_404_error(monkeypatch):
    from app.routers import geo_search
    from app.rnaseq.geo_counts import GeoCountsError

    series = {
        "accession": "GSE336901",
        "title": "RNA-seq FFPE response study",
        "read_projects": ["PRJNA1483549"],
        "samples": [{"accession": "GSM900001"}, {"accession": "GSM900002"}],
        "files": [{
            "name": "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz",
            "url": "https://www.ncbi.nlm.nih.gov/geo/download/?acc=GSE336901&format=file&file=GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz",
            "analysis_eligible": True,
            "scope": "series",
        }],
    }
    fallback = {
        "status": "available", "provider": "European Nucleotide Archive",
        "study_accession": "PRJNA1483549", "run_count": 2, "sample_count": 2,
        "fastq_file_count": 4, "paired_end": True, "total_fastq_bytes": 1000,
        "total_fastq_gib": 0.0, "runs": [],
    }

    async def fake_series(client, accession):
        return series

    async def unavailable_matrix(client, source_series, filename):
        raise GeoCountsError("NCBI returned 404 for GEO supplement")

    async def fake_ena(client, study_accession, expected_samples):
        assert expected_samples == ["GSM900001", "GSM900002"]
        return fallback

    monkeypatch.setattr(geo_search, "fetch_series", fake_series)
    monkeypatch.setattr(geo_search, "fetch_matrix", unavailable_matrix)
    monkeypatch.setattr(geo_search, "fetch_ena_read_runs", fake_ena)

    async def run():
        return await geo_search._prepare_automatic(geo_search.AutomaticSelection(accession="GSE336901"))

    prepared, matrix = asyncio.run(run())
    assert prepared["status"] == "raw_reads_available"
    assert prepared["analysis_status"] == "NOT_EVALUATED"
    assert prepared["raw_read_fallback"]["run_count"] == 2
    assert matrix is None
