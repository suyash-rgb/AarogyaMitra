from typing import List, Dict, Optional
from pathlib import Path
from qdrant_client import QdrantClient
from qdrant_client.http import models
from fastembed import TextEmbedding
import re
import logging

from app.services.telemetry_service import telemetry_service

logger = logging.getLogger(__name__)

class FederatedRAGService:
    RED_FLAG_PATTERN = re.compile(
        r"\b("
        r"chest\s*pain|heart\s*attack|breathless|difficulty\s*breathing|unconscious|"
        r"high\s*fever.*chills|chills.*fever|malaria|severe\s*vomiting|persistent\s*vomiting|"
        r"pediatric\s*diarrhea|child.*diarrhea|infant.*diarrhea|dehydration|"
        r"heavy\s*bleeding|snake\s*bite|poison|convuls|seizure"
        r")\b",
        re.IGNORECASE
    )
    _instance: Optional["FederatedRAGService"] = None
    _client: Optional[QdrantClient] = None
    _embed_model: Optional[TextEmbedding] = None

    def __init__(self, storage_path: Optional[str] = None):
        if storage_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            storage_path = str(base_dir / "data" / "qdrant_storage")
        
        self.storage_path = storage_path

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            self._client = QdrantClient(path=self.storage_path)
        return self._client

    @property
    def embed_model(self) -> TextEmbedding:
        if self._embed_model is None:
            self._embed_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        return self._embed_model

    def retrieve(
        self,
        query: str,
        collection_name: str,
        user_state: Optional[str] = "ALL",
        limit: int = 4,
        trace_id: Optional[str] = None
    ) -> List[Dict]:
        meta = {"collection": collection_name, "user_state": user_state, "limit": limit, "query_len": len(query)}

        with telemetry_service.span("qdrant_vector_retrieval", trace_id=trace_id, meta=meta) as span:
            try:
                query_vector = list(self.embed_model.embed([query]))[0].tolist()

                state_code_filter = (user_state or "ALL").upper().strip()
                must_not_conditions = []
                is_red_flag = bool(
                    collection_name == "clinical_triage_kb" and self.RED_FLAG_PATTERN.search(query)
                )
                if is_red_flag:
                    # Hard fallback to clinical/allopathic triage: exclude supportive_care herbal chunks
                    must_not_conditions.append(
                        models.FieldCondition(
                            key="metadata.category",
                            match=models.MatchValue(value="supportive_care")
                        )
                    )
                    span.set_meta("red_flag_guardrail_active", True)

                state_filter = models.Filter(
                    should=[
                        models.FieldCondition(
                            key="metadata.state_code",
                            match=models.MatchValue(value="ALL")
                        ),
                        models.FieldCondition(
                            key="metadata.state_code",
                            match=models.MatchValue(value=state_code_filter)
                        )
                    ],
                    must_not=must_not_conditions if must_not_conditions else None
                )

                search_result = self.client.query_points(
                    collection_name=collection_name,
                    query=query_vector,
                    query_filter=state_filter,
                    limit=limit
                ).points

                results = [
                    {
                        "text": p.payload.get("text", ""),
                        "source": p.payload.get("metadata", {}).get("source_file", ""),
                        "scheme": p.payload.get("metadata", {}).get("scheme_name", ""),
                        "jurisdiction": p.payload.get("metadata", {}).get("jurisdiction_level", "CENTRAL"),
                        "state": p.payload.get("metadata", {}).get("state_code", "ALL"),
                        "category": p.payload.get("metadata", {}).get("category"),
                        "score": round(p.score, 4)
                    }
                    for p in search_result
                ]

                span.set_metric("retrieved_count", len(results))
                if results:
                    span.set_metric("top_score", results[0]["score"])
                return results

            except Exception as e:
                logger.error(f"Error querying Qdrant collection '{collection_name}': {e}", exc_info=True)
                span.record_error(e)
                return []

federated_rag_service = FederatedRAGService()
