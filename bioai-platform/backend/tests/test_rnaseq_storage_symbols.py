"""Large-study artifact storage degradation + Entrez symbol annotation."""
import gzip

import pytest

from app.rnaseq import expression
from app.rnaseq.gene_symbols import annotate_entrez_ids, annotate_feature_rows
from app.rnaseq.phase2 import build_explanation_payload


@pytest.fixture
def stored(monkeypatch, tmp_path):
    uploads = {}
    monkeypatch.setattr(expression, "_upload_bytes",
                        lambda path, data, ct: uploads.__setitem__(path, data))
    monkeypatch.setenv("BIONEXUS_ARTIFACT_MAX_BYTES", str(1024 * 1024))
    return tmp_path, uploads


def test_oversized_svg_omitted_png_and_tables_retained(stored):
    outdir, uploads = stored
    (outdir / "volcano.svg").write_bytes(b"<svg>" + b"x" * (2 * 1024 * 1024))
    (outdir / "volcano.png").write_bytes(b"png-bytes")
    (outdir / "deseq2_all_results.tsv").write_text("gene\tpadj\n3934\t0.001\n")
    artifacts, storage = expression.store_artifacts(outdir, "user/run")
    names = {a["name"] for a in artifacts}
    assert names == {"volcano.png", "deseq2_all_results.tsv"}
    assert storage["degraded"] is True
    assert [o["name"] for o in storage["omitted_artifacts"]] == ["volcano.svg"]
    assert "PNG/PDF renditions" in storage["omitted_artifacts"][0]["reason"]


def test_oversized_tsv_gzipped_and_labelled(stored):
    outdir, uploads = stored
    payload = ("gene\tcount\n" + "3934\t12345\n" * 200_000).encode()
    assert len(payload) > 1024 * 1024
    (outdir / "normalized_counts.tsv").write_bytes(payload)
    artifacts, storage = expression.store_artifacts(outdir, "user/run")
    assert [a["name"] for a in artifacts] == ["normalized_counts.tsv.gz"]
    assert artifacts[0]["original_name"] == "normalized_counts.tsv"
    assert artifacts[0]["stored_compressed"] == "gzip"
    assert gzip.decompress(uploads["user/run/normalized_counts.tsv.gz"]) == payload
    assert storage["compressed_artifacts"][0]["name"] == "normalized_counts.tsv"


def test_upload_413_degrades_instead_of_losing_result(monkeypatch, tmp_path):
    def flaky(path, data, ct):
        if path.endswith("reproducibility_bundle.zip"):
            raise RuntimeError("413 Payload too large: The object exceeded the maximum allowed size")
    monkeypatch.setattr(expression, "_upload_bytes", flaky)
    (tmp_path / "reproducibility_bundle.zip").write_bytes(b"zip")
    (tmp_path / "analysis_summary.json").write_text("{}")
    artifacts, storage = expression.store_artifacts(tmp_path, "user/run")
    assert {a["name"] for a in artifacts} == {"analysis_summary.json"}
    assert storage["omitted_artifacts"][0]["name"] == "reproducibility_bundle.zip"


def test_non_size_upload_failure_still_aborts(monkeypatch, tmp_path):
    def broken(path, data, ct):
        raise RuntimeError("storage unavailable")
    monkeypatch.setattr(expression, "_upload_bytes", broken)
    (tmp_path / "analysis_summary.json").write_text("{}")
    with pytest.raises(RuntimeError, match="storage unavailable"):
        expression.store_artifacts(tmp_path, "user/run")


def test_symbol_mapping_mapped_unmapped_and_passthrough():
    lookup = {"3934": "LCN2"}.get
    mapping = annotate_entrez_ids(["3934", "999999999", "TP53"], lookup=lookup)
    assert mapping["3934"]["gene_symbol"] == "LCN2"
    assert mapping["3934"]["display_label"] == "LCN2 (Entrez 3934)"
    assert mapping["999999999"]["gene_symbol"] is None
    assert mapping["999999999"]["symbol_status"] == "unmapped"
    assert "unmapped" in mapping["999999999"]["display_label"]
    assert mapping["TP53"]["symbol_status"] == "not_entrez_id"


def test_feature_rows_annotated():
    rows = annotate_feature_rows(
        [{"feature": "3934", "importance_mean": 0.2}],
        lookup={"3934": "LCN2"}.get)
    assert rows[0]["gene_symbol"] == "LCN2"
    assert rows[0]["entrez_id"] == "3934"


def test_explanation_payload_prefers_symbol_keeps_entrez():
    payload = build_explanation_payload(
        accession="GSE1", summary={},
        top_genes=[{"gene": "3934", "gene_symbol": "LCN2", "entrez_id": "3934",
                    "log2_fold_change": 5.68, "padj": 1e-10, "direction": "UP"}],
        enrichment_terms=[])
    gene = payload["differential_expression"]["top_genes"][0]
    assert gene["gene"] == "LCN2"
    assert gene["entrez_id"] == "3934"
