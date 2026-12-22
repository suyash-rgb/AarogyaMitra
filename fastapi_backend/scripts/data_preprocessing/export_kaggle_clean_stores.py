"""Export 10 cleaned per-brand store CSVs for Kaggle without row removal or imputation.

Reads the 10 raw CSVs in ``datasets/new_medicine_pipeline/Private Pharmacy Stores``
(read-only, leaving all base files untouched) and writes cleaned copies into:
``datasets/new_medicine_pipeline/Private Pharmacy Stores/kaggle_clean/``

Columns (exact order):
    chain, sector, store_name, lat, lon, pincode, city, district, state

Rules:
- Never drop rows (1:1 row count with each base CSV).
- Never impute missing values from external lookups or other columns.
- Only clean/normalize existing values (casing, typos, glued pincodes, whitespace,
  brand-prefixing on locality-only store_name) and convert invalid/sentinel values
  ('0' coords, out-of-India coords, 'Default City', 'undefined', '-', 'NA') to empty/NULL.
"""

from __future__ import annotations

import csv
import html
import logging
import re
from pathlib import Path
from typing import Any

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("export_kaggle_clean_stores")

STORE_DIR = (
    Path(__file__).resolve().parents[2]
    / "datasets"
    / "new_medicine_pipeline"
    / "Private Pharmacy Stores"
)
OUT_DIR = STORE_DIR / "kaggle_clean"

OUTPUT_COLUMNS = [
    "chain",
    "sector",
    "store_name",
    "lat",
    "lon",
    "pincode",
    "city",
    "district",
    "state",
]

PLACEHOLDERS = {
    "",
    "default city",
    "undefined",
    "na",
    "n/a",
    "null",
    "none",
    "nil",
    "-",
    "--",
    "---",
    "unknown",
    "test",
}

CANONICAL_STATES = {
    "andaman and nicobar islands",
    "andhra pradesh",
    "arunachal pradesh",
    "assam",
    "bihar",
    "chandigarh",
    "chhattisgarh",
    "dadra and nagar haveli and daman and diu",
    "delhi",
    "goa",
    "gujarat",
    "haryana",
    "himachal pradesh",
    "jammu and kashmir",
    "jharkhand",
    "karnataka",
    "kerala",
    "ladakh",
    "lakshadweep",
    "madhya pradesh",
    "maharashtra",
    "manipur",
    "meghalaya",
    "mizoram",
    "nagaland",
    "odisha",
    "puducherry",
    "punjab",
    "rajasthan",
    "sikkim",
    "tamil nadu",
    "telangana",
    "tripura",
    "uttar pradesh",
    "uttarakhand",
    "west bengal",
}

STATE_ALIASES = {
    "maharastra": "Maharashtra",
    "maharashrta": "Maharashtra",
    "mh": "Maharashtra",
    "tamilnadu": "Tamil Nadu",
    "tn": "Tamil Nadu",
    "telengana": "Telangana",
    "tg": "Telangana",
    "ts": "Telangana",
    "ap": "Andhra Pradesh",
    "karnatka": "Karnataka",
    "ka": "Karnataka",
    "new delhi": "Delhi",
    "nct of delhi": "Delhi",
    "delhi ncr": "Delhi",
    "delhi-ncr": "Delhi",
    "dl": "Delhi",
    "up": "Uttar Pradesh",
    "u.p.": "Uttar Pradesh",
    "wb": "West Bengal",
    "westbengal": "West Bengal",
    "orissa": "Odisha",
    "pondicherry": "Puducherry",
    "uttaranchal": "Uttarakhand",
    "chattisgarh": "Chhattisgarh",
    "chhatisgarh": "Chhattisgarh",
    "jammu & kashmir": "Jammu and Kashmir",
    "j&k": "Jammu and Kashmir",
    "andaman & nicobar": "Andaman and Nicobar Islands",
    "andaman & nicobar islands": "Andaman and Nicobar Islands",
    "daman and diu": "Dadra and Nagar Haveli and Daman and Diu",
    "dadra and nagar haveli": "Dadra and Nagar Haveli and Daman and Diu",
}

INDIA_LAT_MIN, INDIA_LAT_MAX = 6.0, 38.5
INDIA_LON_MIN, INDIA_LON_MAX = 67.0, 98.5


def clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = html.unescape(str(val))
    s = s.replace("\xa0", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    if s.lower() in PLACEHOLDERS:
        return ""
    return s


def strip_inline_placeholders(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"\bdefault\s+city\b", "", s, flags=re.I)
    s = re.sub(r"\bundefined\b", "", s, flags=re.I)
    s = re.sub(r"[\s,;-]+$", "", s)
    s = re.sub(r"^[\s,;-]+", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return "" if s.lower() in PLACEHOLDERS else s


def clean_pincode(val: Any) -> str:
    s = clean_str(val)
    if s.endswith(".0"):
        s = s[:-2]
    m = re.search(r"\b([1-9]\d{5})\b", s)
    return m.group(1) if m else ""


def clean_coords(lat_raw: Any, lon_raw: Any) -> tuple[str, str]:
    ls = clean_str(lat_raw)
    gs = clean_str(lon_raw)
    if not ls or not gs:
        return "", ""
    try:
        lat = float(ls)
        lon = float(gs)
    except ValueError:
        return "", ""
    if lat == 0.0 or lon == 0.0 or abs(lat - lon) < 1e-6:
        return "", ""
    if not (INDIA_LAT_MIN <= lat <= INDIA_LAT_MAX and INDIA_LON_MIN <= lon <= INDIA_LON_MAX):
        return "", ""
    return f"{lat:.6f}".rstrip("0").rstrip("."), f"{lon:.6f}".rstrip("0").rstrip(".")


def clean_city(raw_city: Any, chain: str = "") -> str:
    c = strip_inline_placeholders(clean_str(raw_city)).strip(" ,.;:-")
    if not c:
        return ""
    if chain and chain.lower().split()[0] in c.lower():
        return ""
    if c.isupper() or c.islower():
        c = c.title()
    return c


def clean_state(raw_state: Any) -> str:
    """Clean/normalize an existing state string without external imputation."""
    s = strip_inline_placeholders(clean_str(raw_state))
    if not s:
        return ""
    s = re.sub(r"\b[1-9]\d{5}\b", "", s)
    s = re.sub(r"\bpin\s*code\b", "", s, flags=re.I)
    s = re.sub(r"\bindia\b", "", s, flags=re.I)
    s = re.sub(r"\s{2,}", " ", s).strip(" ,-")
    low = s.lower()
    if low in STATE_ALIASES:
        return STATE_ALIASES[low]
    if low in CANONICAL_STATES:
        return " ".join(w if w in {"and", "of"} else w.capitalize() for w in low.split())
    for canon in sorted(CANONICAL_STATES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(canon)}\b", low):
            return " ".join(w if w in {"and", "of"} else w.capitalize() for w in canon.split())
    # If raw_state was actually a city/district (e.g. Apollo's 'Chennai'), return ""
    return ""


def clean_store_name(chain: str, raw_name: Any, keyword: str) -> str:
    sn = strip_inline_placeholders(clean_str(raw_name))
    sn = re.sub(r"\bNP_[A-Z0-9_]+\b", "", sn).strip(" -_")
    if not sn:
        return ""
    if keyword in sn.lower():
        sn = re.sub(r"\s*-\s*", " - ", sn)
        return re.sub(r"\s{2,}", " ", sn).strip()
    return f"{chain} - {sn}"


FILE_CONFIGS = [
    ("1mg_stores.csv", "1mg_stores_clean.csv", "Tata 1mg", "store_name", "1mg", "city", "state"),
    ("apollo_stores.csv", "apollo_stores_clean.csv", "Apollo Pharmacy", "store_name", "apollo", "city", "state"),
    ("davaindia_stores.csv", "davaindia_stores_clean.csv", "DavaIndia", "business_name", "davaindia", "city", "state"),
    ("genericart_stores.csv", "genericart_stores_clean.csv", "Genericart Medicine", "store_name", "genericart", "city", "state"),
    ("medkart_stores.csv", "medkart_stores_clean.csv", "Medkart Pharmacy", "store_name", "medkart", "city", None),
    ("medplus_stores.csv", "medplus_stores_clean.csv", "MedPlus", "name", "medplus", "city", "state"),
    ("netmeds_stores.csv", "netmeds_stores_clean.csv", "Netmeds Pharmacy", "store_name", "netmeds", "city", "state"),
    ("pharmeasy_stores.csv", "pharmeasy_stores_clean.csv", "PharmEasy", "name", "pharmeasy", "city", "state"),
    ("wellness_forever_stores.csv", "wellness_forever_stores_clean.csv", "Wellness Forever", "store_name", "wellness", "city", "state"),
    ("zeelab_stores.csv", "zeelab_stores_clean.csv", "Zeelab Pharmacy", "store_name", "zeelab", None, "state"),
]


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    total_rows = 0

    for src_name, dst_name, chain, sn_col, kw, city_col, state_col in FILE_CONFIGS:
        src_path = STORE_DIR / src_name
        dst_path = OUT_DIR / dst_name
        rows_out: list[dict[str, str]] = []

        with src_path.open("r", encoding="utf-8", errors="replace", newline="") as fin:
            for r in csv.DictReader(fin):
                raw_sn = clean_str(r.get(sn_col, ""))
                if chain == "DavaIndia":
                    raw_sn = re.sub(r"davaindia\s+genr?ic\s+pharmacy", "DavaIndia Generic Pharmacy", raw_sn, flags=re.I)

                lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
                rows_out.append({
                    "chain": chain,
                    "sector": "private",
                    "store_name": clean_store_name(chain, raw_sn, kw),
                    "lat": lat,
                    "lon": lon,
                    "pincode": clean_pincode(r.get("pincode")),
                    "city": clean_city(r.get(city_col, ""), chain=chain) if city_col else "",
                    "district": "",
                    "state": clean_state(r.get(state_col, "")) if state_col else "",
                })

        with dst_path.open("w", encoding="utf-8", newline="") as fout:
            writer = csv.DictWriter(fout, fieldnames=OUTPUT_COLUMNS, quoting=csv.QUOTE_ALL)
            writer.writeheader()
            writer.writerows(rows_out)

        total_rows += len(rows_out)
        print(f"{dst_name:32s}: {len(rows_out):5,} rows")

    logger.info(f"Exported 10 clean Kaggle CSVs ({total_rows:,} total rows) -> {OUT_DIR}")


if __name__ == "__main__":
    main()
