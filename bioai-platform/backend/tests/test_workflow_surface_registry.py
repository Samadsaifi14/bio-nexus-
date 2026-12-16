from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.routers.tool_cards import router


def test_workflow_surface_registry_lists_api_routes_without_validation_claims():
    app = FastAPI()
    app.include_router(router, prefix="/api/tools")
    payload = TestClient(app).get("/api/tools/workflow-surfaces").json()
    assert payload["count"] >= 3
    own_route = next(x for x in payload["surfaces"] if x["path"] == "/api/tools/workflow-surfaces")
    assert own_route["implementation_status"] == "ROUTE_REGISTERED"
    assert own_route["scientific_validation_status"] == "NOT_INFERRED_FROM_ROUTE_EXISTENCE"


def test_tool_registry_coverage_separates_cards_from_api_operations():
    app = FastAPI()
    app.include_router(router, prefix="/api/tools")
    payload = TestClient(app).get("/api/tools/coverage").json()
    assert payload["scientific_tool_cards"] == 18
    assert payload["registered_api_operations"] >= 3
    assert "not proof" in payload["semantics"]["api_operations"]
