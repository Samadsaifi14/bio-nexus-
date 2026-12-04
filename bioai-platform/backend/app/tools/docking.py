from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote
from typing import Optional
import httpx

# AutoDock Vina binary location
_VINA_BINARY: str | None = None
_IS_WINDOWS = os.name == "nt"
if _IS_WINDOWS:
    _VINA_URL = "https://github.com/ccsb-scripps/AutoDock-Vina/releases/download/v1.2.7/vina_1.2.7_win.exe"
else:
    _VINA_URL = "https://github.com/ccsb-scripps/AutoDock-Vina/releases/download/v1.2.7/vina_1.2.7_linux_x86_64"
_EXE_NAME = "vina.exe" if _IS_WINDOWS else "vina"
# SHA-256 of the official v1.2.7 release assets (retrieved 2026-10-12).
# Upstream does not publish asset digests for this release; these are frozen
# hashes of the HTTPS release bytes, not publisher-signed attestations.
_VINA_SHA256 = (
    "e0c4b2715e0c1a74f6e92d0f3be0328ac97542eafbc111e6b1efad897a73cce5"
    if _IS_WINDOWS else
    "f31f774f723bba7bbe6e9d1c47577020eea9a8da16424284c043d22593570644"
)


def _verify_checksum(path: Path) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", _VINA_SHA256):
        raise RuntimeError("Vina binary checksum is missing or invalid; refusing to execute.")
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if digest != _VINA_SHA256:
        raise RuntimeError(
            f"Vina binary checksum mismatch (got {digest}, expected {_VINA_SHA256})."
        )


def _ensure_vina() -> str:
    """Locate the AutoDock Vina binary."""
    global _VINA_BINARY
    if _VINA_BINARY and os.path.isfile(_VINA_BINARY):
        _verify_checksum(Path(_VINA_BINARY))
        return _VINA_BINARY

    import shutil

    for candidate in ["/usr/local/bin/vina", shutil.which("vina") or ""]:
        if candidate and os.path.isfile(candidate):
            _verify_checksum(Path(candidate))
            _VINA_BINARY = candidate
            return _VINA_BINARY

    bin_dir = Path(tempfile.gettempdir()) / "vina_bin"
    bin_dir.mkdir(exist_ok=True)
    exe_path = bin_dir / _EXE_NAME

    if not exe_path.is_file():
        print(f"[docking] Downloading AutoDock Vina from {_VINA_URL} ...")
        # Download to a private temporary file; only publish verified bytes.
        with tempfile.NamedTemporaryFile(dir=bin_dir, delete=False) as f:
            download_path = Path(f.name)
        try:
            urllib.request.urlretrieve(_VINA_URL, str(download_path))  # nosemgrep
            _verify_checksum(download_path)
            os.chmod(str(download_path), 0o755)  # nosemgrep
            os.replace(download_path, exe_path)
        finally:
            download_path.unlink(missing_ok=True)

    _verify_checksum(exe_path)

    _VINA_BINARY = str(exe_path)
    return _VINA_BINARY


_OBABEL_BINARY: str | None = None


def _ensure_obabel() -> str:
    """Locate the Open Babel (`obabel`) binary.

    Checks PATH first (Linux/Docker), then the current Python interpreter's
    directory (Windows venvs keep `obabel.exe` in ``Scripts/`` next to
    ``python.exe``, which is not on PATH when uvicorn is launched via the
    interpreter directly).
    """
    global _OBABEL_BINARY
    if _OBABEL_BINARY and os.path.isfile(_OBABEL_BINARY):
        return _OBABEL_BINARY

    import shutil
    import sys

    candidates: list[str] = []
    which = shutil.which("obabel")
    if which:
        candidates.append(which)
    exe_dir = Path(sys.executable).resolve().parent
    for name in ("obabel.exe", "obabel", "obabel.bat"):
        candidates.append(str(exe_dir / name))

    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            _OBABEL_BINARY = candidate
            return _OBABEL_BINARY

    raise RuntimeError(
        "Open Babel (`obabel`) is not installed. "
        "Install it (e.g. `pip install openbabel-wheel` on Windows, or "
        "`RUN apt-get update && apt-get install -y openbabel` in the Dockerfile)."
    )


