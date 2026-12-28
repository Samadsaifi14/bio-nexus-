import asyncio
import json
import hashlib
import logging
import re
from typing import AsyncGenerator

import httpx

from app.config import settings
from app.ai.llm_client import llm_client
from app.ai.prompts import get_prompt

logger = logging.getLogger(__name__)

_litellm = None
_litellm_tried = False


def _get_acompletion():
    """Lazily import litellm so a missing/broken install never breaks import.

    Returns the ``acompletion`` callable or None (callers turn that into a
    friendly error instead of a stack trace)."""
    global _litellm, _litellm_tried
    if _litellm_tried:
        return getattr(_litellm, "acompletion", None) if _litellm else None
    _litellm_tried = True
    try:
        import litellm as _m  # noqa: PLC0415 - deliberate lazy import

        # gemini-3.5-flash-lite rejects `temperature` through LiteLLM
        # (UnsupportedParamsError — the production unavailable cause);
        # dropping unsupported params keeps the fallback route usable.
        _m.drop_params = True
        _litellm = _m
        return _m.acompletion
    except Exception as e:  # pragma: no cover - env dependent
        logger.warning("litellm not importable, AI interpretation disabled: %s", e)
        _litellm = None
        return None


def _gemini_model_name(model: str) -> str | None:
    """Bare Gemini model id for direct REST, or None for non-Gemini routes.

    Only real ``gemini-*`` ids qualify (``gemini/gemini-3.5-flash-lite`` or
    ``gemini-3.5-flash-lite``); placeholders such as ``gemini/test`` keep the
    LiteLLM path so tests/other providers are untouched.
    """
    name = (model or "").strip()
    if name.startswith("gemini/"):
        name = name[len("gemini/"):]
    return name if name.startswith("gemini-") else None


