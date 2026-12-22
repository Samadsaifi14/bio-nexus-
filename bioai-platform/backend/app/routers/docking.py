from __future__ import annotations

import json
import hashlib
import logging
import math
import re
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from typing import Any, Optional

from app.services.supabase import get_client
from app.services.auth import require_user_id
from app.services import job_registry
from app.services.ssrf import validate_url
router = APIRouter(prefix="/api/docking", tags=["Docking"])
_TABLE = "docking_jobs"
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Request / response schemas (match frontend DockingResult type)
# ---------------------------------------------------------------------------

class DockingJobCreate(BaseModel):
    pdb_id: str = ""
    smiles: str
    pdb_url: str = ""
    grid_center: Optional[list[float]] = None
    grid_size: list[float] = Field(default_factory=lambda: [20.0, 20.0, 20.0])
    exhaustiveness: int = Field(default=32, ge=1, le=64)
    num_modes: int = 9
    seed: int = 42


class DockingJobResponse(BaseModel):
    job_id: str
    status: str
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _prune_old(supabase, max_rows: int = 200):
    try:
        rows = (
            supabase.table(_TABLE)
            .select("id")
            .order("created_at", desc=True)
            .range(max_rows, max_rows + 1000)
            .execute()
            .data
        )
        if rows:
            supabase.table(_TABLE).delete().in_(
                "id", [r["id"] for r in rows]
            ).execute()
    except Exception:
        pass


def _public_error(error: Optional[str]) -> Optional[str]:
    """User-facing job error: the failure message only, never a traceback.

    Older rows stored ``f"{exc}\\n\\n{traceback}"``; strip everything from the
    traceback marker onward so those jobs also render cleanly. The full
    traceback belongs in server logs (see _run_docking_sync).
    """
    if not error:
        return error
    cleaned = error.split("\n\nTraceback", 1)[0].split("\nTraceback", 1)[0].strip()
    return cleaned[:500] or "Docking job failed"


def _row_to_response(row: dict) -> dict:
    """Convert a Supabase row to the frontend DockingResult shape."""
    result = None

    # Prefer Storage URL (Phase 0c)
    storage_url = row.get("storage_url")
    if storage_url:
        from app.services.artifact_storage import download_json
        result = download_json(storage_url)
    elif row.get("result_sdf"):
        try:
            result = json.loads(row["result_sdf"])
        except Exception:
            pass

    return {
        "job_id": row["id"],
        "status": row["status"],
        "result": result,
        "error": _public_error(row.get("error")),
    }


def _row_to_list_response(row: dict) -> dict:
    """Lightweight row conversion for list views — skips Storage downloads."""
    return {
        "job_id": row["id"],
        "status": row["status"],
        "result": None,
        "error": _public_error(row.get("error")),
    }


def _ligand_properties(smiles: str) -> dict:
    """Compute essential ligand properties from SMILES using RDKit.

    Uses the same descriptor conventions as the ADMET tool (HBA = N+O count).
    """
    try:
        from rdkit import Chem
        from rdkit.Chem import Descriptors, Lipinski, rdMolDescriptors
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return {}
        hydrogen_count = sum(a.GetTotalNumHs() for a in mol.GetAtoms())
        return {
            "molecular_formula": rdMolDescriptors.CalcMolFormula(mol),
            "molecular_weight": round(Descriptors.MolWt(mol), 2),
            "heavy_atoms": int(mol.GetNumHeavyAtoms()),
            "hydrogen_count": int(hydrogen_count),
            "total_atoms": int(mol.GetNumHeavyAtoms() + hydrogen_count),
            "rotatable_bonds": int(Lipinski.NumRotatableBonds(mol)),
            "tpsa": round(Descriptors.TPSA(mol, includeSandP=True), 2),
            "hbd": int(Lipinski.NumHDonors(mol)),
            "hba": int(rdMolDescriptors.CalcNumLipinskiHBA(mol)),
            "logp": round(Descriptors.MolLogP(mol), 2),
        }
    except Exception:
        return {}


def _obabel_version() -> str:
    """Best-effort Open Babel `--version` probe; returns the first line or 'unknown'."""
    import subprocess as _sp
    try:
        from app.tools.docking import _ensure_obabel
        r = _sp.run([_ensure_obabel(), "--version"], capture_output=True, text=True, timeout=15)
    except Exception:
        return "unknown"
    first = (r.stdout or r.stderr or "").splitlines()
    return first[0][:80] if first else "unknown"


def _rdkit_version() -> str:
    try:
        import rdkit
        return rdkit.__version__
    except Exception:
        return "unknown"


def _engines_manifest(obabel_version: str, rdkit_version: str, vina_version: str,
                      grid_source: str, grid_source_labels: dict,
                      exhaustiveness: int, num_modes: int, seed: int, gnina_version: str = "") -> list[dict]:
    return [
        {
            "role": "receptor_prep",
            "engine": "Open Babel",
            "version": obabel_version,
            "note": "Rigid PDB-to-PDBQT conversion with Gasteiger charges requested; protonation state not validated",
        },
        {
            "role": "ligand_3d",
            "engine": "NCI CACTUS / RDKit ETKDG",
            "version": rdkit_version,
            "note": "CACTUS 3D SDF preferred; local RDKit ETKDG conformer with MMFF94s (or UFF) optimisation is used when the remote resolver or conversion is unavailable",
        },
        {
            "role": "ligand_prep",
            "engine": "Open Babel",
            "version": obabel_version,
            "note": "PDBQT conversion with MMFF94s minimization when available",
        },
        {
            "role": "ligand_properties",
            "engine": "RDKit",
            "version": rdkit_version,
            "note": "SMILES descriptors (formula, MW, logP, TPSA, HBD/HBA)",
        },
        {
            "role": "docking_box",
            "engine": "fpocket 2.0" if grid_source == "pocket" else "Bio Nexus grid logic",
            "version": "",
            "note": grid_source_labels.get(grid_source, grid_source),
        },
        {
            "role": "docking",
            "engine": "AutoDock Vina",
            "version": vina_version,
            "note": f"exhaustiveness={exhaustiveness}, num_modes={num_modes}, seed={seed} (fixed for reproducibility)",
        },
        {
            "role": "cnn_rescoring",
            "engine": "Gnina",
            "version": gnina_version or "not detected",
            "note": "CNN rescoring of Vina poses (skipped when gnina binary unavailable)",
        },
        {
            "role": "interactions",
            "engine": "RDKit",
            "version": rdkit_version,
            "note": "Chemical-feature donor/acceptor, hydrophobe, ionizable-group, and aromatic-ring geometry; unavailable when chemical mapping fails",
        },
    ]


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------

