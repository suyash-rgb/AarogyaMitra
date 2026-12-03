from typing import List, Optional
from pydantic import BaseModel


class JanAushadhiKendraResponse(BaseModel):
    kendra_id: str
    kendra_name: str
    contact_person: Optional[str] = None
    address: Optional[str] = None
    pincode: Optional[str] = None
    district: str
    state: str
    phone: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    formatted_address: Optional[str] = None
    google_maps_url: Optional[str] = None
    distance_meters: Optional[float] = None
    distance_km: Optional[float] = None


class NearbyJanAushadhiKendraResponse(BaseModel):
    total_found: int
    user_location: dict
    radius_meters: int
    kendras: List[JanAushadhiKendraResponse]


class JanAushadhiKendraPaginatedResponse(BaseModel):
    total_count: int
    page: int
    limit: int
    total_pages: int
    kendras: List[JanAushadhiKendraResponse]


class KendraLocationHierarchyResponse(BaseModel):
    states: Optional[List[str]] = None
    districts: Optional[List[str]] = None
