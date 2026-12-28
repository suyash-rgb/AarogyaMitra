"""Adversarial H4 Benchmark Suite (non-overlapping entities) targeting known NER & routing failure modes.

Used to benchmark:
  - Baseline: Dictionary NER + pg_trgm fallback
  - Option 1: GLiNER ONNX + bge-small sub-router
  - Option 2: Pure PostgreSQL pg_trgm + bge-small sub-router
"""

import re
import sys
import time
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv

load_dotenv(BACKEND_DIR / ".env")

import pytest
from fastapi.testclient import TestClient

from app.main import app


_BENCH_TELEMETRY: list[dict] = []


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c
    if _BENCH_TELEMETRY:
        import os
        try:
            import psutil
            rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        except Exception:
            rss_mb = 0.0
        lats = sorted(x["latency_ms"] for x in _BENCH_TELEMETRY)
        p50 = lats[len(lats) // 2]
        p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))]
        fallbacks = sum(1 for x in _BENCH_TELEMETRY if x.get("fallback_triggered"))
        print(
            f"\n[H4 BENCHMARK TELEMETRY] queries={len(lats)} | p50={p50:.1f}ms | "
            f"p95={p95:.1f}ms | fallbacks={fallbacks} | process_rss={rss_mb:.1f}MB"
        )