def _run_docking_sync(job_id: str, payload: dict):
    """Run the full docking pipeline synchronously (in a thread)."""
    supabase = get_client()
    try:
        supabase.table(_TABLE).update({"status": "running"}).eq("id", job_id).execute()

        from app.tools.docking import (
            fetch_pdb_from_rcsb,
            compute_grid_center,
            compute_pocket_grid,
            smiles_to_pdbqt,
            pdb_to_pdbqt_receptor,
            run_vina,
        )
        import urllib.request
        from app.services.ssrf import validate_url

        pdb_id = payload.get("pdb_id", "").strip().upper()
        pdb_url = payload.get("pdb_url", "").strip()
        smiles = payload.get("ligand_smiles") or payload.get("smiles")
        if not smiles:
            raise ValueError("Missing ligand_smiles in job payload")

        # 1. Obtain PDB text
        pdb_text: str | None = None
        if pdb_url:
            validate_url(pdb_url)  # SSRF guard even in worker
            try:
                # URL passed the SSRF allowlist (validate_url) above
                with urllib.request.urlopen(pdb_url, timeout=30) as response:  # nosemgrep
                    pdb_text = response.read().decode("utf-8", errors="replace")
            except Exception:
                pass
        if not pdb_text and pdb_id:
            pdb_text = fetch_pdb_from_rcsb(pdb_id)

        if not pdb_text:
            raise RuntimeError(
                "Could not obtain a PDB structure. "
                "Provide a valid pdb_id or pdb_url."
            )

        # 2. Build receptor PDB: protein ATOM records only.
        #    - first model only (NMR ensembles duplicate every chain per model)
        #    - altloc " " or "A" only (alternate conformations overlap)
        protein_lines: list[str] = []
        seen_model = False
        for l in pdb_text.splitlines():
            rec = l[:6].strip()
            if rec == "MODEL":
                if seen_model:
                    break
                seen_model = True
                continue
            if rec == "ENDMDL":
                break
            if rec == "ATOM":
                if len(l) > 16 and l[16] not in (" ", "A"):
                    continue
                protein_lines.append(l)
            elif rec in ("TER", "END"):
                protein_lines.append(l)
        protein_pdb = "\n".join(protein_lines) if protein_lines else pdb_text

        # 3. Docking box: user-specified > fpocket top pocket > centroid.
        #    Centroid is blind docking — labelled as such in the result so
        #    consumers know affinities from it are low-confidence.
        grid_source = "user"
        pocket_candidates: list[dict] = []
        selected_pocket_rank: int | None = None
        grid_center = payload.get("grid_center")
        grid_size = payload.get("grid_size", [20.0, 20.0, 20.0])
        pocket_grid = compute_pocket_grid(protein_pdb)
        if pocket_grid:
            pocket_candidates = pocket_grid.get("candidates", [])
        if not grid_center or all(v == 0 for v in grid_center):
            if pocket_grid:
                grid_center = pocket_grid["center"]
                grid_size = pocket_grid["size"]
                grid_source = "pocket"
                selected_pocket_rank = pocket_grid.get("selected_rank")
            else:
                grid_center = compute_grid_center(protein_pdb)
                grid_source = "centroid"

        # 4. Prepare receptor
        protein_pdbqt = pdb_to_pdbqt_receptor(protein_pdb)
        receptor_atom_lines = [line for line in protein_pdb.splitlines() if line.startswith("ATOM")]
        receptor_pdbqt_atom_lines = [line for line in protein_pdbqt.splitlines() if line.startswith(("ATOM", "HETATM"))]
        receptor_input_hydrogens = sum(1 for line in receptor_atom_lines if line[76:78].strip().upper() == "H")
        receptor_pdbqt_hydrogens = sum(
            1 for line in receptor_pdbqt_atom_lines
            if (line[76:78].strip().upper() if len(line) >= 78 else line.split()[-1].upper()).startswith("H")
        )
        receptor_prep_evidence = {
            "input_protein_atom_records": len(receptor_atom_lines),
            "input_explicit_hydrogen_records": receptor_input_hydrogens,
            "prepared_pdbqt_atom_records": len(receptor_pdbqt_atom_lines),
            "prepared_pdbqt_hydrogen_atom_types": receptor_pdbqt_hydrogens,
            "input_water_records_excluded": sum(1 for line in pdb_text.splitlines() if line.startswith("HETATM") and line[17:20].strip().upper() in {"HOH", "WAT", "H2O"}),
            "input_other_hetero_records_excluded": sum(1 for line in pdb_text.splitlines() if line.startswith("HETATM") and line[17:20].strip().upper() not in {"HOH", "WAT", "H2O"}),
            "caveat": "Record counts document the conversion input/output only; protonation, tautomer state, missing atoms, and biological assembly were not validated.",
        }

        # 5. Prepare ligand
        lig_pdbqt = smiles_to_pdbqt(smiles)
        ligand_pdbqt_atom_count = sum(1 for line in lig_pdbqt.splitlines() if line.startswith(("ATOM", "HETATM")))

        # 6. Run AutoDock Vina — fixed seed for reproducibility,
        #    publication-grade exhaustiveness default.
        seed = int(payload.get("seed", 42))
        vina_result = run_vina(
            protein_pdbqt=protein_pdbqt,
            ligand_pdbqt=lig_pdbqt,
            grid_center=grid_center,
            grid_size=grid_size,
            exhaustiveness=payload.get("exhaustiveness", 32),
            num_modes=payload.get("num_modes", 9),
            seed=seed,
        )

        # 7. Compute interaction summary for best pose
        interaction_analysis = {
            "status": "COMPUTED",
            "method": "RDKit chemical features and coordinate geometry; per-contact evidence is listed by interaction type",
            "limitations": "Geometric contact screening is not an energy calculation or experimental validation.",
        }
        # Keep best-pose contacts independent from the optional per-pose summary:
        # a malformed MODEL block must never erase valid primary contact evidence.
        try:
            interactions = _compute_interactions(protein_pdb, _first_pose_pdbqt(vina_result.get("result_pdbqt", "")), smiles)
            interaction_analysis["status"] = interactions.get("status", "COMPUTED")
            interaction_analysis["engine"] = interactions.get("engine", "RDKit")
            interaction_analysis["engine_version"] = interactions.get("engine_version")
            interaction_analysis["method"] = interactions.get("method")
            interaction_analysis["limitations"] = "; ".join(interactions.get("limitations", [])) if isinstance(interactions.get("limitations"), list) else interactions.get("limitations", interaction_analysis["limitations"])
            interaction_analysis["hydrogen_coordinate_provenance"] = interactions.get("hydrogen_coordinate_provenance")
            interaction_analysis["protein_parse"] = interactions.get("protein_parse")
            interaction_analysis["scientific_limitations"] = interactions.get("limitations", [])
            if (receptor_prep_evidence.get("input_other_hetero_records_excluded", 0)
                    or receptor_prep_evidence.get("input_water_records_excluded", 0)):
                interaction_analysis["status"] = "DEGRADED"
                interaction_analysis["receptor_coverage"] = {
                    "input_other_hetero_records_excluded": receptor_prep_evidence.get("input_other_hetero_records_excluded", 0),
                    "input_water_records_excluded": receptor_prep_evidence.get("input_water_records_excluded", 0),
                    "note": "Interactions are calculated against the prepared protein ATOM records; excluded HETATM groups and waters are not included.",
                }
        except Exception as e:
            interactions = {"hbonds": [], "hydrophobic": [], "pi_stacking": [], "salt_bridges": []}
            interaction_analysis = {
                "status": "UNAVAILABLE",
                "stage": "best_pose_contacts",
                "reason": type(e).__name__,
                "message": str(e)[:300],
                "limitations": "Interaction calculation failed; empty lists are not evidence of no contacts.",
            }
        try:
            pose_interactions = _summarize_pose_interactions(
                protein_pdb, vina_result.get("result_pdbqt", ""), smiles
            )
            interaction_analysis["pose_summary_status"] = "COMPUTED"
        except Exception as e:
            pose_interactions = []
            interaction_analysis["pose_summary_status"] = "UNAVAILABLE"
            interaction_analysis["pose_summary_reason"] = type(e).__name__
            interaction_analysis["pose_summary_message"] = str(e)[:300]
            if interaction_analysis["status"] == "COMPUTED":
                interaction_analysis["status"] = "PARTIAL"
            logger.warning("Per-pose interaction summary failed for docking job %s: %s", job_id, e)

        try:
            from app.services.docking_pose_analytics import cluster_poses, water_mediated_interactions
            pose_analytics = {
                "pose_clustering": cluster_poses(vina_result.get("result_pdbqt", "")),
                "water_mediated_interactions": water_mediated_interactions(
                    pdb_text, vina_result.get("result_pdbqt", "")
                ),
                "scientific_boundary": {
                    "pose_rmsd": "Atom-order coordinate-frame RMSD; not symmetry-corrected and not a crystallographic accuracy measurement.",
                    "water_bridges": "Distance-based geometric screen; not a hydrogen-bond energy or occupancy calculation.",
                },
            }
        except Exception as e:
            pose_analytics = {"status": "UNAVAILABLE", "reason": type(e).__name__}

        # 8. CNN rescoring with Gnina (optional, graceful fallback)
        cnn_rescoring = None
        gnina_available = False
        try:
            from app.tools.gnina_rescore import rescore_with_gnina
            cnn_rescoring = rescore_with_gnina(
                receptor_pdb=protein_pdb,
                vina_output_pdbqt=vina_result.get("result_pdbqt", ""),
            )
            gnina_available = cnn_rescoring is not None
        except Exception as e:
            logger.info("Gnina rescoring skipped: %s", e)

        # 9. Ligand essential data (from SMILES, RDKit)
        ligand_properties = _ligand_properties(smiles)

        # 10. Engine manifest — every tool that touched this result, with its
        #     version and role, so the frontend never has to guess provenance.
        grid_source_labels = {
            "user": "User-specified docking box",
            "pocket": "fpocket top pocket (computed locally)",
            "centroid": "Protein centroid (blind docking) — low-confidence box choice",
        }
        obabel_version = _obabel_version()
        engines = _engines_manifest(
            obabel_version=obabel_version,
            rdkit_version=_rdkit_version(),
            vina_version=vina_result.get("vina_version", ""),
            grid_source=grid_source,
            grid_source_labels=grid_source_labels,
            exhaustiveness=int(payload.get("exhaustiveness", 32) or 32),
            num_modes=int(payload.get("num_modes", 9) or 9),
            seed=seed,
            gnina_version="gnina 1.3.2 (CNN)" if gnina_available else "",
        )

        result_obj = {
            "pdb_id": pdb_id,
            "smiles": smiles,
            "poses": vina_result["poses"],
            "num_poses": vina_result["num_poses"],
            "ligand_properties": ligand_properties,
            "box_center": {
                "x": grid_center[0],
                "y": grid_center[1],
                "z": grid_center[2],
            },
            "box_size": {
                "x": grid_size[0],
                "y": grid_size[1],
                "z": grid_size[2],
            },
            "vina_log": vina_result.get("vina_log", ""),
            "vina_version": vina_result.get("vina_version", ""),
            "vina_seed": seed,
            "vina_exhaustiveness": (vina_result.get("vina_meta") or {}).get("exhaustiveness"),
            "vina_num_modes": int(payload.get("num_modes", 9) or 9),
            "grid_source": grid_source,
            "pocket_candidates": pocket_candidates,
            "selected_pocket_rank": selected_pocket_rank,
            "grid_source_label": grid_source_labels.get(grid_source, grid_source),
            "engines": engines,
            "receptor_prep": "Rigid protein ATOM records converted from PDB to PDBQT with Open Babel and Gasteiger charge assignment requested. Protonation is not experimentally verified; waters and other HETATM records are excluded from the receptor input.",
            "receptor_prep_evidence": receptor_prep_evidence,
            "ligand_prep": "3D structure via NCI CACTUS; PDBQT via Open Babel with MMFF94s minimization when available",
            "ligand_prep_evidence": {"input_smiles": smiles, "prepared_pdbqt_atom_records": ligand_pdbqt_atom_count, "protonation": "Open Babel pH 7.4 option requested during ligand PDBQT conversion; not experimentally validated"},
            "interactions": interactions,
            "interaction_analysis": interaction_analysis,
            "pose_interactions": pose_interactions,
            "pose_analytics": pose_analytics,
            "cnn_rescoring": cnn_rescoring,
            "ligand_pdb": vina_result.get("ligand_pdb", ""),
            "result_pdbqt": vina_result.get("result_pdbqt", ""),
            "result_sdf": vina_result.get("result_sdf", ""),
            "sdf_export_error": vina_result.get("sdf_export_error"),
            "receptor_pdb": protein_pdb,
        }

        # AI interpretation (best-effort, never blocks)
        try:
            import asyncio
            from app.ai.tool_interpreter import interpret_tool_result
            ai_interp = asyncio.run(interpret_tool_result("docking", result_obj))
            if ai_interp:
                result_obj["ai_interpretation"] = ai_interp
        except Exception:
            pass

        # Offload to Supabase Storage; DB keeps only the URL
        from app.services.artifact_storage import upload_json
        storage_url = upload_json(job_id, "result", result_obj)

        supabase.table(_TABLE).update({
            "status": "complete",
            "storage_url": storage_url,
            "result_sdf": None,  # cleared — data lives in Storage now
        }).eq("id", job_id).execute()
        job_registry.propagate_patch("docking", job_id, {"status": "complete", "storage_url": storage_url})

    except Exception as exc:
        # Full traceback goes to server logs only; the stored/returned error
        # is the plain failure message (see _public_error).
        logger.exception("Docking job %s failed", job_id)
        supabase.table(_TABLE).update({
            "status": "failed",
            "error": str(exc)[:500] or type(exc).__name__,
        }).eq("id", job_id).execute()
        job_registry.propagate_patch("docking", job_id, {"status": "failed", "error": str(exc)})
    finally:
        _prune_old(supabase)


