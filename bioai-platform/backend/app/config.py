import os
from dotenv import load_dotenv, dotenv_values

# Load from .env.deploy first, then .env, then env vars
_env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env.deploy")
if os.path.exists(_env_path):
    load_dotenv(_env_path)
    _env_file = dotenv_values(_env_path)
else:
    load_dotenv()
    _env_file = dotenv_values()
_env_supabase_url = _env_file.get("SUPABASE_URL")
_env_supabase_key = _env_file.get("SUPABASE_SERVICE_ROLE_KEY")


def _csv_env(name: str, default: str) -> tuple[str, ...]:
    raw = os.getenv(name, default)
    return tuple(item.strip().rstrip("/") for item in raw.split(",") if item.strip())


class Settings:
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "")
    GOOGLE_API_KEY: str = os.getenv("GOOGLE_API_KEY", "")
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379")
    SUPABASE_URL: str = _env_supabase_url or os.getenv("SUPABASE_URL", "")
    SUPABASE_SERVICE_ROLE_KEY: str = _env_supabase_key or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    CELERY_BROKER_URL: str = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/1")
    CELERY_RESULT_BACKEND: str = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/2")
    BIONEXUS_BLAST_DB_ROOT: str = os.getenv("BIONEXUS_BLAST_DB_ROOT", "")
    BIONEXUS_BLAST_THREADS: str = os.getenv("BIONEXUS_BLAST_THREADS", "2")
    EBI_BASE_URL: str = "https://www.ebi.ac.uk/Tools/services/rest/ncbiblast"
    UNIPROT_BASE_URL: str = "https://rest.uniprot.org/uniprotkb"
    ALPHAFOLD_DB_URL: str = "https://alphafold.ebi.ac.uk/api/prediction"
    DAILY_LIMIT: int = 50
    DEFAULT_MODEL: str = os.getenv("DEFAULT_MODEL", "gemini/gemini-3.6-flash")
    PRO_MODEL: str = os.getenv("PRO_MODEL", "claude-sonnet-4-20250514")
    NCBI_EMAIL: str = os.getenv("NCBI_EMAIL", "bioflow@example.com")
    NCBI_API_KEY: str = os.getenv("NCBI_API_KEY", "")
    DEMO_MODE: bool = os.getenv("DEMO_MODE", "false").lower() in ("true", "1", "yes")

    # Exact origins only. CORS_ORIGIN remains for backwards compatibility; the
    # comma-separated CORS_ORIGINS variable is preferred for deployments with
    # more than one trusted frontend. When CORS_ORIGINS is not set, CORS_ORIGIN
    # (the single-origin deployment setting) controls the middleware so the
    # deployed origin is not silently shadowed by the local default list.
    _cors_origin = os.getenv("CORS_ORIGIN", "https://bio-nexus-ebon.vercel.app").rstrip("/")
    CORS_ORIGIN: str = _cors_origin
    _cors_origins_raw = os.getenv("CORS_ORIGINS")
    if _cors_origins_raw:
        CORS_ORIGINS: tuple[str, ...] = _csv_env("CORS_ORIGINS", "")
    else:
        CORS_ORIGINS: tuple[str, ...] = (_cors_origin,)

    SENTRY_DSN: str = os.getenv("SENTRY_DSN", "")
    NGS_CLINICAL_EVIDENCE_HMAC_KEY: str = os.getenv("NGS_CLINICAL_EVIDENCE_HMAC_KEY", "")
    # Ed25519 asymmetric signing keys for independently verifiable NGS clinical
    # evidence signatures. Base64-encoded raw 32-byte Ed25519 seed (private) and
    # 32-byte public key. When both are configured, evidence signatures are
    # verified with Ed25519 instead of HMAC-SHA256.
    NGS_CLINICAL_EVIDENCE_ED25519_PRIVATE_KEY: str = os.getenv("NGS_CLINICAL_EVIDENCE_ED25519_PRIVATE_KEY", "")
    NGS_CLINICAL_EVIDENCE_ED25519_PUBLIC_KEY: str = os.getenv("NGS_CLINICAL_EVIDENCE_ED25519_PUBLIC_KEY", "")
    NGS_LOCAL_EXECUTION_ENABLED: bool = os.getenv("NGS_LOCAL_EXECUTION_ENABLED", "false").lower() in ("true", "1", "yes")
    NGS_SLURM_EXECUTION_ENABLED: bool = os.getenv("NGS_SLURM_EXECUTION_ENABLED", "false").lower() in ("true", "1", "yes")
    NGS_AWS_BATCH_EXECUTION_ENABLED: bool = os.getenv("NGS_AWS_BATCH_EXECUTION_ENABLED", "false").lower() in ("true", "1", "yes")
    NGS_RUN_ROOT: str = os.getenv("NGS_RUN_ROOT", "/tmp/bionexus-ngs-runs")
    # Hard deadline for a single in-app Nextflow execution. The worker stops the
    # container when it is exceeded and the status endpoint reconciles any run
    # whose worker disappeared, so a stuck workflow can never stay RUNNING forever.
    NGS_NEXTFLOW_TIMEOUT_SECONDS: int = max(1, int(os.getenv("NGS_NEXTFLOW_TIMEOUT_SECONDS", "1800")))

    # Server-local exploratory FASTQ import is intentionally sandboxed. A user
    # supplied path must resolve below this root; arbitrary filesystem reads are
    # never accepted by the NGS preview API.
    NGS_INPUT_ROOT: str = os.getenv("NGS_INPUT_ROOT", "/data")

    NGS_AWS_REGION: str = os.getenv("NGS_AWS_REGION", "")
    NGS_AWS_BATCH_JOB_QUEUE: str = os.getenv("NGS_AWS_BATCH_JOB_QUEUE", "")
    NGS_AWS_BATCH_JOB_DEFINITION: str = os.getenv("NGS_AWS_BATCH_JOB_DEFINITION", "")


settings = Settings()
