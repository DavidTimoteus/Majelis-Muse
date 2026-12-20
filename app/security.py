"""Security middleware & scrypt Studio Password lock (required by default).

- SecurityHeadersMiddleware: nosniff, DENY framing, no-referrer, COOP same-origin
- OriginGuardMiddleware: blocks cross-site browser CSRF on mutating HTTP methods
- Studio Password: REQUIRED by default (setup on first run; opt-out only
  via MAJELIS_ALLOW_NO_LOCK=1). Stores an scrypt hash in SQLite
  kv('auth.password_hash') and issues an HMAC-signed HttpOnly
  SameSite=Strict session cookie.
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


LOCK_DISABLED_KV_KEY: Final[str] = "auth.lock_disabled"


def is_lock_explicitly_disabled() -> bool:
    with db.get_db() as conn:
        return db.kv_get(conn, LOCK_DISABLED_KV_KEY, "0") == "1"


def setup_required() -> bool:
    """P0: lock is required by default on first run; opt out only via env or unlocked user."""
    if os.environ.get("MAJELIS_ALLOW_NO_LOCK") == "1":
        return False
    if is_lock_enabled():
        return False
    return not is_lock_explicitly_disabled()
_SIGNING_SECRET: bytes = secrets.token_bytes(32)
_EPOCH_KV_KEY: Final[str] = "auth.session_epoch"
_signing_cache: tuple[str, str, bytes] | None = None
SCRYPT_N: Final[int] = 2**17
_lock_cache: tuple[str, bool] | None = None


def _derive_session_key() -> bytes:
    """Derive a persistent HMAC signing key from secret.key/env + DB session epoch."""
    global _signing_cache
    env_key = os.environ.get("MAJELIS_SECRET_KEY", "").strip()
    key_path = db.DB_FILE.parent / "secret.key"
    master = b""
    key_tag = ""
    if env_key:
        try:
            raw = base64.b64decode(env_key, validate=True)
            if len(raw) == 32:
                master, key_tag = raw, "env"
        except Exception:
            pass
    elif key_path.is_file():
        try:
            raw = key_path.read_bytes()
            if len(raw) == 32:
                master, key_tag = raw, str(key_path)
        except OSError:
            pass
    if not master:
        master, key_tag = _SIGNING_SECRET, "mem"
    with db.get_db() as conn:
        epoch = db.kv_get(conn, _EPOCH_KV_KEY, "1")
    if _signing_cache and _signing_cache[0] == f"{db.DB_FILE}:{key_tag}" and _signing_cache[1] == epoch:
        return _signing_cache[2]
    derived = hmac.new(master, f"majelis-session-cookie:{epoch}".encode("utf-8"), hashlib.sha256).digest()
    _signing_cache = (f"{db.DB_FILE}:{key_tag}", epoch, derived)
    return derived


def rotate_signing_secret() -> None:
    """Revoke every outstanding studio session (password change/disable), surviving restarts."""
    global _SIGNING_SECRET, _signing_cache
    _SIGNING_SECRET = secrets.token_bytes(32)
    _signing_cache = None
    with db.get_db() as conn:
        cur = db.kv_get(conn, _EPOCH_KV_KEY, "1")
        try:
            nxt = str(int(cur) + 1)
        except ValueError:
            nxt = secrets.token_hex(4)
        db.kv_set(conn, _EPOCH_KV_KEY, nxt)


def invalidate_lock_cache() -> None:
    global _lock_cache
    _lock_cache = None


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=8, p=1, dklen=32, maxmem=256 * 1024 * 1024)
    return f"scrypt${SCRYPT_N}$8$1${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def password_needs_rehash(stored: str) -> bool:
    parts = stored.split("$")
    return len(parts) != 6 or parts[0] != "scrypt" or not parts[1].isdigit() or int(parts[1]) < SCRYPT_N


def verify_password(password: str, stored: str) -> bool:
    try:
        parts = stored.split("$")
        if parts[0] != "scrypt":
            return False
        if len(parts) == 6:  # current: scrypt$n$r$p$salt$dk
            n, r, pp = int(parts[1]), int(parts[2]), int(parts[3])
            salt_b64, dk_b64 = parts[4], parts[5]
            if n < 2**14 or n > 2**20 or r > 32 or pp > 16:
                return False
        elif len(parts) == 3:  # legacy v5: scrypt$salt$dk at n=2**14
            n, r, pp = 2**14, 8, 1
            salt_b64, dk_b64 = parts[1], parts[2]
        else:
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        if not (8 <= len(salt) <= 64 and 16 <= len(expected) <= 64):
            return False
        got = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=pp, dklen=len(expected), maxmem=512 * 1024 * 1024)
        return hmac.compare_digest(got, expected)
    except Exception:
        return False


def make_session_cookie(ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    exp = str(int(time.time()) + ttl_seconds)
    sig = hmac.new(_derive_session_key(), exp.encode("ascii"), hashlib.sha256).hexdigest()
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
    expected = hmac.new(_derive_session_key(), exp_s.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def is_lock_enabled() -> bool:
    # Explicit invalidation only: stat() is stale under SQLite WAL, where
    # kv writes land in musehub.db-wal before checkpointing the main file.
    global _lock_cache
    if _lock_cache is not None and _lock_cache[0] == str(db.DB_FILE):
        return _lock_cache[1]
    with db.get_db() as conn:
        enabled = bool(db.kv_get(conn, AUTH_KV_KEY))
    _lock_cache = (str(db.DB_FILE), enabled)
    return enabled


def is_origin_allowed(origin: str, host_header: str | None = None) -> bool:
    """Origin must be loopback AND the same port we are served on.

    A loopback origin on another port is a different local app and must not
    be able to mutate this studio (CSRF from another localhost service).
    """
    try:
        parsed = urllib.parse.urlparse(origin)
        if parsed.scheme not in ("http", "https"):
            return False
        if (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
            return False
        if host_header:
            host_port = urllib.parse.urlparse(f"//{host_header}").port
            origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if host_port is not None and origin_port != host_port:
                return False
        return True
    except Exception:
        return False


def is_host_allowed(host_header: str | None) -> bool:
    """Reject DNS-rebinding: only loopback Host values may reach the API."""
    if not host_header:
        return False
    try:
        hostname = urllib.parse.urlparse(f"//{host_header}").hostname
    except Exception:
        return False
    return (hostname or "").lower() in LOOPBACK_HOSTS


CSP: Final[str] = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "font-src 'self'; object-src 'none'; base-uri 'none'; frame-src 'self'; "
    "frame-ancestors 'none'; form-action 'self'"
)


def _guard_response(detail: str, status_code: int) -> JSONResponse:
    resp = JSONResponse({"detail": detail}, status_code=status_code)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = CSP
    return resp


def _apply_media_or_app_headers(resp, is_media: bool) -> None:
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN" if is_media else "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = "sandbox; frame-ancestors 'self'" if is_media else CSP


def _check_csrf(request: Request) -> JSONResponse | None:
    if request.method not in ("POST", "PUT", "DELETE", "PATCH"):
        return None
    origin = request.headers.get("origin")
    if origin and not is_origin_allowed(origin, request.headers.get("host")):
        return _guard_response("Origin tidak diizinkan (CSRF guard).", 403)
    if (request.url.path.startswith("/api/") and not origin
            and not request.headers.get("x-requested-with")
            and request.headers.get("sec-fetch-site") == "cross-site"):
        return _guard_response("Permintaan mutasi cross-site tanpa Origin ditolak (CSRF guard).", 403)
    return None


def _check_auth(request: Request) -> JSONResponse | None:
    path = request.url.path
    if not path.startswith("/api/") or path in PUBLIC_API_PATHS:
        return None
    if setup_required():
        return None if path == "/api/auth/setup" else _guard_response("Buat password studio dulu (lock wajib secara default).", 428)
    if is_lock_enabled() and not verify_session_cookie(request.cookies.get(COOKIE_NAME)):
        return _guard_response("Studio terkunci. Masukkan password dulu.", 401)
    return None


class StudioSecurityMiddleware(BaseHTTPMiddleware):
    """Applies security headers, loopback Origin CSRF guard, and optional password gate."""

    async def dispatch(self, request: Request, call_next):
        if not is_host_allowed(request.headers.get("host")):
            return _guard_response("Host tidak diizinkan.", 403)
        err = _check_csrf(request) or _check_auth(request)
        if err is not None:
            return err
        response = await call_next(request)
        path = request.url.path
        _apply_media_or_app_headers(response, path.startswith("/api/media/") or path.endswith("/vm-media"))
        return response
