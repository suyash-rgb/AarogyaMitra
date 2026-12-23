"""Unit & E2E tests for H4 MEDICINE_GENERIC_SEARCH (Dictionary NER + Postgres + Qdrant + LLM)."""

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


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_e2e_dictionary_ner_hinglish_prescription(client: TestClient):
    """Dictionary NER extracts multiple brands from Hinglish without brittle regex."""
    res = client.get(
        "/api/v1/medicines/search",
        params={"q": "Bhai doctor ne Telma 40 aur Glycomet 500 likha hai, yeh kisliye hai?"},
    )
    assert res.status_code == 200
    data = res.json()
    assert "telma 40" in data["extracted_entities"]
    assert "glycomet 500" in data["extracted_entities"]
    assert len(data["medicines"]) == 2
    names = " ".join(item["match"]["brand_name"].lower() for item in data["medicines"])
    assert "telma" in names and "glycomet" in names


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


def test_e2e_salt_query_paracetamol_deduped_and_single_salt_priority(client: TestClient):
    """Querying a common salt returns concise, single-salt prioritized results instead of 100+ combos."""
    res = client.get("/api/v1/medicines/search", params={"q": "Paracetamol"})
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) >= 1
    top_salt = data["medicines"][0]["match"]["canonical_salt_key"]
    assert "+" not in top_salt


def test_e2e_typo_fallback_word_similarity(client: TestClient):
    """Typo in brand name falls back cleanly to pg_trgm similarity."""
    res = client.get("/api/v1/medicines/search", params={"q": "cheaper substitute for Augmentn 625?"})
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) >= 1
    assert "augmentin" in data["medicines"][0]["match"]["brand_name"].lower()


def test_e2e_pharmacies_nearby_spatial_and_pincode(client: TestClient):
    r_pin = client.get("/api/v1/pharmacies/nearby", params={"pincode": "452001"})
    assert r_pin.status_code == 200
    d_pin = r_pin.json()
    assert len(d_pin["kendras"]) > 0 or len(d_pin["private_pharmacies"]) > 0

    r_geo = client.get(
        "/api/v1/pharmacies/nearby",
        params={"lat": 22.7196, "lon": 75.8577, "radius_meters": 10000},
    )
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
