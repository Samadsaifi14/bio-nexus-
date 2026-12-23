# Performance

How BioNexus applies the standard performance checklist, and what is
deliberately not cached. Last updated 23 December 2026.

## 1. No N+1 queries

- The job-history graph (`GET /api/history/graph/{job_id}`) resolves ancestry
  and direct descendants from **one** owner-scoped, light-fields query
  (plus the focus-job lookup), instead of one query per ancestor.
- The job list (`GET /api/jobs`) selects only the summary columns the list
  pages render — not `context_json`, `result`, `storage_url` or
  `share_token`. The full row is still available from `GET /api/jobs/{id}`.
- `GET /api/jobs/count` also returns the exact all-time `total` (head-only
  counts), so Settings no longer downloads the job list just to count it.
- Dashboard and Settings already fetched their panels with `Promise.all`;
  RNA-seq result tables and the interpretation panel do the same. The IGV
  genome browser fetches reference/BAM/BAI/VCF blobs in parallel
  (`Promise.allSettled`, reference required, tracks fail-soft as before).

## 2. Indexes on searched/sorted columns

Single-column indexes already existed (`idx_jobs_user`, `idx_jobs_status`,
share token, parent job, RNA-seq queue, …). Composite indexes for the
filter-by-user + sort-by-date pattern are in
[`supabase/migrations/20261223183000_performance_indexes.sql`](../supabase/migrations/20261223183000_performance_indexes.sql)
— **Samad runs this once in the Supabase SQL Editor**; it is idempotent and
guarded (each index is created only if its table/columns exist). Until it
runs, the app behaves exactly as before, just without those indexes.

## 3. Cache rarely-changing data — never personal data

- Static catalogs identical for every caller (motif pattern library and
  categories, engine registry, bundled dataset catalog, NGS demo catalog)
  send `Cache-Control: public, max-age=3600, stale-while-revalidate=86400`
  (`app/services/http_cache.py`). The motif catalog is also cached in memory
  in the frontend for the session.
- Scene assets under `/scenes/` (poster + GLB, not content-hashed) send
  `public, max-age=86400, stale-while-revalidate=604800` via
  `next.config.mjs`.
- Job lists/counts send `Cache-Control: private, no-store`. Job results,
  profiles and anything owner-scoped are never given a public cache header.

## 4. Lazy-load below-the-fold / result-only UI

- The Mol* 3D viewer (`DockingViewer`) is `next/dynamic` (`ssr: false`) on
  the docking, structure, CASTp, structure-prep and predict-structure pages;
  it renders only after a result exists. A dead viewer import was removed
  from the Swiss-Model page. SwissADME charts (recharts) are likewise
  dynamic on the ADMET page.
- Result/list images (KEGG pathway diagrams, STRING-DB network, RNA-seq
  recovery figures) use `loading="lazy"` + `decoding="async"`. They stay as
  plain `<img>` rather than `next/image` because they are remote result
  images with unknown hosts/dimensions; the above-the-fold hero poster keeps
  `fetchPriority="high"`.
- Already lazy before this pass: the immersive landing scene (dynamic +
  `import('three')` / `import('gsap')` on demand) and the phylo tree viewer.

Measured initial JavaScript per prerendered page (sum of script tags in the
built HTML, local `next build`, 23 Dec 2026): ADMET 1,714,622 → 1,288,854
bytes (−24.8%, recharts split out), docking 1,333,014 → 1,300,404,
structure 1,283,944 → 1,248,816. History grew slightly (1,163,026 →
1,178,598) because it gained the delete control + toast. Total chunk bytes
grow a little when code is split; what matters is that result-only code is
no longer downloaded up front.

## 5. Optimistic UI with rollback

- Deleting an analysis from History or Jobs removes the row immediately,
  then calls `DELETE /api/jobs/{id}`; on failure the row is restored and an
  error toast explains it. A confirm dialog still runs first.
- Revoking an API key in Settings removes it immediately and restores it
  (with an error toast) if the server rejects the revoke.
- There is no favourites feature, so no favourite-toggle optimistic path
  exists; analysis runs themselves are never optimistic — a result is shown
  only when the backend actually returns it.
