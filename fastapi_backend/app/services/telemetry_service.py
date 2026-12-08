import os
import time
import json
import uuid
import threading
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)

class TelemetrySpan:
    def __init__(self, telemetry_service: 'TelemetryService', node_name: str, trace_id: Optional[str] = None, meta: Optional[Dict[str, Any]] = None):
        self.telemetry = telemetry_service
        self.node_name = node_name
        self.trace_id = trace_id or telemetry_service.generate_trace_id()
        self.meta = meta or {}
        self.metrics: Dict[str, Any] = {}
        self.ttft_ms: Optional[float] = None
        self.status = "SUCCESS"
        self.error: Optional[str] = None
        self.start_perf = 0.0
        self.start_time = 0.0

    def set_metric(self, key: str, value: Any):
        self.metrics[key] = value

    def set_meta(self, key: str, value: Any):
        self.meta[key] = value

    def set_ttft(self, ttft_ms: float):
        self.ttft_ms = round(float(ttft_ms), 2)

    def record_error(self, err: Any):
        self.status = "ERROR"
        self.error = str(err)

    def __enter__(self):
        self.start_perf = time.perf_counter()
        self.start_time = time.time()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        duration_ms = round((time.perf_counter() - self.start_perf) * 1000, 2)
        if exc_val is not None:
            self.status = "ERROR"
            self.error = str(exc_val)

        start_iso = datetime.utcnow().isoformat() + "Z"

        self.telemetry.record_span(
            trace_id=self.trace_id,
            node_name=self.node_name,
            duration_ms=duration_ms,
            ttft_ms=self.ttft_ms,
            status=self.status,
            error=self.error,
            metrics=self.metrics,
            meta=self.meta,
            timestamp=start_iso
        )


