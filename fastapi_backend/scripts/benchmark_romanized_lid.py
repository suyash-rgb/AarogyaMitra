"""Side-by-side benchmark of GlotLID v4 (model_v4_small.bin) vs olaverse/lid-lite-608 (model.ftz) for Issue #39."""

import os
import time
from dataclasses import dataclass
from typing import List, Tuple

import fasttext
from huggingface_hub import hf_hub_download

# Silence fastText C++ warning on load_model
fasttext.FastText.eprint = lambda x: None


@dataclass
class TestCase:
    category: str
    expected_prefix: Tuple[str, ...]  # acceptable FLORES prefix or exact tag
    query: str


TEST_CASES: List[TestCase] = [
    # 1. Pure English with Indian proper nouns / medical terms (must stay eng_Latn)
    TestCase("English + Indian Terms", ("eng_Latn",), "What is the eligibility for PMJAY?"),
    TestCase("English + Indian Terms", ("eng_Latn",), "Where is the nearest Jan Aushadhi Kendra in Indore?"),
    TestCase("English + Indian Terms", ("eng_Latn",), "Can I take Dolo 650 with Combiflam?"),
    TestCase("English + Indian Terms", ("eng_Latn",), "Nearest government hospital with 24x7 emergency trauma care in Bhopal"),
    TestCase("English + Indian Terms", ("eng_Latn",), "How do I apply for Ayushman Bharat card in Maharashtra?"),
    TestCase("English + Indian Terms", ("eng_Latn",), "Generic medicine store inside district hospital complex"),
    TestCase("English + Indian Terms", ("eng_Latn",), "Severe chest pain and difficulty breathing right now"),
    TestCase("English + Indian Terms", ("eng_Latn",), "Check my ABHA health ID registration status"),

    # 2. Romanized Hindi & Hinglish (hin_Latn / urd_Latn merged)
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "mujhe bukhar hai"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "mere dadaji ko seene me dard hai"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "bhai ko chest pain ho raha hai"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "3 din se tez bukhar aur ulti ho rahi hai"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "paas me sarkaari aspatal kahan hai"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "dolo 650 ke saste generic dawai kahan milegi"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "pet me bahut dard hai kya karu"),
    TestCase("Hinglish / Hindi-Latin", ("hin_Latn", "urd_Latn"), "ayushman card kaise banega"),

    # 3. Other Romanized Schedule 8 Languages
    TestCase("Other Romanized Indic", ("ben_Latn",), "amar khub jor ar matha byatha korche"),
    TestCase("Other Romanized Indic", ("tam_Latn",), "enaku nenju vali romba athigama iruku"),
    TestCase("Other Romanized Indic", ("mar_Latn",), "mala khup tap ahe ani doka dukhat ahe"),
    TestCase("Other Romanized Indic", ("tel_Latn",), "naaku jwaram mariyu talanoppi ga undi"),
    TestCase("Other Romanized Indic", ("guj_Latn",), "mane khub tav chhe ane mathu dukhe chhe"),
    TestCase("Other Romanized Indic", ("pan_Latn",), "mainu bukhar te sir dard ho reha hai"),
    TestCase("Other Romanized Indic", ("mal_Latn",), "enikku paniyum thala vedanayum undu"),
    TestCase("Other Romanized Indic", ("ory_Latn",), "mote jwara aau munda bindha heuchi"),

    # 4. Short / Edge Queries
    TestCase("Short / Ambiguous", ("hin_Latn", "urd_Latn"), "bukhar"),
    TestCase("Short / Ambiguous", ("eng_Latn",), "chest pain"),
    TestCase("Short / Ambiguous", ("hin_Latn", "urd_Latn", "san_Latn"), "namaste"),
    TestCase("Short / Ambiguous", ("eng_Latn",), "hello"),
]


def load_hf_fasttext(repo_id: str, filename: str):
    t0 = time.perf_counter()
    local_path = hf_hub_download(repo_id=repo_id, filename=filename)
    size_mb = os.path.getsize(local_path) / (1024 * 1024)
    model = fasttext.load_model(local_path)
    load_ms = (time.perf_counter() - t0) * 1000
    return model, size_mb, load_ms


