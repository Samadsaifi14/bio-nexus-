"""Docking status/error-shape regressions (2026-12-22 outage-window fix).

- A missing job must return 404, not 500: the status lookup uses
  maybe_single(), whose execute() returns None when no row matches.
- User-facing job errors must never contain a Python traceback, including
  legacy rows that stored ``f"{exc}\\n\\n{traceback}"``.
"""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import docking


class _FakeQuery:
    """Minimal chainable stand-in for the Supabase query builder."""

    def __init__(self, result):
        self._result = result

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def maybe_single(self):
        return self

    def execute(self):
        return self._result


class _FakeSupabase:
    def __init__(self, result):
        self._result = result

    def table(self, _name):
        return _FakeQuery(self._result)


def _status(monkeypatch, result):
    monkeypatch.setattr(docking, "get_client", lambda: _FakeSupabase(result))
    return asyncio.run(docking.get_docking_job("job-1", user_id="user-1"))


def test_missing_job_returns_404_not_500(monkeypatch):
    # maybe_single().execute() returns None when no row matches.
    with pytest.raises(HTTPException) as excinfo:
        _status(monkeypatch, None)
    assert excinfo.value.status_code == 404
    assert excinfo.value.detail == "Docking job not found"


def test_missing_job_empty_data_returns_404(monkeypatch):
    with pytest.raises(HTTPException) as excinfo:
        _status(monkeypatch, SimpleNamespace(data=None))
    assert excinfo.value.status_code == 404


def test_failed_job_error_has_no_traceback(monkeypatch):
    row = {
        "id": "job-1",
        "status": "failed",
        "storage_url": None,
        "result_sdf": None,
        "error": "Invalid PDB ID: 'XXXX'\n\nTraceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad",
    }
    response = _status(monkeypatch, SimpleNamespace(data=row))
    assert response.status == "failed"
    assert response.error == "Invalid PDB ID: 'XXXX'"
    assert "Traceback" not in response.error


def test_public_error_passthrough_and_caps():
    assert docking._public_error(None) is None
    assert docking._public_error("") == ""
    assert docking._public_error("plain failure") == "plain failure"
    assert len(docking._public_error("x" * 900)) == 500
