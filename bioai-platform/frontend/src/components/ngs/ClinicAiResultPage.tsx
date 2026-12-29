'use client';

import { useEffect, useState } from 'react';
import { ArrowLeft, CircleNotch, DownloadSimple } from '@phosphor-icons/react';
import { ensureGuestSession, longApi } from '@/lib/api';
import type { RnaSeqExpressionResult } from '@/lib/rnaseqExpressionApi';
import type { ClassifierTopGene } from './BiologicalInterpretationPanel';

/**
 * Clinic-style AI result page for an RNA-seq run.
 *
 * A full-page, plain-language report view built only from this run's own
 * computed values: deterministic key findings (DESeq2 / GO enrichment /
 * classifier) first, then the optional citation-validated AI summary.
 * Research use only — group-level association in one study, never a
 * diagnosis for an individual patient.
 */

export type ClassifierSummary = {
  state: 'done' | 'refused';
  balancedAccuracy?: number;
  macroF1?: number;
  majorityBaseline?: number;
  centroidBaseline?: number;
  beatsBaseline?: boolean;
  message?: string;
};

type Explanation = {
  status: 'ok' | 'unavailable' | 'refused';
  message?: string;
  model?: string;
  explanation?: { paragraphs: string[]; limitations?: string[] };
  payload?: { weak_design_flags?: string[] };
};

type DeRow = { symbol: string; entrez: string; log2fc: number; padj: number };
type GoRow = { goId: string; term: string; foldEnrichment: number; padj: number; overlap: number; direction: string };

function parseTsv(text: string): Record<string, string>[] {
  const lines = text.trim().split(/\r?\n/);
  if (lines.length < 2) return [];
  const header = lines[0].split('\t');
  return lines.slice(1).map(line => {
    const cells = line.split('\t');
    return Object.fromEntries(header.map((key, i) => [key, cells[i] ?? '']));
  });
}

async function artifactRows(result: RnaSeqExpressionResult, name: string) {
  const item = result.artifacts.find(a => a.name === name);
  if (!item) return [];
  try {
    const response = await fetch(item.url);
    if (!response.ok) return [];
    return parseTsv(await response.text());
  } catch { return []; }
}

const fmtPadj = (p: number) => (p < 0.001 ? p.toExponential(1) : p.toFixed(3));
const pct = (v?: number) => (typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : '—');

function RuoBanner() {
  return <p role="note" className="rounded-lg border border-warn/50 bg-surface-1 p-3 text-xs font-semibold leading-5 text-warn">
    Research use only — not a clinical diagnosis. This page summarises group-level
    gene-expression differences in one study. It does not diagnose, prognose or
    recommend treatment for any individual patient.
  </p>;
}

