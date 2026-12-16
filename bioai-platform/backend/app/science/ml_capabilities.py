"""Honest capability contract for ANN and explainable-AI features."""
from __future__ import annotations


def get_ml_capabilities() -> dict:
    methods = {
        "lime": {"status": "NOT_IMPLEMENTED", "scope": "Local surrogate explanations for a supported predictive model."},
        "shap": {"status": "NOT_IMPLEMENTED", "scope": "Local and global feature attribution for a supported predictive model."},
        "feature_importance": {"status": "NOT_IMPLEMENTED", "scope": "Model-specific or permutation-based global feature importance."},
        "grad_cam": {"status": "NOT_APPLICABLE_WITHOUT_IMAGE_MODEL", "scope": "Requires a compatible image-based convolutional neural network."},
    }
    return {
        "schema_version": "1.0",
        "status": "NOT_IMPLEMENTED",
        "ann": {
            "status": "NOT_IMPLEMENTED",
            "registered_models": [],
            "reason": "No trained ANN artifact with a defined task, dataset, evaluation and provenance is registered.",
        },
        "explainability": {"status": "NOT_IMPLEMENTED", "methods": methods},
        "claim_boundary": (
            "No predictive performance, clinical utility, explanation fidelity or "
            "biological-causality claim is supported by this capability record."
        ),
    }
