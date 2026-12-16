# ANN + Explainable AI (XAI) engine

BioNexus now has a gated artificial neural network (ANN) classifier with
explainable-AI outputs for **user-supplied labelled tabular data**. XAI here
means *explainable artificial intelligence* — methods that show what a trained
model used — not any external AI company or model.

- Engine: `bioai-platform/backend/app/science/ann_xai.py` (NumPy only; no new
  heavy dependency)
- Endpoint: `POST /api/ann-xai/classify`
- Tests: `bioai-platform/backend/tests/test_ann_xai.py`

## When to use it

Use it when a workflow already produces a labelled feature matrix, for example:

- RNA-seq: samples × genes/features with a condition label per sample.
- ADMET/cheminformatics: compounds × descriptors with a *measured* endpoint
  label per compound.
- Any other BioNexus tool output that can be arranged as samples × numeric
  features with known class labels.

Do **not** use it to invent labels. In particular, the existing ADMET tool
remains RDKit descriptors plus rule/empirical models (BOILED-Egg, ESOL,
Lipinski/Veber-type filters); it is not an ANN, and no ANN ADMET claim should
be made until a curated, provenance-tracked labelled dataset with
scaffold-aware splitting is added. Likewise, variant prioritisation remains a
transparent rule-based evidence chain, not an ML model.

## Request shape

```json
{
  "features": [[0.12, -1.03], [1.44, 0.87]],
  "labels": ["control", "case"],
  "feature_names": ["GENE_A", "GENE_B"],
  "sample_ids": ["S1", "S2"],
  "seed": 42,
  "hidden_units": 32,
  "max_features": 200
}
```

(The example above is shape-only; a real run needs enough samples per class —
see gates below.)

## Scientific-validity gates (enforced in code)

- **Minimum data:** at least 2 classes and at least 10 samples in *every*
  class, so a stratified held-out test set and stratified cross-validation
  are both possible. Smaller inputs are refused with a `FAILED`
  ScientificResult (HTTP 422) and a structured reason — the engine never
  trains on tiny data and presents confident results. Classes under 20
  samples run with an explicit small-sample warning (`DEGRADED` status).
- **No leakage:** zero-variance removal, univariate (ANOVA F) feature
  selection and standardisation are fitted on training rows only, inside each
  cross-validation fold. Early stopping uses an internal validation split
  carved from training rows. The held-out test set is used only for final
  metrics and permutation importance.
- **Non-finite values:** NaN/Infinity inputs are rejected, not silently
  imputed, per `SCIENTIFIC_RESULTS_STANDARD.md`. Clean or explicitly impute
  upstream and record how.
- **Baselines:** majority-class and nearest-centroid baselines are evaluated
  on the same held-out test set (centroid also cross-validated). The result
  states explicitly whether the ANN beat the best baseline on balanced
  accuracy; if it did not, the run is `DEGRADED` and says to prefer the
  simpler model.
- **Metrics:** balanced accuracy, macro F1, per-class precision/recall/F1,
  confusion matrix, log loss, and ROC-AUC (binary, or macro one-vs-rest)
  when defined — on held-out data, plus cross-validation mean ± SD.
- **Reproducibility:** fixed seed for splits, initialisation and
  permutations; identical inputs and seed reproduce identical predictions.
- **Input limits:** at most 2,000 samples, 20,000 features and 2,000,000
  cells per run.

## Model

A tanh multilayer perceptron trained with full-batch Adam, class-weighted
cross-entropy (class-imbalance handling), L2 regularisation and early
stopping. The result records the architecture, parameters, epochs run and
best epoch. A numerical gradient-check test verifies backpropagation.

## Explanations

- **Global — permutation importance** on the *held-out* test set: each
  selected feature is shuffled repeatedly (10 repeats) and the drop in
  balanced accuracy is reported as mean ± SD. Only features selected during
  training can influence the model; unselected features are counted and
  reported, never silently assigned importance.
- **Local — integrated gradients** per held-out sample: analytic gradients
  integrated (trapezoidal rule, 50 steps) from a stated baseline
  (training-set feature medians) to the sample, attributing the
  predicted-class logit. The completeness check (attribution sum vs
  output difference from baseline) is reported per sample and as a maximum
  absolute delta.

### Explanation limitations (also returned in every result)

- Explanations describe what the model used, not causal or biological
  mechanisms.
- Correlated features share attribution credit; permutation importance
  understates correlated features.
- Integrated gradients depend on the baseline choice.
- Performance and explanations are only as trustworthy as the supplied
  labels; external/biological validation is `NOT_EVALUATED`.

## Status semantics

- `VALID` — the method executed, gates passed, no scientific warnings.
- `DEGRADED` — executed with warnings (small classes, more features than
  samples, ANN not beating baselines, constant features excluded, or
  approximate attributions). Warnings are listed in the result.
- `FAILED` — a gate refused the run; no model was trained and no metrics or
  explanations were constructed.

Evidence class: *Evidence-backed inference*. `VALID` means the computation
and its internal validation checks passed; it does not mean the model is
biologically or clinically validated.

## Citations

- Sundararajan M, Taly A, Yan Q. Axiomatic Attribution for Deep Networks.
  *Proc. ICML* (PMLR 70), 2017, 3319–3328. doi:10.48550/arXiv.1703.01365
- Breiman L. Random Forests. *Machine Learning* 45, 2001, 5–32.
  doi:10.1023/A:1010933404324 (permutation importance)
- Fisher A, Rudin C, Dominici F. All Models are Wrong, but Many are Useful.
  *JMLR* 20(177), 2019, 1–81. doi:10.48550/arXiv.1801.01489

## Not yet done (explicit non-claims / follow-ups)

- No frontend wiring yet; the endpoint returns structured JSON suitable for it.
- No curated ADMET training dataset, so no ANN ADMET endpoint or claim.
- No pretrained model is shipped; every run trains on the data supplied in
  that request and reports its own held-out performance.
- Synthetic datasets in the tests verify software correctness only; they are
  not biological validation.
