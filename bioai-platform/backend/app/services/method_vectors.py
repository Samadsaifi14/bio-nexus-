"""Method search / recommendation vectors: deterministic local TF-IDF.

This is the vector workload (find methods by meaning, "similar methods")
served honestly at BioNexus scale. The corpus is the ~26 method cards, so
vectors are computed in-process from the card text with classic TF-IDF and
cosine similarity — real, inspectable, reproducible vectors, not a neural
embedding and never labelled as one. No external embedding API, no key, no
cost, and the ranking can be explained term by term.

The migration (20261227220000_polyglot_persistence.sql) additionally makes
the database pgvector-ready (extension + ``method_embeddings`` table, left
deliberately unpopulated) so a real embedding model can be adopted later
without schema churn. Until a model is chosen and its vectors actually
computed, nothing writes fake embeddings into that table.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from app.tools.tool_cards import get_tool_cards

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "with", "on",
    "api", "string", "integer", "array", "object", "number", "boolean",
}

PROVIDER = "local-tfidf"


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP and len(t) > 1]


def _card_text(card: dict) -> str:
    parts = [card.get("name", ""), card.get("id", "").replace("_", " "),
             card.get("category", "").replace("_", " "),
             str(card.get("external") or "")]
    for section in ("inputs", "outputs"):
        values = card.get(section) or {}
        if isinstance(values, dict):
            parts.extend(str(k).replace("_", " ") for k in values)
    # Name terms count double: a query naming the method should rank it first.
    return " ".join(parts + [card.get("name", "")])


def _build_index() -> tuple[list[dict], dict[str, dict[str, float]], dict[str, float]]:
    cards = get_tool_cards()
    docs = {card["id"]: Counter(_tokens(_card_text(card))) for card in cards}
    df: Counter = Counter()
    for counts in docs.values():
        df.update(counts.keys())
    n = max(1, len(cards))
    idf = {term: math.log((n + 1) / (count + 1)) + 1.0 for term, count in df.items()}

    def vectorise(counts: Counter) -> dict[str, float]:
        vec = {term: (1.0 + math.log(count)) * idf.get(term, math.log(n + 1) + 1.0)
               for term, count in counts.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {term: v / norm for term, v in vec.items()}

    vectors = {card_id: vectorise(counts) for card_id, counts in docs.items()}
    return cards, vectors, idf


_CARDS, _VECTORS, _IDF = _build_index()
_BY_ID = {card["id"]: card for card in _CARDS}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(weight * b.get(term, 0.0) for term, weight in a.items())


def _query_vector(query: str) -> dict[str, float]:
    counts = Counter(_tokens(query))
    n = max(1, len(_CARDS))
    vec = {term: (1.0 + math.log(count)) * _IDF.get(term, math.log(n + 1) + 1.0)
           for term, count in counts.items()}
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {term: v / norm for term, v in vec.items()}


def _result(card: dict, score: float) -> dict:
    return {
        "id": card["id"],
        "name": card.get("name"),
        "category": card.get("category"),
        "api_endpoint": card.get("api_endpoint"),
        "score": round(float(score), 4),
    }


def search_methods(query: str, limit: int = 8) -> dict:
    """Rank method cards against a free-text query by TF-IDF cosine."""
    query = (query or "").strip()
    if not query:
        return {"query": query, "provider": PROVIDER, "results": []}
    qvec = _query_vector(query)
    scored = sorted(
        ((_cosine(qvec, _VECTORS[card["id"]]), card) for card in _CARDS),
        key=lambda pair: pair[0], reverse=True,
    )
    results = [_result(card, score) for score, card in scored if score > 0][:max(1, limit)]
    return {"query": query, "provider": PROVIDER, "results": results}


def similar_methods(method_id: str, limit: int = 5) -> dict | None:
    """Nearest method cards to a given method (recommendation workload)."""
    card = _BY_ID.get(method_id)
    if card is None:
        return None
    base = _VECTORS[method_id]
    scored = sorted(
        ((_cosine(base, _VECTORS[other["id"]]), other)
         for other in _CARDS if other["id"] != method_id),
        key=lambda pair: pair[0], reverse=True,
    )
    results = [_result(other, score) for score, other in scored if score > 0][:max(1, limit)]
    return {"method_id": method_id, "provider": PROVIDER, "results": results}
