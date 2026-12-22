"""Disease/condition classifier input preparation for GEO RNA-seq counts.

Statistics/model live in app.science.ann_xai (gated ANN + XAI). This module
only turns a deposited raw-count matrix plus user-confirmed sample labels
into the labelled feature matrix that engine accepts, recording every
transform so the result can be audited:

- duplicate gene rows are summed (counted and reported);
- low-count genes (total count below ``min_total_count``) are removed;
- counts are library-size normalised to CPM and log2(CPM + 1) transformed;
- if more than ``max_genes`` genes remain, the most variable genes by
  variance of log-CPM are kept. This pre-selection is unsupervised (labels
  are not used), so it cannot leak label information; the ANN engine then
  does its own leakage-controlled in-fold feature selection.

Prediction scope: the classifier predicts the confirmed label for unseen
samples drawn from the same study's distribution. It is not a clinical
diagnosis and cross-study generalisation is not established.
"""
from __future__ import annotations

import math
from collections import Counter

MIN_SAMPLES_PER_CLASS = 10
TRANSFORM = "library-size CPM, log2(CPM + 1)"


class ClassifierGateError(ValueError):
    """Refusal with structured details, rendered as a first-class UI state."""

    def __init__(self, reason: str, details: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


def check_class_counts(labels: list[str]) -> dict[str, int]:
    counts = dict(Counter(labels))
    if len(counts) < 2:
        raise ClassifierGateError(
            "Disease/condition classification needs two confirmed groups; "
            f"only {len(counts)} group(s) are present.",
            {"class_counts": counts, "min_samples_per_class": MIN_SAMPLES_PER_CLASS},
        )
    small = {name: n for name, n in counts.items() if n < MIN_SAMPLES_PER_CLASS}
    if small:
        detail = ", ".join(f"{name}: {n}" for name, n in sorted(counts.items()))
        raise ClassifierGateError(
            "Not enough samples to train and honestly evaluate a classifier: "
            f"{detail}. At least {MIN_SAMPLES_PER_CLASS} samples per group are "
            "required so a held-out test set exists. Differential expression "
            "can still run; no disease prediction was attempted.",
            {"class_counts": counts, "min_samples_per_class": MIN_SAMPLES_PER_CLASS},
        )
    return counts


def build_classifier_input(
    rows: list[list[str]],
    labels: list[str],
    *,
    min_total_count: int = 10,
    max_genes: int = 5000,
) -> dict:
    """rows: [gene, count_for_sample_1, ...] aligned with labels order."""
    n_samples = len(labels)
    aggregated: dict[str, list[float]] = {}
    duplicate_genes = 0
    for row in rows:
        if len(row) != n_samples + 1:
            raise ClassifierGateError(
                "Count matrix row width does not match the confirmed samples."
            )
        gene = str(row[0]).strip()
        if not gene:
            continue
        try:
            values = [float(v) for v in row[1:]]
        except (TypeError, ValueError) as exc:
            raise ClassifierGateError(f"Non-numeric count for gene {gene!r}.") from exc
        if any(not math.isfinite(v) or v < 0 for v in values):
            raise ClassifierGateError(f"Invalid count for gene {gene!r}.")
        if gene in aggregated:
            duplicate_genes += 1
            aggregated[gene] = [a + b for a, b in zip(aggregated[gene], values)]
        else:
            aggregated[gene] = values
    if not aggregated:
        raise ClassifierGateError("Count matrix contains no gene rows.")

    library_sizes = [sum(values[i] for values in aggregated.values()) for i in range(n_samples)]
    if any(size <= 0 for size in library_sizes):
        raise ClassifierGateError("A confirmed sample has a zero library size.")

    kept: list[tuple[str, list[float]]] = []
    removed_low = 0
    for gene, values in aggregated.items():
        if sum(values) < min_total_count:
            removed_low += 1
            continue
        log_cpm = [
            math.log2(values[i] / library_sizes[i] * 1_000_000 + 1)
            for i in range(n_samples)
        ]
        kept.append((gene, log_cpm))
    if not kept:
        raise ClassifierGateError(
            f"No genes pass the low-count filter (total count >= {min_total_count})."
        )

    preselected = False
    if len(kept) > max_genes:
        preselected = True

        def variance(values: list[float]) -> float:
            mean = sum(values) / len(values)
            return sum((v - mean) ** 2 for v in values) / len(values)

        kept = sorted(kept, key=lambda item: variance(item[1]), reverse=True)[:max_genes]
        kept.sort(key=lambda item: item[0])

    feature_names = [gene for gene, _ in kept]
    features = [[kept[g][1][s] for g in range(len(kept))] for s in range(n_samples)]
    return {
        "features": features,
        "feature_names": feature_names,
        "transform": TRANSFORM,
        "genes_input": len(aggregated),
        "duplicate_gene_rows_summed": duplicate_genes,
        "genes_removed_low_count": removed_low,
        "min_total_count": min_total_count,
        "genes_used": len(kept),
        "max_genes": max_genes,
        "unsupervised_variance_preselection": preselected,
        "library_sizes": [int(size) for size in library_sizes],
    }
