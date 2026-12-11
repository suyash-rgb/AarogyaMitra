"""Benchmark LatentAILabs/bhasha-lid-indic using its official lid_wrapper.LID (TokenClassification) on the 28 Issue #39 queries."""

import importlib.util
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from huggingface_hub import hf_hub_download

from benchmark_romanized_lid import TEST_CASES

MODEL_ID = "LatentAILabs/bhasha-lid-indic"

LABEL_MAP = {
    "en": "eng_Latn",
    "hi": "hin_Latn",
    "ur": "urd_Latn",
    "hi/ur": "hin_Latn",
    "bn": "ben_Latn",
    "ta": "tam_Latn",
    "te": "tel_Latn",
    "mr": "mar_Latn",
    "gu": "guj_Latn",
    "kn": "kan_Latn",
    "ml": "mal_Latn",
    "pa": "pan_Latn",
    "or": "ory_Latn",
}


def main():
    wrapper_path = hf_hub_download(MODEL_ID, "lid_wrapper.py")
    spec = importlib.util.spec_from_file_location("lid_wrapper", wrapper_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    t0 = time.perf_counter()
    lid = mod.LID(MODEL_ID, device="cpu")
    load_ms = (time.perf_counter() - t0) * 1000
    print(f"Loaded {MODEL_ID} (TokenClassification via lid_wrapper.LID) in {load_ms:.0f} ms")

    correct = 0
    by_cat = {}
    rows = []
    t_inf = time.perf_counter()
    for tc in TEST_CASES:
        res = lid(tc.query)
        pred = LABEL_MAP.get(res["main"], res["main"])
        ok = pred in tc.expected_prefix
        correct += int(ok)
        by_cat.setdefault(tc.category, [0, 0])
        by_cat[tc.category][0] += int(ok)
        by_cat[tc.category][1] += 1
        rows.append((tc.category, ok, tc.expected_prefix, pred, res["main"], res["share"], res["mixed"], tc.query))

    avg_ms = ((time.perf_counter() - t_inf) * 1000) / len(TEST_CASES)
    print(f"\n=== {MODEL_ID} (lid_wrapper.LID): {correct}/{len(TEST_CASES)} ({100*correct/len(TEST_CASES):.1f}%) | avg {avg_ms:.2f} ms/query (CPU) ===")
    for cat, (c, tot) in by_cat.items():
        print(f"  {cat:<25}: {c}/{tot}")

    print("\n=== Detailed Predictions ===")
    for cat, ok, exp, pred, raw_main, share, mixed, q in rows:
        print(f"[{cat}] {q}")
        print(f"   {'PASS' if ok else 'FAIL'} -> {pred} (raw={raw_main}, mixed={mixed}, share={share}) | Expected: {exp}")


if __name__ == "__main__":
    main()
