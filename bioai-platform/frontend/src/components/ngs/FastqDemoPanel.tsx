'use client';

import { useEffect, useState } from 'react';
import { longApi } from '@/lib/api';

type Capabilities = {
  mode: string;
  executor: { available: boolean; missing: string[] };
  demo: { available: boolean; dataset: string; label: string };
  user_fastq: { available: boolean; gated: boolean; reason: string | null;
    caps: { max_samples: number; max_total_fastq_bytes: number; result_ttl_hours: number } };
  workflow: { processes: string[] };
};
type Run = {
  run_id: string; state: string; nextflow_executed?: boolean;
  dataset_label?: string; expires_at?: string; message?: string | null;
  processes?: { name: string; status: string; exit: string }[];
};

function errorText(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : 'Request failed. Please retry.';
}

/**
 * FASTQ -> counts pipeline panel. Honest labelling: the capped synthetic
 * demo is the only FASTQ job that runs free; production user FASTQ stays
 * gated behind a budget-capped compute decision and says so.
 */
export default function FastqDemoPanel() {
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [capError, setCapError] = useState('');
  const [capAttempt, setCapAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    setCapError('');
    // 30 s client timeout: a cold backend surfaces as an error with retry,
    // never as an endless "loading capabilities" state.
    longApi.get<Capabilities>('/api/ngs/v2/rnaseq-fastq/capabilities', { timeout: 30_000 })
      .then(response => { if (active) setCapabilities(response.data); })
      .catch(() => { if (active) setCapError('FASTQ capability check did not complete (the backend may be waking up).'); });
    return () => { active = false; };
  }, [capAttempt]);

  useEffect(() => {
    if (!run || ['SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'].includes(run.state)) return;
    const timer = window.setInterval(async () => {
      try {
        const response = await longApi.get<Run>(`/api/ngs/v2/rnaseq-fastq/runs/${run.run_id}`);
        setRun(response.data);
      } catch { /* keep polling; job is retained server-side */ }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [run]);

  async function startDemo() {
    setBusy(true); setError('');
    try {
      const response = await longApi.post<Run>('/api/ngs/v2/rnaseq-fastq/demo');
      setRun(response.data);
    } catch (caught) { setError(errorText(caught)); }
    finally { setBusy(false); }
  }

  async function cancel() {
    if (!run) return;
    try {
      const response = await longApi.post<Run>(`/api/ngs/v2/rnaseq-fastq/runs/${run.run_id}/cancel`);
      setRun(response.data);
    } catch (caught) { setError(errorText(caught)); }
  }

  const caps = capabilities?.user_fastq.caps;
  return (
    <section className="mt-4 space-y-3 rounded-lg border border-glass-border bg-surface-1 p-4" aria-live="polite">
      <div>
        <p className="text-sm font-semibold">FASTQ → counts → DESeq2 (Nextflow)</p>
        <p className="mt-1 text-xs leading-5 text-text-secondary">
          Seven DSL2 processes: validate inputs → fastp QC/trim → Salmon index →
          Salmon quantification per sample → tximport gene counts → DESeq2 core →
          provenance package. TPM is reported for inspection only; DESeq2 uses
          Salmon estimated counts with tximport length offsets.
        </p>
      </div>
      {!capabilities && !capError && (
        <div className="space-y-2" role="status" aria-label="Checking FASTQ demo availability">
          <div className="h-3 w-2/3 animate-pulse rounded bg-surface-0" />
          <div className="h-3 w-1/2 animate-pulse rounded bg-surface-0" />
          <p className="text-xs text-text-muted">Checking demo availability…</p>
        </div>
      )}
      {capError && !capabilities && (
        <div className="flex flex-wrap items-center gap-3">
          <p role="alert" className="text-sm text-warn">{capError}</p>
          <button type="button" className="btn-secondary" onClick={() => setCapAttempt(n => n + 1)}>Retry check</button>
        </div>
      )}
      {capabilities && (
        <>
          <p className="text-xs leading-5 text-text-secondary">
            <strong>{capabilities.demo.label}:</strong> {capabilities.demo.dataset}.{' '}
            {capabilities.executor.available
              ? 'The executor is available on this deployment.'
              : `Executor unavailable here (missing: ${capabilities.executor.missing.join(', ')}); no fallback will be run.`}
          </p>
          {capabilities.user_fastq.gated && (
            <p className="text-xs leading-5 text-warn">
              Production user FASTQ is gated: {capabilities.user_fastq.reason}
              {caps && ` Caps when enabled: ${caps.max_samples} samples, ${(caps.max_total_fastq_bytes / (1024 ** 2)).toFixed(0)} MB total FASTQ, results expire after ${caps.result_ttl_hours} h.`}
            </p>
          )}
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy || !capabilities?.demo.available || Boolean(run && !['SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'].includes(run.state))}
          onClick={() => void startDemo()} className="btn-primary whitespace-normal text-center leading-5 disabled:opacity-40">
          {busy ? 'Submitting…' : !capabilities ? 'Checking demo availability…' : 'Run synthetic FASTQ demo'}
        </button>
        {run && ['SUBMITTED', 'RUNNING'].includes(run.state) && (
          <button type="button" onClick={() => void cancel()} className="btn-secondary">Cancel demo job</button>
        )}
      </div>
      {run && (
        <div className="space-y-1 text-xs leading-5 text-text-secondary">
          <p>Job {run.run_id} · state <strong>{run.state}</strong>
            {run.state === 'SUCCEEDED' && (run.nextflow_executed
              ? ' · Nextflow execution proven by trace (all seven processes, exit 0)'
              : ' · trace incomplete — not labelled a Nextflow execution')}
          </p>
          {run.dataset_label && <p>{run.dataset_label}</p>}
          {run.expires_at && <p>Temporary result package expires {new Date(run.expires_at).toLocaleString()}; raw and trimmed FASTQ are deleted after the run.</p>}
          {run.message && <p role="alert" className="text-error">{run.message}</p>}
          {Boolean(run.processes?.length) && (
            <ol className="grid gap-1 sm:grid-cols-2">
              {run.processes?.map((proc, index) => (
                <li key={index} className="font-mono text-[11px]">{proc.name} · {proc.status} · exit {proc.exit}</li>
              ))}
            </ol>
          )}
        </div>
      )}
      {error && <p role="alert" className="text-sm text-error">{error}</p>}
    </section>
  );
}
