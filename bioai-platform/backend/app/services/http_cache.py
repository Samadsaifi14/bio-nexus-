"""HTTP cache policy for rarely-changing, non-personal catalog data.

Only apply ``STATIC_CATALOG_HEADERS`` to responses that are identical for
every caller and change only when the code/data in this repository changes
(motif pattern library, engine registry, dataset catalog, demo catalog).
Never apply it to job lists, results, profiles or anything owner-scoped;
those use ``PRIVATE_NO_STORE_HEADERS`` so a shared cache can never serve one
user's work to another.
"""

STATIC_CATALOG_HEADERS = {
    "Cache-Control": "public, max-age=3600, stale-while-revalidate=86400",
}

PRIVATE_NO_STORE_HEADERS = {
    "Cache-Control": "private, no-store",
}
