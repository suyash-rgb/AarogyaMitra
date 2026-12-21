"""Resumable Apollo Pharmacy Store Locator Scraper.

Fetches store URLs from:
  https://www.apollopharmacy.in/sitemap/sitemap-pharmacy-store-1.xml

Extracts Schema.org Pharmacy JSON-LD (store_id, name, address, city, state,
pincode, telephone, latitude, longitude, opening_hours, image, url) and saves
resumably to `datasets/new_medicine_pipeline/apollo_stores.jsonl` + `.csv`.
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
from typing import Dict, List, Optional, Set

import httpx
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("apollo_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
URLS_TXT = DATA_DIR / "apollo_stores_urls.txt"
STORES_JSONL = DATA_DIR / "apollo_stores.jsonl"
SKIPPED_JSONL = DATA_DIR / "apollo_stores_skipped.jsonl"
STORES_CSV = DATA_DIR / "apollo_stores.csv"

SITEMAP_URL = "https://www.apollopharmacy.in/sitemap/sitemap-pharmacy-store-1.xml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "store_id",
    "store_name",
    "jsonld_name",
    "street_address",
    "city",
    "state",
    "pincode",
    "country",
    "telephone",
    "latitude",
    "longitude",
    "opens",
    "closes",
    "days_open",
    "url",
    "canonical_url",
    "image_url",
]


def load_seen_urls(path: Path) -> Set[str]:
    seen: Set[str] = set()
    if not path.exists():
        return seen
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                u = rec.get("url")
                if u:
                    seen.add(u)
            except Exception:
                continue
    return seen


def append_jsonl(path: Path, record: Dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def fetch_sitemap_urls(client: httpx.Client, refresh: bool = False) -> List[str]:
    if URLS_TXT.exists() and not refresh:
        urls = [u.strip() for u in URLS_TXT.read_text(encoding="utf-8").splitlines() if u.strip()]
        if urls:
            return urls
    logger.info(f"Fetching store sitemap: {SITEMAP_URL}")
    resp = client.get(SITEMAP_URL)
    resp.raise_for_status()
    locs = list(dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", resp.text)))
    URLS_TXT.write_text("\n".join(locs) + "\n", encoding="utf-8")
    return locs


def parse_store_html(html: str, url: str, canonical_url: str = "") -> Optional[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    store_name = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip() if h1 else ""

    pharmacy_ld: Optional[Dict] = None
    for s in soup.find_all("script", type="application/ld+json"):
        raw = (s.string or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "Pharmacy":
                pharmacy_ld = item
                break
        if pharmacy_ld:
            break

    if not pharmacy_ld:
        return None

    addr = pharmacy_ld.get("address") or {}
    geo = pharmacy_ld.get("geo") or {}
    street = str(addr.get("streetAddress") or "").strip()
    m_pin = re.search(r"\b(\d{6})\b", street)
    pincode = m_pin.group(1) if m_pin else ""

    m_id = re.search(r"-(\d+)$", url.rstrip("/"))
    store_id = m_id.group(1) if m_id else ""

    hours_list = pharmacy_ld.get("openingHoursSpecification") or []
    first_hours = hours_list[0] if isinstance(hours_list, list) and hours_list else {}
    days = first_hours.get("dayOfWeek") or []
    if isinstance(days, list):
        days_str = ", ".join(str(d) for d in days)
    else:
        days_str = str(days)

    return {
        "store_id": store_id,
        "store_name": store_name or str(pharmacy_ld.get("name") or "").strip(),
        "jsonld_name": str(pharmacy_ld.get("name") or "").strip(),
        "street_address": street,
        "city": str(addr.get("addressLocality") or "").strip(),
        "state": str(addr.get("addressRegion") or "").strip(),
        "pincode": pincode,
        "country": str(addr.get("addressCountry") or "IN").strip(),
        "telephone": str(pharmacy_ld.get("telephone") or "").strip(),
        "latitude": geo.get("latitude"),
        "longitude": geo.get("longitude"),
        "opens": str(first_hours.get("opens") or "").strip(),
        "closes": str(first_hours.get("closes") or "").strip(),
        "days_open": days_str,
        "url": url,
        "canonical_url": canonical_url or str(pharmacy_ld.get("url") or url).strip(),
        "image_url": str(pharmacy_ld.get("image") or "").strip(),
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
                key = rec.get("store_id") or rec.get("url")
                if key:
                    deduped[key] = rec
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
    parser = argparse.ArgumentParser(description="Resumable Apollo Pharmacy Store Locator Scraper")
    parser.add_argument("--limit", type=int, default=0, help="Max stores to scrape this run (0 = all remaining)")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Min polite delay between requests (seconds)")
    parser.add_argument("--max-delay", type=float, default=2.5, help="Max polite delay between requests (seconds)")
    parser.add_argument("--export-every", type=int, default=250, help="Checkpoint CSV every N saved stores")
    parser.add_argument("--refresh-sitemap", action="store_true", help="Re-fetch sitemap XML")
    args = parser.parse_args()

    seen = load_seen_urls(STORES_JSONL) | load_seen_urls(SKIPPED_JSONL)
    saved = 0
    consecutive_errors = 0

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
            all_urls = fetch_sitemap_urls(client, refresh=args.refresh_sitemap)
            pending = [u for u in all_urls if u not in seen]
            total_locs = len(all_urls)
            already_done = len(seen)
            remaining = len(pending)

            if args.limit > 0:
                pending = pending[: args.limit]

            logger.info(
                f"Sitemap <loc> URLs: {total_locs:,} | Already done: {already_done:,} | "
                f"Remaining: {remaining:,} | Targets this run: {len(pending):,}"
            )

            for i, url in enumerate(pending, 1):
                done_so_far = already_done + i
                try:
                    resp = client.get(url)
                    if resp.status_code in (403, 429):
                        logger.error(f"HTTP {resp.status_code} rate-limit/block at {url}; stopping safely.")
                        break
                    if resp.status_code == 404:
                        append_jsonl(SKIPPED_JSONL, {"url": url, "reason": "http_404"})
                        consecutive_errors = 0
                        time.sleep(random.uniform(args.min_delay, args.max_delay))
                        continue
                    resp.raise_for_status()
                    consecutive_errors = 0

                    rec = parse_store_html(resp.text, url, canonical_url=str(resp.url))
                    if not rec:
                        append_jsonl(SKIPPED_JSONL, {"url": url, "reason": "no_pharmacy_jsonld"})
                        logger.warning(f"[{done_so_far:,}/{total_locs:,}] No Pharmacy JSON-LD at {url}; skipped.")
                    else:
                        append_jsonl(STORES_JSONL, rec)
                        saved += 1
                        logger.info(
                            f"[{done_so_far:,}/{total_locs:,} total | {i}/{len(pending)} run] "
                            f"Saved ({rec['store_id']}): {rec['store_name']} "
                            f"[{rec['city']}, {rec['pincode']}] ({rec['latitude']}, {rec['longitude']})"
                        )
                        if args.export_every > 0 and saved % args.export_every == 0:
                            n_csv = export_csv()
                            logger.info(f"Checkpoint CSV updated: {n_csv:,} stores -> {STORES_CSV.name}")
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"[{done_so_far:,}/{total_locs:,}] Error fetching {url}: {e}")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive network/HTTP errors; stopping cleanly to resume later.")
                        break

                time.sleep(random.uniform(args.min_delay, args.max_delay))
    finally:
        n_csv = export_csv()
        logger.info(f"Finished! Saved {saved:,} new stores this run. Total in CSV: {n_csv:,} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
