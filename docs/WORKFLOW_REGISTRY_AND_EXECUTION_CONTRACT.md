# BioNexus workflow registry and execution contract

## Registry boundaries

BioNexus exposes two inventories:

1. Scientific tool cards (GET /api/tools) are the curated 18-tool set mapped one-to-one to feature rows in benchmark/VERIFICATION_MATRIX.json. This mapping is a release-gate contract. Adding an item requires a corresponding feature row, evidence state and tests.
2. Registered API operations (GET /api/tools/workflow-surfaces) are discovered from the running FastAPI application. They document route presence, methods, names and tags. Route registration is implementation evidence only; it does not establish that a complete workflow runs or is scientifically valid.

Use GET /api/tools/coverage to inspect both counts. Frontend pages and UI-only actions are not represented by the API route inventory and require a separate frontend route audit.

## AI provider contract

Provider candidates pair each provider's credential with its own model:
- Google Gemini: GOOGLE_API_KEY + DEFAULT_MODEL.
- Groq: GROQ_API_KEY + explicit GROQ_MODEL.
- Anthropic: ANTHROPIC_API_KEY + PRO_MODEL.

A provider is omitted unless required credentials and model configuration are present. Credentials are never returned by provider-status or tool-card endpoints. No model is routed through another provider's key. The runtime AI tool card reports configured provider/model metadata rather than hard-coding a vendor.

## Execution topology

- General durable worker: app.worker, enabled by RUN_WORKER (defaults on outside Windows). It polls Supabase-backed job tables, claims work, records heartbeats, applies concurrency limits and performs stale-job recovery.
- RNA-seq expression worker: app.rnaseq.durable, separately enabled by RUN_EXPRESSION_WORKER. It uses its own SQLite-backed queue, lease and retry contract.
- In-process workflows: pipeline-v2 and selected structure/alignment workflows may execute as application-process tasks. Their state mirror and startup reconciliation are separate from the durable worker queue.
- app.workers.pipeline_worker is a distinct dispatch implementation and must not be assumed to be the worker started by application lifespan. Trace call sites before enabling or removing it.

Application lifespan now retains the general worker task and requests cancellation during shutdown; it also signals and joins the RNA-seq worker thread. This improves lifecycle hygiene but does not make an in-process worker resilient to host termination. Production durability still depends on durable queue state, heartbeat/reclaim logic, artifact persistence and external worker deployment.

## ANN/XAI capability boundary

GET /api/ai/explainability/capabilities reports ANN and explainability methods as not implemented until model artifacts, data provenance, evaluation and method-specific tests exist. LIME, SHAP and feature importance require a registered predictive model and defined input representation. Grad-CAM is only applicable to compatible image-based convolutional models.

## Scientific validation contract

Execution, API availability, grounding, reference concordance, external benchmarking and independent scientific validation are distinct evidence levels. The verification matrix and validation claims remain authoritative. ANN/XAI has an explicit NOT_EVALUATED claim ceiling; no performance or explanation-fidelity claim is permitted before required evidence is retained.
