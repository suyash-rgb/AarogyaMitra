"""Step 2 Cleanup: Backfill missing manufacturer & unit_count/brand_unit_price nulls
in unified_medicine_master.csv and append before/after stats to data_quality_report.md.
"""

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_unified_medicine_dataset import DATA_DIR, FILES, extract_unit_count, normalize_brand_name

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPORT_MD = BACKEND_DIR / "datasets" / "unified" / "data_quality_report.md"
MASTER_CSV = DATA_DIR / "unified_medicine_master.csv"

EXPANDED_MFR_RE = re.compile(
    r"^(?:(?:strip|bottle|tube|box|packet|jar|pack|vial)\s+of\s+\d+\s*(?:tablets?|capsules?|ml|gm|g|units?)?\s*)?"
    r"(.*?(?:Pvt\.?\s*Ltd\.?|Ltd\.?|Limited|Inc\.?|LLP|Pharmaceuticals?|Pharma|Laboratories|Labs|"
    r"Healthcare|Health\s*Care|Remedies|Formulations?|Lifesciences|Life\s*Sciences|Mediscience|"
    r"Biotech|Meditech|Therapeutics|Enterprises|Exports|Corp\.?|Corporation|India|Industries|Chem))",
    re.IGNORECASE,
)


def extract_unit_count_v2(pack_text: str) -> float:
    val = extract_unit_count(pack_text)
    if pd.notna(val):
        return val
    if not isinstance(pack_text, str) or not pack_text.strip():
        return np.nan
    s = pack_text.lower().strip()
    m = re.search(r"\b(\d+)\s*(?:kit|combipack|pack|tin|strip|box|jar|unit|piece|pcs)\b", s)
    if m and int(m.group(1)) > 0:
        return float(int(m.group(1)))
    if any(k in s for k in ("kit", "combipack", "jar", "tin", "tube", "bottle", "spray", "pen", "cartridge")):
        return 1.0
    return np.nan


def main() -> None:
    master = pd.read_csv(MASTER_CSV, low_memory=False)
    before_mfr_null = int(master["manufacturer"].isna().sum())
    before_uc_null = int(master["unit_count"].isna().sum())
    before_up_null = int(master["brand_unit_price"].isna().sum())

    # 1. Backfill manufacturer from Apollo legal_manufacturer_name
    ap = pd.read_csv(FILES["apollo"], usecols=["drug_name", "legal_manufacturer_name"], low_memory=False)
    ap["brand_name_norm"] = ap["drug_name"].map(normalize_brand_name)
    ap_mfr_map = ap.dropna(subset=["legal_manufacturer_name"]).drop_duplicates("brand_name_norm").set_index("brand_name_norm")["legal_manufacturer_name"]
    master["manufacturer"] = master["manufacturer"].fillna(master["brand_name_norm"].map(ap_mfr_map))

    # 1b. Expanded regex on apkaayush Type of Medicine for remaining null manufacturers
    still_null_mfr = master["manufacturer"].isna()
    if still_null_mfr.any():
        apk = pd.read_csv(FILES["apkaayush"], usecols=["Medicine Name", "Type of Medicine"], low_memory=False)
        apk["brand_name_norm"] = apk["Medicine Name"].map(normalize_brand_name)
        apk = apk.drop_duplicates("brand_name_norm")
        apk_type_map = apk.set_index("brand_name_norm")["Type of Medicine"]
        raw_types = master.loc[still_null_mfr, "brand_name_norm"].map(apk_type_map).fillna("").astype(str)
        parsed_mfr = [
            m.group(1).strip() if (m := EXPANDED_MFR_RE.match(t)) and m.group(1).strip() else np.nan
            for t in raw_types
        ]
        master.loc[still_null_mfr, "manufacturer"] = parsed_mfr

    # 2. Expanded unit_count & brand_unit_price
    null_uc_mask = master["unit_count"].isna()
    if null_uc_mask.any():
        master.loc[null_uc_mask, "unit_count"] = (
            master.loc[null_uc_mask, "pack_size_label"].fillna("").astype(str).map(extract_unit_count_v2)
        )

    recompute_up = (
        master["brand_unit_price"].isna()
        & master["brand_mrp"].notna() & (master["brand_mrp"] > 0)
        & master["unit_count"].notna() & (master["unit_count"] > 0)
    )
    master.loc[recompute_up, "brand_unit_price"] = (
        master.loc[recompute_up, "brand_mrp"] / master.loc[recompute_up, "unit_count"]
    ).round(4)

    recompute_sav = (
        master["savings_pct"].isna()
        & (master["match_confidence"] == "EXACT")
        & master["brand_unit_price"].notna() & (master["brand_unit_price"] > 0)
        & master["ja_unit_price"].notna() & (master["ja_unit_price"] > 0)
    )
    master.loc[recompute_sav, "savings_pct"] = (
        ((master.loc[recompute_sav, "brand_unit_price"] - master.loc[recompute_sav, "ja_unit_price"]) / master.loc[recompute_sav, "brand_unit_price"]) * 100.0
    ).round(2)

    master.to_csv(MASTER_CSV, index=False, encoding="utf-8")

    after_mfr_null = int(master["manufacturer"].isna().sum())
    after_uc_null = int(master["unit_count"].isna().sum())
    after_up_null = int(master["brand_unit_price"].isna().sum())
    total = len(master)

    append_md = "\n".join([
        "",
        "---",
        "",
        "## Step 2 — Post Manufacturer & Unit-Count Cleanup (`fix_manufacturer_and_unit_nulls.py`)",
        "",
        f"Executed on `{total:,}` rows in `unified_medicine_master.csv`:",
        "",
        "| Column | Before Nulls | Before % | After Nulls | After % | Resolved |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
        f"| `manufacturer` | {before_mfr_null:,} | {before_mfr_null/total*100:.2f}% | {after_mfr_null:,} | {after_mfr_null/total*100:.2f}% | **-{before_mfr_null - after_mfr_null:,}** |",
        f"| `unit_count` | {before_uc_null:,} | {before_uc_null/total*100:.2f}% | {after_uc_null:,} | {after_uc_null/total*100:.2f}% | **-{before_uc_null - after_uc_null:,}** |",
        f"| `brand_unit_price` | {before_up_null:,} | {before_up_null/total*100:.2f}% | {after_up_null:,} | {after_up_null/total*100:.2f}% | **-{before_up_null - after_up_null:,}** |",
        "",
    ])
    with REPORT_MD.open("a", encoding="utf-8") as f:
        f.write(append_md)

    print(f"manufacturer: {before_mfr_null:,} -> {after_mfr_null:,}")
    print(f"unit_count  : {before_uc_null:,} -> {after_uc_null:,}")
    print(f"unit_price  : {before_up_null:,} -> {after_up_null:,}")
    print(f"Appended Step 2 stats to {REPORT_MD}")


if __name__ == "__main__":
    main()
