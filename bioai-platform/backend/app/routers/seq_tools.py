"""Sequence-tool endpoints: one authoritative sequence library plus motif/dotplot tools."""

from __future__ import annotations

import logging
from typing import Any, Literal

import Bio
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.science.result import build_scientific_result
from app.services.http_cache import STATIC_CATALOG_HEADERS
from app.services import job_registry
from app.services.auth import get_user_id
from app.tools.sequence_utilities import (
    SequenceUtilitiesError,
    analyze_sequence,
    clean_sequence,
    complement_sequence,
    find_orfs,
    format_fasta,
    reverse_complement_sequence,
    reverse_sequence,
    transcribe_dna,
    translate_cds,
    translate_selected_frame,
)
from app.tools.motif_scanner import (
    MotifError,
    get_motif_patterns,
    list_motif_categories,
    scan_library,
    scan_pattern,
)
from app.tools.dotplot import DotPlotError, compute_dotplot
from app.tools.alignment_insights import alignment_insights

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/seq-tools", tags=["sequence-tools"])


class AnalyzeRequest(BaseModel):
    sequence: str = Field(..., min_length=1, description="Raw sequence or FASTA (DNA/RNA/protein)")
    seq_type: str = Field("auto", description="auto|dna|rna|protein — force interpretation")


class TranslationFrames(BaseModel):
    frames: dict[str, str]
    best: dict[str, Any] | None = None
    genetic_code: str | None = None
    frame_convention: str | None = None


class RestrictionSite(BaseModel):
    name: str
    recognition: str
    count: int
    positions: list[int]


class AaComposition(BaseModel):
    aa: str
    count: int
    pct: float


class AnalyzeResponse(BaseModel):
    sequence_type: str
    detected_type: str
    length: int
    gc_content: float | None = None
    molecular_weight: float | None = None
    molecular_weight_assumptions: str | None = None
    reverse_complement: str | None = None
    transcription: str | None = None
    translation: TranslationFrames | None = None
    aa_composition: list[AaComposition] | None = None
    restriction_sites: list[RestrictionSite] | None = None
    issues: list[str]


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze_sequence_endpoint(req: AnalyzeRequest, user_id: str | None = Depends(get_user_id)):
    """Legacy-shaped response backed by the same validated library as /operate."""
    try:
        result = analyze_sequence(req.sequence, req.seq_type)
    except SequenceUtilitiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    job_registry.record_completed(
        "seq_analysis", user_id,
        query_preview=f"Sequence analysis · {result.get('length', '?')} nt",
        context={"seq_type": result.get("sequence_type"), "length": result.get("length"),
                 "gc_percent": result.get("gc_percent")},
    )
    return result


class SequenceOperationRequest(BaseModel):
    sequence: str = Field(..., min_length=1)
    seq_type: str = Field("auto", description="auto|dna|rna|protein")
    operation: Literal[
        "analyze",
        "reverse_complement",
        "complement",
        "reverse",
        "transcribe",
        "translate_frame",
        "find_orfs",
        "translate_cds",
        "fasta",
    ] = "analyze"
    frame: int = Field(1, ge=-3, le=3)
    stop_at_stop: bool = False
    require_start: bool = False
    require_terminal_stop: bool = False
    min_orf_aa: int = Field(1, ge=1, le=100000)
    fasta_name: str = "sequence"
    fasta_width: int = Field(60, ge=1, le=1000)


