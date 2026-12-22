"""Unit & E2E tests for H4 MEDICINE_GENERIC_SEARCH (GeoPharmaService + REST + Intent Router)."""

import sys
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv

load_dotenv(BACKEND_DIR / ".env")

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.geo_pharma_service import GeoPharmaService


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_extract_medicine_candidates_single_and_multi():
    assert GeoPharmaService.extract_medicine_candidates("generic substitute for Dolo 650") == ["Dolo 650"]
    multi = GeoPharmaService.extract_medicine_candidates(
        "Doctor wrote Telma 40 and Glycomet 500, what are these?"
    )
    assert multi == ["Telma 40", "Glycomet 500"]


def test_e2e_medicines_search_dolo_with_location(client: TestClient):
    res = client.get("/api/v1/medicines/search", params={"q": "Dolo 650", "pincode": "452001"})
    assert res.status_code == 200
    data = res.json()
    assert data["routing_target"] == "H4_POSTGRES_QDRANT_GEO_PHARMA"
    assert len(data["medicines"]) >= 1
    m = data["medicines"][0]["match"]
    assert "dolo" in m["brand_name"].lower()
    assert m["jan_aushadhi_name"]
    assert any("Paracetamol" in w for w in data["safety_warnings"])
    assert len(data["nearby_kendras"]) + len(data["nearby_private_pharmacies"]) > 0


def test_e2e_plain_text_prescription_multi_drug(client: TestClient):
    res = client.get(
        "/api/v1/medicines/search",
        params={"q": "Doctor wrote Telma 40 and Glycomet 500, what are these?"},
    )
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) == 2
    names = " ".join(item["match"]["brand_name"].lower() for item in data["medicines"])
    assert "telma" in names and "glycomet" in names


def test_e2e_pharmacies_nearby_spatial_and_pincode(client: TestClient):
    r_pin = client.get("/api/v1/pharmacies/nearby", params={"pincode": "452001"})
    assert r_pin.status_code == 200
    d_pin = r_pin.json()
    assert len(d_pin["kendras"]) > 0 or len(d_pin["private_pharmacies"]) > 0

    r_geo = client.get("/api/v1/pharmacies/nearby", params={"lat": 22.7196, "lon": 75.8577, "radius_meters": 10000})
    assert r_geo.status_code == 200
    d_geo = r_geo.json()
    assert len(d_geo["kendras"]) > 0 or len(d_geo["private_pharmacies"]) > 0


def test_e2e_router_classify_medicine_generic_search(client: TestClient):
    device_id = f"e2e-h4-{uuid.uuid4().hex[:8]}"
    res = client.post(
        f"/api/v1/router/classify?deviceId={device_id}",
        json={
            "query": "What is the Jan Aushadhi generic substitute for Augmentin 625?",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["intent"] == "MEDICINE_GENERIC_SEARCH"
    rd = body["response_data"]
    assert rd["routing_target"] == "H4_POSTGRES_QDRANT_GEO_PHARMA"
    assert len(rd["medicines"]) >= 1
    assert "augmentin" in rd["medicines"][0]["match"]["brand_name"].lower()
