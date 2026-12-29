'use client';

import { useEffect, useState } from 'react';
import { CircleNotch } from '@phosphor-icons/react';
import { ensureGuestSession, longApi } from '@/lib/api';
import type { ClassifierSummary } from './ClinicAiResultPage';

/**
 * Disease/condition classifier panel inside the RNA-seq workflow.
 *
 * Trains the gated ANN+XAI engine server-side on log-CPM expression with the
 * user-confirmed group labels. Refusals (e.g. <10 samples per group) are a
 * first-class state, not an error toast. Scope is stated in the panel:
 * same-study label prediction, not clinical diagnosis.
 */
export type ClassifierSelection = {
  accession: string;
  filename?: string;
  group_key?: string;
  source_sha256?: string;
  source_record_sha256?: string;
};

type Metrics = { balanced_accuracy?: number; macro_f1?: number };
type ClassifierResult = {
  status: string;
  results?: {
    warnings?: string[];
    limitations?: string[];
    held_out_test?: {
      ann?: Metrics;
      majority_class_baseline?: Metrics;
      nearest_centroid_baseline?: Metrics;
      ann_beats_best_baseline_balanced_accuracy?: boolean;
      predictions?: { sample_id?: string; true_label?: string; predicted_label?: string }[];
    };
    explanations?: {
      global_permutation_importance?: {
        features?: { feature: string; gene_symbol?: string | null; display_label?: string; importance_mean: number; importance_sd: number }[];
      };
    };
    pipeline?: {
      transform?: string;
      genes_used?: number;
      genes_input?: number;
      class_counts?: Record<string, number>;
      prediction_scope?: string;
    };
  };
  validation?: { reason?: string; gate_details?: { class_counts?: Record<string, number> } };
};

function pct(value?: number): string {
  return typeof value === 'number' ? `${(value * 100).toFixed(1)}%` : '—';
}

