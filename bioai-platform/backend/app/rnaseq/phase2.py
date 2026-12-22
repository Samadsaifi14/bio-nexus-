"""Phase 2: grounded LLM explanation, group suggestion validation, reports.

The statistics come from established tools (DESeq2, enrichment, gated
ANN+XAI). The LLM only interprets a compact JSON of computed values.
Every explanation is validated programmatically before it is shown:
cited genes/pathways must be a subset of the payload, and every number
in the text must appear in the payload. If validation fails, the
explanation is refused rather than shown.
"""
from __future__ import annotations

import html
import json
import re
from io import BytesIO

MAX_TOP_GENES = 25
MAX_TERMS = 20
# Words that legitimately appear in explanations without being gene symbols.
_ALLOWED_TOKENS = {
    "DESEQ2", "PCA", "GO", "KEGG", "GSEA", "FGSEA", "ORA", "ANN", "XAI",
    "RNA", "DNA", "GEO", "NCBI", "BH", "FDR", "CPM", "TPM", "FPKM",
    "PC1", "PC2", "ID", "IDs", "QC", "LLM", "AI", "NOT", "NO", "YES",
}
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_TOKEN_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9-]{2,}\b")


class Phase2Error(ValueError):
    pass


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def weak_design_flags(summary: dict, classifier: dict | None) -> list[str]:
    """Deterministic design warnings; the LLM must surface, not invent, these."""
    flags: list[str] = []
    replicates = summary.get("replicate_counts") or {}
    counts = [v for v in replicates.values() if isinstance(v, (int, float))]
    if counts and min(counts) < 3:
        flags.append(
            f"Small group size: smallest group has {int(min(counts))} replicate(s); "
            "differential-expression estimates are unstable below 3 per group.")
    if summary.get("design_full_rank") is False:
        flags.append("The design matrix is not full rank; some effects are not separately estimable.")
    for warning in summary.get("design_warnings") or []:
        if isinstance(warning, str) and warning.strip():
            flags.append(warning.strip())
    technical = summary.get("technical_covariates_detected") or []
    modelled = set(summary.get("technical_covariates_in_model") or [])
    unmodelled = [t for t in technical if t not in modelled]
    if unmodelled:
        flags.append("Technical variables recorded but not in the model: " + ", ".join(map(str, unmodelled)) + ".")
    fold = _num(summary.get("library_size_fold_range"))
    if fold and fold > 4:
        flags.append(f"Library sizes vary {fold:.1f}-fold across samples; check for depth-driven artefacts.")
    if classifier:
        status = str(classifier.get("status") or "")
        if status.upper() in {"FAILED", "REFUSED"}:
            flags.append("The disease classifier was refused by its gates; no prediction is available.")
        warnings = classifier.get("warnings") or []
        flags.extend(str(w) for w in warnings if str(w).strip())
    return flags


def build_explanation_payload(*, accession: str, summary: dict, top_genes: list[dict],
                              enrichment_terms: list[dict], classifier: dict | None = None) -> dict:
    """Compact, citable JSON. Only computed values enter; nothing is derived
    by the LLM. Lists are capped so the payload stays small and auditable."""
    genes = []
    for row in (top_genes or [])[:MAX_TOP_GENES]:
        gene = str(row.get("gene") or "").strip()
        if not gene:
            continue
        symbol = str(row.get("gene_symbol") or "").strip() or None
        genes.append({"gene": symbol or gene, "entrez_id": gene if symbol else row.get("entrez_id"),
                      "gene_symbol": symbol,
                      "symbol_status": row.get("symbol_status") or ("mapped" if symbol else "unmapped"),
                      "log2_fold_change": _num(row.get("log2_fold_change")),
                      "padj": _num(row.get("padj")), "direction": row.get("direction")})
    terms = []
    for row in (enrichment_terms or [])[:MAX_TERMS]:
        name = str(row.get("term") or row.get("name") or "").strip()
        if not name:
            continue
        terms.append({"term": name, "padj": _num(row.get("padj")),
                      "direction": row.get("direction")})
    enrichment = summary.get("enrichment") or {}
    payload = {
        "accession": accession,
        "comparison": {"reference_level": summary.get("reference_level"),
                       "test_level": summary.get("test_level"),
                       "design": summary.get("design"),
                       "covariates": summary.get("covariates") or []},
        "qc": {"samples": summary.get("samples"), "genes_input": summary.get("genes_input"),
               "genes_kept": summary.get("genes_kept"), "genes_removed": summary.get("genes_removed"),
               "replicate_counts": summary.get("replicate_counts"),
               "library_size_min": summary.get("library_size_min"),
               "library_size_max": summary.get("library_size_max"),
               "library_size_fold_range": summary.get("library_size_fold_range"),
               "pca_percent_variance": summary.get("pca_percent_variance")},
        "differential_expression": {
            "method": "DESeq2", "alpha": summary.get("alpha"),
            "lfc_threshold": summary.get("lfc_threshold"),
            "significant": summary.get("significant"), "up": summary.get("up"),
            "down": summary.get("down"), "top_genes": genes},
        "enrichment": {"status": enrichment.get("status"), "database": enrichment.get("database"),
                       "method": enrichment.get("method"),
                       "significant_terms": enrichment.get("significant_terms"),
                       "terms": terms},
        "classifier": classifier,
        "weak_design_flags": weak_design_flags(summary, classifier),
        "scope_limits": [
            "Classifier predictions apply to unseen samples from the same study distribution only.",
            "Not a clinical diagnosis; cross-study generalisation is not established.",
            "Enrichment and differential expression are associational, not causal.",
        ],
    }
    return payload


