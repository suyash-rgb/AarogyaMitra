"""Offline Deterministic ETL Pipeline for AarogyaMitra Medicine Catalog & Salts KB.

Produces:
  1. datasets/new_medicine_pipeline/unified_medicine_master.csv
  2. datasets/new_medicine_pipeline/unified_salts_kb.jsonl
  3. datasets/new_medicine_pipeline/unified_salts_kb.csv
  4. datasets/new_medicine_pipeline/unified_salts_kb.xlsx
  5. datasets/new_medicine_pipeline/etl_pre_imputation_stats.json (for before/after null report)

Strict Rules:
  - Never mutates raw files in datasets/new_medicine_pipeline/
  - Zero LLM generation and zero statistical/mean MRP imputation
  - Compares unit prices (brand_unit_price vs ja_unit_price)
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"

FILES = {
    "pmbi": DATA_DIR / "pmbi_drug_code_wise_catalog.csv",
    "nlem": DATA_DIR / "india_nlem_2022_clean.csv",
    "apkaayush": DATA_DIR / "India Medicines and Drug Info Dataset.csv",
    "junioralive": DATA_DIR / "updated_indian_medicine_data.csv",
    "az": DATA_DIR / "A_Z_medicines_dataset_of_India.csv",
    "drugbank": DATA_DIR / "ALL_India_Drug_bank_database.csv",
    "apollo": DATA_DIR / "apollo_medicine_details.csv",
}

# ---------------------------------------------------------------------------
# Normalization Dictionaries & Regexes
# ---------------------------------------------------------------------------

SALT_SYNONYMS = {
    "amoxycillin": "amoxicillin",
    "acetaminophen": "paracetamol",
    "clavulanate potassium": "clavulanic acid",
    "potassium clavulanate": "clavulanic acid",
    "clavulanate": "clavulanic acid",
    "metformin hydrochloride": "metformin",
    "metformin hcl": "metformin",
    "amlodipine besilate": "amlodipine",
    "amlodipine besylate": "amlodipine",
    "losartan potassium": "losartan",
    "atorvastatin calcium": "atorvastatin",
    "rosuvastatin calcium": "rosuvastatin",
    "clopidogrel bisulphate": "clopidogrel",
    "pantoprazole sodium": "pantoprazole",
    "rabeprazole sodium": "rabeprazole",
    "omeprazole magnesium": "omeprazole",
    "diclofenac sodium": "diclofenac",
    "diclofenac potassium": "diclofenac",
    "diclofenac diethylamine": "diclofenac",
    "montelukast sodium": "montelukast",
    "levocetirizine dihydrochloride": "levocetirizine",
    "levocetirizine hydrochloride": "levocetirizine",
    "cetirizine dihydrochloride": "cetirizine",
    "cetirizine hydrochloride": "cetirizine",
    "fexofenadine hydrochloride": "fexofenadine",
    "azithromycin dihydrate": "azithromycin",
    "ciprofloxacin hydrochloride": "ciprofloxacin",
    "ofloxacin": "ofloxacin",
    "sitagliptin phosphate": "sitagliptin",
    "vildagliptin": "vildagliptin",
    "salbutamol sulphate": "salbutamol",
    "salbutamol sulfate": "salbutamol",
    "levosalbutamol": "levosalbutamol",
    "tramadol hydrochloride": "tramadol",
    "pregabalin": "pregabalin",
    "gabapentin": "gabapentin",
    "methylcobalamin": "mecobalamin",
    "cholecalciferol": "vitamin d3",
    "colecalciferol": "vitamin d3",
    "folic acid": "folic acid",
    "frusemide": "furosemide",
    "lignocaine": "lidocaine",
    "chlorpheniramine maleate": "chlorpheniramine",
    "phenylephrine hydrochloride": "phenylephrine",
    "ambroxol hydrochloride": "ambroxol",
    "domperidone maleate": "domperidone",
    "ondansetron hydrochloride": "ondansetron",
    "ranitidine hydrochloride": "ranitidine",
    "atenolol": "atenolol",
    "chlorthalidon": "chlorthalidone",
    "benedipine": "benidipine",
}

SALT_SUFFIX_STRIP_RE = re.compile(
    r"\b(hydrochloride|hcl|sodium|potassium|calcium|maleate|tartrate|fumarate|"
    r"mesylate|besylate|besilate|succinate|furoate|propionate|valerate|"
    r"dipropionate|acetate|phosphate|sulfate|sulphate|citrate|gluconate|"
    r"trihydrate|dihydrate|monohydrate|anhydrous|ip|bp|usp)\b",
    re.IGNORECASE,
)

RELEASE_NOISE_RE = re.compile(
    r"\b(prolonged[- ]release|sustained[- ]release|extended[- ]release|"
    r"modified[- ]release|controlled[- ]release|gastro[- ]resistant|"
    r"enteric[- ]coated|film[- ]coated|uncoated|dispersible|chewable|"
    r"mouth[- ]dissolving|sugar[- ]free|sr|er|xr|cr|mr|dt|md|pr)\b",
    re.IGNORECASE,
)

PMBI_FORM_WORDS_RE = re.compile(
    r"\b(tablets?|capsules?|injections?|infusions?|syrups?|suspensions?|"
    r"solutions?|drops?|gels?|creams?|ointments?|lotions?|powders?|"
    r"sprays?|inhalers?|rotacaps?|respules?|pessaries|suppositories|"
    r"sachets?|granules?|oral|paediatric|pediatric|ophthalmic|nasal|topical|"
    r"eye|ear|for|iv|im|ip|bp|usp)\b",
    re.IGNORECASE,
)

FORM_SUFFIX_TOKENS = {
    "tab": "tablet",
    "tabs": "tablet",
    "cap": "capsule",
    "caps": "capsule",
    "syp": "syrup",
    "susp": "suspension",
    "inj": "injection",
    "oint": "ointment",
    "soln": "solution",
    "drp": "drops",
}

NLEM_2015_DELETED_SALTS = {
    "ranitidine",
    "atenolol",
    "sucralfate",
    "bleaching powder",
    "cetrimide",
    "didanosine",
    "efavirenz",
    "erythromycin",
    "ganciclovir",
    "kanamycin",
    "lamivudine",
    "methyldopa",
    "nicotinamide",
    "prilocaine",
    "procarbazine",
    "rifabutin",
    "stavudine",
    "tolnaftate",
    "white petrolatum",
    "zidovudine",
}

SCHEDULE_X_SALTS = {
    "ketamine", "alprazolam", "diazepam", "lorazepam", "clonazepam",
    "midazolam", "zolpidem", "morphine", "fentanyl", "pethidine",
    "buprenorphine", "pentazocine", "codeine", "tramadol", "phenobarbital",
    "methadone", "oxycodone", "tapentadol", "methylphenidate", "modafinil",
}

SCHEDULE_H1_SALTS = {
    "cefixime", "ceftriaxone", "cefotaxime", "cefuroxime", "cefpodoxime",
    "cefdinir", "azithromycin", "clarithromycin", "levofloxacin",
    "moxifloxacin", "ofloxacin", "ciprofloxacin", "linezolid", "meropenem",
    "imipenem", "ertapenem", "rifampicin", "isoniazid", "pyrazinamide",
    "ethambutol", "oseltamivir", "tramadol", "etoricoxib", "nitrazepam",
    "pregabalin", "duloxetine",
}

SCHEDULE_H_SALTS = {
    "amoxicillin", "clavulanic acid", "ampicillin", "doxycycline",
    "metronidazole", "tinidazole", "ornidazole", "albendazole",
    "ivermectin", "fluconazole", "itraconazole", "ketoconazole", "terbinafine",
    "acyclovir", "telmisartan", "losartan", "olmesartan", "amlodipine",
    "cilnidipine", "metoprolol", "bisoprolol", "nebivolol", "carvedilol",
    "ramipril", "enalapril", "furosemide", "torasemide", "spironolactone",
    "hydrochlorothiazide", "chlorthalidone", "indapamide", "atorvastatin",
    "rosuvastatin", "clopidogrel", "aspirin", "ticagrelor", "warfarin",
    "rivaroxaban", "apixaban", "metformin", "glimepiride", "gliclazide",
    "glibenclamide", "glipizide", "pioglitazone", "sitagliptin",
    "vildagliptin", "teneligliptin", "dapagliflozin", "empagliflozin",
    "voglibose", "insulin", "thyroxine", "levothyroxine", "prednisolone",
    "methylprednisolone", "dexamethasone", "hydrocortisone", "betamethasone",
    "budesonide", "fluticasone", "salbutamol", "levosalbutamol", "montelukast",
    "pantoprazole", "rabeprazole", "omeprazole", "esomeprazole", "gabapentin",
    "amitriptyline", "escitalopram", "sertraline", "fluoxetine", "olanzapine",
    "risperidone", "quetiapine", "levetiracetam", "phenytoin", "valproate",
    "diclofenac", "aceclofenac", "nimesulide", "piroxicam", "etodolac",
    "sildenafil", "tadalafil", "tamsulosin", "finasteride", "ondansetron",
}

OTC_SALTS = {
    "paracetamol", "ibuprofen", "cetirizine", "levocetirizine",
    "fexofenadine", "loratadine", "chlorpheniramine", "phenylephrine",
    "ambroxol", "bromhexine", "guaifenesin", "dextromethorphan",
    "domperidone", "loperamide", "oral rehydration salts", "ors",
    "zinc", "vitamin c", "ascorbic acid", "vitamin d3", "calcium",
    "ferrous", "folic acid", "mecobalamin", "clotrimazole", "povidone iodine",
    "mupirocin", "permethrin", "calamine", "aluminum hydroxide",
    "magnesium hydroxide", "simethicone", "bisacodyl", "lactulose",
}


# ---------------------------------------------------------------------------
# Deterministic Normalization Helpers
# ---------------------------------------------------------------------------

def normalize_brand_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        return ""
    s = name.lower().strip()
    s = re.sub(r"[^\w\s.+/-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    tokens = [FORM_SUFFIX_TOKENS.get(t, t) for t in s.split()]
    return " ".join(tokens)


def normalize_dosage_form(raw_text: str) -> str:
    if not isinstance(raw_text, str) or not raw_text.strip():
        return "Other"
    t = raw_text.lower()
    if any(k in t for k in ("inhaler", "rotacap", "respule", "respirator", "nebuli", "nasal spray")):
        return "Inhaler"
    if any(k in t for k in ("eye drop", "ear drop", "nasal drop", "drops", "ophthalmic")):
        return "Drops"
    if any(k in t for k in ("cream", "ointment", "gel", "lotion", "topical", "paste")):
        return "Cream/Ointment"
    if any(k in t for k in ("injection", "vial", "ampoule", "infusion", "iv ", "im ", "syringe", "wfi")):
        return "Injection"
    if any(k in t for k in ("syrup", "suspension", "oral liquid", "elixir", "solution", "tonics")):
        return "Syrup"
    if "capsule" in t or re.search(r"\bcap\b", t):
        return "Capsule"
    if "tablet" in t or re.search(r"\btab\b", t):
        return "Tablet"
    return "Other"


def extract_unit_count(pack_text: str) -> float:
    """Deterministically parse tablet/capsule/vial count or pack unit count; returns NaN if unparseable."""
    if not isinstance(pack_text, str) or not pack_text.strip():
        return np.nan
    s = pack_text.lower().strip()

    # PMBI patterns like "10's", "15's", "1's"
    m = re.search(r"\b(\d+)\s*'s\b", s)
    if m:
        val = int(m.group(1))
        return float(val) if val > 0 else np.nan

    # "strip of 10 tablets", "box of 10 capsules", "packet of 15 tablets", "pack of 4"
    m = re.search(r"\b(?:strip|box|packet|pack|blister|alu|jar)\s+of\s+(\d+)\b", s)
    if m:
        val = int(m.group(1))
        return float(val) if val > 0 else np.nan

    # "10 tablets", "15 capsules", "1 vial"
    m = re.search(r"\b(\d+)\s*(?:tablets?|tabs?|capsules?|caps?|vials?|ampoules?|sachets?|pessaries|suppositories|rotacaps?|respules?)\b", s)
    if m:
        val = int(m.group(1))
        return float(val) if val > 0 else np.nan

    # Single-unit containers (syrup bottle, tube, drop bottle, inhaler, single vial)
    if any(k in s for k in ("bottle of", "tube of", "vial", "inhaler", "jar of", "drop", "sachet", "syringe")):
        return 1.0
    if re.search(r"\b\d+(?:\.\d+)?\s*(?:ml|g|gm|mg|l)\b", s):
        return 1.0

    return np.nan


def _clean_strength(raw: str) -> str:
    if not raw:
        return ""
    s = raw.lower().strip()
    s = re.sub(r"\s+", "", s)
    s = s.replace("mcg", "mcg").replace("iu", "iu")
    return s


def _clean_salt_name(raw: str) -> str:
    if not raw:
        return ""
    s = raw.lower().strip()
    s = RELEASE_NOISE_RE.sub(" ", s)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[^\w\s-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in SALT_SYNONYMS:
        s = SALT_SYNONYMS[s]
    s2 = SALT_SUFFIX_STRIP_RE.sub(" ", s)
    s2 = re.sub(r"\s+", " ", s2).strip()
    if s2 in SALT_SYNONYMS:
        s2 = SALT_SYNONYMS[s2]
    final = s2 if s2 else s
    return final.replace(" ", "_")


def make_salt_key_from_parts(parts: List[Tuple[str, str]]) -> Tuple[str, str, str]:
    """Return (canonical_salt_key, canonical_salt_name, base_salts_key)."""
    cleaned: List[Tuple[str, str]] = []
    for raw_name, raw_str in parts:
        sn = _clean_salt_name(raw_name)
        st = _clean_strength(raw_str)
        if not sn:
            continue
        cleaned.append((sn, st))

    if not cleaned:
        return "", "", ""

    cleaned.sort(key=lambda x: (x[0], x[1]))
    key_tokens = [f"{sn}_{st}" if st else sn for sn, st in cleaned]
    base_tokens = [sn for sn, _ in cleaned]
    pretty_tokens = [f"{sn.replace('_', ' ').title()} ({st})" if st else sn.replace('_', ' ').title() for sn, st in cleaned]
    return "+".join(key_tokens), " + ".join(pretty_tokens), "+".join(sorted(set(base_tokens)))


def parse_1mg_composition(comp_text: str) -> Tuple[str, str, str]:
    """Parse 'Amoxycillin (500mg) + Clavulanic Acid (125mg)' or 'MOXIFLOXACIN-0.5% W/V'."""
    if not isinstance(comp_text, str) or not comp_text.strip():
        return "", "", ""
    parts: List[Tuple[str, str]] = []
    for seg in re.split(r"\s*\+\s*", comp_text.strip()):
        seg = seg.strip()
        if not seg:
            continue
        # "Amoxycillin (500mg)"
        m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", seg)
        if m:
            parts.append((m.group(1), m.group(2)))
            continue
        # Apollo format: "MOXIFLOXACIN-0.5% W/V" or "PARACETAMOL-162.5 MG"
        m2 = re.match(r"^([A-Za-z][A-Za-z0-9\s/]+?)\s*-\s*(\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|%|w/v|w/w).*)$", seg, re.I)
        if m2:
            parts.append((m2.group(1), m2.group(2)))
            continue
        # Inline strength at end: "Telmisartan 40mg"
        m3 = re.match(r"^(.*?)\s+(\d+(?:\.\d+)?\s*(?:mg|mcg|g|gm|ml|iu|%)(?:/\s*\d*\s*(?:ml|g|mg))?)\s*$", seg, re.I)
        if m3:
            parts.append((m3.group(1), m3.group(2)))
        else:
            parts.append((seg, ""))
    return make_salt_key_from_parts(parts)


def parse_pmbi_generic_name(generic_name: str) -> Tuple[str, str, str]:
    """Parse PMBI formats like 'Aceclofenac Tablets IP 100 mg' or 'Telmisartan + Rosuvastatin Tablet (40/10 Mg)'."""
    if not isinstance(generic_name, str) or not generic_name.strip():
        return "", "", ""
    s = generic_name.strip()

    # Format B: "Salt1 + Salt2 Tablet (40/10 Mg)"
    m_slash = re.match(r"^(.*?)\s*\((\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)+)\s*(mg|mcg|g|ml|iu|%)\)\s*$", s, re.I)
    if m_slash:
        left = PMBI_FORM_WORDS_RE.sub(" ", m_slash.group(1))
        salts = [x.strip() for x in re.split(r"\s*(?:\+|,|and)\s*", left) if x.strip()]
        strengths = m_slash.group(2).split("/")
        unit = m_slash.group(3)
        if len(salts) == len(strengths):
            return make_salt_key_from_parts([(sl, f"{st}{unit}") for sl, st in zip(salts, strengths)])

    # General PMBI cleanup: remove release modifiers & dosage form words while preserving strengths
    s_clean = RELEASE_NOISE_RE.sub(" ", s)
    s_clean = PMBI_FORM_WORDS_RE.sub(" ", s_clean)
    s_clean = re.sub(r"\s+", " ", s_clean).strip()

    segments = [seg.strip() for seg in re.split(r"\s*(?:\+|,|\band\b)\s*", s_clean, flags=re.I) if seg.strip()]
    parts: List[Tuple[str, str]] = []
    strength_re = re.compile(r"(\d+(?:\.\d+)?\s*(?:mg|mcg|gm|g|ml|iu|%)(?:\s*(?:/|per)\s*\d*\s*(?:ml|g|mg|5ml))?)", re.I)
    for seg in segments:
        m = strength_re.search(seg)
        if m:
            st = m.group(1)
            nm = (seg[:m.start()] + " " + seg[m.end():]).strip()
            parts.append((nm, st))
        else:
            parts.append((seg, ""))
    return make_salt_key_from_parts(parts)


def strip_brand_prefix(desc: str, brand_name: str) -> str:
    if not isinstance(desc, str) or not desc.strip():
        return ""
    text = re.sub(r"\s+", " ", desc).strip()
    if brand_name:
        escaped = re.escape(brand_name.strip())
        text = re.sub(rf"^{escaped}\b", "This medicine", text, flags=re.IGNORECASE)
    # Also generalize common "<Brand> Tablet/Capsule is..." openings
    text = re.sub(r"^[A-Z0-9][A-Za-z0-9\s\-./]{1,45}?\b(?:Tablet|Capsule|Syrup|Injection|Gel|Cream|Drops)\b(?=\s+(?:is|contains|helps|belongs))", "This medicine", text)
    return text


def infer_schedule_class(base_salts_key: str, rx_required: Optional[bool]) -> str:
    salts = set(base_salts_key.split("+")) if base_salts_key else set()
    if salts & SCHEDULE_X_SALTS:
        return "X"
    if salts & SCHEDULE_H1_SALTS:
        return "H1"
    if salts & SCHEDULE_H_SALTS:
        return "H"
    if salts and salts.issubset(OTC_SALTS):
        return "OTC"
    if rx_required is True:
        return "H"
    if rx_required is False:
        return "OTC"
    return "UNKNOWN"


# ---------------------------------------------------------------------------
# Main ETL Pipeline
# ---------------------------------------------------------------------------

def load_allopathy_brands() -> Tuple[pd.DataFrame, Dict]:
    t0 = time.perf_counter()
    logger.info("Loading junioralive (updated_indian_medicine_data.csv)...")
    ju = pd.read_csv(
        FILES["junioralive"],
        usecols=[
            "name", "price", "Is_discontinued", "manufacturer_name", "type",
            "pack_size_label", "short_composition1", "short_composition2",
            "medicine_desc", "side_effects", "drug_interactions",
        ],
        low_memory=False,
    )
    ju = ju[ju["type"].astype(str).str.lower().str.strip() == "allopathy"].copy()
    ju["brand_name_norm"] = ju["name"].map(normalize_brand_name)
    ju["raw_composition"] = np.where(
        ju["short_composition2"].notna() & (ju["short_composition2"].astype(str).str.strip() != ""),
        ju["short_composition1"].fillna("") + " + " + ju["short_composition2"].fillna(""),
        ju["short_composition1"].fillna(""),
    )

    pre_stats = {
        "junioralive_allopathy_rows": int(len(ju)),
        "junioralive_null_pct": {
            "brand_mrp": round(float(ju["price"].isna().mean() * 100), 2),
            "medicine_desc": round(float(ju["medicine_desc"].isna().mean() * 100), 2),
            "side_effects": round(float(ju["side_effects"].isna().mean() * 100), 2),
            "drug_interactions": round(float(ju["drug_interactions"].isna().mean() * 100), 2),
        },
    }

    # Keep best row per (brand_name_norm, pack_size_label) or brand_name_norm preferring non-null clinical text
    ju["_clinical_score"] = (
        ju["medicine_desc"].notna().astype(int)
        + ju["side_effects"].notna().astype(int)
        + ju["drug_interactions"].notna().astype(int)
    )
    ju.sort_values(["brand_name_norm", "_clinical_score"], ascending=[True, False], inplace=True)
    master = ju.drop_duplicates(subset=["brand_name_norm"], keep="first").copy()
    master.rename(
        columns={
            "name": "brand_name",
            "price": "brand_mrp",
            "Is_discontinued": "is_discontinued",
            "manufacturer_name": "manufacturer",
        },
        inplace=True,
    )
    master["source_provenance"] = "junioralive"
    master["rx_required"] = pd.Series([None] * len(master), index=master.index, dtype=object)

    # 2. A_Z_medicines_dataset_of_India.csv -> fill any missing base rows or prices
    logger.info("Loading A_Z_medicines_dataset_of_India.csv...")
    az = pd.read_csv(
        FILES["az"],
        usecols=["name", "price(₹)", "Is_discontinued", "manufacturer_name", "type", "pack_size_label", "short_composition1", "short_composition2"],
        low_memory=False,
    )
    az = az[az["type"].astype(str).str.lower().str.strip() == "allopathy"].copy()
    az["brand_name_norm"] = az["name"].map(normalize_brand_name)
    az = az.drop_duplicates(subset=["brand_name_norm"], keep="first")
    az_only = az[~az["brand_name_norm"].isin(master["brand_name_norm"])].copy()
    if len(az_only) > 0:
        az_only["raw_composition"] = np.where(
            az_only["short_composition2"].notna() & (az_only["short_composition2"].astype(str).str.strip() != ""),
            az_only["short_composition1"].fillna("") + " + " + az_only["short_composition2"].fillna(""),
            az_only["short_composition1"].fillna(""),
        )
        az_only.rename(columns={"name": "brand_name", "price(₹)": "brand_mrp", "Is_discontinued": "is_discontinued", "manufacturer_name": "manufacturer"}, inplace=True)
        for col in ("medicine_desc", "side_effects", "drug_interactions"):
            az_only[col] = np.nan
        az_only["source_provenance"] = "az_medicines"
        az_only["rx_required"] = None
        master = pd.concat([master, az_only[master.columns.intersection(az_only.columns)]], ignore_index=True)

    # 3. apkaayush / India Medicines and Drug Info Dataset.csv (freshest MRP + pack + Is Prescription Required?)
    logger.info("Loading India Medicines and Drug Info Dataset.csv (newest MRPs & Rx flag)...")
    apk = pd.read_csv(
        FILES["apkaayush"],
        usecols=["Medicine Name", "Price", "Is Prescription Required?", "Type of Medicine", "Composition"],
        low_memory=False,
    )
    apk["brand_name_norm"] = apk["Medicine Name"].map(normalize_brand_name)
    apk["apk_mrp"] = pd.to_numeric(apk["Price"].astype(str).str.replace(r"[^\d.]", "", regex=True), errors="coerce")
    # Parse clean pack_size_label from prefix of Type of Medicine (e.g., 'strip of 10 tabletsAlpic Biotech...')
    apk["apk_pack"] = apk["Type of Medicine"].astype(str).str.extract(
        r"^((?:strip|bottle|tube|box|packet|jar|pack|vial)\s+of\s+\d+[^A-Z]*)", flags=re.I
    )[0].str.strip()
    apk = apk.drop_duplicates(subset=["brand_name_norm"], keep="first")

    apk_map_mrp = apk.set_index("brand_name_norm")["apk_mrp"]
    apk_map_pack = apk.set_index("brand_name_norm")["apk_pack"]
    apk_map_rx = apk.set_index("brand_name_norm")["Is Prescription Required?"]

    # Coalesce MRP & pack TOGETHER when apk has both valid MRP > 0 and valid pack_size_label
    m_apk_mrp = master["brand_name_norm"].map(apk_map_mrp)
    m_apk_pack = master["brand_name_norm"].map(apk_map_pack)
    has_both = m_apk_mrp.notna() & (m_apk_mrp > 0) & m_apk_pack.notna() & (m_apk_pack.astype(str).str.len() > 0)
    master.loc[has_both, "brand_mrp"] = m_apk_mrp[has_both]
    master.loc[has_both, "pack_size_label"] = m_apk_pack[has_both]
    master.loc[has_both, "source_provenance"] = master.loc[has_both, "source_provenance"] + "+apkaayush_mrp"
    master["rx_required"] = master["brand_name_norm"].map(apk_map_rx).combine_first(master["rx_required"])

    # 4. ALL_India_Drug_bank_database.csv -> backfill clinical use, side effects, therapeutic/action/chemical class, habit_forming
    logger.info("Loading ALL_India_Drug_bank_database.csv (clinical & therapeutic enrichment)...")
    db_raw = pd.read_csv(FILES["drugbank"], low_memory=False)
    db_raw["brand_name_norm"] = db_raw["name"].map(normalize_brand_name)
    se_cols = [c for c in db_raw.columns if c.startswith("sideEffect")]
    use_cols = [c for c in db_raw.columns if c.startswith("use")]

    # Fast vectorized join of non-null sideEffect0..5 & use0..4
    db_se = db_raw[se_cols[:12]].fillna("").agg(lambda r: ", ".join(x.strip() for x in r if x.strip()), axis=1)
    db_uses = db_raw[use_cols].fillna("").agg(lambda r: "; ".join(x.strip() for x in r if x.strip()), axis=1)
    db_df = pd.DataFrame({
        "brand_name_norm": db_raw["brand_name_norm"],
        "db_uses": np.where(db_uses != "", "This medicine is used for " + db_uses + ".", np.nan),
        "db_se": np.where(db_se != "", db_se, np.nan),
        "therapeutic_class": db_raw["Therapeutic Class"],
        "action_class": db_raw["Action Class"],
        "chemical_class": db_raw["Chemical Class"],
        "habit_forming": db_raw["Habit Forming"],
    }).drop_duplicates(subset=["brand_name_norm"], keep="first").set_index("brand_name_norm")

    master["medicine_desc"] = master["medicine_desc"].fillna(master["brand_name_norm"].map(db_df["db_uses"]))
    master["side_effects"] = master["side_effects"].fillna(master["brand_name_norm"].map(db_df["db_se"]))
    master["therapeutic_class"] = master["brand_name_norm"].map(db_df["therapeutic_class"])
    master["action_class"] = master["brand_name_norm"].map(db_df["action_class"])
    master["chemical_class"] = master["brand_name_norm"].map(db_df["chemical_class"])
    master["habit_forming"] = master["brand_name_norm"].map(db_df["habit_forming"])

    # 5. Apollo Pharmacy -> backfill dosage_form & manufacturer + append unique Apollo brands
    logger.info("Loading apollo_medicine_details.csv...")
    ap = pd.read_csv(FILES["apollo"], usecols=["drug_name", "active_ingredient", "legal_manufacturer_name", "dosage_form"], low_memory=False)
    ap["brand_name_norm"] = ap["drug_name"].map(normalize_brand_name)
    ap = ap.drop_duplicates(subset=["brand_name_norm"], keep="first")

    master["dosage_form"] = master["pack_size_label"].fillna("").astype(str).map(normalize_dosage_form)
    mask_other_form = master["dosage_form"] == "Other"
    master.loc[mask_other_form, "dosage_form"] = (
        master.loc[mask_other_form, "brand_name"].fillna("").astype(str).map(normalize_dosage_form)
    )
    mask_other_form = master["dosage_form"] == "Other"
    ap_form_map = ap.set_index("brand_name_norm")["dosage_form"].dropna().map(normalize_dosage_form)
    master.loc[mask_other_form, "dosage_form"] = (
        master.loc[mask_other_form, "brand_name_norm"].map(ap_form_map).fillna("Other")
    )
    ap_mfr_map = ap.set_index("brand_name_norm")["legal_manufacturer_name"]
    master["manufacturer"] = master["manufacturer"].fillna(master["brand_name_norm"].map(ap_mfr_map))

    logger.info(f"Loaded & coalesced {len(master):,} unique brand rows in {time.perf_counter() - t0:.1f}s")
    return master, pre_stats


def run_etl() -> None:
    t_start = time.perf_counter()
    master, pre_stats = load_allopathy_brands()

    # Normalize canonical_salt_key for every brand
    logger.info("Computing canonical_salt_key across all brands...")
    parsed_salts = [parse_1mg_composition(c) for c in master["raw_composition"].fillna("").astype(str)]
    master["canonical_salt_key"] = [p[0] for p in parsed_salts]
    master["canonical_salt_name"] = [p[1] for p in parsed_salts]
    master["base_salts_key"] = [p[2] for p in parsed_salts]

    # Unit count & brand unit price (strictly from observed brand_mrp & unit_count)
    master["unit_count"] = master["pack_size_label"].fillna("").astype(str).map(extract_unit_count)
    master["brand_mrp"] = pd.to_numeric(master["brand_mrp"], errors="coerce")
    master["brand_unit_price"] = np.where(
        master["brand_mrp"].notna() & (master["brand_mrp"] > 0) & master["unit_count"].notna() & (master["unit_count"] > 0),
        (master["brand_mrp"] / master["unit_count"]).round(4),
        np.nan,
    )

    pre_stats["post_coalesce_null_pct"] = {
        "brand_mrp": round(float(master["brand_mrp"].isna().mean() * 100), 2),
        "dosage_form_other_or_null": round(float((master["dosage_form"] == "Other").mean() * 100), 2),
        "medicine_desc": round(float(master["medicine_desc"].isna().mean() * 100), 2),
        "side_effects": round(float(master["side_effects"].isna().mean() * 100), 2),
        "drug_interactions": round(float(master["drug_interactions"].isna().mean() * 100), 2),
        "therapeutic_class": round(float(master["therapeutic_class"].isna().mean() * 100), 2),
    }

    # Salt-level deterministic imputation (longest non-null string per exact canonical_salt_key)
    logger.info("Running salt-level clinical text imputation...")
    valid_salt_mask = master["canonical_salt_key"] != ""
    for col in ("medicine_desc", "side_effects", "drug_interactions", "therapeutic_class", "habit_forming"):
        non_null = master.loc[valid_salt_mask & master[col].notna(), ["canonical_salt_key", col]].copy()
        non_null["_len"] = non_null[col].astype(str).str.len()
        # Exclude empty JSON drug_interactions like '{"drug": [], "brand": [], "effect": []}' if richer exists
        if col == "drug_interactions":
            non_null["_len"] = np.where(non_null[col].astype(str).str.contains('"drug": \[\]', regex=False), 1, non_null["_len"])
        best_map = (
            non_null.sort_values("_len", ascending=False)
            .drop_duplicates(subset=["canonical_salt_key"], keep="first")
            .set_index("canonical_salt_key")[col]
        )
        master[col] = master[col].fillna(master["canonical_salt_key"].map(best_map))

    # -----------------------------------------------------------------------
    # PMBI Matching & Precomputed Unit Savings
    # -----------------------------------------------------------------------
    logger.info("Parsing PMBI Generic Catalog and computing matches...")
    pmbi = pd.read_csv(FILES["pmbi"], low_memory=False)
    pmbi_parsed = [parse_pmbi_generic_name(g) for g in pmbi["generic_name"].fillna("").astype(str)]
    pmbi["canonical_salt_key"] = [p[0] for p in pmbi_parsed]
    pmbi["base_salts_key"] = [p[2] for p in pmbi_parsed]
    pmbi["dosage_form"] = pmbi["generic_name"].fillna("").astype(str).map(normalize_dosage_form)
    pmbi["ja_unit_count"] = pmbi["unit_size"].fillna("").astype(str).map(extract_unit_count)
    pmbi.loc[pmbi["ja_unit_count"].isna() & pmbi["unit_size"].astype(str).str.contains("vial", case=False, na=False), "ja_unit_count"] = 1.0
    pmbi["mrp"] = pd.to_numeric(pmbi["mrp"], errors="coerce").fillna(0.0)
    pmbi["pmbi_under_process"] = pmbi["mrp"] <= 0.0
    pmbi["ja_unit_price"] = np.where(
        (~pmbi["pmbi_under_process"]) & pmbi["ja_unit_count"].notna() & (pmbi["ja_unit_count"] > 0),
        (pmbi["mrp"] / pmbi["ja_unit_count"]).round(4),
        np.nan,
    )
    pmbi[[
        "drug_code", "generic_name", "unit_size", "mrp", "group_name",
        "canonical_salt_key", "dosage_form", "ja_unit_count", "ja_unit_price", "pmbi_under_process"
    ]].to_csv(DATA_DIR / "pmbi_catalog_clean.csv", index=False, encoding="utf-8")

    # Prefer active (>0 MRP) PMBI records over under-process 0-MRP records
    pmbi_sorted = pmbi.sort_values(["pmbi_under_process", "ja_unit_price"], ascending=[True, True])
    exact_idx = pmbi_sorted.drop_duplicates(subset=["canonical_salt_key", "dosage_form"], keep="first").set_index(["canonical_salt_key", "dosage_form"], drop=False)
    base_form_idx = pmbi_sorted.drop_duplicates(subset=["base_salts_key", "dosage_form"], keep="first").set_index(["base_salts_key", "dosage_form"], drop=False)
    base_any_idx = pmbi_sorted.drop_duplicates(subset=["base_salts_key"], keep="first").set_index("base_salts_key", drop=False)

    # Single-salt partial index
    single_salt_pmbi = {}
    for _, r in pmbi_sorted.iterrows():
        for bs in (r["base_salts_key"].split("+") if r["base_salts_key"] else []):
            if bs and bs not in single_salt_pmbi:
                single_salt_pmbi[bs] = r

    pmbi_cols = ["drug_code", "generic_name", "unit_size", "dosage_form", "mrp", "ja_unit_count", "ja_unit_price", "pmbi_under_process"]
    exact_dict = exact_idx[pmbi_cols].to_dict("index")
    bf_dict = base_form_idx[pmbi_cols].to_dict("index")
    ba_dict = base_any_idx[pmbi_cols].to_dict("index")

    ja_codes, ja_names, ja_units, ja_forms, ja_mrps, ja_ucs, ja_ups, match_confs, pmbi_flags = [], [], [], [], [], [], [], [], []
    for sk, bk, dfm in zip(master["canonical_salt_key"], master["base_salts_key"], master["dosage_form"]):
        if not sk:
            ja_codes.append(None); ja_names.append(None); ja_units.append(None); ja_forms.append(None); ja_mrps.append(np.nan); ja_ucs.append(np.nan); ja_ups.append(np.nan); match_confs.append("NONE"); pmbi_flags.append(False)
            continue
        hit = exact_dict.get((sk, dfm))
        if hit:
            conf = "EXACT"
        else:
            hit = bf_dict.get((bk, dfm))
            if hit:
                conf = "STRENGTH_DIFF"
            else:
                hit = ba_dict.get(bk)
                if hit:
                    conf = "PARTIAL"
                else:
                    first_bs = bk.split("+")[0] if bk else ""
                    hit_row = single_salt_pmbi.get(first_bs)
                    if hit_row is not None:
                        hit = hit_row.to_dict()
                        conf = "PARTIAL"
                    else:
                        hit = None
                        conf = "NONE"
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

    master["jan_aushadhi_code"] = ja_codes
    master["jan_aushadhi_name"] = ja_names
    master["jan_aushadhi_unit_size"] = ja_units
    master["jan_aushadhi_dosage_form"] = ja_forms
    master["jan_aushadhi_mrp"] = ja_mrps
    master["jan_aushadhi_unit_count"] = ja_ucs
    master["ja_unit_price"] = ja_ups
    master["match_confidence"] = match_confs
    master["pmbi_under_process"] = pmbi_flags

    valid_sav = (
        (master["match_confidence"] == "EXACT")
        & (~master["pmbi_under_process"])
        & master["brand_unit_price"].notna() & (master["brand_unit_price"] > 0)
        & master["ja_unit_price"].notna() & (master["ja_unit_price"] > 0)
    )
    master["savings_pct"] = np.where(
        valid_sav,
        (((master["brand_unit_price"] - master["ja_unit_price"]) / master["brand_unit_price"]) * 100.0).round(2),
        np.nan,
    )
    master["price_anomaly_flag"] = (
        (master["dosage_form"].isin(["Tablet", "Capsule"]) & master["brand_unit_price"].notna() & (master["brand_unit_price"] < 0.25))
        | (master["savings_pct"].notna() & (master["savings_pct"] < -50.0))
    )

    # -----------------------------------------------------------------------
    # NLEM 2022 & Safety Flags
    # -----------------------------------------------------------------------
    logger.info("Cross-referencing NLEM 2022 & safety flags...")
    nlem = pd.read_csv(FILES["nlem"], low_memory=False)
    nlem["base_salt"] = nlem["medicine_name"].fillna("").astype(str).map(_clean_salt_name)
    # Build lookup by base_salt
    nlem_agg = (
        nlem.groupby("base_salt", as_index=True)
        .agg({
            "healthcare_levels": lambda s: ", ".join(sorted({lvl.strip() for v in s for lvl in str(v).split(",") if lvl.strip() in {"P", "S", "T"}})),
            "available_at_primary_phc": "max",
            "is_pediatric": "max",
            "therapeutic_categories": lambda s: "; ".join(sorted(set(str(x).strip() for x in s if pd.notna(x)))),
        })
        .to_dict("index")
    )

    is_nlem, nlem_lvls, nlem_phc, nlem_ped, nlem_cats, nlem_dep = [], [], [], [], [], []
    for bk in master["base_salts_key"]:
        parts_b = [x for x in bk.split("+") if x] if bk else []
        matched = [nlem_agg[b] for b in parts_b if b in nlem_agg]
        if matched:
            lvls = ", ".join(sorted({lvl.strip() for m in matched for lvl in m["healthcare_levels"].split(",") if lvl.strip()}))
            is_nlem.append(True)
            nlem_lvls.append(lvls or "Unspecified")
            nlem_phc.append(any(bool(m["available_at_primary_phc"]) for m in matched))
            nlem_ped.append(any(bool(m["is_pediatric"]) for m in matched))
            nlem_cats.append("; ".join(sorted({m["therapeutic_categories"] for m in matched if m["therapeutic_categories"]})))
        else:
            is_nlem.append(False); nlem_lvls.append(""); nlem_phc.append(False); nlem_ped.append(False); nlem_cats.append("")
        nlem_dep.append(any(b in NLEM_2015_DELETED_SALTS for b in parts_b))

    master["is_nlem_essential"] = is_nlem
    master["nlem_healthcare_levels"] = nlem_lvls
    master["available_at_primary_phc"] = nlem_phc
    master["is_pediatric_form"] = nlem_ped
    master["nlem_therapeutic_categories"] = nlem_cats
    master["nlem_deprecated_warning"] = nlem_dep

    master["contains_paracetamol"] = master["base_salts_key"].str.contains(r"\bparacetamol\b", regex=True, na=False)
    master["schedule_class"] = [
        infer_schedule_class(bk, rx)
        for bk, rx in zip(master["base_salts_key"], master["rx_required"])
    ]

    # Clean empty/JSON drug_interactions into readable text or true NaN
    def _format_interactions(val):
        if pd.isna(val):
            return np.nan
        s = str(val).strip()
        if not s:
            return np.nan
        if s.startswith("{"):
            try:
                obj = json.loads(s)
                drugs = obj.get("drug") or []
                effects = obj.get("effect") or []
                if not drugs:
                    return np.nan
                pairs = [f"{d} ({effects[i]})" if i < len(effects) else str(d) for i, d in enumerate(drugs)]
                return ", ".join(pairs)
            except Exception:
                return s
        return s

    master["drug_interactions"] = master["drug_interactions"].map(_format_interactions)

    # -----------------------------------------------------------------------
    # Output 1: unified_medicine_master.csv
    # -----------------------------------------------------------------------
    master_cols = [
        "brand_name", "brand_name_norm", "manufacturer", "brand_mrp",
        "pack_size_label", "unit_count", "brand_unit_price",
        "canonical_salt_key", "raw_composition", "dosage_form",
        "therapeutic_class", "medicine_desc", "side_effects", "drug_interactions", "habit_forming",
        "jan_aushadhi_code", "jan_aushadhi_name", "jan_aushadhi_unit_size", "jan_aushadhi_dosage_form",
        "jan_aushadhi_mrp", "jan_aushadhi_unit_count", "ja_unit_price",
        "match_confidence", "pmbi_under_process", "savings_pct", "price_anomaly_flag",
        "contains_paracetamol", "schedule_class", "is_nlem_essential",
        "available_at_primary_phc", "is_discontinued", "source_provenance",
    ]
    out_master_csv = DATA_DIR / "unified_medicine_master.csv"
    master[master_cols].to_csv(out_master_csv, index=False, encoding="utf-8")
    logger.info(f"Wrote {len(master):,} brand rows -> {out_master_csv}")

    # -----------------------------------------------------------------------
    # Output 2: unified_salts_kb (.jsonl, .csv, .xlsx)
    # -----------------------------------------------------------------------
    logger.info("Building salt-level unified_salts_kb...")
    salts_src = master[master["canonical_salt_key"] != ""].copy()
    # Generalize medicine_desc before aggregating per salt
    salts_src["medicine_desc_clean"] = [
        strip_brand_prefix(d, b) if pd.notna(d) else ""
        for d, b in zip(salts_src["medicine_desc"], salts_src["brand_name"])
    ]

    def first_longest(series: pd.Series) -> str:
        vals = [str(x).strip() for x in series if pd.notna(x) and str(x).strip()]
        return max(vals, key=len) if vals else ""

    def join_unique(series: pd.Series, sep: str = ", ") -> str:
        vals = sorted({str(x).strip() for x in series if pd.notna(x) and str(x).strip() and str(x).strip() != "Other"})
        if not vals:
            vals = sorted({str(x).strip() for x in series if pd.notna(x) and str(x).strip()})
        return sep.join(vals)

    kb = salts_src.groupby("canonical_salt_key", as_index=False).agg(
        canonical_salt_name=("canonical_salt_name", "first"),
        dosage_forms_available=("dosage_form", join_unique),
        therapeutic_categories=("therapeutic_class", join_unique),
        nlem_therapeutic_categories=("nlem_therapeutic_categories", join_unique),
        medicine_desc=("medicine_desc_clean", first_longest),
        side_effects=("side_effects", first_longest),
        drug_interactions=("drug_interactions", first_longest),
        habit_forming=("habit_forming", "first"),
        is_nlem_essential=("is_nlem_essential", "max"),
        nlem_healthcare_levels=("nlem_healthcare_levels", join_unique),
        available_at_primary_phc=("available_at_primary_phc", "max"),
        is_pediatric_form=("is_pediatric_form", "max"),
        nlem_deprecated_warning=("nlem_deprecated_warning", "max"),
        schedule_class=("schedule_class", "first"),
        contains_paracetamol=("contains_paracetamol", "max"),
        brand_count=("brand_name_norm", "nunique"),
    )
    kb["therapeutic_categories"] = np.where(
        kb["therapeutic_categories"] != "",
        kb["therapeutic_categories"],
        kb["nlem_therapeutic_categories"],
    )
    kb.drop(columns=["nlem_therapeutic_categories"], inplace=True)

    kb["embed_text"] = [
        f"Salt: {r['canonical_salt_name']} | Therapeutic Class: {r['therapeutic_categories'] or 'N/A'} | "
        f"Description & Usage: {r['medicine_desc'] or 'N/A'} | Side Effects: {r['side_effects'] or 'N/A'} | "
        f"Drug Interactions: {r['drug_interactions'] or 'N/A'}"
        for _, r in kb.iterrows()
    ]

    kb_cols = [
        "canonical_salt_key", "canonical_salt_name", "dosage_forms_available",
        "therapeutic_categories", "medicine_desc", "side_effects", "drug_interactions",
        "habit_forming", "is_nlem_essential", "nlem_healthcare_levels",
        "available_at_primary_phc", "is_pediatric_form", "nlem_deprecated_warning",
        "schedule_class", "contains_paracetamol", "brand_count", "embed_text",
    ]
    kb = kb[kb_cols]
    out_kb_csv = DATA_DIR / "unified_salts_kb.csv"
    out_kb_jsonl = DATA_DIR / "unified_salts_kb.jsonl"
    out_kb_xlsx = DATA_DIR / "unified_salts_kb.xlsx"

    kb.to_csv(out_kb_csv, index=False, encoding="utf-8")
    with out_kb_jsonl.open("w", encoding="utf-8") as f:
        for rec in kb.to_dict(orient="records"):
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    kb.to_excel(out_kb_xlsx, index=False)

    # Save post-imputation stats for verification report
    pre_stats["final_master_rows"] = int(len(master))
    pre_stats["final_salts_kb_rows"] = int(len(kb))
    pre_stats["post_imputation_null_pct"] = {
        "brand_mrp": round(float(master["brand_mrp"].isna().mean() * 100), 2),
        "dosage_form_other_or_null": round(float((master["dosage_form"] == "Other").mean() * 100), 2),
        "medicine_desc": round(float(master["medicine_desc"].isna().mean() * 100), 2),
        "side_effects": round(float(master["side_effects"].isna().mean() * 100), 2),
        "drug_interactions": round(float(master["drug_interactions"].isna().mean() * 100), 2),
        "therapeutic_class": round(float(master["therapeutic_class"].isna().mean() * 100), 2),
        "canonical_salt_key_blank": round(float((master["canonical_salt_key"] == "").mean() * 100), 2),
    }
    pre_stats["pmbi_match_breakdown"] = {str(k): int(v) for k, v in master["match_confidence"].value_counts().items()}
    (DATA_DIR / "etl_pre_imputation_stats.json").write_text(json.dumps(pre_stats, indent=2), encoding="utf-8")

    logger.info(f"ETL completed in {time.perf_counter() - t_start:.1f}s -> {len(master):,} brands, {len(kb):,} unique salts.")


if __name__ == "__main__":
    run_etl()
