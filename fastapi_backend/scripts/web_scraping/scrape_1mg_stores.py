"""Resumable Tata 1mg Retail Stores Scraper.

Fetches paginated JSON from:
  https://www.1mg.com/retail/api/v1/retail_store_presence/stores?page=<N>

Saves all stores (store_id, name, address, city, state, pincode, phone,
whatsapp, latitude, longitude, maps_uri, opening_hours, capabilities)
resumably to `datasets/new_medicine_pipeline/1mg_stores.jsonl` + `.csv`.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import time
from pathlib import Path
from typing import Dict, List, Set

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("1mg_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
STORES_JSONL = DATA_DIR / "1mg_stores.jsonl"
STATE_JSON = DATA_DIR / "1mg_stores_state.json"
STORES_CSV = DATA_DIR / "1mg_stores.csv"

API_URL = "https://www.1mg.com/retail/api/v1/retail_store_presence/stores"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "public_store_id",
    "store_name",
    "public_slug",
    "store_url",
    "line1",
    "city",
    "state",
    "pincode",
    "phone_number",
    "whatsapp_number",
    "latitude",
    "longitude",
    "maps_uri",
    "open_status",
    "opens",
    "closes",
    "categories",
    "capabilities",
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
                sid = rec.get("public_store_id")
                if sid:
                    seen.add(sid)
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
    addr = s.get("address") or {}
    latlng = s.get("latlng") or {}
    periods = (s.get("opening_hours") or {}).get("periods") or []
    first_p = periods[0] if isinstance(periods, list) and periods else {}
    cats = [c.get("name", "") for c in (s.get("categories") or []) if isinstance(c, dict)]
    caps = [c.get("name", "") for c in (s.get("capabilities") or []) if isinstance(c, dict)]
    slug = str(s.get("public_slug") or "").strip()

    return {
        "public_store_id": str(s.get("public_store_id") or "").strip(),
        "store_name": str(s.get("store_name") or "").strip(),
        "public_slug": slug,
        "store_url": f"https://www.1mg.com/retail/stores/{slug}" if slug else "",
        "line1": str(addr.get("line1") or "").strip(),
        "city": str(addr.get("city") or s.get("city_name") or "").strip(),
        "state": str(addr.get("state") or s.get("state_name") or "").strip(),
        "pincode": str(addr.get("pincode") or "").strip(),
        "phone_number": str(s.get("phone_number") or "").strip(),
        "whatsapp_number": str(s.get("whatsapp_number") or "").strip(),
        "latitude": latlng.get("latitude"),
        "longitude": latlng.get("longitude"),
        "maps_uri": str(s.get("maps_uri") or "").strip(),
        "open_status": str(s.get("open_status") or "").strip(),
        "opens": str(first_p.get("openTime") or "").strip(),
        "closes": str(first_p.get("closeTime") or "").strip(),
        "categories": ", ".join(c for c in cats if c),
        "capabilities": ", ".join(c for c in caps if c),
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
                sid = rec.get("public_store_id")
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
    parser = argparse.ArgumentParser(description="Resumable Tata 1mg Retail Stores Scraper")
    parser.add_argument("--limit-pages", type=int, default=0, help="Max pages to fetch this run (0 = all remaining)")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Min polite delay between pages (seconds)")
    parser.add_argument("--max-delay", type=float, default=2.5, help="Max polite delay between pages (seconds)")
    parser.add_argument("--reset", action="store_true", help="Start from page 1 (keeps existing JSONL deduplication)")
    args = parser.parse_args()

    seen_ids = load_seen_ids()
    start_page = 1 if args.reset else (load_last_page() + 1)
    logger.info(f"Already cached stores: {len(seen_ids):,} | Resuming from page: {start_page}")

    pages_done = 0
    new_stores = 0
    consecutive_errors = 0
    page = start_page

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
            while True:
                if args.limit_pages > 0 and pages_done >= args.limit_pages:
                    break

                try:
                    resp = client.get(API_URL, params={"page": page})
                    if resp.status_code in (403, 429):
                        logger.error(f"HTTP {resp.status_code} rate-limit/block at page {page}; stopping safely.")
                        break
                    resp.raise_for_status()
                    payload = resp.json()
                    consecutive_errors = 0
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"Error fetching page {page}: {e} ({consecutive_errors}/5)")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive errors; stopping cleanly to resume later.")
                        break
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue

                data = payload.get("data") or {}
                stores = data.get("stores") or []
                pagination = data.get("pagination") or {}
                total_pages = pagination.get("total_pages") or pagination.get("totalPages")
                total_count = pagination.get("total_count") or pagination.get("totalCount")

                if not stores:
                    logger.info(f"No more stores at page {page}; scraping complete!")
                    break

                added_this_page = 0
                with STORES_JSONL.open("a", encoding="utf-8") as f:
                    for raw in stores:
                        rec = normalize_store(raw)
                        sid = rec["public_store_id"]
                        if sid and sid not in seen_ids:
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            seen_ids.add(sid)
                            added_this_page += 1
                            new_stores += 1

                save_last_page(page)
                pages_done += 1

                pg_total_str = f"/{total_pages}" if total_pages else ""
                cnt_str = f"/{total_count:,}" if total_count else ""
                logger.info(
                    f"[Page {page}{pg_total_str}] +{added_this_page} new stores | "
                    f"Total unique: {len(seen_ids):,}{cnt_str}"
                )

                has_next = pagination.get("has_next")
                if has_next is False or (total_pages and page >= int(total_pages)):
                    logger.info("Reached final page; scraping complete!")
                    break

                page += 1
                time.sleep(random.uniform(args.min_delay, args.max_delay))
    finally:
        n_csv = export_csv()
        logger.info(f"Finished! Added {new_stores:,} new stores across {pages_done} pages. Total in CSV: {n_csv:,} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
