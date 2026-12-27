'use client';

import { useEffect, useState, useMemo, useCallback } from 'react';
import Link from 'next/link';
import { motion } from 'framer-motion';
import { fadeUp, stagger, cardHover } from '@/lib/animations';
import { CircleNotch as LoaderCircle, Dna, FileText, Clock, CheckCircle, XCircle, Plus, CaretRight as ChevronRight, Trash, MagnifyingGlass as Search, X } from '@phosphor-icons/react';
import { getJobs, deleteJob, searchJobs } from '@/lib/api';
import toast from 'react-hot-toast';
import { useAuth } from '@/contexts/auth';
import type { JobStatus } from '@/types/pipeline';
import { STEP_LABELS } from '@/types/pipeline';
import { PageHeader } from '@/components/ui';
import { STATUS_TEXT, ACTIVE_STATUSES } from '@/lib/status-colors';
import { toolLabel } from '@/lib/tool-labels';

const STATUS_ICONS: Record<string, typeof Clock> = {
  queued: Clock, running: LoaderCircle, submitted_to_ncbi: Clock, polling_ncbi: Clock,
  parsing: Clock, interpreting: Clock, complete: CheckCircle, failed: XCircle,
};

type FilterTab = 'all' | 'active' | 'complete' | 'failed';

function timeAgo(iso: string | undefined): string {
  if (!iso) return '';
  const s = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60)   return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400)return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export default function JobsPage() {
  const { loading: authLoading } = useAuth();
  const [jobs, setJobs]     = useState<JobStatus[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [filter, setFilter]   = useState<FilterTab>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<JobStatus[] | null>(null);
  const [searchProvider, setSearchProvider] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);

  const loadJobs = useCallback(() => {
    setLoading(true);
    setLoadError(null);
    getJobs()
      .then((items) => setJobs(items))
      .catch((error: unknown) => {
        const status = (error as { response?: { status?: number } })?.response?.status;
        setLoadError(status === 401 || status === 403
          ? 'Your session could not be verified. Refresh the page or sign in again; saved jobs remain private to your account.'
          : 'Job history could not be retrieved. Your jobs have not been assumed to be missing; retry when the service is available.');
      })
      .finally(() => setLoading(false));
  }, []);

  // AuthProvider restores an existing session or creates a guest session
  // asynchronously. Fetching jobs on the first paint races that process and
  // sends an unauthenticated request, producing a false 401. Wait until the
  // provider has completed session initialization before the first request.
  useEffect(() => {
    if (!authLoading) void Promise.resolve().then(loadJobs);
  }, [authLoading, loadJobs]);

  // Optimistic delete with rollback (see History page for the same pattern).
  const handleDelete = useCallback(async (job: JobStatus) => {
    if (!confirm('Delete this job from your history? This cannot be undone.')) return;
    const previous = jobs;
    const previousSearch = searchResults;
    setJobs((current) => current.filter((item) => item.id !== job.id));
    setSearchResults((current) => current ? current.filter((item) => item.id !== job.id) : current);
    try {
      await deleteJob(job.id);
      toast.success('Job deleted');
    } catch {
      setJobs(previous);
      setSearchResults(previousSearch);
      toast.error('Could not delete this job. It has been restored.');
    }
  }, [jobs, searchResults]);

  const runSearch = useCallback(async () => {
    const query = searchQuery.trim();
    if (!query) { setSearchResults(null); setSearchProvider(null); return; }
    setSearching(true);
    try {
      const result = await searchJobs(query);
      setSearchResults(result.jobs);
      setSearchProvider(result.provider);
    } catch {
      toast.error('Job search failed. Your full job list is unchanged.');
    } finally {
      setSearching(false);
    }
  }, [searchQuery]);

  const clearSearch = useCallback(() => {
    setSearchQuery('');
    setSearchResults(null);
    setSearchProvider(null);
  }, []);

  const counts = useMemo(() => ({
    all:      jobs.length,
    active:   jobs.filter(j => ACTIVE_STATUSES.includes(j.status)).length,
    complete: jobs.filter(j => j.status === 'complete').length,
    failed:   jobs.filter(j => j.status === 'failed').length,
  }), [jobs]);

  const displayed = searchResults ?? jobs;
  const filtered = useMemo(() => {
    if (filter === 'all')      return displayed;
    if (filter === 'active')   return displayed.filter(j => ACTIVE_STATUSES.includes(j.status));
    return displayed.filter(j => j.status === filter);
  }, [displayed, filter]);

  if (loading) return (
    <div className="flex items-center justify-center py-20">
      <LoaderCircle className="w-8 h-8 text-accent-cyan animate-spin" />
    </div>
  );

  if (loadError) return (
    <div className="space-y-6">
      <PageHeader
        title="Jobs"
        actions={
          <button type="button" onClick={loadJobs} className="btn-critical text-sm">
            Retry
          </button>
        }
      />
      <div role="alert" className="glass-card p-10 text-center">
        <XCircle className="w-12 h-12 text-error mx-auto mb-4" />
        <h3 className="text-lg font-semibold text-text-primary mb-2">Unable to load job history</h3>
        <p className="text-sm text-text-secondary">{loadError}</p>
      </div>
    </div>
  );

  if (jobs.length === 0) return (
    <div className="space-y-6">
      <PageHeader
        title="Jobs"
        actions={
          <Link href="/analyze" className="btn-critical text-sm flex items-center gap-2">
            <Plus className="w-4 h-4" /> New Analysis
          </Link>
        }
      />
      <div className="glass-card p-16 text-center">
        <FileText className="w-16 h-16 text-text-muted mx-auto mb-6" />
        <h3 className="text-xl font-semibold text-text-primary mb-2">No jobs yet</h3>
        <p className="text-sm text-text-secondary mb-6">Run your first analysis to see results here.</p>
        <Link href="/analyze" className="inline-flex items-center gap-2 btn-critical text-sm">
          <Dna className="w-4 h-4" /> Start Analysis
        </Link>
      </div>
    </div>
  );

  const TABS: { key: FilterTab; label: string }[] = [
    { key: 'all',      label: 'All'      },
    { key: 'active',   label: 'Active'   },
    { key: 'complete', label: 'Complete' },
    { key: 'failed',   label: 'Failed'   },
  ];

  return (
    <div className="space-y-6">
      {/* Header */}
      <PageHeader
        title="Jobs"
        subtitle={`${jobs.length} total · ${counts.complete} complete · ${counts.active} active`}
        actions={
          <Link href="/analyze" className="btn-critical text-sm flex items-center gap-2 shrink-0">
            <Plus className="w-4 h-4" /> New Analysis
          </Link>
        }
      />

      {/* History search: Postgres full-text + fuzzy when migrated, labelled
          ILIKE fallback until then (provider shown after searching). */}
      <form
        className="flex max-w-full items-center gap-2"
        onSubmit={(event) => { event.preventDefault(); void runSearch(); }}
      >
        <label className="flex flex-1 min-w-0 items-center gap-2 glass-card rounded-xl px-3 py-2">
          <Search className="w-4 h-4 shrink-0 text-text-muted" aria-hidden="true" />
          <span className="sr-only">Search your jobs</span>
          <input
            type="search"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            placeholder="Search your jobs by tool or query…"
            className="w-full min-w-0 bg-transparent text-sm text-text-primary outline-none placeholder:text-text-muted"
          />
        </label>
        <button type="submit" disabled={searching} className="btn-critical text-sm shrink-0 disabled:opacity-60">
          {searching ? 'Searching…' : 'Search'}
        </button>
        {searchResults !== null && (
          <button type="button" onClick={clearSearch} className="flex shrink-0 items-center gap-1 rounded-xl border border-glass-border px-3 py-2 text-sm text-text-muted hover:text-text-primary transition">
            <X className="w-4 h-4" /> Clear
          </button>
        )}
      </form>
      {searchResults !== null && (
        <p className="text-xs text-text-muted" aria-live="polite">
          {searchResults.length} match{searchResults.length === 1 ? '' : 'es'} for “{searchQuery.trim()}”
          {searchProvider === 'postgres-fts+pg_trgm'
            ? ' · full-text + fuzzy search'
            : ' · basic text search (fuzzy search activates after the database migration)'}
        </p>
      )}

      {/* Filter tabs */}
      <div className="flex max-w-full items-center gap-1 overflow-x-auto p-1 glass-card w-fit rounded-xl">
        {TABS.map(tab => (
          <button
            key={tab.key}
            onClick={() => setFilter(tab.key)}
            className={`px-4 py-1.5 rounded-lg text-sm font-medium transition flex items-center gap-2 ${
              filter === tab.key
                ? 'bg-accent-cyan/15 text-accent-cyan'
                : 'text-text-muted hover:text-text-primary'
            }`}
          >
            {tab.label}
            {counts[tab.key] > 0 && (
              <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-medium ${
                filter === tab.key ? 'bg-accent-cyan/20 text-accent-cyan' : 'bg-surface-1 text-text-muted'
              }`}>
                {counts[tab.key]}
              </span>
            )}
          </button>
        ))}
      </div>

      {filtered.length === 0 ? (
        <div className="glass-card p-10 text-center">
          <p className="text-sm text-text-muted">{searchResults !== null ? 'No jobs match that search.' : `No ${filter} jobs.`}</p>
        </div>
      ) : (
        <motion.div variants={stagger} animate="show" className="space-y-2">
          {filtered.map(job => {
            const Icon       = STATUS_ICONS[job.status] || Clock;
            const color      = STATUS_TEXT[job.status] || 'text-text-muted';
            const label      = toolLabel(job) || job.current_step_label || STEP_LABELS[job.status as keyof typeof STEP_LABELS] || job.status;
            const query      = job.query_preview || '';
            const isComplete = job.status === 'complete';
            const isFailed   = job.status === 'failed';
            const isActive   = ACTIVE_STATUSES.includes(job.status);

            return (
              <motion.div key={job.id} variants={fadeUp} whileHover={cardHover} className="flex items-stretch gap-2">
                <Link href={`/jobs/${job.id}`} className="flex flex-1 min-w-0 items-center gap-4 data-card p-4 hover:bg-surface-2 transition group">
                  <div className={`w-9 h-9 rounded-xl flex items-center justify-center shrink-0 ${
                    isComplete ? 'bg-accent-cyan/10' : isFailed ? 'bg-error/10' : 'bg-surface-1'
                  }`}>
                    <Icon className={`w-4 h-4 ${color} ${isActive ? 'animate-pulse' : ''}`} />
                  </div>

                  <div className="flex-1 min-w-0">
                    <p className={`text-sm font-medium truncate group-hover:text-accent-cyan transition ${
                      isActive ? 'text-accent-cyan' : 'text-text-primary'
                    }`}>
                      {label}
                    </p>
                    {query && (
                      <p className="text-[11px] text-text-muted font-mono truncate mt-0.5">
                        {query.slice(0, 90)}{query.length > 90 ? '…' : ''}
                      </p>
                    )}
                  </div>

                  <div className="flex items-center gap-3 shrink-0">
                    {isComplete && <span className="text-[10px] px-2 py-0.5 rounded-full bg-accent-cyan/10 text-accent-cyan font-medium">Done</span>}
                    {isFailed   && <span className="text-[10px] px-2 py-0.5 rounded-full bg-error/10 text-error font-medium">Failed</span>}
                    {isActive   && <span className="text-[10px] px-2 py-0.5 rounded-full bg-accent-purple/10 text-accent-purple font-medium">Running</span>}
                    <div className="text-right hidden sm:block">
                      <p className="text-xs text-text-muted">{new Date(job.created_at || Date.now()).toLocaleDateString()}</p>
                      <p className="text-[10px] text-text-muted/50">{timeAgo(job.created_at)}</p>
                    </div>
                    <ChevronRight className="w-4 h-4 text-text-muted group-hover:text-accent-cyan transition" />
                  </div>
                </Link>
                <button
                  type="button"
                  aria-label="Delete this job"
                  onClick={() => void handleDelete(job)}
                  className="shrink-0 rounded-xl border border-glass-border px-3 text-text-muted hover:bg-error/10 hover:text-error transition"
                >
                  <Trash className="w-4 h-4" />
                </button>
              </motion.div>
            );
          })}
        </motion.div>
      )}
    </div>
  );
}