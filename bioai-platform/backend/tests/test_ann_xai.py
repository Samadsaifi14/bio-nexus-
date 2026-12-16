"""Tests for the gated ANN + explainable-AI engine.

All datasets here are SYNTHETIC, generated in-test with known ground truth.
They verify software/method correctness only and are not biological
validation of any kind.
"""

from __future__ import annotations

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import ann_xai as ann_xai_router
from app.science.ann_xai import (
    MLP,
    AnnXaiGateError,
    Preprocessor,
    _balanced_class_weights,
    run_ann_xai,
)


def _xor_dataset(n: int = 300, seed: int = 1):
    """Synthetic XOR: label depends nonlinearly on xor_a/xor_b only."""
    rng = np.random.default_rng(seed)
    x1 = rng.normal(size=n)
    x2 = rng.normal(size=n)
    y = ((x1 > 0) ^ (x2 > 0)).astype(int)
    X = np.column_stack([x1, x2, rng.normal(size=(n, 4))])
    names = ["xor_a", "xor_b", "noise_0", "noise_1", "noise_2", "noise_3"]
    labels = ["positive" if v else "negative" for v in y]
    return X, labels, names


def test_gradient_check():
    rng = np.random.default_rng(7)
    X = rng.normal(size=(12, 5))
    y = rng.integers(0, 3, size=12)
    model = MLP(n_features=5, n_classes=3, hidden_units=4, seed=3)
    weights = _balanced_class_weights(y, 3)
    _, grads = model.loss_and_grads(X, y, weights)
    params = [model.W1, model.b1, model.W2, model.b2]
    eps = 1e-6
    max_rel_error = 0.0
    for param, grad in zip(params, grads):
        it = np.nditer(param, flags=["multi_index"])
        while not it.finished:
            idx = it.multi_index
            original = param[idx]
            param[idx] = original + eps
            loss_plus = model.loss(X, y, weights)
            param[idx] = original - eps
            loss_minus = model.loss(X, y, weights)
            param[idx] = original
            numeric = (loss_plus - loss_minus) / (2 * eps)
            denom = max(1e-8, abs(numeric) + abs(grad[idx]))
            max_rel_error = max(max_rel_error, abs(numeric - grad[idx]) / denom)
            it.iternext()
    assert max_rel_error < 1e-5


def test_preprocessor_statistics_do_not_depend_on_test_rows():
    """Leakage guard: fitted statistics must be frozen after training fit."""
    rng = np.random.default_rng(0)
    X_train = rng.normal(size=(60, 6))
    y_train = rng.integers(0, 2, size=60)
    prep = Preprocessor(max_features=4).fit(X_train, y_train)
    mean_before = prep.mean_.copy()
    scale_before = prep.scale_.copy()
    selected_before = prep.selected_idx_.copy()

    # Transform wildly different "test" rows; nothing fitted may change, and
    # the transform must use the training statistics exactly.
    X_test = rng.normal(loc=100.0, scale=50.0, size=(10, 6))
    transformed = prep.transform(X_test)
    expected = (X_test[:, selected_before] - mean_before) / scale_before
    assert np.allclose(transformed, expected)
    assert np.array_equal(prep.mean_, mean_before)
    assert np.array_equal(prep.scale_, scale_before)
    assert np.array_equal(prep.selected_idx_, selected_before)
    # Training statistics really are the training rows' statistics.
    assert np.allclose(prep.mean_, X_train[:, selected_before].mean(axis=0))


def test_refuses_too_few_samples_per_class():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(18, 4)).tolist()  # 9 per class < minimum 10
    labels = ["a"] * 9 + ["b"] * 9
    with pytest.raises(AnnXaiGateError) as excinfo:
        run_ann_xai(X, labels, ["f0", "f1", "f2", "f3"])
    assert excinfo.value.details["class_counts"] == {"a": 9, "b": 9}


