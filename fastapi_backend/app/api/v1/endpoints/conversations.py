"""Conversations & Context Injection Debug / Inspection API."""

from typing import Optional
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.admin_auth import require_admin_session
from app.db.session import get_session
from app.services.conversation_memory_service import conversation_memory_service

router = APIRouter(prefix="/conversations", tags=["Conversations & Context"])


@router.get("/context-preview")
async def get_context_preview(
    request: Request,
    deviceId: Optional[str] = Query(None, description="Device ID (falls back to X-Device-ID header)"),
    conversation_id: Optional[str] = Query(None, description="Conversation UUID (defaults to per-device active thread)"),
    next_query: Optional[str] = Query(None, description="Optional incoming user query to preview at the bottom"),
    target_intent: Optional[str] = Query(None, description="Optional target intent to simulate topic-shift filtering"),
    format: str = Query("text", pattern="^(text|json)$", description="Response format: 'text' or 'json'"),
    db: AsyncSession = Depends(get_session),
):
    """Return the exact bounded context currently injected for a device/conversation thread.

    Default `format=text` renders plain text for easy log inspection:
        Context Injected -
        User: ...
        Bot: ...
        User: ...
    """
    effective_device_id = (deviceId or request.headers.get("X-Device-ID") or "anonymous-device").strip()
    ctx = await conversation_memory_service.get_active_context(
        device_id=effective_device_id,
        conversation_id=conversation_id,
        db=db,
        target_intent=target_intent,
    )
    formatted_text = conversation_memory_service.format_context_injected(
        history=ctx["history"],
        current_user_query=next_query,
    )

    if format == "json":
        return JSONResponse(
            content={
                "conversation_id": ctx["conversation_id"],
                "device_id": ctx["device_id"],
                "active_intent": ctx["active_intent"],
                "active_entities": ctx["active_entities"],
                "turns_included": len(ctx["history"]) // 2,
                "messages_included": len(ctx["history"]),
                "max_turns": conversation_memory_service.max_turns,
                "ttl_seconds_remaining": ctx["ttl_seconds_remaining"],
                "context_text": formatted_text,
                "history": ctx["history"],
            }
        )

    return PlainTextResponse(content=formatted_text)


@router.post("/reset", dependencies=[Depends(require_admin_session)])
async def reset_conversation_context(
    request: Request,
    deviceId: Optional[str] = Query(None, description="Device ID"),
    conversation_id: Optional[str] = Query(None, description="Conversation UUID to reset"),
    db: AsyncSession = Depends(get_session),
):
    """Clear the active 1-hour in-memory and DB context window (e.g., on 'New Chat')."""
    effective_device_id = (deviceId or request.headers.get("X-Device-ID") or "anonymous-device").strip()
    cleared_id = await conversation_memory_service.reset_conversation(
        device_id=effective_device_id,
        conversation_id=conversation_id,
        db=db,
    )
    return {
        "status": "reset",
        "device_id": effective_device_id,
        "conversation_id": cleared_id,
    }


@router.get("/active")
async def list_active_conversations(db: AsyncSession = Depends(get_session)):
    """List all active (deviceId, conversation_id) sessions within the 1-hour TTL window."""
    sessions = await conversation_memory_service.list_active_sessions(db=db)
    return {
        "active_count": len(sessions),
        "max_turns": conversation_memory_service.max_turns,
        "inactivity_ttl_seconds": conversation_memory_service.inactivity_ttl,
        "sessions": sessions,
    }
