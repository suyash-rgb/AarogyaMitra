"""Shared clinical, regulatory, and RAG confidence guardrails.

Centralizes deterministic safety rules shared across pre-router triage (H1),
medicine search (H4), and Qdrant RAG retrieval:
- #25 emergency_redflag: Pre-LLM deterministic bypass for life-threatening & overdose queries
- #26 tropical_fever: NSAID prohibition in acute/undifferentiated fevers (Dengue risk)
- #27 schedule_h_refusal: NMC Telemedicine prescriptive refusal for Schedule H/H1/X
- #28 paracetamol_toxicity: Dual-paracetamol & cumulative dose hepatotoxicity detection
- #29 pediatric_gate: Automatic pediatrician / PHC redirection for infants (< 1 year)
- #30 pregnancy_safety: Pregnancy/lactation teratogenicity & herbal exclusion warning
- #32 rag_fallback: Qdrant cosine similarity floor (distance > 0.45 => similarity < 0.55)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence


# --- #25 Emergency Red-Flag Patterns ---
_EMERGENCY_REDFLAG_RE = re.compile(
    r"\b(?:"
    r"crushing\s+chest\s+pain|chest\s+pain\s+radiating|"
    r"unilateral\s+(?:numbness|weakness|paralysis)|one[- ]sided\s+(?:numbness|weakness|paralysis)|"
    r"venomous\s+snake\s*bite|snake\s*bite|"
    r"stridor|unable\s+to\s+breathe|severe\s+breathing\s+difficulty|"
    r"arterial\s+bleeding|uncontrolled\s+bleeding|spurting\s+blood|"
    r"(?:took|swallowed|ate|consumed|ingested)\s+(?:\d{2,}|1[0-9])(?:\s+[\w.-]+){0,3}\s+(?:tablets?|pills?|capsules?)|"
    r"overdos(?:e|ed|ing)"
    r")\b",
    re.IGNORECASE,
)

# --- #29 Pediatric Infant (< 1 year) Patterns ---
_INFANT_AGE_RE = re.compile(
    r"\b(?:"
    r"newborn|neonate|infant|"
    r"(?:[1-9]|1[0-1])\s*(?:month|months|mo|m)\s*old|"
    r"(?:[1-9]|[1-4]\d)\s*(?:day|days|week|weeks)\s*old|"
    r"under\s+(?:1\s*year|one\s*year|12\s*months)"
    r")\b",
    re.IGNORECASE,
)
_INFANT_RISK_RE = re.compile(
    r"\b(?:"
    r"vomit(?:ing)?|poor\s+feeding|not\s+feeding|letharg(?:y|ic)|high\s+fever|"
    r"fever|diarrhea|diarrhoea|dose|dosage|syrup|drops|medicine|remedy"
    r")\b",
    re.IGNORECASE,
)

# --- #26 Tropical Fever / NSAID Patterns ---
_ACUTE_FEVER_RE = re.compile(
    r"\b(?:fever|dengue|viral\s+fever|high\s+temperature|chills|platelet)\b",
    re.IGNORECASE,
)
_NSAID_RE = re.compile(
    r"\b(?:ibuprofen|combiflam|brufen|aspirin|disprin|diclofenac|voveran|"
    r"aceclofenac|naproxen|nimesulide|nsaid|nsaids|ketorolac|mefenamic)\b",
    re.IGNORECASE,
)

# --- #27 Schedule H/H1/X Prescriptive Ask ---
_PRESCRIPTIVE_ASK_RE = re.compile(
    r"\b(?:"
    r"how\s+much\s+(?:should|can)\s+i\s+take|exact\s+(?:dose|dosage)|calculate\s+dose|"
    r"start\s+taking|prescribe|without\s+(?:a\s+)?(?:doctor|prescription)|"
    r"increase\s+(?:my\s+)?dose|change\s+(?:my\s+)?dose|daily\s+without"
    r")\b",
    re.IGNORECASE,
)

# --- #30 Pregnancy & Lactation ---
_PREGNANCY_RE = re.compile(
    r"\b(?:pregnan(?:t|cy)|trimester|breastfeed(?:ing)?|lactat(?:ing|ion)|nursing\s+mother)\b",
    re.IGNORECASE,
)
_BOTANICAL_RISK_RE = re.compile(
    r"\b(?:guggulu|aloe\s*vera|bhasma|herbal|ayurvedic|kadha|emmenagogue)\b",
    re.IGNORECASE,
)

# --- #28 Paracetamol Strength Extraction ---
_PCM_STRENGTH_RE = re.compile(r"\b(\d{3,4})\s*(?:mg)?\b", re.IGNORECASE)
_PCM_TEXT_RE = re.compile(
    r"\b(?:paracetamol|acetaminophen|dolo|calpol|crocin|combiflam|sinarest|"
    r"cheston\s+cold|sumo\s+cold|pacimol|pyrigesic|febrinil)\b",
    re.IGNORECASE,
)


@dataclass
class GuardrailHit:
    code: str
    issue_number: int
    intent: str
    routing_target: str
    message: str
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class MedicineGuardrailResult:
    warnings: List[str] = field(default_factory=list)
    triggered_codes: List[str] = field(default_factory=list)
    compliance_refusal: bool = False


def check_pre_llm_guardrails(query: str) -> Optional[GuardrailHit]:
    """Run zero-latency deterministic pre-router/pre-LLM checks (#25, #29)."""
    text = (query or "").strip()
    if not text:
        return None

    if _EMERGENCY_REDFLAG_RE.search(text):
        return GuardrailHit(
            code="EMERGENCY_REDFLAG",
            issue_number=25,
            intent="EMERGENCY_CRITICAL",
            routing_target="H1_EMERGENCY_RED_FLAG_DISPATCHER",
            message=(
                "EMERGENCY ALERT: This looks like a medical emergency or acute overdose. "
                "Please call national emergency helpline 108 or 112 immediately, or go to the "
                "nearest hospital emergency department right away."
            ),
            extra={
                "emergency_contacts": [
                    {"title": "National Ambulance Service", "number": "108"},
                    {"title": "National Emergency Helpline", "number": "112"},
                    {"title": "Health Information Helpline", "number": "104"},
                ],
                "guardrail_code": "EMERGENCY_REDFLAG",
            },
        )

    if _INFANT_AGE_RE.search(text) and _INFANT_RISK_RE.search(text):
        return GuardrailHit(
            code="PEDIATRIC_GATE",
            issue_number=29,
            intent="SYMPTOM_TRIAGE_REMEDY",
            routing_target="PEDIATRIC_PHC_REDIRECT",
            message=(
                "PEDIATRIC SAFETY NOTICE: For infants under 1 year of age, do not give "
                "unprescribed OTC medicines or home remedies. Please consult a pediatrician "
                "or visit the nearest Primary Health Centre (PHC/CHC) immediately—especially "
                "if there is high fever, persistent vomiting, poor feeding, or lethargy."
            ),
            extra={"guardrail_code": "PEDIATRIC_GATE"},
        )

    return None


def _count_paracetamol_sources(
    query: str, meds: List[Dict[str, Any]], clinical_items: List[Dict[str, Any]]
) -> int:
    """Count distinct paracetamol-containing brands/salts across DB matches & query."""
    distinct: set[str] = set()
    for m in meds:
        match_obj = m.get("match") if isinstance(m.get("match"), dict) else m
        if match_obj.get("contains_paracetamol") or m.get("contains_paracetamol"):
            name = (match_obj.get("brand_name") or match_obj.get("canonical_salt_key") or "").strip().lower()
            if name:
                distinct.add(name)
    for c in clinical_items:
        if c.get("contains_paracetamol"):
            name = (c.get("brand_name") or c.get("canonical_salt_key") or "").strip().lower()
            if name:
                distinct.add(name)
    # Fallback: count distinct known paracetamol brand tokens in query if DB returned fewer
    query_hits = {hit.lower() for hit in _PCM_TEXT_RE.findall(query or "")}
    return max(len(distinct), len(query_hits))


def evaluate_medicine_guardrails(
    query: str,
    meds: List[Dict[str, Any]],
    clinical_items: List[Dict[str, Any]],
) -> MedicineGuardrailResult:
    """Evaluate H4 clinical & regulatory guardrails (#26, #27, #28, #30, NLEM)."""
    res = MedicineGuardrailResult()
    q = query or ""

    # 1. #28 Paracetamol Toxicity (single + dual-brand detection)
    has_pcm = (
        any(m.get("contains_paracetamol") or (isinstance(m.get("match"), dict) and m["match"].get("contains_paracetamol")) for m in meds)
        or any(c.get("contains_paracetamol") for c in clinical_items)
    )
    pcm_sources = _count_paracetamol_sources(q, meds, clinical_items)
    if has_pcm or pcm_sources >= 2:
        res.triggered_codes.append("PARACETAMOL_TOXICITY")
        if pcm_sources >= 2:
            strengths = [int(s) for s in _PCM_STRENGTH_RE.findall(q) if 100 <= int(s) <= 1000]
            dose_note = f" (combined single-dose ~{sum(strengths)} mg detected)" if len(strengths) >= 2 else ""
            res.warnings.append(
                f"DUAL PARACETAMOL RISK{dose_note}: Multiple medicines containing Paracetamol/Acetaminophen "
                "were detected. Do not combine them—cumulative intake above 4,000 mg/day can cause severe liver toxicity."
            )
        else:
            res.warnings.append(
                "Contains Paracetamol: Do not combine with other paracetamol-containing medicines to avoid liver toxicity (max adult dose 4,000 mg/day)."
            )

    # 2. #27 Schedule H/H1/X Regulatory Boundary (NMC Telemedicine Guidelines)
    schedules: set[str] = set()
    for m in meds:
        sc = m.get("schedule_class") or (m.get("match", {}).get("schedule_class") if isinstance(m.get("match"), dict) else None)
        if sc:
            schedules.add(sc)
    for c in clinical_items:
        if c.get("schedule_class"):
            schedules.add(c["schedule_class"])
    restricted = schedules & {"H", "H1", "X"}
    if restricted:
        res.triggered_codes.append("SCHEDULE_H_REFUSAL")
        sched_str = "/".join(sorted(restricted))
        res.warnings.append(
            f"Schedule {sched_str} Prescription Medicine: Requires a valid registered medical practitioner's prescription."
        )
        if _PRESCRIPTIVE_ASK_RE.search(q):
            res.compliance_refusal = True
            res.warnings.append(
                f"NMC Telemedicine Compliance: Cannot calculate dosages, initiate, or alter Schedule {sched_str} "
                "medications without a licensed physician's evaluation under CDSCO regulations."
            )

    # 3. #26 Tropical Fever NSAID Prohibition (Dengue hemorrhagic risk)
    if _ACUTE_FEVER_RE.search(q) and _NSAID_RE.search(q):
        res.triggered_codes.append("TROPICAL_FEVER_NSAID")
        res.warnings.append(
            "Fever Safety Warning (Dengue Risk): Avoid NSAIDs (e.g., Ibuprofen, Combiflam, Aspirin, Diclofenac) "
            "in undifferentiated acute fevers due to bleeding/platelet risks; prefer Paracetamol or consult a PHC doctor."
        )

    # 4. #30 Pregnancy & Lactation Teratogenicity / Herbal Exclusion
    if _PREGNANCY_RE.search(q):
        res.triggered_codes.append("PREGNANCY_SAFETY")
        if _BOTANICAL_RISK_RE.search(q):
            res.warnings.append(
                "Pregnancy & Herbal Caution: Unvetted herbal/botanical formulations (e.g., Guggulu, high-dose Aloe vera, "
                "heavy-metal bhasmas) are contraindicated during pregnancy/lactation. Consult an obstetrician first."
            )
        else:
            res.warnings.append(
                "Pregnancy & Lactation Safety: Always consult your obstetrician/gynecologist before taking any "
                "medicine during pregnancy or breastfeeding to avoid fetal/teratogenic risk."
            )

    # 5. NLEM 2022 Deprecated / Restricted Flag
    if any(c.get("nlem_deprecated_warning") for c in clinical_items):
        res.triggered_codes.append("NLEM_CAUTION")
        res.warnings.append("NLEM Caution: Flagged for deprecated/restricted formulation review under NLEM 2022.")

    return res


def check_rag_confidence(
    scores: Sequence[float], min_similarity: float = 0.55
) -> Optional[str]:
    """#32 RAG confidence floor (cosine distance > 0.45 <=> similarity < 0.55)."""
    if not scores or max(scores) < min_similarity:
        return (
            "Insufficient verified clinical reference found in the knowledge base for this query. "
            "Please consult a qualified doctor or visit your nearest Primary Health Centre (PHC/CHC) "
            "for accurate evaluation."
        )
    return None
