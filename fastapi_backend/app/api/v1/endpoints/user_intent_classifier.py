from fastapi import Query
import logging
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Dict, Any

from app.db.session import get_session
from app.schemas.user_intent_classifier import (
    IntentRequest, IntentResponse, IntentEnum, ExtractedSlots
)
from app.services.laya_service import laya_service
from app.services.telemetry_service import telemetry_service
from app.services.conversation_memory_service import conversation_memory_service
from app.services.healthcare_schemes_service import HealthCareSchemesService
from app.services.govt_healthcare_facility_service import GovtHealthcareFacilityService
from app.services.jan_aushadhi_kendra_service import jan_aushadhi_kendra_service
from app.services.geo_pharma_service import geo_pharma_service
from app.services.facility_subrouter_service import facility_subrouter_service
from app.services.translation_service import translation_service as shared_translation_service
from app.utils.language import detect_indic_language, INDIC_LANGUAGE_TAGS
from app.utils.guardrails import check_pre_llm_guardrails

logger = logging.getLogger(__name__)

router = APIRouter()

# Instantiate services
schemes_service = HealthCareSchemesService
facility_service = GovtHealthcareFacilityService()
translation_service = shared_translation_service

ISO_TO_FLORES = {
    "en": "eng_Latn", "english": "eng_Latn",
    "hi": "hin_Deva", "hindi": "hin_Deva",
    "mr": "mar_Deva", "marathi": "mar_Deva",
    "bn": "ben_Beng", "bengali": "ben_Beng",
    "ta": "tam_Taml", "tamil": "tam_Taml",
    "te": "tel_Telu", "telugu": "tel_Telu",
    "kn": "kan_Knda", "kannada": "kan_Knda",
    "ml": "mal_Mlym", "malayalam": "mal_Mlym",
    "gu": "guj_Gujr", "gujarati": "guj_Gujr",
    "pa": "pan_Guru", "punjabi": "pan_Guru",
    "or": "ory_Orya", "odia": "ory_Orya",
    "as": "asm_Beng", "assamese": "asm_Beng",
    "ur": "urd_Arab", "urdu": "urd_Arab",
    "ne": "npi_Deva", "nepali": "npi_Deva",
}

def _resolve_flores_lang(lang_code: str | None) -> str:
    if not lang_code:
        return "eng_Latn"
    clean = lang_code.strip()
    if clean in INDIC_LANGUAGE_TAGS or clean.endswith("_Latn"):
        return clean
    return ISO_TO_FLORES.get(clean.lower(), "eng_Latn")

