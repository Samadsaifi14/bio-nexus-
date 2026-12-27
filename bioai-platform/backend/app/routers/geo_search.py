"""GEO Series discovery and validated raw-count import for DESeq2."""
from __future__ import annotations

import asyncio
import copy
import re
import csv
import time
import tempfile
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from app.rnaseq.expression import ExpressionParameters, RnaSeqExpressionError, execute_expression_analysis, expression_readiness
from app.rnaseq.input_contract import CountOrigin
from app.rnaseq import durable
from app.rnaseq.geo_counts import (GeoCountsError, GeoInvalidAccessionError, GeoMatrixContentError,
    GeoNotFoundError, GeoUpstreamTimeoutError, fetch_ena_read_runs, fetch_matrix, fetch_series,
    normalize_accession)
from app.rnaseq.geo_automatic import GeoNoClearComparisonError
from app.rnaseq.geo_automatic import prepare
from app.rnaseq.geo_recovery import recovery_bundle
from app.rnaseq.study_scope import classify_rnaseq_study_scope
from app.rnaseq.classifier import ClassifierGateError, build_classifier_input, check_class_counts
from app.science.ann_xai import CITATIONS as ANN_XAI_CITATIONS
from app.science.ann_xai import ENGINE_NAME as ANN_XAI_ENGINE
from app.science.ann_xai import ENGINE_VERSION as ANN_XAI_VERSION
from app.science.ann_xai import METHOD as ANN_XAI_METHOD
from app.science.ann_xai import AnnXaiGateError, run_ann_xai
from app.science.result import build_scientific_result, failed_scientific_result
from app.services.auth import require_user_id

router = APIRouter(prefix="/api/ngs/v2/geo", tags=["geo-discovery"])
BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
TECHNICAL_KEY = re.compile(r"(^|[ _-])(batch|run|lane|plate|operator|site|processing[ _-]?day|extraction[ _-]?batch|kit[ _-]?lot|flow[ _-]?cell)([ _-]|$)", re.I)
CONDITION_KEYS = {
    "condition", "treatment", "group", "disease", "disease status", "phenotype",
    "clinical status", "case control", "diagnosis", "genotype",
}


class MatrixSelection(BaseModel):
    accession: str
    filename: str


class SampleAssignment(BaseModel):
    column: str
    gsm: str
    condition: str = Field(min_length=1, max_length=100)
    experimental_unit: str = Field(min_length=1, max_length=200)


class GeoAnalysisRequest(MatrixSelection):
    origin: CountOrigin
    source_sha256: str
    assignments: list[SampleAssignment]
    reference_level: str
    test_level: str
    lfc_threshold: float = 1.0
    min_count: int = 10
    min_samples: int = 0


class AutomaticSelection(BaseModel):
    accession: str
    filename: str | None = None
    group_key: str | None = None
    source_sha256: str | None = None
    source_record_sha256: str | None = None
    require_durable: bool = False
    # Group confirmation gate: analysis/classification must not run on
    # metadata-suggested groups until the user has seen and confirmed them.
    groups_confirmed: bool = False


def _geo_url(accession: str) -> str:
    return f'https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={accession}'

# Synchronous prepare keeps a bounded deadline; the async prepare job the UI
# uses gets a generous 10-minute budget so slow NCBI retrievals for large
# studies finish instead of timing out. Polling avoids any proxy killing a
# single long-held HTTP request (frontend -> HF Space direct, no Vercel hop).
PREPARE_DEADLINE_SECONDS = 180.0
PREPARE_JOB_DEADLINE_SECONDS = 600.0
_PREPARED_CACHE: dict[tuple, tuple[float, dict, object]] = {}
_PREPARED_CACHE_TTL = 600.0

def _finding(status, accession, message, alternatives=None, **extra):
    return {'status': status, 'accession': accession, 'message': message,
            'analysis_status': 'NOT_EVALUATED',
            'geo_url': _geo_url(accession) if accession and re.fullmatch(r'GSE\d+', accession) else None,
            'alternatives': alternatives or [
                'Check the accession and try again.',
                'Upload a raw count matrix in the Counts tab instead.',
                'Open the study on NCBI GEO to inspect it.'],
            'retryable': status in {'upstream_timeout', 'upstream_error'},
            **extra}


