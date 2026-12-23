'use client';

import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { getJobs, deleteJob } from '@/lib/api';
import toast from 'react-hot-toast';
import type { JobStatus } from '@/types/pipeline';
import { motion } from 'framer-motion';
import { fadeUp, stagger } from '@/lib/animations';
import { CircleNotch as LoaderCircle, FileText, Dna, Trash } from '@phosphor-icons/react';
import { PageHeader } from '@/components/ui';
import { STATUS_BADGE } from '@/lib/status-colors';
import { toolLabel } from '@/lib/tool-labels';

export default function HistoryPage() {
  const router = useRouter();
  const [jobs, setJobs] = useState<JobStatus[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Optimistic delete: the row leaves the screen immediately; if the
  // server rejects the delete, the row is restored and an error is shown.
  const handleDelete = async (job: JobStatus) => {
    if (!confirm('Delete this analysis from your history? This cannot be undone.')) return;
    const previous = jobs;
    setJobs((current) => current.filter((item) => item.id !== job.id));
    try {
      await deleteJob(job.id);
      toast.success('Analysis deleted');
    } catch {
      setJobs(previous);
      toast.error('Could not delete this analysis. It has been restored.');
    }
  };

  useEffect(() => {
    getJobs()
      .then(setJobs)
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <LoaderCircle className="w-8 h-8 text-accent-cyan animate-spin" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="glass-card p-6 text-center">
        <p className="text-sm text-error">Failed to load history: {error}</p>
      </div>
    );
  }

  if (jobs.length === 0) {
    return (
      <div className="glass-card p-16 text-center">
        <FileText className="w-16 h-16 text-text-muted mx-auto mb-6" />
        <h3 className="text-xl font-semibold text-text-primary mb-2">No history yet</h3>
        <p className="text-sm text-text-secondary mb-6">Run your first analysis to see results here.</p>
        <a href="/analyze" className="btn-critical text-sm inline-flex items-center gap-2">
          <Dna className="w-4 h-4" />
          Run your first sequence
        </a>
      </div>
    );
  }

  return (
    <div className="max-w-4xl">
      <PageHeader title="Analysis history" />
      <motion.div variants={fadeUp} initial={{ y: 24 }} animate="show" className="data-card overflow-x-auto">
        <table className="w-full min-w-[560px] text-sm">
          <thead>
            <tr className="border-b border-glass-border bg-surface-1">
              <th className="px-4 py-3 text-left font-medium text-text-muted w-28">Job ID</th>
              <th className="px-4 py-3 text-left font-medium text-text-muted">Pipeline</th>
              <th className="px-4 py-3 text-left font-medium text-text-muted w-28">Status</th>
              <th className="px-4 py-3 text-left font-medium text-text-muted hidden sm:table-cell">Created</th>
              <th className="px-4 py-3 w-12"><span className="sr-only">Delete</span></th>
            </tr>
          </thead>
          <motion.tbody variants={stagger} animate="show">
            {jobs.map((job) => (
              <motion.tr
                key={job.id}
                variants={fadeUp}
                onClick={() => router.push(`/results/${job.id}`)}
                className="border-b border-glass-border hover:bg-surface-1 cursor-pointer transition-colors last:border-0"
              >
                <td className="px-4 py-3 font-mono text-xs text-text-muted">
                  {job.id.slice(0, 8)}...
                </td>
                <td className="px-4 py-3 text-text-secondary capitalize">
                  {toolLabel(job) ?? (job.pipeline_type ?? 'protein_analysis').replace(/_/g, ' ')}
                </td>
                <td className="px-4 py-3">
                  <span className={STATUS_BADGE[job.status] ?? 'badge bg-surface-2 text-text-muted text-[10px]'}>
                    {job.status.replace(/_/g, ' ')}
                  </span>
                </td>
                <td className="px-4 py-3 text-text-muted text-xs hidden sm:table-cell">
                  {new Date(job.created_at).toLocaleString('en-IN', { dateStyle: 'short', timeStyle: 'short' })}
                </td>
                <td className="px-4 py-3">
                  <button
                    type="button"
                    aria-label="Delete this analysis"
                    onClick={(event) => { event.stopPropagation(); void handleDelete(job); }}
                    className="p-1.5 rounded-lg text-text-muted hover:bg-error/10 hover:text-error transition"
                  >
                    <Trash className="w-4 h-4" />
                  </button>
                </td>
              </motion.tr>
            ))}
          </motion.tbody>
        </table>
      </motion.div>
    </div>
  );
}
