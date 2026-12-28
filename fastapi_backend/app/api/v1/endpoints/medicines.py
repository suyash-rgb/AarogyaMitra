"""REST endpoints for H4 medicine search, generic substitutes, and nearby generic pharmacies."""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import get_session
from app.services.geo_pharma_service import geo_pharma_service
from app.services.pg_trgm_medicine_service import pg_trgm_medicine_service

router = APIRouter(tags=["Medicines & Generic Pharmacies"])


def _get_h4_service():
    if settings.H4_SEARCH_BACKEND == "pg_trgm":
        return pg_trgm_medicine_service
    return geo_pharma_service


@router.get("/medicines/search", summary="Search Branded Medicines, Generic Substitutes & Clinical Info")
async def search_medicines(
    q: str = Query(..., min_length=2, description="Medicine brand name, salt, or prescription text"),
    state: Optional[str] = Query(None),
    district: Optional[str] = Query(None),
    pincode: Optional[str] = Query(None),
    lat: Optional[float] = Query(None),
    lon: Optional[float] = Query(None),
    use_llm: bool = Query(False, description="Synthesize natural-language answer via Qwen3.5-2B"),
    db: AsyncSession = Depends(get_session),
):
    return await _get_h4_service().handle_medicine_generic_search(
        session=db,
        query=q,
        state=state,
        district=district,
        pincode=pincode,
        lat=lat,
        lon=lon,
        use_llm=use_llm,
    )


@router.get("/pharmacies/nearby", summary="Find Nearby Jan Aushadhi Kendras & Private Generic Pharmacies")
async def get_nearby_pharmacies(
    state: Optional[str] = Query(None),
    district: Optional[str] = Query(None),
    pincode: Optional[str] = Query(None),
    lat: Optional[float] = Query(None),
    lon: Optional[float] = Query(None),
    radius_meters: int = Query(10000, ge=500, le=50000),
    limit_per_sector: int = Query(5, ge=1, le=25),
    db: AsyncSession = Depends(get_session),
):
    return await geo_pharma_service.find_nearby_stores(
        session=db,
        state=state,
        district=district,
        pincode=pincode,
        lat=lat,
        lon=lon,
        radius_meters=radius_meters,
        limit_per_sector=limit_per_sector,
    )
