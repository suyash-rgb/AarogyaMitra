from app.core.prompts import IntentEnum, build_dynamic_user_prompt
import hashlib
import logging
from app.services.cache_service import cache_service
from app.services.conversation_memory_service import conversation_memory_service
from app.services.telemetry_service import telemetry_service
from app.core.config import settings

logger = logging.getLogger(__name__)
def renumber_markdown_list(text: str) -> str:
    if not text:
        return ""
    lines = text.split('\n')
    new_lines = []
    counter = 0
    for line in lines:
        stripped = line.strip()
        m = re.match(r'^(\d+)[\.\)]\s+(.*)', stripped)
        if m:
            counter += 1
            new_lines.append(f"{counter}. {m.group(2)}")
        else:
            if not stripped:
                counter = 0
            elif not stripped.startswith('-') and not stripped.startswith('•'):
                counter = 0
            new_lines.append(line)
    return '\n'.join(new_lines)

from app.db.models.health_scheme import HealthScheme, HealthSchemeFAQ, HealthSchemeReference, HealthSchemeDocument, HealthSchemeEmbedding
from dotenv import load_dotenv
load_dotenv()
import os
import math
import re
import numpy as np
from typing import List, Optional, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.llm_service import get_llm_service
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload
from sqlalchemy import func, or_, text
from fastembed import TextEmbedding
import groq

from app.db.models.health_scheme import (
    HealthScheme, HealthSchemeFAQ, HealthSchemeReference,
    HealthSchemeDocument, HealthSchemeEmbedding
)
from app.schemas.health_scheme import (
    HealthSchemePaginatedResponse, HealthSchemeResponse,
    HealthSchemeDetailResponse, RAGSearchResponse, RAGChunkResponse
)

# Lazy-loaded FastEmbed model
_embed_model = None

def get_embed_model():
    global _embed_model
    if _embed_model is None:
        _embed_model = TextEmbedding()
    return _embed_model

def cosine_sim(a: List[float], b: List[float]) -> float:
    a_arr = np.array(a, dtype=np.float32)
    b_arr = np.array(b, dtype=np.float32)
    norm_a = np.linalg.norm(a_arr)
    norm_b = np.linalg.norm(b_arr)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(np.dot(a_arr, b_arr) / (norm_a * norm_b))

STOP_WORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by", "from",
    "up", "about", "into", "over", "after", "and", "or", "but", "is", "are",
    "was", "were", "be", "been", "being", "have", "has", "had", "do", "does",
    "did", "will", "would", "shall", "should", "may", "might", "must", "can",
    "could", "this", "that", "these", "those", "my", "your", "his", "her",
    "its", "our", "their", "what", "which", "who", "whom", "whose", "where",
    "when", "why", "how", "all", "any", "both", "each", "few", "more", "most",
    "other", "some", "such", "no", "nor", "not", "only", "own", "same", "so",
    "than", "too", "very", "site", "area", "like", "know", "want", "launch",
    "launched", "scheme", "schemes", "government", "india", "state", "national",
    "department", "project", "mission", "center", "centre", "detail", "details"
}

