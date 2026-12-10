# `FACILITY_LOCATOR` Sub-Router Evaluation Report

## Overview
- **Goal:** Split `FACILITY_LOCATOR` queries into `JAN_AUSHADHI_KENDRA` vs. `GOVT_HOSPITALS` without altering the 6-class `LayaService` (`ModernBERT-large` 395M ONNX) model.
- **Architecture:** `FastEmbed` (`BAAI/bge-small-en-v1.5`, 384-dim, already loaded for RAG) + `LogisticRegression` (`C=2.0`).
- **Artifact:** `fastapi_backend/models/facility_subrouter.joblib` (`2.5 KB`).
- **Training Dataset:** `facility_subrouter_balanced_400.csv` (`400` unique English queries: `200` `JAN_AUSHADHI_KENDRA` + `200` `GOVT_HOSPITALS`).

## Cross-Validation & Holdout Results

| Metric | Score | Details |
| :--- | :--- | :--- |
| **5-Fold Stratified CV** | **`99.50%`** (`± 0.61%`) | Folds: `[1.0, 1.0, 0.9875, 1.0, 0.9875]` |
| **80/20 Holdout (`n=80`)** | **`98.75%`** | `GOVT_HOSPITALS` F1: `0.9877`, `JAN_AUSHADHI_KENDRA` F1: `0.9873` |
| **Confusion Matrix** | `[[40, 0], [1, 39]]` | Rows=true, Cols=pred (`GOVT_HOSPITALS`, `JAN_AUSHADHI_KENDRA`) |

## Unseen Test Suite (`14 / 14` — `100.0%`, `28.55 ms/query` avg)

| Status | Expected | Predicted | Confidence | Query |
| :--- | :--- | :--- | :--- | :--- |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.905` | Where is the nearest Jan Aushadhi Kendra in Indore? |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.707` | PMBJK store near PIN 452001 |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.896` | Where can I buy cheap generic paracetamol tablets near me? |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.551` | Affordable government medical shop for diabetes and BP medicines nearby |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.755` | My father needs low cost insulin, which pharmacy near bus stand has it? |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.628` | Generic medicine store inside the district hospital complex |
| PASS | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `0.917` | Where can I get Dolo 650 generic substitute at low price? |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.939` | Nearest government hospital with 24x7 emergency trauma care |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.693` | Where is the closest Primary Health Center in Sehore district? |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.956` | Find a CHC near me with maternity ward and delivery facility |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.757` | Which government hospital near Bhopal accepts Ayushman Bharat card for eye surgery? |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.887` | Nearest blood bank with O negative blood available |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.895` | Free government diagnostic lab for blood test near civil lines |
| PASS | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `0.801` | Doctor consultation at government civil hospital near railway station |

## Model Selection Benchmark: `FastEmbed + LogisticRegression` vs. Fine-Tuned `ModernBERT-base`

To validate the lightweight sub-router choice against a full fine-tuned transformer encoder, both approaches were benchmarked in [notebooks/facility_subrouter_benchmark.ipynb](notebooks/facility_subrouter_benchmark.ipynb) on the exact same 80/20 stratified split (`n=400`; `320` train / `80` test).

### Side-by-Side Comparison

| Model | Holdout Accuracy | Macro F1 | Footprint | Inference Latency |
| :--- | :--- | :--- | :--- | :--- |
| **`FastEmbed (bge-small-en-v1.5) + LogisticRegression`** | `0.9875` | `0.9875` | **`3.8 KB`** (reuses RAG FastEmbed) | `0.01 ms/query` (classifier head) |
| **Fine-Tuned `answerdotai/ModernBERT-base`** | `1.0000` | `1.0000` | `~590 MB` (standalone encoder) | `4.92 ms/query` (Kaggle GPU) |

### Generalization & Overfitting Analysis

Although `ModernBERT-base` achieved `1.0000` on the in-distribution holdout split, its training dynamics and unseen-query behavior revealed clear overfitting on `320` training samples:
- **Loss Divergence:** Training loss collapsed to `0.000026`–`0.000035` by Epochs 4–5 while validation loss climbed (`0.000612` → `0.015987` → `0.024268`) and Epoch 5 validation accuracy dipped to `0.9875`.
- **Unseen Query Failures (`ModernBERT-base` `3/5` vs. `LogReg` `5/5`):**

| Query | Expected | `FastEmbed + LogReg` | `ModernBERT-base` |
| :--- | :--- | :--- | :--- |
| Where is the nearest Jan Aushadhi Kendra in Indore? | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` |
| Where is a cheap generic medical store near me? | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `GOVT_HOSPITALS` (Misclassified) |
| Generic medicine store inside the district hospital complex | `JAN_AUSHADHI_KENDRA` | `JAN_AUSHADHI_KENDRA` | `GOVT_HOSPITALS` (Misclassified) |
| Nearest government hospital with 24x7 emergency trauma care | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` |
| Find a CHC near me with maternity ward and delivery facility | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` | `GOVT_HOSPITALS` |

### Justification for Production Selection
1. **Better Compositional Generalization:** Frozen `BAAI/bge-small-en-v1.5` embeddings preserve semantic intent on paraphrased or compositional queries (e.g., `"cheap generic medical store"`, `"Generic medicine store inside the district hospital complex"`), whereas fine-tuning a ~149M-parameter encoder on `320` rows over-indexes on surface tokens (`"medical"`, `"district hospital"`).
2. **Zero Extra Memory Budget:** The `LogisticRegression` head adds only `~2.5–3.8 KB` and reuses the `FastEmbed` model already loaded in memory for RAG, avoiding a second `~590 MB` transformer on CPU.
3. **Isolated Modularity:** Keeps the primary 6-class `LayaService` (`ModernBERT-large`) unchanged while routing `FACILITY_LOCATOR` cleanly to PostgreSQL hospital vs. Jan Aushadhi Kendra queries.

