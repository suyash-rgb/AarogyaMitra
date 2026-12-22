"""Async H4 GeoPharmaService combining PostgreSQL (medicine_master, jan_aushadhi_kendras,
private_generic_pharmacies) and Qdrant (medicines_kb) for all 4 MEDICINE_GENERIC_SEARCH goals:
  1. Branded -> Generic substitutes & Jan Aushadhi savings calculation
  2. Medicine usage, dosage context & side effects + safety guardrails
  3. Plain-text multi-medicine prescription explanations
  4. Nearby Jan Aushadhi Kendra & private generic pharmacy availability
"""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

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

FILLER_PREFIX_RE = re.compile(
    r"^(?:please\s+|can\s+you\s+|could\s+you\s+|tell\s+me\s+|explain\s+|what\s+(?:is|are)\s+|"
    r"the\s+|a\s+|an\s+|any\s+|"
    r"doctor\s+(?:wrote|prescribed|gave)\s+|my\s+doctor\s+(?:wrote|prescribed)\s+|"
    r"prescribed\s+|(?:jan\s+aushadhi\s+)?generic\s+(?:for|substitute\s+for|alternative\s+to|equivalent\s+of)\s+|"
    r"cheaper\s+(?:alternative|substitute)\s+(?:for|to)\s+|"
    r"side\s+effects?\s+of\s+|uses?\s+of\s+|price\s+of\s+|jan\s+aushadhi\s+(?:for|of)\s+|"
    r"where\s+to\s+buy\s+)+",
    flags=re.IGNORECASE,
)

STOPWORDS_CANDIDATE = {
    "medicine",
    "medicines",
    "tablet",
    "tablets",
    "capsule",
    "capsules",
    "syrup",
    "generic",
    "substitute",
    "alternative",
    "price",
    "cost",
    "uses",
    "use",
    "side effects",
    "near me",
    "nearby",
    "jan aushadhi",
    "kendra",
    "store",
    "pharmacy",
    "what are these",
    "what is this",
}


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))


