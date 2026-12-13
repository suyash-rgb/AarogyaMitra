import re
import json
from pathlib import Path
import pandas as pd
import pdfplumber

# ==============================================================================
# NLEM 2022 PDF PARSER & KAGGLE DATASET GENERATOR
# ==============================================================================
# Dependencies: pip install pdfplumber pandas

BACKEND_DIR = Path(__file__).resolve().parents[2]
OUT_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"
OUT_DIR.mkdir(parents=True, exist_ok=True)

PDF_PATH = str(BACKEND_DIR / "datasets" / "rag vector-db" / "nlem2022.pdf")
OUTPUT_CSV = str(OUT_DIR / "india_nlem_2022_clean.csv")
OUTPUT_JSON = str(OUT_DIR / "india_nlem_2022_clean.json")

# Active NLEM 2022 tables span from PDF Page 4 (index 3) to Page 84 (index 83)
START_PAGE_IDX = 3
END_PAGE_IDX = 83

# Map top-level Section numbers to official Therapeutic Categories
SECTION_MAP = {
    "1": "Medicines used in Anaesthesia",
    "2": "Analgesics, Antipyretics, NSAIDs, Gout & Rheumatoid Disorders",
    "3": "Antiallergics and Medicines used in Anaphylaxis",
    "4": "Antidotes and Substances used in Poisonings/Envenomation",
    "5": "Medicines used in Neurological Disorders",
    "6": "Anti-infective Medicines",
    "7": "Anti-cancer Agents, Immunosuppressives & Palliative Care",
    "8": "Medicines affecting Blood",
    "9": "Blood Products and Plasma Substitutes",
    "10": "Cardiovascular Medicines",
    "11": "Dermatological Medicines (Topical)",
    "12": "Diagnostic Agents",
    "13": "Dialysis Components",
    "14": "Antiseptics and Disinfectants",
    "15": "Diuretics",
    "16": "Ear, Nose and Throat (ENT) Medicines",
    "17": "Gastrointestinal Medicines",
    "18": "Hormones, Endocrine Medicines and Contraceptives",
    "19": "Immunologicals (Vaccines, Sera & Immunoglobulins)",
    "20": "Medicines for Neonatal Care",
    "21": "Ophthalmological Medicines",
    "22": "Oxytocics and Antioxytocics",
    "23": "Medicines used in Psychiatric Disorders",
    "24": "Medicines acting on the Respiratory Tract",
    "25": "Solutions correcting Water, Electrolyte & Acid-Base Disturbances",
    "26": "Vitamins and Minerals",
    "27": "Medicines for COVID-19 Management",
}


def classify_product_type(section_num: str, name: str) -> str:
    """Separates standard pharmaceuticals from devices, vaccines, blood, and gases."""
    name_lower = name.lower()
    if section_num == "9":
        return "Blood Product / Plasma Substitute"
    if section_num == "19":
        return "Immunological / Vaccine"
    if "oxygen" in name_lower or "nitrous oxide" in name_lower:
        return "Medical Gas"
    if any(k in name_lower for k in ["condom", "iud", "strips", "dialysis fluid", "dialysis solution"]):
        return "Medical Device / Consumable"
    return "Pharmaceutical"


