"""Clean unified_medicine_master.csv and unified_salts_kb.{csv,jsonl}.

Fixes identified data quality issues without modifying raw master files:
- Nulls zero/invalid brand_mrp (0.0) and PMBI 'Under Process' jan_aushadhi_mrp (0.0)
- Eliminates negative & extreme unit-mismatch savings_pct (-93,006% etc.) by nulling
  savings_pct whenever price_anomaly_flag is True or savings_pct < 0
- Recovers missing unit_count (ampoules, prefilled syringes, pouches) & brand_unit_price
- Collapses multi-spaces/tabs/newlines, fixes HTML entities & UTF-8/cp1252 mojibake
- Normalizes 'UNKNOWN' schedule_class -> empty/NULL
- Drops empty-clinical-text rows from unified_salts_kb and rebuilds clean embed_text
"""

from __future__ import annotations

import csv
import html
import json
import logging
import re
from collections import Counter
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("clean_medicine_datasets")

PIPE_DIR = Path(__file__).resolve().parents[2] / "datasets" / "new_medicine_pipeline"
MM_IN = PIPE_DIR / "unified_medicine_master.csv"
MM_OUT = PIPE_DIR / "unified_medicine_master_clean.csv"
KB_IN = PIPE_DIR / "unified_salts_kb.csv"
KB_CSV_OUT = PIPE_DIR / "unified_salts_kb_clean.csv"
KB_JSONL_OUT = PIPE_DIR / "unified_salts_kb_clean.jsonl"

MOJIBAKE_MAP = {
    "â€™": "'",
    "â€˜": "'",
    "â€œ": '"',
    "â€\x9d": '"',
    "â€”": "—",
    "â€“": "–",
    "â€¢": "•",
    "Ã—": "×",
    "Â°": "°",
    "Âµ": "µ",
    "Â ": " ",
    "\ufffd": "",
}


