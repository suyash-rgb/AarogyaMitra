# Issue #39 — Romanized Indic LID Benchmark: `GlotLID v4 small` vs `olaverse/lid-lite-608`

**Branch:** `romanized-lid-GlotLID-test`  
**Script:** `fastapi_backend/scripts/benchmark_romanized_lid.py`  
**Dataset:** 28 representative queries across 4 categories (`English + Indian Terms`, `Hinglish / Hindi-Latin`, `Other Romanized Indic`, `Short / Ambiguous`).

## Summary Results

| Model | Artifact & Size | Avg Latency | English + Indian Terms | Hinglish | Other Romanized Indic | Short / Ambiguous | Overall |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`cis-lmu/glotlid`** | `model_v4_small.bin` (`124.6 MB`) | `0.091 ms/q` | **7/8** | 1/8 | 0/8 | 1/4 | **9/28 (32.1%)** |
| **`olaverse/lid-lite-608`** | `model.ftz` (`35.5 MB`) | `0.297 ms/q` | 4/8 | **6/8** *(8/8 if `hif_Latn` merged)* | **8/8 (100%)** | **2/4** | **20/28 (71.4%)** |

## Key Findings

1. **`GlotLID v4 small` scatters Romanized Indic across 2,000+ labels (`1/16`):**
   - Because `model_v4_small.bin` predicts across 2,000+ languages, casual Hinglish and Romanized Schedule-8 queries fall into obscure low-resource labels (`rhg_Latn`, `tlm_Latn`, `czt_Latn`, `roo_Latn`, `mse_Latn`, `njn_Latn`) with low confidence (`0.036–0.276`).
   - However, it kept **7/8** pure English queries (with Indian proper nouns/drug names) as `eng_Latn`.
2. **`lid-lite-608` excels at Romanized Indic (`16/16` when `hin_Latn` / `urd_Latn` / `hif_Latn` are merged):**
   - Scored **8/8 (`0.950–1.000` confidence)** on Bengali, Tamil, Marathi, Telugu, Gujarati, Punjabi, Malayalam, and Odia Romanized sentences.
   - All 8 Hinglish queries predicted `hin_Latn`, `urd_Latn`, or `hif_Latn` (Fiji Hindi).
3. **English False-Positive Risk in `lid-lite-608` (`4/8` on English):**
   - Misclassified `"Severe chest pain and difficulty breathing right now"` as `tel_Latn (0.528)`, `"chest pain"` as `tel_Latn (0.973)`, `"hello"` as `mal_Latn (0.938)`, and `"Check my ABHA health ID registration status"` as `hif_Latn (0.373)`.

## Next Step
Benchmark **`altslate/indic-chat-lid-small`** (and/or a `lid-lite-608` + English-guard ensemble) on the same 28 queries to eliminate English false positives before wiring into `detect_indic_language()` (`fastapi_backend/app/utils/language.py`).
