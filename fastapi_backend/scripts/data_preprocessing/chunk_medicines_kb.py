"""Chunk unified_salts_kb_clean.jsonl (11,038 salts) into section-labelled Qdrant chunks.

Eliminates bge-small 512-token truncation (38.6% of salts exceeded 2,000 chars)
and vector dilution by splitting each salt monograph into focused section points:
  - uses_overview
  - dosage_food_timing
  - side_effects
  - precautions_pregnancy_organ
  - mechanism_of_action
  - drug_interactions

Any section longer than MAX_SECTION_CHARS (1,400 chars, ~350 tokens) is
automatically sub-split at sentence boundaries with 1-sentence overlap.

Output:
  datasets/new_medicine_pipeline/unified_salts_kb_chunked.jsonl
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Tuple

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"
INPUT_JSONL = DATA_DIR / "unified_salts_kb_clean.jsonl"
OUTPUT_JSONL = DATA_DIR / "unified_salts_kb_chunked.jsonl"

MAX_SECTION_CHARS = 1400

SECTION_LABELS = {
    "uses_overview": "Uses & Indications",
    "dosage_food_timing": "Dosage, Food & Timing",
    "side_effects": "Side Effects",
    "precautions_pregnancy_organ": "Precautions, Pregnancy & Warnings",
    "mechanism_of_action": "Mechanism of Action",
    "drug_interactions": "Drug Interactions",
}

# Sentence-level section classifiers (offline preprocessing, not query-time)
DOSAGE_TIMING_RE = re.compile(
    r"\b(?:with or without food|before meals?|after food|after meals?|empty stomach|"
    r"time of (?:the )?day|same time each day|bedtime|morning|evening|swallow\b|"
    r"do not (?:chew|crush|break)|miss(?:ed)? (?:a )?dose|skipped dose|"
    r"taken (?:once|twice|thrice|regularly|daily)|duration|finish the full course)\b",
    re.IGNORECASE,
)

SIDE_EFFECT_SENT_RE = re.compile(
    r"\b(?:side effects?|most people do not experience|consult your doctor if|"
    r"serious allergic reaction|drowsiness|sleepiness|dizziness|nausea|vomiting|"
    r"diarrhea|diarrhoea|constipation|headache|dry mouth|rash|blurred vision)\b",
    re.IGNORECASE,
)

PRECAUTION_RE = re.compile(
    r"\b(?:pregnan(?:t|cy)|breastfeed(?:ing)?|nursing|kidney|liver|renal|hepatic|"
    r"heart (?:problem|disease|failure|attack)|glaucoma|epilepsy|alcohol|"
    r"driv(?:e|ing)|alert|stop(?:ped|ping)? taking|sudden(?:ly)?|withdrawal|"
    r"before (?:starting|taking)|tell your doctor if|inform your doctor if|"
    r"older adult|children|safety has not been established)\b",
    re.IGNORECASE,
)

MECHANISM_RE = re.compile(
    r"\b(?:works? by|mechanism|blocking|inhibiting|reduces? (?:the )?amount|"
    r"prevents? (?:your|the)|belongs to a (?:class|group) of|"
    r"uric acid|histamine|serotonin|norepinephrine|proton pump|reverse transcriptase|"
    r"integrase|enzyme|receptors?)\b",
    re.IGNORECASE,
)

INTERACTION_SENT_RE = re.compile(
    r"\b(?:interact(?:s|ion)? with|other medicines|other medications|affect,? or be affected by|"
    r"let your (?:doctor|healthcare team) know what else you are taking)\b",
    re.IGNORECASE,
)


def _split_sentences(text: str) -> List[str]:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if len(s.strip()) > 8]


def _subsplit_long_section(sentences: List[str], max_chars: int = MAX_SECTION_CHARS) -> List[str]:
    """Pack sentences into chunks <= max_chars with 1-sentence overlap."""
    if not sentences:
        return []
    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for sent in sentences:
        if len(sent) > max_chars:
            # Hard-split ultra-long run-on sentence on word boundary
            if cur:
                chunks.append(" ".join(cur))
                cur, cur_len = [], 0
            words = sent.split()
            buf: List[str] = []
            blen = 0
            for w in words:
                if blen + len(w) + 1 > max_chars and buf:
                    chunks.append(" ".join(buf))
                    buf = buf[-15:]  # slight overlap
                    blen = sum(len(x) + 1 for x in buf)
                buf.append(w)
                blen += len(w) + 1
            if buf:
                chunks.append(" ".join(buf))
            continue

        add_len = len(sent) + (1 if cur else 0)
        if cur and (cur_len + add_len > max_chars):
            chunks.append(" ".join(cur))
            # 1-sentence overlap if it fits comfortably
            overlap = [cur[-1]] if len(cur[-1]) < max_chars // 2 else []
            cur = overlap + [sent]
            cur_len = sum(len(x) + 1 for x in cur)
        else:
            cur.append(sent)
            cur_len += add_len

    if cur:
        chunks.append(" ".join(cur))
    return chunks


def classify_monograph_sections(record: Dict[str, Any]) -> Dict[str, List[str]]:
    """Route each sentence of medicine_desc + structured fields into section buckets."""
    buckets: Dict[str, List[str]] = {
        "uses_overview": [],
        "dosage_food_timing": [],
        "side_effects": [],
        "precautions_pregnancy_organ": [],
        "mechanism_of_action": [],
        "drug_interactions": [],
    }

    desc = str(record.get("medicine_desc") or "").strip()
    for sent in _split_sentences(desc):
        matched = False
        if PRECAUTION_RE.search(sent):
            buckets["precautions_pregnancy_organ"].append(sent)
            matched = True
        if DOSAGE_TIMING_RE.search(sent):
            buckets["dosage_food_timing"].append(sent)
            matched = True
        if MECHANISM_RE.search(sent):
            buckets["mechanism_of_action"].append(sent)
            matched = True
        if INTERACTION_SENT_RE.search(sent):
            buckets["drug_interactions"].append(sent)
            matched = True
        if SIDE_EFFECT_SENT_RE.search(sent):
            buckets["side_effects"].append(sent)
            matched = True
        if not matched:
            buckets["uses_overview"].append(sent)

    # Always ensure uses_overview has at least the opening description if all sentences matched elsewhere
    if not buckets["uses_overview"] and desc:
        first_sents = _split_sentences(desc)[:2]
        if first_sents:
            buckets["uses_overview"].extend(first_sents)

    # Incorporate structured side_effects & drug_interactions columns
    se_col = re.sub(r"\s+", " ", str(record.get("side_effects") or "").strip())
    if se_col and se_col.lower() not in ("none", "n/a", "limited data available"):
        se_sents = _split_sentences(se_col) or [se_col]
        # Prepend structured side effects so they lead the side_effects chunk
        buckets["side_effects"] = list(dict.fromkeys(se_sents + buckets["side_effects"]))

    di_col = re.sub(r"\s+", " ", str(record.get("drug_interactions") or "").strip())
    if di_col and di_col.lower() not in ("none", "n/a"):
        di_sents = _split_sentences(di_col) or [di_col]
        buckets["drug_interactions"] = list(dict.fromkeys(di_sents + buckets["drug_interactions"]))

    return buckets


def run_chunking() -> None:
    if not INPUT_JSONL.exists():
        raise FileNotFoundError(f"Input dataset not found: {INPUT_JSONL}")

    total_salts = 0
    total_chunks = 0
    section_counts: Counter[str] = Counter()
    max_embed_len = 0
    gt_2k = 0

    with (
        INPUT_JSONL.open("r", encoding="utf-8") as fin,
        OUTPUT_JSONL.open("w", encoding="utf-8") as fout,
    ):
        for line in fin:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            total_salts += 1

            salt_key = rec["canonical_salt_key"]
            salt_name = rec.get("canonical_salt_name") or salt_key
            t_class = rec.get("therapeutic_categories") or "N/A"
            buckets = classify_monograph_sections(rec)

            # Base metadata shared across all section chunks for backward compatibility
            base_meta = {
                "canonical_salt_key": salt_key,
                "canonical_salt_name": salt_name,
                "dosage_forms_available": rec.get("dosage_forms_available", ""),
                "therapeutic_categories": t_class,
                "side_effects": rec.get("side_effects", ""),
                "drug_interactions": rec.get("drug_interactions", ""),
                "habit_forming": rec.get("habit_forming", ""),
                "is_nlem_essential": bool(rec.get("is_nlem_essential", False)),
                "nlem_healthcare_levels": rec.get("nlem_healthcare_levels", ""),
                "available_at_primary_phc": bool(rec.get("available_at_primary_phc", False)),
                "is_pediatric_form": bool(rec.get("is_pediatric_form", False)),
                "nlem_deprecated_warning": bool(rec.get("nlem_deprecated_warning", False)),
                "schedule_class": rec.get("schedule_class", ""),
                "contains_paracetamol": bool(rec.get("contains_paracetamol", False)),
                "brand_count": rec.get("brand_count", 0),
            }

            for sec_type, sents in buckets.items():
                if not sents:
                    continue
                sub_chunks = _subsplit_long_section(sents, max_chars=MAX_SECTION_CHARS)
                sec_label = SECTION_LABELS[sec_type]
                for chunk_idx, chunk_text in enumerate(sub_chunks):
                    embed_text = (
                        f"Salt: {salt_name} | Therapeutic Class: {t_class} | "
                        f"Section: {sec_label} | {chunk_text}"
                    )
                    max_embed_len = max(max_embed_len, len(embed_text))
                    if len(embed_text) > 2000:
                        gt_2k += 1

                    out_item = {
                        **base_meta,
                        "section_type": sec_type,
                        "section_label": sec_label,
                        "chunk_index": chunk_idx,
                        "section_text": chunk_text,
                        "embed_text": embed_text,
                    }
                    fout.write(json.dumps(out_item, ensure_ascii=False) + "\n")
                    total_chunks += 1
                    section_counts[sec_type] += 1

    print(f"Chunked {total_salts:,} salts -> {total_chunks:,} section chunks ({OUTPUT_JSONL.name})")
    print(f"Max embed_text len: {max_embed_len} chars | Chunks >2000 chars: {gt_2k}")
    for sec, cnt in section_counts.most_common():
        print(f"  {sec:30s}: {cnt:,}")


if __name__ == "__main__":
    run_chunking()