class HealthCareSchemesService:

    @staticmethod
    async def get_schemes_paginated(
        db: AsyncSession,
        state: Optional[str] = None,
        level: Optional[str] = None,
        category: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 10
    ) -> HealthSchemePaginatedResponse:
        query = select(HealthScheme)

        if state:
            query = query.filter(or_(HealthScheme.state.ilike(f"%{state}%"), HealthScheme.state == "Pan India"))
        if level:
            query = query.filter(HealthScheme.level == level)
        if category:
            query = query.filter(HealthScheme.categories.ilike(f"%{category}%"))
        if search:
            search_filter = or_(
                HealthScheme.scheme_name.ilike(f"%{search}%"),
                HealthScheme.tags.ilike(f"%{search}%"),
                HealthScheme.brief_description.ilike(f"%{search}%")
            )
            query = query.filter(search_filter)

        # Total count
        count_query = select(func.count()).select_from(query.subquery())
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        # Pagination
        offset = (page - 1) * limit
        query = query.order_by(HealthScheme.id.asc()).offset(offset).limit(limit)
        result = await db.execute(query)
        items = result.scalars().all()

        total_pages = math.ceil(total / limit) if total > 0 else 1

        return HealthSchemePaginatedResponse(
            total=total,
            page=page,
            limit=limit,
            total_pages=total_pages,
            items=items
        )

    @staticmethod
    async def get_available_states(db: AsyncSession) -> List[str]:
        query = select(HealthScheme.state).distinct().order_by(HealthScheme.state.asc())
        result = await db.execute(query)
        states = [r for r in result.scalars().all() if r]
        return states

    @staticmethod
    async def get_available_categories(db: AsyncSession) -> List[str]:
        query = select(HealthScheme.categories)
        result = await db.execute(query)
        raw_cats = result.scalars().all()
        categories_set = set()
        for cat_str in raw_cats:
            if cat_str:
                for item in cat_str.split(","):
                    item_clean = item.strip()
                    if item_clean:
                        categories_set.add(item_clean)
        return sorted(list(categories_set))

    @staticmethod
    async def get_scheme_by_id_or_slug(db: AsyncSession, id_or_slug: str) -> Optional[HealthScheme]:
        if id_or_slug.isdigit():
            query = select(HealthScheme)\
                .options(selectinload(HealthScheme.faqs), selectinload(HealthScheme.references), selectinload(HealthScheme.documents))\
                .filter(HealthScheme.id == int(id_or_slug))
        else:
            query = select(HealthScheme)\
                .options(selectinload(HealthScheme.faqs), selectinload(HealthScheme.references), selectinload(HealthScheme.documents))\
                .filter(HealthScheme.slug == id_or_slug)

        result = await db.execute(query)
        return result.scalars().first()

    @staticmethod
    async def perform_rag_hybrid_search(
        db: AsyncSession,
        user_query: str,
        state: Optional[str] = None,
        top_k: int = 4,
        min_score: float = 0.58,
        trace_id: Optional[str] = None,
        device_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> RAGSearchResponse:
        # Load active conversation context (last 4 turns within 1-hour inactivity window)
        ctx = await conversation_memory_service.get_active_context(
            device_id=device_id,
            conversation_id=conversation_id,
            db=db,
            target_intent=IntentEnum.GOVT_SCHEME_ELIGIBILITY.value,
        )
        history = ctx["history"]
        search_query, was_rewritten = conversation_memory_service.contextualize_scheme_query(
            user_query, ctx["active_entities"]
        )
        context_log = conversation_memory_service.format_context_injected(history, user_query)
        logger.info(f"[RAG | {ctx['device_id']} | {ctx['conversation_id']}]\n{context_log}")

        # Prefer active session state if not explicitly provided in this request
        effective_state = state or ctx["active_entities"].get("state")

        query_clean = search_query.lower().strip()
        state_clean = (effective_state or "").lower().strip()
        hist_digest = hashlib.sha256(
            "|".join(f"{m['role']}:{m['content']}" for m in history).encode("utf-8")
        ).hexdigest()[:12] if history else "nohist"
        query_hash = hashlib.sha256(
            f"{query_clean}:{state_clean}:{top_k}:{min_score}:{hist_digest}".encode("utf-8")
        ).hexdigest()

        cached_dict = cache_service.get(namespace="rag", key=query_hash)
        if cached_dict is not None and isinstance(cached_dict, dict):
            logger.info(f"RAG Cache HIT (2-Tier) for key: {query_hash[:20]}...")
            cached_resp = RAGSearchResponse(**cached_dict)
            cached_scheme = cached_resp.retrieved_chunks[0].scheme_name if cached_resp.retrieved_chunks else None
            resolved_id = await conversation_memory_service.append_turn(
                device_id=device_id,
                conversation_id=ctx["conversation_id"],
                user_en=user_query,
                assistant_en=cached_resp.answer,
                intent=IntentEnum.GOVT_SCHEME_ELIGIBILITY.value,
                entity_updates={"scheme": cached_scheme, "state": effective_state},
                db=db,
            )
            cached_resp.conversation_id = resolved_id
            cached_resp.contextualized_query = search_query if was_rewritten else None
            return cached_resp

        embed_model = get_embed_model()
        query_vec = list(embed_model.embed([search_query]))[0].tolist()

        emb_query = select(HealthSchemeEmbedding, HealthScheme.scheme_name, HealthScheme.state)\
            .join(HealthScheme, HealthScheme.id == HealthSchemeEmbedding.scheme_id)

        if effective_state:
            emb_query = emb_query.filter(or_(HealthScheme.state.ilike(f"%{effective_state}%"), HealthScheme.state == "Pan India"))
        else:
            emb_query = emb_query.filter(or_(HealthScheme.level == 'Central', HealthScheme.state == 'Pan India'))

        res = await db.execute(emb_query)
        rows = res.all()

        if not rows:
            return RAGSearchResponse(
                query=user_query,
                answer="No relevant health schemes found for your query criteria.",
                retrieved_chunks=[]
            )

        # 1. Dense Vector Search & Similarity Thresholding
        vector_scored = []
        for emb_obj, scheme_name, scheme_state in rows:
            if emb_obj.embedding:
                score = cosine_sim(query_vec, emb_obj.embedding)
                if score >= min_score:
                    vector_scored.append((score, emb_obj, scheme_name, scheme_state))

        vector_scored.sort(key=lambda x: x[0], reverse=True)
        vector_ranks = {item[1].id: rank + 1 for rank, item in enumerate(vector_scored)}

        # 2. Sparse Lexical Search (Filtered Keyword Match)
        query_terms = set(t.lower() for t in re.findall(r'\w+', search_query) if len(t) > 2 and t.lower() not in STOP_WORDS)
        
        lexical_scored = []
        if query_terms:
            for emb_obj, scheme_name, scheme_state in rows:
                text_lower = emb_obj.chunk_text.lower()
                match_count = sum(1 for term in query_terms if re.search(r'\b' + re.escape(term) + r'\b', text_lower))
                if match_count > 0:
                    lexical_scored.append((match_count, emb_obj, scheme_name, scheme_state))

            lexical_scored.sort(key=lambda x: x[0], reverse=True)

        lexical_ranks = {item[1].id: rank + 1 for rank, item in enumerate(lexical_scored)}

        # 3. Reciprocal Rank Fusion (RRF)
        rrf_k = 60
        combined_chunks = {}

        all_candidates = set(vector_ranks.keys()) | {item[1].id for item in lexical_scored if item[0] >= 2}
        emb_map = {emb_obj.id: (emb_obj, scheme_name, scheme_state) for emb_obj, scheme_name, scheme_state in rows}

        query_lower = search_query.lower()
        for emb_id in all_candidates:
            v_rank = vector_ranks.get(emb_id, None)
            l_rank = lexical_ranks.get(emb_id, None)

            v_rrf = (1.0 / (rrf_k + v_rank)) if v_rank is not None else 0.0
            l_rrf = (1.0 / (rrf_k + l_rank)) if l_rank is not None else 0.0
            rrf_score = v_rrf + l_rrf

            emb_obj, scheme_name, scheme_state = emb_map[emb_id]
            # Boost exact keyword / acronym matches in scheme_name or chunk_text (e.g. pmjay, ayushman)
            name_lower = scheme_name.lower()
            text_lower = emb_obj.chunk_text.lower()
            
            for term in query_terms:
                if term in name_lower or (len(term) >= 4 and term in text_lower):
                    rrf_score += 0.05
                if term in ["pmjay", "pm-jay", "ayushman"] and ("pm-jay" in text_lower or "pmjay" in text_lower or "ayushman" in name_lower):
                    rrf_score += 0.20

            v_score = 0.0
            for item in vector_scored:
                if item[1].id == emb_id:
                    v_score = item[0]
                    break

            emb_obj, scheme_name, scheme_state = emb_map[emb_id]
            combined_chunks[emb_id] = (rrf_score, v_score, emb_obj, scheme_name, scheme_state)

        # Sort by final RRF score
        sorted_rrf = sorted(combined_chunks.values(), key=lambda x: x[0], reverse=True)

        # 4. Diversity Filter: Select top 1 scheme up to top_k, prioritizing Metadata chunk for context
        top_items = []
        seen_schemes = set()
        
        # Build map of metadata chunks for fast lookup
        metadata_map = {}
        for emb_obj, scheme_name, scheme_state in rows:
            if emb_obj.chunk_type == 'metadata' and emb_obj.scheme_id not in metadata_map:
                metadata_map[emb_obj.scheme_id] = (emb_obj, scheme_name, scheme_state)

        for item in sorted_rrf:
            rrf_score, score, emb_obj, scheme_name, scheme_state = item
            sid = emb_obj.scheme_id
            if sid not in seen_schemes:
                seen_schemes.add(sid)
                # If metadata chunk exists for this scheme, use metadata chunk for clean response context
                if sid in metadata_map:
                    m_emb, m_name, m_state = metadata_map[sid]
                    top_items.append((rrf_score, score, m_emb, m_name, m_state))
                else:
                    top_items.append(item)
            if len(top_items) >= top_k:
                break

        retrieved_chunks = []
        context_passages = []

        for rrf_score, score, emb_obj, scheme_name, scheme_state in top_items:
            retrieved_chunks.append(RAGChunkResponse(
                scheme_id=emb_obj.scheme_id,
                scheme_name=scheme_name,
                state=scheme_state,
                chunk_type=emb_obj.chunk_type,
                chunk_text=emb_obj.chunk_text,
                score=round(score, 4)
            ))

        if not retrieved_chunks:
            return RAGSearchResponse(
                query=user_query,
                answer="No relevant health schemes matched your search criteria with sufficient confidence.",
                retrieved_chunks=[],
                conversation_id=ctx["conversation_id"],
                contextualized_query=search_query if was_rewritten else None,
            )

        # Build rich, focused context from the top matched PostgreSQL HealthScheme record
        top_scheme_id = top_items[0][2].scheme_id
        scheme_res = await db.execute(select(HealthScheme).filter(HealthScheme.id == top_scheme_id))
        top_scheme_obj = scheme_res.scalars().first()

        q_focus = search_query.lower()
        is_elig_q = any(w in q_focus for w in ["eligib", "qualify", "who can", "criteria", "qualification"])
        is_apply_q = any(w in q_focus for w in ["apply", "application", "document", "register", "avail", "how to", "process", "card"])
        is_ben_q = any(w in q_focus for w in ["benefit", "cover", "amount", "cashless", "money"])

        if top_scheme_obj is not None:
            parts = [f"Primary Scheme: {top_scheme_obj.scheme_name} ({top_scheme_obj.state})"]
            overview = (top_scheme_obj.brief_description or top_scheme_obj.description or "").strip()
            if overview:
                parts.append(f"Overview: {overview[:450]}")
            if is_apply_q and top_scheme_obj.application_process:
                parts.append(f"Application Process:\n{top_scheme_obj.application_process.strip()[:1800]}")
            if is_elig_q and top_scheme_obj.eligibility:
                parts.append(f"Eligibility Criteria:\n{top_scheme_obj.eligibility.strip()[:1800]}")
            if is_ben_q and top_scheme_obj.benefits:
                parts.append(f"Key Benefits:\n{top_scheme_obj.benefits.strip()[:1400]}")
            if not (is_apply_q or is_elig_q or is_ben_q):
                if top_scheme_obj.benefits:
                    parts.append(f"Key Benefits:\n{top_scheme_obj.benefits.strip()[:700]}")
                if top_scheme_obj.eligibility:
                    parts.append(f"Eligibility Criteria:\n{top_scheme_obj.eligibility.strip()[:700]}")
                if top_scheme_obj.application_process:
                    parts.append(f"Application Process:\n{top_scheme_obj.application_process.strip()[:700]}")
            context_str = "\n\n".join(parts)
        else:
            context_str = f"• {top_items[0][3]} ({top_items[0][4]}): {top_items[0][2].chunk_text[:1800]}"

        llm_answer = ""

        # Compact prior assistant turns so Qwen 2B tracks topic without verbatim copy-looping
        rag_history = [
            {
                "role": m["role"],
                "content": (m["content"][:140] + "...") if m["role"] == "assistant" and len(m["content"]) > 140 else m["content"],
            }
            for m in history
        ]

        try:
            llm_service = get_llm_service()
            llm_res = llm_service.generate_response(
                prompt=search_query if was_rewritten else user_query,
                context=context_str,
                target_intent=IntentEnum.GOVT_SCHEME_ELIGIBILITY.value,
                history=rag_history,
                max_tokens=256,
                temperature=0.2,
                trace_id=trace_id
            )
            llm_answer = llm_res.get("response", "").strip()
        except Exception as e:
            logger.error(f"Failed to generate LLM response using Qwen: {e}")
            llm_answer = "" 

        if not llm_answer and top_items:
            rrf_score, score, emb_obj, scheme_name, scheme_state = top_items[0]
            scheme_id = emb_obj.scheme_id
            
            # Retrieve scheme DB model record for complete field context
            scheme_res = await db.execute(select(HealthScheme).filter(HealthScheme.id == scheme_id))
            scheme_obj = scheme_res.scalars().first()

            q_lower = user_query.lower()
            is_eligibility = any(w in q_lower for w in ["eligib", "eligible", "who can", "criteria", "qualify", "qualification"])
            is_benefits = any(w in q_lower for w in ["benefit", "cover", "amount", "cashless", "money", "what do i get"])
            is_apply = any(w in q_lower for w in ["apply", "application", "document", "process", "register", "how to"])

            header = f"**{scheme_name}** ({scheme_state})\n"

            def _clean_section(text: str, label: str) -> str:
                if not text:
                    return ""
                if label in text:
                    text = text.split(label)[-1]
                for next_h in ["Description:", "Benefits:", "Eligibility:", "Application Process:", "*Note:"]:
                    if next_h in text:
                        text = text.split(next_h)[0]
                return text.strip()

            if is_eligibility:
                content = (scheme_obj.eligibility if scheme_obj and scheme_obj.eligibility else _clean_section(emb_obj.chunk_text, "Eligibility:"))
                llm_answer = f"{header}\n**Eligibility Criteria:**\n{renumber_markdown_list(content)}"
            elif is_benefits:
                content = (scheme_obj.benefits if scheme_obj and scheme_obj.benefits else _clean_section(emb_obj.chunk_text, "Benefits:"))
                llm_answer = f"{header}\n**Key Benefits:**\n{renumber_markdown_list(content)}"
            elif is_apply:
                content = (scheme_obj.application_process if scheme_obj and scheme_obj.application_process else _clean_section(emb_obj.chunk_text, "Application Process:"))
                llm_answer = f"{header}\n**Application Process:**\n{renumber_markdown_list(content)}"
            else:
                desc = (scheme_obj.brief_description or scheme_obj.description) if scheme_obj else _clean_section(emb_obj.chunk_text, "Description:")
                llm_answer = f"{header}\n**Overview:**\n{desc}"
        elif not llm_answer:
            llm_answer = "No relevant health scheme details were found for your query criteria."

        top_scheme_name = top_items[0][3] if top_items else ctx["active_entities"].get("scheme")
        resolved_conv_id = await conversation_memory_service.append_turn(
            device_id=device_id,
            conversation_id=ctx["conversation_id"],
            user_en=user_query,
            assistant_en=llm_answer,
            intent=IntentEnum.GOVT_SCHEME_ELIGIBILITY.value,
            entity_updates={"scheme": top_scheme_name, "state": effective_state},
            db=db,
        )
        response_obj = RAGSearchResponse(
            query=user_query,
            answer=llm_answer,
            retrieved_chunks=retrieved_chunks,
            conversation_id=resolved_conv_id,
            contextualized_query=search_query if was_rewritten else None,
        )
        cache_service.set(
            namespace="rag",
            key=query_hash,
            value=response_obj.model_dump(),
            ttl=settings.VALKEY_RAG_TTL_SECONDS
        )
        return response_obj
