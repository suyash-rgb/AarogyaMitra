"""Resumable DavaIndia Generic Pharmacy Store Scraper (via Promanage API).

Queries paginated JSON from:
  https://www.promanage.biz/api/listing/brand-list
  (discovered from https://www.promanage.biz/davaindia-generic-pharmacy)

Extracts all ~2,586 DavaIndia stores (businessId, gmbStoreCode, name, address,
landmark, area, city, state, zipcode, phone, latitude, longitude, url) and saves
resumably to:
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/davaindia_stores.jsonl
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/davaindia_stores.csv
  - datasets/new_medicine_pipeline/davaindia_stores_state.json
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import time
from pathlib import Path
from typing import Dict, Set

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("davaindia_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
OUT_DIR = DATA_DIR / "Private Pharmacy Stores"
OUT_DIR.mkdir(parents=True, exist_ok=True)

STORES_JSONL = OUT_DIR / "davaindia_stores.jsonl"
STORES_CSV = OUT_DIR / "davaindia_stores.csv"
STATE_JSON = DATA_DIR / "davaindia_stores_state.json"

API_URL = "https://www.promanage.biz/api/listing/brand-list"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "business_id",
    "store_code",
    "business_name",
    "address",
    "landmark",
    "sub_area",
    "area",
    "city",
    "state",
    "pincode",
    "phone",
    "latitude",
    "longitude",
    "profile_url",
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
                bid = rec.get("business_id")
                if bid:
                    seen.add(str(bid))
            except Exception:
                continue
    return seen


def load_last_page() -> int:
    if not STATE_JSON.exists():
        return 0
    try:
        return int(json.loads(STATE_JSON.read_text(encoding="utf-8")).get("last_completed_page", 0))
    except Exception:
        return 0


def save_last_page(page: int) -> None:
    STATE_JSON.write_text(json.dumps({"last_completed_page": page}, indent=2), encoding="utf-8")


def normalize_store(s: Dict) -> Dict:
    burl = str(s.get("businessUrl") or "").strip()
    bid = str(s.get("businessId") or "").strip()
    return {
        "business_id": bid,
        "store_code": str(s.get("gmbStoreCode") or "").strip(),
        "business_name": str(s.get("businessName") or "").strip(),
        "address": str(s.get("bizAddress") or "").strip(),
        "landmark": str(s.get("landmark") or "").strip(),
        "sub_area": str(s.get("subArea") or "").strip(),
        "area": str(s.get("areaName") or "").strip(),
        "city": str(s.get("cityName") or "").strip(),
        "state": str(s.get("stateName") or "").strip(),
        "pincode": str(s.get("zipcode") or "").strip(),
        "phone": str(s.get("mobileNo") or "").strip(),
        "latitude": s.get("latitude"),
        "longitude": s.get("longitude"),
        "profile_url": f"https://www.promanage.biz/davaindia-generic-pharmacy/{burl}-{bid}-profile" if burl and bid else "",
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
                bid = rec.get("business_id")
                if bid:
                    deduped[str(bid)] = rec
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
    parser = argparse.ArgumentParser(description="Resumable DavaIndia Stores Scraper (Promanage API)")
    parser.add_argument("--limit-pages", type=int, default=0, help="Max pages to fetch this run (0 = all)")
    parser.add_argument("--min-delay", type=float, default=0.3, help="Min polite delay between pages (seconds)")
    parser.add_argument("--max-delay", type=float, default=0.6, help="Max polite delay between pages (seconds)")
    parser.add_argument("--reset", action="store_true", help="Start from page 1 (keeps JSONL deduplication)")
    args = parser.parse_args()

    seen_ids = load_seen_ids()
    page = 1 if args.reset else (load_last_page() + 1)
    logger.info(f"Already cached DavaIndia stores: {len(seen_ids):,} | Resuming from page: {page}")

    pages_done = 0
    new_stores = 0
    consecutive_errors = 0

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
            while True:
                if args.limit_pages > 0 and pages_done >= args.limit_pages:
                    break

                params = {
                    "Keyword": "",
                    "BrandName": "davaindia-generic-pharmacy",
                    "State": "",
                    "PageType": "1",
                    "City": "",
                    "PageNo": str(page),
                    "Area": "",
                    "IsCustomSearch": "false",
                    "Heading": "Davaindia Generic Pharmacy Branches Near You",
                    "BusinessPrimarykeyword": "pharmacy",
                    "Latitude": "0.0",
                    "Longitude": "0.0",
                    "Distance": "10000",
                }
                try:
                    resp = client.get(API_URL, params=params)
                    if resp.status_code in (403, 429):
                        logger.error(f"HTTP {resp.status_code} rate-limit/block at page {page}; stopping safely.")
                        break
                    resp.raise_for_status()
                    bl = resp.json().get("businessList") or []
                    consecutive_errors = 0
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"Error fetching page {page}: {e} ({consecutive_errors}/5)")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive errors; stopping cleanly to resume later.")
                        break
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue

                if not bl:
                    logger.info(f"No more stores at page {page}; scraping complete!")
                    break

                total_pages = bl[0].get("pageCnt")
                total_records = bl[0].get("totalRecord")

                added_this_page = 0
                with STORES_JSONL.open("a", encoding="utf-8") as f:
                    for raw in bl:
                        rec = normalize_store(raw)
                        bid = rec["business_id"]
                        if bid and bid not in seen_ids:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            seen_ids.add(bid)
                            added_this_page += 1
                            new_stores += 1

                save_last_page(page)
                pages_done += 1
                if page <= 3 or page % 25 == 0 or (total_pages and page >= int(total_pages)):
                    pg_str = f"/{total_pages}" if total_pages else ""
                    rec_str = f"/{total_records:,}" if total_records else ""
                    logger.info(
                        f"[Page {page}{pg_str}] +{added_this_page} new | "
                        f"Total unique: {len(seen_ids):,}{rec_str}"
                    )

                if total_pages and page >= int(total_pages):
                    logger.info("Reached final page; scraping complete!")
                    break

                page += 1
                time.sleep(random.uniform(args.min_delay, args.max_delay))
    finally:
        n_csv = export_csv()
        logger.info(f"Finished! Added {new_stores:,} new DavaIndia stores across {pages_done} pages. Total in CSV: {n_csv:,} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