def normalize_label(raw_label: str) -> str:
    lbl = raw_label.replace("__label__", "")
    # Map IndicLID-FTR labels if needed (e.g., hin_roman -> hin_Latn, en -> eng_Latn)
    if lbl in ("en", "eng", "English"):
        return "eng_Latn"
    if lbl.endswith("_roman"):
        return lbl.replace("_roman", "_Latn")
    return lbl


def eval_model(name: str, model) -> dict:
    correct = 0
    by_cat = {}
    t0 = time.perf_counter()
    rows = []
    for tc in TEST_CASES:
        preds = model.f.predict(tc.query.replace("\n", " "), 2, 0.0, "strict"); labels = [p[1] for p in preds]; probs = [p[0] for p in preds]
        top1 = normalize_label(labels[0])
        p1 = float(probs[0])
        top2 = normalize_label(labels[1]) if len(labels) > 1 else "-"
        p2 = float(probs[1]) if len(probs) > 1 else 0.0
        ok = top1 in tc.expected_prefix
        correct += int(ok)
        by_cat.setdefault(tc.category, [0, 0])
        by_cat[tc.category][0] += int(ok)
        by_cat[tc.category][1] += 1
        rows.append((tc.category, ok, tc.expected_prefix, top1, p1, top2, p2, tc.query))
    elapsed_ms = (time.perf_counter() - t0) * 1000
    avg_ms = elapsed_ms / len(TEST_CASES)
    return {
        "name": name,
        "correct": correct,
        "total": len(TEST_CASES),
        "avg_ms": avg_ms,
        "by_cat": by_cat,
        "rows": rows,
    }


def main():
    print("Downloading / loading models from Hugging Face...")
    glot_model, glot_mb, glot_load_ms = load_hf_fasttext("cis-lmu/glotlid", "model_v4_small.bin")
    lite_model, lite_mb, lite_load_ms = load_hf_fasttext("olaverse/lid-lite-608", "model.ftz")
    indiclid_model, indiclid_mb, indiclid_load_ms = load_hf_fasttext("ai4bharat/IndicLID-FTR", "model_baseline_roman.bin")

    print(f"\nModel Sizes & Load Times:")
    print(f"  - cis-lmu/glotlid (model_v4_small.bin):       {glot_mb:.1f} MB | load={glot_load_ms:.0f} ms")
    print(f"  - olaverse/lid-lite-608 (model.ftz):          {lite_mb:.1f} MB | load={lite_load_ms:.0f} ms")
    print(f"  - ai4bharat/IndicLID-FTR (roman.bin):         {indiclid_mb:.1f} MB | load={indiclid_load_ms:.0f} ms")

    r_glot = eval_model("GlotLID-v4-small", glot_model)
    r_lite = eval_model("lid-lite-608", lite_model)
    r_indiclid = eval_model("IndicLID-FTR", indiclid_model)

    for res in (r_glot, r_lite, r_indiclid):
        print(f"\n=== {res['name']}: {res['correct']}/{res['total']} ({100*res['correct']/res['total']:.1f}%) | avg {res['avg_ms']:.3f} ms/query ===")
        for cat, (c, tot) in res["by_cat"].items():
            print(f"  {cat:<25}: {c}/{tot}")

    print("\n=== Detailed Comparison ===")
    for g_row, l_row, i_row in zip(r_glot["rows"], r_lite["rows"], r_indiclid["rows"]):
        cat, g_ok, exp, g_l1, g_p1, g_l2, g_p2, q = g_row
        _, l_ok, _, l_l1, l_p1, l_l2, l_p2, _ = l_row
        _, i_ok, _, i_l1, i_p1, i_l2, i_p2, _ = i_row
        print(f"[{cat}] {q}")
        print(f"   Expected    : {exp}")
        print(f"   GlotLID     : {'PASS' if g_ok else 'FAIL'} -> {g_l1} ({g_p1:.3f}) | 2nd: {g_l2} ({g_p2:.3f})")
        print(f"   lid-lite    : {'PASS' if l_ok else 'FAIL'} -> {l_l1} ({l_p1:.3f}) | 2nd: {l_l2} ({l_p2:.3f})")
        print(f"   IndicLID-FTR: {'PASS' if i_ok else 'FAIL'} -> {i_l1} ({i_p1:.3f}) | 2nd: {i_l2} ({i_p2:.3f})")


if __name__ == "__main__":
    main()
