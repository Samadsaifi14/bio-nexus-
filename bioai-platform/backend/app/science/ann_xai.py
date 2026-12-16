"""Gated artificial neural network (ANN) classification with explainable AI.

This module trains a small multilayer perceptron (MLP) on *user-supplied
labelled tabular data* -- for example an RNA-seq sample-by-feature matrix with
condition labels, or a compound descriptor table with measured labels -- and
explains the trained model with held-out permutation importance (global) and
integrated gradients (local).

Scientific-validity contract (enforced in code, not just documented):

- At least two classes and at least ``MIN_SAMPLES_PER_CLASS`` samples in every
  class are required, so a stratified held-out test set and stratified
  cross-validation are both possible. Smaller inputs are refused with a
  structured :class:`AnnXaiGateError`; the engine never trains on tiny data
  and presents confident results.
- Every preprocessing step that learns from data (zero-variance removal,
  univariate feature selection, standardisation) is fitted on training data
  only, inside each cross-validation fold. The held-out test set never
  influences preprocessing, feature selection, or early stopping.
- Non-finite inputs (NaN/Infinity) are rejected outright rather than silently
  imputed, per the BioNexus Scientific Results Standard.
- Performance is reported on the held-out test set and by stratified
  cross-validation, and compared against majority-class and nearest-centroid
  baselines. Whether the ANN actually beats the baselines is reported
  explicitly; a model that does not beat them is flagged, not hidden.
- Explanations describe the *model*, not biology. Attributions are not causal
  evidence: correlated features share credit, and permutation importance
  understates the contribution of correlated features.

The implementation uses only NumPy (already a backend dependency): a tanh MLP
trained with Adam, class-weighted cross-entropy, L2 regularisation and
early stopping on an internal validation split carved from training data only.
No biological or clinical validity is claimed for any particular dataset;
that requires external validation on independent data, which this engine
cannot provide.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

ENGINE_NAME = "bionexus-ann-xai"
ENGINE_VERSION = "1.0.0"
METHOD = (
    "Multilayer perceptron (tanh, Adam, class-weighted cross-entropy, "
    "L2 regularisation, early stopping) with held-out permutation importance "
    "and integrated-gradients explanations"
)

MIN_SAMPLES_PER_CLASS = 10
SMALL_SAMPLE_WARNING_PER_CLASS = 20
MAX_SAMPLES = 2000
MAX_FEATURES = 20000
MAX_CELLS = 2_000_000

CITATIONS = [
    {
        "authors": "Sundararajan M, Taly A, Yan Q",
        "title": "Axiomatic Attribution for Deep Networks",
        "journal": "Proceedings of the 34th International Conference on Machine Learning (PMLR 70)",
        "year": 2017,
        "pages": "3319-3328",
        "doi": "10.48550/arXiv.1703.01365",
    },
    {
        "authors": "Breiman L",
        "title": "Random Forests",
        "journal": "Machine Learning 45",
        "year": 2001,
        "pages": "5-32",
        "doi": "10.1023/A:1010933404324",
    },
    {
        "authors": "Fisher A, Rudin C, Dominici F",
        "title": "All Models are Wrong, but Many are Useful: Learning a Variable's Importance by Studying an Entire Class of Prediction Models Simultaneously",
        "journal": "Journal of Machine Learning Research 20(177)",
        "year": 2019,
        "pages": "1-81",
        "doi": "10.48550/arXiv.1801.01489",
    },
]

LIMITATIONS = [
    "Explanations describe what the trained model used, not causal or biological mechanisms.",
    "Correlated features share attribution credit; permutation importance understates correlated features.",
    "Integrated gradients depend on the chosen baseline (training-set feature medians here).",
    "Performance estimates come from the supplied labelled data only; external/biological validation is NOT_EVALUATED.",
    "An ANN is not automatically better than simpler models; the baseline comparison in this result decides that for this dataset.",
]


class AnnXaiGateError(ValueError):
    """Structured refusal: the input cannot support a valid ANN+XAI run."""

    def __init__(self, reason: str, details: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


# --------------------------------------------------------------------------
# Preprocessing (fitted on training data only)
# --------------------------------------------------------------------------


@dataclass
class Preprocessor:
    """Zero-variance removal + univariate feature selection + standardisation.

    ``fit`` must only ever see training rows. ``transform`` applies the frozen
    training statistics to any rows, which is what makes the held-out test set
    leakage-free.
    """

    max_features: int = 200
    selected_idx_: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))
    mean_: np.ndarray = field(default_factory=lambda: np.empty(0))
    scale_: np.ndarray = field(default_factory=lambda: np.empty(0))
    median_: np.ndarray = field(default_factory=lambda: np.empty(0))
    constant_idx_: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))

    def fit(self, X: np.ndarray, y: np.ndarray) -> "Preprocessor":
        # Scale-aware constant detection: repeated non-integer values can have
        # a tiny non-zero floating-point variance (e.g. ~1e-29 for 3.14).
        spread = X.max(axis=0) - X.min(axis=0)
        tolerance = 1e-12 * np.maximum(1.0, np.abs(X.mean(axis=0)))
        self.constant_idx_ = np.flatnonzero(spread <= tolerance)
        candidates = np.flatnonzero(spread > tolerance)
        if candidates.size == 0:
            raise AnnXaiGateError(
                "All features are constant in the training data; there is no signal to learn from.",
                {"n_features": int(X.shape[1])},
            )
        k = int(min(candidates.size, self.max_features, max(5, X.shape[0])))
        if candidates.size > k:
            scores = _anova_f_scores(X[:, candidates], y)
            # Stable, deterministic ranking: score desc, then column index asc.
            order = np.lexsort((candidates, -scores))
            chosen = candidates[order[:k]]
            self.selected_idx_ = np.sort(chosen)
        else:
            self.selected_idx_ = candidates
        selected = X[:, self.selected_idx_]
        self.mean_ = selected.mean(axis=0)
        std = selected.std(axis=0)
        self.scale_ = np.where(std > 0.0, std, 1.0)
        self.median_ = np.median(selected, axis=0)
        return self

    def transform(self, X: np.ndarray) -> np.ndarray:
        return (X[:, self.selected_idx_] - self.mean_) / self.scale_

    def baseline_vector(self) -> np.ndarray:
        """Training-median reference point, in standardised selected space."""
        return (self.median_ - self.mean_) / self.scale_


def _anova_f_scores(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """One-way ANOVA F statistic per feature (training data only)."""
    classes = np.unique(y)
    grand_mean = X.mean(axis=0)
    ss_between = np.zeros(X.shape[1])
    ss_within = np.zeros(X.shape[1])
    for c in classes:
        rows = X[y == c]
        class_mean = rows.mean(axis=0)
        ss_between += rows.shape[0] * (class_mean - grand_mean) ** 2
        ss_within += ((rows - class_mean) ** 2).sum(axis=0)
    df_between = max(len(classes) - 1, 1)
    df_within = max(X.shape[0] - len(classes), 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        scores = (ss_between / df_between) / (ss_within / df_within)
    return np.where(np.isfinite(scores), scores, 0.0)


# --------------------------------------------------------------------------
# MLP
# --------------------------------------------------------------------------


class MLP:
    """Tanh multilayer perceptron for classification (NumPy only)."""

    def __init__(
        self,
        n_features: int,
        n_classes: int,
        hidden_units: int = 32,
        *,
        seed: int = 42,
        l2: float = 1e-3,
    ):
        if hidden_units < 2 or hidden_units > 256:
            raise AnnXaiGateError("hidden_units must be between 2 and 256.")
        rng = np.random.default_rng(seed)
        # Xavier/Glorot initialisation, appropriate for tanh.
        self.W1 = rng.normal(0.0, math.sqrt(2.0 / (n_features + hidden_units)),
                             size=(n_features, hidden_units))
        self.b1 = np.zeros(hidden_units)
        self.W2 = rng.normal(0.0, math.sqrt(2.0 / (hidden_units + n_classes)),
                             size=(hidden_units, n_classes))
        self.b2 = np.zeros(n_classes)
        self.l2 = float(l2)
        self.n_classes = n_classes

    def _params(self) -> list[np.ndarray]:
        return [self.W1, self.b1, self.W2, self.b2]

    def _set_params(self, params: list[np.ndarray]) -> None:
        self.W1, self.b1, self.W2, self.b2 = [p.copy() for p in params]

    def logits(self, X: np.ndarray) -> np.ndarray:
        hidden = np.tanh(X @ self.W1 + self.b1)
        return hidden @ self.W2 + self.b2

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        logits = self.logits(X)
        shifted = logits - logits.max(axis=1, keepdims=True)
        exp = np.exp(shifted)
        return exp / exp.sum(axis=1, keepdims=True)

    def predict(self, X: np.ndarray) -> np.ndarray:
        return np.argmax(self.logits(X), axis=1)

    def loss_and_grads(
        self, X: np.ndarray, y: np.ndarray, class_weights: np.ndarray
    ) -> tuple[float, list[np.ndarray]]:
        n = X.shape[0]
        pre_hidden = X @ self.W1 + self.b1
        hidden = np.tanh(pre_hidden)
        logits = hidden @ self.W2 + self.b2
        shifted = logits - logits.max(axis=1, keepdims=True)
        exp = np.exp(shifted)
        proba = exp / exp.sum(axis=1, keepdims=True)

        weights = class_weights[y]
        weight_sum = weights.sum()
        eps = 1e-12
        ce = -np.log(np.maximum(proba[np.arange(n), y], eps))
        data_loss = float(np.sum(weights * ce) / weight_sum)
        reg_loss = 0.5 * self.l2 * float(np.sum(self.W1 ** 2) + np.sum(self.W2 ** 2))
        loss = data_loss + reg_loss

        dlogits = proba.copy()
        dlogits[np.arange(n), y] -= 1.0
        dlogits *= (weights / weight_sum)[:, None]

        dW2 = hidden.T @ dlogits + self.l2 * self.W2
        db2 = dlogits.sum(axis=0)
        dhidden = dlogits @ self.W2.T
        dpre = dhidden * (1.0 - hidden ** 2)
        dW1 = X.T @ dpre + self.l2 * self.W1
        db1 = dpre.sum(axis=0)
        return loss, [dW1, db1, dW2, db2]

    def loss(self, X: np.ndarray, y: np.ndarray, class_weights: np.ndarray) -> float:
        return self.loss_and_grads(X, y, class_weights)[0]

    def input_gradient(self, x: np.ndarray, target_class: int) -> np.ndarray:
        """Analytic gradient of one class logit w.r.t. one input vector."""
        hidden = np.tanh(x @ self.W1 + self.b1)
        dhidden = self.W2[:, target_class] * (1.0 - hidden ** 2)
        return self.W1 @ dhidden

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        X_val: np.ndarray,
        y_val: np.ndarray,
        *,
        max_epochs: int = 500,
        patience: int = 60,
        learning_rate: float = 0.01,
    ) -> dict[str, Any]:
        """Full-batch Adam with early stopping on the validation split.

        The validation split must come from training data only; it is used for
        early stopping and never for reporting final performance.
        """
        class_weights = _balanced_class_weights(y, self.n_classes)
        params = self._params()
        m = [np.zeros_like(p) for p in params]
        v = [np.zeros_like(p) for p in params]
        beta1, beta2, eps = 0.9, 0.999, 1e-8

        best_val = math.inf
        best_params = [p.copy() for p in params]
        best_epoch = 0
        epochs_run = 0
        for epoch in range(1, max_epochs + 1):
            epochs_run = epoch
            _, grads = self.loss_and_grads(X, y, class_weights)
            for i in range(len(params)):
                m[i] = beta1 * m[i] + (1 - beta1) * grads[i]
                v[i] = beta2 * v[i] + (1 - beta2) * grads[i] ** 2
                m_hat = m[i] / (1 - beta1 ** epoch)
                v_hat = v[i] / (1 - beta2 ** epoch)
                params[i] -= learning_rate * m_hat / (np.sqrt(v_hat) + eps)
            self._set_params(params)
            params = self._params()

            val_loss = self.loss(X_val, y_val, class_weights)
            if not math.isfinite(val_loss):
                raise AnnXaiGateError("Training diverged (non-finite validation loss).")
            if val_loss < best_val - 1e-6:
                best_val = val_loss
                best_params = [p.copy() for p in params]
                best_epoch = epoch
            elif epoch - best_epoch >= patience:
                break
        self._set_params(best_params)
        return {
            "epochs_run": int(epochs_run),
            "best_epoch": int(best_epoch),
            "best_validation_loss": float(best_val),
            "early_stopped": bool(epochs_run < max_epochs),
        }


def _balanced_class_weights(y: np.ndarray, n_classes: int) -> np.ndarray:
    counts = np.bincount(y, minlength=n_classes).astype(float)
    counts[counts == 0] = 1.0
    return len(y) / (n_classes * counts)


# --------------------------------------------------------------------------
# Splitting and metrics
# --------------------------------------------------------------------------


def _stratified_split(
    y: np.ndarray, test_fraction: float, rng: np.random.Generator
) -> tuple[np.ndarray, np.ndarray]:
    train_idx, test_idx = [], []
    for c in np.unique(y):
        idx = np.flatnonzero(y == c)
        idx = idx[rng.permutation(len(idx))]
        n_test = int(round(len(idx) * test_fraction))
        n_test = min(max(n_test, 1), len(idx) - 1)
        test_idx.extend(idx[:n_test].tolist())
        train_idx.extend(idx[n_test:].tolist())
    return np.array(sorted(train_idx)), np.array(sorted(test_idx))


def _stratified_kfold(
    y: np.ndarray, n_splits: int, rng: np.random.Generator
) -> list[tuple[np.ndarray, np.ndarray]]:
    folds: list[list[int]] = [[] for _ in range(n_splits)]
    for c in np.unique(y):
        idx = np.flatnonzero(y == c)
        idx = idx[rng.permutation(len(idx))]
        for i, row in enumerate(idx):
            folds[i % n_splits].append(int(row))
    splits = []
    all_idx = np.arange(len(y))
    for fold in folds:
        val = np.array(sorted(fold))
        train = np.setdiff1d(all_idx, val)
        splits.append((train, val))
    return splits


def _roc_auc(y_true: np.ndarray, scores: np.ndarray) -> float | None:
    """Binary ROC-AUC via the rank (Mann-Whitney) statistic; None if undefined."""
    pos = scores[y_true == 1]
    neg = scores[y_true == 0]
    if len(pos) == 0 or len(neg) == 0:
        return None
    order = np.argsort(np.concatenate([neg, pos]), kind="mergesort")
    ranks = np.empty(len(order), dtype=float)
    sorted_scores = np.concatenate([neg, pos])[order]
    i = 0
    while i < len(sorted_scores):
        j = i
        while j + 1 < len(sorted_scores) and sorted_scores[j + 1] == sorted_scores[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    rank_pos = ranks[len(neg):].sum()
    return float((rank_pos - len(pos) * (len(pos) + 1) / 2.0) / (len(pos) * len(neg)))


def classification_metrics(
    y_true: np.ndarray, y_pred: np.ndarray, proba: np.ndarray, class_labels: list[str]
) -> dict[str, Any]:
    n_classes = len(class_labels)
    confusion = np.zeros((n_classes, n_classes), dtype=int)
    for t, p in zip(y_true, y_pred):
        confusion[t, p] += 1
    per_class = []
    recalls, f1s = [], []
    for c, label in enumerate(class_labels):
        tp = int(confusion[c, c])
        fp = int(confusion[:, c].sum() - tp)
        fn = int(confusion[c, :].sum() - tp)
        support = int(confusion[c, :].sum())
        precision = tp / (tp + fp) if tp + fp > 0 else 0.0
        recall = tp / (tp + fn) if tp + fn > 0 else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall > 0 else 0.0
        recalls.append(recall)
        f1s.append(f1)
        per_class.append({
            "label": label,
            "precision": float(precision),
            "recall": float(recall),
            "f1": float(f1),
            "support": support,
        })
    eps = 1e-12
    log_loss = float(-np.mean(np.log(np.maximum(
        proba[np.arange(len(y_true)), y_true], eps))))
    if n_classes == 2:
        auc = _roc_auc(y_true, proba[:, 1])
    else:
        aucs = []
        for c in range(n_classes):
            binary = (y_true == c).astype(int)
            value = _roc_auc(binary, proba[:, c])
            if value is not None:
                aucs.append(value)
        auc = float(np.mean(aucs)) if aucs else None
    return {
        "balanced_accuracy": float(np.mean(recalls)),
        "macro_f1": float(np.mean(f1s)),
        "accuracy": float(np.mean(y_true == y_pred)),
        "log_loss": log_loss,
        "roc_auc": auc,
        "roc_auc_note": (
            "binary ROC-AUC for the second class" if n_classes == 2
            else "macro one-vs-rest ROC-AUC"
        ) if auc is not None else "ROC-AUC undefined for this test set",
        "per_class": per_class,
        "confusion_matrix": {
            "labels": class_labels,
            "rows_true_cols_predicted": confusion.tolist(),
        },
    }


# --------------------------------------------------------------------------
# Baselines
# --------------------------------------------------------------------------


def _majority_predict(y_train: np.ndarray, n: int, n_classes: int) -> np.ndarray:
    proba = np.zeros((n, n_classes))
    proba[:, int(np.argmax(np.bincount(y_train, minlength=n_classes)))] = 1.0
    return proba


def _centroid_predict_proba(
    X_train: np.ndarray, y_train: np.ndarray, X: np.ndarray, n_classes: int
) -> np.ndarray:
    centroids = np.zeros((n_classes, X_train.shape[1]))
    for c in range(n_classes):
        rows = X_train[y_train == c]
        if len(rows):
            centroids[c] = rows.mean(axis=0)
    distances = ((X[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2)
    # Softmax over negative distances; temperature = median distance scale.
    scale = float(np.median(distances)) or 1.0
    logits = -distances / scale
    shifted = logits - logits.max(axis=1, keepdims=True)
    exp = np.exp(shifted)
    return exp / exp.sum(axis=1, keepdims=True)


# --------------------------------------------------------------------------
# Explanations
# --------------------------------------------------------------------------


def permutation_importance(
    model: MLP,
    preprocessor: Preprocessor,
    X_test_raw: np.ndarray,
    y_test: np.ndarray,
    feature_names: list[str],
    *,
    n_repeats: int = 10,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Global importance: balanced-accuracy drop when a feature is shuffled.

    Computed on held-out data only. Only features the preprocessor selected
    can influence the model; unselected features are reported separately by
    the caller, never silently assigned an importance.
    """
    rng = np.random.default_rng(seed)
    base_pred = model.predict(preprocessor.transform(X_test_raw))
    base_score = _balanced_accuracy(y_test, base_pred, model.n_classes)
    results = []
    for pos, col in enumerate(preprocessor.selected_idx_):
        drops = []
        for _ in range(n_repeats):
            shuffled = X_test_raw.copy()
            shuffled[:, col] = shuffled[rng.permutation(len(shuffled)), col]
            pred = model.predict(preprocessor.transform(shuffled))
            drops.append(base_score - _balanced_accuracy(y_test, pred, model.n_classes))
        results.append({
            "feature": feature_names[int(col)],
            "feature_index": int(col),
            "importance_mean": float(np.mean(drops)),
            "importance_sd": float(np.std(drops, ddof=1)) if n_repeats > 1 else 0.0,
            "n_repeats": int(n_repeats),
            "metric": "drop in held-out balanced accuracy",
        })
    results.sort(key=lambda r: r["importance_mean"], reverse=True)
    return results


