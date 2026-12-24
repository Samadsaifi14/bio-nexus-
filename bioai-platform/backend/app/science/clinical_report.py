"""Phase 1 somatic VCF -> clinical-style report (RESEARCH USE ONLY).

Parses a user-supplied VCF, annotates via Ensembl VEP REST + CIViC GraphQL,
classifies with a transparent AMP-ASCO-CAP-style rule engine, matches
ClinicalTrials.gov trials, and renders a self-contained HTML report.

Honesty rules: every external source reports ok/unavailable/no_match; failed
sources degrade their section, never fabricate. No NCCN/FDA columns are
claimed (copyrighted, not licensed). COSMIC/OncoKB content is not used.
Nothing is stored server-side; processing is in-request only.
"""

from __future__ import annotations

import hashlib
import html
import re
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

ENGINE_NAME = "BioNexus somatic report (Phase 1)"
ENGINE_VERSION = "1.0.0"
RUO_BANNER = "RESEARCH USE ONLY — NOT FOR CLINICAL DECISIONS"
MAX_VARIANTS = 2000
MAX_VCF_BYTES = 5 * 1024 * 1024
VEP_URL = "https://rest.ensembl.org/vep/human/region"
CIVIC_URL = "https://civicdb.org/api/graphql"
TRIALS_URL = "https://clinicaltrials.gov/api/v2/studies"


class ClinicalReportError(ValueError):
    pass


# ---------------------------------------------------------------- VCF parse
def parse_vcf(text: str) -> dict[str, Any]:
    if len(text.encode("utf-8", "ignore")) > MAX_VCF_BYTES:
        raise ClinicalReportError(
            "VCF is larger than 5 MB. Phase 1 accepts targeted-panel VCFs; "
            "filter to PASS panel variants and retry."
        )
    variants: list[dict[str, Any]] = []
    malformed = 0
    samples: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("##"):
            continue
        if line.startswith("#"):
            cols = line.lstrip("#").split("\t")
            samples = cols[9:] if len(cols) > 9 else []
            continue
        f = line.split("\t")
        if len(f) < 8:
            malformed += 1
            continue
        chrom, pos, _id, ref, alts, _qual, filt, info = f[:8]
        try:
            pos_i = int(pos)
        except ValueError:
            malformed += 1
            continue
        info_d = {}
        for part in info.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                info_d[k] = v
        fmt: dict[str, str] = {}
        if len(f) >= 10:
            keys = f[8].split(":")
            vals = f[9].split(":")
            fmt = dict(zip(keys, vals))
        for alt in alts.split(","):
            if alt in (".", "*", "<NON_REF>") or alt.startswith("<"):
                continue
            depth = _to_float(fmt.get("DP") or info_d.get("DP"))
            vaf = _to_float(fmt.get("AF"))
            if vaf is None and fmt.get("AD"):
                ads = [_to_float(x) for x in fmt["AD"].split(",")]
                ads = [a for a in ads if a is not None]
                if len(ads) >= 2 and sum(ads) > 0:
                    vaf = ads[1] / sum(ads)
                    if depth is None:
                        depth = sum(ads)
            if vaf is None:
                vaf = _to_float(info_d.get("AF"))
            if vaf is not None and vaf > 1:  # percent form
                vaf = vaf / 100.0
            variants.append({
                "chrom": chrom.replace("chr", ""),
                "pos": pos_i, "ref": ref, "alt": alt,
                "filter": filt or ".",
                "depth": int(depth) if depth else None,
                "vaf": round(vaf, 4) if vaf is not None else None,
                "variant_type": "SNV" if len(ref) == len(alt) == 1 else "indel",
            })
            if len(variants) > MAX_VARIANTS:
                raise ClinicalReportError(
                    f"More than {MAX_VARIANTS} variants. Phase 1 is for targeted "
                    "panels; filter the VCF to panel genes / PASS calls and retry."
                )
    if not variants:
        raise ClinicalReportError(
            "No SNV/indel variant records found. Check the file is a VCF with "
            "tab-separated columns (CHROM POS ID REF ALT QUAL FILTER INFO)."
        )
    return {"variants": variants, "malformed_lines": malformed, "samples": samples}


