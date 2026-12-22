"""Phase-1 RNA-seq classifier panel: confirmation gate, refusals, transform."""
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.rnaseq.classifier import (
    ClassifierGateError,
    build_classifier_input,
    check_class_counts,
)
from app.routers import geo_search
from app.services.auth import require_user_id


def test_class_counts_refuses_small_classes():
    with pytest.raises(ClassifierGateError) as exc:
        check_class_counts(["control"] * 5 + ["disease"] * 5)
    assert exc.value.details["class_counts"] == {"control": 5, "disease": 5}
    assert "10" in exc.value.reason


def test_class_counts_accepts_ten_per_class():
    counts = check_class_counts(["control"] * 10 + ["disease"] * 12)
    assert counts == {"control": 10, "disease": 12}


def test_build_input_log_cpm_low_count_and_duplicates():
    labels = ["a", "b"]
    rows = [
        ["GENE1", "100", "300"],
        ["GENE1", "100", "100"],  # duplicate summed -> 200, 400
        ["LOW", "1", "2"],  # total 3 < 10 removed
        ["GENE2", "800", "600"],
    ]
    out = build_classifier_input(rows, labels)
    assert out["duplicate_gene_rows_summed"] == 1
    assert out["genes_removed_low_count"] == 1
    assert out["feature_names"] == ["GENE1", "GENE2"]
    # library sizes include LOW: 1001 and 1002
    assert out["library_sizes"] == [1001, 1002]
    expected = math.log2(200 / 1001 * 1_000_000 + 1)
    assert out["features"][0][0] == pytest.approx(expected)
    assert out["transform"] == "library-size CPM, log2(CPM + 1)"


def test_build_input_rejects_bad_rows():
    with pytest.raises(ClassifierGateError):
        build_classifier_input([["G", "x", "1"]], ["a", "b"])
    with pytest.raises(ClassifierGateError):
        build_classifier_input([["G", "1"]], ["a", "b"])


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(geo_search.router)
    app.dependency_overrides[require_user_id] = lambda: "test-user"
    return TestClient(app, raise_server_exceptions=False)


def test_run_requires_group_confirmation(client):
    response = client.post("/api/ngs/v2/geo/run", json={"accession": "GSE1"})
    assert response.status_code == 422
    assert "Confirm the suggested sample groups" in response.json()["detail"]


def test_classify_requires_group_confirmation(client):
    response = client.post("/api/ngs/v2/geo/classify", json={"accession": "GSE1"})
    assert response.status_code == 422
    body = response.json()
    assert body["status"] == "FAILED"
    assert "Confirm the suggested sample groups" in str(body)