async def _prepare_automatic_inner(selection: AutomaticSelection, progress=None):
    def stage(name):
        if progress:
            progress(name)
    stage('retrieving_study_metadata')
    async with httpx.AsyncClient(timeout=60) as client:
        series = await fetch_series(client, selection.accession)
        if series.get('workflow_issue'):
            # A real GEO Series whose assay is not RNA-seq (e.g. GSE28, a
            # 2002 yeast microarray study) is a finding, not a server error:
            # return what was found and the alternatives instead of a bare
            # 422 the UI can only show as a generic red error.
            assay = '; '.join(series.get('experiment_types') or []) or 'not recorded'
            return {
                'status': 'unsupported_assay',
                'accession': series['accession'],
                'title': series['title'],
                'assay': assay,
                'samples': len(series.get('samples') or []),
                'organisms': series.get('organisms') or [],
                'geo_url': _geo_url(series['accession']),
                'analysis_status': 'NOT_EVALUATED',
                'message': (
                    f"{series['accession']} was found on NCBI GEO, but it is not an RNA-seq study: "
                    f"GEO records its assay as \u201c{assay}\u201d. This pipeline runs DESeq2 on raw RNA-seq "
                    'gene counts, and applying it to microarray intensities or another assay would be '
                    'scientifically invalid, so no analysis was run. '
                    + series['workflow_issue']
                ),
                'alternatives': [
                    'Choose an RNA-seq Series (GEO type: Expression profiling by high throughput sequencing) for this workflow.',
                    'If you already have a raw count matrix for your comparison, upload it in the Counts tab instead.',
                    'Open the study on NCBI GEO to inspect its samples and deposited files.',
                ],
            }, None
        candidates = [f for f in series['files'] if f.get('analysis_eligible') and f.get('scope', 'series') == 'series']
        if not selection.filename:
            raw = [f for f in candidates if re.search(r'raw[._ -]*(?:gene[._ -]*)?counts?', f['name'], re.I)]
            selected = raw if raw else candidates
            if len(selected) != 1:
                return {'status': 'choose_matrix' if selected else 'no_counts', 'accession': series['accession'],
                        'title': series['title'], 'files': selected,
                        'samples': len(series.get('samples') or []),
                        'organisms': series.get('organisms') or [],
                        'assay': '; '.join(series.get('experiment_types') or []) or None,
                        'geo_url': _geo_url(series['accession']),
                        'alternatives': [] if selected else [
                            'Upload a raw count matrix for this comparison in the Counts tab.',
                            'Open advanced recovery to inspect archives or raw sequencing reads.',
                            'Open the study on NCBI GEO to inspect its samples and deposited files.',
                        ],
                        'message': 'Choose the count matrix for your comparison.' if selected else f"{series['accession']} was found on NCBI GEO, but GEO has no supported deposited raw count matrix for this study, so DESeq2 cannot run from the accession alone. Processed/normalised values are never rounded into counts."}, None
            filename = selected[0]['name']
        else:
            filename = selection.filename
            if filename not in {f['name'] for f in candidates}:
                raise GeoCountsError('Choose a deposited Series count matrix from this study.')
        stage('downloading_count_matrix')
        try:
            matrix, source = await fetch_matrix(client, series, filename)
        except GeoMatrixContentError as content_error:
            return _finding(
                'invalid_count_matrix', series['accession'],
                f"{series['accession']} was found on NCBI GEO and its deposited matrix "
                f"{filename} was retrieved, but it is not a raw integer count matrix, "
                'so DESeq2 cannot run on it and no analysis was run. ' + str(content_error),
                alternatives=[
                    'Upload a raw integer count matrix for this comparison in the Counts tab.',
                    'Open advanced recovery to inspect archives or raw sequencing reads.',
                    'Open the study on NCBI GEO to inspect its samples and deposited files.'],
                title=series['title'], filename=filename,
                samples=len(series.get('samples') or []),
                organisms=series.get('organisms') or [],
                assay='; '.join(series.get('experiment_types') or []) or None,
                files=[f for f in series['files'] if f.get('scope', 'series') == 'series'],
            ), None
        except GeoCountsError as matrix_error:
            # GEO metadata may be public while the processed-file directory is
            # absent from FTP. Discover the linked ENA reads; never invent counts.
            fallback_errors = []
            for study_accession in series.get('read_projects', []):
                if not study_accession.startswith(('PRJNA', 'PRJEB', 'PRJDB')):
                    continue
                try:
                    raw_reads = await fetch_ena_read_runs(
                        client, study_accession, [sample['accession'] for sample in series['samples']]
                    )
                    return {
                        'status': 'raw_reads_available',
                        'accession': series['accession'],
                        'title': series['title'],
                        'filename': filename,
                        'analysis_status': 'NOT_EVALUATED',
                        'message': (
                            'GEO lists a processed raw-count supplement, but NCBI returned 404 for both its file-download '
                            'endpoint and the canonical Series supplementary path. The count matrix was not retrieved. '
                            'ENA provides the original paired-end reads for every GEO sample. No count matrix was created '
                            'and no DESeq2 analysis was run. Stage the FASTQ files in the private RNA-seq input store and '
                            'use the configured nf-core/rnaseq executor to regenerate counts.'
                        ),
                        'count_matrix_issue': str(matrix_error),
                        'raw_read_fallback': raw_reads,
                        'production_workflow': {
                            'name': 'nf-core/rnaseq',
                            'revision': '3.26.0',
                            'reference_evidence': 'GEO sample records report GRCh38',
                            'execution_status': 'NOT_SUBMITTED',
                            'reason': 'FASTQ staging, persistent storage and a provisioned executor are required before launch.',
                        },
                    }, None
                except GeoCountsError as fallback_error:
                    fallback_errors.append(f'{study_accession}: {fallback_error}')
            if fallback_errors:
                raise GeoCountsError(
                    f'{matrix_error} ENA raw-read recovery also failed: ' + ' | '.join(fallback_errors)
                ) from matrix_error
            raise
    stage('preparing_comparison')
    try:
        result = prepare(series, matrix, filename, source, selection.group_key)
    except GeoNoClearComparisonError as exc:
        return _finding(
            'no_clear_comparison', series['accession'],
            f"{series['accession']} was found on NCBI GEO and a deposited raw count matrix was retrieved, "
            'but GEO metadata does not describe one clear replicated two-group comparison, so no groups '
            'were guessed and no analysis was run. ' + str(exc),
            alternatives=[
                'Inspect the sample characteristics on NCBI GEO and choose the comparison yourself in advanced analysis.',
                'Download the count matrix and upload it in the Counts tab with your own sample sheet.',
                'Open the study on NCBI GEO to inspect its samples and deposited files.'],
            title=series['title'], filename=filename,
            samples=len(series.get('samples') or []),
            organisms=series.get('organisms') or [],
            assay='; '.join(series.get('experiment_types') or []) or None,
            files=[f for f in series['files'] if f.get('scope', 'series') == 'series'],
        ), None
    return {**result, 'filename': filename, 'title': series['title'],
            'samples': result.get('samples', len(series.get('samples') or [])),
            'organisms': series.get('organisms') or [],
            'assay': '; '.join(series.get('experiment_types') or []) or None,
            'geo_url': _geo_url(series['accession'])}, matrix


