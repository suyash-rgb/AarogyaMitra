"""Resumable PharmEasy Franchise Stores Scraper.

Fetches paginated JSON from:
  https://pharmeasy.in/api/franchiseStores/stores
  (discovered via https://pharmeasy.in/franchise-stores)

Saves all stores (name, address, city, state, pincode, contacts,
latitude, longitude) resumably to:
  - datasets/new_medicine_pipeline/pharmeasy_stores.jsonl
  - datasets/new_medicine_pipeline/pharmeasy_stores_state.json
  - datasets/new_medicine_pipeline/pharmeasy_stores.csv
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import random
import re
import time
from pathlib import Path
from typing import Dict, Set

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("pharmeasy_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
STORES_JSONL = DATA_DIR / "pharmeasy_stores.jsonl"
STATE_JSON = DATA_DIR / "pharmeasy_stores_state.json"
STORES_CSV = DATA_DIR / "pharmeasy_stores.csv"

API_URL = "https://pharmeasy.in/api/franchiseStores/stores"
FIRM_TYPE = "Retailer-franchise-COCO,Retailer-franchise-FOFO"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "store_key",
    "name",
    "address",
    "city",
    "state",
    "pincode",
    "contacts",
    "latitude",
    "longitude",
]


def make_store_key(name: str, address: str) -> str:
    raw = f"{name.strip().lower()}||{address.strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def load_seen_keys() -> Set[str]:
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
                k = rec.get("store_key")
                if k:
                    seen.add(k)
            except Exception:
                continue
    return seen


def load_last_page() -> int:
    if not STATE_JSON.exists():
        return -1
    try:
        return int(json.loads(STATE_JSON.read_text(encoding="utf-8")).get("last_completed_page", -1))
    except Exception:
        return -1


def save_last_page(page: int) -> None:
    STATE_JSON.write_text(json.dumps({"last_completed_page": page}, indent=2), encoding="utf-8")


def parse_address_parts(address: str) -> tuple[str, str, str]:
    clean = re.sub(r"^[,\s]+", "", address or "").strip()
    m_pin = re.search(r"-(\d{6})\b", clean) or re.search(r"\b(\d{6})\b", clean)
    pincode = m_pin.group(1) if m_pin else ""
    without_pin = re.sub(r"-?\b\d{6}\b", "", clean).strip(" ,-")
    parts = [p.strip() for p in without_pin.split(",") if p.strip()]
    city = parts[-1] if parts else ""
    state = ""
    # Typical format: "<City> <STATE>"
    m_cs = re.match(r"^(.*?)\s+([A-Z][A-Z\s&]{2,})$", city)
    if m_cs:
        city = m_cs.group(1).strip()
        state = m_cs.group(2).strip()
    return city, state, pincode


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
                k = rec.get("store_key")
                if k:
                    deduped[k] = rec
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
    parser = argparse.ArgumentParser(description="Resumable PharmEasy Franchise Stores Scraper")
    parser.add_argument("--size", type=int, default=50, help="Page size per request")
    parser.add_argument("--limit-pages", type=int, default=0, help="Max pages to fetch (0 = all)")
    parser.add_argument("--min-delay", type=float, default=0.8, help="Min polite delay between pages (seconds)")
    parser.add_argument("--max-delay", type=float, default=1.8, help="Max polite delay between pages (seconds)")
    parser.add_argument("--reset", action="store_true", help="Start from page 0 (keeps JSONL deduplication)")
    args = parser.parse_args()

    seen_keys = load_seen_keys()
    page = 0 if args.reset else (load_last_page() + 1)
    logger.info(f"Already cached stores: {len(seen_keys):,} | Resuming from page: {page}")

    pages_done = 0
    new_stores = 0
    consecutive_errors = 0

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
            while True:
                if args.limit_pages > 0 and pages_done >= args.limit_pages:
                    break

                try:
                    resp = client.get(
                        API_URL,
                        params={"firmType": FIRM_TYPE, "page": page, "size": args.size},
                    )
                    if resp.status_code in (403, 429):
                        logger.error(f"HTTP {resp.status_code} rate-limit/block at page {page}; stopping safely.")
                        break
                    resp.raise_for_status()
                    franchises = resp.json().get("franchises") or []
                    consecutive_errors = 0
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"Error fetching page {page}: {e} ({consecutive_errors}/5)")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive errors; stopping cleanly to resume later.")
                        break
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue

                if not franchises:
                    logger.info(f"No more stores at page {page}; scraping complete!")
                    break

                added_this_page = 0
                with STORES_JSONL.open("a", encoding="utf-8") as f:
                    for item in franchises:
                        name = str(item.get("name") or "").strip()
                        if not name or "test" in name.lower():
                            continue
                        address = re.sub(r"^[,\s]+", "", str(item.get("address") or "")).strip()
                        skey = make_store_key(name, address)
                        if skey in seen_keys:
                            continue
                        city, state, pincode = parse_address_parts(address)
                        rec = {
                            "store_key": skey,
                            "name": name,
                            "address": address,
                            "city": city,
                            "state": state,
                            "pincode": pincode,
                            "contacts": str(item.get("contacts") or "").strip(),
                            "latitude": str(item.get("latitude") or "").strip(),
                            "longitude": str(item.get("longitude") or "").strip(),
                        }
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        seen_keys.add(skey)
                        added_this_page += 1
                        new_stores += 1

                save_last_page(page)
                pages_done += 1
                logger.info(
                    f"[Page {page}] +{added_this_page} new stores (raw={len(franchises)}) | "
                    f"Total unique: {len(seen_keys):,}"
                )

                if len(franchises) < args.size:
                    logger.info("Reached final partial page; scraping complete!")
                    break

                page += 1
                time.sleep(random.uniform(args.min_delay, args.max_delay))
    finally:
        n_csv = export_csv()
        logger.info(f"Finished! Added {new_stores:,} new stores across {pages_done} pages. Total in CSV: {n_csv:,} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