# ---------------------------------------------------------------------------
# PDB fetching
# ---------------------------------------------------------------------------

def fetch_pdb_from_rcsb(pdb_id: str) -> str:
    """Download a PDB file from RCSB by 4-character PDB ID."""
    pdb_id = pdb_id.strip().upper()
    if re.fullmatch(r"[0-9][A-Z0-9]{3}", pdb_id) is None:
        raise ValueError(f"Invalid PDB ID: {pdb_id!r}")
    url = f"https://files.rcsb.org/download/{pdb_id}.pdb"
    failures = []
    for attempt in range(4):
        try:
            # The URL is constructed from a validated PDB identifier and fixed RCSB origin.
            response = httpx.get(url, timeout=30, follow_redirects=True,
                                 headers={"User-Agent": "BioNexus/1.0 (structure retrieval)"})
            response.raise_for_status()
            data = response.text
            if not any(line.startswith(("ATOM  ", "HETATM")) for line in data.splitlines()):
                raise ValueError("response contains no coordinate records")
            return data
        except (httpx.HTTPError, ValueError) as exc:
            failures.append(f"attempt {attempt + 1}: {type(exc).__name__}: {exc}")
            if attempt < 3:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Failed to fetch a valid PDB {pdb_id} from RCSB after 4 attempts: "
                       + "; ".join(failures))


# ---------------------------------------------------------------------------
# Grid center computation
# ---------------------------------------------------------------------------


def _pdb_atom_coord(line: str) -> Optional[tuple[str, int, float, float, float]]:
    """Parse an ATOM/HETATM record into (chain, resseq, x, y, z).

    Fixed-width PDB columns — the previous whitespace regex could never
    match a real PDB line (it assumed 1-char residue names), silently
    disabling every coordinate-based computation.
    """
    if line[:6].strip() not in ("ATOM", "HETATM"):
        return None
    try:
        atom = (
            line[21].strip() or " ",
            int(line[22:26]),
            float(line[30:38]),
            float(line[38:46]),
            float(line[46:54]),
        )
        return atom if all(math.isfinite(v) for v in atom[2:]) else None
    except (ValueError, IndexError):
        return None


def compute_grid_center(pdb_text: str) -> list[float]:
    """Compute the geometric centre of all ATOM (non-ligand) records."""
    xs, ys, zs = [], [], []
    for line in pdb_text.splitlines():
        a = _pdb_atom_coord(line)
        if a and line.startswith("ATOM"):
            xs.append(a[2]); ys.append(a[3]); zs.append(a[4])
    if not xs:
        raise ValueError("Cannot construct docking grid: receptor contains no valid finite ATOM coordinates.")
    return [sum(xs) / len(xs), sum(ys) / len(ys), sum(zs) / len(zs)]


