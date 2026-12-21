"""Resumable MedPlus Pharmacy Store Locator Scraper.

Opens https://www.medplusmart.com/storelocator#pharmacy once in Playwright
to acquire session cookies & `tokenId`, then queries
`mart-catalog-api/getNearByStores?latLong=<lat>,<lon>` across major cities
in all 14 MedPlus operating states.

Outputs to:
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/medplus_stores.jsonl
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/medplus_stores.csv
  - datasets/new_medicine_pipeline/medplus_stores_state.json
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import re
import time
from pathlib import Path
from typing import Dict, List, Set, Tuple

from playwright.sync_api import sync_playwright

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("medplus_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
OUT_DIR = DATA_DIR / "Private Pharmacy Stores"
OUT_DIR.mkdir(parents=True, exist_ok=True)

STORES_JSONL = OUT_DIR / "medplus_stores.jsonl"
STORES_CSV = OUT_DIR / "medplus_stores.csv"
STATE_JSON = DATA_DIR / "medplus_stores_state.json"

# Major city/town coordinates across MedPlus's 14 states & UTs
CITY_COORDS: List[Tuple[str, float, float]] = [
    # Telangana
    ("Hyderabad", 17.3850, 78.4867), ("Secunderabad", 17.4399, 78.4983), ("Warangal", 17.9689, 79.5941),
    ("Nizamabad", 18.6725, 78.0941), ("Karimnagar", 18.4386, 79.1288), ("Khammam", 17.2473, 80.1514),
    ("Mahbubnagar", 16.7488, 78.0035), ("Nalgonda", 17.0575, 79.2684), ("Adilabad", 19.6641, 78.5320),
    # Andhra Pradesh
    ("Visakhapatnam", 17.6868, 83.2185), ("Vijayawada", 16.5062, 80.6480), ("Guntur", 16.3067, 80.4365),
    ("Nellore", 14.4426, 79.9865), ("Kurnool", 15.8281, 78.0373), ("Rajahmundry", 17.0005, 81.8040),
    ("Tirupati", 13.6288, 79.4192), ("Kakinada", 16.9891, 82.2475), ("Anantapur", 14.6819, 77.6006),
    ("Kadapa", 14.4673, 78.8242), ("Eluru", 16.7107, 81.0952), ("Ongole", 15.5057, 80.0499),
    # Karnataka
    ("Bengaluru", 12.9716, 77.5946), ("Mysuru", 12.2958, 76.6394), ("Hubballi", 15.3647, 75.1240),
    ("Mangaluru", 12.9141, 74.8560), ("Belagavi", 15.8497, 74.4977), ("Kalaburagi", 17.3297, 76.8343),
    ("Davanagere", 14.4644, 75.9218), ("Ballari", 15.1394, 76.9214), ("Shivamogga", 13.9299, 75.5681),
    ("Tumakuru", 13.3379, 77.1173),
    # Tamil Nadu & Puducherry
    ("Chennai", 13.0827, 80.2707), ("Coimbatore", 11.0168, 76.9558), ("Madurai", 9.9252, 78.1198),
    ("Tiruchirappalli", 10.7905, 78.7047), ("Salem", 11.6643, 78.1460), ("Tirunelveli", 8.7139, 77.7567),
    ("Erode", 11.3410, 77.7172), ("Vellore", 12.9165, 79.1325), ("Thoothukudi", 8.7642, 78.1348),
    ("Thanjavur", 10.7870, 79.1378), ("Hosur", 12.7409, 77.8253), ("Puducherry", 11.9416, 79.8083),
    # West Bengal
    ("Kolkata", 22.5726, 88.3639), ("Howrah", 22.5958, 88.2636), ("Durgapur", 23.5204, 87.3119),
    ("Asansol", 23.6739, 86.9524), ("Siliguri", 26.7271, 88.3953), ("Kharagpur", 22.3460, 87.2320),
    ("Bardhaman", 23.2324, 87.8615), ("Malda", 25.0108, 88.1411),
    # Maharashtra
    ("Mumbai", 19.0760, 72.8777), ("Navi Mumbai", 19.0330, 73.0297), ("Thane", 19.2183, 72.9781),
    ("Pune", 18.5204, 73.8567), ("Nagpur", 21.1458, 79.0882), ("Nashik", 19.9975, 73.7898),
    ("Aurangabad", 19.8762, 75.3433), ("Solapur", 17.6599, 75.9064), ("Kolhapur", 16.7050, 74.2433),
    ("Amravati", 20.9320, 77.7523), ("Nanded", 19.1383, 77.3210), ("Sangli", 16.8524, 74.5815),
    # Odisha
    ("Bhubaneswar", 20.2961, 85.8245), ("Cuttack", 20.4625, 85.8830), ("Rourkela", 22.2604, 84.8536),
    ("Brahmapur", 19.3150, 84.7941), ("Sambalpur", 21.4669, 83.9812),
    # Madhya Pradesh & Chhattisgarh
    ("Indore", 22.7196, 75.8577), ("Bhopal", 23.2599, 77.4126), ("Jabalpur", 23.1815, 79.9864),
    ("Gwalior", 26.2183, 78.1828), ("Ujjain", 23.1765, 75.7885), ("Raipur", 21.2514, 81.6296),
    ("Bhilai", 21.1938, 81.3509), ("Bilaspur", 22.0797, 82.1409),
    # Kerala
    ("Kochi", 9.9312, 76.2673), ("Thiruvananthapuram", 8.5241, 76.9366), ("Kozhikode", 11.2588, 75.7804),
    ("Thrissur", 10.5276, 76.2144), ("Kollam", 8.8932, 76.6141), ("Kannur", 11.8745, 75.3704),
    # Delhi NCR, UP, Haryana
    ("Delhi", 28.6139, 77.2090), ("Gurugram", 28.4595, 77.0266), ("Faridabad", 28.4089, 77.3178),
    ("Noida", 28.5355, 77.3910), ("Ghaziabad", 28.6692, 77.4538), ("Lucknow", 26.8467, 80.9462),
    ("Kanpur", 26.4499, 80.3319), ("Varanasi", 25.3176, 82.9739), ("Prayagraj", 25.4358, 81.8463),
    ("Agra", 27.1767, 78.0081),
    # Outer suburbs & Tier-2 towns (Telangana, AP, TN, Karnataka)
    ("Shamshabad", 17.2403, 78.4294), ("Medchal", 17.6297, 78.4814), ("Sangareddy", 17.6194, 78.0816),
    ("Siddipet", 18.1019, 78.8520), ("Suryapet", 17.1405, 79.6239), ("Miryalaguda", 16.8726, 79.5661),
    ("Tambaram", 12.9249, 80.1000), ("Avadi", 13.1067, 80.0970), ("Kanchipuram", 12.8342, 79.7036),
    ("Tiruvallur", 13.1438, 79.9089), ("Chengalpattu", 12.6921, 79.9756), ("Cuddalore", 11.7480, 79.7714),
    ("Dindigul", 10.3673, 77.9803), ("Nagercoil", 8.1833, 77.4119), ("Karur", 10.9601, 78.0766),
    ("Yelahanka", 13.1007, 77.5963), ("Electronic City", 12.8399, 77.6770), ("Whitefield", 12.9698, 77.7500),
    ("Kengeri", 12.9177, 77.4833), ("Mandya", 12.5218, 76.8951), ("Hassan", 13.0072, 76.0962),
    ("Udupi", 13.3409, 74.7421), ("Vizianagaram", 18.1067, 83.3956), ("Machilipatnam", 16.1875, 81.1389),
    ("Proddatur", 14.7502, 78.5481), ("Nandyal", 15.4777, 78.4873),
]

CSV_FIELDS = [
    "store_id",
    "name",
    "address",
    "locality",
    "city",
    "state",
    "pincode",
    "phone",
    "latitude",
    "longitude",
    "status",
    "franchise_type",
]


def load_seen_ids() -> Set[str]:
    seen: Set[str] = set()
    if not STORES_JSONL.exists():
        return seen
    with STORES_JSONL.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                sid = rec.get("store_id")
                if sid:
                    seen.add(sid)
            except Exception:
                continue
    return seen


def load_done_cities() -> Set[str]:
    if not STATE_JSON.exists():
        return set()
    try:
        return set(json.loads(STATE_JSON.read_text(encoding="utf-8")).get("done_cities", []))
    except Exception:
        return set()


def save_done_cities(done: Set[str]) -> None:
    STATE_JSON.write_text(json.dumps({"done_cities": sorted(done)}, indent=2), encoding="utf-8")


def normalize_store(s: Dict) -> Dict:
    lat_lon = str(s.get("locationLatLong") or "").strip()
    lat, lon = "", ""
    if "," in lat_lon:
        parts = lat_lon.split(",", 1)
        lat = parts[0].strip()
        lon = parts[1].strip()
    return {
        "store_id": str(s.get("storeId_s") or "").strip(),
        "name": str(s.get("name_s") or "").strip(),
        "address": str(s.get("address_s") or "").strip(),
        "locality": str(s.get("locality_s") or "").strip(),
        "city": str(s.get("city_s") or "").strip(),
        "state": str(s.get("state_s") or "").strip(),
        "pincode": str(s.get("pincode_s") or "").strip(),
        "phone": str(s.get("phoneNumber_s") or "").strip(),
        "latitude": lat,
        "longitude": lon,
        "status": str(s.get("status_s") or "").strip(),
        "franchise_type": str(s.get("franchiseType_s") or "").strip(),
    }


def export_csv() -> int:
    if not STORES_JSONL.exists():
        return 0
    deduped: Dict[str, Dict] = {}
    with STORES_JSONL.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                sid = rec.get("store_id")
                if sid:
                    deduped[sid] = rec
            except Exception:
                continue
    if not deduped:
        return 0
    with STORES_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(deduped.values())
    return len(deduped)


def main() -> None:
    parser = argparse.ArgumentParser(description="Resumable MedPlus Store Locator Scraper")
    parser.add_argument("--limit-cities", type=int, default=0, help="Max cities to query (0 = all)")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Min polite delay between calls (seconds)")
    parser.add_argument("--max-delay", type=float, default=2.0, help="Max polite delay between calls (seconds)")
    parser.add_argument("--reset", action="store_true", help="Re-query all cities (keeps JSONL deduplication)")
    args = parser.parse_args()

    seen_ids = load_seen_ids()
    done_cities = set() if args.reset else load_done_cities()
    pending = [(c, lat, lon) for (c, lat, lon) in CITY_COORDS if c not in done_cities]
    if args.limit_cities > 0:
        pending = pending[: args.limit_cities]

    logger.info(
        f"Total cities: {len(CITY_COORDS)} | Done: {len(done_cities)} | "
        f"Pending this run: {len(pending)} | Cached stores: {len(seen_ids):,}"
    )

    if not pending:
        n_csv = export_csv()
        logger.info(f"Nothing pending. Total in CSV: {n_csv:,} -> {STORES_CSV}")
        return

    new_stores = 0
    consecutive_errors = 0

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            )
            page = context.new_page()
            captured_tok = {"tokenId": ""}

            def on_resp(r):
                if "getNearByStores" in r.url and r.status == 200 and not captured_tok["tokenId"]:
                    m = re.search(r"tokenId=([^&]+)", r.url)
                    if m:
                        captured_tok["tokenId"] = m.group(1)

            page.on("response", on_resp)
            page.goto("https://www.medplusmart.com/storelocator#pharmacy", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(4000)
            token_id = captured_tok["tokenId"]
            if not token_id:
                raise RuntimeError("Could not capture MedPlus tokenId from /storelocator")
            logger.info("Captured MedPlus session tokenId.")

            for idx, (city, lat, lon) in enumerate(pending, 1):
                try:
                    res = page.evaluate(
                        """async ([lat, lon, tok]) => {
                            const u = `https://www.medplusmart.com/mart-catalog-api/getNearByStores?latLong=${lat},${lon}&tokenId=${tok}&timeStapm=${new Date().toISOString()}`;
                            const r = await fetch(u);
                            return { status: r.status, body: await r.json() };
                        }""",
                        [lat, lon, token_id],
                    )
                    if res.get("status") != 200:
                        raise RuntimeError(f"HTTP {res.get('status')}")
                    stores = (res.get("body") or {}).get("dataObject") or []
                    consecutive_errors = 0
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"[{idx}/{len(pending)}] Error querying {city}: {e} ({consecutive_errors}/5)")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive errors; stopping cleanly to resume later.")
                        break
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue

                added = 0
                with STORES_JSONL.open("a", encoding="utf-8") as f:
                    for raw in stores:
                        rec = normalize_store(raw)
                        sid = rec["store_id"]
                        if sid and sid not in seen_ids:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            seen_ids.add(sid)
                            added += 1
                            new_stores += 1

                done_cities.add(city)
                save_done_cities(done_cities)
                logger.info(
                    f"[{len(done_cities)}/{len(CITY_COORDS)} cities | {idx}/{len(pending)} run] "
                    f"{city} (returned={len(stores)}) -> +{added} new | Total unique: {len(seen_ids):,}"
                )
                time.sleep(random.uniform(args.min_delay, args.max_delay))

            browser.close()
    finally:
        n_csv = export_csv()
        logger.info(f"Finished! Added {new_stores:,} new MedPlus stores. Total in CSV: {n_csv:,} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
