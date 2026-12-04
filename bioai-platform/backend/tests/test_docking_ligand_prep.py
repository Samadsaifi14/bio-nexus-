"""Regression tests for robust SMILES-to-PDBQT ligand preparation."""
from __future__ import annotations

import urllib.error

import pytest

from app.tools import docking


PROBLEM_SMILES = r"CC/C(=C(\C1=CC=C(C=C1)O)/C2=CC=C(C=C2)OCCN(C)C)/C3=CC=CC=C3"


def test_rdkit_generates_3d_sdf_for_reported_smiles():
    sdf = docking._rdkit_smiles_to_sdf(PROBLEM_SMILES)
    text = sdf.decode("utf-8")
    assert "V2000" in text or "V3000" in text
    assert "$$$$" in text
    # Explicit hydrogens and non-zero coordinates should be present.
    assert len(text.splitlines()) > 10


def test_cactus_404_falls_back_to_rdkit(monkeypatch):
    calls = {"fallback": 0}

    def cactus_404(*args, **kwargs):
        raise urllib.error.HTTPError(args[0].full_url, 404, "Not Found", {}, None)

    def fake_convert(path):
        calls["fallback"] += 1
        with open(path, encoding="utf-8") as handle:
            sdf_text = handle.read()
        assert "V2000" in sdf_text or "V3000" in sdf_text
        return "ROOT\nATOM      1 C1   LIG A   1       0.000   0.000   0.000  1.00  0.00     0.000 C\nENDROOT\nTORSDOF 0\n"

    monkeypatch.setattr(docking.urllib.request, "urlopen", cactus_404)
    monkeypatch.setattr(docking, "_sdf_to_pdbqt", fake_convert)

    result = docking.smiles_to_pdbqt(PROBLEM_SMILES)
    assert "ATOM" in result
    assert calls["fallback"] == 1


def test_invalid_smiles_fails_before_remote_request(monkeypatch):
    def unexpected_request(*args, **kwargs):
        pytest.fail("Invalid SMILES must not be sent to CACTUS.")

    monkeypatch.setattr(docking.urllib.request, "urlopen", unexpected_request)
    with pytest.raises(ValueError, match="SMILES is invalid"):
        docking.smiles_to_pdbqt("not-a-valid-smiles(")
