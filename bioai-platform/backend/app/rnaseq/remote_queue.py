"""Postgres-leased expression queue with private durable inputs/checkpoints.

Local directories are disposable caches. A claim can run after an API/Space
restart because all authoritative inputs and QC checkpoints are remote.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import logging
import re
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from app.rnaseq.expression import (BUCKET, R_SCRIPT, ExpressionParameters,
    RnaSeqExpressionError, _ensure_bucket, _safe_user_key, _upload_bytes,
    execute_expression_analysis, expression_readiness, get_supabase, load_manifest, sha256_file)

logger = logging.getLogger(__name__)
TABLE = 'rnaseq_expression_queue'
WORKERS = 'rnaseq_expression_workers'
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120


def _owner(user: str) -> str:
    return hashlib.sha256(user.encode()).hexdigest()


def _id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise FileNotFoundError('Expression job not found') from exc


def _name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,150}', value) or value in ('.','..'):
        raise RnaSeqExpressionError('Invalid retained input filename')
    return value


def _prefix(user: str, job_id: str) -> str:
    return f'{_safe_user_key(user)}/queued/{_id(job_id)}'


_CANCEL_EVENTS: dict[str, threading.Event] = {}


def _delete_prefix(prefix: str, known_names=()) -> None:
    """Best-effort removal of every object under a job/result prefix."""
    storage = get_supabase().storage.from_(BUCKET)
    names = set(known_names)
    lister = getattr(storage, 'list', None)
    if callable(lister):
        try:
            for entry in lister(prefix) or []:
                name = entry.get('name') if isinstance(entry, dict) else getattr(entry, 'name', None)
                if name:
                    names.add(name)
        except Exception:
            logger.warning('Could not list expired RNA-seq prefix for deletion')
    if names:
        try:
            storage.remove([f'{prefix}/{name}' for name in sorted(names)])
        except Exception:
            logger.warning('Could not delete expired RNA-seq objects')


def _rows(query) -> list[dict]:
    result = query.execute()
    if not isinstance(result.data, list):
        raise RnaSeqExpressionError('Durable expression database returned an invalid response')
    return result.data


def _owned(job_id: str, user: str) -> dict:
    rows = _rows(get_supabase().table(TABLE).select('*').eq('id', _id(job_id)).eq('owner', _owner(user)).limit(1))
    if not rows:
        raise FileNotFoundError('Expression job not found')
    return rows[0]


def _download(prefix: str, name: str, expected: str) -> bytes:
    body = get_supabase().storage.from_(BUCKET).download(f'{prefix}/{_name(name)}')
    if not isinstance(body, bytes) or hashlib.sha256(body).hexdigest() != expected:
        raise RnaSeqExpressionError('Retained input/checkpoint checksum mismatch')
    return body


def storage_ready() -> None:
    _rows(get_supabase().table(TABLE).select('id').limit(1))
    buckets = get_supabase().storage.list_buckets() or []
    bucket = next((b for b in buckets if (b.get('name') if isinstance(b, dict) else getattr(b,'name',None)) == BUCKET), None)
    if bucket is None:
        _ensure_bucket()
        buckets = get_supabase().storage.list_buckets() or []
        bucket = next((b for b in buckets if (b.get('name') if isinstance(b, dict) else getattr(b,'name',None)) == BUCKET), None)
        if bucket is None:
            raise RnaSeqExpressionError('Private RNA-seq artifact bucket is unavailable')
    public = bucket.get('public') if isinstance(bucket, dict) else getattr(bucket,'public',None)
    if public is not False:
        raise RnaSeqExpressionError('RNA-seq artifact bucket must be confirmed private')


def readiness(salmon: bool = False) -> dict:
    result = expression_readiness(salmon)
    result['storage_backend'] = 'supabase'
    try:
        storage_ready()
        active = _rows(get_supabase().table(WORKERS).select('id').gt('heartbeat',time.time()-30).limit(1))
        if not active:
            result['missing'].append('dedicated expression worker heartbeat')
    except Exception as exc:
        result['missing'].append(f'Durable expression database/private storage unavailable ({type(exc).__name__}); apply the expression queue migration')
    result['available'] = not result['missing']
    return result


def enqueue(user: str, counts: Path, metadata: Path, params: ExpressionParameters,
            source: dict, *, input_kind: str = 'raw_counts', extras: dict[str,bytes] | None = None,
            full_analysis: bool = False) -> dict:
    ready = readiness(input_kind == 'salmon')
    if not ready['available']:
        raise RnaSeqExpressionError('Durable execution unavailable: ' + ', '.join(ready['missing']))
    params.validate()
    from app.rnaseq.lifecycle import ACTIVE_STATES, check_quotas, max_queue_depth
    owner_rows = _rows(get_supabase().table(TABLE).select('state,created')
                       .eq('owner', _owner(user)).gt('created', time.time() - 86400).limit(500))
    depth = sum(len(_rows(get_supabase().table(TABLE).select('id').eq('state', state)
                          .limit(max_queue_depth() + 1))) for state in ACTIVE_STATES)
    check_quotas(owner_active=sum(r.get('state') in ACTIVE_STATES for r in owner_rows),
                 owner_last_day=len(owner_rows), queue_depth=depth)
    job_id = str(uuid.uuid4()); prefix = _prefix(user,job_id)
    files = {'counts.tsv':counts.read_bytes(), 'metadata.tsv':metadata.read_bytes()}
    for name, body in (extras or {}).items():
        _name(name)
        if name in files:
            raise RnaSeqExpressionError('Extra inputs cannot replace the count or metadata matrix')
        files[name] = body
    uploaded = []
    try:
        for name, body in files.items():
            path = f'{prefix}/{name}'; _upload_bytes(path,body,'application/octet-stream'); uploaded.append(path)
        from app.rnaseq.lifecycle import queued_input_ttl_seconds
        payload = {'params':asdict(params),'source':source,'input_kind':input_kind,
                   'checksums':{n:hashlib.sha256(b).hexdigest() for n,b in files.items()},
                   'engine_sha256':sha256_file(R_SCRIPT),
                   'expires_at':time.time() + queued_input_ttl_seconds()}
        now=time.time()
        _rows(get_supabase().table(TABLE).insert({'id':job_id,'owner':_owner(user),'user_id':user,
            'state':'QUEUED','phase':'full' if full_analysis else 'qc','payload':payload,
            'created':now,'updated':now}))
    except Exception:
        # Unique new job prefix only; no existing user results can be removed here.
        if uploaded:
            try: get_supabase().storage.from_(BUCKET).remove(uploaded)
            except Exception: logger.warning('Unpublished expression inputs could not be cleaned up')
        raise
    return {'job_id':job_id,'state':'QUEUED','expires_at':payload['expires_at']}


def _monitor(row: dict) -> dict:
    from app.rnaseq.durable import _monitor as monitor
    return monitor(row)


def status(job_id: str, user: str) -> dict:
    from app.rnaseq.lifecycle import is_expired, recorded_expiry, retention_notice
    row=_owned(job_id,user); result=row.get('result')
    expiry = recorded_expiry(row)
    if is_expired(row) and row['state'] not in ('QUEUED','RUNNING'):
        return {'job_id':row['id'],'state':'EXPIRED','phase':row['phase'],'attempts':row['attempts'],
                'error':'Temporary result expired and was deleted.','result':None,
                'progress':[],'expires_at':expiry,'retention_notice':retention_notice(expiry),
                **_monitor(row)}
    if result:
        try:
            result={**load_manifest(user,result['run_id']),
                    **({'checkpoint_sha256':result['checkpoint_sha256']} if result.get('checkpoint_sha256') else {})}
            expiry = expiry or __import__('app.rnaseq.lifecycle', fromlist=['parse_iso']).parse_iso(result.get('expires_at'))
        except RnaSeqExpressionError as exc:
            if 'expired' in str(exc):
                return {'job_id':row['id'],'state':'EXPIRED','phase':row['phase'],
                        'attempts':row['attempts'],'error':str(exc),'result':None,'progress':[],
                        'expires_at':expiry,'retention_notice':retention_notice(expiry),**_monitor(row)}
            raise
    return {'job_id':row['id'],'state':row['state'],'phase':row['phase'],'attempts':row['attempts'],
            'error':row.get('error'),'result':result,'progress':row.get('progress') or [],
            'expires_at':expiry,'retention_notice':retention_notice(expiry),**_monitor(row)}


def list_jobs(user: str, limit: int = 50) -> dict:
    if not 1 <= limit <= 100:
        raise RnaSeqExpressionError('Job list limit must be between 1 and 100')
    rows=_rows(get_supabase().table(TABLE).select('*').eq('owner',_owner(user)).order('created',desc=True).limit(limit))
    from app.rnaseq.lifecycle import is_expired, recorded_expiry
    return {'jobs':[{'job_id':r['id'],
                     'state':'EXPIRED' if is_expired(r) and r['state'] not in ('QUEUED','RUNNING') else r['state'],
                     'phase':r['phase'],'attempts':r['attempts'],
                     'error':r.get('error'),'expires_at':recorded_expiry(r),**_monitor(r)} for r in rows]}


def cancel(job_id: str, user: str) -> dict:
    row=_owned(job_id,user)
    if row['state']=='CANCELLED': return {'job_id':row['id'],'state':'CANCELLED'}
    if row['state']=='RUNNING':
        payload={**(row.get('payload') or {}),'cancel_requested':True}
        changed=_rows(get_supabase().table(TABLE).update({'payload':payload,'updated':time.time()})
                      .eq('id',row['id']).eq('owner',_owner(user)).eq('state','RUNNING'))
        if not changed: raise RnaSeqExpressionError('Job state changed; reload before cancelling')
        event=_CANCEL_EVENTS.get(row['id'])
        if event: event.set()
        return {'job_id':row['id'],'state':'CANCELLING',
                'message':'Cancellation requested; the running R process is being stopped.'}
    if row['state'] not in ('QUEUED','QC_REVIEW'):
        raise RnaSeqExpressionError('Only queued, QC-review or running jobs can be cancelled')
    changed=_rows(get_supabase().table(TABLE).update({'state':'CANCELLED','lease':None,'updated':time.time()}).eq('id',row['id']).eq('owner',_owner(user)).eq('state',row['state']))
    if not changed: raise RnaSeqExpressionError('Job state changed; reload before cancelling')
    _delete_prefix(_prefix(user,row['id']), (row.get('payload') or {}).get('checksums', {}))
    return {'job_id':row['id'],'state':'CANCELLED'}

def approve(job_id: str, user: str, checkpoint_sha256: str) -> dict:
    row=_owned(job_id,user)
    if row['state']!='QC_REVIEW': raise RnaSeqExpressionError('This job is not awaiting QC review')
    result=row['result']; recorded=result['checkpoint_sha256']
    if checkpoint_sha256!=recorded: raise RnaSeqExpressionError('QC checkpoint changed; inference cannot proceed')
    _download(_prefix(user,row['id']),result['checkpoint_file'],recorded)
    payload={**row['payload'],'qc_review':{'checkpoint_sha256':recorded,'checkpoint_file':result['checkpoint_file'],
              'qc_run_id':result['run_id'],'reviewed_at':time.time()}}
    changed=_rows(get_supabase().table(TABLE).update({'state':'QUEUED','phase':'infer','attempts':0,
        'payload':payload,'updated':time.time(),'progress':[]}).eq('id',row['id']).eq('owner',_owner(user)).eq('state','QC_REVIEW').eq('updated',row['updated']))
    if not changed: raise RnaSeqExpressionError('QC review changed; reload before approval')
    return {'job_id':row['id'],'state':'QUEUED'}


def claim(worker_id: str) -> dict | None:
    rows=_rows(get_supabase().rpc('claim_rnaseq_expression_job',{'worker_id':worker_id}))
    return rows[0] if rows else None


def tick(worker_id: str, job: dict | None = None) -> None:
    sb=get_supabase(); now=time.time()
    _rows(sb.table(WORKERS).upsert({'id':worker_id,'heartbeat':now}))
    if job:
        _rows(sb.table(TABLE).update({'heartbeat':now}).eq('id',job['id']).eq('lease',job['lease']).eq('state','RUNNING'))


def run_job(job: dict) -> None:
    payload=job['payload']; prefix=_prefix(job['user_id'],job['id'])
    cancel_event=threading.Event()
    if payload.get('cancel_requested'): cancel_event.set()
    _CANCEL_EVENTS[job['id']]=cancel_event
    result=None; state='FAILED'; error=None
    with tempfile.TemporaryDirectory(prefix='bionexus-expression-') as scratch:
        folder=Path(scratch); progress=folder/'progress.jsonl'
        done=threading.Event()
        def heartbeat():
            from app.rnaseq.durable import read_progress
            while not done.wait(5):
                try:
                    current=_owned(job['id'],job['user_id'])
                    if (current.get('payload') or {}).get('cancel_requested'):
                        cancel_event.set()
                    tick('expression-'+job['lease'],job)
                    _rows(get_supabase().table(TABLE).update({'progress':read_progress(progress)}).eq('id',job['id']).eq('lease',job['lease']).eq('state','RUNNING'))
                except Exception: logger.warning('Expression heartbeat/progress update unavailable')
        thread=threading.Thread(target=heartbeat,daemon=True); thread.start()
        try:
            if sha256_file(R_SCRIPT)!=payload['engine_sha256']:
                raise RnaSeqExpressionError('Statistical implementation changed; submit a new reviewed run')
            for name,digest in payload['checksums'].items():
                (folder/_name(name)).write_bytes(_download(prefix,name,digest))
            checkpoint=None
            if job['phase']=='qc': checkpoint=folder/f"qc_{job['lease']}.rds"
            elif job['phase']=='infer':
                reviewed=payload['qc_review']; checkpoint=folder/_name(reviewed['checkpoint_file'])
                checkpoint.write_bytes(_download(prefix,checkpoint.name,reviewed['checkpoint_sha256']))
            if payload['input_kind']=='salmon':
                rows=list(csv.DictReader(io.StringIO((folder/'counts.tsv').read_text()),delimiter='\t'))
                out=io.StringIO(); writer=csv.writer(out,delimiter='\t',lineterminator='\n'); writer.writerow(['sample','quant_file'])
                for row in rows:
                    name=_name(row['quant_file'])
                    if name not in payload['checksums']: raise RnaSeqExpressionError('Unretained Salmon quantification input')
                    writer.writerow([row['sample'],str(folder/name)])
                (folder/'counts.tsv').write_text(out.getvalue())
            result=execute_expression_analysis(user_id=job['user_id'],counts_path=folder/'counts.tsv',metadata_path=folder/'metadata.tsv',
                params=ExpressionParameters(**payload['params']),source_label=__import__('app.rnaseq.lifecycle',fromlist=['source_label_for']).source_label_for(payload['source']),
                source_metadata={**payload['source'],'input_checksums':payload['checksums'],'qc_review':payload.get('qc_review')},
                stage=job['phase'],checkpoint_path=checkpoint,input_kind=payload['input_kind'],
                tx2gene_path=folder/'tx2gene.tsv' if payload['input_kind']=='salmon' else None,progress_path=progress,cancel_event=cancel_event)
            if job['phase']=='qc':
                digest=sha256_file(checkpoint)
                _upload_bytes(f'{prefix}/{checkpoint.name}',checkpoint.read_bytes(),'application/octet-stream')
                result={**result,'checkpoint_sha256':digest,'checkpoint_file':checkpoint.name}; state='QC_REVIEW'
            else: state='SUCCEEDED'
        except Exception as exc:
            from app.rnaseq.lifecycle import CancelledError
            error=str(exc)[:1000]
            if isinstance(exc,CancelledError) or cancel_event.is_set(): state='CANCELLED'
            elif not isinstance(exc,RnaSeqExpressionError) and job['attempts']<MAX_ATTEMPTS: state='QUEUED'
        finally:
            done.set(); thread.join(); _CANCEL_EVENTS.pop(job['id'],None)
        if state in ('SUCCEEDED','CANCELLED'):
            _delete_prefix(prefix, payload.get('checksums', {}))
        if state in ('SUCCEEDED','QC_REVIEW'):
            from app.rnaseq.lifecycle import result_ttl_seconds
            payload={**payload,'expires_at':time.time()+result_ttl_seconds()}
        from app.rnaseq.durable import read_progress
        _rows(get_supabase().table(TABLE).update({'state':state,'result':result,'error':error,'payload':payload,'updated':time.time(),
              'lease':None,'progress':read_progress(progress)}).eq('id',job['id']).eq('lease',job['lease']).eq('state','RUNNING'))


def sweep_expired(now: float | None = None, limit: int = 200) -> int:
    """Delete expired queue inputs, result packages and queue rows.

    Only rows with a recorded expiry are touched; legacy rows wait for the
    migration backfill so a deploy never deletes pre-existing results.
    Works pre-migration (payload expiry); row deletion falls back to a
    CANCELLED tombstone when the delete grant/column is unavailable.
    """
    from app.rnaseq.lifecycle import is_expired
    from app.rnaseq.expression import _safe_user_key
    moment = now or time.time()
    try:
        rows = _rows(get_supabase().table(TABLE).select('*').order('created').limit(limit))
    except Exception:
        logger.warning('Expired RNA-seq sweep could not read the queue')
        return 0
    removed = 0
    for row in rows:
        if row.get('state') in ('QUEUED', 'RUNNING') or not is_expired(row, moment):
            continue
        user = row.get('user_id') or ''
        _delete_prefix(_prefix(user, row['id']), (row.get('payload') or {}).get('checksums', {}))
        run_id = (row.get('result') or {}).get('run_id')
        if run_id and re.fullmatch(r'[0-9a-fA-F-]{36}', str(run_id)):
            _delete_prefix(f'{_safe_user_key(user)}/{run_id}')
        deleted = False
        deleter = getattr(get_supabase().table(TABLE), 'delete', None)
        if callable(deleter):
            try:
                _rows(deleter().eq('id', row['id']))
                deleted = True
            except Exception:
                logger.warning('Expired queue row delete failed; writing tombstone')
        if not deleted:
            try:
                _rows(get_supabase().table(TABLE).update(
                    {'state': 'CANCELLED', 'result': None, 'error': 'Expired temporary result deleted',
                     'lease': None, 'updated': moment}).eq('id', row['id']))
            except Exception:
                logger.warning('Expired queue tombstone update failed')
        removed += 1
    return removed