export default function DiseaseClassifierPanel({
  selection,
  groups,
  confirmed,
  onTopGenes,
  onSummary,
}: {
  selection: ClassifierSelection;
  groups?: { name: string; samples: number }[];
  confirmed: boolean;
  onTopGenes?: (genes: { symbol: string; entrez?: string; importance: number }[]) => void;
  onSummary?: (summary: ClassifierSummary | null) => void;
}) {
  const [state, setState] = useState<'idle' | 'running' | 'refused' | 'done' | 'error'>('idle');
  const [result, setResult] = useState<ClassifierResult | null>(null);
  const [message, setMessage] = useState('');

  const tooSmall = (groups ?? []).some(group => group.samples < 10);

  async function run() {
    setState('running'); setMessage(''); setResult(null);
    try {
      await ensureGuestSession();
      const response = await longApi.post<ClassifierResult>('/api/ngs/v2/geo/classify', {
        ...selection,
        groups_confirmed: true,
      });
      setResult(response.data);
      setState('done');
    } catch (caught) {
      const data = (caught as { response?: { status?: number; data?: ClassifierResult } })?.response;
      if (data?.status === 422 && data.data?.status === 'FAILED') {
        setResult(data.data);
        setMessage(data.data.validation?.reason ?? 'The classifier refused this dataset.');
        setState('refused');
      } else {
        setMessage(caught instanceof Error ? caught.message : 'Classifier request failed. Please retry.');
        setState('error');
      }
    }
  }

  const heldOut = result?.results?.held_out_test;
  useEffect(() => {
    if (!result) { onSummary?.(null); return; }
    if (result.status === 'FAILED') {
      onSummary?.({ state: 'refused', message: result.validation?.reason });
      return;
    }
    const held = result.results?.held_out_test;
    if (held) onSummary?.({
      state: 'done',
      balancedAccuracy: held.ann?.balanced_accuracy,
      macroF1: held.ann?.macro_f1,
      majorityBaseline: held.majority_class_baseline?.balanced_accuracy,
      centroidBaseline: held.nearest_centroid_baseline?.balanced_accuracy,
      beatsBaseline: held.ann_beats_best_baseline_balanced_accuracy,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result]);
  useEffect(() => {
    const features = result?.results?.explanations?.global_permutation_importance?.features ?? [];
    onTopGenes?.(features.slice(0, 10).map(f => ({
      symbol: f.gene_symbol || f.feature,
      entrez: /^\d+$/.test(f.feature) ? f.feature : undefined,
      importance: f.importance_mean,
    })));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result]);
  const topGenes = result?.results?.explanations?.global_permutation_importance?.features?.slice(0, 10) ?? [];

  return (
    <section className="data-card space-y-4 p-5" aria-live="polite">
      <div>
        <h2 className="font-semibold">Disease / condition classifier (ANN + explainable AI)</h2>
        <p className="mt-1 text-sm text-text-secondary">
          Trains a gated neural network on log-CPM expression using your confirmed groups
          {groups?.length ? ` (${groups.map(g => `${g.name}: ${g.samples}`).join(', ')})` : ''},
          evaluates it on held-out samples against majority-class and nearest-centroid baselines,
          and explains it with permutation importance and integrated gradients.
        </p>
        <p className="mt-1 text-xs text-text-muted">
          Scope: predicts the confirmed label for unseen samples from this same study only.
          This is not a clinical diagnosis, and generalisation to other studies or cohorts is not established.
          At least 10 samples per group are required.
        </p>
      </div>

      {!confirmed && (
        <p role="status" className="text-sm text-warn">
          Confirm the sample groups above before training the classifier.
        </p>
      )}
      {confirmed && tooSmall && state === 'idle' && (
        <p role="status" className="text-sm text-warn">
          One group has fewer than 10 samples, so the classifier will refuse rather than
          train without an honest held-out test. You can still run it to see the exact gate,
          and differential expression remains available.
        </p>
      )}

      <button
        type="button"
        disabled={!confirmed || state === 'running'}
        onClick={() => void run()}
        className="btn-primary inline-flex items-center gap-2 disabled:opacity-40"
      >
        {state === 'running' && <CircleNotch className="animate-spin" />}
        {state === 'running' ? 'Training classifier…' : 'Train disease classifier'}
      </button>

      {state === 'refused' && (
        <div role="status" className="space-y-1 text-sm">
          <p className="font-semibold text-warn">Classifier refused — no prediction attempted</p>
          <p>{message}</p>
        </div>
      )}
      {state === 'error' && <p role="alert" className="text-sm text-error">{message}</p>}

      {state === 'done' && heldOut && (
        <div className="space-y-3 text-sm">
          <p>
            Held-out balanced accuracy <strong>{pct(heldOut.ann?.balanced_accuracy)}</strong>
            {' '}(macro F1 {pct(heldOut.ann?.macro_f1)}).
            Baselines: majority class {pct(heldOut.majority_class_baseline?.balanced_accuracy)},
            nearest centroid {pct(heldOut.nearest_centroid_baseline?.balanced_accuracy)}.
            {' '}{heldOut.ann_beats_best_baseline_balanced_accuracy
              ? 'The ANN beat the best baseline on held-out samples.'
              : 'The ANN did not beat the best baseline — treat this prediction as weak.'}
          </p>
          {result?.results?.pipeline && (
            <p className="text-xs text-text-muted">
              {result.results.pipeline.transform}; {result.results.pipeline.genes_used?.toLocaleString()} genes used
              of {result.results.pipeline.genes_input?.toLocaleString()} input.
              {' '}{result.results.pipeline.prediction_scope}
            </p>
          )}
          {topGenes.length > 0 && (
            <div>
              <p className="font-semibold">Top genes by held-out permutation importance</p>
              <ul className="mt-1 space-y-1">
                {topGenes.map(gene => (
                  <li key={gene.feature} className="flex justify-between gap-3">
                    <span className="font-mono">{gene.display_label ?? gene.feature}</span>
                    <span>{gene.importance_mean.toFixed(3)} ± {gene.importance_sd.toFixed(3)}</span>
                  </li>
                ))}
              </ul>
              <p className="mt-1 text-xs text-text-muted">
                Importance is the drop in held-out balanced accuracy when the gene is shuffled.
                It describes the model, not a causal or biological mechanism; correlated genes share credit.
              </p>
            </div>
          )}
          {(result?.results?.warnings ?? []).map(warning => (
            <p key={warning} role="status" className="text-warn">{warning}</p>
          ))}
        </div>
      )}
    </section>
  );
}
