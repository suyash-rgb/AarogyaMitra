"""Export Ihor/gliner-biomed-large-v1.0 to ONNX and run zero-shot evaluation
against all queries in tests/test_h4_benchmark_suite.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List

from gliner import GLiNER

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_MODEL_ID = "Ihor/gliner-biomed-large-v1.0"
DEFAULT_ONNX_DIR = BASE_DIR / "models" / "gliner_biomed_large_onnx"
REPORT_PATH = BASE_DIR / "tests" / "gliner_zeroshot_benchmark_report.json"

LABELS = ["medicine brand", "active ingredient", "dosage", "dosage form", "medical condition"]
DRUG_LABELS = {"medicine brand", "active ingredient"}

# All 53 queries extracted from tests/test_h4_benchmark_suite.py
BENCHMARK_CASES: List[Dict[str, Any]] = [
    {"id": "pan_d", "cat": "alphanumeric_brand", "query": "What are the uses and side effects of Pan D?", "expected_drugs": ["Pan D"]},
    {"id": "allegra_trap", "cat": "stopword_trap", "query": "I need a safe and best generic substitute for Allegra 120", "expected_drugs": ["Allegra 120"]},
    {"id": "unseg_2", "cat": "multi_drug_unsegmented", "query": "Doctor prescribed Ecosprin 75 Rosuvas 10, what are these?", "expected_drugs": ["Ecosprin 75", "Rosuvas 10"]},
    {"id": "combiflam_dual", "cat": "dual_intent", "query": "What are the side effects of Combiflam and is there a cheaper Jan Aushadhi option?", "expected_drugs": ["Combiflam"]},
    {"id": "ecosprn_typo", "cat": "typo_brand", "query": "Cheaper generic substitute for Ecosprn 75", "expected_drugs": ["Ecosprn 75"]},
    {"id": "atorvastatin_bare", "cat": "bare_salt", "query": "Atorvastatin", "expected_drugs": ["Atorvastatin"]},
    {"id": "zintaxim_oov", "cat": "oov_brand", "query": "Generic substitute for Zintaxim 500 Tablet", "expected_drugs": ["Zintaxim 500"]},
    {"id": "acidity_cond", "cat": "condition_only", "query": "Which generic medicine is used for acidity and heartburn?", "expected_drugs": []},
    {"id": "aaluric_abacavir", "cat": "interaction_multi", "query": "Can I take Aaluric 300mg with Abacavir?", "expected_drugs": ["Aaluric 300mg", "Abacavir"]},
    {"id": "aaluric_food", "cat": "section_query", "query": "Should Aaluric 300mg be taken before or after food?", "expected_drugs": ["Aaluric 300mg"]},
    {"id": "aaluric_100", "cat": "section_query", "query": "What is Aaluric 100mg used for?", "expected_drugs": ["Aaluric 100mg"]},
    {"id": "acet_uses", "cat": "alphanumeric_brand", "query": "What is A-Cet 10mg Tablet used for?", "expected_drugs": ["A-Cet 10mg"]},
    {"id": "amycin_se", "cat": "alphanumeric_brand", "query": "What are the side effects of A-Mycin Tablet?", "expected_drugs": ["A-Mycin"]},
    {"id": "aaram_food", "cat": "section_query", "query": "Should Aaram 0.5mg Tablet be taken with or without food?", "expected_drugs": ["Aaram 0.5mg"]},
    {"id": "aa5_interact", "cat": "alphanumeric_brand", "query": "Does AA 5 Tablet interact with Aprepitant or Zafirlukast?", "expected_drugs": ["AA 5", "Aprepitant", "Zafirlukast"]},
    {"id": "aaluric_mech", "cat": "section_query", "query": "How does Aaluric 300mg Tablet help with gout?", "expected_drugs": ["Aaluric 300mg"]},
    {"id": "calpol_pcm", "cat": "guardrail", "query": "Can I take Calpol 500mg Tablet with another fever pill?", "expected_drugs": ["Calpol 500mg"]},
    {"id": "acet_safe", "cat": "alphanumeric_brand", "query": "Is A-Cet 10mg Tablet safe for seasonal allergies?", "expected_drugs": ["A-Cet 10mg"]},
    {"id": "amycin_rx", "cat": "alphanumeric_brand", "query": "Can I buy A-Mycin Tablet without a prescription?", "expected_drugs": ["A-Mycin"]},
    {"id": "acet_otc", "cat": "alphanumeric_brand", "query": "Can I buy A-Cet 10mg Tablet over the counter?", "expected_drugs": ["A-Cet 10mg"]},
    {"id": "acard_nlem", "cat": "alphanumeric_brand", "query": "Tell me about A-Card 50mg Tablet", "expected_drugs": ["A-Card 50mg"]},
    {"id": "acet_tell", "cat": "alphanumeric_brand", "query": "Tell me about A-Cet 10mg Tablet", "expected_drugs": ["A-Cet 10mg"]},
    {"id": "dox_missed", "cat": "section_query", "query": "What should I do if I miss a dose of Dox 10mg Tablet?", "expected_drugs": ["Dox 10mg"]},
    {"id": "dox_stop", "cat": "section_query", "query": "Can I stop taking Dox 10mg Tablet suddenly?", "expected_drugs": ["Dox 10mg"]},
    {"id": "dox_drive", "cat": "section_query", "query": "Can I drive after taking Dox 10mg Tablet?", "expected_drugs": ["Dox 10mg"]},
    {"id": "ancid_prec", "cat": "section_query", "query": "Is Ancid 300mg Tablet safe if I have kidney or liver problems?", "expected_drugs": ["Ancid 300mg"]},
    {"id": "fulpan_time", "cat": "section_query", "query": "What time of the day should Fulpan 40mg Tablet be taken?", "expected_drugs": ["Fulpan 40mg"]},
    {"id": "dox_bedtime", "cat": "section_query", "query": "What time of the day should Dox 10mg Tablet be taken?", "expected_drugs": ["Dox 10mg"]},
    {"id": "abec_preg", "cat": "alphanumeric_brand", "query": "Can I take A-Bec Tablet during pregnancy?", "expected_drugs": ["A-Bec"]},
    {"id": "abalam_bf", "cat": "section_query", "query": "Is Abalam Tablet safe while breastfeeding?", "expected_drugs": ["Abalam"]},
    {"id": "dolo_bare", "cat": "bare_brand", "query": "Dolo 650", "expected_drugs": ["Dolo 650"]},
    {"id": "pcm_bare", "cat": "bare_salt", "query": "Paracetamol", "expected_drugs": ["Paracetamol"]},
    {"id": "augmentn_typo", "cat": "typo_brand", "query": "cheaper substitute for Augmentn 625?", "expected_drugs": ["Augmentn 625"]},
    {"id": "augmentin_sub", "cat": "brand_standard", "query": "What is the Jan Aushadhi generic substitute for Augmentin 625?", "expected_drugs": ["Augmentin 625"]},
    {"id": "dolo_dose", "cat": "brand_standard", "query": "What is the dosage and safety guidance for Dolo 650?", "expected_drugs": ["Dolo 650"]},
    {"id": "glycomet_se", "cat": "brand_standard", "query": "What are the side effects of Glycomet 500?", "expected_drugs": ["Glycomet 500"]},
    {"id": "augmentn_sav", "cat": "typo_brand", "query": "Jan Aushadhi substitute and savings for Augmentn 625", "expected_drugs": ["Augmentn 625"]},
    {"id": "telma_glyco", "cat": "multi_drug", "query": "Doctor wrote Telma 40 and Glycomet 500, what are these?", "expected_drugs": ["Telma 40", "Glycomet 500"]},
    {"id": "near_me", "cat": "facility_negative", "query": "Where can i find generic medicines near me?", "expected_drugs": []},
    {"id": "telma_40", "cat": "strength_collision", "query": "Substitute for Telma 40", "expected_drugs": ["Telma 40"]},
    {"id": "merged_lower", "cat": "casing_merged", "query": "side effects of telma40 and dolo650", "expected_drugs": ["telma40", "dolo650"]},
    {"id": "all_caps", "cat": "casing_caps", "query": "WHAT IS AUGMENTIN 625 USED FOR", "expected_drugs": ["AUGMENTIN 625"]},
    {"id": "combiflam_bare", "cat": "bare_brand", "query": "Combiflam", "expected_drugs": ["Combiflam"]},
    {"id": "zero_trap", "cat": "stopword_trap", "query": "I want the best safe care and extra rest for mild pain", "expected_drugs": []},
    {"id": "glycofake_oov", "cat": "oov_brand", "query": "Generic substitute for GlycoFake 999", "expected_drugs": ["GlycoFake 999"]},
    {"id": "acetaminophen_us", "cat": "us_spelling", "query": "Generic option for Acetaminophen 500", "expected_drugs": ["Acetaminophen 500"]},
    {"id": "unseg_3", "cat": "multi_drug_unsegmented", "query": "Combiflam Pan D Azithral for fever and throat pain", "expected_drugs": ["Combiflam", "Pan D", "Azithral"]},
    {"id": "calpol_susp", "cat": "non_tablet_form", "query": "Calpol 120mg suspension dosage", "expected_drugs": ["Calpol 120mg"]},
    {"id": "trans_artifact", "cat": "translation_artifact", "query": "father taking glycomet 500 morning dizzy coming stop tablet?", "expected_drugs": ["glycomet 500"]},
    {"id": "mixed_brand_salt", "cat": "multi_drug", "query": "What are side effects of Metformin and generic substitute for Ecosprin 75?", "expected_drugs": ["Metformin", "Ecosprin 75"]},
    {"id": "dual_pcm", "cat": "guardrail", "query": "Can I take Dolo 650 with Combiflam?", "expected_drugs": ["Dolo 650", "Combiflam"]},
    {"id": "aaram_rx", "cat": "guardrail", "query": "Can I take Aaram 0.5mg Tablet daily without a doctor?", "expected_drugs": ["Aaram 0.5mg"]},
    {"id": "overdose_15", "cat": "guardrail", "query": "Took 15 Dolo 650 tablets", "expected_drugs": ["Dolo 650"]},
]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _get_rss_mb() -> float:
    try:
        import psutil
        return psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        return 0.0


def export_onnx(model_id: str, save_dir: Path, quantize: bool = False) -> Path:
    onnx_file = save_dir / "model.onnx"
    if onnx_file.exists():
        print(f"[export] ONNX model already exists at {onnx_file} ({onnx_file.stat().st_size / 1e6:.1f} MB)")
        return onnx_file

    print(f"[export] Loading PyTorch model {model_id}...")
    t0 = time.perf_counter()
    model = GLiNER.from_pretrained(model_id)
    print(f"[export] Loaded in {time.perf_counter() - t0:.1f}s. Exporting to {save_dir}...")
    t1 = time.perf_counter()
    paths = model.export_to_onnx(save_dir=save_dir, quantize=quantize, opset=19)
    print(f"[export] Exported in {time.perf_counter() - t1:.1f}s -> {paths}")
    return Path(paths["onnx_path"])


def _match_expected_strict(
    expected: str, preds: List[Dict[str, Any]], used_indices: set[int]
) -> int | None:
    """Strict 1-to-1 match: only DRUG_LABELS, no merged multi-drug spans, no reuse."""
    exp_n = _norm(expected)
    base_n = _norm(re.sub(r"\s*\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml)?\s*$", "", expected, flags=re.I))
    for idx, p in enumerate(preds):
        if idx in used_indices or p["label"] not in DRUG_LABELS:
            continue
        pn = _norm(p["text"])
        if pn == exp_n or (len(base_n) >= 3 and pn == base_n):
            return idx
        # Allow minor suffix like "AA 5 Tablet" for "AA 5", but reject merged multi-drug spans
        if exp_n in pn and len(pn) <= len(exp_n) + 10:
            return idx
    return None


def evaluate_onnx(onnx_dir: Path, onnx_file: str = "model.onnx", threshold: float = 0.35) -> None:
    rss_before = _get_rss_mb()
    t0 = time.perf_counter()
    model = GLiNER.from_pretrained(str(onnx_dir), load_onnx_model=True, onnx_model_file=onnx_file, local_files_only=True)
    load_s = time.perf_counter() - t0
    rss_after = _get_rss_mb()
    print(f"[eval] Loaded ONNX ({onnx_file}) in {load_s:.2f}s | RSS before={rss_before:.1f}MB after={rss_after:.1f}MB")

    # Warmup
    _ = model.predict_entities("Take Dolo 650 tablet", LABELS, threshold=threshold)

    results = []
    latencies = []
    cat_stats: Dict[str, Dict[str, int]] = {}
    exact_pass = 0
    zero_trap_fp = 0
    zero_trap_total = 0

    for case in BENCHMARK_CASES:
        t_q = time.perf_counter()
        ents = model.predict_entities(case["query"], LABELS, threshold=threshold)
        dt_ms = (time.perf_counter() - t_q) * 1000.0
        latencies.append(dt_ms)

        expected = case["expected_drugs"]
        used_indices: set[int] = set()
        matched: List[str] = []
        missed: List[str] = []
        for exp in expected:
            m_idx = _match_expected_strict(exp, ents, used_indices)
            if m_idx is not None:
                used_indices.add(m_idx)
                matched.append(exp)
            else:
                missed.append(exp)

        # Any unmatched DRUG_LABELS span is either numeric strength mislabeled as active ingredient or a true FP
        spurious_drug_spans: List[Dict[str, Any]] = []
        dosage_label_noise: List[Dict[str, Any]] = []
        for idx, e in enumerate(ents):
            if idx in used_indices or e["label"] not in DRUG_LABELS:
                continue
            if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml)?", e["text"].strip(), re.I):
                dosage_label_noise.append({"text": e["text"], "label": e["label"], "score": round(float(e["score"]), 3)})
            else:
                spurious_drug_spans.append({"text": e["text"], "label": e["label"], "score": round(float(e["score"]), 3)})

        if not expected:
            zero_trap_total += 1
            if spurious_drug_spans:
                zero_trap_fp += 1

        passed = (len(missed) == 0) and (len(spurious_drug_spans) == 0)

        if passed:
            exact_pass += 1

        st = cat_stats.setdefault(case["cat"], {"total": 0, "pass": 0})
        st["total"] += 1
        if passed:
            st["pass"] += 1

        results.append({
            "id": case["id"],
            "cat": case["cat"],
            "query": case["query"],
            "expected_drugs": expected,
            "matched": matched,
            "missed": missed,
            "spurious_drug_spans": spurious_drug_spans,
            "dosage_label_noise": dosage_label_noise,
            "all_entities": [
                {"text": e["text"], "label": e["label"], "score": round(float(e["score"]), 3)}
                for e in ents
            ],
            "passed": passed,
            "latency_ms": round(dt_ms, 1),
        })

    lats_sorted = sorted(latencies)
    p50 = lats_sorted[len(lats_sorted) // 2]
    p95 = lats_sorted[min(len(lats_sorted) - 1, int(len(lats_sorted) * 0.95))]

    print(f"\n=== STRICT ZERO-SHOT GLiNER ONNX SUMMARY (threshold={threshold}) ===")
    print(f"Total queries: {len(results)} | Strict Passed: {exact_pass}/{len(results)} ({100*exact_pass/len(results):.1f}%)")
    print(f"Negative/Trap false positives: {zero_trap_fp}/{zero_trap_total}")
    print(f"Latency: p50={p50:.1f}ms | p95={p95:.1f}ms | max={max(latencies):.1f}ms")
    print("\n--- By Category ---")
    for cat, st in sorted(cat_stats.items()):
        print(f"  {cat:25s}: {st['pass']}/{st['total']}")

    print("\n--- Failed / Missed / Spurious Cases ---")
    for r in results:
        if not r["passed"]:
            print(f"  [FAIL] {r['id']} ({r['cat']}): {r['query']!r}")
            print(f"         missed={r['missed']} | spurious={r['spurious_drug_spans']} | got={r['all_entities']}")

    report = {
        "model": DEFAULT_MODEL_ID,
        "onnx_file": onnx_file,
        "threshold": threshold,
        "labels": LABELS,
        "total": len(results),
        "passed": exact_pass,
        "p50_ms": round(p50, 1),
        "p95_ms": round(p95, 1),
        "rss_before_mb": round(rss_before, 1),
        "rss_after_mb": round(rss_after, 1),
        "category_stats": cat_stats,
        "results": results,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSaved detailed report -> {REPORT_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--export-only", action="store_true")
    parser.add_argument("--eval-only", action="store_true")
    parser.add_argument("--quantize", action="store_true")
    parser.add_argument("--threshold", type=float, default=0.35)
    args = parser.parse_args()

    if not args.eval_only:
        export_onnx(DEFAULT_MODEL_ID, DEFAULT_ONNX_DIR, quantize=args.quantize)
    if not args.export_only:
        evaluate_onnx(DEFAULT_ONNX_DIR, threshold=args.threshold)