async def _gemini_rest_text(candidate: dict, messages: list[dict], *,
                            temperature: float, max_tokens: int,
                            timeout: float, json_mode: bool = False) -> str:
    """Direct generativelanguage generateContent call.

    Production evidence (2026-12-29): Samad's new-format Google API key
    works against direct REST (NutriScan proves it live) while the LiteLLM
    route returned unavailable for explain/suggest-groups, so Gemini
    candidates go direct first. The key travels in the x-goog-api-key
    header only — never in the URL, logs, or error text.
    """
    model = _gemini_model_name(candidate.get("model", ""))
    api_key = candidate.get("api_key") or ""
    if not model or not api_key:
        raise ValueError("not a direct-Gemini candidate")
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
    turns = [{"role": "model" if m.get("role") == "assistant" else "user",
              "parts": [{"text": m.get("content", "")}]}
             for m in messages if m.get("role") != "system"]
    body: dict = {"contents": turns,
                  "generationConfig": {"temperature": temperature,
                                       "maxOutputTokens": max_tokens}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent")
    # Try the environment's proxy config first, then direct egress: a
    # malformed proxy env var must not break the Google call (observed
    # locally: Invalid port from an IPv6 proxy URL), while proxied
    # deployments still need the first attempt. HF egresses directly.
    response = None
    last_exc: Exception | None = None
    for trust_env in (True, False):
        try:
            async with httpx.AsyncClient(timeout=timeout,
                                         trust_env=trust_env) as client:
                response = await client.post(
                    url, json=body,
                    headers={"x-goog-api-key": api_key,
                             "Content-Type": "application/json"})
            break
        except Exception as exc:  # transport/proxy failure -> try direct
            last_exc = exc
    if response is None:
        raise RuntimeError(f"Gemini REST transport failed: {last_exc}")
    if response.status_code != 200:
        raise RuntimeError(f"Gemini REST HTTP {response.status_code}")
    data = response.json()
    parts = (((data.get("candidates") or [{}])[0].get("content") or {})
             .get("parts") or [])
    text = "".join(part.get("text", "") for part in parts).strip()
    if not text:
        raise ValueError("Gemini REST returned an empty explanation.")
    return text


async def _complete_text(candidate: dict, messages: list[dict], *,
                         temperature: float = 0.3, max_tokens: int = 2000,
                         timeout: float = 60, json_mode: bool = False) -> str:
    """One completion: direct Gemini REST primary, LiteLLM fallback.

    Provider/model labels stay the candidate's own; a REST failure falls
    through to LiteLLM for the same candidate before callers move on, so
    the honest unavailable state only appears when both routes fail.
    """
    if _gemini_model_name(candidate.get("model", "")):
        try:
            return await _gemini_rest_text(
                candidate, messages, temperature=temperature,
                max_tokens=max_tokens, timeout=timeout, json_mode=json_mode)
        except Exception as exc:
            logger.warning("Direct Gemini REST failed for %s: %s; "
                           "falling back to LiteLLM", candidate.get("model"), exc)
    acompletion = _get_acompletion()
    if acompletion is None:
        raise RuntimeError("LLM provider library is not installed.")
    response = await acompletion(
        model=candidate["model"], messages=messages,
        temperature=temperature, max_tokens=max_tokens, timeout=timeout,
        api_key=candidate["api_key"])
    return (response.choices[0].message.content or "") if response.choices else ""


def _retry_delay_seconds(error: BaseException) -> float | None:
    """Parse litellm/rate-limit errors of the form 'retry in 9.7s' or 'retry in 30 seconds'."""
    text = str(error)
    for pattern in (
        r"retry[^\d]{0,20}(\d+(?:\.\d+)?)\s*s\b",
        r"retry[^\d]{0,20}(\d+(?:\.\d+)?)\s+seconds?\b",
    ):
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            try:
                delay = float(m.group(1))
                return min(max(delay, 1.0), 30.0)
            except ValueError:
                return None
    return None


def _is_model_missing(error: BaseException) -> bool:
    """True when the provider reports the model doesn't exist / isn't enabled —
    retrying it is pointless, so move on to the next provider immediately."""
    text = str(error).lower()
    return any(
        needle in text
        for needle in (
            "not found",
            "not support",
            "notfounderror",
            "modelnotfound",
            "models/",
            "is not found",
            "not accessible",
            "does not exist",
        )
    )


def _friendly_error(error: BaseException) -> str:
    text = str(error)
    if "organization_restricted" in text or "Organization has been restricted" in text:
        return "AI interpretation is temporarily unavailable due to a provider restriction. Please try again later."
    if _is_model_missing(error):
        return "AI interpretation unavailable: the configured AI model is not available on its provider. Check the PRO_MODEL / API key settings."
    if "QUOTA_EXCEEDED" in text or "429" in text or "rate limit" in text.lower() or "too many requests" in text.lower():
        delay = _retry_delay_seconds(error)
        if delay:
            return f"The AI provider is rate-limited (try again in ~{delay:.0f}s). Retrying with backups…"
        return "The AI provider is rate-limited. Retrying with backups…"
    if "permission_denied" in text.lower() or "401" in text:
        return "AI interpretation unavailable: provider authentication failed."
    if "timeout" in text.lower() or "timed out" in text.lower():
        return "AI interpretation timed out. Please try again."
    if len(text) > 180:
        return f"AI interpretation failed: {text[:180]}…"
    return f"AI interpretation failed: {text}"


def _numeric_grounding(text: str, context: dict) -> dict:
    """Check numeric presence only; this does not establish biological truth."""
    from app.services.evidence_policy import numbers
    evidence = json.dumps(context, sort_keys=True, separators=(",", ":"), default=str)
    unsupported = set(numbers(text)) - set(numbers(evidence))
    if unsupported:
        raise ValueError("AI explanation contained numeric claims absent from the recorded evidence.")
    return {
        "status": "numeric_fidelity_passed",
        "evidence_sha256": hashlib.sha256(evidence.encode()).hexdigest(),
        "evidence_class": "AI-generated interpretation",
        "limitations": ["Numeric presence does not verify units, attribution, citations, causality or biological correctness."],
    }


async def interpret_stream(pipeline_type: str, context: dict) -> AsyncGenerator[str, None]:
    acompletion = _get_acompletion()

    candidates = llm_client.get_all_candidates()
    if not candidates:
        yield _error_event("No LLM API keys configured. AI interpretation unavailable.")
        return

    prompt = llm_client.build_prompt(pipeline_type, context)
    last_error = None

    for candidate in candidates:
        # Per-provider retries with exponential backoff, honoring any
        # provider-returned retry-after delay (e.g. Gemini free-tier 429s).
        for attempt in range(3):
            try:
                if _gemini_model_name(candidate["model"]):
                    # Direct REST primary (see _complete_text); the complete
                    # reply is admitted only after its grounding gate below.
                    text = await _complete_text(
                        candidate, [{"role": "user", "content": prompt}],
                        temperature=0.3, max_tokens=2000, timeout=25)
                else:
                    if acompletion is None:
                        raise RuntimeError("LLM provider library is not installed.")
                    response = await acompletion(
                        model=candidate["model"],
                        messages=[{"role": "user", "content": prompt}],
                        temperature=0.3,
                        max_tokens=2000,
                        stream=True,
                        timeout=25,
                        api_key=candidate["api_key"],
                    )
                    # Do not expose an incomplete provider reply or mix it with a
                    # backup reply. Admit the complete explanation only after its gate.
                    parts = []
                    async for chunk in response:
                        if chunk.choices and chunk.choices[0].delta.content:
                            parts.append(chunk.choices[0].delta.content)
                    text = "".join(parts)
                if not text.strip():
                    raise ValueError("AI provider returned an empty explanation.")
                grounding = _numeric_grounding(text, context)
                yield _chunk_event(text)
                yield _done_event({"model": candidate["model"], "pipeline_type": pipeline_type, "grounding": grounding})
                return
            except Exception as e:
                last_error = e
                logger.warning(
                    "LLM provider %s attempt %d failed: %s",
                    candidate["name"],
                    attempt + 1,
                    e,
                )
                if _is_model_missing(e):
                    break
                delay = _retry_delay_seconds(e) or (2 ** attempt)
                if attempt < 2:
                    yield _retry_event(candidate["name"], attempt + 1, delay)
                    await asyncio.sleep(delay)

        yield _notice_event(f"Provider {candidate['name']} unavailable, trying next…")

    yield _error_event(_friendly_error(last_error) if last_error else "All AI providers failed.")


async def interpret_text(pipeline_type: str, context: dict) -> dict:
    """Non-streaming interpretation for pipeline runs — same retry/fallback logic."""

    candidates = llm_client.get_all_candidates()
    if not candidates:
        return {"interpretation": "AI interpretation unavailable: no LLM API keys configured"}

    prompt = llm_client.build_prompt(pipeline_type, context)
    last_error = None

    for candidate in candidates:
        for attempt in range(3):
            try:
                text = await asyncio.wait_for(
                    _complete_text(
                        candidate, [{"role": "user", "content": prompt}],
                        temperature=0.3, max_tokens=2000, timeout=25),
                    timeout=30,
                )
                if text:
                    return {"interpretation": text, "grounding": _numeric_grounding(text, context)}
            except Exception as e:
                last_error = e
                logger.warning("LLM provider %s attempt %d failed: %s", candidate["name"], attempt + 1, e)
                if _is_model_missing(e):
                    break
                delay = _retry_delay_seconds(e) or (2 ** attempt)
                if attempt < 2:
                    await asyncio.sleep(delay)

    return {"interpretation": _friendly_error(last_error) if last_error else "All AI providers failed."}


def _chunk_event(text: str) -> str:
    return f"data: {json.dumps({'chunk': text})}\n\n"


def _done_event(meta: dict) -> str:
    return f"data: {json.dumps({'done': True, 'meta': meta})}\n\n"


def _error_event(msg: str) -> str:
    return f"data: {json.dumps({'error': msg})}\n\n"


def _retry_event(provider_name: str, attempt: int, delay: float) -> str:
    return f"data: {json.dumps({'notice': f'Retrying {provider_name} (attempt {attempt + 1}) in ~{delay:.0f}s…'})}\n\n"


def _notice_event(msg: str) -> str:
    return f"data: {json.dumps({'notice': msg})}\n\n"