def _payload_numbers(payload: dict) -> set[str]:
    text = json.dumps(payload, default=str)
    return {m.group(0).lstrip("-") for m in _NUMBER_RE.finditer(text)}


def _payload_strings(payload: dict) -> set[str]:
    out: set[str] = set()
    def walk(value):
        if isinstance(value, str):
            out.update(t.upper() for t in _TOKEN_RE.findall(value))
            out.add(value.upper())
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(str(k)); walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
    walk(payload)
    return out


def validate_explanation(parsed: dict, payload: dict) -> dict:
    """Refuse explanations citing anything outside the computed payload."""
    if not isinstance(parsed, dict):
        raise Phase2Error("LLM explanation was not structured JSON; it was not shown.")
    paragraphs = parsed.get("paragraphs")
    if not isinstance(paragraphs, list) or not paragraphs or not all(isinstance(p, str) and p.strip() for p in paragraphs):
        raise Phase2Error("LLM explanation had no readable paragraphs; it was not shown.")
    text = "\n\n".join(paragraphs)
    genes = {g["gene"] for g in payload["differential_expression"]["top_genes"]}
    terms = {t["term"] for t in payload["enrichment"]["terms"]}
    cited_genes = parsed.get("cited_genes") or []
    cited_terms = parsed.get("cited_pathways") or []
    if not set(map(str, cited_genes)) <= genes:
        raise Phase2Error("LLM explanation cited genes outside the computed results; it was not shown.")
    if not set(map(str, cited_terms)) <= terms:
        raise Phase2Error("LLM explanation cited pathways outside the computed results; it was not shown.")
    allowed_numbers = _payload_numbers(payload)
    # Small integers used as list/section markers are not data claims.
    allowed_numbers |= {str(i) for i in range(0, 11)}
    invented = {m.group(0).lstrip("-") for m in _NUMBER_RE.finditer(text)} - allowed_numbers
    # Rounded restatements of payload values are acceptable.
    payload_floats = []
    for token in allowed_numbers:
        try:
            payload_floats.append(float(token))
        except ValueError:
            pass
    def is_rounding(token: str) -> bool:
        try:
            value = float(token)
        except ValueError:
            return False
        return any(abs(value - round(p, 2)) < 1e-9 or abs(value - round(p, 1)) < 1e-9
                   or abs(value - round(p)) < 1e-9 for p in payload_floats)
    invented = {t for t in invented if not is_rounding(t)}
    if invented:
        raise Phase2Error("LLM explanation contained numbers absent from the computed results; it was not shown.")
    allowed_tokens = _payload_strings(payload) | _ALLOWED_TOKENS
    suspicious = {t for t in _TOKEN_RE.findall(text)
                  if t.isupper() and len(t) >= 3 and t.upper() not in allowed_tokens}
    if suspicious:
        raise Phase2Error("LLM explanation mentioned symbols outside the computed results; it was not shown.")
    limitations = parsed.get("limitations") or []
    return {"paragraphs": paragraphs, "cited_genes": list(map(str, cited_genes)),
            "cited_pathways": list(map(str, cited_terms)),
            "limitations": [str(x) for x in limitations if str(x).strip()],
            "validation": {"status": "citation_validation_passed",
                           "checks": ["cited genes subset of payload",
                                      "cited pathways subset of payload",
                                      "numbers subset of payload (rounding allowed)",
                                      "no unknown uppercase symbols"]}}