def _to_float(x: Any) -> float | None:
    try:
        return float(str(x).split(",")[0])
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ VEP
async def annotate_vep(client: httpx.AsyncClient, variants: list[dict]) -> dict[str, Any]:
    """Batch VEP annotation; returns status + per-variant annotation dict."""
    status: dict[str, Any] = {"source": "Ensembl VEP REST (GRCh38)", "state": "ok", "detail": None}
    lines = [
        f"{v['chrom']} {v['pos']} . {v['ref']} {v['alt']} . . ." for v in variants
    ]
    try:
        for i in range(0, len(lines), 200):
            chunk = lines[i:i + 200]
            r = await client.post(
                VEP_URL,
                json={"variants": chunk, "canonical": 1, "hgvs": 1},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                timeout=60,
            )
            r.raise_for_status()
            for entry in r.json():
                key = (str(entry.get("seq_region_name")), entry.get("start"),
                       (entry.get("allele_string") or "/").split("/")[-1])
                for v in variants:
                    if (v["chrom"], v["pos"], v["alt"]) == key and "vep" not in v:
                        v["vep"] = _summarise_vep(entry)
                        break
    except Exception as exc:  # honest degradation
        status.update(state="unavailable", detail=f"{type(exc).__name__}: {exc}"[:300])
    missing = sum(1 for v in variants if "vep" not in v)
    if status["state"] == "ok" and missing:
        status["detail"] = f"{missing} variant(s) returned no VEP annotation."
    return status


def _summarise_vep(entry: dict) -> dict[str, Any]:
    tcs = entry.get("transcript_consequences") or []
    tc = next((t for t in tcs if t.get("canonical")), tcs[0] if tcs else {})
    colocated = entry.get("colocated_variants") or []
    clinvar = next((c.get("clinvar_somatic_classification") or c.get("clin_sig")
                    for c in colocated if c.get("clinvar_somatic_classification") or c.get("clin_sig")), None)
    gnomad_af = None
    for c in colocated:
        for k, val in (c.get("frequencies") or {}).items():
            if isinstance(val, dict) and val.get("gnomad") is not None:
                gnomad_af = val["gnomad"]
    return {
        "gene": tc.get("gene_symbol"),
        "transcript": tc.get("transcript_id"),
        "consequence": entry.get("most_severe_consequence"),
        "impact": tc.get("impact"),
        "hgvs_c": tc.get("hgvsc"),
        "hgvs_p": tc.get("hgvsp"),
        "exon": tc.get("exon"),
        "sift": tc.get("sift_prediction"),
        "polyphen": tc.get("polyphen_prediction"),
        "clinvar": clinvar,
        "gnomad_af": gnomad_af,
    }


# ------------------------------------------------------------------ CIViC
_CIVIC_GENE = """
query($gene: String!) { gene(entrezSymbol: $gene) { name variants(first: 500) { nodes { id name } } } }
"""
_CIVIC_VARIANT = """
query($id: Int!) { variant(id: $id) { name molecularProfiles { nodes {
  name evidenceItems { nodes { evidenceLevel evidenceType significance
    disease { name } therapies { name } } } } } } }
"""


async def annotate_civic(client: httpx.AsyncClient, variants: list[dict],
                         tumour_type: str) -> dict[str, Any]:
    status: dict[str, Any] = {"source": "CIViC (CC0)", "state": "ok", "detail": None}
    genes = sorted({v["vep"]["gene"] for v in variants if v.get("vep", {}).get("gene")})
    if not genes:
        status.update(state="no_match", detail="No gene symbols from VEP to query CIViC with.")
        return status
    try:
        for gene in genes[:40]:
            r = await client.post(CIVIC_URL, json={"query": _CIVIC_GENE,
                                                   "variables": {"gene": gene}}, timeout=30)
            r.raise_for_status()
            nodes = (((r.json().get("data") or {}).get("gene") or {})
                     .get("variants") or {}).get("nodes") or []
            by_name = {n["name"].upper(): n["id"] for n in nodes}
            for v in variants:
                if v.get("vep", {}).get("gene") != gene:
                    continue
                prot = _protein_short(v["vep"].get("hgvs_p"))
                vid = by_name.get(prot.upper()) if prot else None
                if vid is None:
                    v["civic"] = {"matched_variant": None, "evidence": []}
                    continue
                r2 = await client.post(CIVIC_URL, json={"query": _CIVIC_VARIANT,
                                                        "variables": {"id": vid}}, timeout=30)
                r2.raise_for_status()
                profiles = (((r2.json().get("data") or {}).get("variant") or {})
                            .get("molecularProfiles") or {}).get("nodes") or []
                evidence = []
                for p in profiles:
                    for e in (p.get("evidenceItems") or {}).get("nodes") or []:
                        disease = (e.get("disease") or {}).get("name") or ""
                        evidence.append({
                            "level": e.get("evidenceLevel"),
                            "type": e.get("evidenceType"),
                            "significance": e.get("significance"),
                            "disease": disease,
                            "disease_match": _disease_match(disease, tumour_type),
                            "therapies": [t["name"] for t in e.get("therapies") or []],
                        })
                v["civic"] = {"matched_variant": prot, "evidence": evidence[:30]}
    except Exception as exc:
        status.update(state="unavailable", detail=f"{type(exc).__name__}: {exc}"[:300])
    return status