def compute_pocket_grid(pdb_text: str, padding: float = 4.0,
                        min_size: float = 16.0, max_size: float = 32.0
                        ) -> Optional[dict]:
    """Detect fpocket candidates and build a restrained grid around pocket #1.

    Docking at the protein centroid is blind docking — for anything larger
    than a small protein the box lands in empty space and affinities are
    meaningless. fpocket ranks pockets by score; pocket 1 is its best hit.

    Pocket scores/volumes are parsed only when fpocket actually reports them.
    Coordinates, residues and grid dimensions are computed from each pocket's
    ``*_atm.pdb`` file; no missing descriptors are synthesized.
    """
    compute_grid_center(pdb_text)  # Reject invalid receptors before pocket lookup.
    from app.tools.structure_prep import FPOCKET_BIN

    if not os.path.isfile(FPOCKET_BIN):
        return None

    with tempfile.TemporaryDirectory() as tmp:
        in_path = os.path.join(tmp, "receptor.pdb")
        with open(in_path, "w") as f:
            f.write(pdb_text)
        try:
            completed = subprocess.run(
                [FPOCKET_BIN, "-f", in_path],
                capture_output=True, text=True, timeout=180,
            )
        except Exception:
            return None
        if completed.returncode != 0:
            return None

        pocket_dir = os.path.join(tmp, "receptor_out", "pockets")
        if not os.path.isdir(pocket_dir):
            return None
        info_candidates = (
            os.path.join(tmp, "receptor_out", "receptor_info.txt"),
            os.path.join(tmp, "receptor_out", "info", "infos.txt"),
            os.path.join(tmp, "receptor_out", "infos.txt"),
            os.path.join(tmp, "receptor_info.txt"),
        )
        info_path = next((path for path in info_candidates if os.path.isfile(path)), "")
        info_text = Path(info_path).read_text(errors="replace") if os.path.isfile(info_path) else ""
        descriptors = _parse_fpocket_descriptors(info_text)
        candidates = []
        for pocket_path in sorted(
            (p for p in os.listdir(pocket_dir) if re.fullmatch(r"pocket\d+_atm\.pdb", p)),
            key=lambda p: int(re.search(r"pocket(\d+)", p).group(1)),
        ):
            rank = int(re.search(r"pocket(\d+)", pocket_path).group(1))
            coords = []
            residues: set[str] = set()
            residue_ids: dict[tuple[str, str], dict] = {}
            with open(os.path.join(pocket_dir, pocket_path)) as f:
                for line in f:
                    a = _pdb_atom_coord(line)
                    if a:
                        coords.append((a[2], a[3], a[4]))
                        if line.startswith(("ATOM", "HETATM")):
                            chain, seq, resname = line[21:22].strip(), line[22:26].strip(), line[17:20].strip()
                            residues.add(f"{resname}{seq}:{chain or '_'}")
                            residue_ids[(chain, seq)] = {"chain": chain, "residue_number": int(seq) if seq.isdigit() else seq, "residue_name": resname}
            if len(coords) < 5:
                continue
            center = [sum(c[i] for c in coords) / len(coords) for i in range(3)]
            size = [round(min(max(max(c[i] for c in coords) - min(c[i] for c in coords) + 2 * padding, min_size), max_size), 3) for i in range(3)]
            candidates.append({
                "rank": rank,
                "center": [round(c, 3) for c in center],
                "size": size,
                "atom_count": len(coords),
                "residues": sorted(residues),
                "residue_ids": list(residue_ids.values()),
                **descriptors.get(rank, {}),
            })
        if not candidates:
            return None
        best = candidates[0]
        return {"center": best["center"], "size": best["size"], "selected_rank": best["rank"], "candidates": candidates}


_FPOCKET_DESCRIPTOR_RE = re.compile(r"^\s*(Pocket Score|Score|Druggability Score|Number of alpha spheres|Total SASA|Polar SASA|Apolar SASA|Surface Area|Area|Volume|Mean local hydrophobic density|Mean alpha sphere solvent accessibility|Mean alpha sphere radius|Mean alpha sphere hydrophobicity)\s*:\s*([-+\d.eE]+)", re.I)


def _parse_fpocket_descriptors(info_text: str) -> dict[int, dict]:
    """Parse numeric descriptors from fpocket's receptor_info.txt when present."""
    result: dict[int, dict] = {}
    rank: int | None = None
    for line in info_text.splitlines():
        pocket = re.match(r"\s*Pocket\s+(\d+)\s*:?", line, re.I)
        if pocket:
            rank = int(pocket.group(1))
            result.setdefault(rank, {})
            continue
        match = _FPOCKET_DESCRIPTOR_RE.match(line)
        if rank is not None and match:
            key = re.sub(r"[^a-z0-9]+", "_", match.group(1).lower()).strip("_")
            if key == "pocket_score":
                key = "score"
            elif key in {"area", "surface_area"}:
                key = "area"
            try:
                value = float(match.group(2))
                result[rank][key] = int(value) if key == "number_of_alpha_spheres" and value.is_integer() else value
            except ValueError:
                continue
    return result


# ---------------------------------------------------------------------------
# Ligand prep (SMILES -> PDBQT via NCI CACTUS + Open Babel)
# ---------------------------------------------------------------------------