@router.post("/operate")
async def operate_sequence(req: SequenceOperationRequest):
    """ScientificResult endpoint used by Utility Tools; no client-side biology."""
    try:
        analysis = analyze_sequence(req.sequence, req.seq_type)
        effective = analysis["sequence_type"]
        if req.frame == 0:
            raise SequenceUtilitiesError("frame cannot be 0; choose 1, 2, 3, -1, -2 or -3")

        if req.operation == "analyze":
            operation_result: Any = analysis
        elif req.operation == "reverse_complement":
            operation_result = reverse_complement_sequence(req.sequence, effective)
        elif req.operation == "complement":
            operation_result = complement_sequence(req.sequence, effective)
        elif req.operation == "reverse":
            operation_result = reverse_sequence(req.sequence, effective)
        elif req.operation == "transcribe":
            if effective != "dna":
                raise SequenceUtilitiesError("Transcription requires DNA input")
            operation_result = transcribe_dna(req.sequence)
        elif req.operation == "translate_frame":
            operation_result = translate_selected_frame(
                req.sequence,
                seq_type=effective,
                frame=req.frame,
                stop_at_stop=req.stop_at_stop,
            )
        elif req.operation == "find_orfs":
            operation_result = find_orfs(req.sequence, seq_type=effective, min_aa=req.min_orf_aa)
        elif req.operation == "translate_cds":
            operation_result = translate_cds(
                req.sequence,
                seq_type=effective,
                frame=req.frame,
                require_start=req.require_start,
                require_terminal_stop=req.require_terminal_stop,
            )
        elif req.operation == "fasta":
            operation_result = format_fasta(
                req.sequence,
                effective,
                name=req.fasta_name,
                width=req.fasta_width,
            )
        else:  # pragma: no cover - Literal guards this
            raise SequenceUtilitiesError("Unsupported sequence operation")

        parameters = {
            "seq_type": effective,
            "operation": req.operation,
            "frame": req.frame if req.operation in {"translate_frame", "translate_cds"} else None,
            "stop_at_stop": req.stop_at_stop if req.operation == "translate_frame" else None,
            "require_start": req.require_start if req.operation == "translate_cds" else None,
            "require_terminal_stop": req.require_terminal_stop if req.operation == "translate_cds" else None,
            "min_orf_aa": req.min_orf_aa if req.operation == "find_orfs" else None,
        }
        return build_scientific_result(
            status="VALID",
            method=f"sequence utility: {req.operation}",
            engine="BioNexus sequence library (Biopython-backed)",
            engine_version=Bio.__version__,
            input_payload={"sequence": req.sequence, "parameters": parameters},
            parameters=parameters,
            results={
                "operation": req.operation,
                "sequence_type": effective,
                "input_length": analysis["length"],
                "value": operation_result,
            },
            evidence_class="Deterministic computation",
            validation={
                "strict_invalid_character_rejection": True,
                "iupac_preserved": True,
                "client_side_scientific_calculation": False,
            },
            citations=[{"label": "Biopython", "url": "https://biopython.org/"}],
        )
    except SequenceUtilitiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class PatternScanRequest(BaseModel):
    sequence: str = Field(..., min_length=1, description="Protein sequence (raw or FASTA)")
    pattern: str = Field(..., min_length=1, description="PROSITE pattern, e.g. [ST]-x-[RK]")


class LibraryScanRequest(BaseModel):
    sequence: str = Field(..., min_length=1, description="Protein sequence (raw or FASTA)")
    categories: list[str] | None = Field(None, description="Optional category filter")


class MotifMatch(BaseModel):
    start: int
    end: int
    motif: str


class PatternScanResponse(BaseModel):
    sequence_type: str
    pattern: str
    regex: str
    count: int
    matches: list[MotifMatch]


class LibraryHit(BaseModel):
    name: str
    accession: str = ""
    category: str = ""
    specificity: str = "loose"
    description: str
    pattern: str
    count: int
    matches: list[MotifMatch]


class LibraryScanResponse(BaseModel):
    sequence_type: str
    length: int
    patterns_scanned: int
    motifs_found: int
    hits: list[LibraryHit]


@router.post("/motif-scan", response_model=PatternScanResponse)
async def scan_custom_pattern(req: PatternScanRequest, user_id: str | None = Depends(get_user_id)):
    try:
        result = scan_pattern(req.sequence, req.pattern)
    except MotifError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    job_registry.record_completed(
        "motif_scan", user_id,
        query_preview=f"Motif scan · {req.pattern}",
        context={"pattern": req.pattern, "match_count": result.get("count")},
    )
    return result