def explanation_prompt(payload: dict) -> str:
    return (
        "You interpret computed RNA-seq statistics. You must not invent genes, "
        "pathways, numbers or mechanisms. Cite ONLY values in the JSON below. "
        "Flag every weak_design_flags item and the scope_limits. "
        "Reply with JSON only: {\"paragraphs\": [..], \"cited_genes\": [..], "
        "\"cited_pathways\": [..], \"limitations\": [..]}. "
        "cited_genes must be gene symbols copied exactly from top_genes; "
        "cited_pathways must be term names copied exactly from enrichment terms.\n\n"
        + json.dumps(payload, default=str))


def validate_group_suggestion(suggestion: dict, sample_ids: list[str]) -> dict:
    """LLM group suggestions may only reference real samples, exactly two
    replicated groups, covering every sample once. User confirmation is
    still required afterwards — this only validates shape/identity."""
    if not isinstance(suggestion, dict):
        raise Phase2Error("Group suggestion was not structured JSON.")
    groups = suggestion.get("groups")
    if not isinstance(groups, list) or len(groups) != 2:
        raise Phase2Error("Group suggestion must contain exactly two groups.")
    known = set(sample_ids)
    seen: list[str] = []
    cleaned = []
    for group in groups:
        name = str((group or {}).get("name") or "").strip()
        members = [str(m) for m in ((group or {}).get("samples") or [])]
        if not name or len(members) < 2:
            raise Phase2Error("Each suggested group needs a name and at least two samples.")
        invented = [m for m in members if m not in known]
        if invented:
            raise Phase2Error("Group suggestion referenced samples that are not in this study; it was rejected.")
        seen.extend(members)
        cleaned.append({"name": name, "samples": members})
    if len(seen) != len(set(seen)):
        raise Phase2Error("Group suggestion assigned a sample to more than one group; it was rejected.")
    if set(seen) != known:
        raise Phase2Error("Group suggestion did not assign every sample exactly once; it was rejected.")
    reference = str(suggestion.get("reference_level") or cleaned[0]["name"])
    if reference not in {g["name"] for g in cleaned}:
        raise Phase2Error("Suggested reference level is not one of the suggested groups.")
    test = next(g["name"] for g in cleaned if g["name"] != reference)
    return {"source": "llm_suggested_user_must_confirm", "groups": cleaned,
            "reference_level": reference, "test_level": test,
            "rationale": str(suggestion.get("rationale") or "")[:1000]}


def _rows_html(rows: list[dict], columns: list[str]) -> str:
    if not rows:
        return "<p>None recorded.</p>"
    head = "".join(f"<th>{html.escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(
        f"<td>{html.escape('' if row.get(c) is None else str(row.get(c)))}</td>" for c in columns) + "</tr>"
        for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def render_report_html(payload: dict, explanation: dict | None = None) -> str:
    de = payload["differential_expression"]; qc = payload["qc"]; enr = payload["enrichment"]
    flags = "".join(f"<li>{html.escape(f)}</li>" for f in payload["weak_design_flags"]) or "<li>None recorded.</li>"
    limits = "".join(f"<li>{html.escape(x)}</li>" for x in payload["scope_limits"])
    expl = ""
    if explanation:
        paras = "".join(f"<p>{html.escape(p)}</p>" for p in explanation.get("paragraphs", []))
        expl = f"<h2>AI interpretation (grounded, citation-validated)</h2>{paras}"
    classifier = payload.get("classifier")
    clf = (f"<h2>Disease classifier</h2><pre>{html.escape(json.dumps(classifier, indent=2, default=str))}</pre>"
           if classifier else "<h2>Disease classifier</h2><p>Not run or refused; see workflow panel.</p>")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>BioNexus RNA-seq report {html.escape(str(payload['accession']))}</title>