def _rdkit_smiles_to_sdf(smiles: str) -> bytes:
    """Build a deterministic, hydrogenated 3D SDF locally from an isomeric SMILES.

    ETKDG embeds a chemically valid conformer while preserving the stereochemistry
    encoded in the input SMILES. MMFF94s is used when parameters are available;
    a valid embedded conformer is retained if minimisation does not converge.
    """
    from rdkit import Chem
    from rdkit.Chem import AllChem

    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise ValueError("The ligand SMILES is invalid or cannot be parsed by RDKit.")

    molecule = Chem.AddHs(molecule)
    params = AllChem.ETKDGv3()
    params.randomSeed = 0xF00D
    params.useRandomCoords = False
    embed_status = AllChem.EmbedMolecule(molecule, params)
    if embed_status != 0 or molecule.GetNumConformers() == 0:
        raise RuntimeError("RDKit ETKDG could not generate a 3D conformer for this ligand.")

    # Optimisation is best-effort: some valid molecules lack MMFF parameters.
    try:
        if AllChem.MMFFHasAllMoleculeParams(molecule):
            AllChem.MMFFOptimizeMolecule(molecule, mmffVariant="MMFF94s", maxIters=500)
        elif AllChem.UFFHasAllMoleculeParams(molecule):
            AllChem.UFFOptimizeMolecule(molecule, maxIters=500)
    except Exception:
        # Keep the successfully embedded coordinates; Open Babel still validates
        # and converts the resulting SDF before it can reach AutoDock Vina.
        pass

    block = Chem.MolToMolBlock(molecule, confId=0)
    if not block or "V2000" not in block and "V3000" not in block:
        raise RuntimeError("RDKit did not produce a valid molfile block.")
    return (block.rstrip() + "\n$$$$\n").encode("utf-8")


def smiles_to_pdbqt(smiles: str) -> str:
    """Convert SMILES to PDBQT, preferring CACTUS and falling back to local RDKit.

    CACTUS is an optional remote conformer source, not a required dependency.
    A 404, timeout, malformed response, or failed remote conversion falls back
    to a deterministic RDKit ETKDG conformer followed by Open Babel conversion.
    """
    from rdkit import Chem

    if not isinstance(smiles, str) or not smiles.strip():
        raise ValueError("A non-empty ligand SMILES string is required.")
    if Chem.MolFromSmiles(smiles) is None:
        raise ValueError("The ligand SMILES is invalid or cannot be parsed by RDKit.")

    failures: list[str] = []
    url = (
        "https://cactus.nci.nih.gov/chemical/structure/"
        f"{quote(smiles, safe='')}/file?format=sdf&get3d=true"
    )

    # Try the remote conformer source first. A 404 is a non-retryable
    # identifier-resolution failure, so proceed directly to the local fallback.
    for attempt in range(3):
        if attempt:
            time.sleep(2 * attempt)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BioNexus/1.0"})
            with urllib.request.urlopen(req, timeout=20) as response:  # nosemgrep
                sdf_bytes = response.read()
            head = sdf_bytes[:4096].lstrip().lower()
            if not (b"v2000" in head or b"v3000" in head or b"$$$$" in sdf_bytes):
                raise RuntimeError(
                    f"CACTUS returned non-SDF content ({len(sdf_bytes)} bytes)"
                )
            with tempfile.NamedTemporaryFile(suffix=".sdf", delete=False, mode="wb") as f:
                f.write(sdf_bytes)
                sdf_path = f.name
            try:
                return _sdf_to_pdbqt(sdf_path)
            finally:
                os.unlink(sdf_path)
        except urllib.error.HTTPError as exc:
            failures.append(f"CACTUS HTTP {exc.code}")
            if exc.code == 404:
                break
        except Exception as exc:
            failures.append(f"CACTUS {type(exc).__name__}: {str(exc)[:200]}")

    # Local conformer generation makes docking independent of CACTUS uptime
    # and of whether the resolver recognises a complex stereochemical SMILES.
    sdf_path = None
    try:
        sdf_bytes = _rdkit_smiles_to_sdf(smiles)
        with tempfile.NamedTemporaryFile(suffix=".sdf", delete=False, mode="wb") as f:
            f.write(sdf_bytes)
            sdf_path = f.name
        return _sdf_to_pdbqt(sdf_path)
    except Exception as exc:
        failures.append(f"RDKit fallback {type(exc).__name__}: {str(exc)[:300]}")
        raise RuntimeError(
            f"Could not prepare ligand from SMILES. "
            f"CACTUS attempts: {'; '.join(failures[:-1]) or 'unavailable'}. "
            f"Local RDKit fallback failed: {failures[-1]}"
        ) from exc
    finally:
        if sdf_path and os.path.isfile(sdf_path):
            os.unlink(sdf_path)


