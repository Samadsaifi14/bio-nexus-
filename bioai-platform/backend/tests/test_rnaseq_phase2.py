import pytest

from app.rnaseq.geo_counts import ncbi_beta_count_candidates
from app.rnaseq.phase2 import (Phase2Error, build_explanation_payload,
                               render_report_html, render_report_pdf,
                               validate_explanation, validate_group_suggestion)

SUMMARY = {
    "reference_level": "control", "test_level": "disease", "design": "~ condition",
    "covariates": [], "samples": 6, "genes_input": 20000, "genes_kept": 15000,
    "genes_removed": 5000, "replicate_counts": {"control": 3, "disease": 3},
    "library_size_min": 1000000, "library_size_max": 2000000,
    "library_size_fold_range": 2.0,
    "pca_percent_variance": {"PC1": 45.5, "PC2": 20.1},
    "alpha": 0.05, "lfc_threshold": 1.0, "significant": 120, "up": 80, "down": 40,
    "enrichment": {"status": "SUCCEEDED", "database": "GO", "method": "ora",
                   "significant_terms": 5},
}
GENES = [{"gene": "TP53", "log2_fold_change": 2.5, "padj": 0.001, "direction": "UP"}]
TERMS = [{"term": "apoptotic process", "padj": 0.01, "direction": "UP"}]


def payload():
    return build_explanation_payload(accession="GSE1", summary=SUMMARY,
                                     top_genes=GENES, enrichment_terms=TERMS)


def test_payload_caps_and_flags():
    p = payload()
    assert p["differential_expression"]["top_genes"][0]["gene"] == "TP53"
    assert p["weak_design_flags"] == []
    small = dict(SUMMARY, replicate_counts={"control": 2, "disease": 2})
    p2 = build_explanation_payload(accession="GSE1", summary=small,
                                   top_genes=GENES, enrichment_terms=TERMS)
    assert any("Small group size" in f for f in p2["weak_design_flags"])


def test_explanation_validation_accepts_grounded():
    parsed = {"paragraphs": ["TP53 rose with log2 fold change 2.5 among 120 significant genes."],
              "cited_genes": ["TP53"], "cited_pathways": ["apoptotic process"],
              "limitations": ["Same-study scope."]}
    out = validate_explanation(parsed, payload())
    assert out["validation"]["status"] == "citation_validation_passed"


@pytest.mark.parametrize("parsed", [
    {"paragraphs": ["BRCA1 rose."], "cited_genes": ["BRCA1"], "cited_pathways": []},
    {"paragraphs": ["9999 genes changed."], "cited_genes": [], "cited_pathways": []},
    {"paragraphs": ["Pathway X enriched."], "cited_genes": [], "cited_pathways": ["invented pathway"]},
    {"paragraphs": ["FOXP3 drove it."], "cited_genes": [], "cited_pathways": []},
])
def test_explanation_validation_refuses_invented(parsed):
    with pytest.raises(Phase2Error):
        validate_explanation(parsed, payload())


def test_group_suggestion_validation():
    ids = ["GSM1", "GSM2", "GSM3", "GSM4"]
    ok = validate_group_suggestion(
        {"groups": [{"name": "control", "samples": ["GSM1", "GSM2"]},
                    {"name": "disease", "samples": ["GSM3", "GSM4"]}],
         "reference_level": "control"}, ids)
    assert ok["test_level"] == "disease"
    for bad in [
        {"groups": [{"name": "a", "samples": ["GSM1", "GSM9"]},
                    {"name": "b", "samples": ["GSM3", "GSM4"]}]},
        {"groups": [{"name": "a", "samples": ["GSM1", "GSM2"]},
                    {"name": "b", "samples": ["GSM2", "GSM3"]}]},
        {"groups": [{"name": "a", "samples": ["GSM1"]},
                    {"name": "b", "samples": ["GSM2", "GSM3", "GSM4"]}]},
    ]:
        with pytest.raises(Phase2Error):
            validate_group_suggestion(bad, ids)


def test_report_html_and_pdf():
    p = payload()
    html = render_report_html(p)
    assert "TP53" in html and "Not a clinical diagnosis" in html
    pdf = render_report_pdf(p)
    # conftest stubs reportlab in the light test env; real bytes verified live.
    assert isinstance(pdf, bytes)


def test_ncbi_beta_candidates():
    human = ncbi_beta_count_candidates("GSE164073", ["Homo sapiens"])
    assert human[0]["name"] == "GSE164073_raw_counts_GRCh38.p13_NCBI.tsv.gz"
    assert "/geo/rnaseq_counts/GSE164nnn/" in human[0]["url"]
    assert ncbi_beta_count_candidates("GSE1", ["Drosophila melanogaster"]) == []