class GeoPharmaService:
    """Async PostgreSQL + Qdrant service powering H4 MEDICINE_GENERIC_SEARCH."""

    def __init__(self, qdrant_path: Optional[str] = None):
        if qdrant_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            qdrant_path = str(base_dir / "data" / "qdrant_storage")
        self.qdrant_path = qdrant_path
        self._qdrant_client: Optional[QdrantClient] = None
        self._embed_model = None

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

    @staticmethod
    def extract_medicine_candidates(query: str, max_candidates: int = 6) -> List[str]:
        """Extract 1..N candidate medicine names from single or multi-drug plain-text queries."""
        cleaned = re.sub(r"[?\"']", " ", query).strip()
        # Strip common trailing question clauses
        cleaned = re.sub(
            r"\b(?:what\s+(?:are|is)\s+(?:these|this|it|they)|near\s+me|in\s+my\s+area|please)\b.*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip(" ,.;:-")
        cleaned = FILLER_PREFIX_RE.sub("", cleaned).strip(" ,.;:-")

        raw_parts = re.split(r"\s*(?:,|;|\n|&|\+|\band\b)\s*", cleaned, flags=re.IGNORECASE)
        candidates: List[str] = []
        for part in raw_parts:
            p = FILLER_PREFIX_RE.sub("", part).strip(" ,.;:-")
            if len(p) < 2 or p.lower() in STOPWORDS_CANDIDATE:
                continue
            if p.lower() not in {c.lower() for c in candidates}:
                candidates.append(p)
            if len(candidates) >= max_candidates:
                break

        if not candidates and cleaned and len(cleaned) >= 2:
            candidates.append(cleaned)
        return candidates

    @staticmethod
    def _serialize_medicine_row(row: MedicineMaster, similarity_score: Optional[float] = None) -> Dict[str, Any]:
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
            "raw_composition": row.raw_composition,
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
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """Goal 1: Fuzzy-match a brand name via pg_trgm and return Jan Aushadhi & price comparison."""
        q_norm = re.sub(r"\s+", " ", query_name.strip().lower())
        if len(q_norm) < 2:
            return []

        sim_expr = func.similarity(MedicineMaster.brand_name_norm, q_norm)
        prefix_rank = case(
            (MedicineMaster.brand_name_norm == q_norm, 2),
            (MedicineMaster.brand_name_norm.ilike(f"{q_norm}%"), 1),
            else_=0,
        )

        stmt = (
            select(MedicineMaster, sim_expr.label("sim_score"))
            .where(
                or_(
                    MedicineMaster.brand_name_norm.ilike(f"%{q_norm}%"),
                    sim_expr >= 0.35,
                )
            )
            .order_by(
                desc(prefix_rank),
                desc(sim_expr),
                MedicineMaster.is_discontinued.asc(),
                desc(MedicineMaster.jan_aushadhi_code.isnot(None)),
                desc(MedicineMaster.savings_pct),
            )
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
        return [self._serialize_medicine_row(m, sim) for m, sim in rows]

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
        limit: int = 2,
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
                    meta = (pt.payload or {}).get("metadata", {})
                    results.append(meta)
            elif semantic_query:
                emb = list(self._get_embed_model().embed([semantic_query]))[0].tolist()
                resp = client.query_points(
                    collection_name="medicines_kb",
                    query=emb,
                    limit=limit,
                    with_payload=True,
                )
                for pt in resp.points:
                    meta = (pt.payload or {}).get("metadata", {})
                    meta["score"] = round(float(pt.score), 3)
                    results.append(meta)
        except Exception as exc:
            logger.warning(f"Qdrant medicines_kb lookup failed: {exc}")
        return results

    @staticmethod
    def build_safety_warnings(meds: List[Dict[str, Any]], clinical_items: List[Dict[str, Any]]) -> List[str]:
        warnings: List[str] = []
        has_pcm = any(m.get("contains_paracetamol") for m in meds) or any(c.get("contains_paracetamol") for c in clinical_items)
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

    async def handle_medicine_generic_search(
        self,
        session: AsyncSession,
        query: str,
        state: Optional[str] = None,
        district: Optional[str] = None,
        pincode: Optional[str] = None,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Unified H4 handler executing Goals 1, 2, 3, and 4."""
        candidates = self.extract_medicine_candidates(query)
        matched_items: List[Dict[str, Any]] = []
        clinical_items: List[Dict[str, Any]] = []
        seen_salts: set[str] = set()

        for cand in candidates:
            hits = await self.search_brand_substitutes(session, cand, limit=1 if len(candidates) > 1 else 3)
            if not hits and len(cand.split()) > 3:
                tail = " ".join(cand.split()[-2:])
                hits = await self.search_brand_substitutes(session, tail, limit=1 if len(candidates) > 1 else 3)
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

        # Fallback: semantic Qdrant lookup if no brand matched (e.g., symptom/salt/interaction query)
        if not matched_items:
            semantic_hits = self.get_salt_clinical_info(semantic_query=query, limit=3)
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

        # Build concise patient-readable summary message
        summary_lines: List[str] = []
        for item in matched_items:
            m = item["match"]
            line = f"{m['brand_name']} ({m['raw_composition']})"
            if m.get("jan_aushadhi_name"):
                if m.get("pmbi_under_process"):
                    line += f" -> Jan Aushadhi: {m['jan_aushadhi_name']} (Price Under Process)"
                elif m.get("savings_pct") is not None and m["savings_pct"] > 0:
                    line += f" -> Jan Aushadhi: {m['jan_aushadhi_name']} (₹{m['jan_aushadhi_mrp']}, save {m['savings_pct']}%)"
                elif m.get("savings_pct") is not None and m["savings_pct"] <= 0:
                    line += f" -> Current brand is already cheaper than Jan Aushadhi ({m['jan_aushadhi_name']}, ₹{m['jan_aushadhi_mrp']})"
                else:
                    line += f" -> Jan Aushadhi: {m['jan_aushadhi_name']} (₹{m['jan_aushadhi_mrp']})"
            if item.get("clinical_info") and item["clinical_info"].get("medicine_desc"):
                desc_snippet = item["clinical_info"]["medicine_desc"][:180].rstrip()
                line += f" | Use: {desc_snippet}..."
            summary_lines.append(line)

        if not summary_lines and clinical_items:
            for c in clinical_items[:2]:
                summary_lines.append(
                    f"{c.get('canonical_salt_name', '')}: {str(c.get('medicine_desc', ''))[:200]}"
                )

        if not summary_lines:
            message = "No exact medicine match found in our catalog. Please check the spelling or share the generic salt name."
        else:
            message = "\n".join(summary_lines)
            if stores["kendras"] or stores["private_pharmacies"]:
                message += (
                    f"\nFound {len(stores['kendras'])} Jan Aushadhi Kendra(s) and "
                    f"{len(stores['private_pharmacies'])} private pharmacy store(s) nearby."
                )

        return {
            "message": message,
            "medicines": matched_items,
            "clinical_matches": clinical_items if not matched_items else [],
            "safety_warnings": safety_warnings,
            "nearby_kendras": stores["kendras"],
            "nearby_private_pharmacies": stores["private_pharmacies"],
            "routing_target": "H4_POSTGRES_QDRANT_GEO_PHARMA",
        }


geo_pharma_service = GeoPharmaService()
