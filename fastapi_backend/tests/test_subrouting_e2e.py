"""End-to-End tests for FACILITY_LOCATOR sub-routing against the full FastAPI application."""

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


def test_e2e_kendra_with_pincode_and_compositional_query(client: TestClient):
    """E2E: Full app routes direct pincode & compositional store queries to JAN_AUSHADHI_KENDRA."""
    device_id = f"e2e-dev-{uuid.uuid4().hex[:8]}"

    # 1. Direct Kendra query with pincode context (Indore 452001)
    r1 = client.post(
        "/api/v1/router/classify",
        params={"deviceId": device_id},
        json={
            "query": "Where is the nearest Jan Aushadhi Kendra near 452001?",
            "user_context": {"state": "Madhya Pradesh", "pincode": "452001", "language": "en"},
        },
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["intent"] == "FACILITY_LOCATOR", d1
    rd1 = d1["response_data"]
    assert rd1["sub_intent"] == "JAN_AUSHADHI_KENDRA"
    assert rd1["routing_target"] == "H2_POSTGRES_JAN_AUSHADHI_DB"
    assert rd1["total"] > 0 and len(rd1["kendras"]) > 0
    assert any(str(k.get("pincode", "")).strip() == "452001" for k in rd1["kendras"])
    assert rd1["kendras"][0]["contact_person"] and rd1["kendras"][0]["phone"]

    # 2. Compositional query mentioning "district hospital complex" -> still JAN_AUSHADHI_KENDRA
    r2 = client.post(
        "/api/v1/router/classify",
        params={"deviceId": device_id},
        json={
            "query": "Generic medicine store inside the district hospital complex",
            "user_context": {"state": "Madhya Pradesh", "language": "en"},
        },
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["intent"] == "FACILITY_LOCATOR", d2
    assert d2["response_data"]["sub_intent"] == "JAN_AUSHADHI_KENDRA"
    assert d2["response_data"]["routing_target"] == "H2_POSTGRES_JAN_AUSHADHI_DB"
    assert len(d2["response_data"]["kendras"]) > 0


def test_e2e_govt_hospital_routing(client: TestClient):
    """E2E: Full app routes CHC / hospital queries to GOVT_HOSPITALS."""
    r = client.post(
        "/api/v1/router/classify",
        params={"deviceId": "e2e-hosp-dev"},
        json={
            "query": "Find a CHC near me with maternity ward and delivery facility in Madhya Pradesh",
            "user_context": {"state": "Madhya Pradesh", "language": "en"},
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["intent"] == "FACILITY_LOCATOR", data
    rd = data["response_data"]
    assert rd["sub_intent"] == "GOVT_HOSPITALS"
    assert rd["routing_target"] == "H2_POSTGRES_SPATIAL_FACILITY_DB"
    assert "facilities" in rd


def test_e2e_multilingual_hindi_kendra_routing(client: TestClient):
    """E2E: Hindi query translates -> Laya FACILITY_LOCATOR -> sub-router JAN_AUSHADHI_KENDRA -> Postgres."""
    r = client.post(
        "/api/v1/router/classify",
        params={"deviceId": "e2e-hi-dev"},
        json={
            "query": "इंदौर में जन औषधि केंद्र कहाँ है?",
            "user_context": {"state": "Madhya Pradesh", "language": "hi"},
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["translated_query"]
    assert data["intent"] == "FACILITY_LOCATOR", data
    rd = data["response_data"]
    assert rd["sub_intent"] == "JAN_AUSHADHI_KENDRA", rd
    assert rd["routing_target"] == "H2_POSTGRES_JAN_AUSHADHI_DB"
    assert len(rd["kendras"]) > 0


def test_e2e_non_facility_intents_not_hijacked(client: TestClient):
    """E2E: Scheme & emergency queries bypass facility sub-routing cleanly."""
    r_scheme = client.post(
        "/api/v1/router/classify",
        params={"deviceId": "e2e-iso-dev"},
        json={
            "query": "What is the eligibility for PMJAY?",
            "user_context": {"state": "Madhya Pradesh", "language": "en"},
        },
    )
    assert r_scheme.status_code == 200, r_scheme.text
    d_scheme = r_scheme.json()
    assert d_scheme["intent"] == "GOVT_SCHEME_ELIGIBILITY", d_scheme
    assert "sub_intent" not in d_scheme["response_data"]

    r_emerg = client.post(
        "/api/v1/router/classify",
        params={"deviceId": "e2e-iso-dev"},
        json={
            "query": "Severe chest pain and difficulty breathing right now",
            "user_context": {"state": "Madhya Pradesh", "language": "en"},
        },
    )
    assert r_emerg.status_code == 200, r_emerg.text
    d_emerg = r_emerg.json()
    assert d_emerg["intent"] == "EMERGENCY_CRITICAL", d_emerg
    assert "sub_intent" not in d_emerg["response_data"]


def test_e2e_kendra_rest_search_and_nearby(client: TestClient):
    """E2E: Direct /api/v1/jan-aushadhi-kendras/search and /nearby endpoints return live Postgres rows."""
    r_search = client.get(
        "/api/v1/jan-aushadhi-kendras/search",
        params={"state_name": "Madhya Pradesh", "pincode": "452001", "deviceId": "e2e-rest-dev"},
    )
    assert r_search.status_code == 200, r_search.text
    s_data = r_search.json()
    assert s_data["total_count"] > 0
    assert len(s_data["kendras"]) > 0
    assert s_data["kendras"][0]["pincode"] == "452001"

    r_nearby = client.get(
        "/api/v1/jan-aushadhi-kendras/nearby",
        params={"lat": 22.7196, "lon": 75.8577, "radius": 10000, "limit": 5, "deviceId": "e2e-rest-dev"},
    )
    assert r_nearby.status_code == 200, r_nearby.text
    n_data = r_nearby.json()
    assert n_data["total_found"] > 0
    assert len(n_data["kendras"]) > 0