def _balanced_accuracy(y_true: np.ndarray, y_pred: np.ndarray, n_classes: int) -> float:
    recalls = []
    for c in range(n_classes):
        support = int(np.sum(y_true == c))
        if support:
            recalls.append(float(np.mean(y_pred[y_true == c] == c)))
    return float(np.mean(recalls)) if recalls else 0.0


def integrated_gradients(
    model: MLP,
    x: np.ndarray,
    baseline: np.ndarray,
    target_class: int,
    *,
    steps: int = 50,
) -> dict[str, Any]:
    """Integrated gradients for one sample in standardised selected space.

    Uses the trapezoidal rule along the straight-line path from ``baseline``
    to ``x`` and reports the completeness check: the attributions should sum
    to ``logit(x) - logit(baseline)`` for the target class.
    """
    alphas = np.linspace(0.0, 1.0, steps + 1)
    grads = np.array([
        model.input_gradient(baseline + alpha * (x - baseline), target_class)
        for alpha in alphas
    ])
    weights = np.full(steps + 1, 1.0 / steps)
    weights[0] = weights[-1] = 0.5 / steps
    attributions = (x - baseline) * np.sum(grads * weights[:, None], axis=0)
    output_diff = float(
        model.logits(x[None, :])[0, target_class]
        - model.logits(baseline[None, :])[0, target_class]
    )
    attribution_sum = float(attributions.sum())
    return {
        "attributions": attributions,
        "attribution_sum": attribution_sum,
        "output_difference": output_diff,
        "completeness_delta": float(attribution_sum - output_diff),
        "steps": int(steps),
    }


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------