def _protein_short(hgvs_p: str | None) -> str | None:
    if not hgvs_p:
        return None
    m = re.search(r"p\.([A-Za-z]{3})(\d+)([A-Za-z]{3}|Ter|\*)", hgvs_p)
    if not m:
        return None
    aa = {"Ala": "A", "Arg": "R", "Asn": "N", "Asp": "D", "Cys": "C", "Gln": "Q",
          "Glu": "E", "Gly": "G", "His": "H", "Ile": "I", "Leu": "L", "Lys": "K",
          "Met": "M", "Phe": "F", "Pro": "P", "Ser": "S", "Thr": "T", "Trp": "W",
          "Tyr": "Y", "Val": "V", "Ter": "*"}
    return f"{aa.get(m.group(1), '?')}{m.group(2)}{aa.get(m.group(3), '?')}"


def _disease_match(disease: str, tumour_type: str) -> bool:
    if not disease or not tumour_type:
        return False
    words = {w for w in re.split(r"[^a-z]+", tumour_type.lower()) if len(w) > 3}
    return any(w in disease.lower() for w in words)


# ------------------------------------------------------------- tier engine
PROTEIN_ALTERING = {"missense_variant", "stop_gained", "frameshift_variant",
                    "splice_donor_variant", "splice_acceptor_variant",
                    "inframe_insertion", "inframe_deletion", "start_lost",
                    "stop_lost", "protein_altering_variant"}


def classify_tier(v: dict) -> dict[str, Any]:
    """AMP-ASCO-CAP-style rules; every fired rule is listed."""
    vep = v.get("vep") or {}
    evidence = (v.get("civic") or {}).get("evidence") or []
    rules: list[str] = []
    predictive = [e for e in evidence if e["type"] == "PREDICTIVE"]
    ab_here = [e for e in predictive if e["level"] in ("A", "B") and e["disease_match"]]
    ab_other = [e for e in predictive if e["level"] in ("A", "B") and not e["disease_match"]]
    cd = [e for e in predictive if e["level"] in ("C", "D")]
    clinvar = (vep.get("clinvar") or "").lower()
    af = vep.get("gnomad_af")
    consequence = vep.get("consequence") or ""

    if ab_here:
        rules.append(f"CIViC level {ab_here[0]['level']} predictive evidence in this tumour type "
                     f"({ab_here[0]['disease']}) → Tier I (strong clinical significance).")
        tier = "I"
    elif ab_other or cd:
        src = ab_other or cd
        rules.append(f"CIViC level {src[0]['level']} predictive evidence "
                     f"({'other tumour type: ' + src[0]['disease'] if ab_other else src[0]['disease']}) "
                     "→ Tier II (potential clinical significance).")
        tier = "II"
    elif af is not None and af >= 0.01:
        rules.append(f"gnomAD population frequency {af:.3%} (≥1%) — common germline "
                     "polymorphism pattern → Tier IV (benign/likely benign).")
        tier = "IV"
    elif "benign" in clinvar and "pathogenic" not in clinvar:
        rules.append("ClinVar benign classification, no somatic evidence → Tier IV.")
        tier = "IV"
    elif consequence in PROTEIN_ALTERING:
        rules.append(f"Protein-altering consequence ({consequence}) with no convincing "
                     "published somatic evidence found → Tier III (unknown significance).")
        if "oncogenic" in clinvar or "pathogenic" in clinvar:
            rules.append("ClinVar reports oncogenic/pathogenic assertion; without "
                         "level A–D therapy evidence it stays Tier III in this engine — "
                         "human curation required.")
        tier = "III"
    elif consequence:
        rules.append(f"Non-protein-altering consequence ({consequence}), no evidence "
                     "→ Tier IV.")
        tier = "IV"
    else:
        rules.append("No annotation available; cannot classify → Tier III (unclassified, "
                     "needs annotation/curation).")
        tier = "III"
    if v.get("filter") not in ("PASS", ".", None, ""):
        rules.append(f"VCF FILTER={v['filter']} — call did not pass upstream filters; "
                     "interpret with caution.")
    return {"tier": tier, "rules": rules}