# ---------------------------------------------------------------------------
# Geometric interaction detector (H-bonds, hydrophobic, pi-stacking, salt bridges)
# ---------------------------------------------------------------------------

    # Protein atom classification
_HYDROPHOBIC_RES = {"ALA", "VAL", "LEU", "ILE", "MET", "PHE", "TRP", "PRO", "GLY"}
_AROMATIC_RES = {"PHE", "TRP", "TYR", "HIS"}

# Atoms in aromatic rings by residue (PDB atom names)
_AROMATIC_RING_ATOMS = {
    "PHE": ["CG", "CD1", "CD2", "CE1", "CE2", "CZ"],
    "TYR": ["CG", "CD1", "CD2", "CE1", "CE2", "CZ"],
    "HIS": ["CG", "ND1", "CD2", "CE1", "NE2"],
    "TRP": ["CG", "CD1", "CD2", "NE1", "CE2", "CE3", "CZ2", "CZ3", "CH2"],
}

# Two-ring centroids for TRP (5-membered + 6-membered)
_TRP_RING_ATOMS = {
    "five": ["CD1", "NE1", "CE2", "CG", "CD2"],
    "six": ["CE2", "CD2", "CZ2", "CH2", "CZ3", "CE3"],
}

# Polar atoms eligible for H-bonding
_POLAR_ATOMS = {"N", "O", "S"}

