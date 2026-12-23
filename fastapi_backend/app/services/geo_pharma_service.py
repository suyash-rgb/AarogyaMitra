"""Async H4 GeoPharmaService combining Dictionary NER, PostgreSQL (medicine_master,
jan_aushadhi_kendras, private_generic_pharmacies), Qdrant (medicines_kb), and
optional Qwen3.5-2B open-book synthesis for all 4 MEDICINE_GENERIC_SEARCH goals:
  1. Branded -> Generic substitutes & Jan Aushadhi savings calculation
  2. Medicine usage, dosage context & side effects + safety guardrails
  3. Plain-text multi-medicine prescription explanations
  4. Nearby Jan Aushadhi Kendra & private generic pharmacy availability
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels
from sqlalchemy import and_, case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.jan_aushadhi_kendra import JanAushadhiKendra
from app.db.models.medicine_master import MedicineMaster
from app.db.models.private_generic_pharmacy import PrivateGenericPharmacy

logger = logging.getLogger(__name__)

PURE_GENERIC_CHAINS = {
    "DavaIndia",
    "Zeelab Pharmacy",
    "Genericart Medicine",
    "Medkart Pharmacy",
}

# Stopwords that must never trigger a standalone 1-word Dictionary NER hit
SINGLE_WORD_STOPWORDS = {
    "a", "an", "and", "any", "are", "as", "at", "aur", "be", "best", "bhai", "bhi",
    "buy", "can", "cheap", "cheaper", "cost", "could", "day", "days", "do", "doctor",
    "dose", "dosage", "drug", "drugs", "effect", "effects", "equivalent", "explain",
    "for", "from", "gave", "generic", "generics", "get", "give", "hai", "hain", "has",
    "have", "help", "how", "i", "in", "info", "information", "is", "iska", "it",
    "jan", "aushadhi", "kendra", "kendras", "ki", "kya", "likha", "list", "me", "med",
    "medical", "medicine", "medicines", "meds", "milega", "my", "name", "near",
    "nearby", "need", "of", "on", "one", "or", "pain", "cold", "fever", "cough",
    "parcha", "pharmacy", "pharmacies", "please", "prescribe", "prescribed", "price",
    "sasta", "search", "shop", "show", "side", "store", "stores", "substitute",
    "substitutes", "tablet", "tablets", "capsule", "capsules", "syrup", "take",
    "tell", "that", "the", "these", "this", "to", "treat", "use", "used", "uses",
    "what", "where", "which", "with", "would", "wrote", "you", "your", "alternative",
    "alternatives", "care", "plus", "safe", "act", "star", "sun", "all",
}

DOSAGE_TAIL_WORDS = {
    "tablet", "tablets", "tab", "capsule", "capsules", "cap", "syrup",
    "suspension", "injection", "drops", "cream", "ointment", "gel", "inhaler",
}


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


class GeoPharmaService:
    """Async PostgreSQL + Qdrant + Dictionary NER service for H4 MEDICINE_GENERIC_SEARCH."""

    def __init__(self, qdrant_path: Optional[str] = None):
        if qdrant_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            qdrant_path = str(base_dir / "data" / "qdrant_storage")
        self.qdrant_path = qdrant_path
        self._qdrant_client: Optional[QdrantClient] = None
        self._embed_model = None
        self._dict_loaded = False
        self._brand_stems: set[str] = set()
        self._salt_terms: set[str] = set()

    def _get_qdrant(self) -> Optional[QdrantClient]:
        if self._qdrant_client is None:
            try:
                self._qdrant_client = QdrantClient(path=self.qdrant_path)
            except Exception as exc:
                logger.warning(f"Could not open Qdrant at {self.qdrant_path}: {exc}")
                return None
        return self._qdrant_client

    def _get_embed_model(self):
        if self._embed_model is None:
            from fastembed import TextEmbedding

            self._embed_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        return self._embed_model

    async def _ensure_dictionary_loaded(self, session: AsyncSession) -> None:
        """Lazily load normalized brand stems and generic salt names from medicine_master."""
        if self._dict_loaded:
            return

        brand_rows = (
            await session.execute(select(MedicineMaster.brand_name_norm).distinct())
        ).scalars().all()
        salt_rows = (
            await session.execute(select(MedicineMaster.canonical_salt_key).distinct())
        ).scalars().all()

        stems: set[str] = set()
        for bn in brand_rows:
            if not bn:
                continue
            toks = [t for t in bn.split() if t not in DOSAGE_TAIL_WORDS]
            if not toks:
                continue
            # Index 1-word, 2-word, and 3-word stems (e.g., "dolo", "dolo 650", "augmentin 625 duo")
            for n in (1, 2, 3):
                if len(toks) >= n:
                    phrase = " ".join(toks[:n])
                    if n == 1 and (len(phrase) < 3 or phrase in SINGLE_WORD_STOPWORDS or phrase.isdigit()):
                        continue
                    stems.add(phrase)

        salts: set[str] = set()
        for sk in salt_rows:
            if not sk:
                continue
            for part in sk.split("+"):
                base = part.split("_")[0].replace("-", " ").strip()
                if len(base) >= 4 and base not in SINGLE_WORD_STOPWORDS:
                    salts.add(base)

        self._brand_stems = stems
        self._salt_terms = salts
        self._dict_loaded = True
        logger.info(
            f"GeoPharma Dictionary NER loaded: {len(self._brand_stems):,} brand stems, "
            f"{len(self._salt_terms):,} salt terms."
        )

    def extract_medicine_candidates_ner(self, query: str, max_candidates: int = 6) -> List[str]:
        """Extract medicine entities from arbitrary text using Dictionary NER (3->2->1 window)."""
        tokens = re.findall(r"[a-zA-Z0-9]+(?:[./-][a-zA-Z0-9]+)?", query.lower())
        if not tokens:
            return []

        vocab = self._brand_stems | self._salt_terms
        candidates: List[str] = []
        i = 0
        while i < len(tokens) and len(candidates) < max_candidates:
            matched_phrase = None
            advance = 1
            for win in (3, 2, 1):
                if i + win > len(tokens):
                    continue
                phrase = " ".join(tokens[i : i + win])
                if win == 1 and (phrase in SINGLE_WORD_STOPWORDS or phrase.isdigit() or len(phrase) < 3):
                    continue
                if phrase in vocab:
                    # If next token is a pure strength number (e.g., "650" after "dolo"), extend even if unseen
                    matched_phrase = phrase
                    advance = win
                    break
            if matched_phrase:
                if matched_phrase not in candidates:
                    candidates.append(matched_phrase)
                i += advance
            else:
                i += 1
        return candidates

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

    async def search_brand_substitutes(
        self,
        session: AsyncSession,
        query_name: str,
        limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """Goal 1: Match brand/salt via pg_trgm, prioritize single-salt & active brands, dedupe by salt+form."""
        q_norm = re.sub(r"\s+", " ", query_name.strip().lower())
        if len(q_norm) < 2:
            return []

        sim_expr = func.similarity(MedicineMaster.brand_name_norm, q_norm)
        word_sim_expr = func.word_similarity(q_norm, MedicineMaster.brand_name_norm)
        prefix_rank = case(
            (MedicineMaster.brand_name_norm == q_norm, 3),
            (MedicineMaster.brand_name_norm.ilike(f"{q_norm} %"), 2),
            (MedicineMaster.brand_name_norm.ilike(f"{q_norm}%"), 1),
            else_=0,
        )
        # Prefer single-salt formulations when user searched a single term (no '+' or '/')
        is_single_query = ("+" not in q_norm) and ("/" not in q_norm)
        single_salt_rank = case(
            (MedicineMaster.canonical_salt_key.notlike("%+%"), 1 if is_single_query else 0),
            else_=0,
        )

        sim_conds = [
            MedicineMaster.brand_name_norm.ilike(f"%{q_norm}%"),
            MedicineMaster.canonical_salt_key.ilike(f"{q_norm.replace(' ', '_')}%"),
            sim_expr >= 0.35,
        ]
        if len(q_norm) >= 5:
            sim_conds.append(word_sim_expr >= 0.55)

        stmt = (
            select(MedicineMaster, func.greatest(sim_expr, word_sim_expr).label("sim_score"))
            .where(or_(*sim_conds))
            .order_by(
                MedicineMaster.is_discontinued.asc(),
                desc(prefix_rank),
                desc(single_salt_rank),
                desc(sim_expr),
                desc(MedicineMaster.jan_aushadhi_code.isnot(None)),
                MedicineMaster.price_anomaly_flag.asc(),
                desc(MedicineMaster.savings_pct),
            )
            .limit(limit * 6)
        )
        rows = (await session.execute(stmt)).all()

        # Deduplicate by (canonical_salt_key, dosage_form) so generic queries return diverse forms/strengths
        out: List[Dict[str, Any]] = []
        seen_salt_form: set[Tuple[str, Optional[str]]] = set()
        for m, sim in rows:
            sf_key = (m.canonical_salt_key, m.dosage_form)
            if sf_key in seen_salt_form:
                continue
            seen_salt_form.add(sf_key)
            out.append(self._serialize_medicine_row(m, sim))
            if len(out) >= limit:
                break
        return out

    async def _word_similarity_fallback(self, session: AsyncSession, query: str) -> List[Dict[str, Any]]:
        """Fallback for typos in arbitrary sentences using pg_trgm word_similarity."""
        raw_tokens = re.findall(r"[a-zA-Z0-9]{2,}", query.lower())
        candidates: List[str] = []
        for idx, tok in enumerate(raw_tokens):
            if tok in SINGLE_WORD_STOPWORDS or tok.isdigit():
                continue
            if idx + 1 < len(raw_tokens) and raw_tokens[idx + 1].isdigit():
                candidates.append(f"{tok} {raw_tokens[idx + 1]}")
            if len(tok) >= 4:
                candidates.append(tok)
        for cand in candidates[:4]:
            hits = await self.search_brand_substitutes(session, cand, limit=2)
            if hits:
                return hits
        return []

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
    def build_safety_warnings(meds: List[Dict[str, Any]], clinical_items: List[Dict[str, Any]]) -> List[str]:
        warnings: List[str] = []
        has_pcm = any(m.get("contains_paracetamol") for m in meds) or any(
            c.get("contains_paracetamol") for c in clinical_items
        )
        schedules = {m.get("schedule_class") for m in meds if m.get("schedule_class")} | {
            c.get("schedule_class") for c in clinical_items if c.get("schedule_class")
        }
        deprecated = any(c.get("nlem_deprecated_warning") for c in clinical_items)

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

        # 1. Public Jan Aushadhi Kendras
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

        # 2. Private Generic & Retail Pharmacies (prioritize pure-play generic chains)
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
    def _clean_clinical_use(desc: str, max_chars: int = 240) -> str:
        """Strip unrelated brand prefixes from salt descriptions and trim at sentence boundary."""
        s = re.sub(r"\s+", " ", (desc or "").strip())
        # Strip e.g. 'Gestrim 40 Tablet is a prescription medication primarily used to...'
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
        """Compress retrieved Postgres + Qdrant facts into a tight ~600-token open-book context."""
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
                    lines.append(f"  Use: {GeoPharmaService._clean_clinical_use(str(ci['medicine_desc']))}")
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
    ) -> str:
        """Build a clean, grounded, patient-readable summary directly from Postgres + Qdrant."""
        sections: List[str] = []
        for idx, item in enumerate(matched_items[:4], start=1):
            m = item["match"]
            lines = [f"{idx}. {m['brand_name']} ({m['raw_composition']})"]
            ci = item.get("clinical_info")
            if ci and ci.get("medicine_desc"):
                lines.append(f"   Use: {GeoPharmaService._clean_clinical_use(str(ci['medicine_desc']))}")
            if ci and ci.get("side_effects"):
                se = re.sub(r"\s+", " ", str(ci["side_effects"])).strip()[:160]
                lines.append(f"   Common Side Effects: {se}")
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
                use_txt = GeoPharmaService._clean_clinical_use(str(c.get("medicine_desc", "")))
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
        """Unified H4 handler executing Goals 1, 2, 3, and 4."""
        await self._ensure_dictionary_loaded(session)
        candidates = self.extract_medicine_candidates_ner(query)

        matched_items: List[Dict[str, Any]] = []
        clinical_items: List[Dict[str, Any]] = []
        seen_salts: set[str] = set()

        for cand in candidates:
            hits = await self.search_brand_substitutes(session, cand, limit=1 if len(candidates) > 1 else 3)
            if not hits:
                continue
            top = hits[0]
            salt_key = top["canonical_salt_key"]
            siblings = await self.find_cheaper_siblings(session, salt_key, exclude_brand=top["brand_name"], limit=2)
            clinical = []
            if salt_key not in seen_salts:
                clinical = self.get_salt_clinical_info(canonical_salt_key=salt_key)
                clinical_items.extend(clinical)
                seen_salts.add(salt_key)

            matched_items.append({
                "query_term": cand,
                "match": top,
                "cheaper_branded_alternatives": siblings,
                "clinical_info": clinical[0] if clinical else None,
            })

        # Typo fallback via pg_trgm word_similarity if Dictionary NER found no brand
        if not matched_items:
            typo_hits = await self._word_similarity_fallback(session, query)
            if typo_hits:
                top = typo_hits[0]
                salt_key = top["canonical_salt_key"]
                clinical = self.get_salt_clinical_info(canonical_salt_key=salt_key)
                clinical_items.extend(clinical)
                matched_items.append({
                    "query_term": top["brand_name"],
                    "match": top,
                    "cheaper_branded_alternatives": await self.find_cheaper_siblings(
                        session, salt_key, exclude_brand=top["brand_name"], limit=2
                    ),
                    "clinical_info": clinical[0] if clinical else None,
                })

        # Semantic Qdrant lookup ONLY for symptom/condition queries (not unknown brand names)
        is_condition_query = bool(
            re.search(
                r"\b(?:for|treat|treating|relief\s+from|cure)\s+(?:fever|pain|cold|cough|acidity|gas|headache|allergy|infection|diabetes|bp|pressure|vomiting|diarrhea)\b",
                query,
                flags=re.IGNORECASE,
            )
        )
        if not matched_items and is_condition_query:
            semantic_hits = self.get_salt_clinical_info(semantic_query=query, limit=3, min_score=0.60)
            clinical_items.extend(semantic_hits)

        safety_warnings = self.build_safety_warnings(
            [item["match"] for item in matched_items],
            clinical_items,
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
            message = self._build_patient_summary(matched_items, clinical_items, safety_warnings, stores)

        return {
            "message": message,
            "extracted_entities": candidates,
            "medicines": matched_items,
            "clinical_matches": clinical_items if not matched_items else [],
            "safety_warnings": safety_warnings,
            "nearby_kendras": stores["kendras"],
            "nearby_private_pharmacies": stores["private_pharmacies"],
            "routing_target": "H4_POSTGRES_QDRANT_GEO_PHARMA",
        }


geo_pharma_service = GeoPharmaService()
