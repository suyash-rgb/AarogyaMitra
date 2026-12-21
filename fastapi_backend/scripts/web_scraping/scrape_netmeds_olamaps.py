"""Collect Netmeds Pharmacy store locations across India via Ola Maps Places API.

Uses `OLA_MAPS_KRUTRIM_CLOUD_API_KEY` from `.env` to query
`/places/v1/autocomplete` across major Indian cities/towns, enriches
optional structured address fields via `/places/v1/details`, deduplicates by
`place_id`, and saves resumably to:
  - datasets/new_medicine_pipeline/netmeds_stores.jsonl
  - datasets/new_medicine_pipeline/netmeds_stores_state.json
  - datasets/new_medicine_pipeline/netmeds_stores.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Set

import httpx

BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("netmeds_olamaps")

DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
STORES_JSONL = DATA_DIR / "netmeds_stores.jsonl"
STATE_JSON = DATA_DIR / "netmeds_stores_state.json"
STORES_CSV = DATA_DIR / "netmeds_stores.csv"

CITIES = [
    "Mumbai", "Delhi", "New Delhi", "Bengaluru", "Hyderabad", "Chennai", "Kolkata",
    "Pune", "Ahmedabad", "Jaipur", "Lucknow", "Kanpur", "Nagpur", "Indore", "Thane",
    "Bhopal", "Visakhapatnam", "Patna", "Vadodara", "Ghaziabad", "Ludhiana", "Agra",
    "Nashik", "Faridabad", "Meerut", "Rajkot", "Varanasi", "Srinagar", "Aurangabad",
    "Dhanbad", "Amritsar", "Navi Mumbai", "Allahabad", "Prayagraj", "Ranchi", "Howrah",
    "Coimbatore", "Jabalpur", "Gwalior", "Vijayawada", "Jodhpur", "Madurai", "Raipur",
    "Kota", "Chandigarh", "Guwahati", "Solapur", "Hubballi", "Mysuru", "Tiruchirappalli",
    "Bareilly", "Aligarh", "Tiruppur", "Moradabad", "Jalandhar", "Bhubaneswar", "Salem",
    "Warangal", "Guntur", "Bhiwandi", "Saharanpur", "Gorakhpur", "Bikaner", "Amravati",
    "Noida", "Greater Noida", "Gurugram", "Jamshedpur", "Bhilai", "Cuttack", "Firozabad",
    "Kochi", "Ernakulam", "Thiruvananthapuram", "Kozhikode", "Thrissur", "Nellore",
    "Bhavnagar", "Dehradun", "Durgapur", "Asansol", "Rourkela", "Nanded", "Kolhapur",
    "Ajmer", "Akola", "Gulbarga", "Jamnagar", "Ujjain", "Loni", "Siliguri", "Jhansi",
    "Ulhasnagar", "Jammu", "Sangli", "Mangaluru", "Erode", "Belagavi", "Ambattur",
    "Tirunelveli", "Malegaon", "Gaya", "Udaipur", "Kakinada", "Davanagere", "Kollam",
]

CSV_FIELDS = [
    "place_id",
    "reference",
    "store_name",
    "address",
    "city",
    "state",
    "pincode",
    "latitude",
    "longitude",
    "types",
    "query_city",
]


def load_seen_ids(jsonl_path: Path) -> Set[str]:
    seen: Set[str] = set()
    if not jsonl_path.exists():
        return seen
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                pid = rec.get("place_id")
                if pid:
                    seen.add(pid)
            except Exception:
                continue
    return seen


def load_done_cities(state_path: Path) -> Set[str]:
    if not state_path.exists():
        return set()
    try:
        return set(json.loads(state_path.read_text(encoding="utf-8")).get("done_cities", []))
    except Exception:
        return set()


def save_done_cities(state_path: Path, done: Set[str]) -> None:
    state_path.write_text(json.dumps({"done_cities": sorted(done)}, indent=2), encoding="utf-8")


def parse_city_state_pin(description: str, terms: List[Dict]) -> tuple[str, str, str]:
    m_pin = re.search(r"\b(\d{6})\b", description or "")
    pincode = m_pin.group(1) if m_pin else ""
    vals = [str(t.get("value") or "").strip() for t in (terms or []) if isinstance(t, dict)]
    city, state = "", ""
    # Typical trailing terms: [..., City, State, Pincode, India]
    cleaned = [v for v in vals if v and v.lower() != "india" and not re.fullmatch(r"\d{6}", v)]
    if len(cleaned) >= 2:
        state = cleaned[-1]
        city = cleaned[-2]
    return city, state, pincode


def export_csv(jsonl_path: Path, csv_path: Path) -> int:
    if not jsonl_path.exists():
        return 0
    deduped: Dict[str, Dict] = {}
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                pid = rec.get("place_id")
                if pid:
                    deduped[pid] = rec
            except Exception:
                continue
    if not deduped:
        return 0
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(deduped.values())
    return len(deduped)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect Pharmacy chain stores via Ola Maps API")
    parser.add_argument("--brand", type=str, default="Netmeds Pharmacy", help="Brand query prefix (e.g. 'PharmEasy')")
    parser.add_argument("--tag", type=str, default="", help="Output filename prefix (defaults to slug of --brand)")
    parser.add_argument("--limit-cities", type=int, default=0, help="Max cities to query this run (0 = all)")
    parser.add_argument("--min-delay", type=float, default=0.5, help="Min delay between API calls (seconds)")
    parser.add_argument("--max-delay", type=float, default=1.2, help="Max delay between API calls (seconds)")
    parser.add_argument("--reset", action="store_true", help="Re-query all cities (keeps JSONL deduplication)")
    args = parser.parse_args()

    tag = args.tag.strip() or ("netmeds" if args.brand.lower().startswith("netmeds") else re.sub(r"[^a-z0-9]+", "_", args.brand.lower()).strip("_") + "_olamaps")
    stores_jsonl = DATA_DIR / f"{tag}_stores.jsonl"
    state_json = DATA_DIR / f"{tag}_stores_state.json"
    stores_csv = DATA_DIR / f"{tag}_stores.csv"
    match_token = args.brand.lower().split()[0]

    api_key = settings.resolved_ola_maps_api_key
    base_url = settings.resolved_ola_maps_base_url.rstrip("/")
    if not api_key:
        logger.error("OLA_MAPS_KRUTRIM_CLOUD_API_KEY is not set in .env")
        sys.exit(1)

    seen_ids = load_seen_ids(stores_jsonl)
    done_cities = set() if args.reset else load_done_cities(state_json)
    pending_cities = [c for c in CITIES if c not in done_cities]
    if args.limit_cities > 0:
        pending_cities = pending_cities[: args.limit_cities]

    logger.info(
        f"Brand: '{args.brand}' | Total cities: {len(CITIES)} | Done: {len(done_cities)} | "
        f"Pending this run: {len(pending_cities)} | Cached stores: {len(seen_ids):,}"
    )

    new_stores = 0
    consecutive_errors = 0

    try:
        with httpx.Client(timeout=15.0) as client:
            for idx, city_query in enumerate(pending_cities, 1):
                try:
                    resp = client.get(
                        f"{base_url}/places/v1/autocomplete",
                        params={"input": f"{args.brand} {city_query}", "api_key": api_key},
                    )
                    if resp.status_code in (401, 403, 429):
                        logger.error(f"HTTP {resp.status_code} from Ola Maps; stopping safely.")
                        break
                    resp.raise_for_status()
                    preds = resp.json().get("predictions") or []
                    consecutive_errors = 0
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"[{idx}/{len(pending_cities)}] Error querying '{city_query}': {e}")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive errors; stopping cleanly.")
                        break
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue

                added = 0
                with stores_jsonl.open("a", encoding="utf-8") as f:
                    for p in preds:
                        desc = str(p.get("description") or "").strip()
                        main_text = str((p.get("structured_formatting") or {}).get("main_text") or "").strip()
                        if match_token not in desc.lower() and match_token not in main_text.lower():
                            continue
                        pid = str(p.get("place_id") or p.get("reference") or "").strip()
                        if not pid or pid in seen_ids:
                            continue
                        loc = (p.get("geometry") or {}).get("location") or {}
                        city, state, pincode = parse_city_state_pin(desc, p.get("terms") or [])
                        rec = {
                            "place_id": pid,
                            "reference": str(p.get("reference") or "").strip(),
                            "store_name": main_text or args.brand,
                            "address": desc,
                            "city": city,
                            "state": state,
                            "pincode": pincode,
                            "latitude": loc.get("lat"),
                            "longitude": loc.get("lng"),
                            "types": ", ".join(p.get("types") or []),
                            "query_city": city_query,
                        }
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        seen_ids.add(pid)
                        added += 1
                        new_stores += 1

                done_cities.add(city_query)
                save_done_cities(state_json, done_cities)
                logger.info(
                    f"[{len(done_cities)}/{len(CITIES)} cities | {idx}/{len(pending_cities)} run] "
                    f"'{city_query}' -> +{added} | Total unique: {len(seen_ids):,}"
                )
                time.sleep(random.uniform(args.min_delay, args.max_delay))
    finally:
        n_csv = export_csv(stores_jsonl, stores_csv)
        logger.info(f"Finished! Added {new_stores:,} new stores. Total in CSV: {n_csv:,} -> {stores_csv}")


if __name__ == "__main__":
    main()
