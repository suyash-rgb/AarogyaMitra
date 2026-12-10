"""Unit & Integration tests for FACILITY_LOCATOR sub-routing (JAN_AUSHADHI_KENDRA vs GOVT_HOSPITALS)."""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv
load_dotenv(BACKEND_DIR / ".env")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints.user_intent_classifier import router as uic_router
from app.services.facility_subrouter_service import facility_subrouter_service


def test_subrouter_unit_classification():
    """Unit test: FacilitySubrouterService routes direct & indirect Kendra vs Govt Hospital queries."""
    assert facility_subrouter_service._is_loaded, "Subrouter joblib model should be loaded"

    cases = [
        ("Where is the nearest Jan Aushadhi Kendra in Indore?", "JAN_AUSHADHI_KENDRA"),
        ("Where can I buy cheap generic paracetamol tablets near me?", "JAN_AUSHADHI_KENDRA"),
        ("Generic medicine store inside district hospital complex", "JAN_AUSHADHI_KENDRA"),
        ("Nearest government hospital with 24x7 trauma care in Bhopal", "GOVT_HOSPITALS"),
        ("Closest Primary Health Center in Sehore district", "GOVT_HOSPITALS"),
    ]
    for query, expected in cases:
        sub_intent, conf = facility_subrouter_service.classify_sub_intent(query)
        assert sub_intent == expected, f"Expected {expected}, got {sub_intent} ({conf}) for '{query}'"
        assert conf > 0.55


def test_router_classify_integration_kendra_and_hospital():
    """Integration test: POST /api/v1/router/classify -> Laya ONNX -> Subrouter -> PostgreSQL."""
    app = FastAPI()
    app.include_router(uic_router, prefix="/api/v1/router")

    with TestClient(app) as client:
        # 1. Direct Kendra query with State context
        r_kendra = client.post(
            "/api/v1/router/classify",
            params={"deviceId": "test-subrouter-dev"},
            json={
                "query": "Where is the nearest Jan Aushadhi Kendra in Madhya Pradesh?",
                "user_context": {"state": "Madhya Pradesh", "language": "en"},
            },
        )
        assert r_kendra.status_code == 200
        d1 = r_kendra.json()
        assert d1["intent"] == "FACILITY_LOCATOR", f"Unexpected intent: {d1['intent']}"
        rd1 = d1["response_data"]
        assert rd1["sub_intent"] == "JAN_AUSHADHI_KENDRA"
        assert rd1["routing_target"] == "H2_POSTGRES_JAN_AUSHADHI_DB"
        assert len(rd1["kendras"]) > 0
        assert rd1["kendras"][0]["contact_person"] and rd1["kendras"][0]["phone"]
        print(f"[PASS] Kendra integration: {len(rd1['kendras'])} kendras, first={rd1['kendras'][0]['kendra_id']} ({rd1['kendras'][0]['phone']})")

        # 2. Indirect generic-medicine-store query (store/pharmacy location focus)
        r_ind = client.post(
            "/api/v1/router/classify",
            params={"deviceId": "test-subrouter-dev"},
            json={
                "query": "Where is a cheap generic medical store near me?",
                "user_context": {"state": "Madhya Pradesh", "language": "en"},
            },
        )
        assert r_ind.status_code == 200
        d2 = r_ind.json()
        assert d2["intent"] == "FACILITY_LOCATOR", f"Unexpected intent for store query: {d2['intent']}"
        assert d2["response_data"]["sub_intent"] == "JAN_AUSHADHI_KENDRA"
        assert len(d2["response_data"]["kendras"]) > 0
        print(f"[PASS] Indirect Kendra integration: sub_conf={d2['response_data']['sub_confidence']}")

        # 3. Govt Hospital query
        r_hosp = client.post(
            "/api/v1/router/classify",
            params={"deviceId": "test-subrouter-dev"},
            json={
                "query": "Where is the nearest government hospital in Madhya Pradesh?",
                "user_context": {"state": "Madhya Pradesh", "language": "en"},
            },
        )
        assert r_hosp.status_code == 200
        d3 = r_hosp.json()
        assert d3["intent"] == "FACILITY_LOCATOR"
        rd3 = d3["response_data"]
        assert rd3["sub_intent"] == "GOVT_HOSPITALS"
        assert rd3["routing_target"] == "H2_POSTGRES_SPATIAL_FACILITY_DB"
        print(f"[PASS] Govt Hospital integration: total={rd3['total']}, sub_conf={rd3['sub_confidence']}")


if __name__ == "__main__":
    test_subrouter_unit_classification()
    print("[PASS] Unit tests passed!")
    test_router_classify_integration_kendra_and_hospital()
    print("[PASS] All integration tests passed!")