async def _prepare_automatic(selection: AutomaticSelection, deadline=None, progress=None):
    normalized = normalize_accession(selection.accession)
    if not normalized:
        raise GeoInvalidAccessionError(
            'That does not look like a GEO Series accession. Enter e.g. GSE60450, '
            'or paste the NCBI GEO study URL.')
    selection = selection.model_copy(update={'accession': normalized})
    key = (normalized, selection.filename, selection.group_key)
    cached = _PREPARED_CACHE.get(key)
    if cached and cached[0] > time.monotonic():
        return copy.deepcopy(cached[1]), cached[2]
    try:
        prepared, matrix = await asyncio.wait_for(
            _prepare_automatic_inner(selection, progress),
            timeout=deadline or PREPARE_DEADLINE_SECONDS)
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise GeoUpstreamTimeoutError(
            f'NCBI GEO did not finish returning {normalized} within '
            f'{int(deadline or PREPARE_DEADLINE_SECONDS)} seconds. Large studies can be slow at NCBI; '
            'nothing was analysed. Please retry — repeat searches are cached.') from exc
    if prepared.get('status') not in {'upstream_timeout'}:
        if len(_PREPARED_CACHE) >= 4:
            _PREPARED_CACHE.pop(min(_PREPARED_CACHE, key=lambda k: _PREPARED_CACHE[k][0]), None)
        _PREPARED_CACHE[key] = (time.monotonic() + _PREPARED_CACHE_TTL,
                                copy.deepcopy(prepared), matrix)
    return prepared, matrix


@router.post('/prepare')
async def prepare_geo_analysis(selection: AutomaticSelection, request: Request):
    # Public route that re-downloads a GEO matrix per call: rate-limit per
    # client so the free backend cannot be used as a download amplifier.
    from app.rnaseq.lifecycle import QuotaError, prepare_limiter, prepare_rate_limit
    limit, window = prepare_rate_limit()
    client = request.client.host if request.client else 'unknown'
    try:
        prepare_limiter.check(client, limit, window)
    except QuotaError as exc:
        raise HTTPException(429, str(exc)) from exc
    try:
        prepared, _ = await _prepare_automatic(selection)
    except GeoCountsError as exc:
        accession = normalize_accession(selection.accession)
        status = getattr(exc, 'kind', 'geo_error')
        if status == 'geo_error':
            status = 'upstream_error'
        return _finding(status, accession or selection.accession.strip()[:80], str(exc))
    if isinstance(prepared.get('samples'), int):
        from app.rnaseq.lifecycle import max_samples
        prepared['sample_cap'] = max_samples()
        if prepared['samples'] > max_samples():
            prepared['cap_warning'] = (
                f"{prepared['samples']} samples exceeds the {max_samples()}-sample hosted "
                'DESeq2 cap, so differential expression cannot run hosted for this study. '
                'You will see this before confirming — subset the study or use the '
                'advanced local/Nextflow route.')
    return prepared


def _with_cap_warning(prepared):
    if isinstance(prepared.get('samples'), int):
        from app.rnaseq.lifecycle import max_samples
        prepared['sample_cap'] = max_samples()
        if prepared['samples'] > max_samples() and not prepared.get('cap_warning'):
            prepared['cap_warning'] = (
                f"{prepared['samples']} samples exceeds the {max_samples()}-sample hosted "
                'DESeq2 cap, so differential expression cannot run hosted for this study. '
                'You will see this before confirming — subset the study or use the '
                'advanced local/Nextflow route.')
    return prepared


# Async prepare jobs: start -> poll -> result. A single synchronous request
# held open for minutes can be killed by proxies; polling cannot, and the
# job gets a generous deadline with visible stage/elapsed progress.
_PREPARE_JOBS: dict[str, dict] = {}
_PREPARE_JOB_TTL = 1800.0
_PREPARE_JOB_MAX_RUNNING = 4


def _prune_prepare_jobs():
    now = time.monotonic()
    for job_id in [j for j, job in _PREPARE_JOBS.items()
                   if job['state'] != 'running' and now - job['finished_at'] > _PREPARE_JOB_TTL]:
        _PREPARE_JOBS.pop(job_id, None)


