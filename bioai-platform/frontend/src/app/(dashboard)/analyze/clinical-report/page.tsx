'use client';

import { useState } from 'react';
import { apiUrl } from '@/lib/api';

type Variant = {
  chrom: string; pos: number; ref: string; alt: string;
  depth: number | null; vaf: number | null;
  vep?: { gene?: string; transcript?: string; hgvs_c?: string; hgvs_p?: string;
          exon?: string; consequence?: string };
  civic?: { matched_variant?: string | null;
            evidence?: { level: string; type: string; significance: string;
                         disease: string; disease_match: boolean; therapies: string[] }[] };
  classification: { tier: string; rules: string[] };
  trials?: { nct_id: string; title: string; phase: string; status: string }[];
};
type Report = {
  report_id: string; result_banner: string; tier_counts: Record<string, number>;
  variants: Variant[]; sources: { source: string; state: string; detail?: string }[];
  limitations: string[]; report_html: string; synthetic_demo: boolean;
};

const card = 'rounded-2xl border border-[#D6E1D9] bg-[#FFFFFD] p-4 sm:p-6 shadow-sm';
const input = 'w-full rounded-xl border border-[#D6E1D9] bg-white px-3 py-2 text-sm text-[#203C38]';

export default function ClinicalReportPage() {
  const [vcf, setVcf] = useState('');
  const [tumour, setTumour] = useState('pancreatic cancer');
  const [label, setLabel] = useState('');
  const [synthetic, setSynthetic] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [report, setReport] = useState<Report | null>(null);

  async function loadDemo() {
    setError('');
    try {
      const r = await fetch(apiUrl('/api/clinical-report/demo-vcf'));
      const d = await r.json();
      setVcf(d.vcf_text); setSynthetic(true); setLabel('synthetic demo');
    } catch { setError('Could not load the demo VCF — backend may be waking up. Try again.'); }
  }

  async function run() {
    setBusy(true); setError(''); setReport(null);
    try {
      const r = await fetch(apiUrl('/api/clinical-report/analyze'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ vcf_text: vcf, tumour_type: tumour,
                               sample_label: label, synthetic_demo: synthetic }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || `Request failed (${r.status})`);
      setReport(d);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Analysis failed.');
    } finally { setBusy(false); }
  }

  function download(name: string, content: string, type: string) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([content], { type }));
    a.download = name; a.click(); URL.revokeObjectURL(a.href);
  }

  const key = report?.variants.filter(v => ['I', 'II'].includes(v.classification.tier)) ?? [];

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 sm:p-6">
      <div className="rounded-2xl bg-[#A54D45] p-3 text-center font-bold text-white">
        RESEARCH USE ONLY — NOT FOR CLINICAL DECISIONS
      </div>
      <header>
        <h1 className="text-2xl font-semibold text-[#203C38]">Somatic Variant Report</h1>
        <p className="mt-1 text-sm text-[#4C6761]">
          Upload a targeted-panel VCF (SNV/indel). BioNexus annotates it with Ensembl VEP,
          matches CIViC somatic evidence, assigns AMP-ASCO-CAP-style tiers with the rules
          shown, and lists recruiting trials. The VCF is processed in-request and not stored.
          Do not enter patient identifiers.
        </p>
      </header>

      <section className={card + ' space-y-3'}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-sm text-[#203C38]">Tumour type
            <input className={input} value={tumour} onChange={e => setTumour(e.target.value)} />
          </label>
          <label className="text-sm text-[#203C38]">Sample label (non-identifying)
            <input className={input} value={label} onChange={e => setLabel(e.target.value)} />
          </label>
        </div>
        <label className="block text-sm text-[#203C38]">VCF file
          <input type="file" accept=".vcf,.txt" className={input}
            onChange={async e => { const f = e.target.files?.[0];
              if (f) { setVcf(await f.text()); setSynthetic(false); } }} />
        </label>
        <textarea className={input + ' font-mono'} rows={8} value={vcf}
          placeholder="…or paste VCF text here"
          onChange={e => { setVcf(e.target.value); setSynthetic(false); }} />
        <div className="flex flex-wrap gap-2">
          <button onClick={loadDemo}
            className="rounded-xl border border-[#2C6F65] px-4 py-2 text-sm font-medium text-[#2C6F65]">
            Load synthetic demo VCF
          </button>
          <button onClick={run} disabled={busy || !vcf.trim()}
            className="rounded-xl bg-[#2C6F65] px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            {busy ? 'Annotating (VEP + CIViC + trials)…' : 'Generate report'}
          </button>
        </div>
        {synthetic && <p className="text-xs text-[#865C35]">Synthetic demo data — invented VAF/depth, not patient data.</p>}
        {error && <p className="rounded-xl bg-[#f6e3e1] p-3 text-sm text-[#A54D45]">{error}</p>}
      </section>

      {report && (
        <section className={card + ' space-y-4'}>
          <div className="rounded-xl bg-[#EAF2ED] p-4 text-center">
            <p className="font-semibold text-[#203C38]">{report.result_banner}</p>
            <p className="text-sm text-[#4C6761]">
              {report.report_id} · Tier I {report.tier_counts.I} · II {report.tier_counts.II} ·
              III {report.tier_counts.III} · IV {report.tier_counts.IV}
              {report.synthetic_demo ? ' · SYNTHETIC DEMO' : ''}
            </p>
          </div>

          <h2 className="font-semibold text-[#2C6F65]">Key findings (Tier I/II)</h2>
          {key.length === 0 ? <p className="text-sm">None in the supplied VCF.</p> : (
            <div className="overflow-x-auto"><table className="w-full text-sm">
              <thead><tr className="bg-[#2C6F65] text-left text-white">
                <th className="p-2">Gene</th><th className="p-2">Variant</th>
                <th className="p-2">Coverage / VAF</th><th className="p-2">Tier</th></tr></thead>
              <tbody>{key.map((v, i) => (
                <tr key={i} className="border-b border-[#D6E1D9]">
                  <td className="p-2">{v.vep?.gene ?? '—'}<br />
                    <span className="text-xs text-[#4C6761]">{v.vep?.transcript ?? ''}</span></td>
                  <td className="p-2">{v.vep?.hgvs_c ?? `chr${v.chrom}:${v.pos} ${v.ref}>${v.alt}`}<br />
                    <span className="text-xs text-[#4C6761]">{v.vep?.hgvs_p ?? ''}</span></td>
                  <td className="p-2">{v.depth ?? '—'}x / {v.vaf != null ? `${(v.vaf * 100).toFixed(1)}%` : '—'}</td>
                  <td className="p-2 font-semibold">Tier {v.classification.tier}</td>
                </tr>))}</tbody>
            </table></div>)}

          <h2 className="font-semibold text-[#2C6F65]">All variants &amp; why each tier</h2>
          <ul className="space-y-2 text-sm">
            {report.variants.map((v, i) => (
              <li key={i} className="rounded-xl bg-[#F1F6F2] p-3">
                <strong>{v.vep?.gene ?? `chr${v.chrom}:${v.pos}`} Tier {v.classification.tier}</strong>
                {' — '}{v.classification.rules.join(' ')}
                {(v.trials?.length ?? 0) > 0 && (
                  <span className="block text-[#4C6761]">
                    Recruiting trials: {v.trials!.map(t => t.nct_id).join(', ')}
                  </span>)}
              </li>))}
          </ul>

          <h2 className="font-semibold text-[#2C6F65]">Sources</h2>
          <ul className="text-sm">{report.sources.map((s, i) => (
            <li key={i}>{s.source}: <strong>{s.state}</strong>{s.detail ? ` — ${s.detail}` : ''}</li>))}
          </ul>
          <h2 className="font-semibold text-[#2C6F65]">Limitations</h2>
          <ul className="list-disc pl-5 text-sm">{report.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul>

          <div className="flex flex-wrap gap-2">
            <button className="rounded-xl bg-[#2C6F65] px-4 py-2 text-sm font-medium text-white"
              onClick={() => download(`${report.report_id}.html`, report.report_html, 'text/html')}>
              Download HTML report (print to PDF)
            </button>
            <button className="rounded-xl border border-[#2C6F65] px-4 py-2 text-sm font-medium text-[#2C6F65]"
              onClick={() => download(`${report.report_id}.json`,
                JSON.stringify({ ...report, report_html: undefined }, null, 2), 'application/json')}>
              Download JSON
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
