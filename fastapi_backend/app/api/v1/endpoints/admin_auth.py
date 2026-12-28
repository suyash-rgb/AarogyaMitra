"""Admin Authentication Endpoints (Password + TOTP 2FA + HttpOnly Cookie Sessions)."""

from __future__ import annotations

import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.admin_auth_service import (
    ADMIN_SESSION_COOKIE_NAME,
    AdminSession,
    admin_auth_service,
)

router = APIRouter(prefix="/admin/auth", tags=["Admin Auth"])


class AdminLoginRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)
    totp_code: str = Field(..., min_length=6, max_length=12)
    fingerprint: Optional[str] = Field(default=None, max_length=256)


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _set_session_cookie(response: Response, session_id: str) -> None:
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        samesite="strict",
        secure=settings.ADMIN_COOKIE_SECURE,
        max_age=max(60, int(settings.ADMIN_SESSION_TTL_SECONDS)),
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.ADMIN_COOKIE_SECURE,
    )


async def require_admin_session(request: Request, response: Response) -> AdminSession:
    """FastAPI dependency that enforces a valid HttpOnly admin_session cookie."""
    session_id = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    user_agent = request.headers.get("User-Agent", "")
    fingerprint = request.headers.get("X-Client-Fingerprint")

    session = admin_auth_service.validate_session(
        session_id=session_id,
        user_agent=user_agent,
        fingerprint=fingerprint,
        refresh=True,
    )
    if not session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required.",
        )

    _set_session_cookie(response, session.session_id)
    return session


@router.post("/login")
async def admin_login(payload: AdminLoginRequest, request: Request, response: Response):
    """Authenticate admin using Password + 6-digit TOTP and issue an HttpOnly session cookie."""
    if not admin_auth_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin authentication is not configured on the server.",
        )

    client_ip = _get_client_ip(request)
    allowed, retry_after = admin_auth_service.check_rate_limit(client_ip)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed login attempts. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    if not admin_auth_service.verify_credentials(payload.password, payload.totp_code):
        admin_auth_service.record_failed_attempt(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin credentials.",
        )

    admin_auth_service.clear_failed_attempts(client_ip)
    user_agent = request.headers.get("User-Agent", "")
    fingerprint = payload.fingerprint or request.headers.get("X-Client-Fingerprint")
    session = admin_auth_service.create_session(
        ip=client_ip,
        user_agent=user_agent,
        fingerprint=fingerprint,
    )
    _set_session_cookie(response, session.session_id)

    return {
        "authenticated": True,
        "expires_at": int(session.expires_at),
        "ttl_seconds": max(0, int(session.expires_at - time.time())),
    }


@router.post("/logout")
async def admin_logout(request: Request, response: Response):
    """Invalidate the current admin session and clear the HttpOnly cookie."""
    session_id = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    admin_auth_service.invalidate_session(session_id)
    _clear_session_cookie(response)
    return {"authenticated": False, "message": "Logged out"}


@router.get("/me")
async def admin_me(session: AdminSession = Depends(require_admin_session)):
    """Check whether the current admin session is valid."""
    return {
        "authenticated": True,
        "expires_at": int(session.expires_at),
        "ttl_seconds": max(0, int(session.expires_at - time.time())),
    }
