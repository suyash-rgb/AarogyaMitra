"""Preliminary cleaning & filtering for indian_patient_doctor_qna_unified.csv.

Applies:
1. Store/commerce/price/expiry/delivery noise removal
2. Incomplete/truncated question removal ('...', '…', < 20 chars, or < 3 words)
3. Non-English (Indic Unicode script / non-ASCII heavy) question removal
4. URL / phone / email residue filtering
5. Question-level deduplication (collapsing multi-doctor Lybrate duplicates)

Outputs:
  datasets/new_medicine_pipeline/Patient Doctor QnA/indian_patient_doctor_qna_cleaned_v1.csv
"""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
QNA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline" / "Patient Doctor QnA"
DEFAULT_IN = QNA_DIR / "indian_patient_doctor_qna_unified.csv"
DEFAULT_OUT = QNA_DIR / "indian_patient_doctor_qna_cleaned.csv"
MASTER_CSV = BASE_DIR / "datasets" / "new_medicine_pipeline" / "unified_medicine_master.csv"

MED_CUE_RE = re.compile(
    r"\b(\d+\s*(?:mg|mcg|g|gm|ml|iu|k)|tablet|tablets|capsule|capsules|syrup|drops|"
    r"ointment|cream|gel|injection|inhaler|sachet|dosage|dose|side effect|side effects|"
    r"substitute|generic|before food|after food|empty stomach|missed dose|interact)\b",
    re.IGNORECASE,
)

COMMERCE_NOISE_RE = re.compile(
    r"\b(price|bill|mrp|cost|expiry|expire|expired|refund|return|delivery|deliver|"
    r"order|coupon|discount|shipping|invoice|pack size|packaging|stock|available online|"
    r"cashback|payment|wallet|cancel)\b",
    re.IGNORECASE,
)
INDIC_SCRIPT_RE = re.compile(r"[\u0900-\u0D7F]")
URL_OR_CONTACT_RE = re.compile(r"(https?://|www\.|\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b)", re.I)
COSMETIC_NOISE_RE = re.compile(
    r"\b(toothpaste|toothbrush|shampoo|soap|face\s*wash|cleanser|moisturizer|"
    r"sunscreen|diaper|lip\s*balm|wipes|deodorant|perfume|sanitary\s*pad)\b",
    re.IGNORECASE,
)


def _norm_q(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def clean_qna(in_path: Path, out_path: Path, max_chars: int = 1000) -> None:
    stats: Counter = Counter()
    seen_questions: set[str] = set()
    kept_rows = []

    with in_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        for row in reader:
            stats["raw_total"] += 1
            q = (row.get("question") or "").strip()

            if COMMERCE_NOISE_RE.search(q):
                stats["dropped_commerce_noise"] += 1
                continue

            if q.endswith(("...", "…")) or len(q) < 20 or len(q.split()) < 3:
                stats["dropped_incomplete_or_short"] += 1
                continue

            if INDIC_SCRIPT_RE.search(q):
                stats["dropped_non_english_indic"] += 1
                continue

            if URL_OR_CONTACT_RE.search(q):
                stats["dropped_url_or_contact"] += 1
                continue

            med_ctx = row.get("medicine_context") or ""
            if COSMETIC_NOISE_RE.search(med_ctx) or COSMETIC_NOISE_RE.search(q):
                stats["dropped_cosmetic_toiletry"] += 1
                continue

            if max_chars > 0 and len(q) > max_chars:
                stats["dropped_too_long"] += 1
                continue

            q_key = _norm_q(q)
            if not q_key or q_key in seen_questions:
                stats["dropped_duplicate_question"] += 1
                continue
            seen_questions.add(q_key)

            kept_rows.append(row)
            stats["kept_clean"] += 1

    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(kept_rows)

    print("=== QnA Preliminary Cleaning Summary ===")
    for k in [
        "raw_total",
        "dropped_commerce_noise",
        "dropped_incomplete_or_short",
        "dropped_non_english_indic",
        "dropped_url_or_contact",
        "dropped_cosmetic_toiletry",
        "dropped_too_long",
        "dropped_duplicate_question",
        "kept_clean",
    ]:
        print(f"  {k:30s}: {stats[k]:,}")
    print(f"Output written -> {out_path}")


def _load_master_tokens(master_csv: Path) -> set[str]:
    tokens: set[str] = set()
    if not master_csv.exists():
        return tokens
    with master_csv.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            bn = _norm_q(r.get("brand_name") or "")
            if bn:
                first = bn.split()[0]
                if len(first) >= 4:
                    tokens.add(first)
            comp = _norm_q(r.get("raw_composition") or "")
            if comp:
                first_c = comp.split()[0]
                if len(first_c) >= 5:
                    tokens.add(first_c)
    return tokens


def filter_medicine_candidates_v2(v1_path: Path, v2_path: Path, master_csv: Path = MASTER_CSV) -> None:
    """Filter v1 clean Q&A down to medicine-bearing candidates for Bucket 1 NER."""
    master_tokens = _load_master_tokens(master_csv)
    print(f"Loaded {len(master_tokens):,} medicine_master lookup tokens")

    kept = []
    cue_hits = 0
    dict_hits = 0
    total = 0

    with v1_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        for row in reader:
            total += 1
            q = row.get("question") or ""
            has_cue = bool(MED_CUE_RE.search(q))
            has_dict = False
            if not has_cue and master_tokens:
                q_words = set(_norm_q(q).split())
                has_dict = bool(q_words & master_tokens)
            if has_cue:
                cue_hits += 1
                kept.append(row)
            elif has_dict:
                dict_hits += 1
                kept.append(row)

    with v2_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(kept)

    print("=== QnA Medicine-Bearing Filter (v2) ===")
    print(f"  v1 clean input          : {total:,}")
    print(f"  Matched dosage/med cues : {cue_hits:,}")
    print(f"  Matched master tokens   : {dict_hits:,}")
    print(f"  Total v2 candidates     : {len(kept):,} -> {v2_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=DEFAULT_IN)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--max-chars", type=int, default=1000)
    parser.add_argument("--v2-only", action="store_true")
    args = parser.parse_args()
    if not args.v2_only:
        clean_qna(args.input, args.output, max_chars=args.max_chars)
    filter_medicine_candidates_v2(args.output, args.output)
