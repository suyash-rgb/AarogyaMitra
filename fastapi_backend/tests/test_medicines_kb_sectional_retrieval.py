"""Focused sectional-retrieval & latency benchmark against chunked Qdrant 'medicines_kb'.

Tests pre-embedded section chunks (no live monograph sentence embedding) for the
sectional queries from the H4 benchmark suite and reports p50/p95 query latency.
"""

import sys
import time
from pathlib import Path

import pytest
from fastembed import TextEmbedding
from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

QDRANT_STORAGE = BACKEND_DIR / "data" / "qdrant_storage"
COLLECTION_NAME = "medicines_kb"

_LATENCIES_MS: list[float] = []


@pytest.fixture(scope="module")
def kb():
    embed_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
    client = QdrantClient(path=str(QDRANT_STORAGE))
    assert client.collection_exists(COLLECTION_NAME), "medicines_kb collection missing"
    yield client, embed_model
    if _LATENCIES_MS:
        lats = sorted(_LATENCIES_MS)
        p50 = lats[len(lats) // 2]
        p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))]
        print(f"\n[SECTIONAL QDRANT TELEMETRY] queries={len(lats)} | p50={p50:.1f}ms | p95={p95:.1f}ms")


def _query_section(kb_tuple, salt_key: str, query: str, limit: int = 2) -> str:
    client, embed_model = kb_tuple
    t0 = time.perf_counter()
    q_vec = list(embed_model.embed([query]))[0].tolist()
    resp = client.query_points(
        collection_name=COLLECTION_NAME,
        query=q_vec,
        query_filter=qmodels.Filter(
            must=[
                qmodels.FieldCondition(
                    key="metadata.canonical_salt_key",
                    match=qmodels.MatchValue(value=salt_key),
                )
            ]
        ),
        limit=limit,
        with_payload=True,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    _LATENCIES_MS.append(dt_ms)

    chunks = []
    for pt in resp.points:
        meta = (pt.payload or {}).get("metadata", {})
        sec = meta.get("section_text") or (pt.payload or {}).get("text", "")
        chunks.append(sec)
    return " ".join(chunks).lower()


def test_sectional_drug_interaction_abacavir(kb):
    txt = _query_section(kb, "allopurinol_300mg", "Can I take Aaluric 300mg with Abacavir?")
    assert "abacavir" in txt


def test_sectional_food_timing_aaluric(kb):
    txt = _query_section(kb, "allopurinol_300mg", "Should Aaluric 300mg be taken before or after food?")
    assert "after" in txt or "food" in txt or "meal" in txt


def test_sectional_uses_a_cet_10mg(kb):
    txt = _query_section(kb, "cetirizine_10mg", "What is A-Cet 10mg Tablet used for?")
    assert "allergic" in txt or "antihistamine" in txt or "itching" in txt


def test_sectional_side_effects_a_mycin(kb):
    txt = _query_section(kb, "azithromycin_500mg", "What are the side effects of A-Mycin Tablet?")
    assert "vomiting" in txt or "nausea" in txt or "abdominal" in txt


def test_sectional_food_timing_aaram_0_5mg(kb):
    txt = _query_section(kb, "alprazolam_0.5mg", "Should Aaram 0.5mg Tablet be taken with or without food?")
    assert "with or without food" in txt


def test_sectional_interactions_aa_5_tablet(kb):
    txt = _query_section(kb, "levocetirizine_5mg", "Does AA 5 Tablet interact with Aprepitant or Zafirlukast?")
    assert "aprepitant" in txt or "zafirlukast" in txt


def test_sectional_mechanism_aaluric_300mg(kb):
    txt = _query_section(kb, "allopurinol_300mg", "How does Aaluric 300mg Tablet help with gout?")
    assert "uric acid" in txt


def test_sectional_driving_caution_dox_10mg(kb):
    txt = _query_section(kb, "doxepin_10mg", "Can I drive after taking Dox 10mg Tablet?")
    assert "drowsiness" in txt or "sleepiness" in txt or "drive" in txt


def test_sectional_precautions_ancid_300mg(kb):
    txt = _query_section(kb, "ranitidine_300mg", "Is Ancid 300mg Tablet safe if I have kidney or liver problems?")
    assert "kidney" in txt or "liver" in txt


def test_sectional_time_of_day_fulpan_40mg(kb):
    txt = _query_section(kb, "pantoprazole_40mg", "What time of the day should Fulpan 40mg Tablet be taken?")
    assert "empty stomach" in txt or "before" in txt or "morning" in txt


def test_sectional_pregnancy_a_bec_tablet(kb):
    txt = _query_section(kb, "abacavir_300mg", "Can I take A-Bec Tablet during pregnancy?")
    assert "pregnant" in txt or "pregnancy" in txt


def test_sectional_breastfeeding_abalam_tablet(kb):
    txt = _query_section(kb, "abacavir_600mg+lamivudine_300mg", "Is Abalam Tablet safe while breastfeeding?")
    assert "breastfeeding" in txt