export default function ClinicAiResultPage({ accession, analysis, notModelled, classifierTopGenes, classifierSummary, onClose }: {
  accession: string;
  analysis: RnaSeqExpressionResult;
  notModelled?: string[];
  classifierTopGenes?: ClassifierTopGene[];
  classifierSummary?: ClassifierSummary | null;
  onClose: () => void;
}) {
  const s = analysis.summary;
  const [de, setDe] = useState<DeRow[] | null>(null);
  const [go, setGo] = useState<GoRow[]>([]);
  const [aiState, setAiState] = useState<'idle' | 'running' | 'done' | 'error'>('idle');
  const [explanation, setExplanation] = useState<Explanation | null>(null);
  const [message, setMessage] = useState('');

  useEffect(() => {
    let active = true;
    (async () => {
      const [deRows, goRows] = await Promise.all([
        artifactRows(analysis, 'deseq2_all_results.tsv'),
        artifactRows(analysis, 'go_enrichment_significant.tsv'),
      ]);
      if (!active) return;
      setDe(deRows
        .filter(r => r.padj && r.padj !== 'NA' && Number.isFinite(Number(r.log2FoldChange ?? r.log2_fold_change)))
        .map(r => ({
          symbol: r.gene_symbol || r.gene,
          entrez: r.entrez_id || '',
          log2fc: Number(r.log2FoldChange ?? r.log2_fold_change),
          padj: Number(r.padj),
        })));
      setGo(goRows.map(r => ({
        goId: r.go_id, term: r.term, foldEnrichment: Number(r.fold_enrichment),
        padj: Number(r.padj), overlap: Number(r.overlap), direction: r.direction || '',
      })).filter(r => r.term && Number.isFinite(r.padj)));
    })();
    return () => { active = false; };
  }, [analysis]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = previous; };
  }, [onClose]);

  const significant = (de ?? []).filter(r => r.padj < s.alpha);
  const topUp = significant.filter(r => r.log2fc > 0).sort((a, b) => a.padj - b.padj).slice(0, 8);
  const topDown = significant.filter(r => r.log2fc < 0).sort((a, b) => a.padj - b.padj).slice(0, 8);
  const topGo = [...go].sort((a, b) => a.padj - b.padj).slice(0, 6);
  const [reportDate] = useState(() => new Date(analysis.created_at ?? Date.now()).toLocaleDateString('en-IN', {
    day: 'numeric', month: 'long', year: 'numeric',
  }));

  async function buildRequest() {
    const deRows = await artifactRows(analysis, 'deseq2_all_results.tsv');
    const topGenes = deRows
      .filter(row => row.padj && row.padj !== 'NA')
      .sort((a, b) => Number(a.padj) - Number(b.padj))
      .slice(0, 25)
      .map(row => ({
        gene: row.gene,
        gene_symbol: row.gene_symbol || undefined,
        entrez_id: row.entrez_id || undefined,
        symbol_status: row.symbol_status || undefined,
        log2_fold_change: Number(row.log2FoldChange ?? row.log2_fold_change),
        padj: Number(row.padj),
        direction: row.direction,
      }));
    const termRows = await artifactRows(analysis, 'go_enrichment_significant.tsv');
    const terms = termRows.slice(0, 20).map(row => ({
      term: row.term, padj: Number(row.padj), direction: row.direction,
    }));
    return { accession, summary: analysis.summary, top_genes: topGenes, enrichment_terms: terms };
  }

  async function generateAiSummary() {
    setAiState('running'); setMessage('');
    try {
      await ensureGuestSession();
      const response = await longApi.post<Explanation>('/api/ngs/v2/geo/explain', await buildRequest());
      setExplanation(response.data);
      setAiState('done');
    } catch {
      setAiState('error');
      setMessage('AI summary could not be requested. The computed findings above stand alone.');
    }
  }

  async function download(format: 'html' | 'pdf') {
    setMessage('');
    try {
      await ensureGuestSession();
      const body = { ...(await buildRequest()),
        explanation: explanation?.status === 'ok' ? explanation.explanation : null };
      const response = await longApi.post(`/api/ngs/v2/geo/report?format=${format}`, body,
        { responseType: 'blob' });
      const url = URL.createObjectURL(response.data as Blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${accession}_clinic_ai_result.${format}`;
      link.click();
      URL.revokeObjectURL(url);
    } catch {
      setMessage('Report export failed. Your results remain available on this page.');
    }
  }

  const geneTable = (rows: DeRow[], heading: string) => rows.length > 0 && (
    <div className="space-y-2">
      <h3 className="text-sm font-semibold">{heading}</h3>
      <ul className="divide-y divide-glass-border rounded-lg border border-glass-border bg-surface-1">
        {rows.map(row => <li key={`${row.symbol}-${row.entrez}`} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 p-3 text-sm">
          <span className="font-semibold">{row.symbol}
            {row.entrez && <span className="ml-2 font-mono text-[11px] font-normal text-text-muted">Entrez {row.entrez}</span>}
          </span>
          <span className="font-mono text-xs text-text-secondary">
            about {Math.pow(2, Math.abs(row.log2fc)).toFixed(1)}× · log2FC {row.log2fc >= 0 ? '+' : ''}{row.log2fc.toFixed(2)} · padj {fmtPadj(row.padj)}
          </span>
        </li>)}
      </ul>
    </div>
  );

  return <div role="dialog" aria-modal="true" aria-label="Clinic AI result page"
    className="fixed inset-0 z-50 overflow-y-auto bg-surface-0">
    <div className="mx-auto w-full max-w-3xl space-y-4 px-4 py-5 sm:px-6">
      <button type="button" onClick={onClose} className="btn-secondary inline-flex items-center gap-2">
        <ArrowLeft /> Back to RNA results
      </button>

      <RuoBanner />

      <header className="data-card space-y-2 p-5">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-text-muted">BioNexus · RNA-seq clinic AI result</p>
        <h1 className="text-xl font-semibold leading-7">
          {s.test_level} compared with {s.reference_level}
        </h1>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-xs leading-5 text-text-secondary sm:grid-cols-3">
          <div><dt className="font-semibold text-text-muted">Study</dt><dd className="font-mono">{accession}</dd></div>
          <div><dt className="font-semibold text-text-muted">Samples</dt><dd>{s.samples}</dd></div>
          <div><dt className="font-semibold text-text-muted">Report date</dt><dd>{reportDate}</dd></div>
          <div><dt className="font-semibold text-text-muted">Genes tested</dt><dd>{s.genes_kept.toLocaleString()}</dd></div>
          <div><dt className="font-semibold text-text-muted">Significant genes</dt><dd>{s.significant.toLocaleString()} (padj &lt; {s.alpha})</dd></div>
          <div><dt className="font-semibold text-text-muted">Design</dt><dd className="break-words font-mono">{s.design}</dd></div>
        </dl>
      </header>

      <section className="data-card space-y-3 p-5" aria-label="Key findings">
        <h2 className="font-semibold">Key findings, in plain language</h2>
        {de === null && <p role="status" className="text-sm text-text-secondary">Reading the computed result tables…</p>}
        {de !== null && <>
          <p className="text-sm leading-6">
            Across {s.samples} samples, {s.significant.toLocaleString()} of {s.genes_kept.toLocaleString()} tested
            genes differed between the groups beyond the significance threshold: {s.up.toLocaleString()} higher
            in {s.test_level} and {s.down.toLocaleString()} higher in {s.reference_level}.
            {significant.length === 0 && ' No gene passed the threshold, so no gene-level finding is claimed.'}
            {topUp[0] && <> The strongest signal higher in {s.test_level} is <strong>{topUp[0].symbol}</strong>,
              about {Math.pow(2, Math.abs(topUp[0].log2fc)).toFixed(1)}× (padj {fmtPadj(topUp[0].padj)}).</>}
            {topDown[0] && <> The strongest signal higher in {s.reference_level} is <strong>{topDown[0].symbol}</strong>,
              about {Math.pow(2, Math.abs(topDown[0].log2fc)).toFixed(1)}× (padj {fmtPadj(topDown[0].padj)}).</>}
            {topGo[0] && <> The most over-represented biological term is <strong>{topGo[0].term}</strong>
              {Number.isFinite(topGo[0].foldEnrichment) && <> ({topGo[0].foldEnrichment.toFixed(1)}× fold enrichment, padj {fmtPadj(topGo[0].padj)})</>}.</>}
          </p>
          <p className="text-xs leading-5 text-text-muted">
            These findings are generated deterministically from this run&apos;s computed DESeq2 and
            GO-enrichment values — every claim shows its number. Association in this dataset,
            not a demonstrated mechanism.
          </p>
          {geneTable(topUp, `Key genes higher in ${s.test_level}`)}
          {geneTable(topDown, `Key genes higher in ${s.reference_level}`)}
        </>}
      </section>

      {topGo.length > 0 && <section className="data-card space-y-3 p-5" aria-label="Pathways and biological processes">
        <h2 className="font-semibold">Pathways / biological processes</h2>
        <ul className="space-y-2">
          {topGo.map(row => <li key={`${row.goId}-${row.direction}`} className="rounded-lg border border-glass-border bg-surface-1 p-3 text-sm">
            <span className="font-semibold">{row.term}</span>
            <span className="ml-2 font-mono text-[11px] text-text-muted">{row.goId}</span>
            <p className="mt-1 text-xs leading-5 text-text-secondary">
              {Number.isFinite(row.foldEnrichment) && <>{row.foldEnrichment.toFixed(1)}× fold enrichment · </>}
              padj {fmtPadj(row.padj)} · {row.overlap} significant genes
              {row.direction ? <> · direction: {row.direction}</> : null}.
              {' '}A pattern to investigate, not proof the process caused the difference.
            </p>
          </li>)}
        </ul>
      </section>}
      {de !== null && go.length === 0 && significant.length > 0 && <section className="data-card p-5">
        <h2 className="font-semibold">Pathways / biological processes</h2>
        <p className="mt-1 text-sm text-text-secondary">
          No GO term passed significance in this run, so no pathway-level finding is claimed.
        </p>
      </section>}

      <section className="data-card space-y-3 p-5" aria-label="Classifier result">
        <h2 className="font-semibold">Classifier result (ANN + explainable AI)</h2>
        {classifierSummary?.state === 'done' ? <>
          <p className="text-sm leading-6">
            On held-out samples from this same study, the classifier reached balanced accuracy{' '}
            <strong>{pct(classifierSummary.balancedAccuracy)}</strong> (macro F1 {pct(classifierSummary.macroF1)}).
            Baselines: majority class {pct(classifierSummary.majorityBaseline)},
            nearest centroid {pct(classifierSummary.centroidBaseline)}.{' '}
            {classifierSummary.beatsBaseline
              ? 'The ANN beat the best baseline on held-out samples.'
              : 'The ANN did not beat the best baseline — treat this prediction as weak.'}
          </p>
          {(classifierTopGenes?.length ?? 0) > 0 && <p className="text-xs leading-5 text-text-secondary">
            Genes the model relied on most (permutation importance, describes the model not biology):{' '}
            <span className="font-mono">{classifierTopGenes!.slice(0, 8).map(g => `${g.symbol} (${g.importance.toFixed(3)})`).join(' · ')}</span>
          </p>}
        </> : classifierSummary?.state === 'refused' ? (
          <p className="text-sm leading-6">
            The classifier refused this dataset, so no prediction is reported.
            {classifierSummary.message ? <> Reason: {classifierSummary.message}</> : null}
          </p>
        ) : (
          <p className="text-sm leading-6 text-text-secondary">
            No classifier result yet for this run. Train the disease classifier in the RNA
            results workspace (at least 10 samples per group) and reopen this page to include it.
          </p>
        )}
        <p className="text-xs leading-5 text-text-muted">
          Scope: predicts the confirmed group label for unseen samples from this same study only.
          Not a clinical diagnosis; generalisation to other studies or patients is not established.
        </p>
      </section>

      <section className="data-card space-y-3 p-5" aria-label="AI clinical summary">
        <h2 className="font-semibold">AI clinical summary</h2>
        <p className="text-sm leading-6 text-text-secondary">
          The AI only interprets the computed values above. Its output is citation-validated
          on the server — invented genes, pathways or numbers are refused, not shown. If no AI
          provider is available, the deterministic findings above are the result of record.
        </p>
        <button type="button" disabled={aiState === 'running'} onClick={() => void generateAiSummary()}
          className="btn-primary inline-flex items-center gap-2 disabled:opacity-40">
          {aiState === 'running' && <CircleNotch className="animate-spin" />}
          {aiState === 'running' ? 'Generating AI summary…' : explanation?.status === 'ok' ? 'Regenerate AI summary' : 'Generate AI summary'}
        </button>
        {message && <p role="alert" className="text-sm text-error">{message}</p>}
        {explanation?.status === 'ok' && explanation.explanation && <div className="space-y-2 text-sm leading-6">
          {explanation.explanation.paragraphs.map((paragraph, i) => <p key={i}>{paragraph}</p>)}
          {(explanation.explanation.limitations ?? []).map((item, i) =>
            <p key={`l${i}`} className="text-xs text-text-secondary">Limitation: {item}</p>)}
          <p className="text-xs text-text-muted">Citation-validated against the computed results
            {explanation.model ? ` · model ${explanation.model}` : ''}.</p>
        </div>}
        {explanation && explanation.status !== 'ok' && <p role="status" className="text-sm text-warn">
          {explanation.message ?? 'AI summary unavailable — the deterministic findings above are generated from the same computed values.'}
        </p>}
        {(explanation?.payload?.weak_design_flags ?? []).map((flag, i) =>
          <p key={i} className="text-xs text-warn">Design flag: {flag}</p>)}
      </section>

      <section className="data-card space-y-3 p-5" aria-label="Caveats">
        <h2 className="font-semibold">Caveats — read before acting on this page</h2>
        <ul className="list-disc space-y-1 pl-5 text-xs leading-5 text-text-secondary">
          <li>Group-level association in one study ({accession}); not evidence about any individual patient.</li>
          <li>PCA: PC1 explains {s.pca_percent_variance.PC1.toFixed(1)}% and PC2 {s.pca_percent_variance.PC2.toFixed(1)}%
            of variance — check the PCA and sample-distance figures for batch effects before trusting gene-level claims.</li>
          {s.covariates?.length > 0
            ? <li>Adjusted for: {s.covariates.join(', ')}.</li>
            : <li>No covariates were adjusted for in this design.</li>}
          {(notModelled?.length ?? 0) > 0 && <li>Recorded but not modelled: {notModelled!.join(', ')} —
            differences in these could still contribute to the signals above.</li>}
          {(s.design_warnings ?? []).map((w, i) => <li key={i}>{w}</li>)}
          {s.library_size_fold_range !== undefined && <li>Library sizes span a {s.library_size_fold_range.toFixed(1)}× range
            (DESeq2 size-factor normalisation applied).</li>}
          <li>Fold changes are shrunk estimates ({s.lfc_shrinkage}); padj is Benjamini–Hochberg across tested genes.</li>
          <li>Clinical use would require independent validation, accredited laboratory processes and
            clinician review — none of which this research page provides.</li>
        </ul>
        <div className="flex flex-wrap gap-3">
          <button type="button" onClick={() => void download('html')} className="btn-secondary inline-flex items-center gap-2">
            <DownloadSimple /> Download HTML report
          </button>
          <button type="button" onClick={() => void download('pdf')} className="btn-secondary inline-flex items-center gap-2">
            <DownloadSimple /> Download PDF report
          </button>
          <button type="button" onClick={onClose} className="btn-primary">Back to RNA results</button>
        </div>
      </section>

      <RuoBanner />
    </div>
  </div>;
}
