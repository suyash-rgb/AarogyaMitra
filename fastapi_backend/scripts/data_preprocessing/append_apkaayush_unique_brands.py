"""Append unique, non-FMCG allopathy brands from India Medicines and Drug Info Dataset.csv (apkaayush)
into unified_medicine_master.csv, reusing deterministic normalization, PMBI matching, and NLEM rules.
"""

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_unified_medicine_dataset import (
    DATA_DIR,
    FILES,
    NLEM_2015_DELETED_SALTS,
    _clean_salt_name,
    extract_unit_count,
    infer_schedule_class,
    normalize_brand_name,
    normalize_dosage_form,
    parse_1mg_composition,
    parse_pmbi_generic_name,
)

FMCG_RE = re.compile(
    r"\b(coconut|shampoo|soap|toothbrush|toothpaste|diaper|face\s*wash|sunscreen|"
    r"deodorant|perfume|baby\s*oil|hair\s*oil|sanitary|condom|moisturizer|lip\s*balm)\b",
    re.IGNORECASE,
)


def parse_apkaayush_type_and_comp(type_str: str, comp_str: str):
    """Extract (pack_size_label, manufacturer, raw_composition) from concatenated apkaayush fields."""
    t = str(type_str or "").strip()
    c = str(comp_str or "").strip()

    pack = ""
    rest = t
    m_pack = re.match(
        r"^((?:strip|bottle|tube|box|packet|jar|pack|vial)\s+of\s+\d+\s*(?:tablets?|capsules?|ml|gm|g|units?)?)\s*(.*)$",
        t,
        re.IGNORECASE,
    )
    if m_pack:
        pack = m_pack.group(1).strip()
        rest = m_pack.group(2).strip()

    # Manufacturer usually ends with Ltd / Pvt Ltd / Inc / Pharmaceuticals / Labs, followed by 1st salt name
    mfr = ""
    first_salt = ""
    m_mfr = re.match(
        r"^(.*?(?:Pvt\.?\s*Ltd\.?|Ltd\.?|Limited|Inc\.?|LLP|Pharmaceuticals?|Pharma|Laboratories|Labs|Healthcare|Remedies|Formulations|Lifesciences|Mediscience))\s*(.*)$",
        rest,
        re.IGNORECASE,
    )
    if m_mfr:
        mfr = m_mfr.group(1).strip()
        first_salt = m_mfr.group(2).strip()

    raw_comp = f"{first_salt} {c}".strip() if (first_salt and c.startswith("(")) else c
    return pack, mfr, raw_comp