# ------------------------------------------------------------------ trials
async def match_trials(client: httpx.AsyncClient, variants: list[dict],
                       tumour_type: str) -> dict[str, Any]:
    status: dict[str, Any] = {"source": "ClinicalTrials.gov API v2", "state": "ok", "detail": None}
    actionable = [v for v in variants if v["classification"]["tier"] in ("I", "II")]
    try:
        for v in actionable[:10]:
            gene = (v.get("vep") or {}).get("gene") or ""
            therapies = sorted({t for e in (v.get("civic") or {}).get("evidence", [])
                                for t in e["therapies"]})[:3]
            term = " OR ".join([gene] + therapies) if gene else " OR ".join(therapies)
            if not term:
                v["trials"] = []
                continue
            r = await client.get(TRIALS_URL, params={
                "query.cond": tumour_type, "query.term": term,
                "filter.overallStatus": "RECRUITING", "pageSize": 5, "format": "json",
            }, timeout=45)
            r.raise_for_status()
            trials = []
            for s in r.json().get("studies", []):
                p = s.get("protocolSection", {})
                trials.append({
                    "nct_id": p.get("identificationModule", {}).get("nctId"),
                    "title": p.get("identificationModule", {}).get("briefTitle"),
                    "phase": ", ".join(p.get("designModule", {}).get("phases") or []) or "—",
                    "status": p.get("statusModule", {}).get("overallStatus"),
                })
            v["trials"] = trials
    except Exception as exc:
        status.update(state="unavailable", detail=f"{type(exc).__name__}: {exc}"[:300])
    return status


# ------------------------------------------------------------------ report
async def build_report(vcf_text: str, tumour_type: str, sample_label: str,
                       synthetic: bool = False) -> dict[str, Any]:
    parsed = parse_vcf(vcf_text)
    variants = parsed["variants"]
    async with httpx.AsyncClient(follow_redirects=True) as client:
        sources = [await annotate_vep(client, variants)]
        sources.append(await annotate_civic(client, variants, tumour_type))
        for v in variants:
            v["classification"] = classify_tier(v)
        sources.append(await match_trials(client, variants, tumour_type))
    order = {"I": 0, "II": 1, "III": 2, "IV": 3}
    variants.sort(key=lambda v: (order[v["classification"]["tier"]],
                                 -(v.get("vaf") or 0)))
    report_id = "BNX-" + uuid.uuid4().hex[:10].upper()
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    checksum = hashlib.sha256(vcf_text.encode()).hexdigest()[:16]
    key = [v for v in variants if v["classification"]["tier"] in ("I", "II")]
    result: dict[str, Any] = {
        "engine": ENGINE_NAME, "engine_version": ENGINE_VERSION,
        "ruo_banner": RUO_BANNER,
        "report_id": report_id, "report_version": 1,
        "generated_at_utc": generated, "vcf_sha256_prefix": checksum,
        "tumour_type": tumour_type, "sample_label": sample_label,
        "synthetic_demo": synthetic,
        "result_banner": ("Positive — clinically significant variant(s) detected (research triage)"
                          if key else
                          "No Tier I/II variant detected in the supplied VCF (research triage)"),
        "variant_count": len(variants),
        "malformed_lines": parsed["malformed_lines"],
        "tier_counts": {t: sum(1 for v in variants if v["classification"]["tier"] == t)
                        for t in ("I", "II", "III", "IV")},
        "sources": sources,
        "variants": variants,
        "limitations": LIMITATIONS,
        "references": REFERENCES,
    }
    result["report_html"] = render_html(result)
    return result