def test_refuses_single_class_and_non_finite():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(40, 3))
    with pytest.raises(AnnXaiGateError):
        run_ann_xai(X.tolist(), ["only"] * 40, ["a", "b", "c"])
    X_bad = X.copy()
    X_bad[0, 0] = np.nan
    labels = ["a"] * 20 + ["b"] * 20
    with pytest.raises(AnnXaiGateError):
        run_ann_xai(X_bad.tolist(), labels, ["a", "b", "c"])
    X_bad[0, 0] = np.inf
    with pytest.raises(AnnXaiGateError):
        run_ann_xai(X_bad.tolist(), labels, ["a", "b", "c"])


def test_synthetic_xor_learns_and_explanations_rank_signal_first():
    X, labels, names = _xor_dataset()
    result = run_ann_xai(X.tolist(), labels, names)

    held_out = result["held_out_test"]
    assert held_out["ann"]["balanced_accuracy"] > 0.75
    assert held_out["ann_beats_best_baseline_balanced_accuracy"] is True
    assert held_out["ann"]["balanced_accuracy"] > (
        held_out["nearest_centroid_baseline"]["balanced_accuracy"]
    )
    assert held_out["ann"]["roc_auc"] is not None
    assert result["cross_validation"]["ann"]["balanced_accuracy"]["mean"] > 0.7

    importance = result["explanations"]["global_permutation_importance"]["features"]
    top_two = {entry["feature"] for entry in importance[:2]}
    assert top_two == {"xor_a", "xor_b"}
    noise_importance = [
        e["importance_mean"] for e in importance if e["feature"].startswith("noise")
    ]
    signal_importance = [
        e["importance_mean"] for e in importance if e["feature"].startswith("xor")
    ]
    assert min(signal_importance) > max(noise_importance)

    ig = result["explanations"]["local_integrated_gradients"]
    assert ig["max_abs_completeness_delta"] < 0.01
    for sample in ig["samples"]:
        assert abs(
            sample["attribution_sum"] - sample["output_difference_vs_baseline"]
        ) < 0.01
        assert {a["feature"] for a in sample["attributions"]} == set(names)

    assert result["validation"]["biological_or_clinical_validation"] == "NOT_EVALUATED"


def test_reproducible_with_fixed_seed():
    X, labels, names = _xor_dataset(n=200, seed=5)
    first = run_ann_xai(X.tolist(), labels, names, seed=123)
    second = run_ann_xai(X.tolist(), labels, names, seed=123)
    assert (
        first["held_out_test"]["ann"]["balanced_accuracy"]
        == second["held_out_test"]["ann"]["balanced_accuracy"]
    )
    assert first["held_out_test"]["predictions"] == second["held_out_test"]["predictions"]


def test_constant_feature_is_excluded_and_reported():
    X, labels, names = _xor_dataset()
    X = np.column_stack([X, np.full(len(labels), 3.14)])
    result = run_ann_xai(X.tolist(), labels, names + ["constant_col"])
    assert result["data"]["excluded_constant_features"] == ["constant_col"]
    assert "constant_col" not in result["data"]["selected_features"]


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(ann_xai_router.router)
    return TestClient(app)


def test_endpoint_returns_scientific_result():
    X, labels, names = _xor_dataset()
    response = _client().post(
        "/api/ann-xai/classify",
        json={"features": X.tolist(), "labels": labels, "feature_names": names},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] in {"VALID", "DEGRADED"}
    assert body["engine"] == "bionexus-ann-xai"
    assert body["evidence_class"] == "Evidence-backed inference"
    assert body["input_sha256"] and body["output_sha256"]
    assert body["results"]["held_out_test"]["ann"]["balanced_accuracy"] > 0.75
    assert body["validation"]["biological_or_clinical_validation"] == "NOT_EVALUATED"


def test_endpoint_refuses_tiny_dataset_with_failed_result():
    rng = np.random.default_rng(0)
    response = _client().post(
        "/api/ann-xai/classify",
        json={
            "features": rng.normal(size=(10, 3)).tolist(),
            "labels": ["a"] * 5 + ["b"] * 5,
            "feature_names": ["f0", "f1", "f2"],
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["status"] == "FAILED"
    assert body["evidence_class"] == "Unsupported/insufficient evidence"
    assert "at least 10 samples" in body["validation"]["reason"]