def _train_one(
    X_train_raw: np.ndarray,
    y_train: np.ndarray,
    *,
    n_classes: int,
    hidden_units: int,
    max_features: int,
    seed: int,
) -> tuple[MLP, Preprocessor, dict[str, Any]]:
    """Fit preprocessor + MLP on training rows only (early-stop split inside)."""
    rng = np.random.default_rng(seed)
    inner_train_idx, inner_val_idx = _stratified_split(y_train, 0.2, rng)
    preprocessor = Preprocessor(max_features=max_features).fit(
        X_train_raw[inner_train_idx], y_train[inner_train_idx]
    )
    model = MLP(
        n_features=len(preprocessor.selected_idx_),
        n_classes=n_classes,
        hidden_units=hidden_units,
        seed=seed,
    )
    info = model.fit(
        preprocessor.transform(X_train_raw[inner_train_idx]),
        y_train[inner_train_idx],
        preprocessor.transform(X_train_raw[inner_val_idx]),
        y_train[inner_val_idx],
    )
    info["n_train_rows"] = int(len(inner_train_idx))
    info["n_validation_rows"] = int(len(inner_val_idx))
    info["n_selected_features"] = int(len(preprocessor.selected_idx_))
    return model, preprocessor, info


def run_ann_xai(
    features: Sequence[Sequence[float]],
    labels: Sequence[Any],
    feature_names: Sequence[str],
    *,
    sample_ids: Sequence[str] | None = None,
    seed: int = 42,
    hidden_units: int = 32,
    max_features: int = 200,
    n_splits: int = 5,
    permutation_repeats: int = 10,
    ig_steps: int = 50,
    max_explained_samples: int = 50,
) -> dict[str, Any]:
    """Train, evaluate and explain an ANN on labelled tabular data.

    Returns a structured result dict (the router wraps it in the repo's
    ScientificResult contract). Raises :class:`AnnXaiGateError` when the input
    cannot support a valid run.
    """
    X = np.asarray(features, dtype=float)
    if X.ndim != 2:
        raise AnnXaiGateError("features must be a 2-D matrix (samples x features).")
    n_samples, n_features = X.shape
    if n_samples > MAX_SAMPLES or n_features > MAX_FEATURES or X.size > MAX_CELLS:
        raise AnnXaiGateError(
            "Input exceeds engine limits; subsample or pre-select features before submitting.",
            {"n_samples": int(n_samples), "n_features": int(n_features),
             "max_samples": MAX_SAMPLES, "max_features": MAX_FEATURES,
             "max_cells": MAX_CELLS},
        )
    if len(labels) != n_samples:
        raise AnnXaiGateError("labels length must match the number of samples.")
    if len(feature_names) != n_features:
        raise AnnXaiGateError("feature_names length must match the number of features.")
    if len(set(feature_names)) != n_features:
        raise AnnXaiGateError("feature_names must be unique.")
    if sample_ids is not None and len(sample_ids) != n_samples:
        raise AnnXaiGateError("sample_ids length must match the number of samples.")
    if not np.all(np.isfinite(X)):
        bad = int(np.sum(~np.isfinite(X)))
        raise AnnXaiGateError(
            "Input contains NaN or Infinity values, which are rejected rather than "
            "silently imputed. Clean or explicitly impute upstream and record how.",
            {"n_non_finite_cells": bad},
        )

    label_strings = [str(v) for v in labels]
    class_labels = sorted(set(label_strings))
    if len(class_labels) < 2:
        raise AnnXaiGateError(
            "At least two classes are required for classification.",
            {"classes_found": class_labels},
        )
    label_to_idx = {label: i for i, label in enumerate(class_labels)}
    y = np.array([label_to_idx[v] for v in label_strings], dtype=int)
    counts = {label: int(np.sum(y == i)) for i, label in enumerate(class_labels)}
    smallest = min(counts.values())
    if smallest < MIN_SAMPLES_PER_CLASS:
        raise AnnXaiGateError(
            f"Every class needs at least {MIN_SAMPLES_PER_CLASS} samples for a stratified "
            "held-out test set plus cross-validation. Training on fewer would produce "
            "unreliable metrics and explanations, so the run was refused.",
            {"class_counts": counts, "min_samples_per_class": MIN_SAMPLES_PER_CLASS},
        )
    if n_splits < 2 or n_splits > smallest:
        raise AnnXaiGateError(
            "n_splits must be at least 2 and no larger than the smallest class count.",
            {"n_splits": n_splits, "smallest_class_count": smallest},
        )

    warnings: list[str] = []
    if smallest < SMALL_SAMPLE_WARNING_PER_CLASS:
        warnings.append(
            f"Smallest class has {smallest} samples (< {SMALL_SAMPLE_WARNING_PER_CLASS}); "
            "metrics and explanations will have wide uncertainty."
        )
    if n_features > n_samples:
        warnings.append(
            f"More features ({n_features}) than samples ({n_samples}); feature selection "
            "was performed inside each training fold, but overfitting risk remains high."
        )

    rng = np.random.default_rng(seed)
    dev_idx, test_idx = _stratified_split(y, 0.2, rng)
    X_dev, y_dev = X[dev_idx], y[dev_idx]
    X_test, y_test = X[test_idx], y[test_idx]

    # --- Stratified cross-validation on the development set only. ----------
    cv_ann, cv_centroid = [], []
    for fold, (fold_train, fold_val) in enumerate(
        _stratified_kfold(y_dev, n_splits, np.random.default_rng(seed + 1))
    ):
        model, prep, _ = _train_one(
            X_dev[fold_train], y_dev[fold_train],
            n_classes=len(class_labels), hidden_units=hidden_units,
            max_features=max_features, seed=seed + 100 + fold,
        )
        X_val = prep.transform(X_dev[fold_val])
        proba = model.predict_proba(X_val)
        metrics = classification_metrics(
            y_dev[fold_val], np.argmax(proba, axis=1), proba, class_labels)
        cv_ann.append(metrics)
        centroid_proba = _centroid_predict_proba(
            prep.transform(X_dev[fold_train]), y_dev[fold_train], X_val,
            len(class_labels))
        cv_centroid.append(classification_metrics(
            y_dev[fold_val], np.argmax(centroid_proba, axis=1),
            centroid_proba, class_labels))

    def _cv_summary(folds: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {"n_splits": len(folds)}
        for key in ("balanced_accuracy", "macro_f1", "log_loss"):
            values = [f[key] for f in folds]
            out[key] = {
                "mean": float(np.mean(values)),
                "sd": float(np.std(values, ddof=1)) if len(values) > 1 else 0.0,
                "per_fold": [float(v) for v in values],
            }
        return out

    # --- Final model on the development set; test set stays untouched. -----
    model, preprocessor, train_info = _train_one(
        X_dev, y_dev, n_classes=len(class_labels),
        hidden_units=hidden_units, max_features=max_features, seed=seed,
    )
    X_test_prepared = preprocessor.transform(X_test)
    test_proba = model.predict_proba(X_test_prepared)
    test_pred = np.argmax(test_proba, axis=1)
    test_metrics = classification_metrics(y_test, test_pred, test_proba, class_labels)

    majority_proba = _majority_predict(y_dev, len(y_test), len(class_labels))
    majority_metrics = classification_metrics(
        y_test, np.argmax(majority_proba, axis=1), majority_proba, class_labels)
    centroid_proba = _centroid_predict_proba(
        preprocessor.transform(X_dev), y_dev, X_test_prepared, len(class_labels))
    centroid_metrics = classification_metrics(
        y_test, np.argmax(centroid_proba, axis=1), centroid_proba, class_labels)

    best_baseline = max(
        majority_metrics["balanced_accuracy"], centroid_metrics["balanced_accuracy"])
    beats_baseline = bool(test_metrics["balanced_accuracy"] > best_baseline)
    if not beats_baseline:
        warnings.append(
            "The ANN did not beat the best simple baseline on held-out balanced "
            "accuracy; prefer the simpler model for this dataset."
        )

    # --- Explanations -------------------------------------------------------
    global_importance = permutation_importance(
        model, preprocessor, X_test, y_test, list(feature_names),
        n_repeats=permutation_repeats, seed=seed,
    )
    baseline = preprocessor.baseline_vector()
    selected_names = [feature_names[int(i)] for i in preprocessor.selected_idx_]
    local_explanations = []
    completeness_deltas = []
    for row_pos in range(min(len(test_idx), max_explained_samples)):
        target = int(test_pred[row_pos])
        ig = integrated_gradients(
            model, X_test_prepared[row_pos], baseline, target, steps=ig_steps)
        completeness_deltas.append(abs(ig["completeness_delta"]))
        attributions = [
            {"feature": name, "attribution": float(value)}
            for name, value in zip(selected_names, ig["attributions"])
        ]
        attributions.sort(key=lambda a: abs(a["attribution"]), reverse=True)
        local_explanations.append({
            "sample_id": (
                str(sample_ids[int(test_idx[row_pos])]) if sample_ids is not None
                else f"test_row_{int(test_idx[row_pos])}"
            ),
            "true_label": class_labels[int(y_test[row_pos])],
            "predicted_label": class_labels[target],
            "predicted_probability": float(test_proba[row_pos, target]),
            "target": "predicted-class logit (pre-softmax)",
            "attributions": attributions,
            "attribution_sum": ig["attribution_sum"],
            "output_difference_vs_baseline": ig["output_difference"],
            "completeness_delta": ig["completeness_delta"],
        })
    max_completeness_delta = float(max(completeness_deltas)) if completeness_deltas else 0.0
    if max_completeness_delta > 0.05:
        warnings.append(
            "Integrated-gradients completeness delta exceeded 0.05 logit units for at "
            "least one sample; treat those attributions as approximate."
        )

    predictions = [
        {
            "sample_id": (
                str(sample_ids[int(idx)]) if sample_ids is not None
                else f"test_row_{int(idx)}"
            ),
            "true_label": class_labels[int(y_test[pos])],
            "predicted_label": class_labels[int(test_pred[pos])],
            "probabilities": {
                label: float(test_proba[pos, i])
                for i, label in enumerate(class_labels)
            },
        }
        for pos, idx in enumerate(test_idx)
    ]

    constant_names = [feature_names[int(i)] for i in preprocessor.constant_idx_]
    if constant_names:
        warnings.append(
            f"{len(constant_names)} constant feature(s) in the training data were "
            "excluded before modelling."
        )

    result = {
        "engine": ENGINE_NAME,
        "engine_version": ENGINE_VERSION,
        "method": METHOD,
        "parameters": {
            "seed": int(seed),
            "hidden_units": int(hidden_units),
            "activation": "tanh",
            "optimizer": "Adam (full-batch, lr=0.01)",
            "l2_regularisation": 1e-3,
            "class_weighting": "balanced",
            "early_stopping": "internal stratified validation split (20% of training rows)",
            "max_features": int(max_features),
            "feature_selection": "zero-variance removal + univariate ANOVA F, fitted on training rows only",
            "scaling": "standardisation with training-row mean/SD only",
            "test_fraction": 0.2,
            "cv_splits": int(n_splits),
            "permutation_repeats": int(permutation_repeats),
            "integrated_gradients_steps": int(ig_steps),
            "integrated_gradients_baseline": "training-set feature medians",
        },
        "data": {
            "n_samples": int(n_samples),
            "n_features": int(n_features),
            "classes": class_labels,
            "class_counts": counts,
            "n_development_samples": int(len(dev_idx)),
            "n_test_samples": int(len(test_idx)),
            "selected_features": selected_names,
            "n_selected_features": len(selected_names),
            "excluded_constant_features": constant_names,
            "unselected_feature_count": int(
                n_features - len(selected_names) - len(constant_names)),
        },
        "training": train_info,
        "cross_validation": {
            "ann": _cv_summary(cv_ann),
            "nearest_centroid_baseline": _cv_summary(cv_centroid),
            "note": "Cross-validation used development data only; the held-out test set was not touched.",
        },
        "held_out_test": {
            "ann": test_metrics,
            "majority_class_baseline": majority_metrics,
            "nearest_centroid_baseline": centroid_metrics,
            "ann_beats_best_baseline_balanced_accuracy": beats_baseline,
            "predictions": predictions,
        },
        "explanations": {
            "global_permutation_importance": {
                "method": "permutation importance on held-out test data",
                "features": global_importance,
                "note": (
                    "Only features selected during training can influence the model; "
                    "unselected features have no importance by construction and are "
                    "counted in data.unselected_feature_count."
                ),
            },
            "local_integrated_gradients": {
                "method": "integrated gradients (trapezoidal rule, analytic gradients)",
                "baseline": "training-set feature medians, in standardised selected-feature space",
                "attribution_units": "logit units (standardised feature space)",
                "max_abs_completeness_delta": max_completeness_delta,
                "samples": local_explanations,
            },
        },
        "warnings": warnings,
        "limitations": LIMITATIONS,
        "citations": CITATIONS,
        "evidence_class": "Evidence-backed inference",
        "validation": {
            "biological_or_clinical_validation": "NOT_EVALUATED",
            "ann_beats_best_baseline_balanced_accuracy": beats_baseline,
            "leakage_controls": (
                "preprocessing/feature selection fitted inside each CV fold and on "
                "development data only; early stopping on an internal training split; "
                "held-out test used only for final metrics and permutation importance"
            ),
        },
    }
    _assert_all_finite(result)
    return result


def _assert_all_finite(value: Any, path: str = "$") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise AnnXaiGateError(f"Non-finite value produced at {path}; result refused.")
    if isinstance(value, dict):
        for key, item in value.items():
            _assert_all_finite(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            _assert_all_finite(item, f"{path}[{i}]")
