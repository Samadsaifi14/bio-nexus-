from app.ai.llm_client import LLMClient
from app.config import settings
from app.science.ml_capabilities import get_ml_capabilities
from app.tools.tool_cards import get_tool_cards


def test_provider_candidates_pair_each_model_with_its_own_provider(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_API_KEY", "google-secret")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "groq-secret")
    monkeypatch.setattr(settings, "GROQ_MODEL", "groq/example-model")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "anthropic-secret")
    monkeypatch.setattr(settings, "PRO_MODEL", "claude-example")
    monkeypatch.setattr(settings, "DEFAULT_MODEL", "gemini/example-model")
    candidates = LLMClient().get_all_candidates()
    assert [(c["name"], c["model"]) for c in candidates] == [
        ("gemini", "gemini/example-model"),
        ("groq", "groq/example-model"),
        ("anthropic", "anthropic/claude-example"),
    ]
    assert [c["api_key"] for c in candidates] == ["google-secret", "groq-secret", "anthropic-secret"]


def test_unconfigured_providers_are_not_advertised(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_API_KEY", "google-secret")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "groq-secret")
    monkeypatch.setattr(settings, "GROQ_MODEL", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "PRO_MODEL", "claude-example")
    candidates = LLMClient().get_all_candidates()
    assert len(candidates) == 1
    assert candidates[0]["name"] == "gemini"


def test_ai_tool_card_reports_safe_runtime_provider_metadata(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_API_KEY", "google-secret")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_MODEL", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "DEFAULT_MODEL", "gemini/example-model")
    card = next(card for card in get_tool_cards() if card["id"] == "interpret")
    assert card["provider_status"]["available"] is True
    assert card["provider_status"]["providers"] == [{"name": "gemini", "model": "gemini/example-model"}]
    assert "google-secret" not in str(card)


def test_ann_xai_are_not_claimed_as_implemented():
    capabilities = get_ml_capabilities()
    assert capabilities["status"] == "NOT_IMPLEMENTED"
    assert capabilities["ann"]["registered_models"] == []
    methods = capabilities["explainability"]["methods"]
    assert methods["lime"]["status"] == "NOT_IMPLEMENTED"
    assert methods["shap"]["status"] == "NOT_IMPLEMENTED"
    assert methods["feature_importance"]["status"] == "NOT_IMPLEMENTED"
    assert methods["grad_cam"]["status"] == "NOT_APPLICABLE_WITHOUT_IMAGE_MODEL"


def test_ann_xai_validation_claim_ceiling_is_explicit():
    from app.benchmarking.validation_claims import validation_claims
    record = validation_claims()["ann_xai"]
    assert record["status"] == "NOT_EVALUATED"
    assert record["implemented_ann_models"] == []
    assert record["implemented_explainers"] == []
