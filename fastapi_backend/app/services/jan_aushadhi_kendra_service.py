import logging
import math
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.jan_aushadhi_kendra import JanAushadhiKendra
from app.schemas.jan_aushadhi_kendra import (
    JanAushadhiKendraPaginatedResponse,
    JanAushadhiKendraResponse,
    KendraLocationHierarchyResponse,
    NearbyJanAushadhiKendraResponse,
)

logger = logging.getLogger(__name__)


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


def _build_formatted_address(row: JanAushadhiKendra) -> str:
    parts = [p for p in [row.address, row.district, row.state] if p]
    addr = ", ".join(parts)
    if row.pincode:
        addr = f"{addr} - {row.pincode}" if addr else row.pincode
    return addr


def _to_response_dict(row: JanAushadhiKendra) -> Dict[str, Any]:
    lat = row.latitude
    lon = row.longitude
    return {
        "kendra_id": row.kendra_id,
        "kendra_name": row.kendra_name,
        "contact_person": row.contact_person,
        "address": row.address,
        "pincode": row.pincode,
        "district": row.district,
        "state": row.state,
        "phone": row.phone,
        "latitude": lat,
        "longitude": lon,
        "formatted_address": _build_formatted_address(row),
        "google_maps_url": (
            f"https://www.google.com/maps/dir/?api=1&destination={lat},{lon}"
            if lat is not None and lon is not None
            else None
        ),
    }


class JanAushadhiKendraService:
    """Async PostgreSQL service layer for Jan Aushadhi Kendra discovery & spatial search."""

    async def get_nearby_kendras(
        self,
        session: AsyncSession,
        lat: float,
        lon: float,
        radius_meters: int = 10000,
        limit: int = 20,
    ) -> NearbyJanAushadhiKendraResponse:
        delta_lat = radius_meters / 111000.0
        cos_lat = math.cos(math.radians(lat))
        delta_lon = radius_meters / (111000.0 * cos_lat) if abs(cos_lat) > 1e-6 else delta_lat

        min_lat, max_lat = lat - delta_lat, lat + delta_lat
        min_lon, max_lon = lon - delta_lon, lon + delta_lon

        stmt = select(JanAushadhiKendra).where(
            and_(
                JanAushadhiKendra.latitude.isnot(None),
                JanAushadhiKendra.longitude.isnot(None),
                JanAushadhiKendra.latitude.between(min_lat, max_lat),
                JanAushadhiKendra.longitude.between(min_lon, max_lon),
            )
        )
        rows = (await session.execute(stmt)).scalars().all()

        matches = []
        for row in rows:
            dist_m = _haversine_meters(lat, lon, row.latitude, row.longitude)
            if dist_m <= radius_meters:
                payload = _to_response_dict(row)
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

    async def search_kendras(
        self,
        session: AsyncSession,
        state_name: Optional[str] = None,
        district_name: Optional[str] = None,
        pincode: Optional[str] = None,
        query_str: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> JanAushadhiKendraPaginatedResponse:
        filters = []
        if state_name and state_name.strip():
            filters.append(func.lower(JanAushadhiKendra.state) == state_name.strip().lower())
        if district_name and district_name.strip():
            filters.append(func.lower(JanAushadhiKendra.district) == district_name.strip().lower())
        if pincode and pincode.strip():
            filters.append(JanAushadhiKendra.pincode == pincode.strip())
        if query_str and query_str.strip():
            q_pat = f"%{query_str.strip()}%"
            filters.append(
                or_(
                    JanAushadhiKendra.kendra_id.ilike(q_pat),
                    JanAushadhiKendra.kendra_name.ilike(q_pat),
                    JanAushadhiKendra.address.ilike(q_pat),
                    JanAushadhiKendra.district.ilike(q_pat),
                    JanAushadhiKendra.state.ilike(q_pat),
                )
            )

        base_stmt = select(JanAushadhiKendra)
        count_stmt = select(func.count(JanAushadhiKendra.id))
        if filters:
            base_stmt = base_stmt.where(and_(*filters))
            count_stmt = count_stmt.where(and_(*filters))

        total_count = (await session.execute(count_stmt)).scalar() or 0
        total_pages = math.ceil(total_count / limit) if limit > 0 and total_count > 0 else 1
        offset = (page - 1) * limit

        rows = (
            await session.execute(
                base_stmt.order_by(JanAushadhiKendra.id.asc()).offset(offset).limit(limit)
            )
        ).scalars().all()

        page_items = [JanAushadhiKendraResponse(**_to_response_dict(r)) for r in rows]

        return JanAushadhiKendraPaginatedResponse(
            total_count=total_count,
            page=page,
            limit=limit,
            total_pages=total_pages,
            kendras=page_items,
        )

    async def get_location_hierarchy(
        self,
        session: AsyncSession,
        state_name: Optional[str] = None,
    ) -> KendraLocationHierarchyResponse:
        if not state_name or not state_name.strip():
            stmt = (
                select(JanAushadhiKendra.state)
                .distinct()
                .where(JanAushadhiKendra.state.isnot(None))
                .order_by(JanAushadhiKendra.state.asc())
            )
            states = [s for s in (await session.execute(stmt)).scalars().all() if s]
            return KendraLocationHierarchyResponse(states=states)

        s_clean = state_name.strip().lower()
        stmt = (
            select(JanAushadhiKendra.district)
            .distinct()
            .where(
                func.lower(JanAushadhiKendra.state) == s_clean,
                JanAushadhiKendra.district.isnot(None),
            )
            .order_by(JanAushadhiKendra.district.asc())
        )
        districts = [d for d in (await session.execute(stmt)).scalars().all() if d]
        return KendraLocationHierarchyResponse(districts=districts)

    async def get_kendra_by_id(
        self,
        session: AsyncSession,
        kendra_id: str,
    ) -> Optional[JanAushadhiKendraResponse]:
        stmt = select(JanAushadhiKendra).where(
            func.upper(JanAushadhiKendra.kendra_id) == kendra_id.strip().upper()
        )
        row = (await session.execute(stmt)).scalars().first()
        return JanAushadhiKendraResponse(**_to_response_dict(row)) if row else None


jan_aushadhi_kendra_service = JanAushadhiKendraService()
