"""Admin Authentication Service: scrypt Password + TOTP 2FA + HttpOnly Server Sessions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import pyotp

from app.core.config import settings

logger = logging.getLogger(__name__)

ADMIN_SESSION_COOKIE_NAME = "admin_session"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    """Hash a plaintext password using stdlib scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(derived).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    try:
        parts = stored_hash.strip().split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4].encode("ascii"))
        expected = base64.b64decode(parts[5].encode("ascii"))
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


def _hash_fingerprint(fingerprint: Optional[str]) -> Optional[str]:
    if not fingerprint or not fingerprint.strip():
        return None
    return hashlib.sha256(fingerprint.strip().encode("utf-8")).hexdigest()


@dataclass
class AdminSession:
    session_id: str
    ip: str
    user_agent: str
    fingerprint_hash: Optional[str]
    created_at: float
    expires_at: float


class AdminAuthService:
    """In-memory server-side admin session store with brute-force rate limiting and TOTP replay protection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: Dict[str, AdminSession] = {}
        self._failed_attempts: Dict[str, list[float]] = {}
        self._last_used_totp_step: Optional[int] = None

    def is_configured(self) -> bool:
        return bool(
            (settings.ADMIN_PASSWORD_HASH or "").strip()
            and (settings.ADMIN_TOTP_SECRET or "").strip()
        )

    def _prune_expired_locked(self, now: float) -> None:
        expired = [sid for sid, sess in self._sessions.items() if sess.expires_at <= now]
        for sid in expired:
            del self._sessions[sid]

    def check_rate_limit(self, client_ip: str) -> Tuple[bool, int]:
        """Return (is_allowed, retry_after_seconds)."""
        now = time.time()
        window = settings.ADMIN_LOCKOUT_SECONDS
        max_attempts = settings.ADMIN_MAX_FAILED_ATTEMPTS
        with self._lock:
            attempts = [ts for ts in self._failed_attempts.get(client_ip, []) if now - ts < window]
            self._failed_attempts[client_ip] = attempts
            if len(attempts) >= max_attempts:
                retry_after = max(1, int(window - (now - attempts[0])))
                return False, retry_after
            return True, 0

    def record_failed_attempt(self, client_ip: str) -> None:
        now = time.time()
        window = settings.ADMIN_LOCKOUT_SECONDS
        with self._lock:
            attempts = [ts for ts in self._failed_attempts.get(client_ip, []) if now - ts < window]
            attempts.append(now)
            self._failed_attempts[client_ip] = attempts

    def clear_failed_attempts(self, client_ip: str) -> None:
        with self._lock:
            self._failed_attempts.pop(client_ip, None)

    def verify_credentials(self, password: str, totp_code: str) -> bool:
        """Verify admin password + 6-digit TOTP code with replay protection."""
        if not self.is_configured():
            return False
        pw_ok = verify_password(password, settings.ADMIN_PASSWORD_HASH or "")
        code_clean = (totp_code or "").strip().replace(" ", "")
        if not code_clean.isdigit() or len(code_clean) != 6:
            return False

        secret = (settings.ADMIN_TOTP_SECRET or "").strip()
        totp = pyotp.TOTP(secret)
        now = time.time()
        matched_step: Optional[int] = None
        for offset in (-1, 0, 1):
            ts = now + (offset * totp.interval)
            if hmac.compare_digest(totp.at(ts), code_clean):
                matched_step = int(ts // totp.interval)
                break

        if matched_step is None or not pw_ok:
            return False

        with self._lock:
            if self._last_used_totp_step is not None and matched_step <= self._last_used_totp_step:
                logger.warning("Blocked TOTP replay attempt for step %s", matched_step)
                return False
            self._last_used_totp_step = matched_step

        return True

    def create_session(
        self,
        ip: str,
        user_agent: str,
        fingerprint: Optional[str] = None,
    ) -> AdminSession:
        now = time.time()
        ttl = max(60, int(settings.ADMIN_SESSION_TTL_SECONDS))
        session_id = secrets.token_urlsafe(32)
        sess = AdminSession(
            session_id=session_id,
            ip=ip,
            user_agent=user_agent,
            fingerprint_hash=_hash_fingerprint(fingerprint),
            created_at=now,
            expires_at=now + ttl,
        )
        with self._lock:
            self._prune_expired_locked(now)
            self._sessions[session_id] = sess
        return sess

    def validate_session(
        self,
        session_id: Optional[str],
        user_agent: str,
        fingerprint: Optional[str] = None,
        refresh: bool = True,
    ) -> Optional[AdminSession]:
        if not session_id or not self.is_configured():
            return None
        now = time.time()
        with self._lock:
            self._prune_expired_locked(now)
            sess = self._sessions.get(session_id)
            if not sess:
                return None

            if settings.ADMIN_BIND_CLIENT_CONTEXT:
                if sess.user_agent != user_agent:
                    logger.warning("Admin session rejected: User-Agent mismatch")
                    del self._sessions[session_id]
                    return None
                if sess.fingerprint_hash is not None:
                    req_fp_hash = _hash_fingerprint(fingerprint)
                    if not req_fp_hash or not hmac.compare_digest(sess.fingerprint_hash, req_fp_hash):
                        logger.warning("Admin session rejected: Client fingerprint mismatch")
                        del self._sessions[session_id]
                        return None

            if refresh:
                sess.expires_at = now + max(60, int(settings.ADMIN_SESSION_TTL_SECONDS))
            return sess

    def invalidate_session(self, session_id: Optional[str]) -> bool:
        if not session_id:
            return False
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def reset_state_for_tests(self) -> None:
        """Clear in-memory sessions, rate limits, and TOTP replay state (for unit tests)."""
        with self._lock:
            self._sessions.clear()
            self._failed_attempts.clear()
            self._last_used_totp_step = None


admin_auth_service = AdminAuthService()
