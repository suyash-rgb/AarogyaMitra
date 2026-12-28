"""Admin Observability & Pipeline Telemetry Read APIs."""

import os
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.admin_auth import require_admin_session
from app.core.config import settings
from app.core.prompts import SYSTEM_PROMPTS
from app.db.models.health_scheme import HealthScheme
from app.db.models.healthcare_facility import HealthcareFacility
from app.db.models.jan_aushadhi_kendra import JanAushadhiKendra
from app.db.session import get_session
from app.services.cache_service import cache_service
from app.services.federated_rag_service import federated_rag_service
from app.services.laya_service import laya_service
from app.services.telemetry_service import telemetry_service
from app.services.translation_service import translation_service

router = APIRouter(
    prefix="/observability",
    tags=["Observability & Admin"],
    dependencies=[Depends(require_admin_session)],
)


def _get_process_ram_mb() -> Optional[float]:
    try:
        import psutil
        proc = psutil.Process(os.getpid())
        return round(proc.memory_info().rss / (1024 * 1024), 1)
    except Exception:
        return None


@router.get("/overview")
async def get_observability_overview():
    """Top KPI strip metrics: total traces, P50/P95 latency, LLM tok/s, TTFT, and cache hit rates."""
    overview = telemetry_service.get_overview_metrics()
    cache_stats = cache_service.get_stats()
    return {
        **overview,
        "cache": cache_stats,
        "process_ram_mb": _get_process_ram_mb(),
    }


@router.get("/traces")
async def list_traces(
    limit: int = Query(50, ge=1, le=200),
    intent: Optional[str] = Query(None),
    track: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    lang: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
):
    """Filterable trace feed for the Langfuse-style Live Traces table."""
    traces = telemetry_service.get_traces(
        limit=limit,
        intent=intent,
        track=track,
        status=status,
        lang=lang,
        search=search,
    )
    return {"count": len(traces), "traces": traces}


@router.get("/traces/{trace_id}")
async def get_trace_detail(trace_id: str):
    """Detailed waterfall spans, node execution map, and prompt/eval details for one trace."""
    detail = telemetry_service.get_trace_detail(trace_id)
    if not detail:
        raise HTTPException(status_code=404, detail=f"Trace '{trace_id}' not found.")
    return detail


@router.get("/graph-metrics")
async def get_pipeline_graph_metrics():
    """Aggregate per-node latency & heatmap buckets mapped to pipeline node IDs."""
    return telemetry_service.get_graph_metrics()


@router.get("/registry")
async def get_model_and_prompt_registry():
    """Runtime model load status, performance averages, RAM usage, and SYSTEM_PROMPTS templates."""
    overview = telemetry_service.get_overview_metrics()
    perf = telemetry_service.get_node_performance_summary().get("nodes", {})

    qwen_stats = perf.get("qwen_llm_generation", {})
    laya_stats = perf.get("laya_intent_classifier", {})
    nllb_stats = perf.get("nllb_translation", {})

    models = [
        {
            "id": "qwen-3.5-2b",
            "name": "Qwen3.5 2B Instruct",
            "artifact": "Qwen3.5-2B.Q4_K_M.gguf",
            "runtime": f"llama.cpp (CPU • {getattr(settings, 'LLM_N_CTX', 32768)} ctx)",
            "status": "LOADED" if (os.path.exists(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "models", "Qwen3.5-2B.Q4_K_M.gguf"))) else "MISSING",
            "quantization": "Q4_K_M",
            "avg_latency_ms": qwen_stats.get("avg_duration_ms", 0.0),
            "avg_ttft_ms": overview.get("avg_ttft_ms", 0.0),
            "tokens_per_sec": overview.get("avg_tokens_per_sec", 0.0),
        },
        {
            "id": "laya-modernbert",
            "name": "Laya Intent & Slot Router",
            "artifact": "laya/model_quantized.onnx",
            "runtime": "ONNX Runtime CPU",
            "status": "LOADED" if getattr(laya_service, "_is_loaded", False) else "NOT_LOADED",
            "quantization": "INT8 / FP32",
            "avg_latency_ms": laya_stats.get("avg_duration_ms", 0.0),
            "notes": "6-Class + Slot Extractor",
        },
        {
            "id": "ctranslate2-nllb",
            "name": "CTranslate2 NLLB-200",
            "artifact": "nllb-200-distilled-600M (INT8)",
            "runtime": "CTranslate2 CPU",
            "status": "LOADED" if getattr(translation_service, "_translator", None) is not None else "LAZY_UNLOADED",
            "quantization": "INT8",
            "avg_latency_ms": nllb_stats.get("avg_duration_ms", 0.0),
            "notes": "22+ Indic Languages",
        },
        {
            "id": "indiclid-indicxlit",
            "name": "IndicLID + IndicXlit",
            "artifact": "language.py + Sanscript ITRANS",
            "runtime": "CPU Rule + ITRANS",
            "status": "LOADED",
            "quantization": "N/A",
            "avg_latency_ms": 3.0,
        },
        {
            "id": "vision-hybrid",
            "name": "EasyOCR + Gemini 2.0 Flash",
            "artifact": "vision_service.py",
            "runtime": "Local CPU / Cloud VLM",
            "status": "PARTIAL / R&D",
            "quantization": "Hybrid",
        },
    ]

    return {
        "process_ram_mb": _get_process_ram_mb(),
        "models": models,
        "system_prompts": SYSTEM_PROMPTS,
        "context_config": {
            "CONTEXT_MAX_TURNS": getattr(settings, "CONTEXT_MAX_TURNS", 4),
            "CONTEXT_INACTIVITY_TTL_SECONDS": getattr(settings, "CONTEXT_INACTIVITY_TTL_SECONDS", 3600),
            "CONTEXT_MAX_CHARS": getattr(settings, "CONTEXT_MAX_CHARS", 12000),
        },
    }


