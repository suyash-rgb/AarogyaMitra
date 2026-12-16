"""Audit all raw datasets for richer medicine_desc values and replace robotic 1-line stubs
or nulls in unified_medicine_master.csv wherever a richer exact brand or exact salt
description exists locally.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_unified_medicine_dataset import DATA_DIR, FILES, normalize_brand_name, parse_1mg_composition

MASTER_CSV = DATA_DIR / "unified_medicine_master.csv"
KB_CSV = DATA_DIR / "unified_salts_kb.csv"


def classify_desc(series: pd.Series) -> dict:
    s = series.fillna("").astype(str).str.strip()
    is_null = s == ""
    is_robotic = (~is_null) & s.str.startswith("This medicine is used for")
    is_rich = (~is_null) & (~is_robotic) & (s.str.len() > 200)
    is_short_other = (~is_null) & (~is_robotic) & (s.str.len() <= 200)
    return {
        "rich_gt_200": int(is_rich.sum()),
        "short_non_robotic": int(is_short_other.sum()),
        "robotic_use_stub": int(is_robotic.sum()),
        "null": int(is_null.sum()),
    }


def main() -> None:
    master = pd.read_csv(MASTER_CSV, low_memory=False)
    print(f"Loaded unified_medicine_master.csv: {len(master):,} rows")
    before = classify_desc(master["medicine_desc"])
    print("BEFORE:", before)

    # 1. Check updated_indian_medicine_data.csv (the ONLY raw CSV with a medicine_desc column)
    ju = pd.read_csv(
        FILES["junioralive"],
        usecols=["name", "short_composition1", "short_composition2", "medicine_desc"],
        low_memory=False,
    )
    ju_valid = ju[ju["medicine_desc"].notna() & (ju["medicine_desc"].astype(str).str.strip() != "")].copy()
    print(f"\nRaw junioralive rows with non-null medicine_desc: {len(ju_valid):,} / {len(ju):,}")

    ju_valid["brand_name_norm"] = ju_valid["name"].map(normalize_brand_name)
    ju_valid["raw_comp"] = np.where(
        ju_valid["short_composition2"].notna() & (ju_valid["short_composition2"].astype(str).str.strip() != ""),
        ju_valid["short_composition1"].fillna("") + " + " + ju_valid["short_composition2"].fillna(""),
        ju_valid["short_composition1"].fillna(""),
    )
    ju_valid["canonical_salt_key"] = [parse_1mg_composition(c)[0] for c in ju_valid["raw_comp"]]
    ju_valid["_len"] = ju_valid["medicine_desc"].astype(str).str.len()

    brand_best = (
        ju_valid.sort_values("_len", ascending=False)
        .drop_duplicates("brand_name_norm", keep="first")
        .set_index("brand_name_norm")["medicine_desc"]
        .to_dict()
    )
    salt_best = (
        ju_valid[ju_valid["canonical_salt_key"] != ""]
        .sort_values("_len", ascending=False)
        .drop_duplicates("canonical_salt_key", keep="first")
        .set_index("canonical_salt_key")["medicine_desc"]
        .to_dict()
    )

    # Replace null or robotic stubs whenever a richer non-robotic description exists
    cur_desc = master["medicine_desc"].fillna("").astype(str)
    cur_len = cur_desc.str.len()
    is_robotic_or_null = (cur_desc == "") | cur_desc.str.startswith("This medicine is used for")

    upgraded_brand = 0
    upgraded_salt = 0
    new_descs = list(master["medicine_desc"])

    for i, (bn, sk, flag, clen) in enumerate(zip(master["brand_name_norm"], master["canonical_salt_key"], is_robotic_or_null, cur_len)):
        cand = brand_best.get(bn)
        if cand and (flag or len(cand) > clen):
            new_descs[i] = cand
            upgraded_brand += 1
            continue
        cand_s = salt_best.get(sk)
        if cand_s and (flag or len(cand_s) > clen):
            new_descs[i] = cand_s
            upgraded_salt += 1

    master["medicine_desc"] = new_descs
    after = classify_desc(master["medicine_desc"])
    print(f"Upgraded via exact brand: {upgraded_brand:,} | via exact canonical_salt_key: {upgraded_salt:,}")
    print("AFTER :", after)

    if upgraded_brand + upgraded_salt > 0:
        master.to_csv(MASTER_CSV, index=False, encoding="utf-8")
        print(f"Saved updated {MASTER_CSV}")


if __name__ == "__main__":
    main()
