"""Resumable Medkart Generic Pharmacy Store Locator Scraper.

Fetches store/city URLs from:
  https://www.medkart.in/medical-stores.xml

Extracts store name, address, city, pincode, phone, latitude, longitude
(from Google Maps `dir//lat,lon` links), and URL, saving resumably to:
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/medkart_stores.jsonl
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/medkart_stores.csv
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
from typing import Dict, List, Set

import httpx
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("medkart_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
OUT_DIR = DATA_DIR / "Private Pharmacy Stores"
OUT_DIR.mkdir(parents=True, exist_ok=True)

URLS_TXT = DATA_DIR / "medkart_stores_urls.txt"
STORES_JSONL = OUT_DIR / "medkart_stores.jsonl"
SKIPPED_JSONL = DATA_DIR / "medkart_stores_skipped.jsonl"
STORES_CSV = OUT_DIR / "medkart_stores.csv"

SITEMAP_URL = "https://www.medkart.in/medical-stores.xml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "slug",
    "store_name",
    "address",
    "city",
    "pincode",
    "phone",
    "latitude",
    "longitude",
    "maps_url",
    "url",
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
    logger.info(f"Fetching Medkart sitemap: {SITEMAP_URL}")
    resp = client.get(SITEMAP_URL)
    resp.raise_for_status()
    locs = list(dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", resp.text)))
    URLS_TXT.write_text("\n".join(locs) + "\n", encoding="utf-8")
    return locs


def parse_medkart_page(html: str, url: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    h1_text = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip() if h1 else ""
    slug = url.rstrip("/").split("/")[-1]
    store_name = f"Medkart Pharmacy - {slug.replace('-', ' ').title()}"
    if h1_text:
        m_name = re.search(r"Medical store in\s+(.+?)\s+[–-]", h1_text, re.I)
        if m_name:
            store_name = f"Medkart Pharmacy - {m_name.group(1).strip().title()}"

    results: List[Dict] = []
    seen_coords: Set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a.get("href", "").strip()
        m_ll = re.search(r"maps(?:\.[a-z.]+)?/dir//([0-9.-]+),([0-9.-]+)", href)
        if not m_ll:
            continue
        lat, lon = m_ll.group(1), m_ll.group(2)
        coord_key = f"{lat},{lon}"
        if coord_key in seen_coords:
            continue
        seen_coords.add(coord_key)

        card = a.parent.parent if a.parent and a.parent.parent else a.parent
        card_text = card.get_text("\n", strip=True) if card else ""
        lines = [ln.strip() for ln in card_text.splitlines() if ln.strip()]

        m_pin = re.search(r"\b(\d{6})\b", card_text)
        pincode = m_pin.group(1) if m_pin else ""
        m_phone = re.search(r"\b([6-9]\d{9}|0\d{2,4}[-]?\d{6,8})\b", card_text)
        phone = m_phone.group(1) if m_phone else ""

        city = ""
        m_city = re.search(r"([A-Za-z ]+)\s*-\s*\d{6}", card_text)
        if m_city:
            city = m_city.group(1).strip()

        address_lines = [ln for ln in lines if ln != phone]
        address = re.sub(r"\s+", " ", " ".join(address_lines)).strip(" ,")

        results.append(
            {
                "slug": slug,
                "store_name": store_name,
                "address": address,
                "city": city,
                "pincode": pincode,
                "phone": phone,
                "latitude": lat,
                "longitude": lon,
                "maps_url": href,
                "url": url,
            }
        )
    return results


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
                key = f"{rec.get('latitude')},{rec.get('longitude')}||{rec.get('slug')}"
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
    parser = argparse.ArgumentParser(description="Resumable Medkart Store Locator Scraper")
    parser.add_argument("--limit", type=int, default=0, help="Max URLs to fetch (0 = all)")
    parser.add_argument("--min-delay", type=float, default=0.3, help="Min polite delay (seconds)")
    parser.add_argument("--max-delay", type=float, default=0.6, help="Max polite delay (seconds)")
    parser.add_argument("--refresh-sitemap", action="store_true", help="Re-fetch sitemap XML")
    args = parser.parse_args()

    seen = load_seen_urls(STORES_JSONL) | load_seen_urls(SKIPPED_JSONL)
    saved = 0
    consecutive_errors = 0

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
            all_urls = fetch_sitemap_urls(client, refresh=args.refresh_sitemap)
            pending = [u for u in all_urls if u not in seen]
            if args.limit > 0:
                pending = pending[: args.limit]
            logger.info(
                f"Sitemap <loc> URLs: {len(all_urls)} | Already done: {len(seen)} | Targets this run: {len(pending)}"
            )

            for i, url in enumerate(pending, 1):
                try:
                    resp = client.get(url)
                    if resp.status_code in (403, 429):
                        logger.error(f"HTTP {resp.status_code} at {url}; stopping safely.")
                        break
                    if resp.status_code == 404:
                        append_jsonl(SKIPPED_JSONL, {"url": url, "reason": "http_404"})
                        consecutive_errors = 0
                        time.sleep(random.uniform(args.min_delay, args.max_delay))
                        continue
                    resp.raise_for_status()
                    consecutive_errors = 0

                    stores = parse_medkart_page(resp.text, url)
                    if not stores:
                        append_jsonl(SKIPPED_JSONL, {"url": url, "reason": "no_coords_city_page"})
                    else:
                        for rec in stores:
                            append_jsonl(STORES_JSONL, rec)
                            saved += 1
                        logger.info(
                            f"[{i}/{len(pending)}] Saved {len(stores)} store(s): "
                            f"{stores[0]['store_name']} [{stores[0]['city']}, {stores[0]['pincode']}] "
                            f"({stores[0]['latitude']}, {stores[0]['longitude']})"
                        )
                except Exception as e:
                    consecutive_errors += 1
                    logger.warning(f"[{i}/{len(pending)}] Error fetching {url}: {e}")
                    if consecutive_errors >= 5:
                        logger.error("5 consecutive errors; stopping cleanly.")
                        break

                time.sleep(random.uniform(args.min_delay, args.max_delay))
    finally:
        n_csv = export_csv()
        logger.info(f"Finished! Saved {saved} new Medkart stores. Total in CSV: {n_csv} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