@router.post("/motif-library", response_model=LibraryScanResponse)
async def scan_motif_library(req: LibraryScanRequest, user_id: str | None = Depends(get_user_id)):
    try:
        result = scan_library(req.sequence, categories=req.categories)
    except MotifError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    job_registry.record_completed(
        "motif_library", user_id,
        query_preview=f"Motif library · {result.get('motifs_found', 0)} hits",
        context={"patterns_scanned": result.get("patterns_scanned"),
                 "motifs_found": result.get("motifs_found"),
                 "top_hits": [h.get("name") for h in (result.get("hits") or [])[:5]]},
    )
    return result


@router.get("/motif-library/patterns")
async def list_motif_patterns_endpoint(response: Response):
    # Static pattern library: identical for every caller, changes only with
    # a code deploy, so browsers/CDNs may cache it (see http_cache).
    response.headers.update(STATIC_CATALOG_HEADERS)
    return get_motif_patterns()


@router.get("/motif-library/categories")
async def list_motif_categories_endpoint(response: Response):
    response.headers.update(STATIC_CATALOG_HEADERS)
    return list_motif_categories()


class DotPlotRequest(BaseModel):
    seq_a: str = Field(..., min_length=1)
    seq_b: str = Field(..., min_length=1)
    window: int = Field(10, ge=1, le=200)
    stringency: int = Field(80, ge=1, le=100)
    scoring: str = Field("identity")


class DotPlotFeatures(BaseModel):
    main_diagonal_pct: float
    gaps: dict[str, int]
    off_diagonal: list[dict[str, int]]
    anti_diagonal: list[dict[str, int]]


class DotPlotResponse(BaseModel):
    sequence_type: str
    seq_a_length: int
    seq_b_length: int
    window: int
    stringency: int
    scoring: str
    scoring_used: str
    threshold: int
    total_matches: int
    dot_count: int
    downsampled: bool
    features: DotPlotFeatures
    dots: list[list[int]]


@router.post("/dotplot", response_model=DotPlotResponse)
async def run_dotplot(req: DotPlotRequest, user_id: str | None = Depends(get_user_id)):
    try:
        result = compute_dotplot(req.seq_a, req.seq_b, window=req.window, stringency=req.stringency, scoring=req.scoring)
    except DotPlotError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    job_registry.record_completed(
        "dotplot", user_id,
        query_preview=f"Dot plot · {result.get('seq_a_length', '?')}×{result.get('seq_b_length', '?')}",
        context={"scoring_used": result.get("scoring_used"),
                 "total_matches": result.get("total_matches"),
                 "dot_count": result.get("dot_count")},
    )
    return result


class AlignmentInsightsRequest(BaseModel):
    aligned_sequences: list[str] = Field(..., min_length=2, description="Already aligned sequences of equal length; gaps use '-' or '.'")
    reference_index: int = Field(0, ge=0)
    variants: list[dict[str, Any]] = Field(default_factory=list, description="Optional variants with a 1-based ungapped reference 'position'")


@router.post("/alignment-insights")
async def analyze_alignment_insights(req: AlignmentInsightsRequest):
    try:
        return alignment_insights(req.aligned_sequences, req.reference_index, req.variants)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class RestrictionMapRequest(BaseModel):
    sequence: str = Field(..., min_length=1, max_length=500000)
    enzymes: list[str] = Field(default_factory=lambda: ["EcoRI", "BamHI", "HindIII"], min_length=1, max_length=13)
    circular: bool = False


@router.post("/restriction-map")
async def restriction_map_endpoint(req: RestrictionMapRequest):
    from app.tools.restriction_map import restriction_map
    try:
        mapped = restriction_map(req.sequence, req.enzymes, req.circular)
        return build_scientific_result(
            status="VALID", method="Exact DNA restriction-site and complete-digest map",
            engine="BioNexus restriction map / Biopython enzyme definitions", engine_version=Bio.__version__,
            input_payload=req.model_dump(), parameters={"enzymes": req.enzymes, "circular": req.circular},
            results=mapped, evidence_class="Deterministic computation",
            validation={"fragment_length_conservation": mapped["fragment_total"] == mapped["length"], "experimental_digestion_validated": False},
            citations=[{"label": "Biopython Bio.Restriction", "url": mapped["provenance"]["source_url"]}],
        )
    except SequenceUtilitiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class DNAAnnotation(BaseModel):
    label: str = Field(..., min_length=1, max_length=100)
    start: int = Field(..., ge=1)
    end: int = Field(..., ge=1)
    strand: Literal[-1, 1] = 1
    type: Literal['misc_feature', 'gene', 'promoter', 'rep_origin', 'primer_bind'] = 'misc_feature'