@router.post('/prepare/jobs')
async def start_prepare_job(selection: AutomaticSelection, request: Request):
    from app.rnaseq.lifecycle import QuotaError, prepare_limiter, prepare_rate_limit
    limit, window = prepare_rate_limit()
    client = request.client.host if request.client else 'unknown'
    try:
        prepare_limiter.check(client, limit, window)
    except QuotaError as exc:
        raise HTTPException(429, str(exc)) from exc
    _prune_prepare_jobs()
    if sum(1 for job in _PREPARE_JOBS.values() if job['state'] == 'running') >= _PREPARE_JOB_MAX_RUNNING:
        raise HTTPException(429, 'Too many GEO retrievals are already running; retry in a minute.')
    job_id = uuid.uuid4().hex
    job = {'job_id': job_id, 'state': 'running', 'stage': 'queued',
           'accession': normalize_accession(selection.accession) or selection.accession.strip()[:80],
           'started_at': time.monotonic(), 'finished_at': 0.0, 'result': None}
    _PREPARE_JOBS[job_id] = job

    async def work():
        try:
            prepared, _ = await _prepare_automatic(
                selection, deadline=PREPARE_JOB_DEADLINE_SECONDS,
                progress=lambda name: job.update(stage=name))
            job['result'] = _with_cap_warning(prepared)
        except GeoCountsError as exc:
            status = getattr(exc, 'kind', 'geo_error')
            job['result'] = _finding(
                'upstream_error' if status == 'geo_error' else status,
                job['accession'], str(exc))
        except Exception as exc:  # never leave a poller hanging
            job['result'] = _finding('upstream_error', job['accession'],
                                     f'GEO retrieval failed unexpectedly ({type(exc).__name__}). Please retry.')
        job['state'] = 'done'
        job['stage'] = 'completed'
        job['finished_at'] = time.monotonic()
        # Append-only metrics event (fail-open; no-op until the job_events
        # migration is run). Accession/status/duration only — no user data.
        try:
            from app.services.job_events import emit_job_event
            result = job.get('result') or {}
            await run_in_threadpool(
                emit_job_event, 'geo_prepare_completed',
                job_id=job_id, source='geo_search',
                payload={'accession': job['accession'],
                         'status': result.get('status'),
                         'samples': result.get('samples'),
                         'duration_seconds': round(
                             job['finished_at'] - job['started_at'], 1)})
        except Exception:
            pass

    asyncio.create_task(work())
    return {'job_id': job_id, 'state': 'running', 'stage': job['stage'],
            'accession': job['accession'], 'deadline_seconds': PREPARE_JOB_DEADLINE_SECONDS}


@router.get('/prepare/jobs/{job_id}')
async def prepare_job_status(job_id: str):
    _prune_prepare_jobs()
    job = _PREPARE_JOBS.get(job_id)
    if not job:
        raise HTTPException(404, 'Prepare job not found or expired; search again.')
    return {'job_id': job_id, 'state': job['state'], 'stage': job['stage'],
            'accession': job['accession'],
            'elapsed_seconds': round((job['finished_at'] or time.monotonic()) - job['started_at'], 1),
            'deadline_seconds': PREPARE_JOB_DEADLINE_SECONDS,
            'result': job['result']}


@router.post('/run')
async def run_geo_analysis(selection: AutomaticSelection, user_id: str = Depends(require_user_id)):
    if not selection.groups_confirmed:
        raise HTTPException(422, 'Confirm the suggested sample groups before running the analysis. '
                                 'Groups are suggested from GEO metadata and must be reviewed by you first.')
    try:
        if selection.require_durable:
            queue_status = await run_in_threadpool(durable.readiness)
            if not queue_status['available']:
                raise RnaSeqExpressionError('Live queued analysis unavailable: ' + ', '.join(queue_status['missing']))
        prepared, matrix = await _prepare_automatic(selection)
        if prepared['status'] != 'ready':
            raise GeoCountsError('Load the study and choose the indicated comparison before running.')
        from app.rnaseq.lifecycle import max_samples
        if prepared['samples'] > max_samples():
            raise GeoCountsError(
                f"Free-tier cap: {prepared['samples']} samples exceeds the {max_samples()}-sample "
                'limit for hosted DESeq2 (shown at prepare stage). Subset the study or use the advanced local/Nextflow route.')
        if not selection.source_sha256 or not selection.source_record_sha256 or selection.source_sha256 != prepared['source_sha256'] or selection.source_record_sha256 != prepared['source_record_sha256']:
            raise GeoCountsError('The GEO source or sample information changed. Load the study again before running.')
        params = ExpressionParameters(organism=prepared['organism'], reference_level=prepared['reference_level'], test_level=prepared['test_level'],
                                      covariates=tuple(prepared['covariates']), min_samples=0)
        with tempfile.TemporaryDirectory(prefix='bionexus-geo-auto-') as folder:
            counts, metadata = Path(folder) / 'counts.tsv', Path(folder) / 'metadata.tsv'
            with counts.open('w', newline='') as handle:
                writer = csv.writer(handle, delimiter='\t', lineterminator='\n')
                writer.writerow(['gene', *[row['sample'] for row in prepared['metadata']]])
                writer.writerows(matrix['rows'])
            with metadata.open('w', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(prepared['metadata'][0]), delimiter='\t', lineterminator='\n')
                writer.writeheader(); writer.writerows(prepared['metadata'])
            import time as _time
            source = {**prepared['source'], 'accession': prepared['accession'], 'filename': prepared['filename'],
                      'source_sha256': prepared['source_sha256'],
                      'source_record_sha256': prepared['source_record_sha256'], 'group_key': prepared['group_key'],
                      'design_formula': prepared.get('design_formula'), 'factors': prepared.get('factors', []),
                      'confirmation': {'groups_confirmed_by_user': True, 'confirmed_at_epoch': _time.time(),
                                       'group_key': prepared['group_key'], 'groups': prepared['groups'],
                                       'covariates': prepared['covariates'],
                                       'design_formula': prepared.get('design_formula'),
                                       'sample_table': prepared.get('sample_table', [])},
                      'execution_policy': 'user_requested_complete_analysis_with_R_design_and_QC_checks'}
            if (await run_in_threadpool(durable.readiness))['available']:
                return await run_in_threadpool(durable.enqueue, user=user_id, counts=counts, metadata=metadata,
                                              params=params, source=source, full_analysis=True)
            readiness = await run_in_threadpool(expression_readiness)
            if not readiness['available']:
                raise RnaSeqExpressionError('R analysis unavailable: ' + ', '.join(readiness['missing']))
            result = await run_in_threadpool(execute_expression_analysis, user_id=user_id, counts_path=counts,
                metadata_path=metadata, params=params, source_label='GEO-automatic', source_metadata=source, stage='full')
            return {'state': 'SUCCEEDED', 'result': result, 'execution_mode': 'hosted_R'}
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc
    except RnaSeqExpressionError as exc:
        from app.rnaseq.lifecycle import QuotaError
        raise HTTPException(429 if isinstance(exc, QuotaError) else 503 if 'unavailable' in str(exc).lower() else 422, str(exc)) from exc