# Residue-level charge groups for salt bridges
_ANIONIC_RES = {"ASP", "GLU"}
_CATIONIC_RES = {"LYS", "ARG", "HIS"}

# Atom names that define the charged group center
_ANIONIC_CARBONS = {"ASP": "CG", "GLU": "CD"}
_CATIONIC_NITROGENS = {"LYS": "NZ", "ARG": ["CZ", "NH1", "NH2"]}

_PDB_COORD_RE = re.compile(
    r"^(ATOM|HETATM)\s+\d+\s+(\S+)\s+(\S{3})\s+(\S)\s+(\d+)\s+"
    r"([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)"
)


def _parse_atom_coords(pdb_text: str) -> list[tuple[str, str, str, str, int, float, float, float]]:
    """Parse fixed-width PDB/PDBQT records, including blank chain IDs.

    PDBQT ligand records commonly have a blank chain column. A whitespace-only
    regex that requires a chain token can silently reject every ligand atom and
    make all interaction classes appear to be zero. Prefer fixed columns and
    retain a guarded fallback for non-standard records.
    """
    atoms: list[tuple[str, str, str, str, int, float, float, float]] = []
    for line in pdb_text.splitlines():
        record = line[:6].strip()
        if record not in ("ATOM", "HETATM"):
            continue

        parsed = None
        try:
            atom_name = line[12:16].strip()
            res_name = line[17:20].strip()
            chain = line[21:22].strip()
            res_seq = int(line[22:26].strip())
            x = float(line[30:38].strip())
            y = float(line[38:46].strip())
            z = float(line[46:54].strip())
            if atom_name and res_name and all(math.isfinite(v) for v in (x, y, z)):
                parsed = (record, atom_name, res_name, chain, res_seq, x, y, z)
        except (ValueError, IndexError):
            parsed = None

        if parsed is None:
            fields = line.split()
            try:
                # Standard tokenized record with a chain identifier.
                if len(fields) >= 9 and fields[5].lstrip("-").isdigit():
                    atom_name, res_name, chain, res_seq = fields[2], fields[3], fields[4], int(fields[5])
                    coord_start = 6
                # Tokenized record with a blank chain identifier.
                elif len(fields) >= 8 and fields[4].lstrip("-").isdigit():
                    atom_name, res_name, chain, res_seq = fields[2], fields[3], "", int(fields[4])
                    coord_start = 5
                else:
                    continue
                x, y, z = map(float, fields[coord_start:coord_start + 3])
                if all(math.isfinite(v) for v in (x, y, z)):
                    parsed = (record, atom_name, res_name, chain, res_seq, x, y, z)
            except (ValueError, IndexError):
                continue

        if parsed is not None:
            atoms.append(parsed)
    return atoms


def _distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def _angle(a: tuple[float, float, float], b: tuple[float, float, float],
           c: tuple[float, float, float]) -> float:
    """Angle at vertex b between segments b→a and b→c, in degrees."""
    ba = tuple(x - y for x, y in zip(a, b))
    bc = tuple(x - y for x, y in zip(c, b))
    dot = sum(x * y for x, y in zip(ba, bc))
    mag_ba = math.sqrt(sum(x * x for x in ba))
    mag_bc = math.sqrt(sum(x * x for x in bc))
    if mag_ba < 1e-9 or mag_bc < 1e-9:
        return 0.0
    cos_angle = max(-1.0, min(1.0, dot / (mag_ba * mag_bc)))
    return math.degrees(math.acos(cos_angle))


