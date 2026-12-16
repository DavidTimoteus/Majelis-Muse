"""Security middleware & optional scrypt Studio Password lock for Majelis Muse Studio.

- SecurityHeadersMiddleware: nosniff, DENY framing, no-referrer, COOP same-origin
- OriginGuardMiddleware: blocks cross-site browser CSRF on mutating HTTP methods
- Optional Studio Password: OFF by default (tester phase). When enabled, stores
  an scrypt hash in SQLite kv('auth.password_hash') and issues an HMAC-signed
  HttpOnly SameSite=Strict session cookie.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
import urllib.parse
from typing import Final

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app import db

AUTH_KV_KEY: Final[str] = "auth.password_hash"
COOKIE_NAME: Final[str] = "muse_studio_auth"
SESSION_TTL_SECONDS: Final[int] = 7 * 24 * 3600
LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "localhost", "::1"})
PUBLIC_API_PATHS: Final[frozenset[str]] = frozenset({"/api/auth/status", "/api/auth/login", "/api/auth/logout"})
_SIGNING_SECRET: bytes = secrets.token_bytes(32)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, dk_b64 = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        got = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(got, expected)
    except Exception:
        return False


def make_session_cookie() -> str:
    exp = str(int(time.time()) + SESSION_TTL_SECONDS)
    sig = hmac.new(_SIGNING_SECRET, exp.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_session_cookie(raw: str | None) -> bool:
    if not raw or "." not in raw:
        return False
    exp_s, sig = raw.split(".", 1)
    try:
        if int(exp_s) < int(time.time()):
            return False
    except ValueError:
        return False
    expected = hmac.new(_SIGNING_SECRET, exp_s.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def is_lock_enabled() -> bool:
    with db.get_db() as conn:
        return bool(db.kv_get(conn, AUTH_KV_KEY))


def is_origin_allowed(origin: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(origin)
        return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in LOOPBACK_HOSTS
    except Exception:
        return False


class StudioSecurityMiddleware(BaseHTTPMiddleware):
    """Applies security headers, loopback Origin CSRF guard, and optional password gate."""

    async def dispatch(self, request: Request, call_next):
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            origin = request.headers.get("origin")
            if origin and not is_origin_allowed(origin):
                return JSONResponse({"detail": "Origin tidak diizinkan (CSRF guard)."}, status_code=403)

        path = request.url.path
        if path.startswith("/api/") and path not in PUBLIC_API_PATHS and is_lock_enabled():
            if not verify_session_cookie(request.cookies.get(COOKIE_NAME)):
                return JSONResponse({"detail": "Studio terkunci. Masukkan password dulu."}, status_code=401)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        return response