@router.post('/classify')
async def classify_geo_disease(selection: AutomaticSelection, user_id: str = Depends(require_user_id)):
    """Disease/condition classifier panel for a prepared GEO count matrix.

    Uses the gated ANN+XAI engine on log-CPM expression with the
    user-confirmed group labels. Predicts the label for unseen samples from
    the same study's distribution only; not a clinical diagnosis, and
    cross-study generalisation is not established. Refusals (unconfirmed
    groups, <10 samples/class, engine gates) return a FAILED
    ScientificResult with HTTP 422 so the panel can show them as a
    first-class state.
    """
    parameters = {'accession': selection.accession, 'filename': selection.filename,
                  'group_key': selection.group_key, 'groups_confirmed': selection.groups_confirmed}

    def refused(reason: str, details: dict | None = None):
        from fastapi.responses import JSONResponse
        failed = failed_scientific_result(
            method=ANN_XAI_METHOD, engine=ANN_XAI_ENGINE, engine_version=ANN_XAI_VERSION,
            input_payload=parameters, reason=reason, parameters=parameters,
            validation={'gate_details': details or {},
                        'biological_or_clinical_validation': 'NOT_EVALUATED'},
            citations=ANN_XAI_CITATIONS)
        return JSONResponse(status_code=422, content=failed)

    if not selection.groups_confirmed:
        return refused('Confirm the suggested sample groups before training the classifier. '
                       'Groups are suggested from GEO metadata and must be reviewed by you first.')
    try:
        prepared, matrix = await _prepare_automatic(selection)
        if prepared['status'] != 'ready' or matrix is None:
            return refused('Load the study and choose the indicated comparison before classifying.')
        if not selection.source_sha256 or not selection.source_record_sha256 \
                or selection.source_sha256 != prepared['source_sha256'] \
                or selection.source_record_sha256 != prepared['source_record_sha256']:
            return refused('The GEO source or sample information changed. Load the study again before classifying.')
        labels = [row['condition'] for row in prepared['metadata']]
        sample_ids = [row['sample'] for row in prepared['metadata']]
        class_counts = check_class_counts(labels)
        prepared_input = build_classifier_input(matrix['rows'], labels)
    except ClassifierGateError as exc:
        return refused(exc.reason, exc.details)
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc
    try:
        result = await run_in_threadpool(
            run_ann_xai, prepared_input['features'], labels,
            prepared_input['feature_names'], sample_ids=sample_ids)
    except AnnXaiGateError as exc:
        return refused(exc.reason, exc.details)
    # Annotate Entrez feature IDs with NCBI gene symbols for display;
    # unmapped IDs stay labelled as IDs, never invented symbols.
    from app.rnaseq.gene_symbols import annotate_feature_rows
    explanations = result.get('explanations') or {}
    global_rows = (explanations.get('global_permutation_importance') or {}).get('features')
    if isinstance(global_rows, list) and global_rows:
        explanations['global_permutation_importance']['features'] = annotate_feature_rows(global_rows)
    for sample in (explanations.get('local_integrated_gradients') or {}).get('samples') or []:
        attributions = sample.get('attributions') or []
        sample['attributions'] = annotate_feature_rows(attributions[:25]) + attributions[25:]
    pipeline = {
        'accession': prepared['accession'], 'filename': prepared['filename'],
        'group_key': prepared['group_key'], 'reference_level': prepared['reference_level'],
        'test_level': prepared['test_level'], 'class_counts': class_counts,
        'groups_confirmed_by_user': True,
        'group_suggestion_basis': 'GEO sample characteristics (deterministic metadata grouping, user-confirmed)',
        'transform': prepared_input['transform'],
        'genes_input': prepared_input['genes_input'],
        'duplicate_gene_rows_summed': prepared_input['duplicate_gene_rows_summed'],
        'genes_removed_low_count': prepared_input['genes_removed_low_count'],
        'min_total_count': prepared_input['min_total_count'],
        'genes_used': prepared_input['genes_used'],
        'unsupervised_variance_preselection': prepared_input['unsupervised_variance_preselection'],
        'prediction_scope': ('Predicts the confirmed label for unseen samples from the same '
                             'study distribution. Not a clinical diagnosis; cross-study '
                             'generalisation is not established.'),
    }
    return build_scientific_result(
        status='DEGRADED' if result['warnings'] else 'VALID',
        method=ANN_XAI_METHOD, engine=ANN_XAI_ENGINE, engine_version=ANN_XAI_VERSION,
        input_payload={**parameters, 'source_sha256': prepared['source_sha256'],
                       'source_record_sha256': prepared['source_record_sha256']},
        parameters={**parameters, **result['parameters']},
        results={**result, 'pipeline': pipeline},
        evidence_class=result['evidence_class'],
        validation=result['validation'], citations=ANN_XAI_CITATIONS)


