'use client';

import { useState, useCallback, useEffect } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { CircleNotch as LoaderCircle, ArrowSquareOut as ExternalLink, GitBranch, CaretDown as ChevronDown, CaretRight as ChevronRight, Dna } from '@phosphor-icons/react';
import { fadeUp } from '@/lib/animations';
import { searchPathways, searchKEGGPathways, runEnrichment } from '@/lib/api';
import { extractErrorMessage } from '@/lib/errors';
import type { PathwayResult, KEGGPathwayResult, EnrichmentResult } from '@/lib/api';
import { useAuditTrail } from '@/hooks/useAuditTrail';
import CustomGeneSetEnrichment from '@/components/results/CustomGeneSetEnrichment';
import PathwayDiagram from '@/components/results/PathwayDiagram';
import { BackButton, PageHeader, ClaySegmented, CriticalButton, FlatInput, FlatTextarea } from '@/components/ui';
import { AIResultSummary } from '@/components/results/AIResultSummary';
import { consumeParam, getAnalysisHandoff } from '@/lib/cross-link';
import { downloadJson, downloadTsv } from '@/lib/export-utils';

type Tab = 'reactome' | 'kegg' | 'enrichment' | 'custom';

const fmtExp = (v: number | null | undefined): string =>
  v != null && isFinite(v) ? v.toExponential(2) : '—';

export default function PathwayPage() {
  const [tab, setTab] = useState<Tab>('reactome');
  const [query, setQuery] = useState('');
  const [reactomeResults, setReactomeResults] = useState<PathwayResult[] | null>(null);
  const [keggResults, setKeggResults] = useState<KEGGPathwayResult[] | null>(null);
  const [enrichmentResult, setEnrichmentResult] = useState<EnrichmentResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedDiagram, setExpandedDiagram] = useState<string | null>(null);
  const [expandedKEGG, setExpandedKEGG] = useState<string | null>(null);
  const [geneInput, setGeneInput] = useState('');
  const audit = useAuditTrail();

  useEffect(() => {
    const handoff = getAnalysisHandoff();
    const stored = consumeParam('pathway_query') || handoff?.geneName || handoff?.resolvedAccession || null;
    if (stored) setQuery(stored);

    const identifiers = (handoff?.pathwayIdentifiers || [
      handoff?.geneName,
      handoff?.resolvedAccession,
    ]).filter((value): value is string => Boolean(value));
    if (identifiers.length > 0) setGeneInput(Array.from(new Set(identifiers)).join('\n'));
  }, []);

  const handleSearch = useCallback(async () => {
    if (!query.trim()) return;
    const inputSummary = `tab:${tab},query:${query.trim()}`;
    audit.emitStarted('pathway_search', 'Pathway', inputSummary);
    setLoading(true);
    setError(null);
    setExpandedDiagram(null);
    try {
      if (tab === 'reactome') {
        setKeggResults(null);
        setEnrichmentResult(null);
        const res = await searchPathways(query.trim());
        setReactomeResults(res.results);
      } else if (tab === 'kegg') {
        setReactomeResults(null);
        setEnrichmentResult(null);
        const res = await searchKEGGPathways(query.trim());
        setKeggResults(res.results);
      }
      audit.emitSuccess('pathway_search', 'Pathway', inputSummary, `tab:${tab}`);
    } catch (err: unknown) {
      const errMsg = extractErrorMessage(err, 'Search failed');
      audit.emitFailed('pathway_search', 'Pathway', inputSummary, errMsg);
      setError(errMsg);
    } finally {
      setLoading(false);
    }
  }, [query, tab, audit]);

  const handleEnrichment = useCallback(async () => {
    const ids = geneInput.trim().split(/[\n,]+/).map(s => s.trim()).filter(Boolean);
    if (ids.length === 0) return;
    const inputSummary = `genes:${ids.length}`;
    audit.emitStarted('pathway_enrichment', 'Pathway', inputSummary);
    setLoading(true);
    setError(null);
    try {
      const res = await runEnrichment(ids);
      setEnrichmentResult(res);
      audit.emitSuccess('pathway_enrichment', 'Pathway', inputSummary, `hits:${res?.pathways?.length ?? 0}`);
    } catch (err: unknown) {
      const errMsg = extractErrorMessage(err, 'Enrichment analysis failed');
      audit.emitFailed('pathway_enrichment', 'Pathway', inputSummary, errMsg);
      setError(errMsg);
    } finally {
      setLoading(false);
    }
  }, [geneInput, audit]);

  return (
    <div className="max-w-3xl">
      <BackButton />

      <PageHeader title="Pathway Analysis" subtitle="Map your genes or proteins to biological pathways from Reactome and KEGG, or run pathway enrichment analysis." />

      <ClaySegmented
        className="mb-6"
        options={[
          { value: 'reactome', label: 'Reactome' },
          { value: 'kegg', label: 'KEGG' },
          { value: 'enrichment', label: 'Enrichment' },
          { value: 'custom', label: 'Custom background' },
        ]}
        value={tab}
        onChange={(t) => { setTab(t); setError(null); }}
      />

      {(tab === 'reactome' || tab === 'kegg') && (
        <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="data-card p-5 mb-6">
          <div className="flex gap-3">
            <FlatInput
              type="text"
              value={query}
              onChange={(e) => { setQuery(e.target.value); setReactomeResults(null); setKeggResults(null); setError(null); }}
              onKeyDown={(e) => e.key === 'Enter' && handleSearch()}
              placeholder={tab === 'reactome' ? 'e.g. TP53, BRCA1, EGFR' : 'e.g. TP53, BRCA1'}
              className="flex-1"
            />
            <CriticalButton onClick={handleSearch} disabled={loading || !query.trim()}>
              {loading ? <LoaderCircle className="w-4 h-4 animate-spin" /> : <GitBranch className="w-4 h-4" />}
              Search
            </CriticalButton>
          </div>
          <div className="flex gap-3 mt-3">
            <button onClick={() => { setQuery('TP53'); setError(null); }} className="text-xs text-accent-cyan hover:text-accent-cyan/80 underline">TP53 (p53)</button>
            <button onClick={() => { setQuery('BRCA1'); setError(null); }} className="text-xs text-accent-cyan hover:text-accent-cyan/80 underline">BRCA1</button>
            <button onClick={() => { setQuery('EGFR'); setError(null); }} className="text-xs text-accent-cyan hover:text-accent-cyan/80 underline">EGFR</button>
          </div>
        </motion.div>
      )}

      {tab === 'enrichment' && (
        <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="data-card p-5 mb-6">
          <p className="text-sm text-text-secondary mb-3">Paste gene or protein identifiers (one per line or comma-separated) to find over-represented pathways.</p>
          <FlatTextarea
            value={geneInput}
            onChange={(e) => { setGeneInput(e.target.value); setEnrichmentResult(null); setError(null); }}
            placeholder={`TP53\nBRCA1\nEGFR\nMYC\nPTEN`}
            rows={6}
            className="w-full mb-3"
          />
          <CriticalButton onClick={handleEnrichment} disabled={loading || !geneInput.trim()}>
            {loading ? <LoaderCircle className="w-4 h-4 animate-spin" /> : <Dna className="w-4 h-4" />}
            Analyze
          </CriticalButton>
        </motion.div>
      )}

      {tab === 'custom' && <CustomGeneSetEnrichment />}

      {error && <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="glass-card p-4 border border-error/20"><p className="text-sm text-error">{error}</p></motion.div>}

      {tab === 'reactome' && reactomeResults && (
        <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="space-y-3">
          <AIResultSummary toolName="pathway" result={{ query, results: reactomeResults } as unknown as Record<string, unknown>} />
          <p className="text-xs text-text-muted mb-2">{reactomeResults.length} pathway{reactomeResults.length !== 1 ? 's' : ''} found</p>
          {reactomeResults.length === 0 ? (
            <div className="glass-card p-6 text-center"><p className="text-sm text-text-secondary">No pathways found</p></div>
          ) : (
            reactomeResults.map((p) => (
<div key={p.pathway_id} className="data-card overflow-hidden">
                  <button
                    onClick={() => setExpandedDiagram(expandedDiagram === p.pathway_id ? null : p.pathway_id)}
                    className="w-full p-4 flex items-center justify-between hover:bg-surface-2 transition cursor-pointer text-left"
                  >
                    <div>
                      <p className="text-sm font-medium text-text-primary">{p.name}</p>
                      <p className="text-xs text-text-muted mt-0.5">{p.pathway_id} · {p.species}</p>
                      <p className="text-[11px] text-text-secondary">Pathway membership is predicted, not experimentally confirmed for all listed genes.</p>
                    </div>
                  <div className="flex items-center gap-2">
                    <a href={p.url} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()} className="text-text-muted hover:text-accent-cyan transition">
                      <ExternalLink className="w-4 h-4" />
                    </a>
                    {expandedDiagram === p.pathway_id ? <ChevronDown className="w-4 h-4 text-text-muted" /> : <ChevronRight className="w-4 h-4 text-text-muted" />}
                  </div>
                </button>
                <AnimatePresence>
                  {expandedDiagram === p.pathway_id && (
                    <motion.div
                      initial={{ height: 0, opacity: 0 }}
                      animate={{ height: 'auto', opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }}
                      transition={{ duration: 0.3 }}
                      className="overflow-hidden border-t border-glass-border"
                    >
                      <div className="p-4">
                        <PathwayDiagram stId={p.pathway_id} geneName={query} />
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            ))
          )}
        </motion.div>
      )}

      {tab === 'kegg' && keggResults && (
        <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="space-y-3">
          <AIResultSummary toolName="pathway" result={{ query, results: keggResults } as unknown as Record<string, unknown>} />
          <p className="text-xs text-text-muted mb-2">{keggResults.length} pathway{keggResults.length !== 1 ? 's' : ''} found</p>
          {keggResults.length === 0 ? (
            <div className="glass-card p-6 text-center"><p className="text-sm text-text-secondary">No pathways found</p></div>
          ) : (
            keggResults.map((p) => (
<div key={p.pathway_id} className="data-card overflow-hidden">
                  <button
                    onClick={() => setExpandedKEGG(expandedKEGG === p.pathway_id ? null : p.pathway_id)}
                    className="w-full p-4 flex items-center justify-between hover:bg-surface-2 transition cursor-pointer text-left"
                  >
                    <div className="flex items-center gap-3">
                      <img loading="lazy" decoding="async" src={p.image_url} alt="" className="w-16 h-12 object-contain rounded border border-glass-border shrink-0" />
                      <div>
                        <p className="text-sm font-medium text-text-primary">{p.name}</p>
                        <p className="text-xs text-text-muted mt-0.5">{p.pathway_id} · {p.organism}</p>
                        <p className="text-[11px] text-text-secondary">Pathway membership is predicted, not experimentally confirmed for all listed genes.</p>
                      </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <a href={p.url} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()} className="text-text-muted hover:text-accent-cyan transition">
                      <ExternalLink className="w-4 h-4" />
                    </a>
                    {expandedKEGG === p.pathway_id ? <ChevronDown className="w-4 h-4 text-text-muted" /> : <ChevronRight className="w-4 h-4 text-text-muted" />}
                  </div>
                </button>
                <AnimatePresence>
                  {expandedKEGG === p.pathway_id && (
                    <motion.div
                      initial={{ height: 0, opacity: 0 }}
                      animate={{ height: 'auto', opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }}
                      transition={{ duration: 0.3 }}
                      className="overflow-hidden border-t border-glass-border"
                    >
                      <div className="p-4 flex justify-center">
                        <img loading="lazy" decoding="async" src={p.image_url} alt={p.name} className="max-w-full rounded border border-glass-border" />
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            ))
          )}
        </motion.div>
      )}

{tab === 'enrichment' && enrichmentResult && (
        <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="space-y-3">
          <AIResultSummary toolName="pathway_enrichment" result={enrichmentResult as unknown as Record<string, unknown>} />
          <div className="rounded-xl border border-glass-border bg-surface-0 px-4 py-3 space-y-1.5">
            <p className="text-xs text-text-secondary">
              Provider: <span className="text-text-primary font-medium">{enrichmentResult.provider_label ?? enrichmentResult.provider ?? '—'}</span>
              {enrichmentResult.method ? ` · ${enrichmentResult.method}` : ''}
            </p>
            {enrichmentResult.significance_note && (
              <p className="text-[11px] leading-4 text-text-muted">{enrichmentResult.significance_note}</p>
            )}
            {enrichmentResult.degraded && (
              <p className="text-[11px] leading-4 text-amber-300">
                Degraded result — primary provider unavailable. Provider attempts:{' '}
                {(enrichmentResult.provider_attempts ?? []).map(a => `${a.provider}:${a.status}`).join(', ')}
              </p>
            )}
            {/* IMPORTANT LIMITATIONS (honest relabeling): */}
            <p className="text-[11px] leading-4 text-text-muted">
              Pathway enrichment identifies statistically over-represented categories from 
              genome-wide annotation databases. Pathway membership is predicted, not 
              experimentally confirmed for all listed genes. Significance thresholds 
              (FDR/p-adjusted) are approximate; multiple-testing correction depends on 
              the provider's method. Biological interpretation should be validated 
              experimentally. This analysis does not claim disease association or 
              therapeutic target prioritization.
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-text-muted">Top {Math.min(20, enrichmentResult.pathways.length)} displayed / {enrichmentResult.pathways.length} returned by provider</p>
            <div className="flex gap-2">
              <button className="btn-ghost text-xs px-2 py-1" onClick={() => downloadTsv(
                ['Stable ID', 'Name', 'Species', 'Found', 'Total', 'Gene ratio', 'Reactome p', 'Reactome FDR', 'Adjusted p', 'Provider', 'Correction'],
                enrichmentResult.pathways.map(pw => [pw.stId, pw.name, pw.species, String(pw.entitiesFound), String(pw.entitiesTotal), String(pw.geneRatio), String(pw.reactomePValue ?? ''), String(pw.reactomeFDR ?? ''), String(pw.adjustedPValue ?? ''), pw.provider ?? '', pw.correction_method ?? '']),
                'pathway-enrichment-all.tsv'
              )}>Download all pathways</button>
              <button className="btn-ghost text-xs px-2 py-1" onClick={() => downloadJson(enrichmentResult, 'pathway-enrichment-full.json')}>Download full result JSON</button>
            </div>
          </div>
          {enrichmentResult.pathways.length === 0 ? (
            <div className="glass-card p-6 text-center"><p className="text-sm text-text-secondary">No enriched pathways returned by the provider.</p></div>
          ) : (
            enrichmentResult.pathways.slice(0, 20).map((pw) => {
              const isReactome = pw.diagram_provider === 'reactome' || pw.provider === 'reactome' || pw.stId.startsWith('R-HSA-');
              return (
              <div key={pw.stId} className="data-card overflow-hidden">
                <button
                  onClick={() => setExpandedDiagram(expandedDiagram === pw.stId ? null : pw.stId)}
                  className="w-full p-4 flex items-center justify-between hover:bg-surface-2 transition cursor-pointer text-left"
                >
                  <div>
                    <p className="text-sm font-medium text-text-primary">{pw.name}</p>
                    <p className="text-xs text-text-muted mt-0.5">
                      {pw.stId} · {pw.species} · {pw.entitiesFound}/{pw.entitiesTotal} genes · gene ratio {pw.geneRatio ? pw.geneRatio.toFixed(3) : '—'}
                      {isReactome
                        ? <> · p {fmtExp(pw.entitiesPValue)} · FDR {fmtExp(pw.entitiesFDR)}</>
                        : <> · adjusted p {fmtExp(pw.adjustedPValue)} ({pw.correction_method ?? pw.significance_source ?? 'provider-correction'})</>}
                    </p>
                  </div>
                  {expandedDiagram === pw.stId ? <ChevronDown className="w-4 h-4 text-text-muted" /> : <ChevronRight className="w-4 h-4 text-text-muted" />}
                </button>
                <AnimatePresence>
                  {expandedDiagram === pw.stId && (
                    <motion.div
                      initial={{ height: 0, opacity: 0 }}
                      animate={{ height: 'auto', opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }}
                      transition={{ duration: 0.3 }}
                      className="overflow-hidden border-t border-glass-border"
                    >
                      <div className="p-4">
                        {isReactome
                          ? <PathwayDiagram stId={pw.stId} />
                          : <p className="text-xs text-text-muted">No interactive diagram available for {pw.stId} ({pw.significance_source ?? pw.provider ?? 'provider'}).</p>}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
              );
            })
          )}
        </motion.div>
      )}
    </div>
  );
}
