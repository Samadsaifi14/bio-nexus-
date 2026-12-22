'use client';

import { useEffect, useState } from 'react';
import {
  ArrowRight,
  CheckCircle,
  Database,
  Dna,
  FileCsv,
  Flask,
  MagnifyingGlass,
  Table,
} from '@phosphor-icons/react';
import { BackButton, PageHeader } from '@/components/ui';
import { RnaSeqExpressionWorkspace } from '@/components/results/RnaSeqExpressionWorkspace';
import RnaSeqWorkflow from './RnaSeqWorkflow';
import FastqDemoPanel from './FastqDemoPanel';

type InputMode = 'geo' | 'counts' | 'fastq' | 'samplesheet';

const MODES: { id: InputMode; label: string; short: string; icon: typeof Database; blurb: string }[] = [
  {
    id: 'geo',
    label: 'GEO accession',
    short: 'GEO',
    icon: Database,
    blurb: 'Enter a GSE accession or search GEO. BioNexus retrieves the deposited raw-count matrix and GSM metadata — no manual download, no scattered tools.',
  },
  {
    id: 'counts',
    label: 'Raw count matrix',
    short: 'Counts',
    icon: FileCsv,
    blurb: 'Upload your own gene-by-sample raw counts with sample metadata. FPKM/TPM are never rounded into counts.',
  },
  {
    id: 'fastq',
    label: 'FASTQ reads',
    short: 'FASTQ',
    icon: Dna,
    blurb: 'The Nextflow route: fastp QC/trimming, Salmon quantification, tximport, then the same DESeq2 core. Free capped synthetic demo; production user FASTQ stays gated.',
  },
  {
    id: 'samplesheet',
    label: 'Sample sheet',
    short: 'Metadata',
    icon: Table,
    blurb: 'One metadata model for every route: sample, condition, covariates and strandedness, confirmed by you before anything runs.',
  },
];

const STEPS = ['Input', 'Confirm groups & design', 'Run pipeline', 'Results in one place'];

/**
 * Pipeline stages per route, with honest provider labels. GEO/count routes
 * start from deposited or uploaded raw counts, so read trimming and
 * quantification genuinely do not run — the diagram says so instead of
 * implying FastQC/Trimmomatic executed.
 */
const STAGES: Record<InputMode, { name: string; provider: string; runs: boolean }[]> = {
  geo: [
    { name: 'Retrieve counts + GSM metadata', provider: 'NCBI GEO / NCBI count matrix', runs: true },
    { name: 'Validate raw counts', provider: 'BioNexus count-evidence check', runs: true },
    { name: 'Read QC / trimming', provider: 'Not run — deposited counts, no reads', runs: false },
    { name: 'Quantification', provider: 'Not run — counts already deposited', runs: false },
    { name: 'QC · PCA · heatmaps', provider: 'R / DESeq2 VST', runs: true },
    { name: 'Differential expression', provider: 'DESeq2 negative-binomial GLM', runs: true },
    { name: 'Volcano · MA · enrichment', provider: 'R figures · GO ORA / fgsea', runs: true },
  ],
  counts: [
    { name: 'Upload counts + metadata', provider: 'Your files, validated server-side', runs: true },
    { name: 'Validate raw counts', provider: 'BioNexus count-evidence check', runs: true },
    { name: 'Read QC / trimming', provider: 'Not run — counts supplied directly', runs: false },
    { name: 'Quantification', provider: 'Not run — counts supplied directly', runs: false },
    { name: 'QC · PCA · heatmaps', provider: 'R / DESeq2 VST', runs: true },
    { name: 'Differential expression', provider: 'DESeq2 negative-binomial GLM', runs: true },
    { name: 'Volcano · MA · enrichment', provider: 'R figures · GO ORA / fgsea', runs: true },
  ],
  fastq: [
    { name: 'Validate sample sheet + FASTQ', provider: 'Nextflow VALIDATE_INPUTS · SHA-256', runs: true },
    { name: 'Read QC / trimming', provider: 'fastp, per sample in parallel', runs: true },
    { name: 'Quantification', provider: 'Salmon quasi-mapping, per sample', runs: true },
    { name: 'Gene counts', provider: 'tximport, length-aware offsets', runs: true },
    { name: 'QC · PCA · heatmaps', provider: 'R / DESeq2 VST', runs: true },
    { name: 'Differential expression', provider: 'DESeq2 negative-binomial GLM', runs: true },
    { name: 'Trace + provenance package', provider: 'Nextflow trace · checksums · 24 h expiry', runs: true },
  ],
  samplesheet: [
    { name: 'Sample identities', provider: 'One row per biological sample', runs: true },
    { name: 'Condition + covariates', provider: 'Your confirmation gate', runs: true },
    { name: 'Design rank check', provider: 'Full-rank or the run fails closed', runs: true },
    { name: 'Then GEO, counts or FASTQ route', provider: 'Same DESeq2 core for every input', runs: true },
  ],
};

