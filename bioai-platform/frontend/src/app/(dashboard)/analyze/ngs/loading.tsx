export default function NgsLoading() {
  return (
    <div className="scientific-page mx-auto w-full max-w-7xl space-y-6 pb-12 text-left" role="status" aria-label="Loading NGS platform">
      <div className="space-y-3">
        <div className="h-8 w-56 animate-pulse rounded bg-surface-1" />
        <div className="h-4 w-full max-w-2xl animate-pulse rounded bg-surface-1" />
        <div className="h-4 w-2/3 max-w-xl animate-pulse rounded bg-surface-1" />
      </div>
      <div className="flex flex-wrap gap-3">
        {['Input', 'Confirm groups & design', 'Run pipeline', 'Results in one place'].map(step => (
          <span key={step} className="rounded-full border border-glass-border px-3 py-1 text-xs text-text-muted">{step}</span>
        ))}
      </div>
      <div className="data-card space-y-4 p-5">
        <div className="h-5 w-48 animate-pulse rounded bg-surface-1" />
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {[0, 1, 2, 3].map(i => <div key={i} className="h-12 animate-pulse rounded-lg bg-surface-1" />)}
        </div>
        <div className="h-24 animate-pulse rounded-lg bg-surface-1" />
        <p className="text-sm text-text-muted">Loading the NGS platform…</p>
      </div>
    </div>
  );
}
