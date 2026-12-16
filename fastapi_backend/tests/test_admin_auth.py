"""Comprehensive security & integration tests for Admin Password + TOTP 2FA Auth (Issue #50)."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints.admin_auth import router as admin_auth_router
from app.api.v1.endpoints.conversations import router as conversations_router
from app.api.v1.endpoints.evaluations import router as evaluations_router
from app.api.v1.endpoints.observability import router as observability_router
from app.core.config import settings
from app.db.session import get_session
from app.services.admin_auth_service import (
    ADMIN_SESSION_COOKIE_NAME,
    admin_auth_service,
    hash_password,
)


def _build_test_app() -> FastAPI:
    """Create a lightweight FastAPI app mounting admin & protected routers (no heavy ML lifespan)."""
    app = FastAPI()
    app.include_router(admin_auth_router, prefix="/api/v1")
    app.include_router(observability_router, prefix="/api/v1")
    app.include_router(evaluations_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")

    async def _fake_session():
        yield AsyncMock()

    app.dependency_overrides[get_session] = _fake_session
    return app


@pytest.fixture()
def admin_env(monkeypatch):
    password = "SuperSecureAdminPassword!2026"
    secret = pyotp.random_base32()
    monkeypatch.setattr(settings, "ADMIN_PASSWORD_HASH", hash_password(password))
    monkeypatch.setattr(settings, "ADMIN_TOTP_SECRET", secret)
    monkeypatch.setattr(settings, "ADMIN_SESSION_TTL_SECONDS", 900)
    monkeypatch.setattr(settings, "ADMIN_COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "ADMIN_BIND_CLIENT_CONTEXT", True)
    monkeypatch.setattr(settings, "ADMIN_MAX_FAILED_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "ADMIN_LOCKOUT_SECONDS", 900)
    admin_auth_service.reset_state_for_tests()
    yield {"password": password, "secret": secret, "totp": pyotp.TOTP(secret)}
    admin_auth_service.reset_state_for_tests()


@pytest.fixture()
def client():
    app = _build_test_app()
    with TestClient(app) as c:
        yield c


def test_unauthenticated_requests_rejected_401(client, admin_env):
    protected_gets = [
        "/api/v1/admin/auth/me",
        "/api/v1/observability/overview",
        "/api/v1/observability/traces",
        "/api/v1/observability/registry",
        "/api/v1/observability/graph-metrics",
        "/api/v1/evaluations/summary",
        "/api/v1/evaluations/golden-cases",
    ]
    for path in protected_gets:
        resp = client.get(path)
        assert resp.status_code == 401, f"Expected 401 for GET {path}, got {resp.status_code}"

    resp_reset = client.post("/api/v1/conversations/reset")
    assert resp_reset.status_code == 401


def test_fail_closed_when_unconfigured(client, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_PASSWORD_HASH", None)
    monkeypatch.setattr(settings, "ADMIN_TOTP_SECRET", None)
    admin_auth_service.reset_state_for_tests()

    resp = client.post("/api/v1/admin/auth/login", json={"password": "anything", "totp_code": "123456"})
    assert resp.status_code == 503
    assert client.get("/api/v1/observability/overview").status_code == 401


def test_wrong_password_rejected_even_with_valid_totp(client, admin_env):
    code = admin_env["totp"].now()
    resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": "wrong-password", "totp_code": code},
    )
    assert resp.status_code == 401
    assert ADMIN_SESSION_COOKIE_NAME not in resp.cookies


def test_wrong_totp_rejected_even_with_valid_password(client, admin_env):
    code = admin_env["totp"].now()
    wrong_code = "000000" if code != "000000" else "999999"
    resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": wrong_code},
    )
    assert resp.status_code == 401
    assert ADMIN_SESSION_COOKIE_NAME not in resp.cookies


def test_valid_login_sets_httponly_samesite_cookie_and_allows_protected_routes(client, admin_env):
    code = admin_env["totp"].now()
    resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code, "fingerprint": "fp-abc-123"},
        headers={"User-Agent": "TestBrowser/1.0", "X-Client-Fingerprint": "fp-abc-123"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["authenticated"] is True
    assert body["ttl_seconds"] > 0

    set_cookie = resp.headers.get("set-cookie", "")
    assert f"{ADMIN_SESSION_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie.lower() or "samesite=strict" in set_cookie.lower()
    assert "Max-Age=900" in set_cookie

    headers = {"User-Agent": "TestBrowser/1.0", "X-Client-Fingerprint": "fp-abc-123"}
    assert client.get("/api/v1/admin/auth/me", headers=headers).status_code == 200
    assert client.get("/api/v1/observability/overview", headers=headers).status_code == 200
    assert client.get("/api/v1/evaluations/golden-cases", headers=headers).status_code == 200

    with patch(
        "app.api.v1.endpoints.conversations.conversation_memory_service.reset_conversation",
        new=AsyncMock(return_value="conv-123"),
    ):
        reset_resp = client.post("/api/v1/conversations/reset", headers=headers)
        assert reset_resp.status_code == 200
        assert reset_resp.json()["status"] == "reset"


def test_totp_replay_same_window_blocked(client, admin_env):
    code = admin_env["totp"].now()
    first = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code},
    )
    assert first.status_code == 200

    replay = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code},
    )
    assert replay.status_code == 401


def test_session_client_binding_blocks_mismatched_ua_or_fingerprint(client, admin_env):
    code = admin_env["totp"].now()
    login_resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code, "fingerprint": "fp-original"},
        headers={"User-Agent": "LaptopBrowser/1.0"},
    )
    assert login_resp.status_code == 200
    sid = login_resp.cookies.get(ADMIN_SESSION_COOKIE_NAME)

    # Mismatched fingerprint
    bad_fp = client.get(
        "/api/v1/admin/auth/me",
        headers={"User-Agent": "LaptopBrowser/1.0", "X-Client-Fingerprint": "fp-attacker"},
        cookies={ADMIN_SESSION_COOKIE_NAME: sid},
    )
    assert bad_fp.status_code == 401


def test_session_ua_mismatch_invalidates_session(client, admin_env):
    code = admin_env["totp"].now()
    login_resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code},
        headers={"User-Agent": "LaptopBrowser/1.0"},
    )
    assert login_resp.status_code == 200
    sid = login_resp.cookies.get(ADMIN_SESSION_COOKIE_NAME)

    bad_ua = client.get(
        "/api/v1/admin/auth/me",
        headers={"User-Agent": "AttackerCurl/8.0"},
        cookies={ADMIN_SESSION_COOKIE_NAME: sid},
    )
    assert bad_ua.status_code == 401

    # Session was invalidated on mismatch, so even original UA is now rejected
    retry_orig = client.get(
        "/api/v1/admin/auth/me",
        headers={"User-Agent": "LaptopBrowser/1.0"},
        cookies={ADMIN_SESSION_COOKIE_NAME: sid},
    )
    assert retry_orig.status_code == 401


def test_session_expiry_returns_401(client, admin_env):
    code = admin_env["totp"].now()
    login_resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code},
        headers={"User-Agent": "LaptopBrowser/1.0"},
    )
    assert login_resp.status_code == 200
    sid = login_resp.cookies.get(ADMIN_SESSION_COOKIE_NAME)

    # Force session expiry
    admin_auth_service._sessions[sid].expires_at = time.time() - 10
    assert client.get("/api/v1/admin/auth/me", headers={"User-Agent": "LaptopBrowser/1.0"}).status_code == 401


def test_logout_invalidates_session_and_clears_cookie(client, admin_env):
    code = admin_env["totp"].now()
    headers = {"User-Agent": "LaptopBrowser/1.0"}
    login_resp = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": code},
        headers=headers,
    )
    assert login_resp.status_code == 200
    sid = login_resp.cookies.get(ADMIN_SESSION_COOKIE_NAME)

    logout_resp = client.post("/api/v1/admin/auth/logout", headers=headers)
    assert logout_resp.status_code == 200
    assert logout_resp.json()["authenticated"] is False

    # Reusing the old session token must fail with 401
    assert client.get("/api/v1/admin/auth/me", headers=headers, cookies={ADMIN_SESSION_COOKIE_NAME: sid}).status_code == 401


def test_rate_limiting_blocks_brute_force_with_429(client, admin_env):
    for _ in range(5):
        resp = client.post(
            "/api/v1/admin/auth/login",
            json={"password": "wrong", "totp_code": "000000"},
            headers={"X-Forwarded-For": "203.0.113.55"},
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/api/v1/admin/auth/login",
        json={"password": admin_env["password"], "totp_code": admin_env["totp"].now()},
        headers={"X-Forwarded-For": "203.0.113.55"},
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers
