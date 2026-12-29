'use client';

import { FormEvent, useEffect, useState } from 'react';
import { CircleNotch, ArrowSquareOut } from '@phosphor-icons/react';
import { PageHeader, BackButton } from '@/components/ui';
import { RnaSeqExpressionWorkspace } from '@/components/results/RnaSeqExpressionWorkspace';
import { longApi } from '@/lib/api';
import { parseExpressionResult, type RnaSeqExpressionResult } from '@/lib/rnaseqExpressionApi';
import RnaSeqProductionPanel from './RnaSeqProductionPanel';
import FastqDemoPanel from './FastqDemoPanel';
import DiseaseClassifierPanel from './DiseaseClassifierPanel';
import ExplanationReportPanel from './ExplanationReportPanel';
import BiologicalInterpretationPanel, { type ClassifierTopGene } from './BiologicalInterpretationPanel';
import ClinicAiResultPage, { type ClassifierSummary } from './ClinicAiResultPage';

type Series = { accession: string; title: string };
type Prepared = {
  status: 'ready' | 'choose_matrix' | 'choose_comparison' | 'no_counts' | 'raw_reads_available' | 'unsupported_assay' | 'invalid_accession' | 'not_found' | 'no_clear_comparison' | 'upstream_timeout' | 'upstream_error';
  retryable?: boolean;
  accession?: string; title?: string; filename?: string; message?: string;
  assay?: string | null; organisms?: string[]; geo_url?: string; alternatives?: string[];
  files?: { name: string }[]; comparisons?: { key: string; levels: string[] }[];
  genes?: number; samples?: number; source_sha256?: string; source_record_sha256?: string;
  group_key?: string; reference_level?: string; test_level?: string;
  groups?: { name: string; samples: number }[]; covariates?: string[];
  design_formula?: string; design_warnings?: string[];
  factors?: { key: string; levels: string[]; level_count?: number; kind?: string; summary?: string; modelled: boolean; covariate?: string | null; reason?: string | null }[]; sample_cap?: number; cap_warning?: string;
  sample_table?: { sample: string; title?: string; condition: string; characteristics: Record<string, string> }[];
  analysis_status?: string; count_matrix_issue?: string;
  raw_read_fallback?: {
    status: string; provider: string; study_accession: string; study_url: string;
    run_count: number; sample_count: number; fastq_file_count: number;
    paired_end: boolean; total_fastq_bytes: number; total_fastq_gib: number;
    runs: { sample_accession: string; sample_title: string; run_accession: string;
      experiment_accession: string; total_fastq_bytes: number;
      fastq_files: { url: string; md5: string; bytes: number }[] }[];
  };
};
type Job = { state: string; error?: string; result?: unknown; progress?: { step: number; status: string }[]; can_cancel?: boolean; expires_at?: number | null; retention_notice?: string };
const DEMO = { accession: 'GSE60450' };
const STEPS = ['Inspect counts and library sizes', 'Build sample metadata', 'Construct DESeq2 object and design',
  'Pre-filter low-count genes', 'Normalize counts', 'PCA and sample-distance QC',
  'Fit, shrink and export differential genes', 'Volcano and MA plots', 'Expression heatmap', 'Functional enrichment'];
function expiryText(expiresAt?: number | string | null): string | null {
  if (!expiresAt) return null;
  const ms = typeof expiresAt === 'number' ? expiresAt * 1000 : Date.parse(expiresAt);
  if (!Number.isFinite(ms)) return null;
  const hours = Math.max(0, Math.round((ms - Date.now()) / 3600000));
  return `Temporary free-tier storage: this result expires ${new Date(ms).toLocaleString()} (about ${hours} h left) and is then deleted. Download anything you need before then.`;
}
function errorMessage(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map(item => typeof item?.msg === 'string' ? item.msg : 'Invalid request').join('; ');
  return error instanceof Error ? error.message : 'Could not complete the request. Please retry.';
}

export default function RnaSeqWorkflow({ embedded = false }: { embedded?: boolean } = {}) {
  const [query, setQuery] = useState(DEMO.accession);
  const [results, setResults] = useState<Series[]>([]);
  const [prepared, setPrepared] = useState<Prepared | null>(null);
  const [selectedAccession, setSelectedAccession] = useState('');
  const [analysis, setAnalysis] = useState<RnaSeqExpressionResult | null>(null);
  const [jobId, setJobId] = useState('');
  const [job, setJob] = useState<Job | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pollError, setPollError] = useState('');
  const [resume, setResume] = useState('');
  const [groupsConfirmed, setGroupsConfirmed] = useState(false);
  const [liveDemo, setLiveDemo] = useState(false);
  const [llmSuggestion, setLlmSuggestion] = useState('');
  const [cancelling, setCancelling] = useState(false);
  const [classifierTopGenes, setClassifierTopGenes] = useState<ClassifierTopGene[]>([]);
  const [classifierSummary, setClassifierSummary] = useState<ClassifierSummary | null>(null);
  const [clinicPageOpen, setClinicPageOpen] = useState(false);
  const [prepareElapsed, setPrepareElapsed] = useState(0);
  const [prepareStage, setPrepareStage] = useState('');
  const [lastAttempt, setLastAttempt] = useState<{ accession: string; filename?: string; groupKey?: string } | null>(null);
  const rawReadFallback = prepared?.raw_read_fallback;

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    let terminal = false;
    let inFlight = false;
    const refresh = async () => {
      if (terminal || inFlight) return;
      inFlight = true;
      try {
        const response = await longApi.get<Job>(`/api/ngs/v2/rnaseq/recovery/jobs/${encodeURIComponent(jobId)}`);
        if (!active) return;
        const next = response.data;
        if (!next || typeof next.state !== 'string') throw new Error('The analysis service returned an invalid job response.');
        setJob(next); setPollError('');
        if (next.state === 'SUCCEEDED' && next.result) {
          setAnalysis(parseExpressionResult(next.result)); terminal = true;
          window.setTimeout(() => document.getElementById('expression-results')?.scrollIntoView({ behavior: 'smooth' }), 100);
        } else if (['FAILED', 'CANCELLED', 'QC_REVIEW', 'EXPIRED'].includes(next.state)) terminal = true;
      } catch (caught) { if (active) setPollError(errorMessage(caught)); }
      finally { inFlight = false; }
    };
    void refresh(); const timer = window.setInterval(refresh, 2000);
    return () => { active = false; window.clearInterval(timer); };
  }, [jobId]);

  useEffect(() => {
    if (!busy) return;
    setPrepareElapsed(0);
    const started = Date.now();
    const timer = window.setInterval(() => setPrepareElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [busy]);
  async function run(accession: string, filename?: string, groupKey?: string, demo = false) {
    // Prepare only. Suggested groups must be reviewed and confirmed by the
    // user before any analysis runs — automation must not guess groups.
    setBusy(true); setError(''); setPrepared(null); setPrepareStage('queued'); setAnalysis(null); setJobId(''); setJob(null); setPollError('');
    setGroupsConfirmed(false); setLiveDemo(demo);
    setSelectedAccession(accession); setLastAttempt({ accession, filename, groupKey });
    try {
      // Async prepare job (start -> poll -> result): NCBI retrieval for
      // large studies gets a 10-minute backend budget, and polling cannot
      // be killed by a proxy the way one long-held request can.
      const started = await longApi.post<{ job_id: string }>('/api/ngs/v2/geo/prepare/jobs', { accession, filename, group_key: groupKey });
      const deadline = Date.now() + 11 * 60 * 1000;
      for (;;) {
        const poll = await longApi.get<{ state: string; stage?: string; result?: Prepared }>(
          `/api/ngs/v2/geo/prepare/jobs/${encodeURIComponent(started.data.job_id)}`);
        if (poll.data.stage) setPrepareStage(poll.data.stage);
        if (poll.data.state === 'done' && poll.data.result) { setPrepared(poll.data.result); break; }
        if (Date.now() > deadline) throw new Error('NCBI GEO retrieval exceeded 11 minutes. Please retry — repeat searches are cached.');
        await new Promise(resolve => window.setTimeout(resolve, 2000));
      }
    } catch (caught) { setError(errorMessage(caught)); setJob({ state: 'FAILED' }); }
    finally { setBusy(false); }
  }
  async function confirmAndRun() {
    if (!prepared || prepared.status !== 'ready') return;
    setGroupsConfirmed(true);
    setBusy(true); setError('');
    try {
      setJob({ state: 'SUBMITTING' });
      const submitted = await longApi.post<{ job_id?: string; result?: unknown }>('/api/ngs/v2/geo/run', {
        accession: selectedAccession, filename: prepared.filename, group_key: prepared.group_key,
        require_durable: liveDemo, groups_confirmed: true,
        source_sha256: prepared.source_sha256, source_record_sha256: prepared.source_record_sha256,
      });
      if (submitted.data.result) {
        setAnalysis(parseExpressionResult(submitted.data.result)); setJob({ state: 'SUCCEEDED' });
        window.setTimeout(() => document.getElementById('expression-results')?.scrollIntoView({ behavior: 'smooth' }), 100);
      } else if (submitted.data.job_id) {
        setJobId(submitted.data.job_id); setJob({ state: 'QUEUED' });
      } else throw new Error('The analysis service did not return a result or job ID.');
    } catch (caught) { setError(errorMessage(caught)); setJob({ state: 'FAILED' }); }
    finally { setBusy(false); }
  }
  async function cancelJob() {
    if (!jobId || cancelling) return;
    setCancelling(true);
    try {
      const response = await longApi.post<Job>(`/api/ngs/v2/rnaseq/recovery/jobs/${encodeURIComponent(jobId)}/cancel`);
      setJob(current => ({ ...current, state: response.data.state }));
    } catch (caught) { setPollError(errorMessage(caught)); }
    finally { setCancelling(false); }
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = query.trim();
    const accessionMatch = value.match(/(?:[?&]acc=|\b)(GSE\d+)\b/i);
    if (accessionMatch && (/^GSE\d+$/i.test(value) || /ncbi\.nlm\.nih\.gov/i.test(value) || /[?&]acc=GSE\d+/i.test(value))) {
      setResults([]); await run(accessionMatch[1].toUpperCase()); return;
    }
    setBusy(true); setError(''); setResults([]); setPrepared(null); setAnalysis(null); setJobId(''); setJob(null);
    try {
      const response = await longApi.get<{ results: Series[] }>('/api/ngs/v2/geo/search', { params: { q: value } });
      setResults(response.data.results);
      if (!response.data.results.length) setError('No GEO study matched. Try a GSE accession or another search term.');
    } catch (caught) { setError(errorMessage(caught)); } finally { setBusy(false); }
  }
  const running = busy || Boolean(jobId && !['SUCCEEDED', 'FAILED', 'CANCELLED', 'QC_REVIEW', 'EXPIRED'].includes(job?.state ?? ''));
  return <div className={embedded ? 'space-y-6' : 'scientific-page mx-auto max-w-7xl space-y-6 pb-12'}>
    {!embedded && <><BackButton />
    <PageHeader title="RNA-seq analysis" subtitle="Enter a GEO accession. BioNexus checks deposited counts and sample metadata; when a processed matrix is unavailable, it identifies a traceable raw-read recovery route." /></>}
    <section className="data-card p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0"><h2 className="text-sm font-semibold">Verified GEO example · {DEMO.accession}</h2><p className="text-xs leading-5 text-text-secondary">12 samples, verified live on this deployment. BioNexus retrieves the deposited raw counts, shows every sample for your group confirmation, and adjusts for developmental stage in the design (~developmental_stage + immunophenotype) instead of flattening it.</p></div>
        <button type="button" disabled={running} onClick={() => { setQuery(DEMO.accession); setResults([]); void run(DEMO.accession, undefined, undefined, true); }} className="btn-secondary whitespace-normal text-center leading-5 disabled:opacity-40">Load verified example {DEMO.accession}</button>
      </div>
      <form onSubmit={submit} className="flex flex-wrap gap-3">
        <input aria-label="GEO accession or search terms" value={query} onChange={event => setQuery(event.target.value)} placeholder="GSE accession or RNA-seq study" className="min-w-0 flex-1 rounded-lg border border-glass-border bg-surface-1 px-3 py-3 text-sm" />
        <button disabled={running || query.trim().length < 2} className="btn-primary inline-flex items-center gap-2 disabled:opacity-40">{running && <CircleNotch className="animate-spin" />} {busy ? 'Preparing study…' : running ? 'Analysis running…' : 'Search & prepare'}</button>
      </form>
      <p className="text-xs leading-5 text-text-secondary">Counts and sample information come from GEO. Suggested groups are shown for your confirmation before anything runs. If the study contains several matrices or comparisons, choose the one you want below.</p>
      {busy && <section className="space-y-2 rounded-lg border border-glass-border bg-surface-1 p-4" aria-live="polite">
        <p className="flex items-center gap-2 text-sm font-semibold"><CircleNotch className="animate-spin" /> Retrieving {selectedAccession || 'study'} from NCBI GEO… {prepareElapsed}s</p>
        <p className="text-xs leading-5 text-text-secondary">{({ queued: 'Queued for retrieval from NCBI GEO.', retrieving_study_metadata: 'Fetching study metadata and sample records from NCBI GEO.', downloading_count_matrix: 'Downloading and validating the deposited count matrix.', preparing_comparison: 'Preparing the comparison from GEO sample metadata.' } as Record<string, string>)[prepareStage] ?? 'Retrieving from NCBI GEO.'} Large studies can take minutes at NCBI — BioNexus allows up to 10 minutes and keeps polling, so keep this page open.</p>
        <div className="h-1.5 overflow-hidden rounded-full bg-surface-0"><div className="h-full rounded-full bg-accent-cyan transition-all" style={{ width: `${Math.min(96, 8 + prepareElapsed / 6)}%` }} /></div>
      </section>}
      {results.map(item => <div key={item.accession} className="flex flex-wrap items-center justify-between gap-3 border-t border-glass-border pt-3"><span className="text-sm">{item.accession} · {item.title}</span><button disabled={running} onClick={() => run(item.accession)} className="btn-primary disabled:opacity-40">Analyze study</button></div>)}
      {prepared?.status === 'choose_matrix' && <fieldset className="space-y-3"><legend className="text-sm font-semibold">Which count matrix would you like to analyze?</legend>{prepared.title && <p className="text-sm">{prepared.accession} · {prepared.title}{typeof prepared.samples === 'number' ? ` · ${prepared.samples} samples` : ''}</p>}{prepared.cap_warning && <p role="alert" className="rounded-lg border border-warn/40 p-3 text-xs leading-5 text-warn">{prepared.cap_warning}</p>}{prepared.files?.map(file => <button key={file.name} disabled={running} onClick={() => run(selectedAccession, file.name)} className="block text-left text-sm text-accent-cyan disabled:opacity-40">{file.name}</button>)}</fieldset>}
      {prepared?.status === 'choose_comparison' && <fieldset className="space-y-3"><legend className="text-sm font-semibold">What would you like to compare?</legend>{prepared.title && <p className="text-sm">{prepared.accession} · {prepared.title}{typeof prepared.samples === 'number' ? ` · ${prepared.samples} samples` : ''}</p>}{prepared.cap_warning && <p role="alert" className="rounded-lg border border-warn/40 p-3 text-xs leading-5 text-warn">{prepared.cap_warning}</p>}{prepared.comparisons?.map(choice => <button key={choice.key} disabled={running} onClick={() => run(selectedAccession, prepared.filename, choice.key)} className="block text-left text-sm text-accent-cyan disabled:opacity-40">{choice.key}: {choice.levels.join(' versus ')}</button>)}</fieldset>}
      {(prepared && ['unsupported_assay', 'no_counts', 'invalid_accession', 'not_found', 'no_clear_comparison', 'invalid_count_matrix', 'upstream_timeout', 'upstream_error'].includes(prepared.status)) && <section className="space-y-3 rounded-lg border border-glass-border bg-surface-1 p-4" aria-live="polite">
        <div>
          <p className="text-sm font-semibold text-warn">{({ unsupported_assay: 'Study found — but not an RNA-seq study', no_counts: 'Study found — no deposited raw counts', invalid_accession: 'That is not a GEO Series accession', not_found: 'No such GEO Series on NCBI', no_clear_comparison: 'Study found — no clear two-group comparison', invalid_count_matrix: 'Study found — deposited matrix is not raw counts', upstream_timeout: 'NCBI GEO took too long — retry', upstream_error: 'Could not retrieve this study from NCBI GEO' } as Record<string, string>)[prepared.status] ?? 'Study could not be prepared'}</p>
          <p className="mt-1 text-sm font-semibold">{prepared.accession}{prepared.title ? ` · ${prepared.title}` : ''}</p>
          <p className="mt-1 text-xs leading-5 text-text-secondary">
            {[prepared.assay ? `Assay: ${prepared.assay}` : null,
              typeof prepared.samples === 'number' ? `${prepared.samples} sample${prepared.samples === 1 ? '' : 's'}` : null,
              prepared.organisms?.length ? prepared.organisms.join(', ') : null].filter(Boolean).join(' · ')}
          </p>
        </div>
        <p role="status" className="text-sm leading-6">{prepared.message}</p>
        {Boolean(prepared.alternatives?.length) && <div>
          <p className="text-xs font-semibold">What you can do instead</p>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-sm leading-6 text-text-secondary">
            {prepared.alternatives?.map(item => <li key={item}>{item}</li>)}
          </ul>
        </div>}
        <div className="flex flex-wrap gap-3">
          {(prepared.retryable || prepared.status === 'upstream_timeout' || prepared.status === 'upstream_error') && lastAttempt && <button type="button" disabled={running} onClick={() => void run(lastAttempt.accession, lastAttempt.filename, lastAttempt.groupKey)} className="btn-primary disabled:opacity-40">Retry {prepared.accession}</button>}
          {prepared.geo_url && <a href={prepared.geo_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-accent-cyan">Open {prepared.accession} on NCBI GEO <ArrowSquareOut /></a>}
        </div>
      </section>}
      {prepared?.status === 'raw_reads_available' && rawReadFallback && <section className="space-y-3 rounded-lg border border-glass-border bg-surface-1 p-4" aria-live="polite">
        <div><p className="text-sm font-semibold text-warn">Processed count matrix unavailable · raw-read recovery found</p><p className="mt-1 text-sm">{prepared.message}</p></div>
        <div className="grid gap-2 text-sm sm:grid-cols-3">
          <p><strong>{rawReadFallback.sample_count}</strong> GEO samples</p>
          <p><strong>{rawReadFallback.run_count}</strong> ENA runs</p>
          <p><strong>{rawReadFallback.fastq_file_count}</strong> FASTQ files</p>
        </div>
        <p className="text-sm">Approximately <strong>{rawReadFallback.total_fastq_gib.toFixed(2)} GiB</strong> of paired-end FASTQ data, before intermediate files and reference indexes.</p>
        <a href={rawReadFallback.study_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-accent-cyan">Open ENA study {rawReadFallback.study_accession} <ArrowSquareOut /></a>
        <details className="space-y-2">
          <summary className="cursor-pointer text-sm font-semibold">View sample-to-run mapping and FASTQ downloads</summary>
          <div className="space-y-3 pt-2">{rawReadFallback.runs.map(run => <div key={run.run_accession} className="border-t border-glass-border pt-2 text-xs">
            <p className="font-semibold">{run.sample_accession} · {run.sample_title}</p>
            <p className="text-text-muted">{run.run_accession} · {run.experiment_accession} · {(run.total_fastq_bytes / (1024 ** 3)).toFixed(2)} GiB</p>
            <div className="flex flex-wrap gap-3">{run.fastq_files.map((file, index) => <a key={file.url} href={file.url} target="_blank" rel="noreferrer" className="text-accent-cyan">FASTQ mate {index + 1} ({(file.bytes / (1024 ** 3)).toFixed(2)} GiB) <ArrowSquareOut /></a>)}</div>
            <details className="mt-1"><summary className="cursor-pointer text-text-muted">MD5 checksums</summary>{run.fastq_files.map((file, index) => <p key={file.url} className="break-all font-mono text-[11px]">Mate {index + 1}: {file.md5}</p>)}</details>
          </div>)}</div>
        </details>
        <p className="text-xs text-text-muted">No count matrix was generated and no DESeq2 result was evaluated for this study. The FASTQ → Salmon → tximport → DESeq2 Nextflow pipeline exists and runs free on a capped synthetic demo (FASTQ tab above); production user FASTQ of this size stays gated behind a budget-capped compute decision. BioNexus will not automatically download or submit approximately 40 GB of data.</p>
        <button type="button" className="btn-secondary" onClick={() => window.dispatchEvent(new CustomEvent('bionexus:ngs-mode', { detail: 'fastq' }))}>Open FASTQ execution setup</button>
      </section>}
      {prepared?.status === 'ready' && <div className="space-y-3 text-sm">
        <p className="font-semibold">{selectedAccession} · {prepared.title}</p>
        <p>{prepared.genes?.toLocaleString()} genes · {prepared.samples} samples · {prepared.groups?.map(group => `${group.name} (${group.samples})`).join(' versus ')}</p>
        <p className="text-xs text-text-secondary">Reference: {prepared.reference_level}. Positive fold changes indicate higher expression in {prepared.test_level}.{Boolean(prepared.covariates?.length) && ` Adjusting for ${prepared.covariates?.join(', ')}.`}</p>
        <a href={`https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=${selectedAccession}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs text-accent-cyan">GEO source <ArrowSquareOut /></a>
        {!groupsConfirmed && <div className="space-y-2 rounded-lg border border-glass-border bg-surface-1 p-4">
          <p className="font-semibold">Confirm the sample groups before running</p>
          <p className="text-xs leading-5 text-text-secondary">These groups were suggested from GEO sample metadata ({prepared.group_key}), not chosen by you. Check them against the study design — this is where automation most easily goes wrong. Nothing runs until you confirm.</p>
          {prepared.design_formula && <p className="text-xs leading-5 text-text-secondary">Statistical design: <span className="font-mono">{prepared.design_formula}</span>{Boolean(prepared.covariates?.length) && <> — adjusting for {prepared.covariates?.join(', ')} so those recorded factors are not mistaken for the group effect</>}.</p>}
          {Boolean(prepared.factors?.some(factor => !factor.modelled)) && <details className="rounded-lg border border-glass-border bg-surface-0 p-3">
            <summary className="cursor-pointer text-xs font-semibold text-warn">Not modelled: {prepared.factors?.filter(factor => !factor.modelled).length} recorded factor(s) — tap for one-line reasons</summary>
            <ul className="mt-2 space-y-2">
              {prepared.factors?.filter(factor => !factor.modelled).map(factor => <li key={factor.key} className="text-xs leading-5 text-text-secondary">
                <span className="font-semibold text-text-primary">{factor.key}</span> — {factor.summary ?? `${factor.level_count ?? factor.levels.length} levels`}. {factor.reason}
                <details className="mt-0.5"><summary className="cursor-pointer text-text-muted">Show values</summary>
                  <p className="mt-1 break-words font-mono text-[11px] text-text-muted">{factor.levels.join(', ')}{(factor.level_count ?? factor.levels.length) > factor.levels.length ? ` … (${factor.level_count} distinct values total)` : ''}</p>
                </details>
              </li>)}
            </ul>
          </details>}
          {Boolean(prepared.sample_table?.length) && <>
            <ul className="max-h-80 space-y-2 overflow-auto sm:hidden">
              {prepared.sample_table?.map(row => <li key={row.sample} className="rounded-lg border border-glass-border bg-surface-0 p-3">
                <p className="break-words font-mono text-xs font-semibold">{row.sample}</p>
                {row.title ? <p className="mt-0.5 break-words text-xs text-text-muted">{row.title}</p> : null}
                <p className="mt-1 text-xs"><span className="font-semibold">Group:</span> {row.condition}</p>
                <p className="mt-1 break-words text-[11px] leading-4 text-text-secondary">{Object.entries(row.characteristics).map(([key, value]) => `${key}: ${value}`).join(' · ')}</p>
              </li>)}
            </ul>
            <div className="hidden max-h-64 overflow-auto rounded-lg border border-glass-border sm:block">
            <table className="w-full text-left text-xs">
              <thead><tr className="border-b border-glass-border"><th className="px-2 py-1 font-semibold">Sample</th><th className="px-2 py-1 font-semibold">Group</th><th className="px-2 py-1 font-semibold">GEO characteristics</th></tr></thead>
              <tbody>{prepared.sample_table?.map(row => <tr key={row.sample} className="border-b border-glass-border/50 align-top">
                <td className="px-2 py-1 font-mono">{row.sample}{row.title ? <span className="block font-sans text-text-muted">{row.title}</span> : null}</td>
                <td className="px-2 py-1">{row.condition}</td>
                <td className="px-2 py-1 text-text-secondary">{Object.entries(row.characteristics).map(([key, value]) => `${key}: ${value}`).join(' · ')}</td>
              </tr>)}</tbody>
            </table>
          </div></>}
          {prepared.cap_warning && <p role="alert" className="rounded-lg border border-warn/40 p-3 text-xs leading-5 text-warn">{prepared.cap_warning}</p>}
          <p className="text-xs leading-5 text-text-muted">Free-tier limits: up to {prepared.sample_cap ?? 200} samples, 2 concurrent jobs per account. Queued inputs are deleted after the run; the result package is temporary (24 h by default) and then deleted — download what you need. Research use only; not a clinical diagnosis.</p>
          <button type="button" disabled={running || Boolean(prepared.cap_warning)} onClick={() => void confirmAndRun()} className="btn-primary whitespace-normal text-center leading-5 disabled:opacity-40">{prepared.cap_warning ? 'Hosted DESeq2 cap exceeded — see warning above' : 'Groups are correct — run differential expression'}</button>
          <button type="button" disabled={running} className="btn-secondary disabled:opacity-40" onClick={async () => {
            setLlmSuggestion('Asking the AI to suggest groups from sample descriptions…');
            try {
              const response = await longApi.post<{ status: string; message?: string; suggestion?: { reference_level: string; test_level: string; rationale?: string; groups: { name: string; samples: string[] }[] } }>('/api/ngs/v2/geo/suggest-groups', { accession: selectedAccession, filename: prepared.filename, group_key: prepared.group_key });
              const data = response.data;
              setLlmSuggestion(data.status === 'ok' && data.suggestion
                ? `AI suggestion (validated sample IDs, still needs your confirmation): ${data.suggestion.groups.map(g => `${g.name} (${g.samples.length})`).join(' versus ')}; reference ${data.suggestion.reference_level}. ${data.suggestion.rationale ?? ''} Compare with the metadata groups above before confirming.`
                : data.message ?? 'AI group suggestion unavailable; use the metadata groups above.');
            } catch { setLlmSuggestion('AI group suggestion unavailable; use the metadata groups above.'); }
          }}>Ask AI to suggest groups</button>
          {llmSuggestion && <p role="status" className="text-xs leading-5 text-text-secondary">{llmSuggestion}</p>}
        </div>}
        {groupsConfirmed && <p role="status" className="text-xs text-text-secondary">Groups confirmed by you. Differential expression submitted.</p>}
      </div>}
    </section>
    {prepared?.status === 'ready' && <DiseaseClassifierPanel
      selection={{ accession: selectedAccession, filename: prepared.filename, group_key: prepared.group_key, source_sha256: prepared.source_sha256, source_record_sha256: prepared.source_record_sha256 }}
      groups={prepared.groups}
      confirmed={groupsConfirmed}
      onTopGenes={setClassifierTopGenes}
      onSummary={setClassifierSummary}
    />}
    {(busy || prepared?.status === 'ready' || jobId) && <section className="data-card space-y-4 p-5" aria-live="polite">
      <h2 className="font-semibold">Ten-step analysis</h2>
      <p className="text-xs text-text-muted">Stage updates come from the R worker and refresh every two seconds. No simulated percentages.</p>
      <p className="text-sm text-text-secondary">{job?.state === 'RUNNING' ? 'R is checking the design, normalizing counts and generating the figures. This can take several minutes. Keep this page open until the results appear.' : busy ? 'Retrieving and validating the published counts and sample metadata…' : job?.state === 'QUEUED' ? 'Inputs are retained. Waiting for the R worker…' : job?.state === 'SUCCEEDED' ? 'Analysis complete. Your figures and tables are below.' : job?.state === 'FAILED' ? 'The analysis stopped. See the reason below.' : 'Study prepared.'}</p>
      <ol className="grid gap-3 sm:grid-cols-2">{STEPS.map((label, index) => {
        const event = job?.progress?.filter(item => item.step === index + 1).at(-1);
        const complete = job?.state === 'SUCCEEDED' && index < 9 || prepared?.status === 'ready' && index < 2;
        const status = event ? (event.status === 'running' && ['FAILED', 'CANCELLED'].includes(job?.state ?? '') ? 'Stopped' : event.status === 'running' ? 'Running in R' : event.status === 'unavailable' ? 'Not available for this run' : event.status === 'complete' ? 'Complete' : 'Stopped') : index === 9 && analysis ? analysis.summary.enrichment?.status?.replaceAll('_', ' ').toLowerCase() ?? 'not available' : complete ? 'Complete' : job?.state === 'FAILED' ? 'Stopped' : job?.state === 'RUNNING' ? 'R analysis in progress' : 'Pending';
        return <li key={label} className="flex gap-3 text-sm"><span className="font-mono text-accent-cyan">{String(index + 1).padStart(2, '0')}</span><div>{label}<p className="text-xs text-text-muted">{status}</p></div></li>;
      })}</ol>
      {jobId && <p className="break-all text-xs text-text-muted">Resume ID: {jobId}</p>}
      {jobId && !analysis && ['QUEUED', 'RUNNING'].includes(job?.state ?? '') && <button type="button" disabled={cancelling} onClick={() => void cancelJob()} className="btn-secondary disabled:opacity-40">{cancelling ? 'Cancelling…' : job?.state === 'RUNNING' ? 'Cancel running analysis' : 'Cancel queued analysis'}</button>}
      {(analysis || job?.state === 'SUCCEEDED') && <div className="flex flex-wrap gap-3">
        <button type="button" className="btn-primary" onClick={() => document.getElementById('expression-results')?.scrollIntoView({ behavior: 'smooth' })}>View results</button>
        <button type="button" className="btn-secondary" onClick={() => document.getElementById('biological-interpretation')?.scrollIntoView({ behavior: 'smooth' })}>What this means biologically</button>
        {analysis && <button type="button" className="btn-secondary" onClick={() => setClinicPageOpen(true)}>Open clinic AI result page</button>}
      </div>}
      {job?.state === 'CANCELLING' && <p role="status" className="text-sm text-warn">Cancellation requested — the running R process is being stopped.</p>}
      {job?.state === 'EXPIRED' && <p role="status" className="text-sm text-warn">This temporary result has expired and was deleted. Re-run the study to regenerate it; GEO inputs are re-fetched by accession.</p>}
      {expiryText(job?.expires_at) && job?.state === 'SUCCEEDED' && <p role="status" className="text-xs leading-5 text-text-secondary">{expiryText(job?.expires_at)}</p>}
      {job?.error && <p role="alert" className="text-sm text-error">{job.error}</p>}
      {pollError && <p role="alert" className="text-sm text-error">{pollError} Your job is retained; status will retry automatically.</p>}
    </section>}
    {error && <section role="alert" className="data-card space-y-3 p-4">
      <p className="text-sm font-semibold text-warn">Could not complete that step{selectedAccession ? ` for ${selectedAccession}` : ''}</p>
      <p className="text-sm leading-6">{error}</p>
      <div className="flex flex-wrap gap-3">
        {lastAttempt && <button type="button" disabled={running} onClick={() => void run(lastAttempt.accession, lastAttempt.filename, lastAttempt.groupKey)} className="btn-primary disabled:opacity-40">Retry {lastAttempt.accession}</button>}
        {/^GSE\d+$/i.test(selectedAccession) && <a href={`https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=${selectedAccession}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-accent-cyan">Open {selectedAccession} on NCBI GEO <ArrowSquareOut /></a>}
      </div>
    </section>}
    {job?.state === 'QC_REVIEW' && <p role="status" className="text-sm text-warn">This is an older job awaiting QC approval. Open advanced recovery below and resume it there.</p>}
{analysis && expiryText((analysis as { expires_at?: string }).expires_at) && <p role="status" className="data-card p-4 text-xs leading-5 text-text-secondary">{expiryText((analysis as { expires_at?: string }).expires_at)}</p>}
    {analysis && <section className="data-card p-5 space-y-2">
      <h2 className="font-semibold">Continue with gene-set and pathway enrichment</h2>
      <p className="text-sm text-text-secondary">Use the differential-expression table, tested-gene background and recorded organism from this run. GO is included when available; continue with preranked GSEA or a supplied pathway gene-set collection without copying gene lists.</p>
      <button type="button" className="btn-primary" onClick={() => { const options = document.getElementById('rnaseq-enrichment-options') as HTMLDetailsElement | null; if (options) { options.open = true; options.scrollIntoView({ behavior: 'smooth' }); } }}>Open enrichment options</button>
    </section>}
    <div id="expression-results"><RnaSeqExpressionWorkspace externalResult={analysis} /></div>
    {analysis && <section className="data-card space-y-3 p-5">
      <h2 className="font-semibold">Clinic AI result page</h2>
      <p className="text-sm leading-6 text-text-secondary">
        One plain-language, clinic-style page for this run: key findings with numbers, key genes,
        pathways, the classifier result, caveats, and an optional citation-validated AI summary.
        Research use only — not a clinical diagnosis.
      </p>
      <button type="button" className="btn-primary" onClick={() => setClinicPageOpen(true)}>Open clinic AI result page</button>
    </section>}
    {analysis && clinicPageOpen && <ClinicAiResultPage
      accession={selectedAccession || DEMO.accession}
      analysis={analysis}
      notModelled={prepared?.factors?.filter(f => !f.modelled).map(f => f.key)}
      classifierTopGenes={classifierTopGenes}
      classifierSummary={classifierSummary}
      onClose={() => setClinicPageOpen(false)}
    />}
    {analysis && <div id="biological-interpretation"><BiologicalInterpretationPanel analysis={analysis} notModelled={prepared?.factors?.filter(f => !f.modelled).map(f => f.key)} classifierTopGenes={classifierTopGenes} /></div>}
    {analysis && <ExplanationReportPanel accession={selectedAccession || DEMO.accession} analysis={analysis} />}
    <details id="rnaseq-advanced" className="data-card p-5"><summary className="cursor-pointer text-sm">{embedded ? 'Resume a saved analysis' : 'Advanced: recover a saved analysis or process raw sequencing reads'}</summary>
      <form className="mt-4 flex flex-wrap gap-2" onSubmit={event => { event.preventDefault(); setAnalysis(null); setPrepared(null); setJob(null); setJobId(resume.trim()); }}><input aria-label="Saved RNA-seq job ID" value={resume} onChange={event => setResume(event.target.value)} placeholder="Saved job ID" className="scientific-select flex-1" /><button disabled={!resume.trim() || running} className="btn-primary disabled:opacity-40">Resume analysis</button></form>
      {!embedded && <><FastqDemoPanel />
      <RnaSeqProductionPanel /></>}
    </details>
  </div>;
}
