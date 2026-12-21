"""Resumable Zeelab Pharmacy Store Locator Scraper.

Fetches store URLs from:
  https://zeelabpharmacy.com/store-detail.xml

Extracts store_name, address, area, state, pincode, hours, phone, latitude,
longitude (from Google Maps Direction link), and URL, saving resumably to:
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/zeelab_stores.jsonl
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/zeelab_stores.csv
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
logger = logging.getLogger("zeelab_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
OUT_DIR = DATA_DIR / "Private Pharmacy Stores"
OUT_DIR.mkdir(parents=True, exist_ok=True)

URLS_TXT = DATA_DIR / "zeelab_stores_urls.txt"
STORES_JSONL = OUT_DIR / "zeelab_stores.jsonl"
SKIPPED_JSONL = DATA_DIR / "zeelab_stores_skipped.jsonl"
STORES_CSV = OUT_DIR / "zeelab_stores.csv"

SITEMAP_URL = "https://zeelabpharmacy.com/store-detail.xml"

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
    "area",
    "state",
    "pincode",
    "hours",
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
    logger.info(f"Fetching Zeelab sitemap: {SITEMAP_URL}")
    resp = client.get(SITEMAP_URL)
    resp.raise_for_status()
    locs = list(dict.fromkeys(re.findall(r"<loc>(.*?)</loc>", resp.text)))
    URLS_TXT.write_text("\n".join(locs) + "\n", encoding="utf-8")
    return locs


def parse_zeelab_html(html: str, url: str) -> Optional[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if not h1:
        return None
    store_name = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip()
    card = h1.parent.parent if h1.parent and h1.parent.parent else h1.parent
    card_text = card.get_text("\n", strip=True) if card else ""
    lines = [ln.strip() for ln in card_text.splitlines() if ln.strip()]

    address = ""
    if len(lines) >= 2 and lines[0] == store_name and not lines[1].startswith(("Area:", "State:", "Hours:")):
        address = lines[1]

    def _after_label(label: str) -> str:
        for idx, ln in enumerate(lines):
            if ln.lower() == label.lower() and idx + 1 < len(lines):
                return lines[idx + 1]
            if ln.lower().startswith(label.lower()):
                rest = ln[len(label):].strip()
                if rest:
                    return rest
        return ""

    area = _after_label("Area:")
    state = _after_label("State:")
    hours = _after_label("Hours:")

    m_pin = re.search(r"\b(\d{6})\b", address or card_text)
    pincode = m_pin.group(1) if m_pin else ""

    maps_url = ""
    lat, lon = "", ""
    for a in (card.find_all("a", href=True) if card else []):
        href = a.get("href", "").strip()
        if "google.com/maps" in href or "maps.google" in href:
            maps_url = href
            m_3d = re.search(r"!3d([0-9.-]+)!4d([0-9.-]+)", href)
            m_at = re.search(r"@([0-9.-]+),([0-9.-]+)", href)
            if m_3d:
                lat, lon = m_3d.group(1), m_3d.group(2)
            elif m_at:
                lat, lon = m_at.group(1), m_at.group(2)
            break

    phone = ""
    for a in (card.find_all("a", href=True) if card else []):
        href = a.get("href", "").strip()
        if href.startswith("tel:"):
            phone = href[4:].strip()
            break
    if not phone:
        tel = soup.find("a", href=re.compile(r"^tel:"))
        if tel:
            phone = tel.get("href", "")[4:].strip()

    return {
        "slug": url.rstrip("/").split("/")[-1],
        "store_name": store_name,
        "address": address,
        "area": area,
        "state": state,
        "pincode": pincode,
        "hours": hours,
        "phone": phone,
        "latitude": lat,
        "longitude": lon,
        "maps_url": maps_url,
        "url": url,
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
                u = rec.get("url")
                if u:
                    deduped[u] = rec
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
    parser = argparse.ArgumentParser(description="Resumable Zeelab Pharmacy Store Locator Scraper")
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

                    rec = parse_zeelab_html(resp.text, url)
                    if not rec:
                        append_jsonl(SKIPPED_JSONL, {"url": url, "reason": "no_store_parsed"})
                    else:
                        append_jsonl(STORES_JSONL, rec)
                        saved += 1
                        if saved <= 5 or saved % 25 == 0 or i == len(pending):
                            logger.info(
                                f"[{i}/{len(pending)}] Saved: {rec['store_name']} "
                                f"[{rec['state']}, {rec['pincode']}] ({rec['latitude']}, {rec['longitude']})"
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
        logger.info(f"Finished! Saved {saved} new Zeelab stores. Total in CSV: {n_csv} -> {STORES_CSV}")


if __name__ == "__main__":
    main()