@router.post("/classify", response_model=IntentResponse)
async def classify_and_route_user_intent(
    req: IntentRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_session),
    deviceId: str = Query(..., description="Device ID")
):
    query = req.query.strip()
    trace_id = http_request.headers.get("X-Trace-ID") or telemetry_service.generate_trace_id()
    if not query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query string cannot be empty"
        )

    user_context = req.user_context
    ctx_lang = _resolve_flores_lang(user_context.language if user_context else None)
    detected_script_lang = detect_indic_language(query)
    # Prioritize actual Indic script in the query even if app language defaults to English
    effective_src_lang = detected_script_lang if detected_script_lang != "eng_Latn" else ctx_lang
    translated_query = None

    # Step 1: Translation Pre-processing (if non-English)
    if effective_src_lang != "eng_Latn":
        try:
            logger.info(f"Translating user query from '{effective_src_lang}' to 'eng_Latn'")
            translated_query = await translation_service.translate(
                query, src_lang=effective_src_lang, tgt_lang="eng_Latn"
            )
            classification_text = translated_query
        except Exception as e:
            logger.warning(f"Translation failed: {e}. Defaulting to original text for classification.")
            classification_text = query
    else:
        classification_text = query

    # Step 2: Pre-LLM Deterministic Guardrails (#25 emergency_redflag, #29 pediatric_gate)
    pre_hit = check_pre_llm_guardrails(classification_text)
    if pre_hit is not None:
        msg = pre_hit.message
        if effective_src_lang != "eng_Latn":
            try:
                msg = await translation_service.translate(
                    msg, src_lang="eng_Latn", tgt_lang=effective_src_lang, trace_id=trace_id
                )
            except Exception as e:
                logger.warning(f"Guardrail response translation failed for '{effective_src_lang}': {e}")
        return IntentResponse(
            intent=IntentEnum(pre_hit.intent),
            confidence=1.0,
            method="deterministic_guardrail",
            translated_query=translated_query,
            extracted_slots=laya_service.extract_slots(classification_text),
            response_data={
                "message": msg,
                "routing_target": pre_hit.routing_target,
                **pre_hit.extra,
            },
        )

    # Step 2b: Slot Extraction & Laya AI Intent Classification
    extracted_slots = laya_service.extract_slots(classification_text)

    # Merge context hints if provided in request
    if user_context:
        if user_context.state and not extracted_slots.state:
            extracted_slots.state = user_context.state
        if user_context.pincode and not extracted_slots.pincode:
            extracted_slots.pincode = user_context.pincode

    intent, confidence, method = laya_service.classify_intent(classification_text, trace_id=trace_id)

    logger.info(f"Query: '{query}' -> Intent: {intent} (Confidence: {confidence}, Method: {method})")

    # Load active conversation context so follow-ups inherit state & log injected context
    ctx = await conversation_memory_service.get_active_context(
        device_id=deviceId,
        conversation_id=req.conversation_id,
        db=db,
        target_intent=intent.value if hasattr(intent, "value") else str(intent),
    )
    if not extracted_slots.state and ctx["active_entities"].get("state"):
        extracted_slots.state = ctx["active_entities"]["state"]
    logger.info(
        f"[Router | {ctx['device_id']} | {ctx['conversation_id']}]\n"
        f"{conversation_memory_service.format_context_injected(ctx['history'], classification_text)}"
    )

    # Step 3: Execute Target Service API / Orchestration Handler
    response_data: Dict[str, Any] = {}

    try:
        if intent in [IntentEnum.EMERGENCY_CRITICAL]:
            response_data = {
                "message": "EMERGENCY ALERT: For immediate medical emergencies, please call national emergency ambulance service 108 right away.",
                "emergency_contacts": [
                    {"title": "National Ambulance Service", "number": "108"},
                    {"title": "Health Information Helpline", "number": "104"}
                ],
                "routing_target": "H1_EMERGENCY_RED_FLAG_DISPATCHER"
            }

        elif intent in [IntentEnum.GOVT_SCHEME_ELIGIBILITY, IntentEnum.GOVT_SCHEMES_DISCOVERY]:
            state_query = extracted_slots.state or (user_context.state if user_context else None)
            
            schemes_res = await schemes_service.get_schemes_paginated(
                db=db,
                search=classification_text,
                state=state_query,
                page=1,
                limit=5
            )
            
            items = getattr(schemes_res, "items", []) if not isinstance(schemes_res, dict) else schemes_res.get("items", [])
            total = getattr(schemes_res, "total", 0) if not isinstance(schemes_res, dict) else schemes_res.get("total", 0)
            
            response_data = {
                "message": "Found matching government health schemes.",
                "schemes": items,
                "total": total,
                "routing_target": "H2_POSTGRES_SCHEMES_DB"
            }

        elif intent in [IntentEnum.FACILITY_LOCATOR, IntentEnum.FACILITY_DISCOVERY]:
            state_val = extracted_slots.state or (user_context.state if user_context else None)
            pin_val = extracted_slots.pincode or (user_context.pincode if user_context else None)
            sub_intent, sub_conf = facility_subrouter_service.classify_sub_intent(
                classification_text, trace_id=trace_id
            )

            if sub_intent == "JAN_AUSHADHI_KENDRA":
                kendra_res = await jan_aushadhi_kendra_service.search_kendras(
                    session=db,
                    state_name=state_val,
                    pincode=pin_val,
                    page=1,
                    limit=5,
                )
                # If no state/pincode matched or yielded 0, fall back to top Kendras so response is helpful
                if kendra_res.total_count == 0 and (state_val or pin_val):
                    kendra_res = await jan_aushadhi_kendra_service.search_kendras(session=db, page=1, limit=5)
                private_res = await geo_pharma_service.find_nearby_stores(
                    session=db,
                    state=state_val,
                    district=extracted_slots.district or (user_context.district if user_context else None),
                    pincode=pin_val,
                    limit_per_sector=5,
                )
                response_data = {
                    "message": "Found nearby Jan Aushadhi Kendras and private generic pharmacies.",
                    "sub_intent": "JAN_AUSHADHI_KENDRA",
                    "sub_confidence": sub_conf,
                    "kendras": [k.model_dump() for k in kendra_res.kendras],
                    "private_pharmacies": private_res["private_pharmacies"],
                    "total": kendra_res.total_count,
                    "routing_target": "H2_POSTGRES_JAN_AUSHADHI_DB",
                }
            else:
                q_parts = [classification_text]
                if extracted_slots.specialty:
                    q_parts.append(extracted_slots.specialty)
                combined_query = " ".join(q_parts)

                facility_res = await facility_service.search_facilities(
                    session=db,
                    query_str=combined_query,
                    state_name=state_val,
                    pincode=pin_val,
                    limit=5,
                )
                response_data = {
                    "message": "Found nearby healthcare facilities.",
                    "sub_intent": "GOVT_HOSPITALS",
                    "sub_confidence": sub_conf,
                    "facilities": getattr(facility_res, "items", []) if not isinstance(facility_res, dict) else facility_res.get("items", []),
                    "total": getattr(facility_res, "total", 0) if not isinstance(facility_res, dict) else facility_res.get("total", 0),
                    "routing_target": "H2_POSTGRES_SPATIAL_FACILITY_DB",
                }

        elif intent in [IntentEnum.MEDICINE_GENERIC_SEARCH]:
            state_val = extracted_slots.state or (user_context.state if user_context else None)
            dist_val = extracted_slots.district or (user_context.district if user_context else None)
            pin_val = extracted_slots.pincode or (user_context.pincode if user_context else None)
            response_data = await geo_pharma_service.handle_medicine_generic_search(
                session=db,
                query=classification_text,
                state=state_val,
                district=dist_val,
                pincode=pin_val,
                use_llm=False,
            )

        elif intent in [IntentEnum.SYMPTOM_TRIAGE_REMEDY, IntentEnum.GENERAL_MEDICAL_QA]:
            response_data = {
                "message": "Directing your question to ICMR RAG & AI Medical Advice Assistant...",
                "routing_target": "H3_ICMR_RAG_QWEN"
            }

        elif intent in [IntentEnum.OUT_OF_SCOPE_GENERAL, IntentEnum.GREETING_CONVERSATIONAL]:
            response_data = {
                "message": "Namaste! I am ArogyaMitra, your AI healthcare assistant for rural India. How can I help you today with finding hospitals, government schemes, medicine information, or symptom guidance?",
                "routing_target": "H5_DIRECT_LIGHT_ENGINE"
            }

    except Exception as e:
        logger.error(f"Error executing target service for intent {intent}: {e}", exc_info=True)
        response_data = {
            "error": "Failed to execute target domain search.",
            "details": str(e)
        }

    # Step 4: Translate router message back to user's language if non-English
    if effective_src_lang != "eng_Latn" and isinstance(response_data.get("message"), str) and response_data["message"].strip():
        try:
            response_data["message"] = await translation_service.translate(
                response_data["message"],
                src_lang="eng_Latn",
                tgt_lang=effective_src_lang,
                trace_id=trace_id,
            )
        except Exception as e:
            logger.warning(f"Response translation failed for '{effective_src_lang}': {e}")

    # Persist lightweight turn metadata for non-LLM direct intents (H1, H2, H4, H6)
    intent_val = intent.value if hasattr(intent, "value") else str(intent)
    if intent not in [IntentEnum.SYMPTOM_TRIAGE_REMEDY, IntentEnum.GENERAL_MEDICAL_QA, IntentEnum.GOVT_SCHEME_ELIGIBILITY, IntentEnum.GOVT_SCHEMES_DISCOVERY]:
        await conversation_memory_service.append_turn(
            device_id=deviceId,
            conversation_id=ctx["conversation_id"],
            user_en=classification_text,
            assistant_en=str(response_data.get("message") or ""),
            user_native=query,
            assistant_native=str(response_data.get("message") or ""),
            intent=intent_val,
            entity_updates={"state": extracted_slots.state, "specialty": extracted_slots.specialty},
            db=db,
        )

    return IntentResponse(
        intent=intent,
        confidence=confidence,
        method=method,
        translated_query=translated_query,
        extracted_slots=extracted_slots,
        response_data=response_data
    )
