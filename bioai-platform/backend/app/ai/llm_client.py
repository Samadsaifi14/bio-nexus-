import logging
from app.config import settings
from app.ai.prompts import get_prompt

logger = logging.getLogger(__name__)


class LLMClient:
    """Provider registry with explicit model-to-credential pairing."""

    def __init__(self):
        # Compatibility overrides for older callers/tests; None means use settings.
        self.api_key = None
        self.fallback_key = None

    def get_providers(self) -> list[dict]:
        # Read settings at call time, while honoring explicit legacy overrides.
        providers = []
        google_key = self.api_key if self.api_key is not None else settings.GOOGLE_API_KEY
        google_model = (settings.DEFAULT_MODEL or "gemini/gemini-3.6-flash").strip()
        groq_key = self.fallback_key if self.fallback_key is not None else settings.GROQ_API_KEY
        groq_model = settings.GROQ_MODEL.strip()
        anthropic_key = settings.ANTHROPIC_API_KEY
        pro_model = settings.PRO_MODEL.strip()
        if google_key:
            if "/" not in google_model:
                google_model = f"gemini/{google_model}"
            if google_model.startswith("gemini/"):
                providers.append({"model": google_model, "api_key": google_key, "name": "gemini"})
            else:
                logger.warning("Ignoring DEFAULT_MODEL because it is not a Gemini model")
        if groq_key and groq_model:
            if "/" not in groq_model:
                groq_model = f"groq/{groq_model}"
            if groq_model.startswith("groq/"):
                providers.append({"model": groq_model, "api_key": groq_key, "name": "groq"})
            else:
                logger.warning("Ignoring GROQ_MODEL because it is not a Groq model")
        if anthropic_key and pro_model:
            model = pro_model if pro_model.startswith("anthropic/") else f"anthropic/{pro_model}"
            providers.append({"model": model, "api_key": anthropic_key, "name": "anthropic"})
        return providers

    def get_all_candidates(self) -> list[dict]:
        """Return only configured provider/model/credential combinations."""
        return self.get_providers()

    def has_api_key(self) -> bool:
        return bool(self.get_providers())

    def get_provider_status(self) -> dict:
        """Return safe provider metadata; never expose credentials."""
        providers = [{"name": p["name"], "model": p["model"]} for p in self.get_providers()]
        return {"available": bool(providers), "primary": providers[0]["name"] if providers else None, "providers": providers}

    def build_prompt(self, pipeline_type: str, context: dict) -> str:
        template = get_prompt(pipeline_type)
        blast = context.get("blast", {})
        top = blast.get("top_hit", {})
        uniprot = context.get("uniprot", {}) or {}
        af = context.get("alphafold", {}) or {}

        values = {
            "blast_count": blast.get("count", 0),
            "top_hit_accession": top.get("accession", "N/A"),
            "top_hit_description": top.get("description", "N/A"),
            "top_hit_evalue": top.get("evalue", "N/A"),
            "top_hit_identity_pct": top.get("identity_pct", "N/A"),
            "top_hit_bit_score": top.get("bit_score", "N/A"),
            "uniprot_name": uniprot.get("full_name", "N/A"),
            "uniprot_organism": uniprot.get("organism", "N/A"),
            "uniprot_genes": ", ".join(uniprot.get("gene_names", []) or []) or "N/A",
            "uniprot_functions": "; ".join(uniprot.get("functions", []) or []) or "N/A",
            "uniprot_locations": "; ".join(uniprot.get("subcellular_locations", []) or []) or "N/A",
            "uniprot_keywords": ", ".join(uniprot.get("keywords", []) or []) or "N/A",
            "uniprot_go_terms": ", ".join(uniprot.get("go_terms", []) or []) or "N/A",
            "uniprot_features": "; ".join(
                f"{f.get('type', '')}: {f.get('description', '')}" for f in (uniprot.get("features", []) or [])
            ) or "N/A",
            "alphafold_available": "Yes" if af.get("structure_available") else "No",
            "alphafold_confidence": af.get("confidence", "N/A"),
        }

        # Live API text (BLAST descriptions, UniProt functions…) can contain
        # { or } characters, which str.format() would try to interpret as
        # placeholders and crash the prompt build. Escape them in every value.
        escaped = {k: _format_safe(v) for k, v in values.items()}
        try:
            return template.format(**escaped)
        except Exception as e:  # last-resort: never let prompt build break the pipeline
            logger.warning("Prompt template %s failed to fill (%s); using fallback prompt", pipeline_type, e)
            return (
                f"Analyze this protein. BLAST top hit: {values['top_hit_description']} "
                f"(E-value {values['top_hit_evalue']}, identity {values['top_hit_identity_pct']}%). "
                f"UniProt: {values['uniprot_name']} from {values['uniprot_organism']}. "
                f"Functions: {values['uniprot_functions']}."
            )


def _format_safe(value) -> str:
    """Escape braces so API-returned text cannot corrupt a str.format() template."""
    return str(value).replace("{", "{{").replace("}", "}}")


llm_client = LLMClient()