@router.get("/rag-cache")
async def get_rag_and_cache_analytics(db: AsyncSession = Depends(get_session)):
    """Cache hit ratios, Qdrant collection sizes, Postgres counts, and recent RRF injections."""
    cache_stats = cache_service.get_stats()

    # Postgres counts
    pg_counts: Dict[str, Any] = {}
    try:
        pg_counts["healthcare_facilities"] = (await db.execute(select(func.count(HealthcareFacility.id)))).scalar() or 0
        pg_counts["jan_aushadhi_kendras"] = (await db.execute(select(func.count(JanAushadhiKendra.id)))).scalar() or 0
        pg_counts["health_schemes"] = (await db.execute(select(func.count(HealthScheme.id)))).scalar() or 0
    except Exception as e:
        pg_counts["error"] = str(e)

    # Qdrant collection stats (safe wrapper in case storage lock is held by another worker)
    qdrant_collections: Dict[str, Any] = {}
    for coll in ("schemes_kb", "clinical_triage_kb", "medicines_kb"):
        try:
            info = federated_rag_service.client.get_collection(coll)
            qdrant_collections[coll] = {
                "points_count": info.points_count,
                "status": str(info.status),
            }
        except Exception as e:
            qdrant_collections[coll] = {"points_count": None, "note": str(e)}

    # Recent RRF & Qdrant retrieval telemetry rows
    recent_spans = telemetry_service.get_recent_telemetry(limit=100)
    rag_samples: List[Dict[str, Any]] = []
    for sp in recent_spans:
        if sp.get("node_name") in ("rag_hybrid_search", "qdrant_vector_retrieval"):
            meta = sp.get("meta") or {}
            metrics = sp.get("metrics") or {}
            rag_samples.append({
                "timestamp": sp.get("timestamp"),
                "trace_id": sp.get("trace_id"),
                "query": meta.get("contextualized_query") or meta.get("query"),
                "collection": meta.get("collection"),
                "top_scheme": meta.get("top_scheme"),
                "vector_score": metrics.get("vector_score") or metrics.get("top_score"),
                "rrf_score": metrics.get("rrf_score"),
                "pg_fields_injected": meta.get("pg_fields_injected", []),
                "duration_ms": sp.get("duration_ms"),
            })
            if len(rag_samples) >= 20:
                break

    return {
        "cache": cache_stats,
        "postgres_counts": pg_counts,
        "qdrant_collections": qdrant_collections,
        "recent_rag_samples": rag_samples,
    }
