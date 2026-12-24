"""Phase 1 somatic VCF -> clinical-style report (RESEARCH USE ONLY).

In-request processing only: the VCF is never stored server-side.
See docs/CLINICAL_NGS_ROADMAP.md.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.science.clinical_report import (
    DEMO_VCF,
    ClinicalReportError,
    build_report,
)
from app.services.auth import get_user_id

router = APIRouter(prefix="/api/clinical-report", tags=["clinical-report"])


class ClinicalReportRequest(BaseModel):
    vcf_text: str = Field(..., description="VCF text (targeted panel, SNV/indel)")
    tumour_type: str = Field("", max_length=120)
    sample_label: str = Field("", max_length=80,
                              description="Non-identifying label; do not enter patient identifiers")
    synthetic_demo: bool = False


@router.get("/demo-vcf")
async def demo_vcf() -> Any:
    return {"vcf_text": DEMO_VCF, "synthetic_demo": True,
            "note": "Labelled synthetic demo; invented VAF/depth, not patient data."}


@router.post("/analyze")
async def analyze(body: ClinicalReportRequest,
                  user_id: str | None = Depends(get_user_id)) -> Any:
    try:
        return await build_report(body.vcf_text, body.tumour_type.strip(),
                                  body.sample_label.strip(), body.synthetic_demo)
    except ClinicalReportError as exc:
        return JSONResponse(status_code=422, content={"error": str(exc)})
