"""ANN + explainable-AI classification endpoint.

Accepts a user-supplied labelled feature matrix (e.g. RNA-seq samples x
features with condition labels, or compound descriptors with measured labels)
and returns held-out metrics, baseline comparisons, permutation importance and
integrated-gradients explanations inside the ScientificResult contract.

The engine refuses inputs that cannot support valid evaluation (too few
samples per class, non-finite values, single class) with a FAILED
ScientificResult instead of training anyway. No biological or clinical
validity is claimed for user-supplied data.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.science.ann_xai import (
    CITATIONS,
    ENGINE_NAME,
    ENGINE_VERSION,
    METHOD,
    AnnXaiGateError,
    run_ann_xai,
)
from app.science.result import build_scientific_result, failed_scientific_result
from app.services.auth import get_user_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ann-xai", tags=["ann-xai"])


class AnnXaiRequest(BaseModel):
    features: list[list[float]] = Field(
        ..., description="Feature matrix, one row per sample, one column per feature"
    )
    labels: list[str] = Field(..., description="Class label for each sample row")
    feature_names: list[str] = Field(..., description="Name for each feature column")
    sample_ids: list[str] | None = Field(
        None, description="Optional identifier for each sample row"
    )
    seed: int = Field(42, description="Random seed for splits, training and permutations")
    hidden_units: int = Field(32, ge=2, le=256, description="Hidden-layer width")
    max_features: int = Field(
        200, ge=1, le=20000,
        description="Maximum features retained by in-fold univariate selection",
    )


@router.post("/classify")
async def classify(
    body: AnnXaiRequest,
    user_id: str | None = Depends(get_user_id),
) -> Any:
    parameters = {
        "seed": body.seed,
        "hidden_units": body.hidden_units,
        "max_features": body.max_features,
    }
    # Hash the submitted matrix/labels as provenance, not the caller's identity.
    input_payload = {
        "features": body.features,
        "labels": body.labels,
        "feature_names": body.feature_names,
        "sample_ids": body.sample_ids,
        "parameters": parameters,
    }
    try:
        result = run_ann_xai(
            body.features,
            body.labels,
            body.feature_names,
            sample_ids=body.sample_ids,
            seed=body.seed,
            hidden_units=body.hidden_units,
            max_features=body.max_features,
        )
    except AnnXaiGateError as exc:
        failed = failed_scientific_result(
            method=METHOD,
            engine=ENGINE_NAME,
            engine_version=ENGINE_VERSION,
            input_payload=input_payload,
            reason=exc.reason,
            parameters=parameters,
            validation={"gate_details": exc.details},
            citations=CITATIONS,
        )
        return JSONResponse(status_code=422, content=failed)

    # A run that executed but carries scientific warnings (small classes,
    # ANN not beating baselines, approximate attributions) is DEGRADED, not
    # silently presented as fully VALID.
    status = "DEGRADED" if result["warnings"] else "VALID"
    return build_scientific_result(
        status=status,
        method=METHOD,
        engine=ENGINE_NAME,
        engine_version=ENGINE_VERSION,
        input_payload=input_payload,
        parameters={**parameters, **result["parameters"]},
        results=result,
        evidence_class=result["evidence_class"],
        validation=result["validation"],
        citations=CITATIONS,
    )