export default function NgsWorkspace() {
  const [mode, setMode] = useState<InputMode>('geo');
  useEffect(() => {
    const onMode = (event: Event) => {
      const next = (event as CustomEvent<string>).detail;
      if (next === 'geo' || next === 'counts' || next === 'fastq' || next === 'samplesheet') {
        setMode(next);
        window.scrollTo({ top: 0, behavior: 'smooth' });
      }
    };
    window.addEventListener('bionexus:ngs-mode', onMode);
    return () => window.removeEventListener('bionexus:ngs-mode', onMode);
  }, []);
  const active = MODES.find(item => item.id === mode) ?? MODES[0];

  return (
    <div className="scientific-page mx-auto w-full max-w-7xl space-y-6 pb-12 text-left">
      <BackButton />
      <PageHeader
        title="NGS platform"
        subtitle="One place for the whole RNA-seq pipeline — GEO accession, raw counts, FASTQ or sample sheet in; heatmap, volcano plot, log2 fold changes, enrichment and a downloadable result package out. No scattered tools."
      />

      <ol className="ngs-stepper" aria-label="Pipeline progress">
        {STEPS.map((step, index) => (
          <li key={step} className={index === 0 ? 'is-current' : ''}>
            <span className="ngs-stepper-dot" aria-hidden="true">{index + 1}</span>
            <span>{step}</span>
          </li>
        ))}
      </ol>

      <section className="data-card ngs-hub-card" aria-label="Choose how your data enters the pipeline">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-2xl">
            <h2 className="text-base font-semibold">How does your data enter?</h2>
            <p className="mt-1 text-sm leading-6 text-text-secondary">{active.blurb}</p>
          </div>
          <span className="badge badge-cyan">
            {mode === 'fastq' ? 'Demo free · production gated' : 'Free on current infrastructure'}
          </span>
        </div>

        <div className="ngs-segmented" role="tablist" aria-label="Input type">
          {MODES.map(item => {
            const Icon = item.icon;
            const selected = item.id === mode;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setMode(item.id)}
                className={`ngs-segment ${selected ? 'is-active' : ''}`}
              >
                <Icon size={17} aria-hidden="true" />
                <span className="hidden sm:inline">{item.label}</span>
                <span className="sm:hidden">{item.short}</span>
              </button>
            );
          })}
        </div>

        <div className="ngs-pipeline" aria-label={`Pipeline stages for ${active.label}`}>
          {STAGES[mode].map((stage, index) => (
            <div key={stage.name} className="ngs-stage-wrap">
              <div className={`ngs-stage ${stage.runs ? '' : 'is-skipped'}`}>
                <p className="flex items-center gap-1.5 text-xs font-semibold">
                  {stage.runs
                    ? <CheckCircle size={14} className="shrink-0 text-accent-cyan" aria-hidden="true" />
                    : <span className="ngs-stage-skip" aria-hidden="true">—</span>}
                  {stage.name}
                </p>
                <p className="mt-1 text-[11px] leading-4 text-text-muted">{stage.provider}</p>
              </div>
              {index < STAGES[mode].length - 1 && (
                <ArrowRight size={14} className="ngs-stage-arrow" aria-hidden="true" />
              )}
            </div>
          ))}
        </div>
        <p className="text-xs leading-5 text-text-muted">
          Honest route labelling: stages marked “not run” genuinely do not execute on that route.
          A run is only labelled with a tool that actually produced its output.
        </p>
      </section>

      {mode === 'geo' && <RnaSeqWorkflow embedded />}
      {mode === 'counts' && (
        <section className="space-y-6" aria-label="Raw count matrix analysis">
          <RnaSeqExpressionWorkspace />
        </section>
      )}
      {mode === 'fastq' && (
        <section className="space-y-6" aria-label="FASTQ pipeline">
          <div className="data-card ngs-hub-card">
            <FastqDemoPanel />
          </div>
          <div className="data-card ngs-hub-card space-y-2">
            <h3 className="text-sm font-semibold">What runs today, and what is gated</h3>
            <p className="text-sm leading-6 text-text-secondary">
              Proven end to end on the capped synthetic control: Nextflow DSL2
              fastp → Salmon → tximport → DESeq2, all seven processes in the
              trace, exit 0. Mode is <span className="font-mono">demo_only</span> —
              the synthetic demo above runs free on this deployment.
            </p>
            <p className="text-sm leading-6 text-text-secondary">
              Production user FASTQ uploads stay gated pending a budget-capped
              compute decision, so no upload form is shown rather than a
              disabled one. GEO accessions and raw count matrices run free
              today in the tabs above.
            </p>
          </div>
        </section>
      )}
      {mode === 'samplesheet' && (
        <section className="data-card ngs-hub-card space-y-4" aria-label="Sample sheet and metadata">
          <h2 className="text-base font-semibold">One sample sheet for every route</h2>
          <p className="max-w-3xl text-sm leading-6 text-text-secondary">
            Groups are never guessed silently. Whether samples come from GEO metadata, your count
            matrix or a FASTQ sample sheet, you review every sample, its condition and covariates,
            and the statistical design formula before anything runs.
          </p>
          <ul className="space-y-3 sm:hidden">
            <li className="rounded-lg border border-glass-border bg-surface-1 p-3"><p className="font-mono text-xs font-semibold">sample</p><p className="mt-1 text-xs leading-5 text-text-secondary">Biological sample identity — repeated lanes are not replicates</p><p className="mt-1 break-words font-mono text-[11px] text-text-muted">Example: GSM… / patient_01</p></li>
            <li className="rounded-lg border border-glass-border bg-surface-1 p-3"><p className="font-mono text-xs font-semibold">condition</p><p className="mt-1 text-xs leading-5 text-text-secondary">Group being compared; reference vs test is explicit</p><p className="mt-1 break-words font-mono text-[11px] text-text-muted">Example: control / treated</p></li>
            <li className="rounded-lg border border-glass-border bg-surface-1 p-3"><p className="font-mono text-xs font-semibold">covariates</p><p className="mt-1 text-xs leading-5 text-text-secondary">Recorded factors adjusted for, e.g. batch, cell line, stage</p><p className="mt-1 break-words font-mono text-[11px] text-text-muted">Example: ~batch + condition</p></li>
            <li className="rounded-lg border border-glass-border bg-surface-1 p-3"><p className="font-mono text-xs font-semibold">fastq_1 / fastq_2</p><p className="mt-1 text-xs leading-5 text-text-secondary">Paired read files (FASTQ route only)</p><p className="mt-1 break-words font-mono text-[11px] text-text-muted">Example: sample_R1.fastq.gz</p></li>
            <li className="rounded-lg border border-glass-border bg-surface-1 p-3"><p className="font-mono text-xs font-semibold">strandedness</p><p className="mt-1 text-xs leading-5 text-text-secondary">Library strandedness for quantification</p><p className="mt-1 break-words font-mono text-[11px] text-text-muted">Example: forward / reverse / unstranded</p></li>
          </ul>
          <div className="hidden overflow-x-auto rounded-lg sm:block border border-glass-border">
            <table className="w-full min-w-[560px] text-left text-xs">
              <thead>
                <tr className="border-b border-glass-border bg-surface-1">
                  <th className="px-3 py-2 font-semibold">Column</th>
                  <th className="px-3 py-2 font-semibold">Meaning</th>
                  <th className="px-3 py-2 font-semibold">Example</th>
                </tr>
              </thead>
              <tbody className="[&_td]:px-3 [&_td]:py-2 [&_tr]:border-b [&_tr]:border-glass-border/50">
                <tr><td className="font-mono">sample</td><td>Biological sample identity — repeated lanes are not replicates</td><td className="font-mono">GSM… / patient_01</td></tr>
                <tr><td className="font-mono">condition</td><td>Group being compared; reference vs test is explicit</td><td className="font-mono">control / treated</td></tr>
                <tr><td className="font-mono">covariates</td><td>Recorded factors adjusted for, e.g. batch, cell line, stage</td><td className="font-mono">~batch + condition</td></tr>
                <tr><td className="font-mono">fastq_1 / fastq_2</td><td>Paired read files (FASTQ route only)</td><td className="font-mono">sample_R1.fastq.gz</td></tr>
                <tr><td className="font-mono">strandedness</td><td>Library strandedness for quantification</td><td className="font-mono">forward / reverse / unstranded</td></tr>
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap gap-3">
            <button type="button" className="btn-primary" onClick={() => setMode('geo')}>
              <MagnifyingGlass size={16} aria-hidden="true" /> Start from a GEO accession
            </button>
            <button type="button" className="btn-secondary" onClick={() => setMode('counts')}>
              <FileCsv size={16} aria-hidden="true" /> Upload a count matrix
            </button>
            <button type="button" className="btn-secondary" onClick={() => setMode('fastq')}>
              <Flask size={16} aria-hidden="true" /> FASTQ route
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
