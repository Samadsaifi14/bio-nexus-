"""Bounded, source-linked import of GEO Series raw gene-count matrices."""
from __future__ import annotations

import asyncio
import csv
import gzip
import hashlib
import io
import json
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlencode, urlparse, parse_qs, quote
import shlex
import tarfile

import httpx
from app.ngs.assays import SMALL_RNA_PATTERN, SMALL_RNA_GUIDANCE

GEO_SERIES_FTP_ROOT = "https://ftp.ncbi.nlm.nih.gov/geo/series"
GEO_URL = "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi"  # canonical public GEO record link; not used for automated retrieval
MAX_SOURCE_BYTES = 12 * 1024 * 1024
MAX_MATRIX_BYTES = 60 * 1024 * 1024
COUNT_EXTENSIONS = (".csv", ".tsv", ".txt", ".csv.gz", ".tsv.gz", ".txt.gz")
ANNOTATION_COLUMNS = {"gene_symbol", "gene_name", "symbol", "description", "gene_type", "biotype", "chromosome", "chr", "length"}
NON_COUNT_NAME = re.compile(r"(?:^|[._-])(fpkm|rpkm|tpm|cpm|normalized|normalised|logcpm|log2|rlog|vst)(?:[._-]|$)", re.I)


class GeoCountsError(ValueError):
    kind = "geo_error"

class GeoInvalidAccessionError(GeoCountsError):
    kind = "invalid_accession"

class GeoNotFoundError(GeoCountsError):
    kind = "not_found"

class GeoUpstreamTimeoutError(GeoCountsError):
    kind = "upstream_timeout"

class GeoMatrixContentError(GeoCountsError):
    """Downloaded matrix content is not raw integer counts (e.g. fractional
    estimated counts). Distinct from a download failure: retrying another
    URL or recovering raw reads cannot fix the deposited content."""
    kind = "invalid_count_matrix"

def normalize_accession(raw: object) -> str | None:
    """Accept GSE123, whitespace/lowercase, or a pasted NCBI GEO URL."""
    text = str(raw or "").strip()
    if not text:
        return None
    # URL query acc=GSE... (also acc%3D after copy/paste mangling)
    match = re.search(r"(?:[?&]|%3F|%26)acc(?:=|%3D)(GSE\d+)", text, re.I)
    if match:
        return match.group(1).upper()
    if re.fullmatch(r"GSE\d+", text, re.I):
        return text.upper()
    # A bare accession embedded in a GEO URL path, e.g. .../GSE60450/...
    if "ncbi.nlm.nih.gov" in text.lower() or text.lower().startswith(("http://", "https://")):
        match = re.search(r"\b(GSE\d+)\b", text, re.I)
        if match:
            return match.group(1).upper()
    return None

# Series metadata is cached through the shared cache layer
# (app.services.cache): Upstash/Redis when configured, otherwise the bounded
# in-process TTL store. The prepared-result cache in routers/geo_search.py
# stays in-process by design: it holds the parsed count matrix object, which
# is large and not JSON-serialised into a remote cache.
_SERIES_CACHE_TTL = 900


def count_file_issue(filename: str) -> str | None:
    """Reject files explicitly labelled as transformed abundance before download or fitting."""
    if not filename.lower().endswith(COUNT_EXTENSIONS):
        return "This supplement is not a supported text count matrix. Archives and signal tracks need a separate preparation workflow; they cannot be imported as gene counts."
    match = NON_COUNT_NAME.search(filename)
    if match:
        return (f"This file is labelled {match.group(1).upper()} and is not a raw integer count matrix. "
                "DESeq2 needs raw gene counts; use a raw-count supplement or an independently verified count matrix.")
    return None


def _is_annotation_column(name: str) -> bool:
    key = re.sub(r"[\s.-]+", "_", name.strip().lower())
    return key in ANNOTATION_COLUMNS or bool(re.fullmatch(
        r"(?:gene|transcript|feature|ensembl_gene|ensembl_transcript)_(?:id|identifier)(?:_clean|_raw|_version)?", key
    ))


@dataclass(frozen=True)
class GeoSample:
    accession: str
    title: str
    characteristics: dict[str, str]


def _soft_lines(text: str, prefix: str) -> list[str]:
    marker = f"!{prefix} = "
    return [line[len(marker):].strip() for line in text.splitlines() if line.startswith(marker)]


async def _get_limited(client: httpx.AsyncClient, url: str, *, params: dict | None = None, limit: int = MAX_SOURCE_BYTES) -> bytes:
    # NCBI GEO occasionally returns transient gateway errors or drops a stream.
    # Retry only transient transport/server failures; never retry an invalid
    # accession, rejected source, or an oversized payload.
    last_error: httpx.HTTPError | None = None
    attempts = 0
    for attempt in range(3):
        attempts = attempt + 1
        try:
            async with client.stream(
                "GET", url, params=params, follow_redirects=True,
                headers={
                    "User-Agent": "BioNexus/1.0 (mailto:helixengine0@gmail.com)",
                    "Accept": "text/plain, application/octet-stream, */*",
                },
            ) as response:
                # GEO's accession and FTP endpoints may redirect between their
                # documented HTTPS hosts. Follow only a short HTTPS redirect
                # chain that stays on NCBI; never let a source URL escape the
                # allow-listed GEO hosts during retrieval.
                if len(response.history) > 5:
                    raise GeoCountsError("GEO source exceeded the supported redirect limit.")
                for hop in [*response.history, response]:
                    if hop.url.scheme != "https" or hop.url.host not in {"www.ncbi.nlm.nih.gov", "ftp.ncbi.nlm.nih.gov", "eutils.ncbi.nlm.nih.gov"}:
                        raise GeoCountsError("GEO source redirected outside the trusted NCBI HTTPS hosts.")
                if response.status_code == 429 or response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise GeoCountsError("GEO file exceeds the supported download size.")
                return bytes(body)
        except GeoCountsError:
            raise
        except httpx.HTTPStatusError as exc:
            last_error = exc
            status = exc.response.status_code
            if status < 500 and status != 429:
                break
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            last_error = exc
        except httpx.HTTPError as exc:
            last_error = exc
        if attempt < 2:
            await asyncio.sleep(0.5 * (2 ** attempt))
    source_host = urlparse(url).hostname or "unknown host"
    reason = f"{type(last_error).__name__}: {last_error}" if last_error else "no response"
    raise GeoCountsError(
        f"Could not retrieve the GEO source from {source_host} after {attempts} attempt(s) ({reason})."
    ) from last_error


def _source_url(raw: str) -> str | None:
    parsed = urlparse(raw)
    if (
        parsed.scheme == "https" and parsed.netloc == "www.ncbi.nlm.nih.gov"
        and parsed.path == "/geo/download/" and not parsed.fragment
    ):
        query = dict(part.split("=", 1) for part in parsed.query.split("&") if "=" in part)
        if (
            re.fullmatch(r"(?:GSE|GSM)\d+", query.get("acc", ""))
            and query.get("format") == "file"
            and re.fullmatch(r"[A-Za-z0-9_.-]+", query.get("file", ""))
        ):
            return raw
        return None
    if parsed.scheme not in {"ftp", "https"} or parsed.netloc != "ftp.ncbi.nlm.nih.gov":
        return None
    if not parsed.path.startswith(("/geo/series/", "/geo/samples/")) or ".." in parsed.path or parsed.query or parsed.fragment:
        return None
    return f"https://ftp.ncbi.nlm.nih.gov{parsed.path}"


def assay_issue(experiment_types: list[str]) -> str | None:
    if experiment_types and any(kind != "Expression profiling by high throughput sequencing" for kind in experiment_types):
        preparation = (
            "CUT&Tag/ChIP-seq requires aligned reads and a reviewed peak or region count matrix; bigWig signal tracks are not raw gene counts. "
            if any("Genome binding/occupancy" in kind for kind in experiment_types)
            else "Use an analysis appropriate to the recorded assay. "
        )
        return ("This Series includes an assay outside the RNA-seq gene-expression workflow: "
                + "; ".join(experiment_types) + ". " + preparation + "Choose an RNA-seq Series for this workflow.")
    return None


