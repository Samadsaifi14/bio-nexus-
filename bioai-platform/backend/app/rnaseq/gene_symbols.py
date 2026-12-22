"""Entrez ID -> gene symbol annotation for NCBI-matrix RNA-seq results.

NCBI GEO count matrices key rows by Entrez Gene ID. Symbols are looked up
from NCBI Gene (E-utilities esummary) for the small set of IDs actually
shown to users (classifier top features, explanation/report top genes);
DE tables are annotated in R from the local org.*.eg.db packages.
Unmapped IDs stay as IDs, labelled unmapped — symbols are never invented.
Lookup failure degrades to unmapped, never to a guessed symbol.
"""
from __future__ import annotations

import re
from functools import lru_cache

_ENTREZ_RE = re.compile(r"^\d+$")
ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"


def is_entrez_id(value: object) -> bool:
    return bool(_ENTREZ_RE.match(str(value).strip()))


@lru_cache(maxsize=512)
def _symbols_for(entrez_ids: tuple[str, ...]) -> tuple[tuple[str, str | None], ...]:
    """One batched NCBI Gene esummary call for all requested IDs."""
    import httpx

    try:
        response = httpx.get(
            ESUMMARY_URL,
            params={"db": "gene", "id": ",".join(entrez_ids), "retmode": "json"},
            timeout=20,
        )
        response.raise_for_status()
        result = response.json().get("result") or {}
        return tuple(
            (gene_id, str((result.get(gene_id) or {}).get("name") or "").strip() or None)
            for gene_id in entrez_ids
        )
    except Exception:
        return tuple((gene_id, None) for gene_id in entrez_ids)


def annotate_entrez_ids(ids: list[str], *, lookup=None) -> dict[str, dict]:
    """Map each numeric ID to {entrez_id, gene_symbol, symbol_status}.

    Non-numeric identifiers (already symbols/Ensembl) pass through with
    symbol_status 'not_entrez_id'. ``lookup`` is injectable for tests.
    """
    numeric = sorted({str(i).strip() for i in ids if is_entrez_id(i)})
    batch = {} if lookup else dict(_symbols_for(tuple(numeric))) if numeric else {}
    resolve = lookup or (lambda gene_id: batch.get(gene_id))
    out: dict[str, dict] = {}
    for raw in ids:
        gene = str(raw).strip()
        if not gene or gene in out:
            continue
        if not is_entrez_id(gene):
            out[gene] = {"entrez_id": None, "gene_symbol": gene,
                         "symbol_status": "not_entrez_id"}
            continue
        symbol = resolve(gene)
        out[gene] = {
            "entrez_id": gene,
            "gene_symbol": symbol,
            "symbol_status": "mapped_ncbi_gene" if symbol else "unmapped",
            "display_label": f"{symbol} (Entrez {gene})" if symbol else f"Entrez {gene} (unmapped)",
        }
    return out


def annotate_feature_rows(rows: list[dict], *, key: str = "feature", lookup=None) -> list[dict]:
    """Add gene_symbol/entrez_id/display_label to classifier feature rows."""
    mapping = annotate_entrez_ids([str(r.get(key) or "") for r in rows], lookup=lookup)
    annotated = []
    for row in rows:
        info = mapping.get(str(row.get(key) or "").strip(), {})
        annotated.append({**row, **info})
    return annotated