def _bad_geo(exc: GeoCountsError) -> HTTPException:
    return HTTPException(422, str(exc))


@router.get("/series/{accession}")
async def geo_series(accession: str):
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            return await fetch_series(client, accession)
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc


@router.post("/preview")
async def preview_geo_matrix(selection: MatrixSelection):
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            series = await fetch_series(client, selection.accession)
            matrix, source = await fetch_matrix(client, series, selection.filename)
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc
    samples = {sample["accession"]: sample for sample in series["samples"]}
    mapped_gsms = [gsm for gsm in matrix["matched_samples"] if gsm]
    mapped_samples = [samples[gsm] for gsm in mapped_gsms]
    candidates: dict[str, list[str]] = {}
    if len(mapped_samples) == len(matrix["columns"]):
        keys_by_sample = [
            {key.strip().casefold() for key in sample.get("characteristics", {})
             if key.strip().casefold() in CONDITION_KEYS}
            for sample in mapped_samples
        ]
        characteristic_keys = set.intersection(*keys_by_sample) if keys_by_sample else set()
        for key in sorted(characteristic_keys):
            values = [next((value for name, value in sample.get("characteristics", {}).items()
                            if name.strip().casefold() == key), "").strip()
                      for sample in mapped_samples]
            levels = set(values)
            if "" not in levels and len(levels) == 2 and min(values.count(level) for level in levels) >= 2:
                candidates[key] = values
    # Suggest a factor only when GEO provides one unambiguous, replicated,
    # two-level comparison. If multiple recorded factors disagree, ask the
    # analyst to choose instead of guessing which scientific question to test.
    distinct_assignments = {tuple(values) for values in candidates.values()}
    selected_key = next((key for key in sorted(candidates) if tuple(candidates[key]) in distinct_assignments), None) if len(distinct_assignments) == 1 and candidates else None
    suggested_values = candidates[selected_key] if selected_key else [""] * len(matrix["columns"])
    group_suggestion = None
    if selected_key:
        levels = list(dict.fromkeys(suggested_values))
        group_suggestion = {
            "characteristic": selected_key,
            "levels": levels,
            "counts": {level: suggested_values.count(level) for level in levels},
            "source": "GEO sample characteristics",
        }
    samples_for_ui = [
        {**sample,
         "suggested_condition": sample.get("characteristics", {}).get(selected_key)
         if selected_key else None}
        for sample in series["samples"]
    ]
    columns = []
    for index, (column, gsm, total) in enumerate(zip(matrix["columns"], matrix["matched_samples"], matrix["library_sizes"])):
        sample = samples.get(gsm or "", {})
        columns.append({"column": column, "gsm": gsm, "title": sample.get("title"),
                        "characteristics": sample.get("characteristics", {}), "library_size": total,
                        "mapping": matrix["sample_mapping"][index],
                        "suggested_condition": suggested_values[index] or None,
                        "condition_evidence": f"GEO {selected_key}: {suggested_values[index]}" if selected_key else None,
                        "experimental_unit_suggestion": gsm or None})
    return {"accession": series["accession"], "filename": selection.filename, "source_url": source,
            "source_sha256": matrix["sha256"], "genes": matrix["genes"], "annotation_columns": matrix["annotation_columns"],
            "columns": columns, "samples": samples_for_ui, "design": series["design"],
            "input_provenance": matrix["input_provenance"], "inspection_warnings": matrix["inspection_warnings"],
            "group_suggestion": group_suggestion}