def _vec_sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vec_cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vec_norm(v: tuple[float, float, float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def _ring_centroid(coords: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    n = len(coords)
    if n == 0:
        return (0.0, 0.0, 0.0)
    return (
        sum(c[0] for c in coords) / n,
        sum(c[1] for c in coords) / n,
        sum(c[2] for c in coords) / n,
    )


def _ring_normal(coords: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    """Compute the normal vector of a planar ring via cross product of two edges."""
    if len(coords) < 3:
        return (0.0, 0.0, 1.0)
    v1 = _vec_sub(coords[1], coords[0])
    v2 = _vec_sub(coords[2], coords[0])
    cross = _vec_cross(v1, v2)
    n = _vec_norm(cross)
    if n < 1e-9:
        return (0.0, 0.0, 1.0)
    return (cross[0] / n, cross[1] / n, cross[2] / n)


def _build_residue_map(atoms: list[tuple]) -> dict[tuple[str, str, int], list[tuple]]:
    """Group atoms by (chain, res_name, res_seq)."""
    res_map: dict[tuple[str, str, int], list[tuple]] = {}
    for a in atoms:
        key = (a[3], a[2], a[4])  # chain, res_name, res_seq
        res_map.setdefault(key, []).append(a)
    return res_map


def _find_hydrogens(atoms: list[tuple]) -> list[tuple]:
    """Return only hydrogen atoms from parsed PDB."""
    return [a for a in atoms if a[1].startswith("H") or a[1] in ("1H", "2H", "3H")]


def _extract_vina_pose_models(pdbqt: str) -> list[dict]:
    """Return original Vina pose models and their recorded affinity remarks."""
    models = []
    current = None
    for line in pdbqt.splitlines():
        record = line[:6].strip()
        if record == "MODEL":
            if current is not None:
                models.append(current)
            parts = line.split()
            try:
                model_id = int(parts[1])
            except (ValueError, IndexError):
                model_id = len(models) + 1
            current = {"model": model_id, "records": [], "affinity_kcal_mol": None}
        elif record == "ENDMDL":
            if current is not None:
                models.append(current)
                current = None
        elif current is not None:
            if line.startswith("REMARK VINA RESULT:"):
                match = re.search(r"REMARK VINA RESULT:\s*([-+]?\d+(?:\.\d+)?)", line)
                if match:
                    current["affinity_kcal_mol"] = float(match.group(1))
            elif record in ("ATOM", "HETATM"):
                current["records"].append(line)
    if current is not None:
        models.append(current)
    if not models:
        records = [line for line in pdbqt.splitlines()
                   if line[:6].strip() in ("ATOM", "HETATM")]
        if records:
            models = [{"model": 1, "records": records, "affinity_kcal_mol": None}]
    return [model for model in models if model["records"]]


def _first_pose_pdbqt(pdbqt: str) -> str:
    """Extract model 1 from Vina output without changing atom order or coordinates."""
    in_first = False
    saw_model = False
    records = []
    for line in pdbqt.splitlines():
        record = line[:6].strip()
        if record == "MODEL":
            if saw_model:
                break
            saw_model = True
            in_first = True
            continue
        if record == "ENDMDL" and in_first:
            break
        if in_first and record in ("ATOM", "HETATM"):
            records.append(line)
    if not saw_model:
        records = [line for line in pdbqt.splitlines() if line[:6].strip() in ("ATOM", "HETATM")]
    if not records:
        raise ValueError("Vina output does not contain a recoverable first pose")
    return "\n".join(records) + "\nEND\n"


def _compute_interactions(protein_pdb: str, ligand_pdb: str, ligand_smiles: str | None = None) -> dict:
    """
    Compute protein-ligand interactions using proper geometry.

    H-bonds:     donor-H···acceptor angle > 120°, distance < 3.5Å
    Hydrophobic: ligand carbon near protein carbon in hydrophobic residue, < 4.5Å
    Pi-stacking: aromatic ring centroids, distance < 5.5Å, inter-ring angle
    Salt bridges: charged group centroids, distance < 4.0Å
    """
    if not ligand_pdb:
        raise ValueError("Docked ligand coordinates are unavailable; interaction counts are unavailable, not zero.")
    if ligand_smiles:
        from app.services.rdkit_interactions import calculate_interactions
        return calculate_interactions(protein_pdb, ligand_pdb, ligand_smiles)

    # Compatibility path for legacy callers without a source SMILES. New docking
    # jobs always supply SMILES and use the RDKit chemical-feature engine above.
    prot_atoms = _parse_atom_coords(protein_pdb)
    lig_atoms = _parse_atom_coords(ligand_pdb)
    if not prot_atoms or not lig_atoms:
        raise ValueError(
            "Interaction analysis could not parse coordinates "
            f"(protein_atoms={len(prot_atoms)}, ligand_atoms={len(lig_atoms)}); "
            "contact counts are unavailable, not zero."
        )
    prot_h = _find_hydrogens(prot_atoms)
    lig_h = _find_hydrogens(lig_atoms)
    prot_heavy = [a for a in prot_atoms if not (a[1].startswith("H") or a[1] in ("1H", "2H", "3H"))]
    lig_heavy = [a for a in lig_atoms if not (a[1].startswith("H") or a[1] in ("1H", "2H", "3H"))]
    if not prot_heavy or not lig_heavy:
        raise ValueError(
            "Interaction analysis parsed coordinates but found no usable heavy atoms "
            f"(protein_heavy_atoms={len(prot_heavy)}, ligand_heavy_atoms={len(lig_heavy)}); "
            "counts are unavailable, not zero."
        )

    hbonds: list[dict] = []
    hydrophobic: list[dict] = []
    pi_stacking: list[dict] = []
    salt_bridges: list[dict] = []

    seen_hbonds: set[tuple] = set()
    seen_hydrophobic: set[tuple] = set()
    seen_salt: set[tuple] = set()

    # --- H-bonds with angle check ---
    for la in lig_heavy:
        l_elem = la[1][0] if la[1] else ""
        if l_elem not in _POLAR_ATOMS:
            continue
        lcoord = (la[5], la[6], la[7])

        # Find nearest H on ligand for angle reference
        lig_h_near = None
        min_h_dist = 1.5
        for h in lig_h:
            hd = _distance(lcoord, (h[5], h[6], h[7]))
            if hd < min_h_dist:
                min_h_dist = hd
                lig_h_near = (h[5], h[6], h[7])

        for pa in prot_heavy:
            p_elem = pa[1][0] if pa[1] else ""
            if p_elem not in _POLAR_ATOMS:
                continue
            pcoord = (pa[5], pa[6], pa[7])
            d = _distance(lcoord, pcoord)

            if d > 3.5 or d < 1.0:
                continue

            # Find nearest H on protein donor for angle check
            prot_h_near = None
            min_ph_dist = 1.5
            for h in prot_h:
                hd = _distance(pcoord, (h[5], h[6], h[7]))
                if hd < min_ph_dist:
                    min_ph_dist = hd
                    prot_h_near = (h[5], h[6], h[7])

            # Check angle if we have hydrogen positions
            angle_ok = True
            if lig_h_near and prot_h_near:
                # H-bond angle: ligand-H···protein or protein-H···ligand
                a1 = _angle(lig_h_near, lcoord, pcoord)
                a2 = _angle(prot_h_near, pcoord, lcoord)
                angle_ok = max(a1, a2) > 120.0
            elif lig_h_near:
                a1 = _angle(lig_h_near, lcoord, pcoord)
                angle_ok = a1 > 120.0
            elif prot_h_near:
                a1 = _angle(prot_h_near, pcoord, lcoord)
                angle_ok = a1 > 120.0
            # If no H found at all, accept based on distance + element only

            if not angle_ok:
                continue

            # Count distinct atom-pair contacts, not just one contact per residue pair.
            key = (la[1], la[5], la[6], la[7], pa[3], pa[2], pa[4], pa[1])
            if key in seen_hbonds:
                continue
            seen_hbonds.add(key)

            hbonds.append({
                "type": "hbond",
                "ligand_atom": la[1],
                "ligand_coords": [la[5], la[6], la[7]],
                "protein_residue": pa[2],
                "protein_residue_seq": pa[4],
                "protein_chain": pa[3],
                "protein_atom": pa[1],
                "protein_coords": [pa[5], pa[6], pa[7]],
                "distance": round(d, 2),
                "confidence": "high" if d < 3.0 else "medium",
            })
            if len(hbonds) >= 20:
                break
        if len(hbonds) >= 20:
            break

    # --- Hydrophobic contacts ---
    for la in lig_heavy:
        if la[1][0] != "C":
            continue
        lcoord = (la[5], la[6], la[7])
        for pa in prot_heavy:
            if pa[1][0] != "C":
                continue
            pres = pa[2]
            if pres not in _HYDROPHOBIC_RES:
                continue
            pcoord = (pa[5], pa[6], pa[7])
            d = _distance(lcoord, pcoord)
            if d < 4.5:
                # Distinct ligand/protein atom contacts; residue-only keys undercounted contacts.
                key = (la[1], la[5], la[6], la[7], pa[3], pa[2], pa[4], pa[1])
                if key in seen_hydrophobic:
                    continue
                seen_hydrophobic.add(key)
                hydrophobic.append({
                    "type": "hydrophobic",
                    "ligand_atom": la[1],
                    "ligand_coords": [la[5], la[6], la[7]],
                    "protein_residue": pres,
                    "protein_residue_seq": pa[4],
                    "protein_chain": pa[3],
                    "protein_atom": pa[1],
                    "protein_coords": [pa[5], pa[6], pa[7]],
                    "distance": round(d, 2),
                })
                if len(hydrophobic) >= 20:
                    break
        if len(hydrophobic) >= 20:
            break

    # --- Pi-stacking (aromatic ring centroid geometry) ---
    prot_res_map = _build_residue_map(prot_heavy)

    for res_key, res_atoms in prot_res_map.items():
        chain, res_name, res_seq = res_key
        if res_name not in _AROMATIC_RES:
            continue

        ring_atom_names = _AROMATIC_RING_ATOMS[res_name]
        ring_atoms_by_name = {a[1]: a for a in res_atoms}
        ring_coords = []
        for rn in ring_atom_names:
            if rn in ring_atoms_by_name:
                a = ring_atoms_by_name[rn]
                ring_coords.append((a[5], a[6], a[7]))

        if len(ring_coords) < 3:
            continue

        centroid = _ring_centroid(ring_coords)
        normal = _ring_normal(ring_coords)

        # For TRP, also check the 5-membered ring
        rings_to_check = [(ring_coords, centroid, normal)]
        if res_name == "TRP":
            for ring_name in ("five", "six"):
                ring_atom_names_2 = _TRP_RING_ATOMS[ring_name]
                coords_2 = []
                for rn in ring_atom_names_2:
                    if rn in ring_atoms_by_name:
                        a = ring_atoms_by_name[rn]
                        coords_2.append((a[5], a[6], a[7]))
                if len(coords_2) >= 3:
                    rings_to_check.append((coords_2, _ring_centroid(coords_2), _ring_normal(coords_2)))

        for ring_coords_r, centroid_r, normal_r in rings_to_check:
            # Find aromatic atoms in ligand (heuristic: C/N in a flat region)
            lig_aromatic_coords = []
            for la in lig_heavy:
                if la[1][0] in ("C", "N"):
                    lig_aromatic_coords.append((la[5], la[6], la[7]))

            if len(lig_aromatic_coords) < 3:
                continue

            # Use all ligand heavy atoms as a pseudo-centroid
            lig_centroid = _ring_centroid(lig_aromatic_coords)

            dist = _distance(centroid_r, lig_centroid)
            if dist > 6.5:
                continue

            # Compute angle between ring normal and vector to ligand centroid
            v_to_lig = _vec_sub(lig_centroid, centroid_r)
            v_norm = _vec_norm(v_to_lig)
            if v_norm < 1e-9:
                continue
            cos_angle = abs(sum(x * y for x, y in zip(normal_r, v_to_lig))) / (
                _vec_norm(normal_r) * v_norm
            )
            ring_angle = math.degrees(math.acos(max(0, min(1, cos_angle))))

            # Parallel: ring normal ~parallel to centroid-centroid vector (angle < 30°)
            # T-shaped: ring normal ~perpendicular (angle 60-90°)
            stacking_type = "unknown"
            if ring_angle < 30 and dist < 5.5:
                stacking_type = "parallel"
            elif 60 < ring_angle < 90 and dist < 6.5:
                stacking_type = "perpendicular"

            if stacking_type == "unknown":
                continue

            pi_stacking.append({
                "type": "pi_stacking",
                "protein_residue": res_name,
                "protein_residue_seq": res_seq,
                "protein_chain": chain,
                "ring_centroid": [round(c, 3) for c in centroid_r],
                "ring_normal": [round(c, 3) for c in normal_r],
                "ligand_centroid": [round(c, 3) for c in lig_centroid],
                "distance": round(dist, 2),
                "angle": round(ring_angle, 1),
                "stacking_type": stacking_type,
                "confidence": "high" if dist < 4.5 else "medium",
            })
            if len(pi_stacking) >= 10:
                break
        if len(pi_stacking) >= 10:
            break

    # --- Salt bridges (charged group centroid distance) ---
    for la in lig_heavy:
        l_elem = la[1][0] if la[1] else ""
        if l_elem not in ("N", "O", "S", "C"):
            continue
        lcoord = (la[5], la[6], la[7])

        for pa in prot_heavy:
            pres = pa[2]
            if pres in _ANIONIC_RES and pa[1] in ("OD1", "OD2", "OE1", "OE2"):
                d = _distance(lcoord, pa[1:8] if False else (pa[5], pa[6], pa[7]))
                if d < 4.0 and l_elem in ("N",):
                    key = (la[1], la[5], la[6], la[7], pa[3], pa[2], pa[4], pa[1])
                    if key not in seen_salt:
                        seen_salt.add(key)
                        salt_bridges.append({
                            "type": "salt_bridge",
                            "ligand_atom": la[1],
                            "ligand_coords": [la[5], la[6], la[7]],
                            "protein_residue": pres,
                            "protein_residue_seq": pa[4],
                            "protein_chain": pa[3],
                            "protein_atom": pa[1],
                            "protein_coords": [pa[5], pa[6], pa[7]],
                            "distance": round(d, 2),
                            "charge_pair": "positive-negative",
                        })

            if pres in _CATIONIC_RES:
                cat_atoms = _CATIONIC_NITROGENS.get(pres, [])
                if isinstance(cat_atoms, str):
                    cat_atoms = [cat_atoms]
                if pa[1] in cat_atoms:
                    d = _distance(lcoord, (pa[5], pa[6], pa[7]))
                    if d < 4.0 and l_elem in ("O",):
                        key = (la[1], la[5], la[6], la[7], pa[3], pa[2], pa[4], pa[1])
                        if key not in seen_salt:
                            seen_salt.add(key)
                            salt_bridges.append({
                                "type": "salt_bridge",
                                "ligand_atom": la[1],
                                "ligand_coords": [la[5], la[6], la[7]],
                                "protein_residue": pres,
                                "protein_residue_seq": pa[4],
                                "protein_chain": pa[3],
                                "protein_atom": pa[1],
                                "protein_coords": [pa[5], pa[6], pa[7]],
                                "distance": round(d, 2),
                                "charge_pair": "negative-positive",
                            })

    return {
        "hbonds": hbonds[:20],
        "hydrophobic": hydrophobic[:20],
        "pi_stacking": pi_stacking[:10],
        "salt_bridges": salt_bridges[:10],
    }


def _summarize_pose_interactions(protein_pdb: str, output_pdbqt: str, ligand_smiles: str | None = None) -> list[dict]:
    """Per-pose interaction summary."""
    if not output_pdbqt:
        return []
    models: dict[int, list[str]] = {}
    current: int | None = None
    saw_model_records = False
    implicit_model_lines: list[str] = []
    for line in output_pdbqt.splitlines():
        record = line[:6].strip()
        if record == "MODEL":
            saw_model_records = True
            parts = line.split()
            # Ignore malformed MODEL labels without crashing the entire analysis.
            try:
                current = int(parts[1]) if len(parts) >= 2 else (max(models, default=0) + 1)
            except (ValueError, IndexError):
                current = max(models, default=0) + 1
            models[current] = []
        elif record == "ENDMDL":
            current = None
        elif record in ("ATOM", "HETATM"):
            if current is not None:
                models.setdefault(current, []).append(line)
            elif not saw_model_records:
                implicit_model_lines.append(line)

    # Some Vina builds emit a single pose without MODEL/ENDMDL delimiters.
    if not models and implicit_model_lines:
        models[1] = implicit_model_lines

    summaries = []
    for mid in sorted(models.keys()):
        ligand_records = [
            line for line in models[mid]
            if line[:6].strip() in ("ATOM", "HETATM")
        ]
        if not ligand_records:
            # A missing pose is unavailable, not a valid zero-contact result.
            continue
        lig_pdb = "\n".join(ligand_records) + "\nEND"
        inter = _compute_interactions(protein_pdb, lig_pdb, ligand_smiles)
        summaries.append({
            "model": mid,
            "hbonds": len(inter.get("hbonds", [])),
            "hydrophobic": len(inter.get("hydrophobic", [])),
            "pi_stacking": len(inter.get("pi_stacking", [])),
            "salt_bridges": len(inter.get("salt_bridges", [])),
        })
    return summaries


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

@router.post("/run", response_model=DockingJobResponse)
async def create_docking_job(request: Request, body: DockingJobCreate, user_id: str = Depends(require_user_id)):
    supabase = get_client()
    _prune_old(supabase)

    # SSRF validation on user-supplied URL
    if body.pdb_url:
        validate_url(body.pdb_url)

    import uuid, datetime
    job_id = str(uuid.uuid4())
    now = datetime.datetime.utcnow().isoformat()

    insert_row = {
        "id": job_id,
        "status": "queued",
        "ligand_smiles": body.smiles,
        "user_id": user_id,
        "payload": {
            "pdb_id": body.pdb_id,
            "pdb_url": body.pdb_url,
            "grid_center": body.grid_center or [0, 0, 0],
            "grid_size": body.grid_size,
            "exhaustiveness": body.exhaustiveness,
            "num_modes": body.num_modes,
            "seed": body.seed,
            "smiles": body.smiles,
            "ligand_smiles": body.smiles,
        },
    }
    try:
        supabase.table(_TABLE).insert(insert_row).execute()
    except Exception as e:
        if "ligand_smiles" in str(e):
            supabase.table(_TABLE).insert({
                "id": job_id, "status": "queued", "user_id": user_id,
                "payload": insert_row["payload"],
            }).execute()
        else:
            raise

    job_registry.start(
        "docking", user_id, job_id=job_id,
        query_preview=f"Docking · {body.pdb_id.upper()}" if body.pdb_id else "Docking · uploaded receptor",
        context={"pdb_id": body.pdb_id.upper() if body.pdb_id else "",
                 "exhaustiveness": body.exhaustiveness, "num_modes": body.num_modes},
    )
    return DockingJobResponse(job_id=job_id, status="queued", result=None)


@router.get("/status/{job_id}", response_model=DockingJobResponse)
async def get_docking_job(job_id: str, user_id: str = Depends(require_user_id)):
    supabase = get_client()
    result = supabase.table(_TABLE).select("*").eq("id", job_id).eq("user_id", user_id).maybe_single().execute()
    if not result or not result.data:
        raise HTTPException(status_code=404, detail="Docking job not found")
    return DockingJobResponse(**_row_to_response(result.data))


@router.post("/recalculate-interactions/{job_id}")
async def recalculate_stored_docking_interactions(job_id: str, user_id: str = Depends(require_user_id)):
    """Recalculate all stored poses without changing the original docking artifact."""
    data = _load_docking_result(job_id, user_id)
    receptor_pdb = data.get("receptor_pdb")
    smiles = data.get("smiles")
    pdbqt = data.get("result_pdbqt")
    if not receptor_pdb or not smiles or not pdbqt:
        raise HTTPException(
            status_code=422,
            detail="Stored job lacks receptor_pdb, smiles, or native result_pdbqt; exact reproduction is unavailable.",
        )
    models = _extract_vina_pose_models(pdbqt)
    if not models:
        raise HTTPException(status_code=422, detail="Stored Vina artifact contains no recoverable pose models.")
    pose_results = []
    for model in models:
        pose_pdbqt = "\n".join(model["records"]) + "\nEND\n"
        try:
            interactions = _compute_interactions(receptor_pdb, pose_pdbqt, smiles)
            pose_results.append({
                "model": model["model"],
                "affinity_kcal_mol": model["affinity_kcal_mol"],
                "status": interactions.get("status", "COMPUTED"),
                "counts": interactions.get("counts", {
                    "hbonds": len(interactions.get("hbonds", [])),
                    "hydrophobic": len(interactions.get("hydrophobic", [])),
                    "pi_stacking": len(interactions.get("pi_stacking", [])),
                    "salt_bridges": len(interactions.get("salt_bridges", [])),
                }),
                "hbonds": interactions.get("hbonds", []),
                "hydrophobic": interactions.get("hydrophobic", []),
                "pi_stacking": interactions.get("pi_stacking", []),
                "salt_bridges": interactions.get("salt_bridges", []),
                "protein_parse": interactions.get("protein_parse"),
                "hydrogen_coordinate_provenance": interactions.get("hydrogen_coordinate_provenance"),
                "limitations": interactions.get("limitations", []),
            })
        except Exception as exc:
            pose_results.append({
                "model": model["model"],
                "affinity_kcal_mol": model["affinity_kcal_mol"],
                "status": "UNAVAILABLE",
                "reason": type(exc).__name__,
                "message": str(exc)[:300],
                "limitations": ["Interaction calculation failed; missing contacts are unavailable, not zero."],
            })
    unavailable = sum(row["status"] == "UNAVAILABLE" for row in pose_results)
    degraded = sum(row["status"] == "DEGRADED" for row in pose_results)
    receptor_prep_evidence = data.get("receptor_prep_evidence") or {}
    upstream_hetero_excluded = int(receptor_prep_evidence.get("input_other_hetero_records_excluded", 0) or 0)
    upstream_waters_excluded = int(receptor_prep_evidence.get("input_water_records_excluded", 0) or 0)
    coverage_degraded = bool(upstream_hetero_excluded or upstream_waters_excluded)
    overall_status = "UNAVAILABLE" if unavailable == len(pose_results) else (
        "DEGRADED" if unavailable or degraded or coverage_degraded else "COMPUTED"
    )
    return {
        "job_id": job_id,
        "status": overall_status,
        "receptor_coverage": {
            "input_preparation_evidence": receptor_prep_evidence,
            "upstream_hetero_records_excluded": upstream_hetero_excluded,
            "upstream_water_records_excluded": upstream_waters_excluded,
            "coverage_note": "The original receptor preparation excluded HETATM groups and waters; this recalculation reproduces contacts against the stored prepared receptor, not the complete biological assembly.",
        },
        "reproduction": {
            "source": "original stored docking artifact; native Vina PDBQT coordinates",
            "original_interaction_analysis": data.get("interaction_analysis"),
            "pdb_id": data.get("pdb_id"),
            "smiles": smiles,
            "vina_version": data.get("vina_version"),
            "exhaustiveness": data.get("vina_exhaustiveness"),
            "num_modes": data.get("vina_num_modes"),
            "seed": data.get("vina_seed"),
            "box_center": data.get("box_center"),
            "box_size": data.get("box_size"),
            "selected_pocket_rank": data.get("selected_pocket_rank"),
            "cnn_rescoring": data.get("cnn_rescoring"),
            "receptor_prep_evidence": receptor_prep_evidence,
            "receptor_pdb_sha256": hashlib.sha256(receptor_pdb.encode("utf-8")).hexdigest(),
            "native_result_pdbqt_sha256": hashlib.sha256(pdbqt.encode("utf-8")).hexdigest(),
            "original_artifact_mutated": False,
        },
        "engine": "RDKit",
        "pose_count": len(pose_results),
        "pose_results": pose_results,
    }


@router.get("/result/{job_id}/pdb")
async def get_docking_pdb(job_id: str, user_id: str = Depends(require_user_id)):
    supabase = get_client()
    row = supabase.table(_TABLE).select("result_sdf,storage_url").eq("id", job_id).eq("user_id", user_id).maybe_single().execute()
    if not row or not row.data:
        raise HTTPException(status_code=404, detail="Docking result not found")

    data = None
    if row.data.get("storage_url"):
        from app.services.artifact_storage import download_json
        data = download_json(row.data["storage_url"])
    elif row.data.get("result_sdf"):
        try:
            data = json.loads(row.data["result_sdf"])
        except Exception:
            pass

    if not data:
        raise HTTPException(status_code=404, detail="Docking result not found")
    ligand_pdb = data.get("ligand_pdb", "")
    if not ligand_pdb:
        raise HTTPException(status_code=404, detail="No ligand PDB available")
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(ligand_pdb, media_type="text/plain")


def _load_docking_result(job_id: str, user_id: str) -> dict:
    supabase = get_client()
    row = supabase.table(_TABLE).select("result_sdf,storage_url").eq("id", job_id).eq("user_id", user_id).maybe_single().execute()
    if not row or not row.data:
        raise HTTPException(status_code=404, detail="Docking result not found")
    data = None
    if row.data.get("storage_url"):
        from app.services.artifact_storage import download_json
        data = download_json(row.data["storage_url"])
    elif row.data.get("result_sdf"):
        try:
            data = json.loads(row.data["result_sdf"])
        except Exception:
            pass
    if not data:
        raise HTTPException(status_code=404, detail="Docking result not found")
    return data


@router.get("/result/{job_id}/ligand.sdf")
async def get_docking_ligand_sdf(job_id: str, user_id: str = Depends(require_user_id)):
    """Download the docked poses as a validated multi-record SDF."""
    data = _load_docking_result(job_id, user_id)
    sdf = data.get("result_sdf", "")
    if "$$$$" not in sdf or not re.search(r"V\d{4}", sdf):
        pdbqt = data.get("result_pdbqt") or sdf
        if not pdbqt:
            raise HTTPException(status_code=404, detail="No docked ligand structure is stored for this job")
        try:
            from app.tools.docking import pdbqt_to_sdf
            sdf = pdbqt_to_sdf(pdbqt)
        except Exception as e:
            logger.exception("Could not create SDF export for docking job %s", job_id)
            raise HTTPException(status_code=422, detail=f"Could not convert the stored poses to SDF: {type(e).__name__}") from e
    return PlainTextResponse(
        sdf,
        media_type="chemical/x-mdl-molfile",
        headers={"Content-Disposition": f'attachment; filename="docked_{job_id[:8]}.sdf"'},
    )


@router.get("/result/{job_id}/ligand.pdbqt")
async def get_docking_ligand_pdbqt(job_id: str, user_id: str = Depends(require_user_id)):
    """Download the original AutoDock Vina multi-pose PDBQT output."""
    data = _load_docking_result(job_id, user_id)
    pdbqt = data.get("result_pdbqt", "")
    if not pdbqt:
        raise HTTPException(status_code=404, detail="No Vina PDBQT output is stored for this job")
    return PlainTextResponse(
        pdbqt,
        media_type="chemical/x-pdbqt",
        headers={"Content-Disposition": f'attachment; filename="docked_{job_id[:8]}.pdbqt"'},
    )


@router.get("/result/{job_id}/complex.pdb")
async def get_docking_complex_pdb(job_id: str, user_id: str = Depends(require_user_id)):
    """Receptor + docked ligand merged into a single PDB (techspec §2)."""
    data = _load_docking_result(job_id, user_id)
    receptor = data.get("receptor_pdb", "")
    ligand = data.get("ligand_pdb", "")
    if not receptor or not ligand:
        raise HTTPException(
            status_code=404,
            detail="Complex export needs both receptor and ligand structures (older runs may lack them — re-run the job)",
        )
    complex_text = receptor.rstrip() + "\n" + ligand.rstrip() + "\nEND\n"
    return PlainTextResponse(
        complex_text,
        media_type="chemical/x-pdb",
        headers={"Content-Disposition": f'attachment; filename="complex_{job_id[:8]}.pdb"'},
    )


@router.get("")
async def list_docking_jobs(limit: int = 50, user_id: str = Depends(require_user_id)):
    supabase = get_client()
    rows = (
        supabase.table(_TABLE)
        .select("*")
        .eq("user_id", user_id)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
        .data
    )
    return {"jobs": [_row_to_list_response(r) for r in rows]}
