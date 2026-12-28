"""Async H4 GeoPharmaService (Option 2): Pure PostgreSQL pg_trgm + Multi-Drug Splitting +
bge-small Cosine Sub-Router + Qdrant (medicines_kb) + Guardrails.

Covers all 4 MEDICINE_GENERIC_SEARCH goals with 0 MB Python dictionary RAM:
  1. Branded -> Generic substitutes & Jan Aushadhi savings calculation
  2. Medicine usage, dosage/timing, interactions, precautions & safety guardrails
  3. Plain-text multi-medicine prescription splitting & explanations
  4. Nearby Jan Aushadhi Kendra & private generic pharmacy availability
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels
from sqlalchemy import and_, case, desc, func, literal, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.jan_aushadhi_kendra import JanAushadhiKendra
from app.db.models.medicine_master import MedicineMaster
from app.db.models.private_generic_pharmacy import PrivateGenericPharmacy
from app.services.federated_rag_service import federated_rag_service

logger = logging.getLogger(__name__)

PURE_GENERIC_CHAINS = {
    "DavaIndia",
    "Zeelab Pharmacy",
    "Genericart Medicine",
    "Medkart Pharmacy",
}

# Words that must not trigger standalone brand lookups
SINGLE_WORD_STOPWORDS = {
    "a", "about", "acidity", "act", "after", "alcohol", "all", "allergy", "allergies",
    "along", "alternative", "alternatives", "an", "and", "another", "any", "are", "as",
    "at", "aur", "aushadhi", "available", "be", "bedtime", "before", "best", "between",
    "bhai", "bhi", "breastfeed", "breastfeeding", "buy", "can", "care", "cheap", "cheaper",
    "cold", "coming", "cost", "could", "cough", "counter", "cure", "daily", "day", "days",
    "diarrhea", "difference", "disease", "dizzy", "do", "doctor", "does", "dose", "dosage",
    "drive", "driving", "drowsy", "drug", "drugs", "during", "effect", "effects", "empty",
    "equivalent", "evening", "explain", "extra", "father", "fever", "find", "food", "for",
    "from", "gave", "generic", "generics", "get", "give", "gold", "gout", "hai", "hain",
    "has", "have", "headache", "heart", "heartburn", "hello", "help", "hi", "how", "i",
    "if", "in", "info", "information", "interact", "interaction", "interactions", "is",
    "iska", "it", "jan", "kendra", "kendras", "ki", "kidney", "kya", "likha", "list",
    "liver", "max", "me", "meal", "meals", "med", "medical", "medicine", "medicines",
    "meds", "mild", "milega", "miss", "missed", "morning", "mother", "my", "name", "near",
    "nearby", "need", "night", "no", "not", "of", "on", "one", "option", "options", "or",
    "over", "pain", "parcha", "pharmacies", "pharmacy", "pill", "pills", "please", "plus",
    "pregnant", "pregnancy", "prescribe", "prescribed", "prescription", "pressure", "price",
    "problem", "problems", "relief", "remember", "rest", "safe", "safety", "sasta", "save",
    "savings", "search", "seasonal", "shop", "should", "show", "side", "skin", "sleepiness",
    "stomach", "stop", "stopped", "stopping", "store", "stores", "substitute", "substitutes",
    "suddenly", "sun", "swallowed", "take", "taken", "taking", "tell", "thank", "thanks",
    "that", "the", "these", "this", "throat", "time", "to", "together", "took", "treat",
    "treating", "use", "used", "uses", "vomiting", "want", "water", "what", "when",
    "where", "which", "while", "with", "without", "work", "works", "would", "wrote",
    "you", "your", "guidance", "instruction", "instructions", "precaution", "precautions",
    "warning", "warnings", "recommend", "recommended",
}

DOSAGE_TAIL_WORDS = {
    "tablet", "tablets", "tab", "capsule", "capsules", "cap", "syrup",
    "suspension", "injection", "drops", "drop", "cream", "ointment",
    "gel", "inhaler", "liquid", "sr", "cr", "er", "pr", "od",
}

DOSAGE_FORM_HINTS = {
    "syrup": "Syrup",
    "suspension": "Syrup",
    "liquid": "Syrup",
    "drops": "Drops",
    "drop": "Drops",
    "cream": "Cream/Ointment",
    "ointment": "Cream/Ointment",
    "gel": "Cream/Ointment",
    "inhaler": "Inhaler",
    "injection": "Injection",
    "tablet": "Tablet",
    "tablets": "Tablet",
    "capsule": "Capsule",
    "capsules": "Capsule",
}

US_TO_IN_SALT_MAP = {
    "acetaminophen": "paracetamol",
    "amoxicillin": "amoxycillin",
    "albuterol": "salbutamol",
    "frusemide": "furosemide",
    "lignocaine": "lidocaine",
}

# Short alphanumeric suffixes that attach to a brand stem (e.g., "Pan D", "Telma H")
COMBO_ALPHA_SUFFIXES = {"d", "h", "m", "f", "dt", "sr", "cr", "er", "xl", "dsr", "duo", "plus", "forte", "am"}

H4_SUB_INTENT_PROTOTYPES: Dict[str, List[str]] = {
    "GENERIC_SUBSTITUTE": [
        "cheaper generic substitute or Jan Aushadhi alternative and savings",
        "affordable generic equivalent brand price comparison",
        "Jan Aushadhi option for prescribed tablet",
    ],
    "FOOD_AND_TIMING": [
        "should this tablet be taken before or after food or on an empty stomach",
        "what time of the day morning or bedtime should this medicine be taken",
        "what should I do if I miss a dose missed dose instructions",
    ],
    "SIDE_EFFECTS": [
        "what are the common and serious side effects of this medicine",
        "can I drive after taking this medicine drowsiness sleepiness caution",
        "can I stop taking this medicine suddenly withdrawal symptoms",
    ],
    "DRUG_INTERACTIONS": [
        "can I take this tablet together with another medicine drug interaction",
        "does this medicine interact with other drugs or alcohol",
    ],
    "PRECAUTIONS_AND_WARNINGS": [
        "is this medicine safe to take during pregnancy or for pregnant women",
        "is this medicine safe while breastfeeding nursing mothers",
        "precautions for kidney disease or liver problems or buying without prescription",
    ],
    "USES_AND_MECHANISM": [
        "what is this medicine used for clinical uses and treatment",
        "how does this tablet work mechanism of action",
    ],
    "AVAILABILITY": [
        "where can I buy generic medicines near me nearby Jan Aushadhi stores",
    ],
}


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


class PgTrgmMedicineService:
    """Async Pure-PostgreSQL pg_trgm + bge-small Sub-Router + Qdrant H4 service."""

    def __init__(self, qdrant_path: Optional[str] = None):
        if qdrant_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            qdrant_path = str(base_dir / "data" / "qdrant_storage")
        self.qdrant_path = qdrant_path
        self._qdrant_client: Optional[QdrantClient] = None
        self._sub_intent_centroids: Optional[Dict[str, np.ndarray]] = None

    def _get_qdrant(self) -> Optional[QdrantClient]:
        if self._qdrant_client is None:
            try:
                self._qdrant_client = QdrantClient(path=self.qdrant_path)
            except Exception as exc:
                logger.warning(f"Could not open Qdrant at {self.qdrant_path}: {exc}")
                return None
        return self._qdrant_client

    def _get_embed_model(self):
        return federated_rag_service.embed_model

    def _ensure_sub_router_centroids(self) -> Dict[str, np.ndarray]:
        if self._sub_intent_centroids is None:
            model = self._get_embed_model()
            centroids: Dict[str, np.ndarray] = {}
            for label, phrases in H4_SUB_INTENT_PROTOTYPES.items():
                vecs = np.array(list(model.embed(phrases)), dtype=np.float32)
                mean_vec = vecs.mean(axis=0)
                norm = np.linalg.norm(mean_vec)
                centroids[label] = mean_vec / norm if norm > 0 else mean_vec
            self._sub_intent_centroids = centroids
        return self._sub_intent_centroids

    def classify_h4_sub_intent(self, query: str) -> Tuple[str, float]:
        """<15 ms bge-small cosine sub-router over normalized H4 goal centroids."""
        q = (query or "").strip()
        if not q:
            return "USES_AND_MECHANISM", 0.0
        centroids = self._ensure_sub_router_centroids()
        q_vec = np.array(list(self._get_embed_model().embed([q]))[0], dtype=np.float32)
        q_norm = np.linalg.norm(q_vec)
        if q_norm > 0:
            q_vec = q_vec / q_norm
        best_label = "USES_AND_MECHANISM"
        best_score = -1.0
        for label, c_vec in centroids.items():
            score = float(np.dot(q_vec, c_vec))
            if score > best_score:
                best_score = score
                best_label = label
        return best_label, round(best_score, 4)

    @staticmethod
    def _normalize_query_text(query: str) -> str:
        s = (query or "").lower()
        # Split merged brand+strength tokens like telma40 -> telma 40, dolo650 -> dolo 650
        s = re.sub(r"\b([a-z]{3,})(\d+(?:\.\d+)?)(mg|mcg|ml|gm|g|iu)?\b", r"\1 \2\3", s)
        # Apply US/INN salt normalization
        for us_term, in_term in US_TO_IN_SALT_MAP.items():
            s = re.sub(rf"\b{re.escape(us_term)}\b", in_term, s)
        return re.sub(r"\s+", " ", s).strip()

    @staticmethod
    def _extract_strength_numbers(text_val: str) -> List[str]:
        return re.findall(r"\d+(?:\.\d+)?", text_val or "")

    @staticmethod
    def _extract_base_alpha(text_val: str) -> str:
        cleaned = re.sub(r"\d+(?:\.\d+)?\s*(?:mg|mcg|ml|gm|g|iu|%)?", " ", (text_val or "").lower())
        toks = [t for t in re.findall(r"[a-z]+", cleaned) if t not in DOSAGE_TAIL_WORDS]
        return " ".join(toks).strip()

    @staticmethod
    def _detect_dosage_form_hint(clause_tokens: List[str]) -> Optional[str]:
        for tok in clause_tokens:
            if tok in DOSAGE_FORM_HINTS:
                return DOSAGE_FORM_HINTS[tok]
        return None

    async def _is_brand_prefix_in_db(self, session: AsyncSession, phrase: str) -> bool:
        """Fast Postgres prefix probe using idx_med_master_brand_trgm / btree without RAM dict."""
        p = phrase.strip().lower()
        if len(p) < 2:
            return False
        p_hyphen = p.replace(" ", "-")
        stmt = (
            select(MedicineMaster.id)
            .where(
                or_(
                    MedicineMaster.brand_name_norm.ilike(f"{p} %"),
                    MedicineMaster.brand_name_norm == p,
                    MedicineMaster.brand_name_norm.ilike(f"{p_hyphen} %"),
                    MedicineMaster.brand_name_norm == p_hyphen,
                )
            )
            .limit(1)
        )
        return (await session.execute(stmt)).first() is not None

    async def split_medicine_clauses(
        self, session: AsyncSession, query: str, max_clauses: int = 6
    ) -> List[Tuple[str, Optional[str]]]:
        """3-Stage Multi-Drug Clause Splitter (pure Postgres, 0 MB Python dict):
        1. Lexical repair (merged strength splitting, US salt aliases) + form-hint extraction
        2. Delimiter splitting + stopword/scaffold stripping
        3. Unsegmented numeric-strength boundary split + Postgres verification for numberless chunks
        """
        norm_q = self._normalize_query_text(query)
        raw_segments = re.split(r"[,;&+\n]+|\b(?:and|along with|with|plus|vs|versus|or)\b", norm_q)

        raw_chunks: List[Tuple[List[str], Optional[str]]] = []
        for seg in raw_segments:
            tokens = re.findall(r"[a-z0-9]+(?:[./-][a-z0-9]+)?", seg)
            form_hint = self._detect_dosage_form_hint(tokens)
            kept: List[str] = []
            for idx, tok in enumerate(tokens):
                # Strip trailing dosage form word after extracting form_hint
                if tok in DOSAGE_TAIL_WORDS:
                    continue
                # Keep numeric/unit strength or short combo suffix if anchored to a preceding brand token
                is_strength = bool(re.match(r"^\d+(?:\.\d+)?(?:mg|mcg|ml|gm|g|iu)?$", tok))
                if is_strength:
                    if kept:
                        kept.append(tok)
                    continue
                if tok in COMBO_ALPHA_SUFFIXES and kept and not kept[-1].isdigit():
                    kept.append(tok)
                    continue
                # Strip non-brand English words (unless followed by an explicit strength like "care 40")
                next_is_strength = (
                    idx + 1 < len(tokens)
                    and bool(re.match(r"^\d+(?:\.\d+)?(?:mg|mcg|ml|gm|g|iu)?$", tokens[idx + 1]))
                )
                if tok in SINGLE_WORD_STOPWORDS and not next_is_strength:
                    continue
                if len(tok) < 3 and not next_is_strength:
                    # Preserve 2-letter alphanumeric brand prefixes when followed by a strength (e.g., "aa 5")
                    continue
                kept.append(tok)

            if kept:
                raw_chunks.append((kept, form_hint))

        # Stage 3: Split unsegmented chunks on numeric/combo boundaries & unjoined multi-word entities
        clauses: List[Tuple[str, Optional[str]]] = []
        for tokens, form_hint in raw_chunks:
            # First split on numeric strength anchors (e.g. ["ecosprin", "75", "rosuvas", "10"])
            sub_groups: List[List[str]] = []
            cur: List[str] = []
            for tok in tokens:
                cur.append(tok)
                has_digit = bool(re.search(r"\d", tok))
                if has_digit and len(cur) >= 2:
                    sub_groups.append(cur)
                    cur = []
                elif tok in COMBO_ALPHA_SUFFIXES and len(cur) >= 2:
                    # e.g., ["pan", "d"] before ["azithral"]
                    sub_groups.append(cur)
                    cur = []
            if cur:
                sub_groups.append(cur)

            # For any remaining group with 2+ alpha words and no digits, probe 2-word vs split via Postgres
            for grp in sub_groups:
                if len(grp) <= 1 or any(re.search(r"\d", t) for t in grp):
                    phrase = " ".join(grp)
                    if not any(c[0] == phrase for c in clauses):
                        clauses.append((phrase, form_hint))
                    continue

                i = 0
                while i < len(grp):
                    if i + 1 < len(grp) and await self._is_brand_prefix_in_db(session, f"{grp[i]} {grp[i+1]}"):
                        phrase = f"{grp[i]} {grp[i+1]}"
                        if not any(c[0] == phrase for c in clauses):
                            clauses.append((phrase, form_hint))
                        i += 2
                    else:
                        phrase = grp[i]
                        if not any(c[0] == phrase for c in clauses):
                            clauses.append((phrase, form_hint))
                        i += 1

        return clauses[:max_clauses]

    async def probe_bare_medicine_name(self, session: AsyncSession, query: str) -> bool:
        """Fast Postgres probe for short 1-3 word queries misrouted as OUT_OF_SCOPE_GENERAL."""
        clauses = await self.split_medicine_clauses(session, query, max_clauses=2)
        for cand, form_hint in clauses:
            hits = await self.search_brand_substitutes(session, cand, limit=1, dosage_form_hint=form_hint)
            if hits:
                return True
        return False

    @staticmethod
    def _serialize_medicine_row(row: MedicineMaster, similarity_score: Optional[float] = None) -> Dict[str, Any]:
        raw_comp = row.raw_composition or ""
        raw_comp = re.sub(r"^&\s*[A-Za-z\s]+?\bLtd\b", "", raw_comp).strip()
        raw_comp = re.sub(r"ADD$", "", raw_comp).strip()
        return {
            "brand_name": row.brand_name,
            "manufacturer": row.manufacturer,
            "pack_size_label": row.pack_size_label,
            "dosage_form": row.dosage_form,
            "therapeutic_class": row.therapeutic_class,
            "brand_mrp": float(row.brand_mrp) if row.brand_mrp is not None else None,
            "brand_unit_price": float(row.brand_unit_price) if row.brand_unit_price is not None else None,
            "is_discontinued": row.is_discontinued,
            "canonical_salt_key": row.canonical_salt_key,
            "raw_composition": raw_comp or row.raw_composition,
            "contains_paracetamol": row.contains_paracetamol,
            "schedule_class": row.schedule_class,
            "habit_forming": row.habit_forming,
            "is_nlem_essential": row.is_nlem_essential,
            "available_at_primary_phc": row.available_at_primary_phc,
            "jan_aushadhi_code": row.jan_aushadhi_code,
            "jan_aushadhi_name": row.jan_aushadhi_name,
            "jan_aushadhi_unit_size": row.jan_aushadhi_unit_size,
            "jan_aushadhi_mrp": float(row.jan_aushadhi_mrp) if row.jan_aushadhi_mrp is not None else None,
            "ja_unit_price": float(row.ja_unit_price) if row.ja_unit_price is not None else None,
            "pmbi_under_process": row.pmbi_under_process,
            "match_confidence": row.match_confidence,
            "savings_pct": float(row.savings_pct) if row.savings_pct is not None else None,
            "price_anomaly_flag": row.price_anomaly_flag,
            "match_score": round(float(similarity_score), 3) if similarity_score is not None else None,
        }

    def _validate_candidate_match(
        self, query_norm: str, row: MedicineMaster, sim_score: float, dosage_form_hint: Optional[str]
    ) -> bool:
        """OOV & near-miss rejection guardrail (prevents 'GlycoFake 999' / 'Zintaxim 500' hallucinations)."""
        brand_low = row.brand_name_norm or ""
        salt_low = row.canonical_salt_key or ""
        q_nums = self._extract_strength_numbers(query_norm)
        q_base = self._extract_base_alpha(query_norm)
        m_base = self._extract_base_alpha(brand_low)

        # If user queried a salt (e.g., "paracetamol 500", "atorvastatin"), allow salt-key match directly
        is_salt_match = bool(q_base) and q_base.replace(" ", "_") in salt_low

        if q_nums:
            m_nums = set(self._extract_strength_numbers(brand_low) + self._extract_strength_numbers(salt_low))
            if not any(n in m_nums for n in q_nums):
                return False

        if is_salt_match:
            return True

        # Exact or clean prefix match passes
        q_hyphen = query_norm.replace(" ", "-")
        if (
            brand_low.startswith(f"{query_norm} ")
            or brand_low == query_norm
            or brand_low.startswith(f"{q_hyphen} ")
            or brand_low == q_hyphen
            or (q_base and m_base.startswith(q_base))
        ):
            return True

        # For fuzzy typo recovery (e.g., Ecosprn -> Ecosprin, Augmentn -> Augmentin):
        # Require same initial letter + high base-name similarity + compatible dosage form if specified
        if not q_base or not m_base or q_base[0] != m_base[0]:
            return False
        if dosage_form_hint and row.dosage_form and row.dosage_form.lower() != dosage_form_hint.lower():
            return False
        seq_ratio = SequenceMatcher(None, q_base, m_base.split()[0]).ratio()
        return seq_ratio >= 0.72 and float(sim_score or 0.0) >= 0.40

    async def search_brand_substitutes(
        self,
        session: AsyncSession,
        query_name: str,
        limit: int = 3,
        dosage_form_hint: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Goal 1: GIN-indexed pg_trgm brand + salt lookup with strength, form & OOV guardrails."""
        q_norm = re.sub(r"\s+", " ", self._normalize_query_text(query_name))
        if len(q_norm) < 2:
            return []

        q_hyphen = q_norm.replace(" ", "-")
        q_base = self._extract_base_alpha(q_norm)
        q_nums = self._extract_strength_numbers(q_norm)
        # Strip 'mg'/'mcg' suffix for broader prefix matching (e.g., 'calpol 120mg' matches 'calpol 120 tablet' or 'calpol 120mg suspension')
        q_num_prefix = re.sub(r"(\d+(?:\.\d+)?)(?:mg|mcg|ml|gm|g|iu)\b", r"\1", q_norm)

        sim_expr = func.similarity(MedicineMaster.brand_name_norm, q_norm)
        word_sim_expr = func.word_similarity(q_norm, MedicineMaster.brand_name_norm)

        exact_prefix_rank = case(
            (MedicineMaster.brand_name_norm == q_norm, 5),
            (MedicineMaster.brand_name_norm.ilike(f"{q_norm} %"), 4),
            (MedicineMaster.brand_name_norm.ilike(f"{q_hyphen} %"), 4),
            (MedicineMaster.brand_name_norm.ilike(f"{q_num_prefix}%"), 3),
            (MedicineMaster.brand_name_norm.ilike(f"{q_base}%"), 2 if q_base else 0),
            else_=0,
        )

        is_single_query = ("+" not in q_norm) and ("/" not in q_norm)
        single_salt_rank = case(
            (MedicineMaster.canonical_salt_key.notlike("%+%"), 1 if is_single_query else 0),
            else_=0,
        )
        form_rank = case(
            (MedicineMaster.dosage_form == dosage_form_hint, 1 if dosage_form_hint else 0),
            else_=0,
        )

        # Anchor-first indexed lookup (avoids full-table scans when prefix/salt matches)
        salt_prefix = (q_base or q_norm).replace(" ", "_")
        anchor_conds = [
            MedicineMaster.brand_name_norm.ilike(f"{q_num_prefix}%"),
            MedicineMaster.brand_name_norm.ilike(f"{q_hyphen}%"),
            MedicineMaster.canonical_salt_key.ilike(f"{salt_prefix}%"),
        ]
        if q_base and len(q_base) >= 3:
            anchor_conds.append(MedicineMaster.brand_name_norm.ilike(f"{q_base}%"))

        stmt_fast = (
            select(MedicineMaster, func.greatest(sim_expr, word_sim_expr).label("sim_score"))
            .where(or_(*anchor_conds))
            .order_by(
                MedicineMaster.is_discontinued.asc(),
                desc(exact_prefix_rank),
                desc(form_rank),
                desc(single_salt_rank),
                desc(sim_expr),
                desc(MedicineMaster.jan_aushadhi_code.isnot(None)),
                MedicineMaster.price_anomaly_flag.asc(),
                desc(MedicineMaster.savings_pct),
            )
            .limit(limit * 10)
        )
        rows = (await session.execute(stmt_fast)).all()

        # Fuzzy GIN-indexed fallback via pg_trgm '%' / '<%' only if anchor lookup returned no valid hits
        valid_rows: List[Tuple[MedicineMaster, float]] = [
            (m, float(sim or 0.0))
            for m, sim in rows
            if self._validate_candidate_match(q_norm, m, float(sim or 0.0), dosage_form_hint)
        ]

        if not valid_rows and len(q_norm) >= 4:
            try:
                await session.execute(text("SET LOCAL pg_trgm.similarity_threshold = 0.35"))
                await session.execute(text("SET LOCAL pg_trgm.word_similarity_threshold = 0.55"))
            except Exception:
                pass
            trgm_stmt = (
                select(MedicineMaster, func.greatest(sim_expr, word_sim_expr).label("sim_score"))
                .where(
                    or_(
                        MedicineMaster.brand_name_norm.op("%")(q_norm),
                        literal(q_norm).op("<%")(MedicineMaster.brand_name_norm),
                    )
                )
                .order_by(
                    MedicineMaster.is_discontinued.asc(),
                    desc(form_rank),
                    desc(single_salt_rank),
                    desc(sim_expr),
                    desc(MedicineMaster.jan_aushadhi_code.isnot(None)),
                )
                .limit(limit * 10)
            )
            fuzzy_rows = (await session.execute(trgm_stmt)).all()
            valid_rows = [
                (m, float(sim or 0.0))
                for m, sim in fuzzy_rows
                if self._validate_candidate_match(q_norm, m, float(sim or 0.0), dosage_form_hint)
            ]

        out: List[Dict[str, Any]] = []
        seen_salt_form: set[Tuple[str, Optional[str]]] = set()
        for m, sim in valid_rows:
            sf_key = (m.canonical_salt_key, m.dosage_form)
            if sf_key in seen_salt_form:
                continue
            seen_salt_form.add(sf_key)
            out.append(self._serialize_medicine_row(m, sim))
            if len(out) >= limit:
                break
        return out

    async def find_cheaper_siblings(
        self,
        session: AsyncSession,
        canonical_salt_key: str,
        exclude_brand: Optional[str] = None,
        limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """Return active, lowest unit-price alternative brands sharing the same canonical_salt_key."""
        conds = [
            MedicineMaster.canonical_salt_key == canonical_salt_key,
            MedicineMaster.is_discontinued.is_(False),
            MedicineMaster.brand_unit_price.isnot(None),
        ]
        if exclude_brand:
            conds.append(MedicineMaster.brand_name != exclude_brand)

        stmt = (
            select(MedicineMaster)
            .where(and_(*conds))
            .order_by(MedicineMaster.brand_unit_price.asc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [
            {
                "brand_name": r.brand_name,
                "manufacturer": r.manufacturer,
                "pack_size_label": r.pack_size_label,
                "brand_mrp": float(r.brand_mrp) if r.brand_mrp is not None else None,
                "brand_unit_price": float(r.brand_unit_price) if r.brand_unit_price is not None else None,
            }
            for r in rows
        ]

    def get_salt_clinical_info(
        self,
        canonical_salt_key: Optional[str] = None,
        semantic_query: Optional[str] = None,
        limit: int = 3,
        min_score: float = 0.50,
    ) -> List[Dict[str, Any]]:
        """Goal 2: Fetch salt usage, side effects & drug interactions from Qdrant medicines_kb."""
        client = self._get_qdrant()
        if client is None or not client.collection_exists("medicines_kb"):
            return []

        results: List[Dict[str, Any]] = []
        try:
            if canonical_salt_key:
                points, _ = client.scroll(
                    collection_name="medicines_kb",
                    scroll_filter=qmodels.Filter(
                        must=[
                            qmodels.FieldCondition(
                                key="metadata.canonical_salt_key",
                                match=qmodels.MatchValue(value=canonical_salt_key),
                            )
                        ]
                    ),
                    limit=1,
                    with_payload=True,
                )
                for pt in points:
                    results.append((pt.payload or {}).get("metadata", {}))
            elif semantic_query:
                emb = list(self._get_embed_model().embed([semantic_query]))[0].tolist()
                resp = client.query_points(
                    collection_name="medicines_kb",
                    query=emb,
                    limit=limit * 2,
                    with_payload=True,
                )
                ranked = []
                for pt in resp.points:
                    if float(pt.score) < min_score:
                        continue
                    meta = (pt.payload or {}).get("metadata", {})
                    meta["score"] = round(float(pt.score), 3)
                    is_nlem = 1 if meta.get("is_nlem_essential") else 0
                    is_single = 1 if "+" not in str(meta.get("canonical_salt_key", "")) else 0
                    ranked.append((is_nlem, is_single, float(pt.score), meta))
                ranked.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
                results = [x[3] for x in ranked[:limit]]
        except Exception as exc:
            logger.warning(f"Qdrant medicines_kb lookup failed: {exc}")
        return results

    @staticmethod
    def build_safety_warnings(
        meds: List[Dict[str, Any]],
        clinical_items: List[Dict[str, Any]],
        query: str = "",
    ) -> List[str]:
        warnings: List[str] = []
        has_pcm = any(m.get("contains_paracetamol") for m in meds) or any(
            c.get("contains_paracetamol") for c in clinical_items
        )
        schedules = {m.get("schedule_class") for m in meds if m.get("schedule_class")} | {
            c.get("schedule_class") for c in clinical_items if c.get("schedule_class")
        }
        deprecated = any(c.get("nlem_deprecated_warning") for c in clinical_items)

        # Overdose red-flag check even when Laya routes an excess-pill query to H4
        is_overdose = bool(
            re.search(
                r"\b(?:overdose|too\s+many\s+(?:tablets?|pills?|capsules?)|(?:took|swallowed|consumed|ate)\s+\d{2,})\b",
                query or "",
                flags=re.IGNORECASE,
            )
        )
        if is_overdose:
            warnings.append(
                "OVERDOSE ALERT: Excess dose reported—high risk of acute toxicity. Call emergency services (108 / 112) or visit the nearest hospital immediately."
            )

        if has_pcm:
            warnings.append(
                "Contains Paracetamol: Do not combine with other paracetamol-containing medicines to avoid liver toxicity (max adult dose 4,000 mg/day)."
            )
        if schedules & {"H", "H1", "X"}:
            sched_str = "/".join(sorted(schedules & {"H", "H1", "X"}))
            warnings.append(
                f"Schedule {sched_str} Prescription Medicine: Requires a valid registered medical practitioner's prescription."
            )
        if deprecated:
            warnings.append("NLEM Caution: Flagged for deprecated/restricted formulation review under NLEM 2022.")
        return warnings

    async def find_nearby_stores(
        self,
        session: AsyncSession,
        state: Optional[str] = None,
        district: Optional[str] = None,
        pincode: Optional[str] = None,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
        radius_meters: int = 10000,
        limit_per_sector: int = 5,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Goal 4: Retrieve nearby Jan Aushadhi Kendras (public) and private generic pharmacies."""
        kendras_out: List[Dict[str, Any]] = []
        private_out: List[Dict[str, Any]] = []

        if lat is not None and lon is not None:
            delta_lat = radius_meters / 111000.0
            cos_lat = math.cos(math.radians(lat))
            delta_lon = radius_meters / (111000.0 * cos_lat) if abs(cos_lat) > 1e-6 else delta_lat
            k_stmt = select(JanAushadhiKendra).where(
                and_(
                    JanAushadhiKendra.latitude.isnot(None),
                    JanAushadhiKendra.longitude.isnot(None),
                    JanAushadhiKendra.latitude.between(lat - delta_lat, lat + delta_lat),
                    JanAushadhiKendra.longitude.between(lon - delta_lon, lon + delta_lon),
                )
            )
            k_rows = (await session.execute(k_stmt)).scalars().all()
            k_matches = []
            for r in k_rows:
                d_m = _haversine_meters(lat, lon, r.latitude, r.longitude)
                if d_m <= radius_meters:
                    k_matches.append((d_m, r))
            k_matches.sort(key=lambda x: x[0])
            for d_m, r in k_matches[:limit_per_sector]:
                kendras_out.append({
                    "sector": "public",
                    "kendra_id": r.kendra_id,
                    "store_name": r.kendra_name,
                    "address": r.address,
                    "district": r.district,
                    "state": r.state,
                    "pincode": r.pincode,
                    "phone": r.phone,
                    "distance_km": round(d_m / 1000.0, 2),
                })
        elif pincode or state or district:
            k_conds = []
            if pincode:
                k_conds.append(JanAushadhiKendra.pincode == pincode.strip())
            elif state and district:
                k_conds.append(JanAushadhiKendra.state.ilike(f"%{state.strip()}%"))
                k_conds.append(JanAushadhiKendra.district.ilike(f"%{district.strip()}%"))
            elif state:
                k_conds.append(JanAushadhiKendra.state.ilike(f"%{state.strip()}%"))
            elif district:
                k_conds.append(JanAushadhiKendra.district.ilike(f"%{district.strip()}%"))
            k_stmt = select(JanAushadhiKendra).where(and_(*k_conds)).limit(limit_per_sector)
            for r in (await session.execute(k_stmt)).scalars().all():
                kendras_out.append({
                    "sector": "public",
                    "kendra_id": r.kendra_id,
                    "store_name": r.kendra_name,
                    "address": r.address,
                    "district": r.district,
                    "state": r.state,
                    "pincode": r.pincode,
                    "phone": r.phone,
                })

        generic_priority = case(
            (PrivateGenericPharmacy.brand_name.in_(PURE_GENERIC_CHAINS), 1),
            else_=0,
        )
        if lat is not None and lon is not None:
            delta_lat = radius_meters / 111000.0
            cos_lat = math.cos(math.radians(lat))
            delta_lon = radius_meters / (111000.0 * cos_lat) if abs(cos_lat) > 1e-6 else delta_lat
            p_stmt = select(PrivateGenericPharmacy).where(
                and_(
                    PrivateGenericPharmacy.latitude.isnot(None),
                    PrivateGenericPharmacy.longitude.isnot(None),
                    PrivateGenericPharmacy.latitude.between(lat - delta_lat, lat + delta_lat),
                    PrivateGenericPharmacy.longitude.between(lon - delta_lon, lon + delta_lon),
                )
            )
            p_rows = (await session.execute(p_stmt)).scalars().all()
            p_matches = []
            for r in p_rows:
                d_m = _haversine_meters(lat, lon, r.latitude, r.longitude)
                if d_m <= radius_meters:
                    is_pure = 0 if r.brand_name in PURE_GENERIC_CHAINS else 1
                    p_matches.append((is_pure, d_m, r))
            p_matches.sort(key=lambda x: (x[0], x[1]))
            for _, d_m, r in p_matches[:limit_per_sector]:
                private_out.append({
                    "sector": "private",
                    "brand_name": r.brand_name,
                    "is_pure_generic_chain": r.brand_name in PURE_GENERIC_CHAINS,
                    "store_name": r.store_name,
                    "full_address": r.full_address,
                    "city": r.city,
                    "state": r.state,
                    "pincode": r.pincode,
                    "phone_no": r.phone_no,
                    "operating_hours": r.operating_hours,
                    "distance_km": round(d_m / 1000.0, 2),
                })
        elif pincode or state or district:
            p_conds = []
            if pincode:
                p_conds.append(PrivateGenericPharmacy.pincode == pincode.strip())
            elif state and district:
                p_conds.append(PrivateGenericPharmacy.state.ilike(f"%{state.strip()}%"))
                p_conds.append(PrivateGenericPharmacy.city.ilike(f"%{district.strip()}%"))
            elif state:
                p_conds.append(PrivateGenericPharmacy.state.ilike(f"%{state.strip()}%"))
            elif district:
                p_conds.append(PrivateGenericPharmacy.city.ilike(f"%{district.strip()}%"))
            p_stmt = (
                select(PrivateGenericPharmacy)
                .where(and_(*p_conds))
                .order_by(desc(generic_priority))
                .limit(limit_per_sector)
            )
            for r in (await session.execute(p_stmt)).scalars().all():
                private_out.append({
                    "sector": "private",
                    "brand_name": r.brand_name,
                    "is_pure_generic_chain": r.brand_name in PURE_GENERIC_CHAINS,
                    "store_name": r.store_name,
                    "full_address": r.full_address,
                    "city": r.city,
                    "state": r.state,
                    "pincode": r.pincode,
                    "phone_no": r.phone_no,
                    "operating_hours": r.operating_hours,
                })

        return {"kendras": kendras_out, "private_pharmacies": private_out}

    @staticmethod
    def _scrub_sibling_brands(text_val: str, target_brand: Optional[str]) -> str:
        """Replace scraped source-brand references in shared salt monographs with target_brand."""
        s = re.sub(r"\s+", " ", (text_val or "").strip())
        if not s or not target_brand:
            return s
        target_first = re.split(r"[\s\-]+", target_brand.strip())[0].lower()
        # Match e.g. 'Restyl 0.5mg Tablet SR', 'Zyloric 300 Tablet', 'Ranisun Tablet', 'Zyrik'
        form_pattern = (
            r"\b([A-Z][A-Za-z0-9\-]*(?:\s+[A-Z0-9][A-Za-z0-9.\-]*){0,2}"
            r"\s+(?:Tablet|Capsule|Syrup|Suspension|Injection|Drops|Cream|Ointment|Gel)"
            r"(?:\s+(?:SR|CR|ER|PR|OD|DR|DSR|MR|XL))?)\b"
        )

        def _repl_full(m: re.Match) -> str:
            found = m.group(1)
            found_first = re.split(r"[\s\-]+", found.strip())[0].lower()
            if found_first != target_first:
                return target_brand
            return found

        s = re.sub(form_pattern, _repl_full, s)
        return s

    @staticmethod
    def _extract_targeted_section(
        clinical_info: Dict[str, Any],
        sub_intent: str,
        query: str,
        target_brand: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Extract query-relevant sentences from flattened Qdrant monograph instead of truncating at 240 chars."""
        desc = PgTrgmMedicineService._scrub_sibling_brands(str(clinical_info.get("medicine_desc") or ""), target_brand)
        se = PgTrgmMedicineService._scrub_sibling_brands(str(clinical_info.get("side_effects") or ""), target_brand)
        di = PgTrgmMedicineService._scrub_sibling_brands(str(clinical_info.get("drug_interactions") or ""), target_brand)
        q_low = (query or "").lower()

        # Split sentences cleanly (preserving sentence boundary)
        sentences = [sent.strip() for sent in re.split(r"(?<=[.!?])\s+", desc) if sent.strip()]

        cue_patterns: List[Tuple[str, str]] = [
            (r"miss(?:ed)?", r"\b(miss(?:ed)?|skip(?:ped)?|remember)\b"),
            (r"stop(?:ping)?|sudden|withdraw", r"\b(stop(?:ped)?|sudden(?:ly)?|withdrawal)\b"),
            (r"driv(?:e|ing)|drows|sleep", r"\b(driv(?:e|ing)|drows(?:y|iness)|sleep(?:y|iness)|alert)\b"),
            (r"pregnan", r"\b(pregnan(?:t|cy)|fetus|unborn)\b"),
            (r"breastfeed|lactat|nursing", r"\b(breastfeed(?:ing)?|nursing|milk)\b"),
            (r"kidney|liver|renal|hepatic", r"\b(kidney|liver|renal|hepatic)\b"),
            (r"food|meal|empty\s+stomach|before|after|time\s+of\s+the\s+day|bedtime|morning|evening|night",
             r"\b(food|meal|meals|empty stomach|before|after|bedtime|morning|evening|daily)\b"),
            (r"how\s+does|mechanism|work|help", r"\b(work(?:s)? by|blocking|inhibiting|helps?\s+to|happens?\s+when|acid|crystal|enzyme|level|levels)\b"),
        ]

        matched_sents: List[str] = []
        for q_pat, s_pat in cue_patterns:
            if re.search(q_pat, q_low):
                matched_sents.extend(
                    sent for sent in sentences if re.search(s_pat, sent, flags=re.IGNORECASE)
                )

        if not matched_sents and sub_intent == "FOOD_AND_TIMING":
            matched_sents = [
                sent for sent in sentences
                if re.search(r"\b(food|meal|empty stomach|bedtime|missed|taken with)\b", sent, flags=re.IGNORECASE)
            ]
        elif not matched_sents and sub_intent == "PRECAUTIONS_AND_WARNINGS":
            matched_sents = [
                sent for sent in sentences
                if re.search(r"\b(pregnan|breastfeed|kidney|liver|alcohol|doctor)\b", sent, flags=re.IGNORECASE)
            ]

        if matched_sents:
            # Deduplicate while preserving order
            uniq = list(dict.fromkeys(matched_sents))
            use_txt = " ".join(uniq[:4])
        else:
            # Default concise lead summary
            s = desc
            s = re.sub(
                r"^.*?\b(?:is\s+(?:a\s+)?(?:prescription\s+|combination\s+)?(?:medicine|medication|tablet|capsule|syrup|injection)\s+(?:primarily\s+|mainly\s+)?used\s+(?:to|for|in)\b)",
                "Used to",
                s,
                count=1,
                flags=re.IGNORECASE,
            )
            s = re.sub(r"^Used to\s+to\b", "Used to", s, flags=re.IGNORECASE)
            s = re.sub(r"^Used to\s+for\b", "Used for", s, flags=re.IGNORECASE)
            if len(s) > 260:
                cut = s[:260]
                dot = cut.rfind(".")
                s = cut[: dot + 1] if dot > 60 else cut.rsplit(" ", 1)[0] + "..."
            use_txt = s

        if di and (sub_intent == "DRUG_INTERACTIONS" or "interact" in q_low or " with " in q_low):
            use_txt = f"{use_txt} Interactions: {di}".strip()

        return use_txt[:480], se[:220]

    @staticmethod
    def _clean_clinical_use(desc: str, max_chars: int = 240) -> str:
        """Strip unrelated brand prefixes from salt descriptions and trim at sentence boundary."""
        s = re.sub(r"\s+", " ", (desc or "").strip())
        s = re.sub(
            r"^.*?\b(?:is\s+(?:a\s+)?(?:prescription\s+|combination\s+)?(?:medicine|medication|tablet|capsule|syrup|injection)\s+(?:primarily\s+|mainly\s+)?used\s+(?:to|for|in)\b)",
            "Used to",
            s,
            count=1,
            flags=re.IGNORECASE,
        )
        s = re.sub(r"^Used to\s+to\b", "Used to", s, flags=re.IGNORECASE)
        s = re.sub(r"^Used to\s+for\b", "Used for", s, flags=re.IGNORECASE)
        if len(s) > max_chars:
            cut = s[:max_chars]
            dot = cut.rfind(".")
            s = cut[: dot + 1] if dot > 60 else cut.rsplit(" ", 1)[0] + "..."
        return s

    @staticmethod
    def _build_llm_context(
        matched_items: List[Dict[str, Any]],
        clinical_items: List[Dict[str, Any]],
        safety_warnings: List[str],
        stores: Dict[str, List[Dict[str, Any]]],
    ) -> str:
        blocks: List[str] = []
        for item in matched_items[:3]:
            m = item["match"]
            lines = [f"- Brand: {m['brand_name']} | Salt: {m['raw_composition']} | Pack: {m['pack_size_label']} | Brand MRP: Rs.{m['brand_mrp']}"]
            if m.get("jan_aushadhi_name"):
                if m.get("pmbi_under_process"):
                    lines.append(f"  Jan Aushadhi: {m['jan_aushadhi_name']} (Price Under Process)")
                elif m.get("savings_pct") is not None and m["savings_pct"] > 0:
                    lines.append(f"  Jan Aushadhi: {m['jan_aushadhi_name']} | MRP: Rs.{m['jan_aushadhi_mrp']} | Save {m['savings_pct']}%")
                elif m.get("savings_pct") is not None and m["savings_pct"] <= 0:
                    lines.append(f"  Jan Aushadhi: {m['jan_aushadhi_name']} (Rs.{m['jan_aushadhi_mrp']}) — current brand is already cheaper")
                else:
                    lines.append(f"  Jan Aushadhi: {m['jan_aushadhi_name']} | MRP: Rs.{m['jan_aushadhi_mrp']}")
            ci = item.get("clinical_info")
            if ci:
                if ci.get("medicine_desc"):
                    lines.append(f"  Use: {PgTrgmMedicineService._clean_clinical_use(str(ci['medicine_desc']))}")
                if ci.get("side_effects"):
                    lines.append(f"  Side Effects: {str(ci['side_effects'])[:160]}")
                if ci.get("drug_interactions"):
                    lines.append(f"  Interactions: {str(ci['drug_interactions'])[:120]}")
            blocks.append("\n".join(lines))

        if not blocks and clinical_items:
            for c in clinical_items[:3]:
                blocks.append(
                    f"- Salt: {c.get('canonical_salt_name', '')}\n"
                    f"  Use: {str(c.get('medicine_desc', ''))[:240]}\n"
                    f"  Side Effects: {str(c.get('side_effects', ''))[:160]}"
                )

        if safety_warnings:
            blocks.append("Safety Warnings:\n" + "\n".join(f"  * {w}" for w in safety_warnings))

        if stores["kendras"] or stores["private_pharmacies"]:
            k_names = ", ".join(s["store_name"] for s in stores["kendras"][:3]) or "None"
            p_names = ", ".join(f"{s['store_name']} ({s['brand_name']})" for s in stores["private_pharmacies"][:3]) or "None"
            blocks.append(f"Nearby Jan Aushadhi Kendras: {k_names}\nNearby Private Pharmacies: {p_names}")

        return "\n\n".join(blocks)

    @staticmethod
    def _build_patient_summary(
        matched_items: List[Dict[str, Any]],
        clinical_items: List[Dict[str, Any]],
        safety_warnings: List[str],
        stores: Dict[str, List[Dict[str, Any]]],
        sub_intent: str = "USES_AND_MECHANISM",
        query: str = "",
    ) -> str:
        sections: List[str] = []
        for idx, item in enumerate(matched_items[:4], start=1):
            m = item["match"]
            lines = [f"{idx}. {m['brand_name']} ({m['raw_composition']})"]
            ci = item.get("clinical_info")
            if ci:
                use_txt, se_txt = PgTrgmMedicineService._extract_targeted_section(
                    ci, sub_intent=sub_intent, query=query, target_brand=m["brand_name"]
                )
                if use_txt:
                    lines.append(f"   Use: {use_txt}")
                if se_txt:
                    lines.append(f"   Common Side Effects: {se_txt}")
            if m.get("jan_aushadhi_name"):
                if m.get("pmbi_under_process"):
                    lines.append(f"   Jan Aushadhi: {m['jan_aushadhi_name']} (Price Under Process)")
                elif m.get("savings_pct") is not None and m["savings_pct"] > 0:
                    lines.append(
                        f"   Jan Aushadhi Alternative: {m['jan_aushadhi_name']} — Rs.{m['jan_aushadhi_mrp']} "
                        f"(Save {m['savings_pct']}% vs Rs.{m['brand_mrp']})"
                    )
                elif m.get("savings_pct") is not None and m["savings_pct"] <= 0:
                    lines.append(
                        f"   Jan Aushadhi: {m['jan_aushadhi_name']} (Rs.{m['jan_aushadhi_mrp']}) — current brand is already cheaper (Rs.{m['brand_mrp']})"
                    )
                else:
                    lines.append(f"   Jan Aushadhi: {m['jan_aushadhi_name']} — Rs.{m['jan_aushadhi_mrp']}")
            sections.append("\n".join(lines))

        if not sections and clinical_items:
            for idx, c in enumerate(clinical_items[:3], start=1):
                use_txt = PgTrgmMedicineService._clean_clinical_use(str(c.get("medicine_desc", "")))
                sections.append(f"{idx}. {c.get('canonical_salt_name', '')}\n   Use: {use_txt}")

        if not sections:
            return "No exact medicine match found in our catalog. Please check the spelling or share the generic salt name."

        if safety_warnings:
            sections.append("Safety Warnings:\n" + "\n".join(f"- {w}" for w in safety_warnings))

        if stores["kendras"] or stores["private_pharmacies"]:
            sections.append(
                f"Nearby Availability: {len(stores['kendras'])} Jan Aushadhi Kendra(s) and "
                f"{len(stores['private_pharmacies'])} private pharmacy store(s) found."
            )

        return "\n\n".join(sections)

    async def handle_medicine_generic_search(
        self,
        session: AsyncSession,
        query: str,
        state: Optional[str] = None,
        district: Optional[str] = None,
        pincode: Optional[str] = None,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
        use_llm: bool = False,
    ) -> Dict[str, Any]:
        """Unified H4 Option-2 handler: Pure PostgreSQL pg_trgm + bge-small sub-router + Qdrant + Guardrails."""
        sub_intent, sub_conf = self.classify_h4_sub_intent(query)
        clauses = await self.split_medicine_clauses(session, query)
        extracted_entities = [c[0] for c in clauses]

        matched_items: List[Dict[str, Any]] = []
        clinical_items: List[Dict[str, Any]] = []
        seen_salts: set[str] = set()
        fallback_triggered = False

        for cand, form_hint in clauses:
            hits = await self.search_brand_substitutes(
                session, cand, limit=1 if len(clauses) > 1 else 3, dosage_form_hint=form_hint
            )
            if not hits:
                continue
            top = hits[0]
            salt_key = top["canonical_salt_key"]
            siblings = await self.find_cheaper_siblings(
                session, salt_key, exclude_brand=top["brand_name"], limit=2
            )
            clinical = []
            if salt_key not in seen_salts:
                clinical = self.get_salt_clinical_info(canonical_salt_key=salt_key)
                if not clinical:
                    cleaned_salt = re.sub(r"^(?:pvt[_\s]*ltd|pvt|ltd)[_\s]*", "", salt_key)
                    if cleaned_salt and cleaned_salt != salt_key:
                        clinical = self.get_salt_clinical_info(canonical_salt_key=cleaned_salt)
                clinical_items.extend(clinical)
                seen_salts.add(salt_key)

            matched_items.append({
                "query_term": cand,
                "match": top,
                "cheaper_branded_alternatives": siblings,
                "clinical_info": clinical[0] if clinical else None,
            })

        # Semantic Qdrant lookup ONLY for explicit symptom/condition queries with 0 brand hits
        is_condition_query = bool(
            re.search(
                r"\b(?:for|treat|treating|relief\s+from|cure)\s+(?:fever|pain|cold|cough|acidity|gas|headache|allergy|infection|diabetes|bp|pressure|vomiting|diarrhea)\b",
                query,
                flags=re.IGNORECASE,
            )
        )
        if not matched_items and is_condition_query:
            fallback_triggered = True
            semantic_hits = self.get_salt_clinical_info(semantic_query=query, limit=3, min_score=0.55)
            clinical_items.extend(semantic_hits)

        safety_warnings = self.build_safety_warnings(
            [item["match"] for item in matched_items],
            clinical_items,
            query=query,
        )

        stores = await self.find_nearby_stores(
            session=session,
            state=state,
            district=district,
            pincode=pincode,
            lat=lat,
            lon=lon,
        )

        llm_context = self._build_llm_context(matched_items, clinical_items, safety_warnings, stores)
        llm_answer: Optional[str] = None
        if use_llm and (matched_items or clinical_items) and llm_context:
            try:
                from app.services.llm_service import LLMService

                llm = LLMService.get_instance()
                llm_res = await asyncio.to_thread(
                    llm.generate_response,
                    prompt=query,
                    target_intent="MEDICINE_GENERIC_SEARCH",
                    context=llm_context,
                    max_tokens=320,
                    temperature=0.1,
                )
                llm_answer = llm_res.get("response")
            except Exception as exc:
                logger.warning(f"LLM open-book synthesis skipped (falling back to structured summary): {exc}")

        if llm_answer:
            message = llm_answer
        else:
            message = self._build_patient_summary(
                matched_items,
                clinical_items,
                safety_warnings,
                stores,
                sub_intent=sub_intent,
                query=query,
            )

        return {
            "message": message,
            "sub_intent": sub_intent,
            "sub_intent_confidence": sub_conf,
            "fallback_triggered": fallback_triggered,
            "extracted_entities": extracted_entities,
            "medicines": matched_items,
            "clinical_matches": clinical_items if not matched_items else [],
            "safety_warnings": safety_warnings,
            "nearby_kendras": stores["kendras"],
            "nearby_private_pharmacies": stores["private_pharmacies"],
            "routing_target": "H4_POSTGRES_QDRANT_GEO_PHARMA",
        }


pg_trgm_medicine_service = PgTrgmMedicineService()
