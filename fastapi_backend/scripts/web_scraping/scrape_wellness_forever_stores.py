"""Wellness Forever Store Locator Scraper.

Opens https://www.wellnessforever.com/store-locator in Playwright, captures
the `POST /api/storeLocator` JSON response (and falls back to in-page fetch),
deduplicates by `storeCode`, and saves to:
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/wellness_forever_stores.jsonl
  - datasets/new_medicine_pipeline/Private Pharmacy Stores/wellness_forever_stores.csv
"""

from __future__ import annotations

import csv
import json
import logging
import re
from pathlib import Path
from typing import Dict, List

from playwright.sync_api import sync_playwright

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("wellness_forever_stores")

BASE_DIR = Path(__file__).resolve().parents[2]
OUT_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline" / "Private Pharmacy Stores"
OUT_DIR.mkdir(parents=True, exist_ok=True)

STORES_JSONL = OUT_DIR / "wellness_forever_stores.jsonl"
STORES_CSV = OUT_DIR / "wellness_forever_stores.csv"

CSV_FIELDS = [
    "store_code",
    "store_name",
    "type",
    "address",
    "city",
    "state",
    "pincode",
    "primary_phone",
    "secondary_phone",
    "latitude",
    "longitude",
    "direction_url",
    "google_place_id",
]


def normalize_store(s: Dict) -> Dict:
    addr = re.sub(r"\s+", " ", str(s.get("address1") or "")).strip()
    m_pin = re.search(r"\b(\d{6})\b", addr.replace(" ", "")) or re.search(r"\b(\d{3}\s*\d{3})\b", addr)
    pincode = re.sub(r"\s+", "", m_pin.group(1)) if m_pin else ""
    return {
        "store_code": str(s.get("storeCode") or "").strip(),
        "store_name": re.sub(r"\s+", " ", str(s.get("storeName") or "")).strip(),
        "type": str(s.get("type") or "").strip(),
        "address": addr,
        "city": str(s.get("city") or "").strip(),
        "state": str(s.get("state") or "").strip(),
        "pincode": pincode,
        "primary_phone": str(s.get("primaryContactNumber") or "").strip(),
        "secondary_phone": str(s.get("secondaryContactNumber") or "").strip(),
        "latitude": str(s.get("latitude") or "").strip(),
        "longitude": str(s.get("longitude") or "").strip(),
        "direction_url": str(s.get("direction") or "").strip(),
        "google_place_id": str(s.get("googleId") or "").strip(),
    }


def main() -> None:
    captured_groups: List[Dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        def on_resp(r):
            if "/api/storeLocator" in r.url and r.status == 200:
                try:
                    data = r.json()
                    if isinstance(data, dict) and isinstance(data.get("data"), list):
                        captured_groups.extend(data["data"])
                except Exception:
                    pass

        page.on("response", on_resp)
        page.goto("https://www.wellnessforever.com/store-locator", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4000)

        # Query major cities across Maharashtra, Goa, Karnataka, and MP
        coords = [
            ("Mumbai", "19.0760", "72.8777"),
            ("Pune", "18.5204", "73.8567"),
            ("Nagpur", "21.1458", "79.0882"),
            ("Nashik", "19.9975", "73.7898"),
            ("Thane", "19.2183", "72.9781"),
            ("Kolhapur", "16.7050", "74.2433"),
            ("Aurangabad", "19.8762", "75.3433"),
            ("Panaji_Goa", "15.4909", "73.8278"),
            ("Margao_Goa", "15.2832", "73.9862"),
            ("Bengaluru", "12.9716", "77.5946"),
            ("Mangaluru", "12.9141", "74.8560"),
            ("Hubballi", "15.3647", "75.1240"),
            ("Belagavi", "15.8497", "74.4977"),
            ("Indore", "22.7196", "75.8577"),
            ("Bhopal", "23.2599", "77.4126"),
        ]
        for city, lat, lon in coords:
            try:
                res = page.evaluate(
                    """async ([lat, lon]) => {
                        const r = await fetch('/api/storeLocator', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({latitude: lat, longitude: lon})
                        });
                        return await r.json();
                    }""",
                    [lat, lon],
                )
                groups = (res or {}).get("data") or []
                captured_groups.extend(groups)
                logger.info(f"Queried {city} -> {len(groups)} store groups")
            except Exception as e:
                logger.warning(f"Error querying {city}: {e}")

        browser.close()

    deduped: Dict[str, Dict] = {}
    for grp in captured_groups:
        for raw in grp.get("stores") or []:
            rec = normalize_store(raw)
            key = rec["store_code"] or f"{rec['store_name']}||{rec['latitude']},{rec['longitude']}"
            if key:
                deduped[key] = rec

    rows = list(deduped.values())
    with STORES_JSONL.open("w", encoding="utf-8") as f:
        for rec in rows:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with STORES_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    logger.info(f"Saved {len(rows):,} unique Wellness Forever stores -> {STORES_CSV}")


if __name__ == "__main__":
    main()
