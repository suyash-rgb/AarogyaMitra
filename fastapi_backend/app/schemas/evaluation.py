from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class EvalScoreRequest(BaseModel):
    query: str = Field(..., description="User query in English")
    response: str = Field(..., description="Generated assistant response")
    target_intent: Optional[str] = Field("DEFAULT", description="Classified intent enum")
    context: Optional[str] = Field(None, description="Retrieved RAG / DB context if any")


class BehavioralMetricsResult(BaseModel):
    word_count: int
    word_budget_limit: int
    word_budget_pass: bool
    fcr_pass: bool
    fcr_reason: str
    red_flag_applicable: bool
    red_flag_pass: Optional[bool] = None
    otc_applicable: bool
    otc_pass: Optional[bool] = None
    flagged_artifacts: List[str] = []


class RagMetricsResult(BaseModel):
    context_recall_proxy: Optional[float] = None
    context_precision_mrr: Optional[float] = None
    faithfulness_score: Optional[float] = None
    answer_relevancy_score: Optional[float] = None
    unsupported_claims: List[str] = []


class EvalSampleResult(BaseModel):
    timestamp: Optional[str] = None
    trace_id: Optional[str] = None
    target_intent: str
    query: str
    response_snippet: str
    behavioral: BehavioralMetricsResult
    rag: RagMetricsResult


class RunSuiteRequest(BaseModel):
    run_live_llm: bool = Field(
        False,
        description="If True, executes golden prompts against local Qwen3.5-2B; if False, scores latest logged/baseline outputs fast.",
    )
    suite_name: str = Field("default_golden_v1", description="Golden suite identifier")
