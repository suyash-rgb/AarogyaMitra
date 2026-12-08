from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.jan_aushadhi_kendra import (
    JanAushadhiKendraPaginatedResponse,
    JanAushadhiKendraResponse,
    KendraLocationHierarchyResponse,
    NearbyJanAushadhiKendraResponse,
)
from app.services.jan_aushadhi_kendra_service import jan_aushadhi_kendra_service

router = APIRouter(prefix="/jan-aushadhi-kendras", tags=["Jan Aushadhi Kendras"])


@router.get("/nearby", response_model=NearbyJanAushadhiKendraResponse, summary="Spatial Nearby Jan Aushadhi Kendras")
async def get_nearby_jan_aushadhi_kendras(
    lat: Optional[float] = Query(None, description="User Latitude"),
    lon: Optional[float] = Query(None, description="User Longitude"),
    latitude: Optional[float] = Query(None, description="User Latitude alias"),
    longitude: Optional[float] = Query(None, description="User Longitude alias"),
    radius: int = Query(10000, ge=100, le=100000, description="Search radius in meters (default 10,000m / 10km)"),
    limit: int = Query(20, ge=1, le=100, description="Max results to return"),
    db: AsyncSession = Depends(get_session),
    deviceId: str = Query(..., description="Device ID"),
):
    final_lat = lat if lat is not None else latitude
    final_lon = lon if lon is not None else longitude

    if final_lat is None or final_lon is None:
        raise HTTPException(status_code=400, detail="Latitude and longitude parameters are required.")

    return await jan_aushadhi_kendra_service.get_nearby_kendras(
        session=db,
        lat=final_lat,
        lon=final_lon,
        radius_meters=radius,
        limit=limit,
    )


@router.get("/search", response_model=JanAushadhiKendraPaginatedResponse, summary="Filter & Search Jan Aushadhi Kendras")
async def search_jan_aushadhi_kendras(
    state_name: Optional[str] = Query(None, description="Filter by State (case-insensitive)"),
    district_name: Optional[str] = Query(None, description="Filter by District (case-insensitive)"),
    pincode: Optional[str] = Query(None, description="Filter by 6-digit Pincode"),
    query: Optional[str] = Query(None, description="Search keyword in store code, name, or address"),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Results per page"),
    db: AsyncSession = Depends(get_session),
    deviceId: str = Query(..., description="Device ID"),
):
    return await jan_aushadhi_kendra_service.search_kendras(
        session=db,
        state_name=state_name,
        district_name=district_name,
        pincode=pincode,
        query_str=query,
        page=page,
        limit=limit,
    )


@router.get("/locations", response_model=KendraLocationHierarchyResponse, summary="Cascading State & District Hierarchy")
async def get_jan_aushadhi_locations(
    state_name: Optional[str] = Query(None, description="Provide state to list districts"),
    db: AsyncSession = Depends(get_session),
    deviceId: str = Query(..., description="Device ID"),
):
    return await jan_aushadhi_kendra_service.get_location_hierarchy(session=db, state_name=state_name)


@router.get("/{kendra_id}", response_model=JanAushadhiKendraResponse, summary="Get Jan Aushadhi Kendra by Store Code")
async def get_jan_aushadhi_kendra_by_id(
    kendra_id: str,
    db: AsyncSession = Depends(get_session),
    deviceId: str = Query(..., description="Device ID"),
):
    kendra = await jan_aushadhi_kendra_service.get_kendra_by_id(session=db, kendra_id=kendra_id)
    if not kendra:
        raise HTTPException(status_code=404, detail=f"Jan Aushadhi Kendra '{kendra_id}' not found.")
    return kendra
