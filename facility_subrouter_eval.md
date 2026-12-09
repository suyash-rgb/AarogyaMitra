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
