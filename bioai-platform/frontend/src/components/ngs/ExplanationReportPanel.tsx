'use client';

import { useState } from 'react';
import { CircleNotch } from '@phosphor-icons/react';
import { ensureGuestSession, longApi } from '@/lib/api';
import type { RnaSeqExpressionResult } from '@/lib/rnaseqExpressionApi';

/**
 * Phase 2: grounded AI explanation + HTML/PDF report export.
 * The LLM only interprets computed DESeq2/enrichment values; the backend
 * citation-validates its output and refuses anything invented. If no LLM
 * provider is available, the statistics stand alone and the report still
 * exports without AI text.
 */
type Explanation = {
  status: 'ok' | 'unavailable' | 'refused';
  message?: string;
  model?: string;
  explanation?: { paragraphs: string[]; limitations?: string[] };
  payload?: { weak_design_flags?: string[] };
};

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

export default function ExplanationReportPanel({ accession, analysis }: {
  accession: string;
  analysis: RnaSeqExpressionResult;
}) {
  const [state, setState] = useState<'idle' | 'running' | 'done' | 'error'>('idle');
  const [explanation, setExplanation] = useState<Explanation | null>(null);
  const [message, setMessage] = useState('');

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

  async function explain() {
    setState('running'); setMessage('');
    try {
      await ensureGuestSession();
      const response = await longApi.post<Explanation>('/api/ngs/v2/geo/explain', await buildRequest());
      setExplanation(response.data);
      setState('done');
    } catch {
      setState('error');
      setMessage('AI explanation could not be requested. The computed statistics stand alone.');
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
      link.download = `${accession}_rnaseq_report.${format}`;
      link.click();
      URL.revokeObjectURL(url);
    } catch {
      setMessage('Report export failed. Your results remain available above.');
    }
  }

  return <section className="data-card space-y-3 p-5">
    <h2 className="font-semibold">Optional AI explanation and report</h2>
    <p className="text-sm text-text-secondary">
      The AI only interprets the computed DESeq2 and enrichment values. Its output is
      citation-validated on the server — invented genes, pathways or numbers are refused,
      not shown. Weak-design flags and scope limits are always included. The deterministic
      biological interpretation above needs no AI and is always available; if no AI
      provider is configured, that panel is the interpretation of record.
    </p>
    <div className="flex flex-wrap gap-3">
      <button type="button" disabled={state === 'running'} onClick={() => void explain()}
        className="btn-primary inline-flex items-center gap-2 disabled:opacity-40">
        {state === 'running' && <CircleNotch className="animate-spin" />}
        {state === 'running' ? 'Explaining…' : 'Explain these results'}
      </button>
      <button type="button" onClick={() => void download('html')} className="btn-secondary">Download HTML report</button>
      <button type="button" onClick={() => void download('pdf')} className="btn-secondary">Download PDF report</button>
    </div>
    {message && <p role="alert" className="text-sm text-error">{message}</p>}
    {explanation?.status === 'ok' && explanation.explanation && <div className="space-y-2 text-sm leading-6">
      {explanation.explanation.paragraphs.map((paragraph, i) => <p key={i}>{paragraph}</p>)}
      {(explanation.explanation.limitations ?? []).map((item, i) =>
        <p key={`l${i}`} className="text-xs text-text-secondary">Limitation: {item}</p>)}
      <p className="text-xs text-text-muted">Citation-validated against the computed results
        {explanation.model ? ` · model ${explanation.model}` : ''}.</p>
    </div>}
    {explanation && explanation.status !== 'ok' && <p role="status" className="text-sm text-warn">
      {explanation.message ?? 'AI explanation unavailable — use the deterministic biological interpretation above, which is generated from the same computed values.'}
    </p>}
    {(explanation?.payload?.weak_design_flags ?? []).map((flag, i) =>
      <p key={i} className="text-xs text-warn">Design flag: {flag}</p>)}
  </section>;
}