class PrimerBindingRequest(BaseModel):
    sequence: str = Field(..., min_length=1, max_length=500000)
    forward: str = Field(..., min_length=4, max_length=1000)
    reverse: str = Field(..., min_length=4, max_length=1000)
    circular: bool = False
    min_product: int = Field(1, ge=1, le=200000)
    max_product: int = Field(200000, ge=1, le=200000)


@router.post('/primer-binding-map')
async def primer_binding_endpoint(req: PrimerBindingRequest):
    from app.tools.primer_binding import primer_binding_map
    try:
        mapped = primer_binding_map(**req.model_dump())
        return build_scientific_result(
            status='VALID', method='Exact primer binding and bounded amplicon geometry',
            engine='BioNexus exact matching / Biopython reverse complement', engine_version=Bio.__version__,
            input_payload=req.model_dump(), parameters={'circular': req.circular, 'min_product': req.min_product, 'max_product': req.max_product},
            results=mapped, evidence_class='Deterministic computation',
            validation={'exact_match_only': True, 'experimental_amplification_validated': False, 'genome_specificity_validated': False},
            citations=[{'label': 'Biopython Seq', 'url': 'https://biopython.org/wiki/Seq'}],
        )
    except SequenceUtilitiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class AnnotatedSequenceRequest(BaseModel):
    sequence: str = Field(..., min_length=1, max_length=500000)
    name: str = 'BioNexus_DNA'
    circular: bool = False
    features: list[DNAAnnotation] = Field(default_factory=list, max_length=200)
    enzymes: list[str] = Field(default_factory=list, max_length=13)


@router.post('/annotated-genbank')
async def annotated_genbank_endpoint(req: AnnotatedSequenceRequest):
    from app.tools.annotated_sequence import export_genbank
    try:
        result = export_genbank(req.sequence, req.name, req.circular, [f.model_dump() for f in req.features], req.enzymes)
        return build_scientific_result(
            status='VALID', method='User annotation and GenBank sequence exchange',
            engine='Biopython SeqIO / BioNexus coordinate validation', engine_version=Bio.__version__,
            input_payload=req.model_dump(), parameters={'name': req.name, 'circular': req.circular, 'enzymes': req.enzymes},
            results=result, evidence_class='Deterministic computation',
            validation={'annotation_coordinates_checked': True, 'biological_annotations_validated': False},
            citations=[{'label': 'Biopython SeqIO', 'url': 'https://biopython.org/wiki/SeqIO'}],
        )
    except SequenceUtilitiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class AlignmentTrimRequest(BaseModel):
    fasta: str = Field(..., min_length=1, max_length=2000000)
    molecule: Literal['dna', 'rna', 'protein'] = 'protein'
    mode: Literal['all_gap', 'any_gap', 'gap_percent'] = 'all_gap'
    gap_percent: float = Field(50, gt=0, le=100, allow_inf_nan=False)


@router.post('/alignment-trim')
async def alignment_trim_endpoint(req: AlignmentTrimRequest):
    from app.tools.alignment_trim import trim_alignment
    try:
        result = trim_alignment(req.fasta, req.molecule, req.mode, req.gap_percent)
        return build_scientific_result(
            status='VALID', method='Deterministic aligned-FASTA column filtering',
            engine='BioNexus alignment-column filter', engine_version='1.0',
            input_payload=req.model_dump(), parameters={'molecule': req.molecule, 'mode': req.mode, 'gap_percent': req.gap_percent if req.mode == 'gap_percent' else None},
            results=result, evidence_class='Deterministic computation',
            validation={'equal_width_checked': True, 'unique_ids_checked': True, 'realignment_performed': False, 'biological_inference_validated': False},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
