import csv
import math
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any

from app.schemas.jan_aushadhi_kendra import (
    JanAushadhiKendraResponse,
    NearbyJanAushadhiKendraResponse,
    JanAushadhiKendraPaginatedResponse,
    KendraLocationHierarchyResponse,
)

logger = logging.getLogger(__name__)


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


def _build_formatted_address(row: Dict[str, Any]) -> str:
    parts = [p for p in [row.get("address"), row.get("district"), row.get("state")] if p]
    addr = ", ".join(parts)
    if row.get("pincode"):
        addr = f"{addr} - {row['pincode']}" if addr else row["pincode"]
    return addr


class JanAushadhiKendraService:
    """
    Service layer for Jan Aushadhi Kendra discovery & spatial search.
    Currently backed by the local CSV dataset (`datasets/jan_aushadhi_kendras.csv`),
    designed with a clean interface to swap to PostgreSQL/PostGIS later.
    """

    def __init__(self, csv_path: Optional[Path] = None):
        base_dir = Path(__file__).resolve().parent.parent.parent
        if csv_path is None:
            primary = base_dir / "datasets" / "jan_aushadhi_kendras.csv"
            fallback = base_dir / "datasets" / "jan_aushadhi_kendras_public.csv"
            csv_path = primary if primary.exists() else fallback
        self.csv_path = csv_path
        self._records: Optional[List[Dict[str, Any]]] = None
        self._by_id: Dict[str, Dict[str, Any]] = {}

    def _load_records(self) -> List[Dict[str, Any]]:
        if self._records is not None:
            return self._records

        if not self.csv_path.exists():
            logger.warning("Jan Aushadhi Kendra dataset not found at %s", self.csv_path)
            self._records = []
            return self._records

        records: List[Dict[str, Any]] = []
        by_id: Dict[str, Dict[str, Any]] = {}

        with open(self.csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                kendra_id = (row.get("kendra_id") or "").strip()
                if not kendra_id:
                    continue

                lat_raw = (row.get("latitude") or "").strip()
                lon_raw = (row.get("longitude") or "").strip()
                try:
                    lat = float(lat_raw) if lat_raw else None
                    lon = float(lon_raw) if lon_raw else None
                except ValueError:
                    lat, lon = None, None

                item = {
                    "kendra_id": kendra_id,
                    "kendra_name": (row.get("kendra_name") or "").strip(),
                    "contact_person": (row.get("contact_person") or "").strip() or None,
                    "address": (row.get("address") or "").strip() or None,
                    "pincode": (row.get("pincode") or "").strip() or None,
                    "district": (row.get("district") or "").strip(),
                    "state": (row.get("state") or "").strip(),
                    "phone": (row.get("phone") or "").strip() or None,
                    "latitude": lat,
                    "longitude": lon,
                }
                item["formatted_address"] = _build_formatted_address(item)
                item["google_maps_url"] = (
                    f"https://www.google.com/maps/dir/?api=1&destination={lat},{lon}"
                    if lat is not None and lon is not None
                    else None
                )
                records.append(item)
                by_id[kendra_id.upper()] = item

        self._records = records
        self._by_id = by_id
        logger.info("Loaded %d Jan Aushadhi Kendras from %s", len(records), self.csv_path.name)
        return self._records

    def get_nearby_kendras(
        self,
        lat: float,
        lon: float,
        radius_meters: int = 10000,
        limit: int = 20,
    ) -> NearbyJanAushadhiKendraResponse:
        records = self._load_records()

        delta_lat = radius_meters / 111000.0
        cos_lat = math.cos(math.radians(lat))
        delta_lon = radius_meters / (111000.0 * cos_lat) if abs(cos_lat) > 1e-6 else delta_lat

        min_lat, max_lat = lat - delta_lat, lat + delta_lat
        min_lon, max_lon = lon - delta_lon, lon + delta_lon

        matches = []
        for rec in records:
            r_lat = rec["latitude"]
            r_lon = rec["longitude"]
            if r_lat is None or r_lon is None:
                continue
            if not (min_lat <= r_lat <= max_lat and min_lon <= r_lon <= max_lon):
                continue

            dist_m = _haversine_meters(lat, lon, r_lat, r_lon)
            if dist_m <= radius_meters:
                payload = dict(rec)
                payload["distance_meters"] = round(dist_m, 1)
                payload["distance_km"] = round(dist_m / 1000.0, 2)
                matches.append(payload)

        matches.sort(key=lambda x: x["distance_meters"])
        sliced = [JanAushadhiKendraResponse(**m) for m in matches[:limit]]

        return NearbyJanAushadhiKendraResponse(
            total_found=len(sliced),
            user_location={"lat": lat, "lon": lon},
            radius_meters=radius_meters,
            kendras=sliced,
        )

    def search_kendras(
        self,
        state_name: Optional[str] = None,
        district_name: Optional[str] = None,
        pincode: Optional[str] = None,
        query_str: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> JanAushadhiKendraPaginatedResponse:
        records = self._load_records()

        s_clean = state_name.strip().lower() if state_name else None
        d_clean = district_name.strip().lower() if district_name else None
        p_clean = pincode.strip() if pincode else None
        q_clean = query_str.strip().lower() if query_str else None

        filtered = []
        for rec in records:
            if s_clean and rec["state"].lower() != s_clean:
                continue
            if d_clean and rec["district"].lower() != d_clean:
                continue
            if p_clean and rec["pincode"] != p_clean:
                continue
            if q_clean:
                haystack = f"{rec['kendra_id']} {rec['kendra_name']} {rec['address'] or ''} {rec['district']} {rec['state']}".lower()
                if q_clean not in haystack:
                    continue
            filtered.append(rec)

        total_count = len(filtered)
        total_pages = math.ceil(total_count / limit) if limit > 0 and total_count > 0 else 1
        start = (page - 1) * limit
        page_items = [JanAushadhiKendraResponse(**r) for r in filtered[start : start + limit]]

        return JanAushadhiKendraPaginatedResponse(
            total_count=total_count,
            page=page,
            limit=limit,
            total_pages=total_pages,
            kendras=page_items,
        )

    def get_location_hierarchy(self, state_name: Optional[str] = None) -> KendraLocationHierarchyResponse:
        records = self._load_records()
        if not state_name:
            states = sorted({r["state"] for r in records if r["state"]})
            return KendraLocationHierarchyResponse(states=states)

        s_clean = state_name.strip().lower()
        districts = sorted({r["district"] for r in records if r["state"].lower() == s_clean and r["district"]})
        return KendraLocationHierarchyResponse(districts=districts)

    def get_kendra_by_id(self, kendra_id: str) -> Optional[JanAushadhiKendraResponse]:
        self._load_records()
        item = self._by_id.get(kendra_id.strip().upper())
        return JanAushadhiKendraResponse(**item) if item else None


jan_aushadhi_kendra_service = JanAushadhiKendraService()