LIMITATIONS = [
    "Research use only. This report is not a diagnostic result and must not be used for clinical decisions.",
    "BioNexus Phase 1 annotates a VCF produced elsewhere; it does not call variants, assess assay QC, or verify sample identity.",
    "Tier assignment is a transparent rule engine over CIViC/ClinVar/gnomAD evidence, approximating AMP-ASCO-CAP for research triage. A qualified human curator is the classifier of record.",
    "Therapy and trial listings come from CIViC (CC0) and ClinicalTrials.gov at retrieval time. They are not ranked by efficacy and are not treatment recommendations. NCCN/FDA/EMA/ESMO guideline columns are not reproduced because that content is copyrighted and unlicensed here.",
    "Germline vs somatic origin cannot be determined from a tumour-only VCF; population-frequency rules are a screen, not proof.",
    "Copy-number alterations, fusions, MSI and TMB are not assessed in Phase 1. Absence of a finding means absence from the supplied VCF, not absence from the tumour.",
]

REFERENCES = [
    "Li MM et al. AMP-ASCO-CAP standards for interpretation/reporting of sequence variants in cancer. J Mol Diagn. 2017;19(1):4-23.",
    "McLaren W et al. The Ensembl Variant Effect Predictor. Genome Biol. 2016;17:122.",
    "Griffith M et al. CIViC knowledgebase. Nat Genet. 2017;49:170-174.",
    "Landrum MJ et al. ClinVar. Nucleic Acids Res. 2018;46:D1062-D1067.",
    "Karczewski KJ et al. gnomAD. Nature. 2020;581:434-443.",
    "ClinicalTrials.gov API v2, US National Library of Medicine (retrieved at report generation).",
]


