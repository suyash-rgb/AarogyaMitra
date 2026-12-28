"""Evaluation Metrics Router (Issue #21): Behavioral Compliance & RAG Quality."""

from typing import Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.admin_auth import require_admin_session
from app.db.session import get_session
from app.schemas.evaluation import EvalScoreRequest, EvalSampleResult, RunSuiteRequest
from app.services.evaluation_service import GOLDEN_SUITE, evaluation_service

router = APIRouter(
    prefix="/evaluations",
    tags=["Evaluation Metrics"],
    dependencies=[Depends(require_admin_session)],
)


@router.get("/summary")
async def get_evaluation_summary(limit: int = Query(100, ge=1, le=500)):
    """Aggregate FCR, Word Budget, Red-Flag, OTC Safety, RAG Faithfulness/Relevancy, MRR & Training metrics."""
    return evaluation_service.get_summary(limit=limit)


@router.get("/runs")
async def get_evaluated_runs(
    limit: int = Query(50, ge=1, le=200),
    intent: Optional[str] = Query(None, description="Filter by target_intent"),
):
    """Per-request behavioral + lightweight RAG evaluation breakdown from llm_evaluations.jsonl."""
    runs = evaluation_service.get_evaluated_runs(limit=limit, intent=intent)
    return {"count": len(runs), "runs": runs}


@router.post("/score", response_model=EvalSampleResult)
async def score_single_interaction(req: EvalScoreRequest):
    """Score a single (query, response, intent, context) pair on demand."""
    return evaluation_service.score_single(
        query=req.query,
        response=req.response,
        target_intent=req.target_intent,
        context=req.context,
    )


@router.post("/run-suite")
async def run_golden_evaluation_suite(
    req: RunSuiteRequest,
    db: AsyncSession = Depends(get_session),
):
    """Execute the curated Golden Suite benchmark (dry-run fast check or live Qwen+RAG)."""
    return await evaluation_service.run_golden_suite(
        db=db,
        run_live_llm=req.run_live_llm,
        suite_name=req.suite_name,
    )


@router.get("/suite-history")
async def get_evaluation_suite_history(limit: int = Query(20, ge=1, le=100)):
    """Historical benchmark runs for comparing prompt/model iterations over time."""
    history = evaluation_service.get_suite_history(limit=limit)
    return {"count": len(history), "history": history}


@router.get("/golden-cases")
async def list_golden_cases():
    """Return the configured Golden Suite test cases."""
    return {"count": len(GOLDEN_SUITE), "cases": GOLDEN_SUITE}