class TelemetryService:
    _instance: Optional['TelemetryService'] = None
    _lock = threading.Lock()

    def __init__(self, log_dir: Optional[str] = None):
        if log_dir is None:
            base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            log_dir = os.path.join(base_dir, "logs")
        
        self.log_dir = log_dir
        os.makedirs(self.log_dir, exist_ok=True)
        
        self.jsonl_path = os.path.join(self.log_dir, "pipeline_telemetry.jsonl")
        self.md_path = os.path.join(self.log_dir, "pipeline_telemetry.md")
        self._ensure_md_header()

    def _ensure_md_header(self):
        if not os.path.exists(self.md_path):
            try:
                with open(self.md_path, "w", encoding="utf-8") as f:
                    f.write("# AarogyaMitra Pipeline Telemetry Log\n\n")
                    f.write("| Timestamp | Trace ID | Node | Latency (ms) | TTFT (ms) | Status | Key Metrics | Meta |\n")
                    f.write("| --- | --- | --- | --- | --- | --- | --- | --- |\n")
            except Exception as e:
                logger.error(f"Failed to write telemetry header: {e}")

    @classmethod
    def get_instance(cls, log_dir: Optional[str] = None) -> 'TelemetryService':
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = TelemetryService(log_dir=log_dir)
        return cls._instance

    def generate_trace_id(self) -> str:
        return f"trace_{uuid.uuid4().hex[:12]}"

    def span(self, node_name: str, trace_id: Optional[str] = None, meta: Optional[Dict[str, Any]] = None) -> TelemetrySpan:
        return TelemetrySpan(self, node_name=node_name, trace_id=trace_id, meta=meta)

    def record_span(
        self,
        trace_id: str,
        node_name: str,
        duration_ms: float,
        ttft_ms: Optional[float] = None,
        status: str = "SUCCESS",
        error: Optional[str] = None,
        metrics: Optional[Dict[str, Any]] = None,
        meta: Optional[Dict[str, Any]] = None,
        timestamp: Optional[str] = None
    ):
        ts = timestamp or (datetime.utcnow().isoformat() + "Z")
        metrics_dict = metrics or {}
        meta_dict = meta or {}

        entry = {
            "timestamp": ts,
            "trace_id": trace_id,
            "node_name": node_name,
            "duration_ms": duration_ms,
            "ttft_ms": ttft_ms,
            "status": status,
            "error": error,
            "metrics": metrics_dict,
            "meta": meta_dict
        }

        with self._lock:
            try:
                with open(self.jsonl_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
            except Exception as e:
                logger.error(f"Error writing JSONL telemetry: {e}")

            try:
                metrics_str = json.dumps(metrics_dict) if metrics_dict else "-"
                meta_str = json.dumps(meta_dict) if meta_dict else "-"
                ttft_str = f"{ttft_ms:.1f}" if ttft_ms is not None else "N/A"
                
                with open(self.md_path, "a", encoding="utf-8") as f:
                    f.write(f"| {ts} | `{trace_id}` | `{node_name}` | {duration_ms:.2f} | {ttft_str} | {status} | `{metrics_str}` | `{meta_str}` |\n")
            except Exception as e:
                logger.error(f"Error writing MD telemetry: {e}")

    def get_recent_telemetry(self, limit: int = 50, node_name: Optional[str] = None) -> List[Dict[str, Any]]:
        if not os.path.exists(self.jsonl_path):
            return []
        
        results = []
        try:
            with open(self.jsonl_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
                for line in reversed(lines):
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if node_name and data.get("node_name") != node_name:
                        continue
                    results.append(data)
                    if len(results) >= limit:
                        break
        except Exception as e:
            logger.error(f"Error reading telemetry log: {e}")
        
        return results

    def get_node_performance_summary(self) -> Dict[str, Any]:
        if not os.path.exists(self.jsonl_path):
            return {"total_spans": 0, "nodes": {}}

        nodes: Dict[str, List[Dict[str, Any]]] = {}
        total_spans = 0

        try:
            with open(self.jsonl_path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    node = data.get("node_name", "unknown")
                    if node not in nodes:
                        nodes[node] = []
                    nodes[node].append(data)
                    total_spans += 1
        except Exception as e:
            logger.error(f"Error parsing telemetry for summary: {e}")

        summary_by_node = {}
        for node, span_list in nodes.items():
            durations = [s["duration_ms"] for s in span_list if "duration_ms" in s]
            ttfts = [s["ttft_ms"] for s in span_list if s.get("ttft_ms") is not None]
            errors = sum(1 for s in span_list if s.get("status") == "ERROR")
            
            avg_duration = round(sum(durations) / len(durations), 2) if durations else 0.0
            p95_index = int(len(durations) * 0.95)
            p95_duration = round(sorted(durations)[min(p95_index, len(durations)-1)], 2) if durations else 0.0
            avg_ttft = round(sum(ttfts) / len(ttfts), 2) if ttfts else None

            summary_by_node[node] = {
                "count": len(span_list),
                "avg_duration_ms": avg_duration,
                "p95_duration_ms": p95_duration,
                "min_duration_ms": round(min(durations), 2) if durations else 0.0,
                "max_duration_ms": round(max(durations), 2) if durations else 0.0,
                "avg_ttft_ms": avg_ttft,
                "error_count": errors,
                "error_rate": round(errors / len(span_list), 4) if span_list else 0.0
            }

        return {
            "total_spans": total_spans,
            "nodes": summary_by_node
        }

    NODE_ALIAS_MAP = {
        "voice_stt_recognition": "N3a",
        "full_voice_pipeline": "N3a",
        "indic_lid": "N3b",
        "indic_xlit": "N5",
        "nllb_translation": "N6",
        "laya_intent_classifier": "N7",
        "emergency_dispatch": "H1",
        "facility_db_search": "H2",
        "rag_hybrid_search": "H3",
        "scheme_db_search": "H3",
        "qdrant_vector_retrieval": "H5",
        "direct_light_engine": "H6",
        "conversation_memory": "M1",
        "qwen_llm_generation": "N12",
        "tts_speech_synthesis": "N14",
    }

    def _read_all_spans(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.jsonl_path):
            return []
        spans: List[Dict[str, Any]] = []
        try:
            with open(self.jsonl_path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        spans.append(json.loads(line))
                    except Exception:
                        continue
        except Exception as e:
            logger.error(f"Error reading all spans: {e}")
        return spans

    def _read_llm_evals(self) -> List[Dict[str, Any]]:
        eval_path = os.path.join(self.log_dir, "llm_evaluations.jsonl")
        if not os.path.exists(eval_path):
            return []
        entries: List[Dict[str, Any]] = []
        try:
            with open(eval_path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        entries.append(json.loads(line))
                    except Exception:
                        continue
        except Exception as e:
            logger.error(f"Error reading llm_evaluations.jsonl: {e}")
        return entries

    @staticmethod
    def _parse_iso(ts: Optional[str]) -> Optional[float]:
        if not ts:
            return None
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except Exception:
            return None

    def get_traces(
        self,
        limit: int = 50,
        intent: Optional[str] = None,
        track: Optional[str] = None,
        status: Optional[str] = None,
        lang: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        spans = self._read_all_spans()
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for sp in spans:
            tid = sp.get("trace_id")
            if not tid:
                continue
            grouped.setdefault(tid, []).append(sp)

        traces: List[Dict[str, Any]] = []
        for tid, sp_list in grouped.items():
            # Pick metadata across spans in this trace
            trace_intent = None
            query_snippet = None
            device_id = None
            conversation_id = None
            lang_tag = None
            path_type = "Full LLM"
            has_error = False
            any_cache_hit = False
            has_llm = False
            has_rag = False
            has_bypass = False
            has_vision = False
            total_ms = 0.0

            for s in sp_list:
                meta = s.get("meta") or {}
                metrics = s.get("metrics") or {}
                nname = s.get("node_name", "")
                if s.get("status") == "ERROR":
                    has_error = True
                if metrics.get("cache_hit"):
                    any_cache_hit = True
                if nname == "qwen_llm_generation":
                    has_llm = True
                if nname in ("rag_hybrid_search", "qdrant_vector_retrieval"):
                    has_rag = True
                if nname in ("emergency_dispatch", "direct_light_engine"):
                    has_bypass = True
                if "vision" in nname or "ocr" in nname:
                    has_vision = True

                trace_intent = trace_intent or meta.get("intent") or meta.get("target_intent") or metrics.get("predicted_intent")
                query_snippet = query_snippet or meta.get("query") or meta.get("snippet")
                device_id = device_id or meta.get("device_id")
                conversation_id = conversation_id or meta.get("conversation_id")
                lang_tag = lang_tag or meta.get("lang_tag") or meta.get("src_lang")
                if nname != "full_voice_pipeline":
                    total_ms += float(s.get("duration_ms") or 0.0)

            # Use full_voice_pipeline duration if recorded
            for s in sp_list:
                if s.get("node_name") == "full_voice_pipeline":
                    total_ms = float(s.get("duration_ms") or total_ms)
                    break

            if has_vision:
                path_type = "Vision"
            elif has_bypass and not has_llm:
                path_type = "Direct Bypass"
            elif has_rag:
                path_type = "RAG"
            elif has_llm:
                path_type = "Full LLM"
            else:
                path_type = "Router"

            trace_status = "ERROR" if has_error else ("BYPASSED_LLM" if (has_bypass and not has_llm) else ("CACHE_HIT" if any_cache_hit else "SUCCESS"))
            trace_track = "Track B Vision" if has_vision else "Track A"
            latest_ts = sp_list[-1].get("timestamp", "")

            if intent and (trace_intent or "").upper() != intent.upper():
                continue
            if track and trace_track != track:
                continue
            if status and trace_status != status:
                continue
            if lang and (lang_tag or "").lower() != lang.lower():
                continue
            if search:
                q_low = search.lower()
                hay = f"{tid} {query_snippet or ''} {device_id or ''} {conversation_id or ''} {trace_intent or ''}".lower()
                if q_low not in hay:
                    continue

            traces.append({
                "trace_id": tid,
                "timestamp": latest_ts,
                "query_snippet": query_snippet or "(no query metadata)",
                "intent": trace_intent or "UNKNOWN",
                "track": trace_track,
                "path": path_type,
                "status": trace_status,
                "lang_tag": lang_tag or "eng_Latn",
                "device_id": device_id or "unknown",
                "conversation_id": conversation_id,
                "total_ms": round(total_ms, 2),
                "span_count": len(sp_list),
            })

        traces.sort(key=lambda t: t.get("timestamp") or "", reverse=True)
        return traces[:limit]

    def get_trace_detail(self, trace_id: str) -> Optional[Dict[str, Any]]:
        spans = [s for s in self._read_all_spans() if s.get("trace_id") == trace_id]
        if not spans:
            return None

        # Waterfall offset calculation
        t0 = self._parse_iso(spans[0].get("timestamp"))
        waterfall = []
        node_states: Dict[str, Dict[str, Any]] = {}
        device_id = None
        conversation_id = None
        intent = None
        query = None

        for sp in spans:
            meta = sp.get("meta") or {}
            metrics = sp.get("metrics") or {}
            nname = sp.get("node_name", "")
            ts_val = self._parse_iso(sp.get("timestamp"))
            offset_ms = round(max(0.0, (ts_val - t0) * 1000.0), 2) if (t0 and ts_val) else 0.0

            device_id = device_id or meta.get("device_id")
            conversation_id = conversation_id or meta.get("conversation_id")
            intent = intent or meta.get("intent") or meta.get("target_intent") or metrics.get("predicted_intent")
            query = query or meta.get("query") or meta.get("snippet")

            item = {
                "node_name": nname,
                "graph_node_id": self.NODE_ALIAS_MAP.get(nname),
                "timestamp": sp.get("timestamp"),
                "offset_ms": offset_ms,
                "duration_ms": sp.get("duration_ms", 0.0),
                "ttft_ms": sp.get("ttft_ms"),
                "status": "CACHE_HIT" if metrics.get("cache_hit") else sp.get("status", "SUCCESS"),
                "error": sp.get("error"),
                "metrics": metrics,
                "meta": meta,
            }
            waterfall.append(item)

            gid = self.NODE_ALIAS_MAP.get(nname)
            if gid:
                st = "CACHE_HIT" if metrics.get("cache_hit") else sp.get("status", "SUCCESS")
                node_states[gid] = {
                    "status": st,
                    "duration_ms": sp.get("duration_ms", 0.0),
                    "ttft_ms": sp.get("ttft_ms"),
                    "node_name": nname,
                    "metrics": metrics,
                    "meta": meta,
                }

            # Mark handler node from intent classification if handler didn't emit a dedicated span
            if nname == "laya_intent_classifier":
                intent_map = {
                    "EMERGENCY_CRITICAL": "H1",
                    "FACILITY_LOCATOR": "H2",
                    "GOVT_SCHEME_ELIGIBILITY": "H3",
                    "MEDICINE_GENERIC_SEARCH": "H4",
                    "SYMPTOM_TRIAGE_REMEDY": "H5",
                    "OUT_OF_SCOPE_GENERAL": "H6",
                }
                h_id = intent_map.get(str(metrics.get("predicted_intent") or ""))
                if h_id and h_id not in node_states:
                    node_states[h_id] = {"status": "EXECUTED", "duration_ms": 0.0, "node_name": h_id}

        # Match any llm_evaluations entry by trace_id
        llm_eval = None
        for ev in reversed(self._read_llm_evals()):
            if ev.get("trace_id") == trace_id:
                llm_eval = ev
                break

        return {
            "trace_id": trace_id,
            "device_id": device_id or "unknown",
            "conversation_id": conversation_id,
            "intent": intent or "UNKNOWN",
            "query": query,
            "spans": waterfall,
            "node_states": node_states,
            "llm_evaluation": llm_eval,
        }

    def get_overview_metrics(self) -> Dict[str, Any]:
        traces = self.get_traces(limit=500)
        durations = sorted(t["total_ms"] for t in traces if t["total_ms"] > 0)
        p50 = round(durations[len(durations) // 2], 2) if durations else 0.0
        p95 = round(durations[min(int(len(durations) * 0.95), len(durations) - 1)], 2) if durations else 0.0

        evals = self._read_llm_evals()[-100:]
        tps_vals = [
            round(e["usage"]["completion_tokens"] / e["execution_time_sec"], 2)
            for e in evals
            if e.get("execution_time_sec") and e.get("usage", {}).get("completion_tokens")
        ]
        ttft_vals = [e["ttft_ms"] for e in evals if e.get("ttft_ms") is not None]

        return {
            "total_traces_24h": len(traces),
            "p50_latency_ms": p50,
            "p95_latency_ms": p95,
            "avg_tokens_per_sec": round(sum(tps_vals) / len(tps_vals), 2) if tps_vals else 0.0,
            "avg_ttft_ms": round(sum(ttft_vals) / len(ttft_vals), 2) if ttft_vals else 0.0,
        }

    def get_graph_metrics(self) -> Dict[str, Any]:
        perf = self.get_node_performance_summary()
        graph_nodes: Dict[str, Dict[str, Any]] = {}
        for raw_name, stats in perf.get("nodes", {}).items():
            gid = self.NODE_ALIAS_MAP.get(raw_name, raw_name)
            avg_ms = stats.get("avg_duration_ms", 0.0)
            bucket = "fast" if avg_ms < 40 else ("medium" if avg_ms < 600 else "slow")
            graph_nodes[gid] = {
                "raw_node_name": raw_name,
                **stats,
                "heatmap_bucket": bucket,
            }
        return {
            "total_spans": perf.get("total_spans", 0),
            "nodes": graph_nodes,
        }

telemetry_service = TelemetryService.get_instance()
