import asyncio
import gzip

import httpx

from app.rnaseq.geo_counts import fetch_series, parse_matrix, _column_match


def test_matrix_columns_match_geo_sample_titles_with_replicate_suffixes():
    samples = [
        {"accession": "GSM100001", "title": "Control sample 1", "identity_aliases": ["donor A"]},
        {"accession": "GSM100002", "title": "Control sample 2", "identity_aliases": ["donor B"]},
    ]
    payload = (
        "gene_id,control_rep1,control_rep2\n"
        "ENSG1,10,12\n"
        "ENSG2,5,8\n"
    ).encode()

    matrix = parse_matrix(gzip.compress(payload), "counts.csv.gz", samples)

    assert matrix["matched_samples"] == ["GSM100001", "GSM100002"]
    assert [item["method"] for item in matrix["sample_mapping"]] == [
        "normalised_geo_metadata_alias", "normalised_geo_metadata_alias"
    ]


def test_matrix_columns_match_geo_source_name_and_relation_aliases():
    samples = [
        {"accession": "GSM200001", "title": "sample alpha",
         "identity_aliases": ["patient-X", "SRA: SRX900001"]},
        {"accession": "GSM200002", "title": "sample beta",
         "identity_aliases": ["patient-Y", "SRA: SRX900002"]},
    ]

    assert _column_match("patient_X", samples)["gsm"] == "GSM200001"
    assert _column_match("SRX900002", samples)["gsm"] == "GSM200002"


def test_identical_geo_aliases_remain_ambiguous_instead_of_guessing():
    samples = [
        {"accession": "GSM300001", "title": "control", "identity_aliases": ["healthy donor"]},
        {"accession": "GSM300002", "title": "control", "identity_aliases": ["healthy donor"]},
    ]

    mapping = _column_match("healthy_donor", samples)

    assert mapping["gsm"] is None
    assert mapping["status"] == "ambiguous"
    assert mapping["candidates"] == ["GSM300001", "GSM300002"]


def test_fetch_series_exposes_geo_sample_identity_aliases():
    series_soft = (
        "^SERIES = GSE123456\n"
        "!Series_title = Alias matching test\n"
        "!Series_sample_id = GSM1234561\n"
        "!Series_sample_id = GSM1234562\n"
        "!Series_supplementary_file = ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE123nnn/GSE123456/suppl/counts.csv.gz\n"
    )
    samples_soft = (
        "^SAMPLE = GSM1234561\n"
        "!Sample_title = Control sample 1\n"
        "!Sample_source_name_ch1 = donor A\n"
        "!Sample_description = healthy donor A\n"
        "!Sample_relation = SRA: SRX900001\n"
        "!Sample_characteristics_ch1 = treatment: control\n"
        "^SAMPLE = GSM1234562\n"
        "!Sample_title = Case sample 2\n"
        "!Sample_source_name_ch1 = donor B\n"
        "!Sample_description = affected donor B\n"
        "!Sample_relation = SRA: SRX900002\n"
        "!Sample_characteristics_ch1 = treatment: case\n"
    )

    def respond(request):
        if request.url.params.get("targ") == "self":
            return httpx.Response(200, text=series_soft)
        if request.url.params.get("targ") == "gsm":
            return httpx.Response(200, text=samples_soft)
        raise AssertionError(f"Unexpected GEO request: {request.url}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await fetch_series(client, "GSE123456")

    result = asyncio.run(run())
    by_id = {sample["accession"]: sample for sample in result["samples"]}
    assert "donor A" in by_id["GSM1234561"]["identity_aliases"]
    assert "healthy donor A" in by_id["GSM1234561"]["identity_aliases"]
    assert "SRA: SRX900001" in by_id["GSM1234561"]["identity_aliases"]
