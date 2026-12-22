'use client';

import { useEffect, useState } from 'react';
import type { RnaSeqExpressionResult } from '@/lib/rnaseqExpressionApi';

/**
 * Deterministic biological interpretation — no LLM, no invented mechanism.
 * Every sentence is generated only from computed DESeq2 / GO-enrichment /
 * classifier values in this run's own artifacts, with the number shown
 * beside the claim so it can be traced back to the results table.
 */

export type ClassifierTopGene = { symbol: string; entrez?: string; importance: number };

type DeRow = {
  gene: string; symbol: string; entrez: string; baseMean: number;
  log2fc: number; padj: number; direction: string;
};
type GoRow = {
  goId: string; term: string; ontology: string; direction: string;
  foldEnrichment: number; padj: number; overlap: number; genes: string[];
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

const fmtPadj = (p: number) => (p < 0.001 ? p.toExponential(1) : p.toFixed(3));
const fmtFc = (v: number) => `${v >= 0 ? '+' : ''}${v.toFixed(2)}`;

/** Symbol-prefix families — labelled as such; never presented as GO annotation. */
function symbolFamily(symbol: string): string | null {
  if (/^IG[HKL][VDJC]/.test(symbol) || symbol === 'JCHAIN') return 'Immunoglobulin / antibody genes';
  if (/^TR[ABGD][VDJC]/.test(symbol)) return 'T-cell receptor genes';
  if (/^(HLA)-/.test(symbol)) return 'HLA / antigen presentation';
  if (/^(RPS|RPL|MRPS|MRPL)/.test(symbol)) return 'Ribosomal proteins';
  if (/^(MT-|MTCO|MTND|MTATP|MTCYB)/.test(symbol)) return 'Mitochondrial genes';
  if (/^(IFIT|IFITM|ISG|MX|OAS|RSAD)/.test(symbol)) return 'Interferon-response genes';
  if (/^(S100)/.test(symbol)) return 'S100 calcium-binding genes';
  if (/^(COL)/.test(symbol)) return 'Collagen / extracellular matrix';
  if (/^(KRT)/.test(symbol)) return 'Keratin genes';
  if (/^(HIST|H[1234][A-Z])/.test(symbol)) return 'Histone genes';
  return null;
}

export default function BiologicalInterpretationPanel({ analysis, notModelled, classifierTopGenes }: {
  analysis: RnaSeqExpressionResult;
  notModelled?: string[];
  classifierTopGenes?: ClassifierTopGene[];
}) {
  const [de, setDe] = useState<DeRow[] | null>(null);
  const [go, setGo] = useState<GoRow[]>([]);
  const s = analysis.summary;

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
          gene: r.gene,
          symbol: r.gene_symbol || r.gene,
          entrez: r.entrez_id || '',
          baseMean: Number(r.baseMean ?? r.base_mean),
          log2fc: Number(r.log2FoldChange ?? r.log2_fold_change),
          padj: Number(r.padj),
          direction: r.direction || '',
        })));
      setGo(goRows.map(r => ({
        goId: r.go_id, term: r.term, ontology: r.ontology, direction: r.direction,
        foldEnrichment: Number(r.fold_enrichment), padj: Number(r.padj),
        overlap: Number(r.overlap),
        genes: (r.genes || '').split(';').map(g => g.trim()).filter(Boolean),
      })).filter(r => r.term && Number.isFinite(r.padj)));
    })();
    return () => { active = false; };
  }, [analysis]);

  const significant = (de ?? []).filter(r => r.padj < s.alpha);
  const upInTest = significant.filter(r => r.log2fc > 0).sort((a, b) => a.padj - b.padj);
  const upInRef = significant.filter(r => r.log2fc < 0).sort((a, b) => a.padj - b.padj);
  const topGo = [...go].sort((a, b) => a.padj - b.padj).slice(0, 6);

  // Gene -> GO terms (only terms from this run's significant enrichment table)
  const geneGo = new Map<string, string[]>();
  for (const row of go) for (const g of row.genes) {
    const list = geneGo.get(g) ?? [];
    if (list.length < 3 && !list.includes(row.term)) list.push(row.term);
    geneGo.set(g, list);
  }

  // Classifier top genes grouped by family: GO term membership first,
  // symbol-prefix family second, each labelled with its source.
  const classifierGroups = new Map<string, { source: string; genes: ClassifierTopGene[] }>();
  for (const gene of classifierTopGenes ?? []) {
    const goTerms = geneGo.get(gene.symbol) ?? (gene.entrez ? geneGo.get(gene.entrez) ?? [] : []);
    const family = symbolFamily(gene.symbol);
    const key = family ?? goTerms[0] ?? 'No family annotation in this run';
    const source = family ? 'gene-symbol family' : goTerms[0] ? 'GO term in this run' : 'unannotated here';
    const group = classifierGroups.get(key) ?? { source, genes: [] };
    group.genes.push(gene);
    classifierGroups.set(key, group);
  }

  const geneCard = (row: DeRow) => {
    const terms = geneGo.get(row.symbol) ?? (row.entrez ? geneGo.get(row.entrez) ?? [] : []);
    const family = symbolFamily(row.symbol);
    return <li key={`${row.gene}-${row.symbol}`} className="rounded-lg border border-glass-border bg-surface-1 p-3">
      <p className="text-sm font-semibold">{row.symbol}
        {row.entrez && <span className="ml-2 font-mono text-[11px] font-normal text-text-muted">Entrez {row.entrez}</span>}</p>
      <p className="mt-1 font-mono text-xs text-text-secondary">
        log2FC {fmtFc(row.log2fc)} · padj {fmtPadj(row.padj)}
        {Number.isFinite(row.baseMean) && <> · baseMean {row.baseMean.toFixed(1)}</>}
      </p>
      <p className="mt-1 text-xs leading-5 text-text-secondary">
        {Math.abs(row.log2fc) >= 1
          ? `About ${Math.pow(2, Math.abs(row.log2fc)).toFixed(1)}× ${row.log2fc > 0 ? `higher in ${s.test_level}` : `higher in ${s.reference_level}`}.`
          : `Modestly ${row.log2fc > 0 ? `higher in ${s.test_level}` : `higher in ${s.reference_level}`}.`}
        {family && <> Family: {family} (gene-symbol family).</>}
      </p>
      {terms.length > 0 && <p className="mt-1 text-[11px] leading-4 text-text-muted">
        In significant GO terms from this run: {terms.join(' · ')}</p>}
    </li>;
  };

  return <section className="data-card space-y-4 p-5" aria-label="Biological interpretation">
    <div>
      <h2 className="font-semibold">What this means biologically</h2>
      <p className="mt-1 text-xs leading-5 text-text-muted">
        Deterministic interpretation generated only from this run&apos;s computed DESeq2,
        GO-enrichment and classifier values — every claim shows its number. No AI model
        wrote this. Interpretation, not proof: association in this dataset, not a
        demonstrated mechanism or a clinical finding.
      </p>
    </div>

    {de === null && <p role="status" className="text-sm text-text-secondary">Reading the computed result tables…</p>}

    {de !== null && <>
      <p className="text-sm leading-6">
        Comparing <strong>{s.test_level}</strong> against <strong>{s.reference_level}</strong> across{' '}
        {s.samples} samples, {s.significant.toLocaleString()} of {s.genes_kept.toLocaleString()} tested genes
        passed padj &lt; {s.alpha}: {s.up.toLocaleString()} higher in {s.test_level} and{' '}
        {s.down.toLocaleString()} higher in {s.reference_level}
        {s.design ? <> under design <span className="font-mono text-xs">{s.design}</span></> : null}.
        {significant.length === 0 && ' No gene passed the significance threshold, so no gene-level interpretation is offered.'}
      </p>

      {upInTest.length > 0 && <div className="space-y-2">
        <h3 className="text-sm font-semibold">Strongest signals higher in {s.test_level}</h3>
        <ul className="grid gap-2 sm:grid-cols-2">{upInTest.slice(0, 6).map(geneCard)}</ul>
      </div>}
      {upInRef.length > 0 && <div className="space-y-2">
        <h3 className="text-sm font-semibold">Strongest signals higher in {s.reference_level}</h3>
        <ul className="grid gap-2 sm:grid-cols-2">{upInRef.slice(0, 6).map(geneCard)}</ul>
      </div>}

      {topGo.length > 0 && <div className="space-y-2">
        <h3 className="text-sm font-semibold">Biological processes / components over-represented</h3>
        <ul className="space-y-2">
          {topGo.map(row => <li key={`${row.goId}-${row.direction}`} className="rounded-lg border border-glass-border bg-surface-1 p-3 text-sm">
            <span className="font-semibold">{row.term}</span>
            <span className="ml-2 font-mono text-[11px] text-text-muted">{row.goId}</span>
            <p className="mt-1 text-xs leading-5 text-text-secondary">
              {Number.isFinite(row.foldEnrichment) && <>{row.foldEnrichment.toFixed(1)}× fold enrichment · </>}
              padj {fmtPadj(row.padj)} · {row.overlap} significant genes
              {row.direction ? <> · direction: {row.direction}</> : null}.
              {' '}Genes annotated to this term appear among the significant genes more often
              than expected from the tested background — a pattern to investigate, not proof
              the process caused the difference.
            </p>
          </li>)}
        </ul>
      </div>}
      {go.length === 0 && significant.length > 0 && <p className="text-sm text-text-secondary">
        No GO term passed significance in this run
        {s.enrichment?.significant_terms !== undefined ? ` (${s.enrichment.significant_terms} significant terms)` : ''},
        so no pathway-level interpretation is claimed.
      </p>}

      {(classifierTopGenes?.length ?? 0) > 0 && <div className="space-y-2">
        <h3 className="text-sm font-semibold">Genes the classifier relied on, grouped</h3>
        <p className="text-xs leading-5 text-text-secondary">
          Permutation importance describes the model, not biology. Grouping below uses only
          annotation present in this run; the source of each grouping is labelled.
        </p>
        <ul className="space-y-2">
          {[...classifierGroups.entries()].map(([name, group]) => <li key={name}
            className="rounded-lg border border-glass-border bg-surface-1 p-3 text-sm">
            <span className="font-semibold">{name}</span>
            <span className="ml-2 text-[11px] text-text-muted">({group.source})</span>
            <p className="mt-1 font-mono text-xs text-text-secondary">
              {group.genes.map(g => `${g.symbol} (${g.importance.toFixed(3)})`).join(' · ')}
            </p>
          </li>)}
        </ul>
      </div>}

      <div className="rounded-lg border border-glass-border bg-surface-1 p-3">
        <h3 className="text-sm font-semibold">Read this with these caveats</h3>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-xs leading-5 text-text-secondary">
          <li>PCA: PC1 explains {s.pca_percent_variance.PC1.toFixed(1)}% and PC2 {s.pca_percent_variance.PC2.toFixed(1)}%
            of variance — large PC1 share can reflect the group difference or a technical/batch effect;
            check the PCA and sample-distance figures before trusting gene-level claims.</li>
          {s.covariates?.length > 0
            ? <li>Adjusted for: {s.covariates.join(', ')} (in the design, so their recorded effect is not counted as the group effect).</li>
            : <li>No covariates were adjusted for in this design.</li>}
          {(notModelled?.length ?? 0) > 0 && <li>Recorded but not modelled: {notModelled!.join(', ')} —
            differences in these could still contribute to the signals above.</li>}
          {(s.design_warnings ?? []).map((w, i) => <li key={i}>{w}</li>)}
          {s.library_size_fold_range !== undefined && <li>Library sizes span a {s.library_size_fold_range.toFixed(1)}× range
            (DESeq2 size-factor normalisation applied; extreme range weakens comparability).</li>}
          <li>Fold changes are shrunk estimates ({s.lfc_shrinkage}); padj is Benjamini–Hochberg across tested genes.</li>
        </ul>
      </div>
    </>}
  </section>;
}
