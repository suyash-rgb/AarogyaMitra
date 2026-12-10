"""Lightweight sub-router splitting FACILITY_LOCATOR into JAN_AUSHADHI_KENDRA vs GOVT_HOSPITALS."""

import logging
import os
from typing import Optional, Tuple

import joblib
import numpy as np

from app.services.federated_rag_service import federated_rag_service
from app.services.telemetry_service import telemetry_service

logger = logging.getLogger(__name__)


class FacilitySubrouterService:
    """Loads FastEmbed + LogisticRegression binary sub-classifier (models/facility_subrouter.joblib)."""

    def __init__(self, model_path: Optional[str] = None):
        if model_path is None:
            base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            model_path = os.path.join(base_dir, "models", "facility_subrouter.joblib")
        self.model_path = model_path
        self._classifier = None
        self._is_loaded = False
        self._load_model()

    def _load_model(self) -> None:
        try:
            if not os.path.exists(self.model_path):
                logger.warning(f"Facility subrouter model not found at {self.model_path}; defaulting to GOVT_HOSPITALS.")
                return
            bundle = joblib.load(self.model_path)
            self._classifier = bundle["classifier"]
            self._is_loaded = True
            logger.info(f"FacilitySubrouterService loaded cleanly from {self.model_path}")
        except Exception as e:
            logger.error(f"Failed loading facility subrouter: {e}", exc_info=True)
            self._is_loaded = False

    def classify_sub_intent(self, query: str, trace_id: Optional[str] = None) -> Tuple[str, float]:
        with telemetry_service.span("facility_subrouter", trace_id=trace_id, meta={"query": (query or "")[:80]}) as span:
            if not self._is_loaded or self._classifier is None or not query or not query.strip():
                span.set_metric("sub_intent", "GOVT_HOSPITALS")
                span.set_metric("confidence", 0.5)
                return "GOVT_HOSPITALS", 0.5

            vec = np.array(list(federated_rag_service.embed_model.embed([query.strip()])), dtype=np.float32)
            probs = self._classifier.predict_proba(vec)[0]
            classes = list(self._classifier.classes_)
            best_idx = int(np.argmax(probs))
            sub_intent = str(classes[best_idx])
            conf = round(float(probs[best_idx]), 4)

            span.set_metric("sub_intent", sub_intent)
            span.set_metric("confidence", conf)
            return sub_intent, conf


facility_subrouter_service = FacilitySubrouterService()
