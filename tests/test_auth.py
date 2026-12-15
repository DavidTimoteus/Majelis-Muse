"""Password hashing, session lifecycle, and CSRF guard tests."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.requests import Request

from app import auth, database as db


def make_request(
    csrf_token: str | None = None,
    session_id: str | None = None,
    origin: str | None = "http://127.0.0.1:8765",
    method: str = "POST",
) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if csrf_token:
        headers.append((b"x-csrf-token", csrf_token.encode()))
    if session_id:
        headers.append((b"cookie", f"{auth.SESSION_COOKIE}={session_id}".encode()))
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": "/api/messages",
        "scheme": "http",
        "server": ("127.0.0.1", 8765),
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope)


class PasswordTests(unittest.TestCase):
    def test_hash_and_verify(self):
        stored = auth.hash_password("a-very-long-password")
        self.assertTrue(auth.verify_password("a-very-long-password", stored))
        self.assertTrue(stored.startswith("scrypt$"))

    def test_wrong_password(self):
        stored = auth.hash_password("a-very-long-password")
        self.assertFalse(auth.verify_password("another-long-password", stored))

    def test_tampered_hash(self):
        stored = auth.hash_password("a-very-long-password")
        self.assertFalse(auth.verify_password("a-very-long-password", stored[:-2] + "00"))

    def test_short_password_rejected(self):
        with self.assertRaises(ValueError):
            auth.hash_password("short")

    def test_hash_embeds_current_parameters(self):
        stored = auth.hash_password("a-very-long-password")
        self.assertIn("n=131072,r=8,p=1", stored)
        self.assertFalse(auth.needs_rehash(stored))

    def test_needs_rehash_on_garbage(self):
        self.assertTrue(auth.needs_rehash("not-a-hash"))


class TokenTests(unittest.TestCase):
    def test_tokens_are_random(self):
        self.assertNotEqual(auth.create_session_token(), auth.create_session_token())
        self.assertNotEqual(auth.generate_csrf_token(), auth.generate_csrf_token())

    def test_csrf_hash_is_deterministic_and_not_raw(self):
        token = auth.generate_csrf_token()
        digest = auth.csrf_hash(token)
        self.assertEqual(digest, auth.csrf_hash(token))
        self.assertNotEqual(digest, token)
        self.assertEqual(len(digest), 64)


class SessionDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "auth.db"
        self.patcher = patch.object(db, "DB_FILE", self.db_path)
        self.patcher.start()
        db.init_db()
        with db.get_db() as conn:
            db.create_user(conn, "owner", auth.hash_password("a-very-long-password"), "Pemilik")

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_session_roundtrip(self):
        with db.get_db() as conn:
            db.insert_session(conn, "sid-1", 1, auth.csrf_hash("csrf-1"))
            session = db.get_session(conn, "sid-1")
        self.assertIsNotNone(session)
        self.assertEqual(session["user_id"], 1)
        self.assertEqual(session["csrf_hash"], auth.csrf_hash("csrf-1"))

    def test_delete_session(self):
        with db.get_db() as conn:
            db.insert_session(conn, "sid-1", 1, auth.csrf_hash("csrf-1"))
            db.delete_session(conn, "sid-1")
            self.assertIsNone(db.get_session(conn, "sid-1"))

    def test_login_attempt_throttle(self):
        with db.get_db() as conn:
            self.assertFalse(auth.too_many_attempts(conn, "owner"))
            for _ in range(5):
                db.record_login_attempt(conn, "owner")
            self.assertTrue(auth.too_many_attempts(conn, "owner"))
            db.clear_login_attempts(conn, "owner")
            self.assertFalse(auth.too_many_attempts(conn, "owner"))

    def test_csrf_validation_requires_session_and_token(self):
        with db.get_db() as conn:
            db.insert_session(conn, "sid-1", 1, auth.csrf_hash("good-token"))

        self.assertTrue(auth.validate_csrf(make_request("good-token", "sid-1"), "good-token"))
        self.assertFalse(auth.validate_csrf(make_request("bad-token", "sid-1"), "bad-token"))
        self.assertFalse(auth.validate_csrf(make_request("good-token"), "good-token"))
        self.assertFalse(auth.validate_csrf(make_request("good-token", "sid-1", origin="http://evil.example"), "good-token"))

    def test_require_csrf_raises(self):
        with self.assertRaises(Exception):
            auth.require_csrf(make_request("bad", "missing-sid"))

    def test_expired_session_is_rejected(self):
        with db.get_db() as conn:
            db.insert_session(conn, "sid-old", 1, auth.csrf_hash("t"))
            conn.execute(
                "UPDATE sessions SET created_at = ?, expires_at = ?, last_seen_at = ? WHERE session_id = ?",
                ("2020-01-01T00:00:00+00:00", "2020-01-02T00:00:00+00:00", "2020-01-01T00:00:00+00:00", "sid-old"),
            )
        self.assertIsNone(auth.get_authenticated_session(make_request(session_id="sid-old")))


if __name__ == "__main__":
    unittest.main()
