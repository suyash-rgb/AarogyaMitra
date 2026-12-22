"""Build a cleaned, unified private pharmacy stores CSV from the 10 raw store CSVs.

Reads the 10 individual CSVs in ``datasets/new_medicine_pipeline/Private Pharmacy Stores``
in read-only mode (leaving all source files untouched) and writes:
``datasets/new_medicine_pipeline/unified_private_pharmacy_stores.csv``

Target columns (exact order):
    brand_name, store_name, full_address, city, state, phone_no,
    pincode, maps_url, latitude, longitude, operating_hours
"""

from __future__ import annotations

import csv
import html
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("unify_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
STORE_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline" / "Private Pharmacy Stores"
OUT_CSV = BASE_DIR / "datasets" / "new_medicine_pipeline" / "unified_private_pharmacy_stores.csv"

TARGET_COLUMNS = [
    "brand_name",
    "store_name",
    "full_address",
    "city",
    "state",
    "phone_no",
    "pincode",
    "maps_url",
    "latitude",
    "longitude",
    "operating_hours",
]

PLACEHOLDER_STRINGS = {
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
    "maharashtra pin code": "Maharashtra",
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
    "u.p": "Uttar Pradesh",
    "wb": "West Bengal",
    "westbengal": "West Bengal",
    "orissa": "Odisha",
    "pondicherry": "Puducherry",
    "uttaranchal": "Uttarakhand",
    "uk": "Uttarakhand",
    "chattisgarh": "Chhattisgarh",
    "chhatisgarh": "Chhattisgarh",
    "chhattisgarh": "Chhattisgarh",
    "jammu & kashmir": "Jammu and Kashmir",
    "j&k": "Jammu and Kashmir",
    "j & k": "Jammu and Kashmir",
    "andaman & nicobar": "Andaman and Nicobar Islands",
    "andaman & nicobar islands": "Andaman and Nicobar Islands",
    "daman and diu": "Dadra and Nagar Haveli and Daman and Diu",
    "daman & diu": "Dadra and Nagar Haveli and Daman and Diu",
    "dadra and nagar haveli": "Dadra and Nagar Haveli and Daman and Diu",
    "dadra & nagar haveli": "Dadra and Nagar Haveli and Daman and Diu",
    "mp": "Madhya Pradesh",
    "rj": "Rajasthan",
    "gj": "Gujarat",
    "hr": "Haryana",
    "pb": "Punjab",
    "kl": "Kerala",
    "br": "Bihar",
    "jh": "Jharkhand",
    "hp": "Himachal Pradesh",
    "ga": "Goa",
}

# Unambiguous India Post 2-digit & 3-digit pincode prefixes -> Canonical State
PIN3_TO_STATE = {
    "134": "Haryana",
    "136": "Haryana",
    "135": "Haryana",
    "132": "Haryana",
    "131": "Haryana",
    "133": "Haryana",
    "160": "Chandigarh",
    "194": "Ladakh",
    "248": "Uttarakhand",
    "249": "Uttarakhand",
    "246": "Uttarakhand",
    "244": "Uttar Pradesh",
    "262": "Uttarakhand",
    "263": "Uttarakhand",
    "396": "Gujarat",
    "403": "Goa",
    "605": "Puducherry",
    "737": "Sikkim",
    "744": "Andaman and Nicobar Islands",
    "793": "Meghalaya",
    "794": "Meghalaya",
    "795": "Manipur",
    "796": "Mizoram",
    "797": "Nagaland",
    "798": "Nagaland",
    "799": "Tripura",
    "790": "Arunachal Pradesh",
    "791": "Arunachal Pradesh",
    "792": "Arunachal Pradesh",
    "814": "Jharkhand",
    "815": "Jharkhand",
    "816": "Jharkhand",
}

PIN2_TO_STATE = {
    "11": "Delhi",
    "12": "Haryana",
    "14": "Punjab",
    "15": "Punjab",
    "16": "Chandigarh",
    "17": "Himachal Pradesh",
    "18": "Jammu and Kashmir",
    "19": "Jammu and Kashmir",
    "20": "Uttar Pradesh",
    "21": "Uttar Pradesh",
    "22": "Uttar Pradesh",
    "23": "Uttar Pradesh",
    "25": "Uttar Pradesh",
    "27": "Uttar Pradesh",
    "28": "Uttar Pradesh",
    "30": "Rajasthan",
    "31": "Rajasthan",
    "32": "Rajasthan",
    "33": "Rajasthan",
    "34": "Rajasthan",
    "36": "Gujarat",
    "37": "Gujarat",
    "38": "Gujarat",
    "39": "Gujarat",
    "40": "Maharashtra",
    "41": "Maharashtra",
    "42": "Maharashtra",
    "43": "Maharashtra",
    "44": "Maharashtra",
    "45": "Madhya Pradesh",
    "46": "Madhya Pradesh",
    "47": "Madhya Pradesh",
    "48": "Madhya Pradesh",
    "49": "Chhattisgarh",
    "50": "Telangana",
    "51": "Andhra Pradesh",
    "52": "Andhra Pradesh",
    "53": "Andhra Pradesh",
    "56": "Karnataka",
    "57": "Karnataka",
    "58": "Karnataka",
    "59": "Karnataka",
    "60": "Tamil Nadu",
    "61": "Tamil Nadu",
    "62": "Tamil Nadu",
    "63": "Tamil Nadu",
    "64": "Tamil Nadu",
    "67": "Kerala",
    "68": "Kerala",
    "69": "Kerala",
    "70": "West Bengal",
    "71": "West Bengal",
    "72": "West Bengal",
    "73": "West Bengal",
    "74": "West Bengal",
    "75": "Odisha",
    "76": "Odisha",
    "77": "Odisha",
    "78": "Assam",
    "80": "Bihar",
    "82": "Jharkhand",
    "83": "Jharkhand",
    "84": "Bihar",
    "85": "Bihar",
}

# India bounding box (excluding 0,0 and out-of-country outliers)
INDIA_LAT_MIN, INDIA_LAT_MAX = 6.0, 38.5
INDIA_LON_MIN, INDIA_LON_MAX = 67.0, 98.5


def clean_text(val: Any) -> str:
    """Normalize whitespace, non-breaking spaces, HTML entities, and placeholders."""
    if val is None:
        return ""
    s = html.unescape(str(val))
    s = s.replace("\xa0", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r"&#+", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    if s.lower() in PLACEHOLDER_STRINGS:
        return ""
    return s


def extract_pincode_from_text(s: str) -> str:
    """Find a 6-digit Indian pincode even after punctuation like '.508377' or '-587201'."""
    if not s:
        return ""
    m = re.search(r"(?<!\d)([1-9]\d{5})(?!\d)", s)
    return m.group(1) if m else ""


def strip_placeholders_inline(s: str) -> str:
    """Remove inline 'Default City' / 'undefined' markers left inside Apollo fields."""
    if not s:
        return ""
    s = re.sub(r"\bdefault\s+city\b", "", s, flags=re.I)
    s = re.sub(r"\bundefined\b", "", s, flags=re.I)
    s = re.sub(r"[\s,;-]+$", "", s)
    s = re.sub(r"^[\s,;-]+", "", s)
    s = re.sub(r",\s*,+", ",", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return "" if s.lower() in PLACEHOLDER_STRINGS else s


def clean_pincode(val: Any) -> str:
    """Extract valid 6-digit Indian pincode or return empty string."""
    s = clean_text(val)
    if s.endswith(".0"):
        s = s[:-2]
    m = re.search(r"\b([1-9]\d{5})\b", s)
    return m.group(1) if m else ""


def clean_coords(lat_raw: Any, lon_raw: Any) -> tuple[str, str]:
    """Validate Indian lat/lon coordinates; replace 0/invalid/lat==lon with empty."""
    ls = clean_text(lat_raw)
    gs = clean_text(lon_raw)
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


def clean_phone(val: Any) -> str:
    """Normalize primary phone number cleanly (10-digit mobile, toll-free, or landline)."""
    s = clean_text(val)
    if not s:
        return ""
    # Take first phone if delimited by comma or slash
    s = re.split(r"[,/|]", s)[0].strip()
    digits = re.sub(r"\D", "", s)
    if not digits or len(digits) < 6:
        return ""
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return digits[1:]
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return digits[2:]
    if len(digits) == 10 and digits[0] in "6789":
        return digits
    if digits.startswith("1800") and 10 <= len(digits) <= 12:
        return digits
    # Keep formatted landline or compact digits
    return digits if len(digits) >= 8 else ""


def canonicalize_state(raw_state: str, pincode: str = "", city: str = "", city_to_state: dict[str, str] | None = None) -> str:
    """Resolve raw state into a canonical Indian State/UT name."""
    s = strip_placeholders_inline(clean_text(raw_state))
    # Remove trailing pincode, "Pin Code", "India", or city glued onto state (e.g., "Karnataka 560029")
    s = re.sub(r"\b[1-9]\d{5}\b", "", s)
    s = re.sub(r"\bpin\s*code\b", "", s, flags=re.I)
    s = re.sub(r"\bindia\b", "", s, flags=re.I)
    s = re.sub(r"\s{2,}", " ", s).strip(" ,-")

    # Check direct canonical match or alias
    low = s.lower()
    if low in STATE_ALIASES:
        return STATE_ALIASES[low]
    if low in CANONICAL_STATES:
        return " ".join(w if w in {"and", "of"} else w.capitalize() for w in low.split())

    # Check if any canonical state name appears as whole words inside messy string
    # e.g. "Bengaluru Bangalore Karnataka" -> "Karnataka"
    for canon in sorted(CANONICAL_STATES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(canon)}\b", low):
            return " ".join(w if w in {"and", "of"} else w.capitalize() for w in canon.split())

    # Fallback 1: unambiguous pincode prefix (2/3 digits)
    if pincode:
        if pincode[:3] in PIN3_TO_STATE:
            return PIN3_TO_STATE[pincode[:3]]
        if pincode[:2] in PIN2_TO_STATE:
            return PIN2_TO_STATE[pincode[:2]]

    # Fallback 2: resolved city -> state lookup (handles Apollo's city-in-state!)
    if city_to_state:
        for candidate in (city, s):
            ck = clean_text(candidate).lower()
            if ck in city_to_state:
                return city_to_state[ck]

    return ""


def clean_city(raw_city: str, brand_name: str = "") -> str:
    """Normalize city text and strip placeholder/brand leakage."""
    c = strip_placeholders_inline(clean_text(raw_city)).strip(" ,.;:-")
    if not c:
        return ""
    if brand_name and brand_name.lower() in c.lower():
        return ""
    # Fix all-caps cities (preserve abbreviations only where needed)
    if c.isupper() or c.islower():
        c = c.title()
    return c


def dedupe_address_segments(parts: list[str]) -> str:
    """Join address parts while skipping duplicates, substrings, and noisy tokens."""
    cleaned_tokens: list[str] = []
    seen_norm: set[str] = set()
    acc_lower = ""

    for raw in parts:
        seg = strip_placeholders_inline(clean_text(raw))
        if not seg:
            continue
        # Remove trailing ", India"
        seg = re.sub(r",?\s*\bIndia\b\.?$", "", seg, flags=re.I).strip(" ,-")
        if not seg:
            continue
        for sub in [x.strip(" ,") for x in seg.split(",")]:
            if not sub or sub.lower() in PLACEHOLDER_STRINGS:
                continue
            norm = re.sub(r"[^a-z0-9]", "", sub.lower())
            if not norm or norm in seen_norm:
                continue
            # Avoid appending short city/landmark/state if already present in accumulated address
            if acc_lower and len(sub) >= 3 and re.search(rf"(?<!\w){re.escape(sub.lower())}(?!\w)", acc_lower):
                continue
            cleaned_tokens.append(sub)
            seen_norm.add(norm)
            acc_lower = ", ".join(cleaned_tokens).lower()

    result = ", ".join(cleaned_tokens)
    result = re.sub(r"\s{2,}", " ", result).strip(" ,-")
    return result


def parse_apollo_url(url: str) -> tuple[str, str]:
    """Extract (city_from_url, store_branch_from_url) from Apollo store URL."""
    m = re.search(r"/medical-stores/([^/]+)/([^/?#]+)", url or "")
    if not m:
        return "", ""
    city_slug, store_slug = m.group(1), m.group(2)
    city = city_slug.replace("_", " ").replace("-", " ").strip(" ,.;:-").title()
    # Strip leading apollo_pharmacy_ and trailing numeric id
    branch = re.sub(r"^apollo_pharmacy_", "", store_slug, flags=re.I)
    branch = re.sub(r"-\d+$", "", branch)
    branch = branch.replace("_", " ").replace("-", " ").strip(" ,.;:-").title()
    return city, branch


def format_hours_12h(hhmm: str) -> str:
    """Format '07:00' or '23:30' or '09:00 AM' cleanly to '07:00 AM' / '11:30 PM'."""
    s = clean_text(hhmm)
    if not s:
        return ""
    if "am" in s.lower() or "pm" in s.lower():
        return re.sub(r"\s+", " ", s.upper())
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if not m:
        return s
    h, mn = int(m.group(1)), int(m.group(2))
    if h == 0 and mn == 0:
        return "12:00 AM"
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12:02d}:{mn:02d} {suffix}"


def clean_zeelab_hours(raw: str) -> str:
    """Normalize '8:30am - 10:30pm' -> '08:30 AM - 10:30 PM'."""
    s = clean_text(raw)
    if not s:
        return ""
    m = re.match(r"(\d{1,2}):(\d{2})\s*([ap]m)\s*-\s*(\d{1,2}):(\d{2})\s*([ap]m)", s, flags=re.I)
    if m:
        h1, m1, ap1, h2, m2, ap2 = m.groups()
        return f"{int(h1):02d}:{m1} {ap1.upper()} - {int(h2):02d}:{m2} {ap2.upper()}"
    return s


def prefix_brand(brand_name: str, store_name: str, keyword: str | None = None) -> str:
    """Ensure store_name carries brand_name (Brand - Locality) if missing."""
    sn = strip_placeholders_inline(clean_text(store_name))
    kw = (keyword or brand_name).lower()
    if not sn:
        return brand_name
    if kw in sn.lower():
        # Clean spacing around hyphen if present
        sn = re.sub(r"\s*-\s*", " - ", sn)
        return re.sub(r"\s{2,}", " ", sn).strip()
    return f"{brand_name} - {sn}"


def build_city_to_state_map() -> dict[str, str]:
    """Build city -> canonical state dictionary from cleaner reference CSVs + common cities."""
    votes: dict[str, Counter] = defaultdict(Counter)
    ref_files = [
        ("1mg_stores.csv", "city", "state"),
        ("davaindia_stores.csv", "city", "state"),
        ("medplus_stores.csv", "city", "state"),
        ("wellness_forever_stores.csv", "city", "state"),
        ("netmeds_stores.csv", "city", "state"),
        ("genericart_stores.csv", "city", "state"),
    ]
    for fn, c_col, s_col in ref_files:
        p = STORE_DIR / fn
        if not p.exists():
            continue
        with p.open(encoding="utf-8", errors="replace", newline="") as fp:
            for row in csv.DictReader(fp):
                c = clean_city(row.get(c_col, ""))
                st = canonicalize_state(row.get(s_col, ""), clean_pincode(row.get("pincode", "")))
                if c and st:
                    votes[c.lower()][st] += 1

    mapping = {c: cnt.most_common(1)[0][0] for c, cnt in votes.items()}
    # Supplement common Indian cities/districts seen in Apollo & Medkart
    mapping.update({
        "achampet": "Telangana",
        "addanki": "Andhra Pradesh",
        "adoni": "Andhra Pradesh",
        "ahmedabad": "Gujarat",
        "alair": "Telangana",
        "allahabad": "Uttar Pradesh",
        "amalapuram": "Andhra Pradesh",
        "amangal": "Telangana",
        "ambasamudram": "Tamil Nadu",
        "anand": "Gujarat",
        "anantapur": "Andhra Pradesh",
        "anupuram": "Tamil Nadu",
        "arambagh": "West Bengal",
        "ariyalur": "Tamil Nadu",
        "ashok nagar": "Tamil Nadu",
        "aswapuram": "Telangana",
        "atmakur": "Andhra Pradesh",
        "ayyagaripeta": "Andhra Pradesh",
        "azhagappapuram": "Tamil Nadu",
        "badepalle": "Telangana",
        "badkulla": "West Bengal",
        "badvel": "Andhra Pradesh",
        "baireddipalle": "Andhra Pradesh",
        "balijipeta": "Andhra Pradesh",
        "balikuda": "Odisha",
        "ballepalli": "Telangana",
        "bangalore": "Karnataka",
        "bardhaman": "West Bengal",
        "bejjanki": "Telangana",
        "bellary": "Karnataka",
        "bengaluru": "Karnataka",
        "bengaluru urban": "Karnataka",
        "betamcherla": "Andhra Pradesh",
        "bhadrachalam": "Telangana",
        "bhainsa": "Telangana",
        "bhimavaram": "Andhra Pradesh",
        "bhopal": "Madhya Pradesh",
        "bhubaneswar": "Odisha",
        "bhuktapur": "Telangana",
        "bijapur": "Karnataka",
        "bobbili": "Andhra Pradesh",
        "boichi": "West Bengal",
        "byasanagar": "Odisha",
        "central delhi": "Delhi",
        "chandigarh": "Chandigarh",
        "chandipur": "Odisha",
        "channapatna": "Karnataka",
        "chatra": "Odisha",
        "chegunta": "Telangana",
        "chennai": "Tamil Nadu",
        "chilakaluripet": "Andhra Pradesh",
        "chinnamandem": "Andhra Pradesh",
        "chinnasalem": "Tamil Nadu",
        "chittoor": "Andhra Pradesh",
        "coimbatore": "Tamil Nadu",
        "darjeeling": "West Bengal",
        "darjeeling dist": "West Bengal",
        "darjeeling dist.": "West Bengal",
        "delhi": "Delhi",
        "delhi-ncr": "Delhi",
        "dhaniakhali": "West Bengal",
        "dharmapuri": "Tamil Nadu",
        "dharmavaram": "Andhra Pradesh",
        "dharwad": "Karnataka",
        "dhone": "Andhra Pradesh",
        "duttapukur": "West Bengal",
        "dwaraka tirumala": "Andhra Pradesh",
        "east godavari": "Andhra Pradesh",
        "elur": "Andhra Pradesh",
        "eturnagaram": "Telangana",
        "gadwal": "Telangana",
        "gagillapur": "Telangana",
        "gandhari": "Telangana",
        "gandhinagar": "Gujarat",
        "giddalur": "Andhra Pradesh",
        "gingee": "Tamil Nadu",
        "goa": "Goa",
        "gooty": "Andhra Pradesh",
        "gudur": "Andhra Pradesh",
        "gulbarga": "Karnataka",
        "guntakal": "Andhra Pradesh",
        "guntur": "Andhra Pradesh",
        "guptibara": "West Bengal",
        "haldia": "West Bengal",
        "hayathnagar": "Telangana",
        "hazira": "Gujarat",
        "hindupur": "Andhra Pradesh",
        "hindupuram": "Andhra Pradesh",
        "hyderabad": "Telangana",
        "hyderabad airport": "Telangana",
        "jagtial": "Telangana",
        "jaipur": "Rajasthan",
        "jammikunta": "Telangana",
        "jamnagar": "Gujarat",
        "jangaon": "Telangana",
        "jannaram": "Telangana",
        "jauligrant": "Uttarakhand",
        "jharsuguda": "Odisha",
        "k v rangareddy": "Telangana",
        "kadapa": "Andhra Pradesh",
        "kadiri": "Andhra Pradesh",
        "kaliachak": "West Bengal",
        "kaliapani": "Odisha",
        "kalikiri": "Andhra Pradesh",
        "kallakurichi": "Tamil Nadu",
        "kamareddy": "Telangana",
        "kanakapura": "Karnataka",
        "kanchipuram": "Tamil Nadu",
        "kanipakam": "Andhra Pradesh",
        "kannamangalam": "Tamil Nadu",
        "karempudi": "Andhra Pradesh",
        "karungal": "Tamil Nadu",
        "kasibugga": "Andhra Pradesh",
        "kaveripattinam": "Tamil Nadu",
        "kendujhar": "Odisha",
        "khajipet sunkesula": "Andhra Pradesh",
        "khammam": "Telangana",
        "khordha": "Odisha",
        "kolar": "Karnataka",
        "kolkata": "West Bengal",
        "konda mallepally": "Telangana",
        "kondapur": "Telangana",
        "koratla": "Telangana",
        "korba": "Chhattisgarh",
        "korwa": "Uttar Pradesh",
        "kosgi": "Telangana",
        "kothagudem": "Telangana",
        "kothakota": "Telangana",
        "krishna": "Andhra Pradesh",
        "krishna nagar wb": "West Bengal",
        "kuntloor": "Telangana",
        "kuppam": "Andhra Pradesh",
        "kurnool": "Andhra Pradesh",
        "madanapalle": "Andhra Pradesh",
        "madhira": "Telangana",
        "madhuban": "West Bengal",
        "madurai": "Tamil Nadu",
        "mahaboob nagar": "Telangana",
        "malkajgiri": "Telangana",
        "mancherial": "Telangana",
        "manneguda": "Telangana",
        "marthandam": "Tamil Nadu",
        "maslandapur": "West Bengal",
        "miyapur": "Telangana",
        "mogra": "West Bengal",
        "mudichur": "Tamil Nadu",
        "mukpal": "Telangana",
        "mulbagal": "Karnataka",
        "mumbai": "Maharashtra",
        "nadiad": "Gujarat",
        "nagapattinam": "Tamil Nadu",
        "nagpur": "Maharashtra",
        "nahan": "Himachal Pradesh",
        "nalgonda": "Telangana",
        "narasannapeta": "Andhra Pradesh",
        "narayanpet": "Telangana",
        "narsingi": "Telangana",
        "navi mumbai": "Maharashtra",
        "nekkonda": "Telangana",
        "nelakondapally": "Telangana",
        "new delhi": "Delhi",
        "nidadavole": "Andhra Pradesh",
        "nirmal": "Telangana",
        "north 24 parganas": "West Bengal",
        "omalur": "Tamil Nadu",
        "palakonda": "Andhra Pradesh",
        "palamaner": "Andhra Pradesh",
        "paravada": "Andhra Pradesh",
        "parvathipuram": "Andhra Pradesh",
        "patha patnam": "Andhra Pradesh",
        "pennagaram": "Tamil Nadu",
        "peraiyur": "Tamil Nadu",
        "pichatur": "Andhra Pradesh",
        "pileru": "Andhra Pradesh",
        "pitlam": "Telangana",
        "polur": "Tamil Nadu",
        "prakasam": "Andhra Pradesh",
        "proddatur": "Andhra Pradesh",
        "proddutur": "Andhra Pradesh",
        "pulivendula": "Andhra Pradesh",
        "pune": "Maharashtra",
        "raichoti": "Andhra Pradesh",
        "raichur": "Karnataka",
        "raidighi": "West Bengal",
        "rajamahendravaram": "Andhra Pradesh",
        "rajampet": "Andhra Pradesh",
        "rajkot": "Gujarat",
        "rampura phul": "Punjab",
        "ranebennur": "Karnataka",
        "rayadurgam": "Andhra Pradesh",
        "razole": "Andhra Pradesh",
        "salem": "Tamil Nadu",
        "sankarapuram": "Tamil Nadu",
        "sathupally": "Telangana",
        "sattenapalle": "Andhra Pradesh",
        "shadnagar": "Telangana",
        "shanthinagar": "Telangana",
        "shirdi": "Maharashtra",
        "siliguri": "West Bengal",
        "siliguri dist": "West Bengal",
        "siliguri dist.": "West Bengal",
        "sinnar": "Maharashtra",
        "sivaganga": "Tamil Nadu",
        "sivaraopeta": "Andhra Pradesh",
        "sullurupeta": "Andhra Pradesh",
        "tadepalligudem": "Andhra Pradesh",
        "talcher": "Odisha",
        "tarkeshwar": "West Bengal",
        "tekkali": "Andhra Pradesh",
        "thanjavur": "Tamil Nadu",
        "theni": "Tamil Nadu",
        "thirukoilure": "Tamil Nadu",
        "thirunagar": "Tamil Nadu",
        "thuraiyur": "Tamil Nadu",
        "tiruchirappalli": "Tamil Nadu",
        "tirunelveli": "Tamil Nadu",
        "tiruvallur": "Tamil Nadu",
        "tripura": "Tripura",
        "uluberia": "West Bengal",
        "utnur": "Telangana",
        "vadodara": "Gujarat",
        "vallioor": "Tamil Nadu",
        "valsad": "Gujarat",
        "vapi": "Gujarat",
        "vayalpadu": "Andhra Pradesh",
        "vellore": "Tamil Nadu",
        "venkatagiri": "Andhra Pradesh",
        "venkatagirikota": "Andhra Pradesh",
        "vettavalam": "Tamil Nadu",
        "vidya nagar": "Karnataka",
        "vijayawada": "Andhra Pradesh",
        "vinayagar nagar": "Tamil Nadu",
        "vinjamur": "Andhra Pradesh",
        "vinukonda": "Andhra Pradesh",
        "virudhachalam": "Tamil Nadu",
        "virudhunagar": "Tamil Nadu",
        "visakhapatnam": "Andhra Pradesh",
        "west godavari": "Andhra Pradesh",
        "yacharam": "Telangana",
        "yadiki": "Andhra Pradesh",
        "yellandu": "Telangana",
        "yellareddy": "Telangana",
        "yemmiganur": "Andhra Pradesh",
    })
    return mapping


def is_pin_state_consistent(pincode: str, state: str) -> bool:
    """Return True if pincode matches expected state prefix (or prefix is unknown)."""
    if not pincode or not state:
        return True
    exp3 = PIN3_TO_STATE.get(pincode[:3])
    if exp3:
        return exp3.lower() == state.lower()
    exp2 = PIN2_TO_STATE.get(pincode[:2])
    if not exp2:
        return True
    # Shared 2-digit prefix allowances
    shared = {
        "13": {"Haryana", "Chandigarh", "Punjab"},
        "14": {"Punjab", "Chandigarh"},
        "16": {"Chandigarh", "Punjab"},
        "19": {"Jammu and Kashmir", "Ladakh"},
        "24": {"Uttar Pradesh", "Uttarakhand"},
        "26": {"Uttar Pradesh", "Uttarakhand"},
        "39": {"Gujarat", "Dadra and Nagar Haveli and Daman and Diu"},
        "40": {"Maharashtra", "Goa"},
        "60": {"Tamil Nadu", "Puducherry"},
        "67": {"Kerala", "Lakshadweep"},
        "68": {"Kerala", "Lakshadweep"},
        "73": {"West Bengal", "Sikkim"},
        "74": {"West Bengal", "Andaman and Nicobar Islands"},
        "78": {"Assam", "Arunachal Pradesh"},
        "79": {"Assam", "Meghalaya", "Manipur", "Mizoram", "Nagaland", "Tripura", "Arunachal Pradesh"},
        "81": {"Bihar", "Jharkhand"},
    }
    allowed = shared.get(pincode[:2], {exp2})
    return state in allowed


def main() -> None:
    city_to_state = build_city_to_state_map()
    unified: list[dict[str, str]] = []
    stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    seen_dedupe: set[tuple[str, str, str, str]] = set()
    seen_ids: set[tuple[str, str]] = set()

    def add_record(brand: str, rec: dict[str, str], dedupe_id: str = "") -> None:
        if dedupe_id:
            id_key = (brand, dedupe_id)
            if id_key in seen_ids:
                stats[brand]["dropped_duplicates"] += 1
                return
            seen_ids.add(id_key)
        key = (
            brand,
            rec["store_name"].lower(),
            rec["pincode"],
            rec["full_address"][:80].lower(),
        )
        if key in seen_dedupe:
            stats[brand]["dropped_duplicates"] += 1
            return
        seen_dedupe.add(key)
        unified.append(rec)
        stats[brand]["kept"] += 1

    # 1. Tata 1mg
    with (STORE_DIR / "1mg_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            if "CLOSED_PERMANENTLY" in (r.get("open_status") or ""):
                stats["Tata 1mg"]["dropped_closed"] += 1
                continue
            city = clean_city(r.get("city", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = clean_text(r.get("store_name", ""))
            # Strip trailing internal code like NP_DEL_EPN_25
            sn = re.sub(r"\bNP_[A-Z0-9_]+\b", "", sn).strip(" -_")
            if sn.lower() in {"tata 1mg pharmacy & lab tests", "tata 1mg pharmacy & lab test"}:
                slug = clean_text(r.get("public_slug", ""))
                slug_loc = re.sub(r"-[a-f0-9]{10,}$", "", slug)
                slug_loc = re.sub(r"^tata-1mg-", "", slug_loc)
                if city and slug_loc.endswith("-" + city.lower().replace(" ", "-")):
                    slug_loc = slug_loc[: -(len(city) + 1)]
                loc_title = slug_loc.replace("-", " ").strip().title()
                sn = f"Tata 1mg Pharmacy & Lab Tests - {loc_title}" if loc_title else "Tata 1mg Pharmacy & Lab Tests"
            else:
                sn = prefix_brand("Tata 1mg", sn, "1mg")

            opens = clean_text(r.get("opens", ""))
            closes = clean_text(r.get("closes", ""))
            if "{'hours': 24}" in closes or (opens == "00:00" and "24" in closes):
                hours = "24 Hours"
            elif opens and closes:
                hours = f"{format_hours_12h(opens)} - {format_hours_12h(closes)}"
            else:
                hours = ""

            addr = dedupe_address_segments([r.get("line1", ""), city, state])
            add_record("Tata 1mg", {
                "brand_name": "Tata 1mg",
                "store_name": sn,
                "full_address": addr,
                "city": city,
                "state": state,
                "phone_no": clean_phone(r.get("phone_number")),
                "pincode": pin,
                "maps_url": clean_text(r.get("maps_uri")),
                "latitude": lat,
                "longitude": lon,
                "operating_hours": hours,
            }, dedupe_id=clean_text(r.get("public_store_id")))

    # 2. Apollo Pharmacy
    with (STORE_DIR / "apollo_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            url_city, url_branch = parse_apollo_url(r.get("url", ""))
            raw_city = clean_city(r.get("city", ""))
            if not raw_city:
                raw_city = url_city
                stats["Apollo Pharmacy"]["city_backfilled_from_url"] += 1

            raw_sn = strip_placeholders_inline(clean_text(r.get("store_name", "")))
            if not raw_sn or raw_sn.lower().startswith("apollo pharmacy") and len(raw_sn) <= 18:
                raw_sn = url_branch
                stats["Apollo Pharmacy"]["store_name_backfilled_from_url"] += 1
            sn = prefix_brand("Apollo Pharmacy", raw_sn, "apollo")

            st_addr = strip_placeholders_inline(clean_text(r.get("street_address", "")))
            jl_raw = re.sub(r"^Apollo Pharmacy\s*-\s*", "", clean_text(r.get("jsonld_name", "")), flags=re.I)
            jl_addr = strip_placeholders_inline(jl_raw)

            # Use jsonld_name when richer or when street_address is missing
            best_addr = jl_addr if len(jl_addr) > len(st_addr) else st_addr
            if not best_addr:
                best_addr = dedupe_address_segments([url_branch, raw_city])
                stats["Apollo Pharmacy"]["address_backfilled_from_url"] += 1
            else:
                best_addr = dedupe_address_segments([best_addr, raw_city])

            pin = clean_pincode(r.get("pincode", ""))
            if not pin:
                pin = extract_pincode_from_text(best_addr)
                if pin:
                    stats["Apollo Pharmacy"]["pincode_backfilled_from_addr"] += 1
            # Prefer explicit state name embedded in address before generic town->state fallback
            state = ""
            for canon in sorted(CANONICAL_STATES, key=len, reverse=True):
                if re.search(rf"\b{re.escape(canon)}\b", best_addr.lower()):
                    state = " ".join(w if w in {"and", "of"} else w.capitalize() for w in canon.split())
                    break
            if not state:
                state = canonicalize_state(r.get("state", ""), pin, raw_city, city_to_state)
            if not state:
                state = canonicalize_state("", pin, url_city, city_to_state)
            if not state:
                stats["Apollo Pharmacy"]["unresolved_state"] += 1

            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            opens = clean_text(r.get("opens", ""))
            closes = clean_text(r.get("closes", ""))
            days = clean_text(r.get("days_open", ""))
            hours = ""
            if opens and closes:
                hours = f"{format_hours_12h(opens)} - {format_hours_12h(closes)}"
                if "monday" in days.lower() and "sunday" in days.lower():
                    hours += " (Daily)"

            add_record("Apollo Pharmacy", {
                "brand_name": "Apollo Pharmacy",
                "store_name": sn,
                "full_address": best_addr,
                "city": raw_city,
                "state": state,
                "phone_no": clean_phone(r.get("telephone")),
                "pincode": pin,
                "maps_url": "",
                "latitude": lat,
                "longitude": lon,
                "operating_hours": hours,
            }, dedupe_id=clean_text(r.get("store_id")))

    # 3. DavaIndia (6 address attributes combined carefully + dedupe store_code dupes)
    with (STORE_DIR / "davaindia_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            area = clean_text(r.get("area", ""))
            raw_sn = clean_text(r.get("business_name", ""))
            raw_sn = re.sub(r"davaindia\s+genr?ic\s+pharmacy", "DavaIndia Generic Pharmacy", raw_sn, flags=re.I)
            if raw_sn.lower() in {"davaindia generic pharmacy", "davaindia"}:
                loc_suffix = area or city
                sn = f"DavaIndia Generic Pharmacy - {loc_suffix}" if loc_suffix else "DavaIndia Generic Pharmacy"
            else:
                sn = prefix_brand("DavaIndia", raw_sn, "davaindia")

            full_addr = dedupe_address_segments([
                r.get("address", ""),
                r.get("landmark", ""),
                r.get("sub_area", ""),
                area,
                city,
                state,
            ])
            add_record("DavaIndia", {
                "brand_name": "DavaIndia",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": clean_phone(r.get("phone")),
                "pincode": pin,
                "maps_url": "",
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            }, dedupe_id=clean_text(r.get("store_code")) or clean_text(r.get("business_id")))

    # 4. Genericart Medicine
    with (STORE_DIR / "genericart_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""), brand_name="Genericart")
            if not city:
                city = clean_city(r.get("query_city", ""))
                stats["Genericart Medicine"]["city_fixed_from_query_city"] += 1
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = prefix_brand("Genericart Medicine", r.get("store_name", ""), "genericart")
            raw_addr = clean_text(r.get("address", ""))
            # Strip leading duplicated store_name prefix inside OlaMaps address
            if raw_addr.lower().startswith(clean_text(r.get("store_name", "")).lower() + ","):
                raw_addr = raw_addr[len(clean_text(r.get("store_name", ""))) + 1:].strip()
            full_addr = dedupe_address_segments([raw_addr, city, state])
            add_record("Genericart Medicine", {
                "brand_name": "Genericart Medicine",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": "",
                "pincode": pin,
                "maps_url": "",
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            }, dedupe_id=clean_text(r.get("place_id")))

    # 5. Medkart Pharmacy (backfill missing state via city + pincode)
    with (STORE_DIR / "medkart_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state("", pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = prefix_brand("Medkart Pharmacy", r.get("store_name", ""), "medkart")
            full_addr = dedupe_address_segments([r.get("address", ""), city, state])
            add_record("Medkart Pharmacy", {
                "brand_name": "Medkart Pharmacy",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": clean_phone(r.get("phone")),
                "pincode": pin,
                "maps_url": clean_text(r.get("maps_url")),
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            })

    # 6. MedPlus (dedupe locality==city & only append missing locality/city)
    with (STORE_DIR / "medplus_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""))
            locality = clean_city(r.get("locality", ""))
            if locality.lower() == city.lower():
                locality = ""
                stats["MedPlus"]["locality_equals_city_removed"] += 1
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = prefix_brand("MedPlus", r.get("name", ""), "medplus")
            raw_addr = clean_text(r.get("address", ""))
            parts = [raw_addr]
            if locality and locality.lower() not in raw_addr.lower():
                parts.append(locality)
            if city and city.lower() not in raw_addr.lower():
                parts.append(city)
            full_addr = dedupe_address_segments(parts)
            add_record("MedPlus", {
                "brand_name": "MedPlus",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": clean_phone(r.get("phone")),
                "pincode": pin,
                "maps_url": "",
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            }, dedupe_id=clean_text(r.get("store_id")))

    # 7. Netmeds Pharmacy
    with (STORE_DIR / "netmeds_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = prefix_brand("Netmeds Pharmacy", r.get("store_name", ""), "netmeds")
            raw_addr = clean_text(r.get("address", ""))
            if raw_addr.lower().startswith(clean_text(r.get("store_name", "")).lower() + ","):
                raw_addr = raw_addr[len(clean_text(r.get("store_name", ""))) + 1:].strip()
            full_addr = dedupe_address_segments([raw_addr, city, state])
            add_record("Netmeds Pharmacy", {
                "brand_name": "Netmeds Pharmacy",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": "",
                "pincode": pin,
                "maps_url": "",
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            }, dedupe_id=clean_text(r.get("place_id")))

    # 8. PharmEasy (handle OlaMaps cross-city splice anomalies)
    with (STORE_DIR / "pharmeasy_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            if pin and state and not is_pin_state_consistent(pin, state):
                # OlaMaps spliced unrelated pincode/coordinates onto a store text address; null bad geo fields
                stats["PharmEasy"]["nulled_conflicting_geo_olamaps"] += 1
                pin, lat, lon = "", "", ""

            sn = prefix_brand("PharmEasy", r.get("name", ""), "pharmeasy")
            raw_addr = clean_text(r.get("address", ""))
            if raw_addr.lower().startswith(clean_text(r.get("name", "")).lower() + ","):
                raw_addr = raw_addr[len(clean_text(r.get("name", ""))) + 1:].strip()
            full_addr = dedupe_address_segments([raw_addr, city, state])
            add_record("PharmEasy", {
                "brand_name": "PharmEasy",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": "",
                "pincode": pin,
                "maps_url": "",
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            }, dedupe_id=clean_text(r.get("place_id")))

    # 9. Wellness Forever (never fall back to secondary_phone!)
    with (STORE_DIR / "wellness_forever_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            city = clean_city(r.get("city", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, city, city_to_state)
            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = prefix_brand("Wellness Forever", r.get("store_name", ""), "wellness")
            full_addr = dedupe_address_segments([r.get("address", ""), city, state])
            add_record("Wellness Forever", {
                "brand_name": "Wellness Forever",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": clean_phone(r.get("primary_phone")),
                "pincode": pin,
                "maps_url": clean_text(r.get("direction_url")),
                "latitude": lat,
                "longitude": lon,
                "operating_hours": "",
            }, dedupe_id=clean_text(r.get("store_code")))

    # 10. Zeelab Pharmacy (derive city from state/area/pincode + clean "- 401303" addresses)
    with (STORE_DIR / "zeelab_stores.csv").open(encoding="utf-8", errors="replace", newline="") as fp:
        for r in csv.DictReader(fp):
            area = clean_city(r.get("area", ""))
            pin = clean_pincode(r.get("pincode", ""))
            state = canonicalize_state(r.get("state", ""), pin, area, city_to_state)
            if state == "Delhi":
                city = "New Delhi"
            else:
                city = "Nalasopara" if area.lower() == "nalasupara" else area
                # Refine MMR suburban cities mapped under 'Mumbai' in area using address text
                addr_low = clean_text(r.get("address", "")).lower()
                for sub_city in ("navi mumbai", "thane", "kalyan", "dombivli", "dombiwali", "vasai", "virar", "nalasopara", "mira road", "ambernath", "badlapur", "panvel"):
                    if sub_city in addr_low:
                        city = "Dombivli" if sub_city == "dombiwali" else sub_city.title()
                        break

            lat, lon = clean_coords(r.get("latitude"), r.get("longitude"))
            sn = prefix_brand("Zeelab Pharmacy", r.get("store_name", ""), "zeelab")
            raw_addr = clean_text(r.get("address", ""))
            # Remove broken "- 401303" only addresses or redundant trailing "- <pin>"
            if re.fullmatch(r"[-,\s]*\d{6}[-,\s]*", raw_addr):
                raw_addr = ""
                stats["Zeelab Pharmacy"]["empty_hyphen_pincode_addr_cleared"] += 1
            full_addr = dedupe_address_segments([raw_addr, area if area != city else "", city, state])
            add_record("Zeelab Pharmacy", {
                "brand_name": "Zeelab Pharmacy",
                "store_name": sn,
                "full_address": full_addr,
                "city": city,
                "state": state,
                "phone_no": clean_phone(r.get("phone")),
                "pincode": pin,
                "maps_url": clean_text(r.get("maps_url")),
                "latitude": lat,
                "longitude": lon,
                "operating_hours": clean_zeelab_hours(r.get("hours", "")),
            }, dedupe_id=clean_text(r.get("slug")))

    # Write unified CSV with QUOTE_ALL for complete comma/newline safety
    with OUT_CSV.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=TARGET_COLUMNS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(unified)

    logger.info(f"Wrote {len(unified):,} rows -> {OUT_CSV}")
    print("\n=== PER-BRAND SUMMARY ===")
    for b, d in stats.items():
        print(f"  {b:22s}: {dict(d)}")

    print("\n=== UNIFIED NULL / EMPTY COUNTS PER COLUMN ===")
    for col in TARGET_COLUMNS:
        emp = sum(1 for row in unified if not row[col])
        print(f"  {col:18s}: empty={emp:5,} ({emp * 100 / len(unified):.1f}%)")


if __name__ == "__main__":
    main()