@router.get("/series/{accession}/recovery")
async def download_geo_recovery(accession: str):
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            series = await fetch_series(client, accession)
        return Response(recovery_bundle(series), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{series["accession"]}_expression_recovery.zip"'})
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc


@router.post("/analyze")
async def analyze_geo_matrix(selection: GeoAnalysisRequest, user_id: str = Depends(require_user_id)):
    try:
        origin = selection.origin.check()
        async with httpx.AsyncClient(timeout=45) as client:
            series = await fetch_series(client, selection.accession)
            matrix, source = await fetch_matrix(client, series, selection.filename)
        if matrix["sha256"] != selection.source_sha256:
            raise GeoCountsError("The GEO source changed since review. Preview it again before analysis.")
        assignments = {item.column: item for item in selection.assignments}
        if len(assignments) != len(selection.assignments) or set(assignments) != set(matrix["columns"]):
            raise GeoCountsError("Review an assignment for every count column exactly once.")
        valid_gsm = {item["accession"] for item in series["samples"]}
        selected_gsm = [assignments[column].gsm for column in matrix["columns"]]
        if any(gsm not in valid_gsm for gsm in selected_gsm) or len(set(selected_gsm)) != len(selected_gsm):
            raise GeoCountsError("Each count column must map to a distinct sample from this GEO Series.")
        sample_details = {item["accession"]: item for item in series["samples"]}
        characteristics = [sample_details[gsm].get("characteristics", {}) for gsm in selected_gsm]
        technical_keys = {key for row in characteristics for key in row if TECHNICAL_KEY.search(key)}
        varying = sorted(key for key in technical_keys if len({row.get(key, "") for row in characteristics}) > 1)
        if varying:
            raise GeoCountsError(
                "GEO records varying technical variables (" + ", ".join(varying) +
                "). This two-group importer cannot adjust for them. Download the matrix and use manual upload with a reviewed metadata TSV and explicit covariates."
            )
        if selection.reference_level == selection.test_level or not selection.reference_level or not selection.test_level:
            raise GeoCountsError("Choose distinct reference and test groups.")
        groups = [assignments[column].condition for column in matrix["columns"]]
        if set(groups) != {selection.reference_level, selection.test_level}:
            raise GeoCountsError("Every sample must belong to the declared reference or test group.")
        if min(groups.count(selection.reference_level), groups.count(selection.test_level)) < 2:
            raise GeoCountsError("Each group needs at least two sample rows. Confirm biological independence from the GEO study design.")
        organisms = set(series.get("organisms", []))
        organism = "human" if organisms == {"Homo sapiens"} else "mouse" if organisms == {"Mus musculus"} else "auto"
        params = ExpressionParameters(organism=organism, reference_level=selection.reference_level, test_level=selection.test_level,
                                      lfc_threshold=selection.lfc_threshold, min_count=selection.min_count,
                                      min_samples=selection.min_samples)
        params.validate()
        with tempfile.TemporaryDirectory(prefix="bionexus-geo-") as folder:
            counts_path, metadata_path = Path(folder) / "counts.tsv", Path(folder) / "metadata.tsv"
            with counts_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
                writer.writerow(["gene", *selected_gsm])
                writer.writerows(matrix["rows"])
            with metadata_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
                writer.writerow(["sample", "condition", "experimental_unit"])
                writer.writerows((gsm, assignments[column].condition, assignments[column].experimental_unit.strip()) for column, gsm in zip(matrix["columns"], selected_gsm))
            result = await run_in_threadpool(durable.enqueue,
                user=user_id, counts=counts_path, metadata=metadata_path, params=params,
                source={**origin, "accession": series["accession"],"source_url": source, "source_sha256": matrix["sha256"],
                                 "original_columns": matrix["columns"], "mapped_samples": selected_gsm,
                                 "reviewed_conditions": groups})
        return result
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc
    except RnaSeqExpressionError as exc:
        raise HTTPException(503 if "unavailable" in str(exc).lower() else 422, str(exc)) from exc


@router.get("/search")
async def search_geo(q: str = Query(min_length=2, max_length=120)):
    query = q.strip()
    if not query:
        raise HTTPException(422, "Enter a GEO accession or search terms.")
    if re.fullmatch(r"GSE\d+", query, re.I):
        try:
            async with httpx.AsyncClient(timeout=25) as client:
                series = await fetch_series(client, query)
        except GeoCountsError as exc:
            raise _bad_geo(exc) from exc
        return {"query": query, "results": [{"accession": series["accession"], "title": series["title"],
            "summary": series["design"], "sample_count": len(series["samples"]),
            "organism": ", ".join(series.get("organisms", [])), "url": f"https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={series['accession']}"}]}
    term = f"({query}) AND gse[ETYP]"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            search = (await client.get(f"{BASE}/esearch.fcgi", params={"db": "gds", "term": term, "retmode": "json", "retmax": 20, "tool": "BioNexus"}))
            search.raise_for_status()
            ids = search.json().get("esearchresult", {}).get("idlist", [])
            if not ids:
                return {"query": query, "results": []}
            summary = await client.get(f"{BASE}/esummary.fcgi", params={"db": "gds", "id": ",".join(ids), "retmode": "json", "tool": "BioNexus"})
            summary.raise_for_status()
            records = summary.json().get("result", {})
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(502, "NCBI GEO is unavailable. Try again shortly.") from exc
    results = []
    for uid in ids:
        record = records.get(str(uid), {})
        accession = str(record.get("accession", ""))
        if not re.fullmatch(r"GSE\d+", accession, re.I):
            continue
        results.append({
            "accession": accession,
            "title": record.get("title", ""),
            "summary": str(record.get("summary", ""))[:600],
            "sample_count": record.get("n_samples"),
            "organism": record.get("taxon", ""),
            "url": f"https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={accession}",
        })
    return {"query": query, "results": results}



# --- Phase 2: grounded LLM explanation, report export, group suggestion ---
import json as _json
import logging as _logging

from app.rnaseq.phase2 import (Phase2Error, build_explanation_payload,
                              explanation_prompt, render_report_html,
                              render_report_pdf, validate_explanation,
                              validate_group_suggestion)

_phase2_log = _logging.getLogger(__name__)


class ExplainRequest(BaseModel):
    accession: str = Field(max_length=32)
    summary: dict
    top_genes: list[dict] = []
    enrichment_terms: list[dict] = []
    classifier: dict | None = None
    explanation: dict | None = None


async def _llm_json(prompt: str) -> dict | None:
    """One structured-JSON LLM call via existing LiteLLM fallback infra.

    Returns None when no provider is configured/reachable — callers turn
    that into an honest unavailable state; statistics stand alone.
    """
    from app.ai.interpreter import _get_acompletion
    from app.ai.llm_client import llm_client
    acompletion = _get_acompletion()
    if acompletion is None:
        return None
    candidates = llm_client.get_all_candidates()
    if not candidates:
        return None
    for candidate in candidates:
        try:
            response = await acompletion(
                model=candidate["model"],
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2, max_tokens=2000, timeout=60,
                api_key=candidate["api_key"])
            text = (response.choices[0].message.content or "").strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            parsed = _json.loads(text)
            if isinstance(parsed, dict):
                return {"parsed": parsed, "model": candidate["model"],
                        "provider": candidate["name"]}
        except Exception as exc:  # provider failure -> try next, then honest None
            _phase2_log.warning("Phase2 LLM provider %s failed: %s", candidate["name"], exc)
    return None


@router.post('/explain')
async def explain_geo_results(request: ExplainRequest, user_id: str = Depends(require_user_id)):
    payload = build_explanation_payload(
        accession=request.accession, summary=request.summary,
        top_genes=request.top_genes, enrichment_terms=request.enrichment_terms,
        classifier=request.classifier)
    result = await _llm_json(explanation_prompt(payload))
    if result is None:
        return {"status": "unavailable",
                "message": "AI explanation unavailable: no LLM provider is configured or reachable. "
                           "The computed statistics above stand alone.",
                "payload": payload}
    try:
        explanation = validate_explanation(result["parsed"], payload)
    except Phase2Error as exc:
        return {"status": "refused", "message": str(exc), "payload": payload}
    return {"status": "ok", "explanation": explanation,
            "model": result["model"], "provider": result["provider"],
            "payload": payload}


@router.post('/report')
async def geo_report(request: ExplainRequest, format: str = Query("html"),
                     user_id: str = Depends(require_user_id)):
    if format not in {"html", "pdf"}:
        raise HTTPException(422, "Report format must be html or pdf.")
    payload = build_explanation_payload(
        accession=request.accession, summary=request.summary,
        top_genes=request.top_genes, enrichment_terms=request.enrichment_terms,
        classifier=request.classifier)
    explanation = None
    if request.explanation:
        try:
            explanation = validate_explanation(request.explanation, payload)
        except Phase2Error:
            explanation = None  # unvalidated AI text never enters a report
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", request.accession)[:32] or "rnaseq"
    if format == "html":
        return Response(render_report_html(payload, explanation), media_type="text/html",
                        headers={"Content-Disposition": f'attachment; filename="{safe}_rnaseq_report.html"'})
    return Response(render_report_pdf(payload, explanation), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{safe}_rnaseq_report.pdf"'})


@router.post('/suggest-groups')
async def suggest_geo_groups(selection: AutomaticSelection,
                             user_id: str = Depends(require_user_id)):
    """LLM suggests control vs treatment from sample descriptions.

    Suggestion only: IDs are validated against the prepared study, and the
    existing user-confirmation gate (groups_confirmed) still applies before
    /run or /classify. Deterministic metadata grouping remains the fallback.
    """
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            series = await fetch_series(client, selection.accession)
    except GeoCountsError as exc:
        raise _bad_geo(exc) from exc
    samples = [{"accession": s["accession"], "title": s.get("title"),
                "characteristics": s.get("characteristics", {})} for s in series["samples"]]
    prompt = (
        "Suggest exactly two groups (control vs treatment) for these GEO samples. "
        "Use ONLY the sample accessions listed; assign every sample exactly once; "
        "each group needs at least two samples. Reply with JSON only: "
        "{\"groups\": [{\"name\": \"..\", \"samples\": [\"GSM..\"]}, {\"name\": \"..\", \"samples\": [\"GSM..\"]}], "
        "\"reference_level\": \"<control group name>\", \"rationale\": \"..\"}\n\n"
        + _json.dumps({"accession": series["accession"], "title": series["title"],
                       "design": series.get("design"), "samples": samples}, default=str))
    result = await _llm_json(prompt)
    if result is None:
        return {"status": "unavailable",
                "message": "LLM group suggestion unavailable; use the deterministic metadata grouping and confirm it.",
                "fallback": "deterministic_metadata_grouping"}
    try:
        suggestion = validate_group_suggestion(
            result["parsed"], [s["accession"] for s in samples])
    except Phase2Error as exc:
        return {"status": "refused", "message": str(exc),
                "fallback": "deterministic_metadata_grouping"}
    return {"status": "ok", "suggestion": suggestion,
            "model": result["model"], "provider": result["provider"],
            "confirmation_required": True}
