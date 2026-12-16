"""Phase 4 Verification & Data Quality Report for AarogyaMitra Unified Medicine Datasets."""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BACKEND_DIR = Path(__file__).resolve().parents[2]
PIPELINE_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"
UNIFIED_DIR = BACKEND_DIR / "datasets" / "unified"
UNIFIED_DIR.mkdir(parents=True, exist_ok=True)

MASTER_CSV = PIPELINE_DIR / "unified_medicine_master.csv"
KB_CSV = PIPELINE_DIR / "unified_salts_kb.csv"
KB_JSONL = PIPELINE_DIR / "unified_salts_kb.jsonl"
STATS_JSON = PIPELINE_DIR / "etl_pre_imputation_stats.json"
REPORT_MD = UNIFIED_DIR / "data_quality_report.md"


def main() -> None:
    print("Loading generated unified datasets...")
    master = pd.read_csv(MASTER_CSV, low_memory=False)
    kb = pd.read_csv(KB_CSV, low_memory=False)
    stats = json.loads(STATS_JSON.read_text(encoding="utf-8"))

    # 1. Sanity Assertions
    dup_salts = int(kb["canonical_salt_key"].duplicated().sum())
    assert dup_salts == 0, f"Found {dup_salts} duplicate canonical_salt_key rows in unified_salts_kb!"
    print(f"[PASS] 0 duplicate canonical_salt_key rows in unified_salts_kb ({len(kb):,} unique salts)")

    # Verify JSONL line count matches CSV
    with KB_JSONL.open("r", encoding="utf-8") as f:
        jsonl_count = sum(1 for _ in f)
    assert jsonl_count == len(kb), f"JSONL count ({jsonl_count}) != CSV count ({len(kb)})"
    print(f"[PASS] unified_salts_kb.jsonl row count matches CSV ({jsonl_count:,})")

    # Verify savings_pct bounds
    exact_priced = master[
        (master["match_confidence"] == "EXACT")
        & master["brand_unit_price"].notna() & (master["brand_unit_price"] > 0)
        & master["ja_unit_price"].notna() & (master["ja_unit_price"] > 0)
    ]
    assert exact_priced["savings_pct"].notna().all(), "Found NaN savings_pct on EXACT priced matches!"
    assert np.isfinite(exact_priced["savings_pct"]).all(), "Found inf savings_pct on EXACT priced matches!"
    min_sav = float(exact_priced["savings_pct"].min())
    max_sav = float(exact_priced["savings_pct"].max())
    outliers = exact_priced[(exact_priced["savings_pct"] < -200) | (exact_priced["savings_pct"] > 99.9)]
    print(
        f"[INFO] EXACT priced matches: {len(exact_priced):,} | savings_pct range=[{min_sav:.2f}, {max_sav:.2f}] | "
        f"outside [-200, 99.9]: {len(outliers)}"
    )
    if len(outliers) > 0:
        print(outliers[["brand_name", "pack_size_label", "unit_count", "brand_mrp", "brand_unit_price", "jan_aushadhi_code", "jan_aushadhi_mrp", "ja_unit_price", "savings_pct"]].head(10).to_string())

    # 2. Compute complete per-column null report on final datasets
    master_nulls = []
    for col in master.columns:
        null_cnt = int(master[col].isna().sum())
        blank_cnt = int((master[col].fillna("").astype(str).str.strip() == "").sum())
        master_nulls.append((col, null_cnt, round(null_cnt / len(master) * 100, 2), blank_cnt, round(blank_cnt / len(master) * 100, 2)))

    kb_nulls = []
    for col in kb.columns:
        null_cnt = int(kb[col].isna().sum())
        blank_cnt = int((kb[col].fillna("").astype(str).str.strip() == "").sum())
        kb_nulls.append((col, null_cnt, round(null_cnt / len(kb) * 100, 2), blank_cnt, round(blank_cnt / len(kb) * 100, 2)))

    pre_ju = stats.get("junioralive_null_pct", {})
    post_coal = stats.get("post_coalesce_null_pct", {})
    post_imp = stats.get("post_imputation_null_pct", {})

    lines = [
        "# AarogyaMitra Unified Medicine ETL — Data Quality & Null Report",
        "",
        f"- **Brand Master Rows (`unified_medicine_master.csv`):** `{len(master):,}`",
        f"- **Unique Salts KB (`unified_salts_kb.csv` / `.jsonl` / `.xlsx`):** `{len(kb):,}`",
        f"- **Duplicate `canonical_salt_key` in KB:** `{dup_salts}`",
        f"- **PMBI Match Breakdown:** `{stats.get('pmbi_match_breakdown', {})}`",
        f"- **EXACT Priced Matches (`savings_pct` computed):** `{len(exact_priced):,}` (range `{min_sav:.2f}%` to `{max_sav:.2f}%`)",
        "",
        "## Before vs. After Null Percentage (Key Enriched Fields)",
        "",
        "| Field | Raw (`junioralive`) | After Brand Coalescing | After Salt-Level Imputation |",
        "| :--- | ---: | ---: | ---: |",
        f"| `brand_mrp` *(zero synthetic imputation)* | {pre_ju.get('brand_mrp', 'N/A')}% | {post_coal.get('brand_mrp', 'N/A')}% | {post_imp.get('brand_mrp', 'N/A')}% |",
        f"| `medicine_desc` | {pre_ju.get('medicine_desc', 'N/A')}% | {post_coal.get('medicine_desc', 'N/A')}% | {post_imp.get('medicine_desc', 'N/A')}% |",
        f"| `side_effects` | {pre_ju.get('side_effects', 'N/A')}% | {post_coal.get('side_effects', 'N/A')}% | {post_imp.get('side_effects', 'N/A')}% |",
        f"| `drug_interactions` | {pre_ju.get('drug_interactions', 'N/A')}% | {post_coal.get('drug_interactions', 'N/A')}% | {post_imp.get('drug_interactions', 'N/A')}% |",
        f"| `therapeutic_class` | 100.0% | {post_coal.get('therapeutic_class', 'N/A')}% | {post_imp.get('therapeutic_class', 'N/A')}% |",
        "",
        "## Full Column Null Audit — `unified_medicine_master.csv`",
        "",
        "| Column | Null Rows | Null % | Blank-or-Null Rows | Blank-or-Null % |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for col, nc, npct, bc, bpct in master_nulls:
        lines.append(f"| `{col}` | {nc:,} | {npct:.2f}% | {bc:,} | {bpct:.2f}% |")

    lines += [
        "",
        "## Full Column Null Audit — `unified_salts_kb.csv`",
        "",
        "| Column | Null Rows | Null % | Blank-or-Null Rows | Blank-or-Null % |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for col, nc, npct, bc, bpct in kb_nulls:
        lines.append(f"| `{col}` | {nc:,} | {npct:.2f}% | {bc:,} | {bpct:.2f}% |")

    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nSaved Data Quality Report -> {REPORT_MD}")

    # 3. Print 5 Benchmark Indian Brands
    print("\n=== 5 Benchmark Indian Brands Verification ===")
    queries = [
        ("Dolo 650", r"^dolo[- ]?650\b"),
        ("Telma 40", r"^telma[- ]?40\b"),
        ("Glycomet 500", r"^glycomet[- ]?500\b"),
        ("Augmentin 625", r"^augmentin[- ]?625\b"),
        ("Combiflam", r"^combiflam\b"),
    ]
    cols_show = [
        "brand_name", "brand_mrp", "unit_count", "brand_unit_price",
        "canonical_salt_key", "jan_aushadhi_code", "ja_unit_price",
        "match_confidence", "savings_pct", "contains_paracetamol",
        "available_at_primary_phc", "schedule_class",
    ]
    for label, pat in queries:
        hits = master[master["brand_name"].astype(str).str.contains(pat, case=False, regex=True)]
        print(f"\n--- {label} (matches: {len(hits)}) ---")
        if len(hits) > 0:
            print(hits.sort_values("match_confidence").head(3)[cols_show].to_string(index=False))


if __name__ == "__main__":
    main()