def main() -> None:
    master_path = DATA_DIR / "unified_medicine_master.csv"
    master = pd.read_csv(master_path, low_memory=False)
    existing_norms = set(master["brand_name_norm"].dropna().astype(str))
    print(f"Existing unified_medicine_master rows: {len(master):,}")

    apk = pd.read_csv(
        FILES["apkaayush"],
        usecols=["Medicine Name", "Price", "Is Prescription Required?", "Type of Medicine", "Composition"],
        low_memory=False,
    )
    apk = apk[apk["Composition"].notna() & (apk["Composition"].astype(str).str.strip() != "")].copy()
    apk = apk[~apk["Medicine Name"].astype(str).str.contains(FMCG_RE, na=False)].copy()
    apk["brand_name_norm"] = apk["Medicine Name"].map(normalize_brand_name)
    apk["brand_mrp"] = pd.to_numeric(apk["Price"].astype(str).str.replace(r"[^\d.]", "", regex=True), errors="coerce")
    apk = apk[apk["brand_mrp"].notna() & (apk["brand_mrp"] > 0)].copy()
    apk = apk.drop_duplicates(subset=["brand_name_norm"], keep="first")

    new_apk = apk[~apk["brand_name_norm"].isin(existing_norms)].copy()
    print(f"Unique non-FMCG apkaayush brands to append: {len(new_apk):,}")
    if len(new_apk) == 0:
        print("Nothing new to append.")
        return

    parsed_tc = [parse_apkaayush_type_and_comp(t, c) for t, c in zip(new_apk["Type of Medicine"], new_apk["Composition"])]
    new_apk["pack_size_label"] = [x[0] if x[0] else None for x in parsed_tc]
    new_apk["manufacturer"] = [x[1] if x[1] else None for x in parsed_tc]
    new_apk["raw_composition"] = [x[2] for x in parsed_tc]

    parsed_salts = [parse_1mg_composition(c) for c in new_apk["raw_composition"]]
    new_apk["canonical_salt_key"] = [p[0] for p in parsed_salts]
    new_apk["base_salts_key"] = [p[2] for p in parsed_salts]
    new_apk = new_apk[new_apk["canonical_salt_key"] != ""].copy()

    new_apk["dosage_form"] = new_apk["pack_size_label"].fillna("").astype(str).map(normalize_dosage_form)
    m_other = new_apk["dosage_form"] == "Other"
    new_apk.loc[m_other, "dosage_form"] = new_apk.loc[m_other, "Medicine Name"].astype(str).map(normalize_dosage_form)
    new_apk["unit_count"] = new_apk["pack_size_label"].fillna("").astype(str).map(extract_unit_count)
    new_apk["brand_unit_price"] = np.where(
        new_apk["unit_count"].notna() & (new_apk["unit_count"] > 0),
        (new_apk["brand_mrp"] / new_apk["unit_count"]).round(4),
        np.nan,
    )

    # PMBI matching
    pmbi = pd.read_csv(FILES["pmbi"], low_memory=False)
    pmbi_parsed = [parse_pmbi_generic_name(g) for g in pmbi["generic_name"].fillna("").astype(str)]
    pmbi["canonical_salt_key"] = [p[0] for p in pmbi_parsed]
    pmbi["base_salts_key"] = [p[2] for p in pmbi_parsed]
    pmbi["dosage_form"] = pmbi["generic_name"].fillna("").astype(str).map(normalize_dosage_form)
    pmbi["ja_unit_count"] = pmbi["unit_size"].fillna("").astype(str).map(extract_unit_count)
    pmbi["mrp"] = pd.to_numeric(pmbi["mrp"], errors="coerce").fillna(0.0)
    pmbi["pmbi_under_process"] = pmbi["mrp"] <= 0.0
    pmbi["ja_unit_price"] = np.where(
        (~pmbi["pmbi_under_process"]) & pmbi["ja_unit_count"].notna() & (pmbi["ja_unit_count"] > 0),
        (pmbi["mrp"] / pmbi["ja_unit_count"]).round(4),
        np.nan,
    )
    pmbi_sorted = pmbi.sort_values(["pmbi_under_process", "ja_unit_price"], ascending=[True, True])
    pmbi_cols = ["drug_code", "generic_name", "unit_size", "dosage_form", "mrp", "ja_unit_count", "ja_unit_price", "pmbi_under_process"]
    exact_dict = pmbi_sorted.drop_duplicates(subset=["canonical_salt_key", "dosage_form"], keep="first").set_index(["canonical_salt_key", "dosage_form"], drop=False)[pmbi_cols].to_dict("index")
    bf_dict = pmbi_sorted.drop_duplicates(subset=["base_salts_key", "dosage_form"], keep="first").set_index(["base_salts_key", "dosage_form"], drop=False)[pmbi_cols].to_dict("index")
    ba_dict = pmbi_sorted.drop_duplicates(subset=["base_salts_key"], keep="first").set_index("base_salts_key", drop=False)[pmbi_cols].to_dict("index")

    ja_codes, ja_names, ja_units, ja_forms, ja_mrps, ja_ucs, ja_ups, match_confs, pmbi_flags = [], [], [], [], [], [], [], [], []
    for sk, bk, dfm in zip(new_apk["canonical_salt_key"], new_apk["base_salts_key"], new_apk["dosage_form"]):
        hit = exact_dict.get((sk, dfm))
        if hit:
            conf = "EXACT"
        elif (hit := bf_dict.get((bk, dfm))):
            conf = "STRENGTH_DIFF"
        elif (hit := ba_dict.get(bk)):
            conf = "PARTIAL"
        else:
            hit, conf = None, "NONE"
        if hit:
            ja_codes.append(str(hit["drug_code"]))
            ja_names.append(str(hit["generic_name"]))
            ja_units.append(str(hit["unit_size"]))
            ja_forms.append(str(hit["dosage_form"]))
            ja_mrps.append(float(hit["mrp"]))
            ja_ucs.append(hit["ja_unit_count"])
            ja_ups.append(hit["ja_unit_price"])
            match_confs.append(conf)
            pmbi_flags.append(bool(hit["pmbi_under_process"]))
        else:
            ja_codes.append(None); ja_names.append(None); ja_units.append(None); ja_forms.append(None); ja_mrps.append(np.nan); ja_ucs.append(np.nan); ja_ups.append(np.nan); match_confs.append("NONE"); pmbi_flags.append(False)

    new_apk["jan_aushadhi_code"] = ja_codes
    new_apk["jan_aushadhi_name"] = ja_names
    new_apk["jan_aushadhi_unit_size"] = ja_units
    new_apk["jan_aushadhi_dosage_form"] = ja_forms
    new_apk["jan_aushadhi_mrp"] = ja_mrps
    new_apk["jan_aushadhi_unit_count"] = ja_ucs
    new_apk["ja_unit_price"] = ja_ups
    new_apk["match_confidence"] = match_confs
    new_apk["pmbi_under_process"] = pmbi_flags
    valid_sav = (
        (new_apk["match_confidence"] == "EXACT")
        & (~new_apk["pmbi_under_process"])
        & new_apk["brand_unit_price"].notna() & (new_apk["brand_unit_price"] > 0)
        & new_apk["ja_unit_price"].notna() & (new_apk["ja_unit_price"] > 0)
    )
    new_apk["savings_pct"] = np.where(valid_sav, (((new_apk["brand_unit_price"] - new_apk["ja_unit_price"]) / new_apk["brand_unit_price"]) * 100.0).round(2), np.nan)
    new_apk["price_anomaly_flag"] = (
        (new_apk["dosage_form"].isin(["Tablet", "Capsule"]) & new_apk["brand_unit_price"].notna() & (new_apk["brand_unit_price"] < 0.25))
        | (new_apk["savings_pct"].notna() & (new_apk["savings_pct"] < -50.0))
    )

    # Carry clinical columns from existing master rows sharing exact canonical_salt_key
    for col in ("therapeutic_class", "medicine_desc", "side_effects", "drug_interactions", "habit_forming"):
        salt_map = master.dropna(subset=[col]).drop_duplicates("canonical_salt_key").set_index("canonical_salt_key")[col]
        new_apk[col] = new_apk["canonical_salt_key"].map(salt_map)

    # NLEM 2022 & Safety Flags
    nlem = pd.read_csv(FILES["nlem"], low_memory=False)
    nlem["base_salt"] = nlem["medicine_name"].fillna("").astype(str).map(_clean_salt_name)
    nlem_phc_map = nlem.groupby("base_salt")["available_at_primary_phc"].max().to_dict()
    nlem_set = set(nlem_phc_map.keys())

    new_apk["is_nlem_essential"] = [any(b in nlem_set for b in bk.split("+") if b) for bk in new_apk["base_salts_key"]]
    new_apk["available_at_primary_phc"] = [any(bool(nlem_phc_map.get(b, False)) for b in bk.split("+") if b) for bk in new_apk["base_salts_key"]]
    new_apk["contains_paracetamol"] = new_apk["base_salts_key"].str.contains(r"\bparacetamol\b", regex=True, na=False)
    new_apk["schedule_class"] = [infer_schedule_class(bk, rx) for bk, rx in zip(new_apk["base_salts_key"], new_apk["Is Prescription Required?"])]
    new_apk["is_discontinued"] = False
    new_apk["source_provenance"] = "apkaayush_unique"
    new_apk.rename(columns={"Medicine Name": "brand_name"}, inplace=True)

    final_df = pd.concat([master, new_apk[master.columns]], ignore_index=True)
    final_df.to_csv(master_path, index=False, encoding="utf-8")
    print(f"Updated unified_medicine_master.csv -> {len(final_df):,} total rows (+{len(new_apk):,} appended)")


if __name__ == "__main__":
    main()
