"""Generate a balanced 200+200 (400-row) dataset for FACILITY_LOCATOR sub-routing
(JAN_AUSHADHI_KENDRA vs GOVT_HOSPITALS) using the configured Groq/Grok model in .env.

- Minority class (JAN_AUSHADHI_KENDRA, 21 -> 200): generates BOTH short/direct AND long/complex queries.
- Majority class (GOVT_HOSPITALS, 179 -> 200): generates ONLY long/complex multi-clause queries.
"""

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path
from typing import List

from dotenv import load_dotenv
from groq import Groq

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BACKEND_DIR / ".env")

INPUT_CSV = BACKEND_DIR / "datasets" / "fine-tuning" / "facility_subrouter_dataset.csv"
DEFAULT_OUT = BACKEND_DIR / "datasets" / "fine-tuning" / "facility_subrouter_balanced_400.csv"

API_KEY = os.getenv("FASTAPI_GROK_API_KEY")
API_URL = os.getenv("FASTAPI_GROK_API_URL")
MODEL_NAME = os.getenv("FASTAPI_GROK_MODEL", "openai/gpt-oss-20b")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _extract_json_array(raw_text: str) -> List[str]:
    text = (raw_text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    m = re.search(r"\[.*\]", text, flags=re.DOTALL)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, list):
                return [str(x).strip() for x in data if isinstance(x, str) and str(x).strip()]
        except Exception:
            pass
    # Fallback: extract all complete JSON-quoted strings if output truncated near the end
    strings = re.findall(r'"([^"\\]{12,})"', text)
    return [s.strip() for s in strings if s.strip()]


def _call_llm(client: Groq, prompt: str, temperature: float = 0.85) -> List[str]:
    resp = client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a synthetic dataset generator for an Indian rural healthcare assistant (AarogyaMitra). "
                    "Write STRICTLY in English (ASCII letters/numbers/punctuation only, zero Devanagari or Indic scripts). "
                    "Return ONLY a valid JSON array of unique user query strings. No numbering, no commentary."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        temperature=temperature,
        max_tokens=2048,
    )
    content = resp.choices[0].message.content or "[]"
    return _extract_json_array(content)


def generate_kendra_queries(client: Groq, existing_lower: set, needed: int) -> List[str]:
    collected: List[str] = []
    buckets = [
        "SHORT/DIRECT queries (4-8 words each) asking for nearby Jan Aushadhi Kendras, PMBJK stores, or generic medicine shops across Indian cities, towns, villages, and pincodes.",
        "SHORT/INDIRECT queries (5-9 words each) asking where to buy cheap/affordable generic medicines, tablets, or syrups nearby WITHOUT using the words 'Jan Aushadhi' or 'PMBJK'.",
        "LONG/COMPLEX multi-clause queries (13-24 words each) from patients or ASHA workers looking for affordable generic substitutes (e.g., insulin, BP/diabetes/fever/antibiotic/heart tablets, Dolo 650, Metformin) at government-subsidized pharmacies with landmarks, districts, or timing constraints.",
        "MIXED short & long informal/voice-translated rural queries (8-20 words each) asking where to get sasti dawai / low-cost generic medicine stores near bus stands, railway stations, tehsils, or PHCs.",
    ]

    round_idx = 0
    while len(collected) < needed and round_idx < 20:
        desc = buckets[round_idx % len(buckets)]
        round_idx += 1
        batch_ask = min(15, needed - len(collected) + 3)
        prompt = (
            f"Generate {batch_ask} unique, realistic Indian user queries for class JAN_AUSHADHI_KENDRA.\n"
            f"Requirement: {desc}\n"
            "Vary Indian states, districts, villages, and pincodes naturally.\n"
            "Return ONLY a JSON array of strings."
        )
        try:
            for q in _call_llm(client, prompt):
                ql = q.lower()
                if q.isascii() and ql not in existing_lower:
                    existing_lower.add(ql)
                    collected.append(q)
                    if len(collected) >= needed:
                        break
        except Exception as e:
            print(f"[!] Kendra batch {round_idx} error: {e}")

    return collected[:needed]


