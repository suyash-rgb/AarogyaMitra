"""Unify Indian Patient-Doctor Q&A datasets (Apollo, Lybrate, PharmEasy, PlatinumRx)
into a single URL-free, PII-free baseline CSV for publishing and downstream NER curation.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parents[2]
QNA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline" / "Patient Doctor QnA"
OUT_CSV = QNA_DIR / "indian_patient_doctor_qna_unified.csv"

FIELDNAMES = [
    "record_uid",
    "question_group_id",
    "source",
    "question",
    "answer",
    "medicine_context",
    "salt_composition",
    "topic_or_category",
    "medical_speciality",
    "doctor_name",
    "doctor_qualification",
    "patient_gender",
    "patient_age",
    "answered_at",
]


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _sha16(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()[:16]


def _slug_to_context(slug: str) -> str:
    s = _clean(slug).replace("-", " ")
    return re.sub(r"\s+", " ", s).strip()


def _parse_gender_age(asker_info: str, gender_raw: str = "", age_raw: str = "") -> Tuple[str, str]:
    gender = _clean(gender_raw)
    age = _clean(age_raw)
    info = _clean(asker_info)
    if not gender and info:
        mg = re.search(r"\b(Male|Female|Other)\b", info, re.I)
        if mg:
            gender = mg.group(1).capitalize()
    elif gender:
        gender = gender.capitalize()
    if not age and info:
        ma = re.search(r"\b(?:Age\s*)?(\d{1,3})\b", info, re.I)
        if ma:
            age = ma.group(1)
    if age and not age.isdigit():
        m = re.search(r"\d{1,3}", age)
        age = m.group(0) if m else ""
    return gender, age


def _iter_apollo() -> List[Dict[str, str]]:
    path = QNA_DIR / "apollo_healthquery_combined_qna.csv"
    rows: List[Dict[str, str]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            q = _clean(r.get("question"))
            a = _clean(r.get("answer"))
            if not q or not a:
                continue
            gender, age = _parse_gender_age(
                r.get("asker_info", ""), r.get("asker_gender", ""), r.get("asker_age", "")
            )
            rows.append({
                "source": "apollo_pharmacy",
                "question_group_id": f"apollo:{_sha16(_norm_key(q))}",
                "question": q,
                "answer": a,
                "medicine_context": _slug_to_context(r.get("product_slug", "")),
                "salt_composition": "",
                "topic_or_category": "",
                "medical_speciality": "",
                "doctor_name": _clean(r.get("doctor_name")),
                "doctor_qualification": _clean(r.get("doctor_qualification")),
                "patient_gender": gender,
                "patient_age": age,
                "answered_at": _clean(r.get("answered_ago")),
            })
    return rows


def _iter_lybrate() -> List[Dict[str, str]]:
    path = QNA_DIR / "lybrate_qna.csv"
    rows: List[Dict[str, str]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            q = _clean(r.get("question"))
            a = _clean(r.get("answer"))
            if not q or not a:
                continue
            qid = _clean(r.get("question_id")) or _sha16(_norm_key(q))
            spec = _clean(r.get("doctor_speciality")) or _clean(r.get("primary_speciality"))
            rows.append({
                "source": "lybrate",
                "question_group_id": f"lybrate:{qid}",
                "question": q,
                "answer": a,
                "medicine_context": "",
                "salt_composition": "",
                "topic_or_category": _clean(r.get("topics")),
                "medical_speciality": spec,
                "doctor_name": _clean(r.get("doctor_name")),
                "doctor_qualification": _clean(r.get("doctor_degrees")),
                "patient_gender": "",
                "patient_age": "",
                "answered_at": _clean(r.get("answered_at")),
            })
    return rows


def _iter_pharmeasy() -> List[Dict[str, str]]:
    path = QNA_DIR / "pharmeasy_askeasy_qna.csv"
    rows: List[Dict[str, str]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            q = _clean(r.get("question"))
            a = _clean(r.get("answer"))
            if not q or not a:
                continue
            rows.append({
                "source": "pharmeasy",
                "question_group_id": f"pharmeasy:{_sha16(_norm_key(q))}",
                "question": q,
                "answer": a,
                "medicine_context": "",
                "salt_composition": "",
                "topic_or_category": _clean(r.get("category")),
                "medical_speciality": "",
                "doctor_name": _clean(r.get("doctor_name")),
                "doctor_qualification": "",
                "patient_gender": "",
                "patient_age": "",
                "answered_at": _clean(r.get("answered_at")) or _clean(r.get("asked_at")),
            })
    return rows


def _iter_platinumrx() -> List[Dict[str, str]]:
    path = QNA_DIR / "platinumrx_qna.csv"
    rows: List[Dict[str, str]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            q = _clean(r.get("question"))
            a = _clean(r.get("answer"))
            if not q or not a:
                continue
            gender, age = _parse_gender_age(r.get("asker_info", ""))
            rows.append({
                "source": "platinumrx",
                "question_group_id": f"platinumrx:{_sha16(_norm_key(q))}",
                "question": q,
                "answer": a,
                "medicine_context": _clean(r.get("medicine_name")),
                "salt_composition": _clean(r.get("salt_composition")),
                "topic_or_category": "",
                "medical_speciality": "",
                "doctor_name": _clean(r.get("expert_name")),
                "doctor_qualification": _clean(r.get("expert_qualification")),
                "patient_gender": gender,
                "patient_age": age,
                "answered_at": "",
            })
    return rows


def main() -> None:
    all_rows = _iter_apollo() + _iter_lybrate() + _iter_pharmeasy() + _iter_platinumrx()
    seen_qa: set[str] = set()
    source_counts: Counter = Counter()
    deduped = 0
    written = 0
    with_med_ctx = 0

    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        for row in all_rows:
            qa_key = _sha16(f"{_norm_key(row['question'])}||{_norm_key(row['answer'])}")
            if qa_key in seen_qa:
                deduped += 1
                continue
            seen_qa.add(qa_key)
            row["record_uid"] = _sha16(f"{row['source']}||{qa_key}")
            writer.writerow(row)
            written += 1
            source_counts[row["source"]] += 1
            if row["medicine_context"]:
                with_med_ctx += 1

    print(f"Total input rows (non-empty Q&A): {len(all_rows)}")
    print(f"Duplicates removed: {deduped}")
    print(f"Final unified rows written: {written} -> {OUT_CSV}")
    print(f"Rows with medicine_context: {with_med_ctx}")
    print("Breakdown by source:", dict(source_counts))


if __name__ == "__main__":
    main()
