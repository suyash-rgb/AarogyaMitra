# Issue #39 — Romanized Indic LID Benchmark (`GlotLID`, `lid-lite-608`, `IndicLID-FTR`, `bhasha-lid-indic`)

**Branch:** `romanized-lid-GlotLID-test`  
**Scripts:**
- `fastapi_backend/scripts/benchmark_romanized_lid.py` (`GlotLID v4 small`, `olaverse/lid-lite-608`, `ai4bharat/IndicLID-FTR`)
- `fastapi_backend/scripts/benchmark_bhasha_lid.py` (`LatentAILabs/bhasha-lid-indic` via official `lid_wrapper.LID`)

**Dataset:** 28 representative queries across 4 categories (`English + Indian Terms`, `Hinglish / Hindi-Latin`, `Other Romanized Indic`, `Short / Ambiguous`).

## 4-Model Comparison Results

| Model | Size | Avg CPU Latency | English + Indian Terms | Hinglish | Other Romanized Indic | Short / Ambiguous | Overall |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`LatentAILabs/bhasha-lid-indic`** | `1,058.5 MB` | `73.91 ms` | **8/8 (100%)** | **8/8 (100%)** | **8/8 (100%)** | **2/4** | **26/28 (92.9%)** |
| **`olaverse/lid-lite-608`** | `35.5 MB` | `0.118 ms` | 4/8 | 6/8 *(8/8 w/ `hif`)* | **8/8 (100%)** | **2/4** | **20/28 (71.4%)** |
| **`AI4Bharat IndicLID-FTR`** | `269.3 MB` | `0.016 ms` | 7/8 | 2/8 | 5/8 *(6/8 w/ `ori`)* | 1/4 | **15/28 (53.6%)** |
| **`GlotLID v4 small`** | `124.6 MB` | `0.060 ms` | 7/8 | 1/8 | 0/8 | 1/4 | **9/28 (32.1%)** |

## Key Findings

1. **`LatentAILabs/bhasha-lid-indic` (`26/28 = 92.9%`) is the clear accuracy winner:**
   - **Zero false positives on English + Indian terms (`8/8`):** `"PMJAY"`, `"Jan Aushadhi Kendra"`, `"Dolo 650"`, `"Ayushman Bharat"`, `"ABHA"`, and `"Severe chest pain..."` all scored `1.0` `eng_Latn`.
   - **100% on Hinglish & code-mixed (`8/8`):** Even `"bhai ko chest pain ho raha hai"` and `"dolo 650 ke saste generic dawai kahan milegi"` were tagged cleanly as `hi` + `en` code-mixed (`main='hi'`).
   - **Only 2 misses (2-word inputs):** `"chest pain"` (`50% en / 50% or`) and `"namaste"` (tagged as `mar_Latn`, still Devanagari-family).
2. **`olaverse/lid-lite-608` (`20/28 = 71.4%`, `35.5 MB`)** is the best ultra-lightweight fastText option (`16/16` on Romanized Indic when `hin_Latn`/`urd_Latn`/`hif_Latn` are merged), but has English false positives (`4/8`) without an English guard.
3. **`AI4Bharat IndicLID-FTR` (`15/28 = 53.6%`, `269.3 MB`)** handled English (`7/8`), but misclassified casual Hinglish (`2/8`) into neighboring languages (`snd_Latn`, `nep_Latn`, `kan_Latn`) due to n-gram overlap without Transformer context.
4. **`GlotLID v4 small` (`9/28 = 32.1%`, `124.6 MB`)** scatters Romanized Indic across 2,000+ low-resource labels (`1/16`).
