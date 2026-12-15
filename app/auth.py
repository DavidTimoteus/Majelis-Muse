"""Password hashing, session lifecycle, and same-origin CSRF guards.

Passwords use scrypt from the standard library (no extra dependency). Session
secrets are random, stored server-side as hashes, and carry a per-session CSRF
hash. The browser never holds a session secret in accessible storage.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final

from fastapi import HTTPException, Request, Response, status
from starlette.responses import JSONResponse

from app import database as db

MIN_PASSWORD_LENGTH: Final[int] = 12
MAX_PASSWORD_LENGTH: Final[int] = 128
MAX_LOGIN_ATTEMPTS: Final[int] = 5
LOGIN_ATTEMPT_WINDOW: Final[timedelta] = timedelta(minutes=15)
SESSION_EXPIRE: Final[timedelta] = timedelta(hours=24)
IDLE_TIMEOUT: Final[timedelta] = timedelta(hours=8)
SESSION_COOKIE: Final[str] = "majelis_session"
NO_AUTH_FLAG: Final[Path] = Path(__file__).parent.parent / "data" / ".no_auth"
NO_AUTH_SESSION_ID: Final[str] = "local-no-auth"
_NO_AUTH_CSRF_TOKEN: Final[str] = secrets.token_urlsafe(32)


def is_no_auth_mode() -> bool:
    """True when local tester no-login mode is enabled via env or data/.no_auth."""
    env = os.environ.get("MAJELIS_NO_AUTH")
    if env == "1":
        return True
    if env == "0":
        return False
    return NO_AUTH_FLAG.exists() and db.DB_FILE.resolve().parent == NO_AUTH_FLAG.resolve().parent


def no_auth_csrf_token() -> str:
    return _NO_AUTH_CSRF_TOKEN

# OWASP minimum for scrypt: N=2^17, r=8, p=1 (~128 MiB). maxmem must exceed
# 128*N*r = 128 MiB; 200 MiB leaves headroom for the derived key.
_SCRYPT_N: Final[int] = 2**17
_SCRYPT_R: Final[int] = 8
_SCRYPT_P: Final[int] = 1
_SCRYPT_MAXMEM: Final[int] = 200 * 1024 * 1024
_DKLEN: Final[int] = 32
_HASH_PREFIX: Final[str] = "scrypt"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _derive(plain: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(
        plain.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=dklen, maxmem=_SCRYPT_MAXMEM
    )


def hash_password(plain: str) -> str:
    """Return `scrypt$n=<N>,r=<R>,p=<P>$<salt>$<hash>` with current parameters."""
    if not MIN_PASSWORD_LENGTH <= len(plain) <= MAX_PASSWORD_LENGTH:
        raise ValueError(
            f"Password must be {MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} characters."
        )
    salt = secrets.token_bytes(16)
    derived = _derive(plain, salt, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _DKLEN)
    return (
        f"{_HASH_PREFIX}$n={_SCRYPT_N},r={_SCRYPT_R},p={_SCRYPT_P}"
        f"${salt.hex()}${derived.hex()}"
    )


def _parse_hash(stored: str) -> tuple[int, int, int, bytes, bytes]:
    fields = stored.split("$")
    if len(fields) == 4:
        scheme, params, salt_hex, hash_hex = fields
    elif len(fields) == 6:
        # Legacy v1.0 format: scrypt$N$r$p$salt$hash
        scheme, n_s, r_s, p_s, salt_hex, hash_hex = fields
        params = f"{n_s},{r_s},{p_s}"
    else:
        raise ValueError("Malformed password hash.")
    if scheme != _HASH_PREFIX:
        raise ValueError("Unsupported password hash scheme.")
    if params.startswith("n="):
        parsed = dict(item.split("=", 1) for item in params.split(","))
        n, r, p = int(parsed["n"]), int(parsed["r"]), int(parsed["p"])
    else:
        values = params.split(",")
        n, r, p = int(values[0]), int(values[1]), int(values[2])
    if n <= 1 or n & (n - 1) or r < 1 or p < 1:
        raise ValueError("Invalid scrypt parameters.")
    return n, r, p, bytes.fromhex(salt_hex), bytes.fromhex(hash_hex)


def verify_password(plain: str, stored: str) -> bool:
    """Constant-time verification; supports legacy and current hash formats."""
    try:
        n, r, p, salt, expected = _parse_hash(stored)
        actual = _derive(plain, salt, n, r, p, len(expected))
    except (ValueError, TypeError, KeyError):
        return False
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str) -> bool:
    """True when a stored hash uses older/lower scrypt parameters."""
    try:
        n, r, p, _, _ = _parse_hash(stored)
    except (ValueError, TypeError, KeyError):
        return True
    return (n, r, p) != (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P)


def create_session_token() -> str:
    return secrets.token_urlsafe(48)


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _origin_allowed(request: Request) -> bool:
    """Require the browser Origin header to match this same loopback origin."""
    origin = request.headers.get("origin")
    if not origin:
        # Non-browser clients (tests, curl) do not send Origin.
        return True
    return origin.rstrip("/") in {
        f"http://{request.url.hostname}:{request.url.port}",
        f"http://127.0.0.1:{request.url.port}",
        f"http://localhost:{request.url.port}",
    }


def get_session_id(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE)


def _parse_time(value: str, fallback: datetime) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return fallback
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def get_authenticated_session(request: Request) -> dict | None:
    """Return a valid session, enforcing absolute and idle expiry."""
    if is_no_auth_mode():
        return {
            "session_id": NO_AUTH_SESSION_ID,
            "user_id": 1,
            "csrf_hash": csrf_hash(_NO_AUTH_CSRF_TOKEN),
            "no_auth": True,
        }
    session_id = get_session_id(request)
    if not session_id:
        return None
    with db.get_db() as conn:
        session = db.get_session(conn, session_id)
        if not session:
            return None
        created = _parse_time(session["created_at"], _utcnow())
        expires = _parse_time(session.get("expires_at") or "", created + SESSION_EXPIRE)
        last_seen = _parse_time(session.get("last_seen_at") or "", created)
        now = _utcnow()
        if now > expires or now > last_seen + IDLE_TIMEOUT:
            db.delete_session(conn, session_id)
            return None
        db.touch_session(conn, session_id, now.isoformat())
    return session


def require_session(request: Request) -> dict:
    session = get_authenticated_session(request)
    if session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return session


def validate_csrf(request: Request, csrf_token: str | None) -> bool:
    """Double-submit check: header token must match the session's stored hash."""
    if not csrf_token or not _origin_allowed(request):
        return False
    session = get_authenticated_session(request)
    if session is None:
        return False
    return hmac.compare_digest(csrf_hash(csrf_token), session["csrf_hash"])


def require_csrf(request: Request) -> None:
    if not validate_csrf(request, request.headers.get("x-csrf-token")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or missing CSRF token")


def set_session_cookie(response: Response, session_id: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        session_id,
        httponly=True,
        samesite="strict",
        secure=False,  # loopback-only HTTP build
        max_age=int(SESSION_EXPIRE.total_seconds()),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def too_many_attempts(conn, username: str) -> bool:
    """Exponential lockout: 5 failures then 15/30/60 minute windows."""
    recent = db.count_login_attempts(conn, username, (_utcnow() - timedelta(hours=1)).isoformat())
    if recent < MAX_LOGIN_ATTEMPTS:
        return False
    if recent < 10:
        window = LOGIN_ATTEMPT_WINDOW
    elif recent < 20:
        window = timedelta(minutes=30)
    else:
        window = timedelta(hours=1)
    count = db.count_login_attempts(conn, username, (_utcnow() - window).isoformat())
    return count >= MAX_LOGIN_ATTEMPTS


def json_error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status_code)