<style>body{{font-family:Georgia,serif;background:#F7F8F5;color:#203C38;max-width:900px;margin:2rem auto;padding:0 1rem}}
table{{border-collapse:collapse;width:100%;font-size:.9rem}}th,td{{border:1px solid #D6E1D9;padding:.35rem .5rem;text-align:left}}
pre{{white-space:pre-wrap;background:#FFFFFD;border:1px solid #D6E1D9;padding:1rem}}</style></head><body>
<h1>BioNexus RNA-seq report — {html.escape(str(payload['accession']))}</h1>
<p>Comparison: {html.escape(str(payload['comparison']['test_level']))} vs {html.escape(str(payload['comparison']['reference_level']))}
(design {html.escape(str(payload['comparison']['design']))}). Statistics from DESeq2/enrichment/gated ANN+XAI;
AI text, when present, only interprets the computed values below.</p>
<h2>QC</h2><pre>{html.escape(json.dumps(qc, indent=2, default=str))}</pre>
<h2>Differential expression</h2>
<p>{de['significant']} significant genes at alpha {de['alpha']} ({de['up']} up, {de['down']} down).</p>
{_rows_html(de['top_genes'], ['gene', 'entrez_id', 'log2_fold_change', 'padj', 'direction'])}
<h2>Enrichment</h2><p>Status {html.escape(str(enr.get('status')))} · {html.escape(str(enr.get('database')))} · {html.escape(str(enr.get('method')))}</p>
{_rows_html(enr['terms'], ['term', 'padj', 'direction'])}
{clf}
<h2>Weak-design flags</h2><ul>{flags}</ul>
{expl}
<h2>Scope limits</h2><ul>{limits}</ul>
<h2>Methods and provenance</h2>
<p>Counts from GEO (submitter supplementary raw counts or NCBI-generated beta matrix when listed);
groups suggested from metadata/LLM and confirmed by the user before analysis; DESeq2 differential
expression; GO/custom-GMT enrichment with ORA, ranked Wilcoxon or fgsea preranked GSEA as recorded;
classifier is the gated ANN+XAI engine with held-out evaluation and baselines. FASTQ/nf-core
execution is not part of this report.</p>
</body></html>"""


def render_report_pdf(payload: dict, explanation: dict | None = None) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=0.7 * inch, bottomMargin=0.7 * inch)
    styles = getSampleStyleSheet()
    title = ParagraphStyle("T", parent=styles["Title"], fontSize=16, textColor=colors.HexColor("#203C38"))
    head = ParagraphStyle("H", parent=styles["Heading2"], fontSize=12, textColor=colors.HexColor("#2C6F65"))
    body = ParagraphStyle("B", parent=styles["BodyText"], fontSize=10, leading=14)
    de = payload["differential_expression"]; enr = payload["enrichment"]
    el = [Paragraph(f"BioNexus RNA-seq report — {html.escape(str(payload['accession']))}", title),
          Paragraph(f"{html.escape(str(payload['comparison']['test_level']))} vs "
                    f"{html.escape(str(payload['comparison']['reference_level']))}", body), Spacer(1, 10),
          Paragraph("QC", head),
          Paragraph(html.escape(json.dumps(payload["qc"], default=str)), body),
          Paragraph("Differential expression (DESeq2)", head),
          Paragraph(f"{de['significant']} significant genes ({de['up']} up, {de['down']} down) "
                    f"at alpha {de['alpha']}.", body)]
    if de["top_genes"]:
        data = [["Gene", "Entrez ID", "log2FC", "padj", "Direction"]] + [
            [g["gene"], g.get("entrez_id"), g["log2_fold_change"], g["padj"], g["direction"]] for g in de["top_genes"]]
        table = Table([[str(c) if c is not None else "" for c in row] for row in data], repeatRows=1)
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D6E1D9")),
                                   ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF2ED")),
                                   ("FONTSIZE", (0, 0), (-1, -1), 8)]))
        el.append(table)
    el += [Paragraph("Enrichment", head),
           Paragraph(f"Status {html.escape(str(enr.get('status')))}; database "
                     f"{html.escape(str(enr.get('database')))}; method {html.escape(str(enr.get('method')))}.", body)]
    if enr["terms"]:
        data = [["Term", "padj", "Direction"]] + [[t["term"], t["padj"], t["direction"]] for t in enr["terms"]]
        table = Table([[str(c) if c is not None else "" for c in row] for row in data], repeatRows=1)
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D6E1D9")),
                                   ("FONTSIZE", (0, 0), (-1, -1), 8)]))
        el.append(table)
    if payload.get("classifier"):
        el += [Paragraph("Disease classifier", head),
               Paragraph(html.escape(json.dumps(payload["classifier"], default=str)[:4000]), body)]
    el.append(Paragraph("Weak-design flags", head))
    el += [Paragraph("• " + html.escape(f), body) for f in payload["weak_design_flags"]] or [Paragraph("None recorded.", body)]
    if explanation:
        el.append(Paragraph("AI interpretation (grounded, citation-validated)", head))
        el += [Paragraph(html.escape(p), body) for p in explanation.get("paragraphs", [])]
    el.append(Paragraph("Scope limits", head))
    el += [Paragraph("• " + html.escape(x), body) for x in payload["scope_limits"]]
    doc.build(el)
    return buffer.getvalue()
