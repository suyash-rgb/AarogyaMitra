import time
import logging
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.llm import LLMQueryRequest, LLMQueryResponse
from app.services.conversation_memory_service import conversation_memory_service
from app.services.llm_service import get_llm_service
from app.services.telemetry_service import telemetry_service
from app.services.translation_service import translation_service
from app.utils.language import detect_indic_language

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/llm", tags=["LLM Inference Service"])


@router.post("/query", response_model=LLMQueryResponse)
async def query_llm(
    request: LLMQueryRequest,
    http_request: Request,
    deviceId: Optional[str] = Query(None, description="Device ID"),
    db: AsyncSession = Depends(get_session),
):
    """
    Orchestrated Translate-Inference-Translate Pipeline with Bounded Context Injection:
    1. Load active in-memory/DB history (last 4 turns within 1h inactivity TTL).
    2. IndicLID + CTranslate2 NLLB: Detect language and translate input -> English.
    3. AarogyaMitra Qwen 3.5 2B: Execute clinical reasoning with bounded multi-turn history.
    4. CTranslate2 NLLB: Translate English reasoning back to detected Indic language.
    5. Append turn to per-device conversation memory.
    """
    start_total_time = time.time()
    raw_prompt = request.prompt.strip()
    effective_device_id = (deviceId or http_request.headers.get("X-Device-ID") or "anonymous-device").strip()
    trace_id = http_request.headers.get("X-Trace-ID") or telemetry_service.generate_trace_id()

    if not raw_prompt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Prompt text cannot be empty."
        )

    try:
        # Step 1: IndicLID (Language Identification)
        detected_lang = request.src_lang or detect_indic_language(raw_prompt)
        logger.info(f"Pipeline Step 1 (IndicLID): Detected language '{detected_lang}'")

        # Step 2: CTranslate2 NLLB (Indic -> English)
        if detected_lang != "eng_Latn":
            logger.info(f"Pipeline Step 2 (IndicTrans2): Translating prompt '{detected_lang}' -> 'eng_Latn'")
            english_prompt = await translation_service.translate(
                text=raw_prompt,
                src_lang=detected_lang,
                tgt_lang="eng_Latn",
                trace_id=trace_id,
            )
        else:
            english_prompt = raw_prompt

        logger.info(f"English reasoning prompt: '{english_prompt}'")

        # Load bounded conversation context (last 4 turns, 1-hour inactivity window)
        ctx = await conversation_memory_service.get_active_context(
            device_id=effective_device_id,
            conversation_id=request.conversation_id,
            db=db,
            target_intent=request.target_intent,
        )
        history = ctx["history"]
        context_log = conversation_memory_service.format_context_injected(history, english_prompt)
        logger.info(f"[{effective_device_id} | {ctx['conversation_id']}]\n{context_log}")

        # Step 3: AarogyaMitra Qwen 3.5 2B (Clinical Reasoning in English with bounded history)
        logger.info("Pipeline Step 3 (Qwen 3.5 2B): Executing clinical reasoning in English...")
        llm_service = get_llm_service()
        llm_result = llm_service.generate_response(
            trace_id=trace_id,
            prompt=english_prompt,
            system_prompt=request.system_prompt,
            target_intent=request.target_intent,
            history=history,
            max_tokens=request.max_tokens or 512,
            temperature=request.temperature or 0.7,
            top_p=request.top_p or 0.9,
            repeat_penalty=request.repeat_penalty or 1.15
        )

        english_response = llm_result["response"]

        # Step 4: CTranslate2 NLLB (English -> Detected Indic Language)
        if detected_lang != "eng_Latn":
            logger.info(f"Pipeline Step 4 (IndicTrans2): Translating response 'eng_Latn' -> '{detected_lang}'")
            final_response = await translation_service.translate(
                text=english_response,
                src_lang="eng_Latn",
                tgt_lang=detected_lang,
                trace_id=trace_id,
            )
        else:
            final_response = english_response

        # Step 5: Persist turn into in-memory window (+ DB if available)
        resolved_conv_id = await conversation_memory_service.append_turn(
            device_id=effective_device_id,
            conversation_id=ctx["conversation_id"],
            user_en=english_prompt,
            assistant_en=english_response,
            user_native=raw_prompt,
            assistant_native=final_response,
            intent=request.target_intent,
            db=db,
        )

        total_elapsed = round(time.time() - start_total_time, 3)
        logger.info(f"Pipeline Completed in {total_elapsed}s for language '{detected_lang}'")

        return LLMQueryResponse(
            response=final_response,
            detected_language=detected_lang,
            translated_prompt=english_prompt if detected_lang != "eng_Latn" else None,
            english_response=english_response if detected_lang != "eng_Latn" else None,
            execution_time_sec=total_elapsed,
            usage=llm_result.get("usage"),
            model_name=llm_result["model_name"],
            conversation_id=resolved_conv_id,
        )

    except FileNotFoundError as fnf:
        logger.error(f"Model file not found: {fnf}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Fine-tuned model file unavailable: {fnf}"
        )
    except Exception as e:
        logger.error(f"Error during Orchestrated LLM Pipeline: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"LLM Orchestrated Pipeline error: {str(e)}"
        )