def generate_long_hospital_queries(client: Groq, existing_lower: set, needed: int) -> List[str]:
    collected: List[str] = []
    attempts = 0
    while len(collected) < needed and attempts < 8:
        attempts += 1
        ask = min(15, needed - len(collected) + 5)
        prompt = (
            f"Generate {ask} unique, LONG and COMPLEX multi-clause Indian user queries (STRICTLY 14 to 26 words each) "
            "for class GOVT_HOSPITALS (government hospitals, PHCs, CHCs, district hospitals, maternity wards, trauma centers, blood banks, diagnostic labs).\n"
            "Include realistic rural/urban context: patient condition or specialty needed, Ayushman card acceptance, 24x7 availability, district/village/pincode.\n"
            "Do NOT include pharmacy/medicine-buying/Jan Aushadhi queries.\n"
            "Return ONLY a JSON array of strings."
        )
        try:
            for q in _call_llm(client, prompt):
                ql = q.lower()
                if q.isascii() and len(q.split()) >= 12 and ql not in existing_lower:
                    existing_lower.add(ql)
                    collected.append(q)
                    if len(collected) >= needed:
                        break
        except Exception as e:
            print(f"[!] Hospital attempt {attempts} error: {e}")

    return collected[:needed]


def main():
    parser = argparse.ArgumentParser(description="Balance facility_subrouter_dataset to 200+200 using Groq/Grok.")
    parser.add_argument("--input", type=Path, default=INPUT_CSV)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--target-per-class", type=int, default=200)
    args = parser.parse_args()

    if not API_KEY:
        raise RuntimeError("FASTAPI_GROK_API_KEY not found in .env")

    client = Groq(api_key=API_KEY)
    print(f"Using model={MODEL_NAME} (endpoint={API_URL})")

    source_path = args.output if args.output.exists() else args.input
    kendra_rows: List[dict] = []
    hospital_rows: List[dict] = []
    seen_lower = set()

    with open(source_path, "r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            txt = (r.get("text") or "").strip()
            lbl = (r.get("sub_label") or "").strip().upper()
            if not txt or not txt.isascii():
                continue
            if lbl == "GOVT_FACILITY":
                lbl = "GOVT_HOSPITALS"
            if txt.lower() in seen_lower:
                continue
            seen_lower.add(txt.lower())
            if lbl == "JAN_AUSHADHI_KENDRA":
                kendra_rows.append({"text": txt, "sub_label": "JAN_AUSHADHI_KENDRA"})
            elif lbl == "GOVT_HOSPITALS":
                hospital_rows.append({"text": txt, "sub_label": "GOVT_HOSPITALS"})

    need_k = max(0, args.target_per_class - len(kendra_rows))
    need_h = max(0, args.target_per_class - len(hospital_rows))
    print(f"Loaded from {source_path.name} -> JAN_AUSHADHI_KENDRA={len(kendra_rows)} (need +{need_k}), GOVT_HOSPITALS={len(hospital_rows)} (need +{need_h})")

    if need_k > 0:
        new_k = generate_kendra_queries(client, seen_lower, need_k)
        kendra_rows.extend({"text": q, "sub_label": "JAN_AUSHADHI_KENDRA"} for q in new_k)
    if need_h > 0:
        new_h = generate_long_hospital_queries(client, seen_lower, need_h)
        hospital_rows.extend({"text": q, "sub_label": "GOVT_HOSPITALS"} for q in new_h)

    all_rows = kendra_rows + hospital_rows
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["text", "sub_label"])
        writer.writeheader()
        writer.writerows(all_rows)

    print(
        f"Saved {len(all_rows)} rows -> {args.output}\n"
        f"  JAN_AUSHADHI_KENDRA : {len(kendra_rows)}\n"
        f"  GOVT_HOSPITALS      : {len(hospital_rows)}"
    )


if __name__ == "__main__":
    main()