def _sdf_to_pdbqt(sdf_path: str) -> str:
    """Convert SDF to PDBQT using Open Babel.

    MMFF94s minimisation before conversion: CACTUS 3D geometries are rough,
    and docking from an unminimised conformer degrades pose quality.
    Some Open Babel builds (e.g. openbabel-wheel on Windows) ship without
    force-field parameter files, so if minimisation yields nothing we fall
    back to plain conversion rather than failing the job.
    """
    pdbqt_path = sdf_path.rsplit(".", 1)[0] + ".pdbqt"

    def _convert(extra: list[str]) -> str:
        try:
            result = subprocess.run(
                [_ensure_obabel(), sdf_path, "-O", pdbqt_path] + extra,
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                raise RuntimeError(f"Open Babel ligand conversion failed: {result.stderr[:1000]}")
            if not os.path.isfile(pdbqt_path):
                raise RuntimeError("Open Babel did not produce a PDBQT output file")
            with open(pdbqt_path, "r") as f:
                content = f.read()
            if not content.strip():
                raise RuntimeError("PDBQT conversion produced empty output")
            return content
        except FileNotFoundError:
            raise RuntimeError(_ensure_obabel())

    try:
        try:
            return _convert(["--minimize", "--partialcharge", "gasteiger", "-p", "7.4"])
        except RuntimeError:
            return _convert(["--partialcharge", "gasteiger", "-p", "7.4"])
    finally:
        if os.path.isfile(pdbqt_path):
            os.unlink(pdbqt_path)


# ---------------------------------------------------------------------------
# Receptor prep (PDB -> PDBQT rigid receptor)
# ---------------------------------------------------------------------------

def pdb_to_pdbqt_receptor(pdb_text: str) -> str:
    """Convert a plain PDB receptor to PDBQT (rigid, for Vina).

    Uses Open Babel to write a rigid receptor and requests Gasteiger charges.
    This conversion does not validate physiological protonation or tautomer
    states; the input atom records determine what evidence can be retained.
    """
    in_path = None
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdb", delete=False, mode="w") as f:
            f.write(pdb_text)
            in_path = f.name
        out_path = in_path.rsplit(".", 1)[0] + ".pdbqt"

        result = subprocess.run(
            [
                _ensure_obabel(),
                in_path,
                "-O", out_path,
                "-xr",
                "--partialcharge", "gasteiger",
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Open Babel receptor conversion failed: {result.stderr[:1000]}")
        if not os.path.isfile(out_path):
            raise RuntimeError("Open Babel did not produce a receptor PDBQT output file")
        with open(out_path, "r") as f:
            content = f.read()
        if not content.strip():
            raise RuntimeError("Receptor PDBQT conversion produced empty output")

        # Flatten to a single rigid model. Open Babel wraps each chain of a
        # multi-chain/NMR structure in MODEL/ENDMDL blocks, and Vina rejects
        # multi-model rigid receptors ("Unexpected multi-MODEL tag found in
        # rigid receptor"). Dropping the block markers keeps every atom as one
        # receptor. TORSDOF/ROOT/BRANCH markers are dropped too so the output
        # is always a plain rigid receptor.
        flattened = "\n".join(
            l for l in content.splitlines()
            if not l.startswith(("MODEL", "ENDMDL", "ROOT", "ENDROOT",
                                 "BRANCH", "ENDBRANCH", "TORSDOF"))
        )
        return flattened
    except FileNotFoundError:
        raise RuntimeError(_ensure_obabel())
    finally:
        if in_path and os.path.isfile(in_path):
            os.unlink(in_path)
        if out_path and os.path.isfile(out_path):
            os.unlink(out_path)


# ---------------------------------------------------------------------------
# Vina execution + multi-pose parsing
# ---------------------------------------------------------------------------

_VINA_MODE_RE = re.compile(r"^\s*(\d+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s*$")
_GRID_CENTER_RE = re.compile(r"Grid center:\s*X\s+(-?[\d.]+)\s+Y\s+(-?[\d.]+)\s+Z\s+(-?[\d.]+)")
_GRID_SIZE_RE = re.compile(r"Grid size\s*:\s*X\s+(-?[\d.]+)\s+Y\s+(-?[\d.]+)\s+Z\s+(-?[\d.]+)")


def parse_vina_log(vina_log: str) -> dict:
    """Parse AutoDock Vina 1.2.x stdout into structured metadata + mode table.

    Handles the literal Vina 1.2.7 header layout:

        AutoDock Vina v1.2.7
        Grid center: X 2 Y 2 Z 2
        Grid size  : X 20 Y 20 Z 20
        Exhaustiveness: 8
        Performing docking (random seed: 1431381492) ...
        mode |   affinity | dist from best mode
             | (kcal/mol) | rmsd l.b.| rmsd u.b.
        -----+------------+----------+----------
           1            0          0          0
           2            0      6.008      8.028
    """
    version = ""
    grid_center: list[float] = []
    grid_size: list[float] = []
    exhaustiveness: int | None = None
    random_seed: int | None = None
    modes: list[dict] = []

    in_table = False
    for line in vina_log.splitlines():
        if not version:
            m = re.match(r"AutoDock Vina v([0-9.]+)", line)
            if m:
                version = m.group(1)

        m = _GRID_CENTER_RE.match(line)
        if m:
            grid_center = [float(m.group(1)), float(m.group(2)), float(m.group(3))]
            continue
        m = _GRID_SIZE_RE.match(line)
        if m:
            grid_size = [float(m.group(1)), float(m.group(2)), float(m.group(3))]
            continue
        m = re.match(r"Exhaustiveness:\s+(\d+)", line)
        if m:
            exhaustiveness = int(m.group(1))
            continue
        m = re.search(r"random seed:\s+(-?\d+)", line)
        if m:
            random_seed = int(m.group(1))
            continue

        if re.match(r"^\s*-{5,}", line):
            in_table = True
            continue
        if in_table:
            m = _VINA_MODE_RE.match(line)
            if m:
                modes.append({
                    "model": int(m.group(1)),
                    "affinity": float(m.group(2)),
                    "rmsd_lb": float(m.group(3)),
                    "rmsd_ub": float(m.group(4)),
                })
            else:
                in_table = False

    return {
        "vina_version": version,
        "grid_center": grid_center,
        "grid_size": grid_size,
        "exhaustiveness": exhaustiveness,
        "random_seed": random_seed,
        "modes": modes,
    }


def _validate_grid_vector(value, name: str, positive: bool = False) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} must contain exactly three finite numbers.")
    try:
        vector = [float(v) for v in value]
    except (TypeError, ValueError):
        raise ValueError(f"{name} must contain exactly three finite numbers.") from None
    if not all(math.isfinite(v) and (not positive or v > 0) for v in vector):
        raise ValueError(f"{name} must contain finite {'positive ' if positive else ''}numbers.")
    return vector


def run_vina(
    protein_pdbqt: str | bytes,
    ligand_pdbqt: str,
    grid_center: list[float] | None = None,
    grid_size: list[float] | None = None,
    exhaustiveness: int = 8,
    num_modes: int = 9,
    seed: int = 42,
    timeout_seconds: float = 300,
) -> dict:
    """Run AutoDock Vina and return parsed multi-pose results.

    A fixed seed (default 42) makes runs reproducible — with Vina's random
    default seed, identical inputs give different scores every run.
    """
    grid_center = _validate_grid_vector(grid_center, "grid_center")
    grid_size = _validate_grid_vector(grid_size, "grid_size", positive=True)
    if not math.isfinite(timeout_seconds) or not 1 <= timeout_seconds <= 1800:
        raise ValueError("timeout_seconds must be finite and between 1 and 1800")
    vina_bin = _ensure_vina()

    with tempfile.TemporaryDirectory() as tmp:
        prot_path = os.path.join(tmp, "protein.pdbqt")
        if isinstance(protein_pdbqt, bytes):
            with open(prot_path, "wb") as f:
                f.write(protein_pdbqt)
        else:
            with open(prot_path, "w") as f:
                f.write(protein_pdbqt)

        lig_path = os.path.join(tmp, "ligand.pdbqt")
        with open(lig_path, "w") as f:
            f.write(ligand_pdbqt)

        out_path = os.path.join(tmp, "output.pdbqt")

        cmd = [
            vina_bin,
            "--receptor", prot_path,
            "--ligand", lig_path,
            "--center_x", str(grid_center[0]),
            "--center_y", str(grid_center[1]),
            "--center_z", str(grid_center[2]),
            "--size_x", str(grid_size[0]),
            "--size_y", str(grid_size[1]),
            "--size_z", str(grid_size[2]),
            "--exhaustiveness", str(exhaustiveness),
            "--num_modes", str(num_modes),
            "--seed", str(seed),
            "--out", out_path,
        ]

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds)

        if result.returncode != 0:
            raise RuntimeError(f"Vina failed: {result.stderr[:2000]}")

        with open(out_path, "r") as f:
            output_pdbqt = f.read()

        vina_log = result.stdout
        parsed = parse_vina_log(vina_log)
        poses = _parse_vina_poses(output_pdbqt, vina_log)
        try:
            output_sdf = pdbqt_to_sdf(output_pdbqt, poses)
            sdf_export_error = None
        except Exception as exc:
            # A failed secondary export must not discard a successful docking
            # run. Keep the original PDBQT and let the export endpoint retry.
            output_sdf = ""
            sdf_export_error = type(exc).__name__
        ligand_pdb = _extract_ligand_pdb(output_pdbqt)

        best_affinity = None
        if poses:
            best_affinity = poses[0]["affinity"]

        return {
            "poses": poses,
            "num_poses": len(poses),
            "affinity": best_affinity,
            "vina_log": vina_log,
            "vina_version": parsed.get("vina_version", ""),
            "vina_meta": parsed,
            "ligand_pdb": ligand_pdb,
            "result_pdbqt": output_pdbqt,
            "result_sdf": output_sdf,
            "sdf_export_error": sdf_export_error,
        }


def pdbqt_to_sdf(pdbqt_text: str, pose_metadata: list[dict] | None = None) -> str:
    """Convert every Vina PDBQT pose to a real, ordered multi-record SDF."""
    if not pdbqt_text.strip():
        raise ValueError("Cannot convert empty Vina output to SDF")
    obabel = _ensure_obabel()
    models: list[list[str]] = []
    current: list[str] | None = None
    for line in pdbqt_text.splitlines():
        if line.startswith("MODEL"):
            current = []
        elif line.startswith("ENDMDL"):
            if current is not None:
                models.append(current)
            current = None
        elif current is not None:
            current.append(line)
    if current is not None:
        models.append(current)
    if not models:
        models = [pdbqt_text.splitlines()]

    sdf_blocks: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for index, model in enumerate(models, start=1):
            src = os.path.join(tmp, f"pose_{index}.pdbqt")
            dst = os.path.join(tmp, f"pose_{index}.sdf")
            Path(src).write_text("\n".join(model) + "\n")
            result = subprocess.run(
                [obabel, src, "-O", dst], capture_output=True, text=True, timeout=120,
            )
            if result.returncode != 0 or not os.path.isfile(dst):
                raise RuntimeError(f"Open Babel failed converting pose {index} to SDF: {(result.stderr or result.stdout)[:1000]}")
            block = Path(dst).read_text(errors="replace").strip()
            if block.count("$$$$") != 1 or not re.search(r"V\d{4}", block):
                raise RuntimeError(f"Open Babel did not produce exactly one valid SDF record for pose {index}")
            metadata = pose_metadata[index - 1] if pose_metadata and index <= len(pose_metadata) else {}
            fields = {
                "VINA_MODE": metadata.get("model", index),
                "VINA_SCORE_KCAL_PER_MOL": metadata.get("affinity"),
                "RMSD_LOWER_BOUND_FROM_BEST_MODE_ANGSTROM": metadata.get("rmsd_lb"),
                "RMSD_UPPER_BOUND_FROM_BEST_MODE_ANGSTROM": metadata.get("rmsd_ub"),
            }
            if any(value is not None for key, value in fields.items() if key != "VINA_MODE"):
                body = block.rsplit("$$$$", 1)[0].rstrip()
                for key, value in fields.items():
                    if value is not None:
                        body += f"\n>  <{key}>\n{value}\n"
                block = body + "\n$$$$"
            sdf_blocks.append(block)
    return "\n".join(sdf_blocks) + "\n"


def _parse_vina_poses(output_pdbqt: str, vina_log: str) -> list[dict]:
    """Parse Vina output PDBQT into a list of per-pose dicts.

    Affinity + RMSD (l.b./u.b.) come from the scored mode table in the log;
    atom counts come from the multi-model output PDBQT.
    """
    parsed = parse_vina_log(vina_log)
    mode_table = {m["model"]: m for m in parsed["modes"]}

    models: dict[int, list[str]] = {}
    current_model: int | None = None
    for line in output_pdbqt.splitlines():
        if line.startswith("MODEL"):
            parts = line.split()
            if len(parts) >= 2:
                current_model = int(parts[1])
                models[current_model] = []
        elif line.startswith("ENDMDL"):
            current_model = None
        elif current_model is not None:
            models.setdefault(current_model, []).append(line)

    poses = []
    for model_id in sorted(models.keys()):
        atom_lines = [l for l in models[model_id] if l.startswith("HETATM") or l.startswith("ATOM")]
        atom_count = len(atom_lines)
        def _is_hydrogen_record(line: str) -> bool:
            # PDBQT atom types are stored in columns 78-79 (e.g. HD for a
            # polar hydrogen). Atom names alone are not a reliable element
            # source, so prefer the atom-type field and use the name only as
            # a fallback for shortened/non-standard records.
            atom_type = line[77:79].strip().upper() if len(line) >= 78 else ""
            if atom_type:
                return atom_type in {"H", "HD"}
            fields = line.split()
            atom_name = line[12:16].strip() if len(line) >= 16 else (fields[2] if len(fields) > 2 else "")
            return atom_name.upper().startswith("H")

        hydrogen_count = sum(1 for line in atom_lines if _is_hydrogen_record(line))
        entry = mode_table.get(model_id, {})
        poses.append({
            "model": model_id,
            "atoms": atom_count,
            "hydrogens": hydrogen_count,
            "affinity": entry.get("affinity"),
            "rmsd_lb": entry.get("rmsd_lb"),
            "rmsd_ub": entry.get("rmsd_ub"),
        })

    return poses


def _extract_ligand_pdb(output_pdbqt: str) -> str:
    """Extract HETATM lines from the best (first) model as PDB for 3D viewer."""
    in_model = False
    lines: list[str] = []
    for line in output_pdbqt.splitlines():
        if line.startswith("MODEL") and not in_model:
            in_model = True
            continue
        if line.startswith("ENDMDL"):
            break
        if in_model and (line.startswith("HETATM") or line.startswith("ATOM")):
            pdb_line = _pdbqt_line_to_pdb(line)
            lines.append(pdb_line)

    if not lines:
        return ""
    lines.append("END")
    return "\n".join(lines)


def _pdbqt_line_to_pdb(pdbqt_line: str) -> str:
    """Convert a PDBQT ATOM/HETATM line to a standard PDB ATOM/HETATM line."""
    fields = pdbqt_line.split()
    if len(fields) < 7:
        return pdbqt_line
    record = fields[0]
    atom_num = fields[1]
    atom_name = fields[2]
    res_name = fields[3]
    chain = fields[4] if len(fields[4]) == 1 and fields[4].isalpha() else "A"
    res_seq = fields[5]
    x = float(fields[6])
    y = float(fields[7])
    z = float(fields[8]) if len(fields) > 8 else 0.0

    return (
        f"{record:<6}{atom_num:>5s}  {atom_name:<4s}{res_name:<3s} "
        f"{chain}{res_seq:>4s}    "
        f"{x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00           "
    )