def _esc(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def render_html(r: dict[str, Any]) -> str:
    key = [v for v in r["variants"] if v["classification"]["tier"] in ("I", "II")]
    def vrow(v: dict) -> str:
        vep = v.get("vep") or {}
        genomic = f"chr{v['chrom']}:{v['pos']} {v['ref']}>{v['alt']}"
        return ("<tr>"
                f"<td>{_esc(vep.get('gene') or '—')}<br><small>{_esc(vep.get('transcript') or '')}</small></td>"
                f"<td>{_esc(vep.get('hgvs_c') or genomic)}"
                f"<br><small>{_esc(vep.get('hgvs_p') or '')}</small></td>"
                f"<td>{_esc(vep.get('exon') or '—')}</td>"
                f"<td>{_esc(v.get('depth') or '—')}x / "
                f"{(str(round(v['vaf']*100, 2)) + '%') if v.get('vaf') is not None else '—'}</td>"
                f"<td><strong>Tier {_esc(v['classification']['tier'])}</strong></td></tr>")
    therapy_rows, trial_rows = [], []
    for v in key:
        gene = (v.get("vep") or {}).get("gene") or "?"
        for e in (v.get("civic") or {}).get("evidence", []):
            if e["type"] == "PREDICTIVE" and e["therapies"]:
                therapy_rows.append(
                    f"<tr><td>{_esc(gene)} {_esc((v.get('civic') or {}).get('matched_variant') or '')}</td>"
                    f"<td>{_esc(', '.join(e['therapies']))}</td><td>{_esc(e['level'])}</td>"
                    f"<td>{_esc(e['significance'])}</td>"
                    f"<td>{_esc(e['disease'])}{' (this tumour type)' if e['disease_match'] else ''}</td></tr>")
        for t in v.get("trials") or []:
            trial_rows.append(
                f"<tr><td>{_esc(t['nct_id'])}</td><td>{_esc(t['title'])}</td>"
                f"<td>{_esc(t['phase'])}</td><td>{_esc(t['status'])}</td></tr>")
    sources = "".join(
        f"<li>{_esc(s['source'])}: <strong>{_esc(s['state'])}</strong>"
        f"{' — ' + _esc(s['detail']) if s.get('detail') else ''}</li>" for s in r["sources"])
    rules = "".join(
        f"<li><strong>{_esc((v.get('vep') or {}).get('gene') or 'chr'+v['chrom']+':'+str(v['pos']))}"
        f" Tier {_esc(v['classification']['tier'])}</strong>: "
        f"{_esc(' '.join(v['classification']['rules']))}</li>" for v in r["variants"][:50])
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>BioNexus somatic report {_esc(r['report_id'])}</title>
<style>body{{font-family:Georgia,serif;color:#203C38;max-width:900px;margin:24px auto;padding:0 16px}}
.ruo{{background:#A54D45;color:#fff;padding:12px;text-align:center;font-weight:bold;border-radius:8px}}
.banner{{background:{'#f6e3e1' if key else '#EAF2ED'};padding:14px;text-align:center;border-radius:8px;margin:14px 0}}
h2{{color:#2C6F65;border-bottom:2px solid #D6E1D9;padding-bottom:4px}}
table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{border:1px solid #D6E1D9;padding:6px;text-align:left}}
th{{background:#2C6F65;color:#fff}}small{{color:#4C6761}}@media print{{.ruo{{position:running()}}}}</style></head><body>
<div class="ruo">{RUO_BANNER}</div>
<h1>Somatic Variant Report (Phase 1, research triage)</h1>
<p>Report ID <strong>{_esc(r['report_id'])}</strong> · version {_esc(r['report_version'])} ·
generated {_esc(r['generated_at_utc'])} UTC · VCF checksum {_esc(r['vcf_sha256_prefix'])}<br>
Sample label: {_esc(r['sample_label'] or '—')} · Tumour type: {_esc(r['tumour_type'] or '—')}
{' · <strong>SYNTHETIC DEMO DATA</strong>' if r['synthetic_demo'] else ''}</p>
<div class="banner"><strong>{_esc(r['result_banner'])}</strong><br>
{len(r['variants'])} variants · Tier I {r['tier_counts']['I']} · II {r['tier_counts']['II']} ·
III {r['tier_counts']['III']} · IV {r['tier_counts']['IV']}</div>
<h2>Key findings (Tier I/II)</h2>
{'<table><tr><th>Gene / transcript</th><th>Variant (HGVS)</th><th>Exon</th><th>Coverage / VAF</th><th>Classification</th></tr>' + ''.join(vrow(v) for v in key) + '</table>' if key else '<p>None in the supplied VCF.</p>'}
<h2>All variants by tier</h2>
<table><tr><th>Gene / transcript</th><th>Variant (HGVS)</th><th>Exon</th><th>Coverage / VAF</th><th>Classification</th></tr>
{''.join(vrow(v) for v in r['variants'])}</table>
<h2>Why each tier (rules fired)</h2><ul>{rules}</ul>
<h2>Therapy evidence (CIViC, not ranked, not a recommendation)</h2>
{'<table><tr><th>Variant</th><th>Therapy</th><th>CIViC level</th><th>Significance</th><th>Disease</th></tr>' + ''.join(therapy_rows) + '</table>' if therapy_rows else '<p>No predictive therapy evidence matched.</p>'}
<h2>Recruiting clinical trials (ClinicalTrials.gov)</h2>
{'<table><tr><th>NCT ID</th><th>Title</th><th>Phase</th><th>Status</th></tr>' + ''.join(trial_rows) + '</table>' if trial_rows else '<p>No recruiting trials matched, or source unavailable (see sources).</p>'}
<h2>Methodology &amp; sources</h2>
<p>VCF parsed for SNV/indel with depth/VAF from FORMAT fields; annotated with Ensembl VEP
(GRCh38, canonical transcript, HGVS); somatic evidence from CIViC; AMP-ASCO-CAP-style tier
rules as listed above; trials from ClinicalTrials.gov. CNV, fusions, MSI and TMB not assessed
in Phase 1. Verification: report ID + VCF checksum above.</p><ul>{sources}</ul>
<h2>Limitations</h2><ul>{''.join(f'<li>{_esc(x)}</li>' for x in r['limitations'])}</ul>
<h2>References</h2><ol>{''.join(f'<li>{_esc(x)}</li>' for x in r['references'])}</ol>
<div class="ruo">{RUO_BANNER}</div></body></html>"""


DEMO_VCF = """##fileformat=VCFv4.2
##reference=GRCh38
##SYNTHETIC_DEMO=BioNexus labelled synthetic demo; invented VAF/depth at well-known hotspot coordinates; not patient data
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tDEMO_TUMOUR
17\t7674220\t.\tC\tT\t.\tPASS\t.\tGT:DP:AD:AF\t0/1:420:250,170:0.405
12\t25245350\t.\tC\tT\t.\tPASS\t.\tGT:DP:AD:AF\t0/1:510:300,210:0.412
7\t140753336\t.\tA\tT\t.\tPASS\t.\tGT:DP:AD:AF\t0/1:480:350,130:0.271
7\t55191822\t.\tT\tG\t.\tPASS\t.\tGT:DP:AD:AF\t0/1:390:200,190:0.487
"""
