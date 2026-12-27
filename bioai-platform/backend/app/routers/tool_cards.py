"""Tool cards API — machine-readable manifest of all platform tools.

Also serves the method search / recommendation (vector) workload:
``GET /api/tools/search?q=...`` and ``GET /api/tools/{id}/similar`` rank the
method cards with deterministic local TF-IDF vectors (provider labelled
``local-tfidf`` in every response — see app/services/method_vectors.py).
"""

from fastapi import APIRouter, HTTPException, Query
from app.tools.tool_cards import get_tool_cards, get_tool_card

router = APIRouter()


@router.get("")
async def list_tool_cards():
    return {"tools": get_tool_cards()}


@router.get("/search")
async def search_tool_cards(q: str = Query("", max_length=200),
                            limit: int = Query(8, ge=1, le=26)):
    from app.services.method_vectors import search_methods
    return search_methods(q, limit)


@router.get("/{tool_id}/similar")
async def similar_tool_cards(tool_id: str, limit: int = Query(5, ge=1, le=26)):
    from app.services.method_vectors import similar_methods
    result = similar_methods(tool_id, limit)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Tool card not found: {tool_id}")
    return result


@router.get("/{tool_id}")
async def get_tool_card_detail(tool_id: str):
    card = get_tool_card(tool_id)
    if not card:
        raise HTTPException(status_code=404, detail=f"Tool card not found: {tool_id}")
    return card