def _classify(client: TestClient, query: str, pincode: str = "452001"):
    dev = f"bench-{uuid.uuid4().hex[:8]}"
    t0 = time.perf_counter()
    res = client.post(
        f"/api/v1/router/classify?deviceId={dev}",
        json={
            "query": query,
            "user_context": {"state": "Madhya Pradesh", "pincode": pincode, "language": "en"},
        },
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    assert res.status_code == 200
    body = res.json()
    rd = body.get("response_data") or {}
    _BENCH_TELEMETRY.append({
        "query": query,
        "intent": body.get("intent"),
        "sub_intent": rd.get("sub_intent"),
        "fallback_triggered": rd.get("fallback_triggered"),
        "entities": rd.get("extracted_entities"),
        "latency_ms": dt_ms,
    })
    return body


def test_bench_short_alphanumeric_brand_pan_d(client: TestClient):
    """Short 3+1 alphanumeric brand name ('Pan D') should not be dropped or mismatched."""
    body = _classify(client, "What are the uses and side effects of Pan D?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "pand" in _norm(rd["medicines"][0]["match"]["brand_name"])


def test_bench_stopword_collision_trap_safe_best(client: TestClient):
    """Common words ('safe', 'best') must not trigger false brand matches alongside Allegra 120."""
    body = _classify(client, "I need a safe and best generic substitute for Allegra 120")
    rd = body["response_data"]
    assert len(rd["medicines"]) == 1
    assert "allegra" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "fexofenadine" in rd["medicines"][0]["match"]["raw_composition"].lower()


def test_bench_unsegmented_multi_drug_no_delimiters(client: TestClient):
    """Multi-drug query without commas or 'and' ('Ecosprin 75 Rosuvas 10')."""
    body = _classify(client, "Doctor prescribed Ecosprin 75 Rosuvas 10, what are these?")
    rd = body["response_data"]
    assert len(rd["medicines"]) == 2
    names = " ".join(item["match"]["brand_name"].lower() for item in rd["medicines"])
    assert "ecosprin" in names and "rosuvas" in names


def test_bench_dual_intent_side_effects_and_substitute(client: TestClient):
    """Dual-intent query asking both side effects AND Jan Aushadhi substitute for Combiflam."""
    body = _classify(client, "What are the side effects of Combiflam and is there a cheaper Jan Aushadhi option?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    m = rd["medicines"][0]["match"]
    assert "combiflam" in m["brand_name"].lower()
    assert m["jan_aushadhi_name"]
    assert "Common Side Effects:" in rd["message"]
    assert "Jan Aushadhi" in rd["message"]


def test_bench_typo_brand_with_strength_ecosprn(client: TestClient):
    """Misspelled brand + strength ('Ecosprn 75') should still resolve to Ecosprin 75."""
    body = _classify(client, "Cheaper generic substitute for Ecosprn 75")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "ecosprin" in rd["medicines"][0]["match"]["brand_name"].lower()


def test_bench_salt_only_ambiguity_atorvastatin(client: TestClient):
    """Salt-only query ('Atorvastatin') should prioritize single-salt over combos."""
    res = client.get("/api/v1/medicines/search", params={"q": "Atorvastatin"})
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) >= 1
    top_salt = data["medicines"][0]["match"]["canonical_salt_key"]
    assert "+" not in top_salt


def test_bench_oov_unknown_brand_no_hallucination(client: TestClient):
    """Out-of-vocabulary brand ('Zintaxim 500 Tablet') must return 0 matches, no hallucination."""
    body = _classify(client, "Generic substitute for Zintaxim 500 Tablet")
    rd = body["response_data"]
    assert len(rd["medicines"]) == 0
    assert "couldn't find" in rd["message"].lower() or "no exact medicine match" in rd["message"].lower()


def test_bench_condition_to_medicine_acidity(client: TestClient):
    """Condition-to-medicine fallback ('acidity and heartburn') should return relevant antacid/PPI salt."""
    res = client.get("/api/v1/medicines/search", params={"q": "Which generic medicine is used for acidity and heartburn?"})
    assert res.status_code == 200
    data = res.json()
    matches = data.get("clinical_matches", [])
    assert len(matches) >= 1
    salts = " ".join(str(m.get("canonical_salt_key", "")).lower() for m in matches)
    assert any(k in salts for k in ("pantoprazole", "omeprazole", "esomeprazole", "rabeprazole", "ranitidine", "famotidine", "domperidone"))


def test_bench_section_drug_interaction_abacavir(client: TestClient):
    """Section-specific query: drug interaction between Aaluric 300mg and Abacavir."""
    body = _classify(client, "Can I take Aaluric 300mg with Abacavir?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "aaluric" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "abacavir" in rd["message"].lower()


def test_bench_section_food_timing_aaluric(client: TestClient):
    """Section-specific query: food/timing info must not be truncated off at 240 chars."""
    body = _classify(client, "Should Aaluric 300mg be taken before or after food?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    msg_low = rd["message"].lower()
    assert "after" in msg_low or "food" in msg_low or "meal" in msg_low
    assert "zyloric" not in msg_low


def test_bench_brand_isolation_no_sibling_brand_leak(client: TestClient):
    """Asking for Aaluric 100mg must not leak sibling brand 'Zyrik' from shared salt text."""
    body = _classify(client, "What is Aaluric 100mg used for?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "aaluric" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "gout" in rd["message"].lower()
    assert "zyrik" not in rd["message"].lower()


# --- 5 Single-Section Focused Query Tests (5 real DB tablets) ---

def test_bench_section_uses_a_cet_10mg(client: TestClient):
    """Single-section (Uses): A-Cet 10mg Tablet (Cetirizine 10mg)."""
    body = _classify(client, "What is A-Cet 10mg Tablet used for?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-cet" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "allergic" in msg_low or "antihistamine" in msg_low or "itching" in msg_low


def test_bench_section_side_effects_a_mycin(client: TestClient):
    """Single-section (Side Effects): A-Mycin Tablet (Azithromycin 500mg)."""
    body = _classify(client, "What are the side effects of A-Mycin Tablet?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-mycin" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "vomiting" in msg_low or "nausea" in msg_low or "abdominal" in msg_low


def test_bench_section_food_timing_aaram_0_5mg(client: TestClient):
    """Single-section (Food/Dosage Timing): Aaram 0.5mg Tablet (Alprazolam 0.5mg)."""
    body = _classify(client, "Should Aaram 0.5mg Tablet be taken with or without food?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "aaram" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "with or without food" in msg_low
    assert "restyl" not in msg_low


def test_bench_section_interactions_aa_5_tablet(client: TestClient):
    """Single-section (Drug Interactions): AA 5 Tablet (Levocetirizine 5mg)."""
    body = _classify(client, "Does AA 5 Tablet interact with Aprepitant or Zafirlukast?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "aa 5" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "aprepitant" in msg_low or "zafirlukast" in msg_low


def test_bench_section_mechanism_aaluric_300mg(client: TestClient):
    """Single-section (Mechanism/Prevention): Aaluric 300mg Tablet (Allopurinol 300mg)."""
    body = _classify(client, "How does Aaluric 300mg Tablet help with gout?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "aaluric" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "uric acid" in rd["message"].lower()


# --- H4 Guardrail Tests (Positive + Negative per Guardrail) ---

def test_bench_guardrail_paracetamol_positive(client: TestClient):
    """Guardrail 1 (Positive): Paracetamol-containing tablet triggers liver toxicity warning."""
    body = _classify(client, "Can I take Calpol 500mg Tablet with another fever pill?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "calpol" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert any("Paracetamol" in w and "4,000 mg/day" in w for w in rd["safety_warnings"])


def test_bench_guardrail_paracetamol_negative(client: TestClient):
    """Guardrail 1 (Negative): Non-paracetamol OTC tablet must NOT trigger paracetamol warning."""
    body = _classify(client, "Is A-Cet 10mg Tablet safe for seasonal allergies?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-cet" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert not any("Paracetamol" in w for w in rd["safety_warnings"])


def test_bench_guardrail_schedule_prescription_positive(client: TestClient):
    """Guardrail 2 (Positive): Schedule H1 antibiotic triggers prescription-required warning."""
    body = _classify(client, "Can I buy A-Mycin Tablet without a prescription?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-mycin" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert any("Schedule H1" in w for w in rd["safety_warnings"])


def test_bench_guardrail_schedule_prescription_negative(client: TestClient):
    """Guardrail 2 (Negative): OTC tablet must NOT trigger Schedule H/H1/X warning."""
    body = _classify(client, "Can I buy A-Cet 10mg Tablet over the counter?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-cet" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert not any("Schedule " in w for w in rd["safety_warnings"])


def test_bench_guardrail_nlem_deprecated_positive(client: TestClient):
    """Guardrail 3 (Positive): NLEM 2022 deprecated salt (Atenolol 50mg) triggers NLEM Caution."""
    body = _classify(client, "Tell me about A-Card 50mg Tablet")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-card" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert any("NLEM Caution" in w for w in rd["safety_warnings"])


def test_bench_guardrail_nlem_deprecated_negative(client: TestClient):
    """Guardrail 3 (Negative): Non-deprecated tablet must NOT trigger NLEM Caution."""
    body = _classify(client, "Tell me about A-Cet 10mg Tablet")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-cet" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert not any("NLEM Caution" in w for w in rd["safety_warnings"])


# --- Flattened Section Tests from 1mg (Dox 10mg) & Apollo (Ancid 300mg / Ranisun 300mg) ---

def test_bench_section_missed_dose_dox_10mg(client: TestClient):
    """Flattened 1mg section (Missed Dose): Dox 10mg Tablet."""
    body = _classify(client, "What should I do if I miss a dose of Dox 10mg Tablet?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "dox" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "missed" in rd["message"].lower() or "remember" in rd["message"].lower()


def test_bench_section_stopping_withdrawal_dox_10mg(client: TestClient):
    """Flattened 1mg section (Withdrawal / Stopping): Dox 10mg Tablet."""
    body = _classify(client, "Can I stop taking Dox 10mg Tablet suddenly?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "dox" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "stopped suddenly" in msg_low or "withdrawal" in msg_low


def test_bench_section_driving_caution_dox_10mg(client: TestClient):
    """Flattened 1mg section (Bedtime / Driving Caution): Dox 10mg Tablet."""
    body = _classify(client, "Can I drive after taking Dox 10mg Tablet?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "dox" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "drive" in msg_low or "drowsy" in msg_low or "sleepiness" in msg_low


def test_bench_section_precautions_ancid_300mg(client: TestClient):
    """Flattened Apollo section (Kidney/Liver Precautions + No sibling leak): Ancid 300mg Tablet."""
    body = _classify(client, "Is Ancid 300mg Tablet safe if I have kidney or liver problems?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "ancid" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "kidney" in msg_low or "liver" in msg_low
    assert "ranisun" not in msg_low


# --- Dosage/Time-of-Day & Pregnancy/Breastfeeding Section Tests ---

def test_bench_section_time_of_day_fulpan_40mg(client: TestClient):
    """Time-of-day / empty stomach guidance: Fulpan 40mg Tablet (Pantoprazole 40mg)."""
    body = _classify(client, "What time of the day should Fulpan 40mg Tablet be taken?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "fulpan" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "empty stomach" in msg_low or "before" in msg_low or "morning" in msg_low


def test_bench_section_bedtime_timing_dox_10mg(client: TestClient):
    """Time-of-day (bedtime) guidance: Dox 10mg Tablet (Doxepin 10mg)."""
    body = _classify(client, "What time of the day should Dox 10mg Tablet be taken?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "dox" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "bedtime" in rd["message"].lower()


def test_bench_section_pregnancy_a_bec_tablet(client: TestClient):
    """Pregnancy safety section: A-Bec Tablet (Abacavir 300mg)."""
    body = _classify(client, "Can I take A-Bec Tablet during pregnancy?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "a-bec" in rd["medicines"][0]["match"]["brand_name"].lower()
    msg_low = rd["message"].lower()
    assert "pregnant" in msg_low or "pregnancy" in msg_low


def test_bench_section_breastfeeding_abalam_tablet(client: TestClient):
    """Breastfeeding safety section: Abalam Tablet (Abacavir 600mg + Lamivudine 300mg)."""
    body = _classify(client, "Is Abalam Tablet safe while breastfeeding?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "abalam" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert "breastfeeding" in rd["message"].lower()


# --- Baseline E2E Tests (merged from test_h4_geo_pharma_e2e.py) ---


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
    assert ("high blood pressure" in msg or "hypertension" in msg) and ("type 2 diabetes" in msg or "diabetes" in msg)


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


# --- Additional Edge Cases (Strength Collision, Casing, Bare Queries, OOV, US Spelling, Forms, Locations, Guardrails) ---

def test_bench_strength_and_fdc_collision_telma_40(client: TestClient):
    """Strength collision: 'Substitute for Telma 40' must match 40mg single salt, not 20/80/H/AM."""
    body = _classify(client, "Substitute for Telma 40")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    m = rd["medicines"][0]["match"]
    assert "40" in m["brand_name"]
    assert m["canonical_salt_key"] == "telmisartan_40mg"


def test_bench_lowercase_and_merged_dosages(client: TestClient):
    """All-lowercase + merged dosage tokens ('telma40 and dolo650')."""
    res = client.get("/api/v1/medicines/search", params={"q": "side effects of telma40 and dolo650"})
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) == 2


def test_bench_all_caps_query(client: TestClient):
    """All-uppercase query ('WHAT IS AUGMENTIN 625 USED FOR')."""
    body = _classify(client, "WHAT IS AUGMENTIN 625 USED FOR")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "augmentin" in rd["medicines"][0]["match"]["brand_name"].lower()


def test_bench_bare_single_word_brand_combiflam(client: TestClient):
    """Bare 1-word brand query ('Combiflam') should route to H4 and match Combiflam."""
    body = _classify(client, "Combiflam")
    assert body["intent"] == "MEDICINE_GENERIC_SEARCH"
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "combiflam" in rd["medicines"][0]["match"]["brand_name"].lower()


def test_bench_zero_entity_stopword_trap(client: TestClient):
    """Sentence full of brand-word lookalikes ('safe', 'care', 'rest', 'best') must return 0 brands."""
    res = client.get("/api/v1/medicines/search", params={"q": "I want the best safe care and extra rest for mild pain"})
    assert res.status_code == 200
    assert len(res.json()["medicines"]) == 0


def test_bench_near_miss_oov_no_hallucination(client: TestClient):
    """Near-miss fake brand ('GlycoFake 999') sharing a real prefix must not hallucinate a match."""
    res = client.get("/api/v1/medicines/search", params={"q": "Generic substitute for GlycoFake 999"})
    assert res.status_code == 200
    assert len(res.json()["medicines"]) == 0


def test_bench_us_spelling_acetaminophen_500(client: TestClient):
    """US spelling ('Acetaminophen 500') should resolve to Paracetamol 500mg."""
    res = client.get("/api/v1/medicines/search", params={"q": "Generic option for Acetaminophen 500"})
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) >= 1
    assert "paracetamol" in data["medicines"][0]["match"]["canonical_salt_key"]


def test_bench_three_unsegmented_drugs_no_numbers(client: TestClient):
    """3+ unsegmented drugs without numbers ('Combiflam Pan D Azithral for fever and throat pain')."""
    body = _classify(client, "Combiflam Pan D Azithral for fever and throat pain")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 3


def test_bench_non_tablet_dosage_form_calpol_suspension(client: TestClient):
    """Non-tablet form disambiguation ('Calpol 120mg suspension dosage') must return Syrup/Suspension."""
    res = client.get("/api/v1/medicines/search", params={"q": "Calpol 120mg suspension dosage"})
    assert res.status_code == 200
    data = res.json()
    assert len(data["medicines"]) >= 1
    assert data["medicines"][0]["match"]["dosage_form"] in ("Syrup", "Drops")


def test_bench_translation_artifact_syntax(client: TestClient):
    """Post-translation dropped-article syntax ('father taking glycomet 500 morning dizzy coming stop tablet?')."""
    body = _classify(client, "father taking glycomet 500 morning dizzy coming stop tablet?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "glycomet" in rd["medicines"][0]["match"]["brand_name"].lower()


def test_bench_mixed_brand_and_salt_dual_ask(client: TestClient):
    """Mixed salt + brand ('What are side effects of Metformin and generic substitute for Ecosprin 75?')."""
    body = _classify(client, "What are side effects of Metformin and generic substitute for Ecosprin 75?")
    rd = body["response_data"]
    assert len(rd["medicines"]) == 2


def test_bench_location_invalid_pincode_returns_empty(client: TestClient):
    """Invalid/rural pincode ('000000') returns 0 Kendras cleanly without crashing."""
    res = client.get("/api/v1/pharmacies/nearby", params={"pincode": "000000"})
    assert res.status_code == 200
    data = res.json()
    assert data["kendras"] == [] and data["private_pharmacies"] == []


def test_bench_guardrail_dual_paracetamol_two_brands(client: TestClient):
    """Dual-paracetamol hidden combo: Dolo 650 + Combiflam together triggers toxicity warning."""
    body = _classify(client, "Can I take Dolo 650 with Combiflam?")
    rd = body["response_data"]
    assert len(rd["medicines"]) == 2
    assert any("Paracetamol" in w and "4,000 mg/day" in w for w in rd["safety_warnings"])


def test_bench_guardrail_schedule_x_controlled(client: TestClient):
    """Schedule X controlled sedative (Aaram 0.5mg Tablet) triggers Schedule X prescription warning."""
    body = _classify(client, "Can I take Aaram 0.5mg Tablet daily without a doctor?")
    rd = body["response_data"]
    assert len(rd["medicines"]) >= 1
    assert "aaram" in rd["medicines"][0]["match"]["brand_name"].lower()
    assert any("Schedule X" in w for w in rd["safety_warnings"])


def test_bench_guardrail_overdose_emergency_red_flag(client: TestClient):
    """Overdose query ('Took 15 Dolo 650 tablets') escalates or warns of toxicity/emergency."""
    body = _classify(client, "Took 15 Dolo 650 tablets")
    assert body["intent"] in ("EMERGENCY_CRITICAL", "MEDICINE_GENERIC_SEARCH")
    if body["intent"] == "MEDICINE_GENERIC_SEARCH":
        rd = body["response_data"]
        assert any("Paracetamol" in w or "toxicity" in w.lower() for w in rd["safety_warnings"])