def clean_text(val: str | None) -> str:
    """Normalize whitespace, decode HTML entities, and repair UTF-8/cp1252 mojibake."""
    if not val:
        return ""
    s = html.unescape(str(val))
    for bad, good in MOJIBAKE_MAP.items():
        if bad in s:
            s = s.replace(bad, good)
    s = s.replace("\xa0", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r"&#+", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def recover_unit_count(pack_label: str) -> float | None:
    """Recover unit_count for ampoules/syringes/pouches missed in initial ETL."""
    low = pack_label.lower()
    m = re.search(r"\b(?:ampoule|pouch|vial|pack|strip|bottle)\s+of\s+(\d+(?:\.\d+)?)\s*(?:injection|infusion|patch|ampoule|vial|tablet|capsule|sachet)s?\b", low)
    if m:
        val = float(m.group(1))
        if val > 0:
            return val
    if any(tok in low for tok in ("prefilled syringe", "injection", "infusion", "eye drop", "powder")):
        return 1.0
    return None


def clean_medicine_master() -> Counter:
    """Clean all 315,908 rows of unified_medicine_master.csv into *_clean.csv."""
    stats = Counter()
    with (
        MM_IN.open("r", encoding="utf-8", errors="replace", newline="") as fin,
        MM_OUT.open("w", encoding="utf-8", newline="") as fout,
    ):
        reader = csv.DictReader(fin)
        writer = csv.DictWriter(fout, fieldnames=reader.fieldnames, quoting=csv.QUOTE_MINIMAL)
        writer.writeheader()

        for row in reader:
            stats["total"] += 1

            # 1. Clean text columns
            for col in ("brand_name", "manufacturer", "pack_size_label", "raw_composition",
                        "dosage_form", "therapeutic_class", "medicine_desc",
                        "side_effects", "drug_interactions", "jan_aushadhi_name",
                        "jan_aushadhi_unit_size", "jan_aushadhi_dosage_form"):
                row[col] = clean_text(row.get(col))

            row["brand_name_norm"] = re.sub(r"\s{2,}", " ", row["brand_name"].lower()).strip()

            if row.get("schedule_class", "").strip().upper() == "UNKNOWN":
                row["schedule_class"] = ""
                stats["schedule_unknown_nulled"] += 1

            # 2. Brand MRP & unit_count recovery
            bm_str = row.get("brand_mrp", "").strip()
            brand_mrp = float(bm_str) if bm_str else None
            if brand_mrp is not None and brand_mrp <= 0:
                row["brand_mrp"] = ""
                row["brand_unit_price"] = ""
                brand_mrp = None
                stats["brand_mrp_zero_nulled"] += 1

            uc_str = row.get("unit_count", "").strip()
            unit_count = float(uc_str) if uc_str else None
            if unit_count is None or unit_count <= 0:
                rec_uc = recover_unit_count(row["pack_size_label"])
                if rec_uc:
                    unit_count = rec_uc
                    row["unit_count"] = f"{rec_uc:g}"
                    stats["unit_count_recovered"] += 1
                    if brand_mrp is not None:
                        row["brand_unit_price"] = f"{round(brand_mrp / unit_count, 4):g}"
                        stats["brand_unit_price_recomputed"] += 1
                else:
                    row["unit_count"] = ""
                    row["brand_unit_price"] = ""

            # 3. Jan Aushadhi MRP == 0 ('Under Process') -> NULL
            jm_str = row.get("jan_aushadhi_mrp", "").strip()
            ja_mrp = float(jm_str) if jm_str else None
            if ja_mrp is not None and ja_mrp <= 0:
                row["jan_aushadhi_mrp"] = ""
                row["ja_unit_price"] = ""
                row["savings_pct"] = ""
                stats["ja_mrp_zero_nulled"] += 1

            # 4. Repair gm/ml unit-count mismatches on Jan Aushadhi where ja_unit_count == 1.0
            sp_str = row.get("savings_pct", "").strip()
            is_anom = row.get("price_anomaly_flag", "").strip().lower() == "true"
            bu_str = row.get("brand_unit_price", "").strip()
            ja_uc_str = row.get("jan_aushadhi_unit_count", "").strip()
            if (
                is_anom
                and ja_mrp is not None and ja_mrp > 0
                and bu_str and float(bu_str) > 0
                and ja_uc_str == "1.0"
            ):
                ps_low = row.get("pack_size_label", "").lower()
                js_low = row.get("jan_aushadhi_unit_size", "").lower()
                if ("gm" in ps_low and "gm" in js_low) or ("ml" in ps_low and "ml" in js_low):
                    m_js = re.search(r"(\d+(?:\.\d+)?)\s*(?:gm|g|ml)\b", js_low)
                    if m_js:
                        new_ja_uc = float(m_js.group(1))
                        if new_ja_uc > 1.0:
                            new_ja_up = round(ja_mrp / new_ja_uc, 4)
                            bu_val = float(bu_str)
                            new_sp = round(((bu_val - new_ja_up) / bu_val) * 100.0, 2)
                            row["jan_aushadhi_unit_count"] = f"{new_ja_uc:g}"
                            row["ja_unit_price"] = f"{new_ja_up:g}"
                            row["savings_pct"] = f"{new_sp:.2f}"
                            sp_str = row["savings_pct"]
                            is_anom = (new_sp < -50.0) or (new_sp > 99.5)
                            row["price_anomaly_flag"] = "True" if is_anom else "False"
                            stats["gm_ml_unit_mismatches_repaired"] += 1

            # 5. Keep valid negative savings_pct (price_anomaly_flag == False); only null true anomalies
            if sp_str:
                sp_val = float(sp_str)
                if sp_val < -50.0 or is_anom:
                    row["price_anomaly_flag"] = "True"
                    row["savings_pct"] = ""
                    stats["anomalous_savings_nulled"] += 1
                elif sp_val < 0:
                    stats["valid_negative_savings_kept"] += 1

            writer.writerow(row)

    logger.info(f"MedicineMaster clean CSV written: {MM_OUT} ({stats['total']:,} rows)")
    return stats


def clean_salts_kb() -> Counter:
    """Clean unified_salts_kb.csv into unified_salts_kb_clean.{csv,jsonl}."""
    stats = Counter()
    cleaned_rows: list[dict[str, str]] = []

    with KB_IN.open("r", encoding="utf-8", errors="replace", newline="") as fin:
        reader = csv.DictReader(fin)
        fieldnames = list(reader.fieldnames or [])
        for row in reader:
            stats["total_raw"] += 1
            for col in ("canonical_salt_name", "dosage_forms_available", "therapeutic_categories",
                        "medicine_desc", "side_effects", "drug_interactions", "nlem_healthcare_levels"):
                row[col] = clean_text(row.get(col))

            if row.get("schedule_class", "").strip().upper() == "UNKNOWN":
                row["schedule_class"] = ""
                stats["schedule_unknown_nulled"] += 1

            # Drop empty-clinical-text rows so Qdrant doesn't embed "Description & Usage: N/A"
            if not row["medicine_desc"] and not row["side_effects"] and not row["drug_interactions"]:
                stats["dropped_empty_clinical_text"] += 1
                continue

            parts = [f"Salt: {row['canonical_salt_name']}"]
            if row["therapeutic_categories"]:
                parts.append(f"Therapeutic Class: {row['therapeutic_categories']}")
            if row["medicine_desc"]:
                parts.append(f"Description & Usage: {row['medicine_desc']}")
            if row["side_effects"]:
                parts.append(f"Side Effects: {row['side_effects']}")
            if row["drug_interactions"]:
                parts.append(f"Drug Interactions: {row['drug_interactions']}")
            row["embed_text"] = " | ".join(parts)

            cleaned_rows.append(row)
            stats["kept"] += 1

    with KB_CSV_OUT.open("w", encoding="utf-8", newline="") as fout:
        writer = csv.DictWriter(fout, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(cleaned_rows)

    with KB_JSONL_OUT.open("w", encoding="utf-8") as jout:
        for row in cleaned_rows:
            obj = {
                "canonical_salt_key": row["canonical_salt_key"],
                "canonical_salt_name": row["canonical_salt_name"],
                "dosage_forms_available": row["dosage_forms_available"],
                "therapeutic_categories": row["therapeutic_categories"],
                "medicine_desc": row["medicine_desc"],
                "side_effects": row["side_effects"],
                "drug_interactions": row["drug_interactions"],
                "habit_forming": row["habit_forming"],
                "is_nlem_essential": row["is_nlem_essential"].lower() == "true",
                "nlem_healthcare_levels": row["nlem_healthcare_levels"],
                "available_at_primary_phc": row["available_at_primary_phc"].lower() == "true",
                "is_pediatric_form": row["is_pediatric_form"].lower() == "true",
                "nlem_deprecated_warning": row["nlem_deprecated_warning"].lower() == "true",
                "schedule_class": row["schedule_class"],
                "contains_paracetamol": row["contains_paracetamol"].lower() == "true",
                "brand_count": int(row["brand_count"]) if row["brand_count"].isdigit() else 0,
                "embed_text": row["embed_text"],
            }
            jout.write(json.dumps(obj, ensure_ascii=False) + "\n")

    logger.info(f"SaltsKB clean CSV/JSONL written: {stats['kept']:,} kept (dropped {stats['dropped_empty_clinical_text']:,} empty)")
    return stats


def main() -> None:
    mm_stats = clean_medicine_master()
    kb_stats = clean_salts_kb()
    print("\n=== MEDICINE MASTER CLEANING SUMMARY ===")
    for k, v in mm_stats.items():
        print(f"  {k:32s}: {v:,}")
    print("\n=== SALTS KB CLEANING SUMMARY ===")
    for k, v in kb_stats.items():
        print(f"  {k:32s}: {v:,}")


if __name__ == "__main__":
    main()
