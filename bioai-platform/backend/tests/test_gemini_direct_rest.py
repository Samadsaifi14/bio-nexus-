"""Direct Gemini REST is primary; LiteLLM is fallback only.

Regression: Samad's new-format Google key worked via direct REST
(NutriScan live) while BioNexus explain/suggest-groups returned
unavailable through LiteLLM. No network: httpx is faked.
"""
import json

import pytest

from app.ai import interpreter
from app.ai.llm_client import llm_client

CANDIDATE = {"model": "gemini/gemini-3.5-flash-lite",
             "api_key": "test-key", "name": "gemini"}


class _Response:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {"candidates": [{"content": {
            "parts": [{"text": '{"ok": true}'}]}}]}

    def json(self):
        return self._payload


def _fake_client(monkeypatch, response, captured):
    class _Client:
        def __init__(self, timeout=None, trust_env=True):
            captured["timeout"] = timeout
            captured["trust_env"] = trust_env

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            captured.update(url=url, body=json, headers=headers)
            return response

    monkeypatch.setattr(interpreter.httpx, "AsyncClient", _Client)


@pytest.mark.asyncio
async def test_direct_rest_primary_header_auth_json_mode(monkeypatch):
    captured = {}
    _fake_client(monkeypatch, _Response(), captured)

    async def forbidden(**kwargs):
        raise AssertionError("LiteLLM must not run when REST succeeds")

    monkeypatch.setattr(interpreter, "_get_acompletion", lambda: forbidden)
    text = await interpreter._complete_text(
        CANDIDATE, [{"role": "system", "content": "sys"},
                    {"role": "user", "content": "hi"}],
        temperature=0.2, max_tokens=2000, timeout=60, json_mode=True)
    assert json.loads(text) == {"ok": True}
    assert captured["url"].endswith(
        "/models/gemini-3.5-flash-lite:generateContent")
    assert "test-key" not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == "test-key"
    assert captured["body"]["generationConfig"]["responseMimeType"] == \
        "application/json"
    assert captured["body"]["systemInstruction"]["parts"][0]["text"] == "sys"
    assert captured["timeout"] == 60
    assert captured["trust_env"] is True


@pytest.mark.asyncio
async def test_rest_failure_falls_back_to_litellm(monkeypatch):
    captured = {}
    _fake_client(monkeypatch, _Response(status_code=401, payload={}), captured)
    calls = []

    class _Msg:
        content = "fallback text"

    class _Choice:
        message = _Msg()

    class _Resp:
        choices = [_Choice()]

    async def fake_acompletion(**kwargs):
        calls.append(kwargs)
        return _Resp()

    monkeypatch.setattr(interpreter, "_get_acompletion",
                        lambda: fake_acompletion)
    text = await interpreter._complete_text(
        CANDIDATE, [{"role": "user", "content": "hi"}])
    assert text == "fallback text"
    assert calls[0]["model"] == CANDIDATE["model"]


def test_placeholder_model_keeps_litellm_path():
    assert interpreter._gemini_model_name("gemini/test") is None
    assert interpreter._gemini_model_name("test/model") is None
    assert interpreter._gemini_model_name(
        "gemini/gemini-3.5-flash-lite") == "gemini-3.5-flash-lite"
    assert interpreter._gemini_model_name(
        "gemini-3.5-flash-lite") == "gemini-3.5-flash-lite"


def test_default_candidate_not_duplicated(monkeypatch):
    monkeypatch.setattr(llm_client, "api_key", "k")
    monkeypatch.setattr(llm_client, "fallback_key", "k")
    monkeypatch.setattr(llm_client, "model",
                        "gemini/gemini-3.5-flash-lite")
    monkeypatch.setattr(llm_client, "fallback_model",
                        "gemini/gemini-3.5-flash-lite")
    providers = llm_client.get_providers()
    assert len(providers) == 1