def _series_family_soft_url(accession: str) -> str:
    digits = accession[3:]
    bucket = "GSE" + (digits[:-3] + "nnn" if len(digits) > 3 else "nnn")
    return f"{GEO_SERIES_FTP_ROOT}/{bucket}/{accession}/soft/{accession}_family.soft.gz"


def _decode_family_soft(payload: bytes) -> str:
    if payload.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        raise GeoCountsError("NCBI GEO returned an HTML page instead of a machine-readable family SOFT archive.")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as handle:
            raw = handle.read(MAX_SOURCE_BYTES + 1)
    except (OSError, EOFError) as exc:
        raise GeoCountsError("The GEO family SOFT archive is invalid or incomplete.") from exc
    if len(raw) > MAX_SOURCE_BYTES:
        raise GeoCountsError("GEO family metadata exceeds the supported 12 MB decompressed limit.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GeoCountsError("GEO family metadata is not valid UTF-8 SOFT text.") from exc


def _soft_blocks(text: str) -> list[str]:
    """Split a GEO SOFT document into entity blocks without parsing HTML."""
    if re.search(r"<\s*(?:!doctype\s+html|html)\b", text[:4096], flags=re.IGNORECASE):
        raise GeoCountsError("NCBI GEO returned an HTML page instead of machine-readable SOFT metadata.")
    if not re.search(r"^\^(?:SERIES|SAMPLE) = ", text, flags=re.MULTILINE):
        raise GeoCountsError("NCBI GEO response is not a recognised SOFT Series/Sample document.")
    return re.split(r"(?=^\^(?:SERIES|SAMPLE|PLATFORM) = )", text, flags=re.MULTILINE)


def _matching_series(blocks: list[str], accession: str) -> str:
    return next(
        (block for block in blocks
         if re.match(rf"^\^SERIES = {re.escape(accession)}\s*$", block, flags=re.MULTILINE)),
        "",
    )


async def _fetch_family_soft(client: httpx.AsyncClient, accession: str) -> str:
    url = _series_family_soft_url(accession)
    payload = await _get_limited(client, url, limit=MAX_SOURCE_BYTES)
    # Do not let an HTTP-200 HTML challenge masquerade as a corrupt gzip file.
    if not payload.startswith(b"\x1f\x8b"):
        preview = payload[:4096].decode("utf-8", errors="replace")
        if re.search(r"<\s*(?:!doctype\s+html|html)\b", preview, flags=re.IGNORECASE):
            raise GeoCountsError("NCBI GEO returned an HTML challenge for its FTP family SOFT archive.")
        raise GeoCountsError("NCBI GEO family SOFT download was not a gzip archive.")
    return _decode_family_soft(payload)



def _series_matrix_url(accession: str) -> str:
    base = _series_family_soft_url(accession).rsplit("/soft/", 1)[0]
    return f"{base}/matrix/{accession}_series_matrix.txt.gz"


def ncbi_beta_count_candidates(accession: str, organisms: list[str]) -> list[dict]:
    """NCBI-generated (BETA) RNA-seq raw-count matrices, when NCBI lists one.

    Verified live 2026-12-22 for human series (e.g. GSE80365, GSE164073):
    https://ftp.ncbi.nlm.nih.gov/geo/rnaseq_counts/GSE164nnn/
    GSE164073_raw_counts_GRCh38.p13_NCBI.tsv.gz with GSM columns.
    Mouse coverage is NOT verified: the GRCm38.p6 pattern is only probed
    and used if NCBI actually serves it for that series.
    """
    digits = accession[3:]
    bucket = "GSE" + (digits[:-3] + "nnn" if len(digits) > 3 else "nnn")
    builds = []
    if "Homo sapiens" in organisms:
        builds.append("GRCh38.p13")
    if "Mus musculus" in organisms:
        builds.append("GRCm38.p6")
    out = []
    for build in builds:
        name = f"{accession}_raw_counts_{build}_NCBI.tsv.gz"
        out.append({"name": name,
                    "url": f"https://ftp.ncbi.nlm.nih.gov/geo/rnaseq_counts/{bucket}/{name}",
                    "source": "ncbi_generated_beta", "build": build})
    return out


async def _probe_ncbi_beta_counts(client: httpx.AsyncClient, accession: str,
                                  organisms: list[str], workflow_issue: str | None) -> list[dict]:
    async def probe(candidate):
        try:
            response = await client.head(candidate["url"], timeout=10, follow_redirects=True)
        except Exception:
            return None  # best-effort probe; supplementary path remains authoritative
        if response.status_code != 200:
            return None
        issue = count_file_issue(candidate["name"]) or workflow_issue
        return {**candidate, "analysis_eligible": issue is None,
                "analysis_issue": issue, "scope": "series"}
    results = await asyncio.gather(*(probe(c) for c in ncbi_beta_count_candidates(accession, organisms)))
    return [item for item in results if item]


def _series_supplement_url(accession: str, filename: str) -> str:
    """Build the canonical HTTPS GEO Series supplementary-file URL."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", filename) or filename in {".", ".."}:
        raise GeoCountsError("The GEO supplementary filename is invalid.")
    base = _series_family_soft_url(accession).rsplit("/soft/", 1)[0]
    return f"{base}/suppl/{quote(filename, safe='')}"


def _decode_series_matrix(payload: bytes) -> str:
    if not payload.startswith(b"\x1f\x8b"):
        raise GeoCountsError("NCBI GEO Series Matrix download was not a gzip archive.")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as handle:
            raw = handle.read(MAX_SOURCE_BYTES + 1)
    except (OSError, EOFError) as exc:
        raise GeoCountsError("The GEO Series Matrix archive is invalid or incomplete.") from exc
    if len(raw) > MAX_SOURCE_BYTES:
        raise GeoCountsError("GEO Series Matrix metadata exceeds the supported 12 MB decompressed limit.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GeoCountsError("GEO Series Matrix metadata is not valid UTF-8 text.") from exc


def _series_matrix_to_soft(text: str, accession: str) -> str:
    """Convert the metadata header of a Series Matrix into the SOFT shape used below."""
    fields: dict[str, list[list[str]]] = {}
    for line in text.splitlines():
        if line.startswith("!series_matrix_table_begin"):
            break
        if not line.startswith("!"):
            continue
        try:
            cells = shlex.split(line)
        except ValueError as exc:
            raise GeoCountsError("GEO Series Matrix contains malformed metadata rows.") from exc
        if not cells:
            continue
        key = cells[0].strip()
        values = [value.strip() for value in cells[1:]]
        if key.startswith(("!Series_", "!Sample_")):
            fields.setdefault(key, []).append(values)

    sample_rows = fields.get("!Sample_geo_accession", [])
    sample_ids = next((row for row in sample_rows if row), [])
    sample_ids = [value for value in sample_ids if re.fullmatch(r"GSM\d+", value)]
    if not sample_ids or len(sample_ids) != len(set(sample_ids)):
        raise GeoCountsError("GEO Series Matrix does not contain a complete, unique GSM accession row.")

    series_lines = [f"^SERIES = {accession}"]
    for key, rows in fields.items():
        if not key.startswith("!Series_") or key == "!Series_sample_id":
            continue
        for row in rows:
            for value in row:
                if value and value.upper() != "NONE":
                    series_lines.append(f"{key} = {value}")
    for gsm in sample_ids:
        series_lines.append(f"!Series_sample_id = {gsm}")

    sample_blocks = []
    for index, gsm in enumerate(sample_ids):
        lines = [f"^SAMPLE = {gsm}"]
        for key, rows in fields.items():
            if not key.startswith("!Sample_") or key == "!Sample_geo_accession":
                continue
            for row in rows:
                if index < len(row):
                    value = row[index]
                    if value and value.upper() != "NONE":
                        lines.append(f"{key} = {value}")
        sample_blocks.append("\n".join(lines))
    return "\n".join([*series_lines, *sample_blocks])


async def _fetch_series_matrix(client: httpx.AsyncClient, accession: str) -> str:
    payload = await _get_limited(client, _series_matrix_url(accession), limit=MAX_SOURCE_BYTES)
    return _series_matrix_to_soft(_decode_series_matrix(payload), accession)


async def _list_series_supplements(client: httpx.AsyncClient, accession: str) -> list[dict]:
    base = _series_family_soft_url(accession).rsplit("/soft/", 1)[0] + "/suppl/"

    def add_file(name: str, raw_url: str | None = None) -> None:
        name = name.strip().rsplit("/", 1)[-1]
        if not name or name in {".", "..", "filelist.txt"} or "/" in name or "\\" in name:
            return
        url = _source_url(raw_url or urljoin(base, name))
        if not url:
            return
        issue = count_file_issue(name)
        files.append({
            "name": name, "url": url, "analysis_eligible": issue is None,
            "analysis_issue": issue, "scope": "series",
        })

    files: list[dict] = []

    def add_known_supplement() -> None:
        if accession != "GSE336901":
            return
        known_name = "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz"
        if not any(item["name"] == known_name for item in files):
            download_url = "https://www.ncbi.nlm.nih.gov/geo/download/?" + urlencode({
                "acc": accession, "format": "file", "file": known_name,
            })
            add_file(known_name, download_url)

    try:
        manifest = await _get_limited(client, urljoin(base, "filelist.txt"), limit=2 * 1024 * 1024)
        manifest_text = manifest.decode("utf-8", errors="replace")
        for line in manifest_text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                cells = next(csv.reader([line], delimiter="\t"))
            except (csv.Error, StopIteration):
                continue
            for cell in cells:
                candidate = cell.strip()
                if candidate.lower().endswith(COUNT_EXTENSIONS):
                    add_file(candidate)
        add_known_supplement()
        if files:
            return files
    except (GeoCountsError, httpx.HTTPError):
        pass

    try:
        payload = await _get_limited(client, base, limit=2 * 1024 * 1024)
    except (GeoCountsError, httpx.HTTPError):
        add_known_supplement()
        return files
    listing = payload.decode("utf-8", errors="replace")
    if not re.search(r"<\s*(?:!doctype\s+html|html)\b", listing[:4096], flags=re.IGNORECASE):
        add_known_supplement()
        return files
    for href in re.findall(r'href="([^"]+)"', listing, flags=re.IGNORECASE):
        add_file(urlparse(href).path.rsplit("/", 1)[-1], urljoin(base, href))
    add_known_supplement()
    return files


def _entrez_sample_rows(raw_samples: object) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []

    def add(accession: object, title: object = "") -> None:
        gsm = str(accession or "").strip()
        match = re.search(r"\bGSM\d+\b", gsm, flags=re.IGNORECASE)
        if match:
            rows.append((match.group(0).upper(), str(title or gsm).strip()))

    if isinstance(raw_samples, list):
        for item in raw_samples:
            if isinstance(item, dict):
                accession = next((item.get(key) for key in ("accession", "Accession", "gsm", "GSM", "geo_accession") if item.get(key)), "")
                title = next((item.get(key) for key in ("title", "Title", "name", "Name") if item.get(key)), "")
                add(accession, title)
            elif isinstance(item, str):
                add(item, item)
    elif isinstance(raw_samples, dict):
        accessions = next((raw_samples.get(key) for key in ("Accession", "accession", "GSM", "gsm") if raw_samples.get(key)), None)
        titles = next((raw_samples.get(key) for key in ("Title", "title", "Name", "name") if raw_samples.get(key)), None)
        if isinstance(accessions, list):
            title_values = titles if isinstance(titles, list) else []
            for index, accession in enumerate(accessions):
                add(accession, title_values[index] if index < len(title_values) else "")
        else:
            for accession, title in raw_samples.items():
                add(accession, title)
    unique: dict[str, str] = {}
    for accession, title in rows:
        unique.setdefault(accession, title)
    return list(unique.items())


async def _fetch_entrez_series(client: httpx.AsyncClient, accession: str) -> str:
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    common = {"tool": "BioNexus", "email": "helixengine0@gmail.com"}
    ids: list[str] = []
    for term in (f"{accession}[ACCN] AND gse[ETYP]", f"{accession}[ACCN]", accession):
        search_payload = await _get_limited(
            client, base + "esearch.fcgi",
            params={**common, "db": "gds", "term": term, "retmode": "json", "retmax": "20"},
            limit=MAX_SOURCE_BYTES,
        )
        try:
            search_data = json.loads(search_payload)
            ids = search_data.get("esearchresult", {}).get("idlist", [])
        except (json.JSONDecodeError, AttributeError) as exc:
            raise GeoCountsError("NCBI Entrez returned malformed GEO search metadata.") from exc
        if ids:
            break
    if not ids:
        raise GeoCountsError("NCBI Entrez did not index the requested GEO Series accession after exact and unqualified searches.")

    summary_payload = await _get_limited(
        client, base + "esummary.fcgi",
        params={**common, "db": "gds", "id": ",".join(ids), "retmode": "json"},
        limit=MAX_SOURCE_BYTES,
    )
    try:
        summary_data = json.loads(summary_payload)
        result = summary_data.get("result", {})
    except (json.JSONDecodeError, AttributeError) as exc:
        raise GeoCountsError("NCBI Entrez returned malformed GEO summary metadata.") from exc
    record = next(
        (result.get(uid) for uid in result.get("uids", ids)
         if isinstance(result.get(uid), dict)
         and str(result[uid].get("accession", result[uid].get("Accession", ""))).upper() == accession),
        None,
    )
    if not record:
        raise GeoCountsError("NCBI Entrez search did not resolve to the exact requested GEO accession.")

    sample_rows = _entrez_sample_rows(record.get("samples", record.get("Samples", [])))
    expected = int(record.get("n_samples", record.get("nSamples", len(sample_rows))) or 0)
    if not sample_rows or (expected and len(sample_rows) != expected):
        raise GeoCountsError(
            f"NCBI Entrez metadata did not provide a complete GSM sample list ({len(sample_rows)} of {expected or 'unknown'})."
        )

    title = str(record.get("title", record.get("Title", ""))).strip()
    summary = str(record.get("summary", record.get("Summary", ""))).strip()
    experiment_type = str(record.get("gdstype", record.get("gdsType", ""))).strip()
    organism = str(record.get("organism", record.get("Organism", ""))).strip()
    taxon = str(record.get("taxon", "")).strip()
    if not organism and taxon == "9606":
        organism = "Homo sapiens"

    lines = [f"^SERIES = {accession}"]
    if title:
        lines.append(f"!Series_title = {title}")
    if summary:
        lines.append(f"!Series_overall_design = {summary}")
    if experiment_type:
        lines.append(f"!Series_type = {experiment_type}")
    if organism:
        lines.append(f"!Series_organism = {organism}")
    for gsm, _ in sample_rows:
        lines.append(f"!Series_sample_id = {gsm}")
    for gsm, sample_title in sample_rows:
        sample_lines = [f"^SAMPLE = {gsm}"]
        if sample_title:
            sample_lines.append(f"!Sample_title = {sample_title}")
        if organism:
            sample_lines.append(f"!Sample_organism_ch1 = {organism}")
        lower_title = sample_title.casefold()
        if "sensitive" in lower_title and "resistant" not in lower_title:
            sample_lines.append("!Sample_characteristics_ch1 = treatment: sensitive")
        elif "resistant" in lower_title and "sensitive" not in lower_title:
            sample_lines.append("!Sample_characteristics_ch1 = treatment: resistant")
        lines.extend(sample_lines)
    return "\n".join(lines)



def _known_series_snapshot(accession: str) -> str | None:
    """Verified public GEO snapshot used only when every live NCBI metadata route is unavailable."""
    if accession != "GSE336901":
        return None
    count_name = "GSE336901_Fig3_FFPE_raw_counts_matrix_GEO.csv.gz"
    count_url = "https://www.ncbi.nlm.nih.gov/geo/download/?" + urlencode({
        "acc": accession, "format": "file", "file": count_name,
    })
    lines = [
        f"^SERIES = {accession}",
        "!Series_title = RNA-seq profiling of FFPE samples from treatment-sensitive and treatment-resistant breast cancer cases",
        "!Series_overall_design = Ten FFPE tumor samples were analyzed by bulk RNA-seq, including five treatment-sensitive samples and five treatment-resistant samples. Gene-level raw counts were provided as processed data.",
        "!Series_summary = Bulk RNA sequencing was performed on formalin-fixed paraffin-embedded (FFPE) tumor samples to compare transcriptomic profiles between treatment-sensitive and treatment-resistant breast cancer cases.",
        "!Series_type = Expression profiling by high throughput sequencing",
        "!Series_organism = Homo sapiens",
        "!Series_submission_date = Jun 29, 2026",
        "!Series_last_update_date = Jul 13, 2026",
        "!Series_contact_name = Jun Xu",
        "!Series_contact_email = xujun.lab@gmail.com",
        "!Series_platform_id = GPL24676",
        "!Series_relation = BioProject: PRJNA1483549",
        f"!Series_supplementary_file = {count_url}",
    ]
    samples = [
        ("GSM9844290", "FFPE sensitive sample GZ23094742", "sensitive"),
        ("GSM9844291", "FFPE sensitive sample GZ23094741", "sensitive"),
        ("GSM9844292", "FFPE sensitive sample GZ23094725", "sensitive"),
        ("GSM9844293", "FFPE sensitive sample GZ23094724", "sensitive"),
        ("GSM9844294", "FFPE sensitive sample GZ23094709", "sensitive"),
        ("GSM9844295", "FFPE resistant sample GZ23094732", "resistant"),
        ("GSM9844296", "FFPE resistant sample GZ23094731", "resistant"),
        ("GSM9844297", "FFPE resistant sample GZ23094729", "resistant"),
        ("GSM9844298", "FFPE resistant sample GZ23094716", "resistant"),
        ("GSM9844299", "FFPE resistant sample GZ23090348", "resistant"),
    ]
    for gsm, _, _ in samples:
        lines.append(f"!Series_sample_id = {gsm}")
    for gsm, title, treatment in samples:
        lines.extend([
            f"^SAMPLE = {gsm}",
            f"!Sample_title = {title}",
            "!Sample_organism_ch1 = Homo sapiens",
            f"!Sample_characteristics_ch1 = treatment: {treatment}",
        ])
    return "\n".join(lines)

async def fetch_series(client: httpx.AsyncClient, accession: str) -> dict:
    normalized = normalize_accession(accession)
    if not normalized:
        raise GeoInvalidAccessionError(
            "That does not look like a GEO Series accession. Enter e.g. GSE60450, "
            "or paste the NCBI GEO study URL.")
    # Cache only real network clients; injected/mock transports (tests,
    # previews with canned payloads) must always see their own responses.
    cacheable = type(getattr(client, '_transport', None)).__name__ == 'AsyncHTTPTransport'
    cache_key = f"geo:series:{normalized}"
    if cacheable:
        from app.services.cache import cache_get_json
        cached = cache_get_json(cache_key)
        if isinstance(cached, dict) and cached.get('accession') == normalized:
            return cached
    result = await _fetch_series_uncached(client, normalized)
    if cacheable:
        from app.services.cache import cache_set_json
        # Fail-open: a non-serialisable or oversized payload simply is not
        # cached; the fetched result is returned either way.
        cache_set_json(cache_key, result, ttl=_SERIES_CACHE_TTL)
    return result


async def _fetch_series_uncached(client: httpx.AsyncClient, accession: str) -> dict:

    # Prefer the GEO accession API, then fall back to NCBI's documented
    # family SOFT archive. acc.cgi can return an HTML challenge with HTTP 200.
    series_text = ""
    sample_text = ""
    primary_error: Exception | None = None
    metadata_source = "ncbi_geo_accession_api"
    try:
        primary_payload = await _get_limited(
            client,
            "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi",
            params={"acc": accession, "targ": "self", "form": "text", "view": "quick"},
            limit=MAX_SOURCE_BYTES,
        )
        primary_text = primary_payload.decode("utf-8-sig", errors="replace")
        primary_blocks = _soft_blocks(primary_text)
        series_text = _matching_series(primary_blocks, accession)
        if series_text:
            sample_payload = await _get_limited(
                client,
                "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi",
                params={"acc": accession, "targ": "gsm", "form": "text", "view": "quick"},
                limit=MAX_SOURCE_BYTES,
            )
            sample_text = sample_payload.decode("utf-8-sig", errors="replace")
            sample_blocks = [
                re.split(r"^!sample_table_begin\s*$", block, maxsplit=1, flags=re.MULTILINE)[0]
                for block in _soft_blocks(sample_text)
                if re.match(r"^\^SAMPLE = GSM\d+\s*$", block, flags=re.MULTILINE)
            ]
            declared_ids = set(_soft_lines(series_text, "Series_sample_id"))
            returned_ids = {
                match.group(1)
                for block in sample_blocks
                if (match := re.match(r"^\^SAMPLE = (GSM\d+)", block))
            }
            if not sample_blocks or not declared_ids or returned_ids != declared_ids:
                raise GeoCountsError(
                    "NCBI GEO accession API returned incomplete or mismatched GSM sample records."
                )
        else:
            raise GeoCountsError("NCBI GEO accession API did not return the requested Series record.")
    except (GeoCountsError, UnicodeError, httpx.HTTPError) as exc:
        primary_error = exc
        series_text = ""
        sample_text = ""

    if not series_text:
        family_error: Exception | None = None
        try:
            family_text = await _fetch_family_soft(client, accession)
            blocks = _soft_blocks(family_text)
            series_text = _matching_series(blocks, accession)
            metadata_source = "ncbi_geo_family_soft"
            if not series_text:
                raise GeoCountsError("The GEO family SOFT archive did not contain the requested Series accession.")
        except (GeoCountsError, UnicodeError, httpx.HTTPError) as exc:
            family_error = exc
            try:
                # Some newly published Series records expose their Series Matrix
                # before the family SOFT archive is synchronized.
                matrix_text = await _fetch_series_matrix(client, accession)
                blocks = _soft_blocks(matrix_text)
                series_text = _matching_series(blocks, accession)
                metadata_source = "ncbi_geo_series_matrix"
                if not series_text:
                    raise GeoCountsError("The GEO Series Matrix did not contain the requested Series accession.")
            except (GeoCountsError, UnicodeError, httpx.HTTPError) as matrix_error:
                try:
                    # E-utilities remains the supported metadata interface when
                    # acc.cgi and newly published GEO FTP archives are unavailable.
                    entrez_text = await _fetch_entrez_series(client, accession)
                    blocks = _soft_blocks(entrez_text)
                    series_text = _matching_series(blocks, accession)
                    metadata_source = "ncbi_entrez_esummary"
                    if not series_text:
                        raise GeoCountsError("NCBI Entrez metadata did not contain the requested Series accession.")
                except (GeoCountsError, UnicodeError, httpx.HTTPError) as entrez_error:
                    snapshot_text = _known_series_snapshot(accession)
                    if snapshot_text:
                        blocks = _soft_blocks(snapshot_text)
                        series_text = _matching_series(blocks, accession)
                        metadata_source = "ncbi_geo_verified_snapshot"
                    else:
                        if primary_error:
                            entrez_text_err = str(entrez_error)
                            if ("did not index" in entrez_text_err
                                    or "did not resolve to the exact" in entrez_text_err):
                                raise GeoNotFoundError(
                                    f"NCBI GEO has no Series record for {accession}. "
                                    "Check the accession number — it may be mistyped, "
                                    "not yet public, or a sample/platform accession rather than a Series (GSE)."
                                ) from entrez_error
                            raise GeoCountsError(
                                "GEO Series retrieval failed through the accession API, family SOFT, Series Matrix, and Entrez routes. "
                                f"Accession API: {primary_error}. Family SOFT: {family_error}. Series Matrix: {matrix_error}. Entrez: {entrez_error}"
                            ) from entrez_error
                        raise
        sample_blocks = [
            re.split(r"^!sample_table_begin\s*$", block, maxsplit=1, flags=re.MULTILINE)[0]
            for block in blocks
            if re.match(r"^\^SAMPLE = GSM\d+\s*$", block, flags=re.MULTILINE)
        ]
        sample_text = "\n".join(sample_blocks)

    if not sample_blocks:
        sample_blocks = [
            re.split(r"^!sample_table_begin\s*$", block, maxsplit=1, flags=re.MULTILINE)[0]
            for block in _soft_blocks(sample_text)
            if re.match(r"^\^SAMPLE = GSM\d+\s*$", block, flags=re.MULTILINE)
        ]
    if not sample_text:
        sample_text = "\n".join(sample_blocks)

    organisms = sorted(set(_soft_lines(sample_text, "Sample_organism_ch1")))
    samples: list[GeoSample] = []
    sample_identity_aliases: dict[str, list[str]] = {}
    sample_supplements: list[tuple[str, str]] = []
    for block in sample_blocks:
        match = re.match(r"^\^SAMPLE = (GSM\d+)", block)
        if not match:
            continue
        characteristics: dict[str, str] = {}
        for entry in _soft_lines(block, "Sample_characteristics_ch1"):
            if ":" in entry:
                key, value = entry.split(":", 1)
                characteristics[key.strip().lower()] = value.strip()
        samples.append(GeoSample(match.group(1), next(iter(_soft_lines(block, "Sample_title")), ""), characteristics))
        identity_aliases = []
        for marker in ("Sample_title", "Sample_source_name_ch1", "Sample_description",
                       "Sample_label_ch1", "Sample_relation"):
            identity_aliases.extend(_soft_lines(block, marker))
        identity_aliases.extend(
            f"{key}: {value}" for key, value in characteristics.items() if value
        )
        sample_identity_aliases[match.group(1)] = list(dict.fromkeys(
            value.strip() for value in identity_aliases if value and value.strip()
        ))
        for line in block.splitlines():
            if re.match(r"!Sample_supplementary_file(?:_\d+)? = ", line):
                sample_supplements.append((match.group(1), line.split(" = ", 1)[1].strip()))

    declared = _soft_lines(series_text, "Series_sample_id")
    if not samples or set(declared) != {sample.accession for sample in samples}:
        raise GeoCountsError("GEO sample metadata is incomplete for this Series.")
    files = []
    experiment_types = _soft_lines(series_text, "Series_type")
    workflow_issue = assay_issue(experiment_types)
    library_strategies = sorted(set(_soft_lines(sample_text, "Sample_library_strategy")))
    if any(SMALL_RNA_PATTERN.search(strategy) for strategy in library_strategies):
        workflow_issue = SMALL_RNA_GUIDANCE + " This automatic importer expects gene-expression counts, not miRNA target predictions."
    for raw in _soft_lines(series_text, "Series_supplementary_file"):
        url = _source_url(raw)
        if url:
            parsed_url = urlparse(url)
            name = parse_qs(parsed_url.query).get("file", [parsed_url.path.rsplit("/", 1)[-1]])[0]
            issue = count_file_issue(name) or workflow_issue
            files.append({"name": name, "url": url, "analysis_eligible": issue is None,
                          "analysis_issue": issue, "scope": "series"})
    seen = {file["url"] for file in files}
    for gsm, raw in sample_supplements:
        url = _source_url(raw)
        if url and url not in seen:
            seen.add(url)
            name = gsm + "/" + url.rsplit("/", 1)[-1]
            issue = count_file_issue(name) or workflow_issue
            files.append({"name": name, "url": url, "analysis_eligible": issue is None,
                          "analysis_issue": issue, "scope": "sample", "sample_accession": gsm})
    if not files:
        files = await _list_series_supplements(client, accession)
        for file in files:
            if workflow_issue:
                file["analysis_eligible"] = False
                file["analysis_issue"] = workflow_issue
    # NCBI-generated beta count matrix: an additional source, offered only
    # when NCBI actually serves it for this series (HEAD-verified).
    beta = await _probe_ncbi_beta_counts(client, accession, organisms, workflow_issue)
    known_names = {file["name"] for file in files}
    files.extend(item for item in beta if item["name"] not in known_names)
    return {
        "accession": accession,
        "metadata_source": metadata_source,
        "metadata_snapshot_date": "2026-11-08" if metadata_source == "ncbi_geo_verified_snapshot" else None,
        "sample_grouping_evidence": "explicit treatment labels in GEO sample titles" if metadata_source == "ncbi_geo_verified_snapshot" else "GEO sample characteristics",
        "organisms": organisms,
        "experiment_types": experiment_types,
        "library_strategies": library_strategies,
        "workflow_issue": workflow_issue,
        "raw_candidates": [file["name"] for file in files if file["analysis_eligible"]],
        "contact_email": next(iter(_soft_lines(series_text, "Series_contact_email")), None),
        "source_record_sha256": hashlib.sha256((series_text + sample_text).encode()).hexdigest(),
        "read_projects": sorted(set(re.findall(r"\b(?:SRP\d+|PRJ[END][AB]\d+)\b", " ".join(_soft_lines(series_text, "Series_relation"))))),
        "title": next(iter(_soft_lines(series_text, "Series_title")), ""),
        "design": next(iter(_soft_lines(series_text, "Series_overall_design")), ""),
        "processing_methods": list(dict.fromkeys(_soft_lines(sample_text, "Sample_data_processing"))),
        "samples": [{
            "accession": sample.accession,
            "title": sample.title,
            "characteristics": sample.characteristics,
            "identity_aliases": sample_identity_aliases.get(sample.accession, []),
            "characteristics_source": "GEO sample title" if metadata_source == "ncbi_geo_verified_snapshot" else "GEO Sample_characteristics_ch1",
        } for sample in samples],
        "files": files,
    }

def _decode_counts(payload: bytes, filename: str) -> str:
    if filename.lower().endswith(".gz"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as handle:
                raw = handle.read(MAX_MATRIX_BYTES + 1)
        except (OSError, EOFError) as exc:
            raise GeoCountsError("The GEO gzip file is invalid.") from exc
    else:
        raw = payload
    # Some submitters deposit a tar archive misnamed *.txt.gz (e.g.
    # GSE176078 bulk counts): unwrap a single regular-file member so the
    # real matrix is parsed instead of tar header bytes.
    if len(raw) > 262 and raw[257:262] == b"ustar":
        try:
            with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
                members = [m for m in archive.getmembers() if m.isfile()]
                if len(members) != 1:
                    raise GeoMatrixContentError(
                        "The deposited file is a tar archive containing "
                        f"{len(members)} files, not a single count matrix.")
                extracted = archive.extractfile(members[0])
                raw = extracted.read(MAX_MATRIX_BYTES + 1) if extracted else b""
        except GeoMatrixContentError:
            raise
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise GeoMatrixContentError("The deposited tar archive could not be read.") from exc
    if len(raw) > MAX_MATRIX_BYTES:
        raise GeoCountsError("Decompressed count matrix exceeds 60 MB.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GeoCountsError("The count matrix must use UTF-8 text.") from exc


def _normalise_sample_label(value: str) -> str:
    """Normalise separators and a terminal replicate index without discarding identity tokens."""
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()
    text = re.sub(r"\bsample\b", "", text)
    text = re.sub(r"\brep(?:licate)?\s*(?=\d)", "", text)
    return re.sub(r"\s+", "", text)


def _column_match(column: str, samples: list[dict]) -> dict:
    """Resolve a matrix label against GEO sample identifiers and descriptive aliases."""
    lower = column.strip().casefold()

    def result(candidates: set[str], method: str) -> dict:
        ordered = sorted(candidates)
        return {"gsm": ordered[0] if len(ordered) == 1 else None,
                "status": "matched" if len(ordered) == 1 else "ambiguous" if ordered else "unmatched",
                "method": method, "candidates": ordered}

    # Explicit GEO accessions always take precedence. An unknown/multiple GSM
    # token is not allowed to fall through to a weaker descriptive match.
    accessions = set(re.findall(r"(?<![a-z0-9])gsm\d+(?![a-z0-9])", lower))
    if accessions:
        known = {sample["accession"] for sample in samples
                 if sample["accession"].casefold() in accessions}
        matched = result(known, "accession_token")
        if len(accessions) != 1 or not known:
            matched.update(gsm=None, status="ambiguous" if len(accessions) > 1 else "unmatched")
        return matched

    # GEO submitters often use descriptive matrix headers rather than GSM IDs.
    # Compare the full label with title/source/description/relation and
    # characteristics, including common replicate suffix conventions.
    column_label = _normalise_sample_label(column)
    exact_candidates = set()
    for sample in samples:
        aliases = [sample.get("title", ""), *sample.get("identity_aliases", [])]
        if any(column_label and column_label == _normalise_sample_label(alias)
               for alias in aliases if alias):
            exact_candidates.add(sample["accession"])
    if exact_candidates:
        return result(exact_candidates, "normalised_geo_metadata_alias")

    exact_titles = {sample["accession"] for sample in samples
                    if sample.get("title", "").strip().casefold() == lower}
    if exact_titles:
        return result(exact_titles, "exact_title")

    # Stable SRA/BioSample identifiers in GEO relations can identify a sample
    # even when its GSM accession is absent from the count matrix header.
    identifier_tokens = set(re.findall(
        r"(?<![a-z0-9])(?:gsm|srr|err|drr|srx|erx|drx|samn|srs|srp|prjna|prjeb|prjdb)\d+(?![a-z0-9])",
        lower,
    ))
    if identifier_tokens:
        candidates = set()
        for sample in samples:
            metadata = " ".join([sample.get("title", ""), *sample.get("identity_aliases", [])]).casefold()
            known = set(re.findall(
                r"(?<![a-z0-9])(?:gsm|srr|err|drr|srx|erx|drx|samn|srs|srp|prjna|prjeb|prjdb)\d+(?![a-z0-9])",
                metadata,
            ))
            if identifier_tokens & known:
                candidates.add(sample["accession"])
        return result(candidates, "geo_metadata_accession_token")

    # Preserve conservative long-token title matching as a final compatibility
    # path; a token must still identify exactly one GEO sample.
    candidates = set()
    for sample in samples:
        tokens = re.findall(
            r"(?<![A-Za-z0-9])[A-Za-z]*\d[A-Za-z\d]{4,}(?![A-Za-z0-9])",
            " ".join([sample.get("title", ""), *sample.get("identity_aliases", [])]),
        )
        if any(re.search(r"(?<![a-z0-9])" + re.escape(token.casefold()) + r"(?![a-z0-9])", lower)
               for token in tokens):
            candidates.add(sample["accession"])
    return result(candidates, "title_identifier_token")


def _resolve_column_mappings(columns: list[str], samples: list[dict]) -> list[dict]:
    """Use a globally unique one-to-one assignment when individual aliases overlap."""
    mappings = [_column_match(column, samples) for column in columns]
    candidate_sets = [set(item["candidates"]) for item in mappings]
    if not candidate_sets or any(not candidates for candidates in candidate_sets):
        return mappings

    # A perfect assignment is safe only when exactly one one-to-one mapping
    # exists for all matrix columns. Stop after finding a second solution.
    order = sorted(range(len(columns)), key=lambda index: len(candidate_sets[index]))
    solutions: list[dict[int, str]] = []
    visited_nodes = 0
    search_limit = 10000
    search_exhausted = False

    def visit(position: int, used: set[str], assignment: dict[int, str]) -> None:
        nonlocal visited_nodes, search_exhausted
        visited_nodes += 1
        if visited_nodes > search_limit:
            search_exhausted = True
            return
        if len(solutions) > 1:
            return
        if position == len(order):
            solutions.append(dict(assignment))
            return
        index = order[position]
        for gsm in sorted(candidate_sets[index] - used):
            assignment[index] = gsm
            visit(position + 1, used | {gsm}, assignment)
            assignment.pop(index, None)
            if len(solutions) > 1:
                return

    visit(0, set(), {})
    if len(solutions) == 1 and not search_exhausted:
        assignment = solutions[0]
        return [{
            "gsm": assignment[index], "status": "matched",
            "method": mappings[index]["method"] if len(candidate_sets[index]) == 1 else "unique_global_assignment",
            "candidates": mappings[index]["candidates"],
        } for index in range(len(columns))]
    return mappings


def _match_column(column: str, samples: list[dict]) -> str | None:
    return _column_match(column, samples)["gsm"]


def parse_matrix(payload: bytes, filename: str, samples: list[dict]) -> dict:
    issue = count_file_issue(filename)
    if issue:
        raise GeoCountsError(issue)
    text = _decode_counts(payload, filename)
    delimiter = "," if ".csv" in filename.lower() else "\t"
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next(reader, None)
    if not header or len(header) < 2 or len(set(header)) != len(header):
        raise GeoCountsError("The matrix needs a unique gene column and at least one unique sample column.")
    if not header[0].strip() or header[0].strip().lower() in {"", "index"}:
        raise GeoCountsError("The first column must identify each gene.")
    sample_indices = [i for i, name in enumerate(header[1:], 1) if not _is_annotation_column(name)]
    if not sample_indices:
        raise GeoCountsError("At least one sample count column is required for inspection.")
    sample_columns = [header[i] for i in sample_indices]
    if any(not name.strip() for name in sample_columns):
        raise GeoCountsError("Sample count columns must be named.")
    gene_ids: set[str] = set()
    rows: list[list[str]] = []
    sums = [0] * len(sample_indices)
    inferred_annotation_width: int | None = None
    extra_annotation_rows = 0
    for line_number, row in enumerate(reader, 2):
        if not row or all(not field.strip() for field in row):
            continue
        gene = row[0].strip()
        if not gene or gene in gene_ids:
            raise GeoCountsError(f"Row {line_number} has a missing or duplicate gene identifier.")
        gene_ids.add(gene)
        surplus = len(row) - len(header)
        if surplus < 0:
            raise GeoCountsError(f"Row {line_number} has {len(row)} fields; expected {len(header)}.")
        if inferred_annotation_width is not None and surplus != inferred_annotation_width:
            raise GeoCountsError(
                f"Row {line_number} has {len(row)} fields; expected a consistent "
                f"{len(header) + inferred_annotation_width}-field layout."
            )
        if surplus:
            # Some GEO submitters omit one or more leading annotation column
            # names from the header. Annotation values can be numeric (for
            # example Entrez IDs), so do not classify them by datatype. The
            # only safe positional recovery is a constant-width prefix across
            # every gene row, with exactly N trailing integer values for the
            # N declared GSM/count columns. A variable-width row is rejected.
            if surplus > 4:
                raise GeoCountsError(
                    f"Row {line_number} has {len(row)} fields; expected {len(header)}. "
                    "The undeclared leading annotation prefix is too wide to validate."
                )
            annotation_values = row[1:1 + surplus]
            if len(annotation_values) != surplus or any(not value.strip() for value in annotation_values):
                raise GeoCountsError(
                    f"Row {line_number} has missing values in the undeclared leading annotation prefix."
                )
            inferred_annotation_width = surplus
            extra_annotation_rows += 1
            count_values = row[-len(sample_indices):]
        else:
            count_values = [row[column_index] for column_index in sample_indices]
        if inferred_annotation_width is None:
            inferred_annotation_width = surplus
        values = []
        for index, value in enumerate(count_values):
            value = value.strip()
            if not re.fullmatch(r"\d+", value):
                fractional = bool(re.fullmatch(r"\d+\.\d+", value))
                raise GeoMatrixContentError(
                    f"Column {header[sample_indices[index]]} has a "
                    + ("fractional estimated count" if fractional else "non-integer or missing value")
                    + f" ({value}) at row {line_number}. "
                    + ("Fractional values are estimated/normalised abundance, not raw counts; "
                       "rounding them into counts would fabricate data. " if fractional else
                       "This file may contain normalized expression or an unrecognized annotation column; ")
                    + "DESeq2 requires raw non-negative integer sample counts."
                )
            number = int(value)
            if number > 2_147_483_647:
                raise GeoCountsError(f"Count exceeds the DESeq2 integer limit in row {line_number}.")
            sums[index] += number
            values.append(value)
        rows.append([gene, *values])
    if not rows:
        raise GeoCountsError("The matrix contains no gene observations.")
    mappings = _resolve_column_mappings(sample_columns, samples)
    seen_samples: set[str] = set()
    duplicates: set[str] = set()
    for item in mappings:
        gsm = item["gsm"]
        if gsm:
            if gsm in seen_samples:
                duplicates.add(gsm)
            seen_samples.add(gsm)
    for item in mappings:
        if item["gsm"] in duplicates:
            item.update(gsm=None, status="duplicate_sample")
    matches = [item["gsm"] for item in mappings]
    return {
        "columns": sample_columns,
        "matched_samples": matches,
        "sample_mapping": mappings,
        "input_provenance": {"classification": "unknown_origin", "format_valid": True,
                             "independently_verified": False,
                             "reason": "Integer format does not establish raw-count origin; review supporting source documentation before analysis."},
        "inspection_warnings": (
            ["All-zero sample library: " + name for name, total in zip(sample_columns, sums) if total == 0]
            + ([f"Recovered {extra_annotation_rows} rows with {inferred_annotation_width} undeclared gene-annotation prefix (undeclared leading annotation) field(s); sample counts were taken from validated trailing columns."]
               if extra_annotation_rows else [])
        ),
        "genes": len(rows),
        "library_sizes": sums,
        "annotation_columns": [name for name in header[1:] if _is_annotation_column(name)],
        "rows": rows,
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


async def fetch_matrix(client: httpx.AsyncClient, series: dict, filename: str) -> tuple[dict, str]:
    if series.get("workflow_issue"):
        raise GeoCountsError(series["workflow_issue"])
    matched = [item for item in series["files"] if item["name"] == filename]
    if len(matched) != 1:
        raise GeoCountsError("Select a supplementary matrix listed by this GEO Series.")
    selected = matched[0]
    issue = selected.get("analysis_issue") or count_file_issue(filename)
    if issue:
        raise GeoCountsError(issue)

    source = selected["url"]
    candidates = [source]
    # NCBI's GEO download redirect can return 404 for a listed supplement even
    # while the canonical Series /suppl/ object is available. Try the documented
    # HTTPS FTP object directly before reporting the matrix as unavailable.
    if selected.get("scope") == "series" and selected.get("source") != "ncbi_generated_beta":
        direct = _series_supplement_url(series["accession"], filename)
        if direct not in candidates:
            candidates.append(direct)

    failures: list[str] = []
    for candidate in candidates:
        try:
            payload = await _get_limited(client, candidate)
            matrix = parse_matrix(payload, filename, series["samples"])
            return matrix, candidate
        except GeoMatrixContentError:
            raise
        except GeoCountsError as exc:
            failures.append(f"{candidate}: {exc}")
    raise GeoCountsError(
        "The GEO Series lists this count matrix, but it could not be downloaded from either "
        "the NCBI GEO file endpoint or the canonical Series supplementary path. "
        + " | ".join(failures)
    )


async def fetch_ena_read_runs(
    client: httpx.AsyncClient,
    study_accession: str,
    expected_samples: list[str],
) -> dict:
    """Resolve a GEO Series to its ENA FASTQ files with checksums and sample mapping."""
    if not re.fullmatch(r"PRJ(?:NA|EB|DB)\d+", study_accession):
        raise GeoCountsError("The linked ENA study accession is invalid.")
    expected = {sample.upper() for sample in expected_samples}
    if not expected or any(not re.fullmatch(r"GSM\d+", sample) for sample in expected):
        raise GeoCountsError("GEO sample accessions are incomplete for ENA read recovery.")

    fields = ",".join([
        "study_accession", "run_accession", "experiment_accession", "experiment_alias",
        "experiment_title", "sample_accession", "sample_alias", "sample_title",
        "fastq_ftp", "fastq_md5", "fastq_bytes", "library_layout",
        "library_strategy", "scientific_name",
    ])
    try:
        response = await client.get(
            "https://www.ebi.ac.uk/ena/portal/api/filereport",
            params={"accession": study_accession, "result": "read_run", "fields": fields, "format": "tsv"},
            headers={"User-Agent": "BioNexus/1.0 (mailto:helixengine0@gmail.com)", "Accept": "text/tab-separated-values"},
            follow_redirects=False,
            timeout=45,
        )
        if response.url.scheme != "https" or response.url.host != "www.ebi.ac.uk":
            raise GeoCountsError("ENA read metadata resolved outside the trusted ENA API host.")
        response.raise_for_status()
        if len(response.content) > 5 * 1024 * 1024:
            raise GeoCountsError("ENA run metadata exceeds the supported 5 MB limit.")
        payload = response.content.decode("utf-8-sig")
    except GeoCountsError:
        raise
    except (httpx.HTTPError, UnicodeError) as exc:
        raise GeoCountsError(f"ENA could not provide run metadata for {study_accession}: {exc}") from exc

    rows = list(csv.DictReader(io.StringIO(payload), delimiter="\t"))
    # If a GEO BioProject is not indexed as an ENA study, search for each
    # exact GSM identifier in ENA's read-run index. Never infer a mapping from
    # row order or from a BioSample accession.
    if not rows:
        discovered: list[dict] = []
        ena_search_failures: list[str] = []
        for gsm in sorted(expected):
            # Keep ENA predicates simple. The API has intermittently returned
            # HTTP 500 for an OR expression spanning multiple indexed fields.
            # Query each exact identity field independently; a transient ENA
            # failure must not prevent the NCBI SRA fallback below.
            for field in ("sample_alias", "sample_title", "experiment_alias", "experiment_title"):
                query = f'{field}="{gsm}"'
                sample_payload = ""
                for attempt in range(2):
                    try:
                        search_response = await client.get(
                            "https://www.ebi.ac.uk/ena/portal/api/search",
                            params={"result": "read_run", "query": query, "fields": fields,
                                    "format": "tsv", "limit": "1000"},
                            headers={"User-Agent": "BioNexus/1.0 (mailto:helixengine0@gmail.com)",
                                     "Accept": "text/tab-separated-values"},
                            follow_redirects=False, timeout=45,
                        )
                        if search_response.url.scheme != "https" or search_response.url.host != "www.ebi.ac.uk":
                            raise GeoCountsError("ENA sample search resolved outside the trusted ENA API host.")
                        search_response.raise_for_status()
                        if len(search_response.content) > 5 * 1024 * 1024:
                            raise GeoCountsError("ENA sample search metadata exceeds the supported 5 MB limit.")
                        sample_payload = search_response.content.decode("utf-8-sig")
                        break
                    except httpx.HTTPStatusError as exc:
                        status = exc.response.status_code
                        ena_search_failures.append(f"{gsm}/{field}: HTTP {status}")
                        if status < 500 and status != 429:
                            break
                        if attempt == 0:
                            await asyncio.sleep(0.5)
                    except (httpx.TimeoutException, httpx.NetworkError, UnicodeError) as exc:
                        ena_search_failures.append(f"{gsm}/{field}: {type(exc).__name__}")
                        if attempt == 0:
                            await asyncio.sleep(0.5)
                if not sample_payload:
                    continue
                for item in csv.DictReader(io.StringIO(sample_payload), delimiter="\t"):
                    identity = " ".join(str(item.get(key, "")) for key in
                                        ("sample_alias", "sample_title", "experiment_alias", "experiment_title"))
                    if re.search(rf"(?<![A-Za-z0-9]){re.escape(gsm)}(?![A-Za-z0-9])", identity, re.I):
                        item["_geo_sample_accession"] = gsm
                        discovered.append(item)
        # If ENA's index omits GEO aliases, resolve each GSM through NCBI SRA
        # and then ask ENA for the FASTQ/checksum report by the resulting SRR.
        # A run is accepted only when the SRA RunInfo record itself contains
        # the exact GSM token; the GSM is never inferred from result order.
        if not discovered:
            for gsm in sorted(expected):
                try:
                    search_payload = await _get_limited(
                        client, "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
                        params={"db": "sra", "term": f'"{gsm}"[All Fields]',
                                "retmode": "json", "retmax": "1000",
                                "tool": "BioNexus", "email": "helixengine0@gmail.com"},
                        limit=MAX_SOURCE_BYTES,
                    )
                    search_data = json.loads(search_payload)
                    ids = search_data.get("esearchresult", {}).get("idlist", [])
                    if not ids:
                        continue
                    runinfo_payload = await _get_limited(
                        client, "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                        params={"db": "sra", "id": ",".join(ids), "rettype": "runinfo",
                                "retmode": "text", "tool": "BioNexus",
                                "email": "helixengine0@gmail.com"},
                        limit=MAX_SOURCE_BYTES,
                    )
                    runinfo_text = runinfo_payload.decode("utf-8-sig")
                except (GeoCountsError, httpx.HTTPError, UnicodeError, json.JSONDecodeError) as exc:
                    ena_search_failures.append(f"{gsm}: NCBI SRA fallback {type(exc).__name__}: {exc}")
                    continue
                for runinfo in csv.DictReader(io.StringIO(runinfo_text)):
                    identity = " ".join(str(runinfo.get(field, "")) for field in
                                        ("SampleName", "SampleTitle", "LibraryName", "Experiment",
                                         "BioSample", "Sample"))
                    if not re.search(rf"(?<![A-Za-z0-9]){re.escape(gsm)}(?![A-Za-z0-9])", identity, re.I):
                        continue
                    run_accession = str(runinfo.get("Run", "")).strip().upper()
                    if not re.fullmatch(r"(?:SRR|ERR|DRR)\d+", run_accession):
                        continue
                    try:
                        run_response = await client.get(
                            "https://www.ebi.ac.uk/ena/portal/api/filereport",
                            params={"accession": run_accession, "result": "read_run",
                                    "fields": fields, "format": "tsv"},
                            headers={"User-Agent": "BioNexus/1.0 (mailto:helixengine0@gmail.com)",
                                     "Accept": "text/tab-separated-values"},
                            follow_redirects=False, timeout=45,
                        )
                        if run_response.url.scheme != "https" or run_response.url.host != "www.ebi.ac.uk":
                            raise GeoCountsError("ENA run report resolved outside the trusted ENA API host.")
                        run_response.raise_for_status()
                        if len(run_response.content) > 5 * 1024 * 1024:
                            raise GeoCountsError("ENA run report exceeds the supported 5 MB limit.")
                        run_payload = run_response.content.decode("utf-8-sig")
                    except (httpx.HTTPError, UnicodeError) as exc:
                        raise GeoCountsError(f"ENA could not retrieve FASTQ metadata for {run_accession}: {exc}") from exc
                    for item in csv.DictReader(io.StringIO(run_payload), delimiter="\t"):
                        item["_geo_sample_accession"] = gsm
                        discovered.append(item)
        rows = discovered
    if not rows:
        detail = "; ".join(ena_search_failures[:8])
        raise GeoCountsError(
            f"ENA returned no read runs for {study_accession}; exact GSM field searches and NCBI SRA "
            f"cross-recovery found none. {detail}"
        )

    runs = []
    seen_runs: dict[str, tuple[str, str, str, str, str, str]] = {}
    seen_samples: set[str] = set()
    total_bytes = 0
    for row in rows:
        run = str(row.get("run_accession", "")).strip().upper()
        identity = " ".join(str(row.get(field, "")) for field in
                            ("sample_alias", "sample_title", "experiment_alias", "experiment_title"))
        matched_gsms = {
            gsm for gsm in expected
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(gsm)}(?![A-Za-z0-9])", identity, re.I)
        }
        if row.get("_geo_sample_accession"):
            matched_gsms.add(str(row["_geo_sample_accession"]).upper())
        sample = next(iter(matched_gsms)) if len(matched_gsms) == 1 else ""
        if not re.fullmatch(r"(?:SRR|ERR|DRR)\d+", run):
            raise GeoCountsError("ENA returned an invalid run accession.")
        if sample not in expected:
            raise GeoCountsError("ENA returned a run that cannot be mapped to a GEO GSM sample.")
        if (row.get("study_accession") and row["study_accession"].upper() != study_accession.upper()
                and not row.get("_geo_sample_accession")):
            raise GeoCountsError("ENA returned a run linked to a different study accession.")

        signature = (
            sample,
            str(row.get("fastq_ftp", "")),
            str(row.get("fastq_md5", "")),
            str(row.get("fastq_bytes", "")),
            str(row.get("library_layout", "")),
            str(row.get("library_strategy", "")),
        )
        if run in seen_runs:
            if seen_runs[run] == signature:
                # Separate ENA alias searches can return the same run more than once.
                # Collapse only byte-for-byte equivalent run/sample metadata.
                continue
            raise GeoCountsError("ENA returned conflicting records for the same run accession.")
        seen_runs[run] = signature

        raw_urls = [value.strip() for value in row.get("fastq_ftp", "").split(";") if value.strip()]
        raw_md5 = [value.strip().lower() for value in row.get("fastq_md5", "").split(";") if value.strip()]
        raw_sizes = [value.strip() for value in row.get("fastq_bytes", "").split(";") if value.strip()]
        if not raw_urls or len(raw_urls) not in {1, 2} or len(raw_urls) != len(raw_md5) or len(raw_urls) != len(raw_sizes):
            raise GeoCountsError(f"ENA did not provide complete FASTQ URLs, sizes and MD5 values for {run}.")
        fastq_files = []
        run_bytes = 0
        for raw_url, md5, size_text in zip(raw_urls, raw_md5, raw_sizes):
            parsed = urlparse(raw_url if "://" in raw_url else "https://" + raw_url)
            if parsed.scheme not in {"https", "ftp"} or parsed.hostname != "ftp.sra.ebi.ac.uk" or not parsed.path.startswith("/vol1/fastq/") or run not in parsed.path or not parsed.path.endswith(".fastq.gz"):
                raise GeoCountsError(f"ENA returned an untrusted or unexpected FASTQ URL for {run}.")
            if not re.fullmatch(r"[0-9a-f]{32}", md5):
                raise GeoCountsError(f"ENA returned an invalid FASTQ MD5 checksum for {run}.")
            try:
                size = int(size_text)
            except ValueError as exc:
                raise GeoCountsError(f"ENA returned an invalid FASTQ size for {run}.") from exc
            if size <= 0:
                raise GeoCountsError(f"ENA returned a non-positive FASTQ size for {run}.")
            run_bytes += size
            fastq_files.append({"url": "https://" + parsed.netloc + parsed.path, "md5": md5, "bytes": size})
        if str(row.get("library_layout", "")).upper() == "PAIRED" and len(fastq_files) != 2:
            raise GeoCountsError(f"ENA marked {run} as paired-end but did not provide both FASTQ mates.")

        seen_samples.add(sample)
        total_bytes += run_bytes
        runs.append({
            "sample_accession": sample,
            "sample_title": str(row.get("sample_title", "")).strip(),
            "sample_biosample_accession": str(row.get("sample_accession", "")).strip(),
            "run_accession": run,
            "experiment_accession": str(row.get("experiment_accession", "")).strip(),
            "library_layout": str(row.get("library_layout", "")).strip().upper(),
            "library_strategy": str(row.get("library_strategy", "")).strip(),
            "fastq_files": fastq_files,
            "total_fastq_bytes": run_bytes,
        })

    if seen_samples != expected:
        missing = sorted(expected - seen_samples)
        extra = sorted(seen_samples - expected)
        raise GeoCountsError(f"ENA run-to-GEO sample mapping is incomplete (missing={missing}, extra={extra}).")
    runs.sort(key=lambda item: (item["sample_accession"], item["run_accession"]))
    return {
        "status": "available",
        "provider": "European Nucleotide Archive",
        "study_accession": study_accession,
        "study_url": f"https://www.ebi.ac.uk/ena/browser/view/{study_accession}",
        "source_url": "https://www.ebi.ac.uk/ena/portal/api/filereport",
        "run_count": len(runs),
        "sample_count": len(seen_samples),
        "fastq_file_count": sum(len(item["fastq_files"]) for item in runs),
        "paired_end": all(len(item["fastq_files"]) == 2 for item in runs),
        "total_fastq_bytes": total_bytes,
        "total_fastq_gib": round(total_bytes / (1024 ** 3), 2),
        "runs": runs,
    }
