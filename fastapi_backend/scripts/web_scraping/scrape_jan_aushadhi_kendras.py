"""
PMBJP / Jan Aushadhi Kendra All-India Scraper
Fetches live functional Jan Aushadhi Kendra records across all 36 Indian States/UTs
from the official PMBI portal API (https://janaushadhi.gov.in:8443) and exports
a normalized CSV matching fastapi_backend/sql/schema.sql (`jan_aushadhi_kendras`).
"""

import csv
import sys
import time
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("scrape_jan_aushadhi_kendras")

BASE_URL = "https://janaushadhi.gov.in:8443"
PAGE_SIZE = 1000
REQUEST_TIMEOUT = 30

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
OUTPUT_CSV = BACKEND_DIR / "datasets" / "jan_aushadhi_kendras.csv"

CSV_COLUMNS = [
    "kendra_id",
    "kendra_name",
    "contact_person",
    "address",
    "pincode",
    "district",
    "state",
    "phone",
    "latitude",
    "longitude",
]


class PMBIClient:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "AarogyaMitra-Kendra-Sync/1.0",
        })
        self.token: Optional[str] = None

    def refresh_token(self) -> str:
        url = f"{BASE_URL}/auth/generateGuestToken"
        resp = self.session.get(url, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        token = data.get("responseBody")
        if not token or not isinstance(token, str):
            raise RuntimeError(f"Guest token missing in response: {data}")
        self.token = token
        self.session.headers["Authorization"] = f"Bearer {token}"
        return token

    def request_json(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self.token:
            self.refresh_token()

        url = f"{BASE_URL}{path}"
        for attempt in range(3):
            if method == "GET":
                resp = self.session.get(url, timeout=REQUEST_TIMEOUT)
            else:
                resp = self.session.post(url, json=payload or {}, timeout=REQUEST_TIMEOUT)

            if resp.status_code in (401, 403) and attempt == 0:
                logger.info("Guest token expired/rejected (%s); refreshing token...", resp.status_code)
                self.refresh_token()
                continue

            if resp.status_code >= 500 and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue

            resp.raise_for_status()
            return resp.json()

        raise RuntimeError(f"Failed request to {path} after retries")

    def get_states(self) -> List[Dict[str, Any]]:
        data = self.request_json("GET", "/api/kendra/getAllStateOfIndia")
        for key in ("data", "responseBody"):
            val = data.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for nested in val.values():
                    if isinstance(nested, list):
                        return nested
        raise RuntimeError(f"Unexpected states response format: {data}")

    def fetch_kendras_for_state(self, state_code: int) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        page_index = 0

        while True:
            payload = {
                "stateId": state_code,
                "districtId": 0,
                "pinCode": 0,
                "storeCode": "",
                "pageIndex": page_index,
                "pageSize": PAGE_SIZE,
            }
            data = self.request_json("POST", "/api/v1/website/getAllKendraByStateDistrict", payload)
            code = str(data.get("responseCode", ""))
            body = data.get("responseBody") or data.get("data")
            if code == "404" or not body or not isinstance(body, dict):
                break

            batch = body.get("addKendraResponseList") or []
            if not batch:
                break

            records.extend(batch)
            total = body.get("totalElement")
            if body.get("isLastPage") is True or len(batch) < PAGE_SIZE or (isinstance(total, int) and len(records) >= total):
                break

            page_index += 1
            time.sleep(0.15)

        return records


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    return "" if s.lower() in {"null", "none", "nan"} else s


def _clean_coord(val: Any) -> str:
    s = _clean_str(val)
    if not s:
        return ""
    try:
        num = float(s)
        if num == 0.0:
            return ""
        return f"{num:.8f}".rstrip("0").rstrip(".")
    except ValueError:
        return ""


def normalize_kendra(raw: Dict[str, Any], fallback_state: str = "") -> Optional[Dict[str, Any]]:
    kendra_id = _clean_str(raw.get("storeCode") or raw.get("kendraCode"))
    if not kendra_id:
        return None

    contact_person = _clean_str(raw.get("contactPerson"))
    kendra_name = (
        _clean_str(raw.get("kendraName") or raw.get("storeName"))
        or f"Pradhan Mantri Bhartiya Janaushadhi Kendra ({kendra_id})"
    )
    address = _clean_str(raw.get("kendraAddress") or raw.get("address"))
    pincode = _clean_str(raw.get("pinCode") or raw.get("pincode"))
    if pincode.endswith(".0"):
        pincode = pincode[:-2]
    district = _clean_str(raw.get("districtName") or raw.get("district"))
    state = _clean_str(raw.get("stateName")) or fallback_state.strip()
    phone = _clean_str(raw.get("contactNumber") or raw.get("phone"))
    lat = _clean_coord(raw.get("latitude") or raw.get("lat"))
    lon = _clean_coord(raw.get("longitude") or raw.get("lon"))

    return {
        "kendra_id": kendra_id,
        "kendra_name": kendra_name,
        "contact_person": contact_person,
        "address": address,
        "pincode": pincode,
        "district": district,
        "state": state,
        "phone": phone,
        "latitude": lat,
        "longitude": lon,
    }


def main():
    OUTPUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    client = PMBIClient()

    logger.info("Fetching Indian States/UTs from PMBI API (%s)...", BASE_URL)
    states = client.get_states()
    logger.info("Found %d States/UTs.", len(states))

    seen_ids = set()
    all_rows: List[Dict[str, Any]] = []

    for st in states:
        state_code = st.get("stateCode")
        state_name = _clean_str(st.get("stateNameInEnglish") or st.get("stateName")) or str(state_code)
        if state_code is None:
            continue

        raw_list = client.fetch_kendras_for_state(int(state_code))
        added = 0
        for item in raw_list:
            row = normalize_kendra(item, fallback_state=state_name)
            if row and row["kendra_id"] not in seen_ids:
                seen_ids.add(row["kendra_id"])
                all_rows.append(row)
                added += 1

        logger.info("  [%s (code=%s)] Fetched %d Kendras (unique added: %d)", state_name, state_code, len(raw_list), added)
        time.sleep(0.15)

    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(all_rows)

    with_coords = sum(1 for r in all_rows if r["latitude"] and r["longitude"])
    logger.info(
        "Saved %d total unique Jan Aushadhi Kendras (%d with coordinates) -> %s",
        len(all_rows),
        with_coords,
        OUTPUT_CSV,
    )


if __name__ == "__main__":
    main()
