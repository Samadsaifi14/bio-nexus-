"""Tool cards API — machine-readable manifest of all platform tools."""

from fastapi import APIRouter, Request
from app.tools.tool_cards import get_tool_cards, get_tool_card

router = APIRouter()


@router.get("")
async def list_tool_cards():
    return {"tools": get_tool_cards()}


def _workflow_surfaces(request: Request) -> list[dict]:
    """Discover API routes without implying workflow correctness or validation."""
    surfaces = []
    # OpenAPI resolves included routers consistently across FastAPI versions,
    # including versions that retain nested router wrappers in app.routes.
    for path, operations in request.app.openapi().get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for method, operation in operations.items():
            method = method.upper()
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}:
                continue
            surfaces.append({
                "path": path, "methods": [method],
                "name": operation.get("summary") or operation.get("operationId"),
                "tags": list(operation.get("tags") or []),
                "operation_id": operation.get("operationId"),
                "implementation_status": "ROUTE_REGISTERED",
                "scientific_validation_status": "NOT_INFERRED_FROM_ROUTE_EXISTENCE",
            })
    return sorted(surfaces, key=lambda item: (item["path"], item["methods"]))


@router.get("/workflow-surfaces")
async def list_workflow_surfaces(request: Request):
    surfaces = _workflow_surfaces(request)
    return {
        "registry_scope": "registered FastAPI API operations; not a scientific validation registry",
        "count": len(surfaces), "surfaces": surfaces,
    }


@router.get("/coverage")
async def tool_registry_coverage(request: Request):
    surfaces = _workflow_surfaces(request)
    return {
        "scientific_tool_cards": len(get_tool_cards()),
        "registered_api_operations": len(surfaces),
        "semantics": {
            "tool_cards": "curated scientific tools mapped to the verification matrix",
            "api_operations": "registered API routes; route registration is not proof of workflow correctness",
        },
        "workflow_surface_endpoint": "/api/tools/workflow-surfaces",
    }


@router.get("/{tool_id}")
async def get_tool_card_detail(tool_id: str):
    card = get_tool_card(tool_id)
    if not card:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f"Tool card not found: {tool_id}")
    return card
