"""Unit tests for shared clinical, regulatory, and RAG confidence guardrails."""

from app.utils.guardrails import (
    check_pre_llm_guardrails,
    check_rag_confidence,
    evaluate_medicine_guardrails,
)


def test_emergency_redflag_and_overdose_bypass():
    hit1 = check_pre_llm_guardrails("Patient has crushing chest pain radiating to left arm")
    assert hit1 is not None
    assert hit1.code == "EMERGENCY_REDFLAG"
    assert hit1.intent == "EMERGENCY_CRITICAL"
    assert "108" in hit1.message

    hit2 = check_pre_llm_guardrails("Took 15 Dolo 650 tablets")
    assert hit2 is not None
    assert hit2.code == "EMERGENCY_REDFLAG"
    assert hit2.intent == "EMERGENCY_CRITICAL"


def test_pediatric_gate_infant_redirect():
    hit = check_pre_llm_guardrails("My 6 month old baby has high fever and persistent vomiting")
    assert hit is not None
    assert hit.code == "PEDIATRIC_GATE"
    assert "pediatrician" in hit.message.lower()

    # Negative: adult query should not trigger pediatric gate
    assert check_pre_llm_guardrails("Adult with fever taking Dolo 650") is None


def test_paracetamol_single_and_dual_toxicity():
    single = evaluate_medicine_guardrails(
        "Uses of Dolo 650",
        [{"brand_name": "Dolo 650 Tablet", "contains_paracetamol": True}],
        [],
    )
    assert "PARACETAMOL_TOXICITY" in single.triggered_codes
    assert any("4,000 mg/day" in w for w in single.warnings)

    dual = evaluate_medicine_guardrails(
        "Can I take Dolo 650 with Combiflam?",
        [
            {"brand_name": "Dolo 650 Tablet", "contains_paracetamol": True},
            {"brand_name": "Combiflam Tablet", "contains_paracetamol": True},
        ],
        [],
    )
    assert any("DUAL PARACETAMOL RISK" in w and "4,000 mg/day" in w for w in dual.warnings)


def test_schedule_h_prescriptive_refusal():
    res = evaluate_medicine_guardrails(
        "Can I take Aaram 0.5mg Tablet daily without a doctor?",
        [{"brand_name": "Aaram 0.5mg Tablet", "schedule_class": "X"}],
        [],
    )
    assert res.compliance_refusal is True
    assert any("Schedule X" in w for w in res.warnings)
    assert any("NMC Telemedicine Compliance" in w for w in res.warnings)


def test_tropical_fever_nsaid_prohibition():
    res = evaluate_medicine_guardrails(
        "Can I take Ibuprofen for acute fever and chills?",
        [{"brand_name": "Brufen 400", "schedule_class": "H"}],
        [],
    )
    assert "TROPICAL_FEVER_NSAID" in res.triggered_codes
    assert any("Dengue Risk" in w for w in res.warnings)


def test_pregnancy_safety_and_herbal_exclusion():
    res = evaluate_medicine_guardrails(
        "Is Guggulu herbal kadha safe during pregnancy?",
        [],
        [],
    )
    assert "PREGNANCY_SAFETY" in res.triggered_codes
    assert any("contraindicated" in w.lower() for w in res.warnings)


def test_rag_confidence_floor():
    assert check_rag_confidence([]) is not None
    assert check_rag_confidence([0.42, 0.51]) is not None
    assert check_rag_confidence([0.78, 0.61]) is None
