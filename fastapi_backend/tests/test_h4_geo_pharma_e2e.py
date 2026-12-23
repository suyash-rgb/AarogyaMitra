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


def test_e2e_dosage_guidance_and_paracetamol_safety(client: TestClient):
    """1. User asking dosage / safety guidance for a medicine."""
    device_id = f"e2e-dose-{uuid.uuid4().hex[:8]}"
    res = client.post(
        f"/api/v1/router/classify?deviceId={device_id}",
        json={
            "query": "What is the dosage and safety guidance for Dolo 650?",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["intent"] == "MEDICINE_GENERIC_SEARCH"
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "dolo" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert any("4,000 mg/day" in w for w in rd["safety_warnings"])
    assert "Use:" in rd["message"]


def test_e2e_side_effect_guidance(client: TestClient):
    """2. Side-effect guidance for a medicine."""
    device_id = f"e2e-se-{uuid.uuid4().hex[:8]}"
    res = client.post(
        f"/api/v1/router/classify?deviceId={device_id}",
        json={
            "query": "What are the side effects of Glycomet 500?",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["intent"] == "MEDICINE_GENERIC_SEARCH"
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "glycomet" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert rd["medicines"][0]["clinical_info"]["side_effects"]
    assert "Common Side Effects:" in rd["message"]


def test_e2e_brand_to_generic_fuzzy_substitution_and_savings(client: TestClient):
    """3. Fuzzy brand-to-generic substitution with Jan Aushadhi MRP and savings %."""
    device_id = f"e2e-sub-{uuid.uuid4().hex[:8]}"
    res = client.post(
        f"/api/v1/router/classify?deviceId={device_id}",
        json={
            "query": "Jan Aushadhi substitute and savings for Augmentn 625",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["intent"] == "MEDICINE_GENERIC_SEARCH"
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    m = rd["medicines"][0]["match"]
    assert "augmentin" in m["brand_name"].lower()
    assert "amoxycillin" in m["raw_composition"].lower()
    assert m["jan_aushadhi_mrp"] is not None
    assert m["savings_pct"] is not None and m["savings_pct"] > 0


def test_e2e_prescription_uses_telma_and_glycomet(client: TestClient):
    """Plain-text prescription query returns uses and Jan Aushadhi savings for both tablets."""
    device_id = f"e2e-rx-{uuid.uuid4().hex[:8]}"
    res = client.post(
        f"/api/v1/router/classify?deviceId={device_id}",
        json={
            "query": "Doctor wrote Telma 40 and Glycomet 500, what are these?",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert res.status_code == 200
    rd = res.json()["response_data"]
    assert len(rd["medicines"]) == 2
    msg = rd["message"].lower()
    assert "high blood pressure" in msg and "type 2 diabetes" in msg


def test_e2e_generic_stores_near_me_router(client: TestClient):
    """Generic stores near me returns both Jan Aushadhi Kendras and private generic pharmacies."""
    device_id = f"e2e-loc-{uuid.uuid4().hex[:8]}"
    res = client.post(
        f"/api/v1/router/classify?deviceId={device_id}",
        json={
            "query": "Where can i find generic medicines near me?",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["intent"] == "FACILITY_LOCATOR"
    rd = body["response_data"]
    assert rd["sub_intent"] == "JAN_AUSHADHI_KENDRA"
    assert len(rd["kendras"]) > 0
    assert len(rd["private_pharmacies"]) > 0

