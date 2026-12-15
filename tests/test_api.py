"""API integration tests with temporary SQLite and mocked provider transport."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database as db, main

ORIGIN = {"Origin": "http://127.0.0.1:8765"}
CREDS = {"username": "owner", "password": "a-very-long-password", "display_name": "Pemilik"}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_FILE", Path(self.tmp.name) / "api.db")
        self.key_patch = patch.object(main, "KEY_PATH", Path(self.tmp.name) / "secret.key")
        self.db_patch.start()
        self.key_patch.start()

    def tearDown(self):
        self.key_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def _client(self):
        return TestClient(main.app, base_url="http://127.0.0.1:8765")

    def _setup(self, client):
        return client.post("/api/setup", json=CREDS, headers={**ORIGIN, "X-Setup-Token": main._setup_token})

    def _login(self, client):
        response = client.post(
            "/api/login",
            json={"username": CREDS["username"], "password": CREDS["password"]},
            headers=ORIGIN,
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["csrf_token"]

    def test_setup_token_and_auth_enforcement(self):
        with self._client() as client:
            self.assertTrue(client.get("/api/session").json()["setup_required"])
            self.assertEqual(client.get("/api/rooms").status_code, 401)

            no_token = client.post("/api/setup", json=CREDS, headers=ORIGIN)
            self.assertEqual(no_token.status_code, 403)
            no_origin = client.post(
                "/api/setup", json=CREDS,
                headers={"X-Setup-Token": main._setup_token or ""},
            )
            self.assertEqual(no_origin.status_code, 403)

            created = self._setup(client)
            self.assertEqual(created.status_code, 200, created.text)
            reused = client.post("/api/setup", json=CREDS, headers={**ORIGIN, "X-Setup-Token": main._setup_token or ""})
            self.assertEqual(reused.status_code, 403)

            wrong = client.post(
                "/api/login", json={"username": "owner", "password": "salah-password"}, headers=ORIGIN
            )
            self.assertEqual(wrong.status_code, 401)

            csrf = self._login(client)
            self.assertFalse(client.get("/api/session").json()["setup_required"])
            self.assertEqual(client.get("/api/rooms").status_code, 200)

            no_csrf = client.post("/api/rooms", json={"name": "Uji", "seat_ids": ["muse"]}, headers=ORIGIN)
            self.assertEqual(no_csrf.status_code, 403)

            cross_origin = client.post(
                "/api/rooms", json={"name": "Uji", "seat_ids": ["muse"]},
                headers={"X-CSRF-Token": csrf, "Origin": "http://evil.example"},
            )
            self.assertEqual(cross_origin.status_code, 403)

            good = client.post(
                "/api/rooms", json={"name": "Uji", "seat_ids": ["muse"]},
                headers={**ORIGIN, "X-CSRF-Token": csrf},
            )
            self.assertEqual(good.status_code, 200)

    def test_provider_secret_is_never_echoed(self):
        with self._client() as client:
            self._setup(client)
            csrf = self._login(client)
            headers = {**ORIGIN, "X-CSRF-Token": csrf}

            saved = client.post(
                "/api/providers/muse",
                json={
                    "endpoint": "http://127.0.0.1:18610/v1", "model_id": "model-a",
                    "credential": "SUPER_SECRET_KEY", "hint": "••••1234", "enabled": True,
                },
                headers=headers,
            )
            self.assertEqual(saved.status_code, 200)

            body = str(client.get("/api/providers").json()) + str(client.get("/api/providers/muse").json())
            self.assertNotIn("SUPER_SECRET_KEY", body)
            self.assertNotIn("encrypted_credential", body)

            bad = client.post(
                "/api/providers/muse",
                json={"endpoint": "http://example.com/v1", "model_id": "model-a", "credential": "x"},
                headers=headers,
            )
            self.assertEqual(bad.status_code, 422)

    def test_message_task_cancel_and_retry(self):
        with self._client() as client:
            self._setup(client)
            csrf = self._login(client)
            headers = {**ORIGIN, "X-CSRF-Token": csrf}
            sent = client.post("/api/messages", json={"room_id": "#umum", "text": "halo"}, headers=headers)
            self.assertEqual(sent.status_code, 202)
            task_id = sent.json()["task_id"]
            detail = client.get(f"/api/tasks/{task_id}").json()
            self.assertIn("task", detail)
            self.assertEqual(detail["task"]["status"], "queued")
            self.assertIsNotNone(detail["task"]["deadline_at"])

            cancelled = client.post(f"/api/tasks/{task_id}/cancel", headers=headers)
            self.assertEqual(cancelled.status_code, 200)
            retried = client.post(f"/api/tasks/{task_id}/retry", headers=headers)
            self.assertEqual(retried.status_code, 202)
            self.assertNotEqual(retried.json()["task_id"], task_id)

    def test_room_crud_validation_and_deletion(self):
        with self._client() as client:
            self._setup(client)
            csrf = self._login(client)
            headers = {**ORIGIN, "X-CSRF-Token": csrf}

            created = client.post(
                "/api/rooms", json={"name": "Ruang Uji", "seat_ids": ["muse", "gemini"]}, headers=headers
            )
            self.assertEqual(created.status_code, 200)
            duplicate = client.post(
                "/api/rooms", json={"name": "Ruang Uji", "seat_ids": ["muse"]}, headers=headers
            )
            self.assertEqual(duplicate.status_code, 409)
            invalid = client.post(
                "/api/rooms", json={"name": "a/b", "seat_ids": ["muse"]}, headers=headers
            )
            self.assertEqual(invalid.status_code, 422)

            renamed = client.put(
                "/api/rooms/Ruang Uji",
                json={"name": "Ruang Uji 2", "seat_ids": ["muse", "arya"]},
                headers=headers,
            )
            self.assertEqual(renamed.status_code, 200)
            conflict = client.put(
                "/api/rooms/Ruang Uji 2",
                json={"name": "#umum", "seat_ids": ["muse"]},
                headers=headers,
            )
            self.assertEqual(conflict.status_code, 409)

            deleted = client.delete("/api/rooms/Ruang Uji 2", headers=headers)
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(client.get("/api/rooms/Ruang Uji 2").status_code, 404)
            system = client.delete("/api/rooms/%23umum", headers=headers)
            self.assertEqual(system.status_code, 409)

    def test_room_update_and_seat_rename(self):
        with self._client() as client:
            self._setup(client)
            csrf = self._login(client)
            headers = {**ORIGIN, "X-CSRF-Token": csrf}
            updated = client.put(
                "/api/rooms/%23umum", json={"name": "umum-utama", "seat_ids": ["muse", "gemini"]}, headers=headers
            )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(len(client.get("/api/rooms/umum-utama").json()["members"]), 2)

            renamed = client.put("/api/seats/arya", json={"display_name": "Arka"}, headers=headers)
            self.assertEqual(renamed.status_code, 200)
            self.assertIn("Arka", [s["name"] for s in client.get("/api/seats").json()["seats"]])

    def test_security_headers_present(self):
        with self._client() as client:
            response = client.get("/health")
            csp = response.headers["Content-Security-Policy"]
            for directive in (
                "default-src 'none'", "script-src 'self'", "style-src 'self'",
                "font-src 'self'", "connect-src 'self'", "form-action 'self'",
                "frame-ancestors 'none'", "base-uri 'none'",
            ):
                self.assertIn(directive, csp)
            self.assertEqual(response.headers["Cross-Origin-Opener-Policy"], "same-origin")
            self.assertEqual(response.json(), {"status": "ok"})

    def test_loopback_bind_guard(self):
        main.assert_loopback_host("127.0.0.1")
        with self.assertRaises(ValueError):
            main.assert_loopback_host("0.0.0.0")

    def test_logout_invalidates_session(self):
        with self._client() as client:
            self._setup(client)
            csrf = self._login(client)
            client.post("/api/logout", headers={**ORIGIN, "X-CSRF-Token": csrf})
            self.assertEqual(client.get("/api/rooms").status_code, 401)


if __name__ == "__main__":
    unittest.main()