def clean_medicine_name(raw_name: str) -> str:
    """Removes footnote asterisks (*, **, #) and extra whitespace."""
    cleaned = re.sub(r"[*#]+", "", raw_name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def normalize_pst(raw_pst: str) -> str:
    """Normalizes healthcare levels like 'P, S ,T' or 'S,T' into 'P, S, T'."""
    levels = [lvl for lvl in ["P", "S", "T"] if lvl in raw_pst.upper()]
    return ", ".join(levels) if levels else "Unspecified"


def parse_dosage_lines(dosage_block: str) -> list[dict]:
    """
    Splits multi-line dosage cells (e.g., 'Tablet 500 mg\\nTablet 650 mg')
    into structured individual formulation entries and detects pediatric '(p)' tags.
    """
    if not dosage_block:
        return []

    lines = [line.strip() for line in dosage_block.split("\n") if line.strip()]
    formulations = []

    for line in lines:
        # Check for pediatric marker '(p)'
        is_pediatric = "(p)" in line.lower()
        clean_line = re.sub(r"\(p\)", "", line, flags=re.IGNORECASE).strip()
        clean_line = re.sub(r"\s+", " ", clean_line)

        # Basic split into dosage form (Tablet/Injection/Syrup) and strength
        form_match = re.match(
            r"^(Tablet|Capsule|Injection|Oral liquid|Syrup|Cream|Ointment|Drops|Gel|Lotion|Powder for Injection|Nasal Spray|Inhalation|Suppository|Solution|Pessary|Granules|Sachet)\b\s*(.*)",
            clean_line,
            re.IGNORECASE,
        )
        if form_match:
            dosage_form = form_match.group(1).title()
            strength = form_match.group(2).strip() or "As licensed"
        else:
            dosage_form = "Other / As Licensed"
            strength = clean_line

        formulations.append({
            "raw_dosage": clean_line,
            "dosage_form": dosage_form,
            "strength": strength,
            "is_pediatric": is_pediatric,
        })

    return formulations


def extract_nlem():
    print(f"Opening {PDF_PATH}...")
    # Dictionary keyed by (medicine_name_lower, raw_dosage_lower) to prevent duplicates
    dedup_registry = {}

    with pdfplumber.open(PDF_PATH) as pdf:
        for page_idx in range(START_PAGE_IDX, min(END_PAGE_IDX + 1, len(pdf.pages))):
            page = pdf.pages[page_idx]
            tables = page.extract_tables()

            for table in tables:
                for row in table:
                    if not row or len(row) < 4:
                        continue

                    col0 = (row[0] or "").strip()
                    col1 = (row[1] or "").strip()
                    col2 = (row[2] or "").strip()
                    col3 = (row[3] or "").strip()

                    # Match valid section numbering like '2.1.5' or '18.3.1.4'
                    sec_match = re.match(r"^(\d+)(?:\.\d+)+$", col0)
                    if not sec_match:
                        continue

                    top_sec = sec_match.group(1)
                    category_name = SECTION_MAP.get(top_sec, "Other")
                    med_name = clean_medicine_name(col1)
                    pst_levels = normalize_pst(col2)
                    product_type = classify_product_type(top_sec, med_name)

                    if not med_name:
                        continue

                    formulations = parse_dosage_lines(col3)
                    if not formulations:
                        formulations = [{
                            "raw_dosage": "As licensed",
                            "dosage_form": "As licensed",
                            "strength": "As licensed",
                            "is_pediatric": False,
                        }]

                    for form in formulations:
                        dedup_key = (med_name.lower(), form["raw_dosage"].lower())

                        if dedup_key not in dedup_registry:
                            dedup_registry[dedup_key] = {
                                "medicine_name": med_name,
                                "product_type": product_type,
                                "dosage_form": form["dosage_form"],
                                "strength": form["strength"],
                                "full_formulation": form["raw_dosage"],
                                "is_pediatric": form["is_pediatric"],
                                "healthcare_levels": pst_levels,
                                "available_at_primary_phc": "P" in pst_levels,
                                "section_codes": [col0],
                                "therapeutic_categories": [category_name],
                            }
                        else:
                            # Merge categories and section codes if medicine appears in multiple sections
                            entry = dedup_registry[dedup_key]
                            if col0 not in entry["section_codes"]:
                                entry["section_codes"].append(col0)
                            if category_name not in entry["therapeutic_categories"]:
                                entry["therapeutic_categories"].append(category_name)
                            # Upgrade healthcare levels to include broadest access (e.g., if P in one section)
                            existing_lvls = set(entry["healthcare_levels"].split(", "))
                            new_lvls = set(pst_levels.split(", "))
                            merged_lvls = [l for l in ["P", "S", "T"] if l in (existing_lvls | new_lvls)]
                            entry["healthcare_levels"] = ", ".join(merged_lvls)
                            entry["available_at_primary_phc"] = "P" in merged_lvls

    # Convert registry to clean rows
    final_rows = []
    for item in dedup_registry.values():
        item["primary_section_code"] = item["section_codes"][0]
        item["all_section_codes"] = " | ".join(item["section_codes"])
        item["therapeutic_categories"] = " | ".join(item["therapeutic_categories"])
        del item["section_codes"]
        final_rows.append(item)

    df = pd.DataFrame(final_rows)
    df.sort_values(by=["medicine_name", "dosage_form", "strength"], inplace=True)

    df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8")
    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(final_rows, f, indent=2, ensure_ascii=False)

    print(f"Extraction complete! Total unique formulations: {len(df)}")
    print(f"Saved to {OUTPUT_CSV} and {OUTPUT_JSON}")


if __name__ == "__main__":
    extract_nlem()