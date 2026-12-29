"""Tests for v10.2.2: cookie persistence, HTTP session isolation, RFC 6265bis __Host-,
multi-domain SSO jar, silent AYMH renewal, and sleeping-account 0-token auth refresh.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app import db, desktop_bridge, muse_client, muse_cookies
from app.hub import MuseHub
from app.keepalive import SessionKeepalive


class _FakeHeaders(dict):
    def __init__(self, pairs: list[tuple[str, str]]):
        super().__init__()
        self._lists: dict[str, list[str]] = {}
        for k, v in pairs:
            lk = k.lower()
            self._lists.setdefault(lk, []).append(v)
            self[lk] = v

    def get_list(self, key: str) -> list[str]:
        return list(self._lists.get(key.lower(), []))


class _FakeResp:
    def __init__(self, status_code: int, *, json_body: dict | None = None, headers: list[tuple[str, str]] | None = None):
        self.status_code = status_code
        self._json = json_body or {}
        self.text = json.dumps(self._json)
        self.headers = _FakeHeaders(headers or [])

    def json(self) -> dict:
        return dict(self._json)


class TestV1022CookieAndSessionPersistence(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "musehub.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        self.hub = MuseHub(self.key_file)

    def tearDown(self) -> None:
        self.p_db.stop()
        self.tmp.cleanup()

    def test_deleted_and_1970_set_cookies_never_poison_jar(self) -> None:
        existing = "hatch_sess=REAL_SESS_TOKEN; hatch_vml=REAL_VML_TOKEN; __Host-hatch_one_tap=OT123"
        poison_headers = [
            "hatch_sess=deleted; expires=Thu, 01-Jan-1970 00:00:01 GMT; path=/",
            "hatch_vml=; Max-Age=0; path=/",
            "hatch_vml=null; Max-Age=-1; path=/",
            "__Host-hatch_one_tap=deleted; path=/",
        ]
        merged, changed = muse_cookies.merge_cookie_updates(existing, poison_headers)
        self.assertFalse(changed)
        self.assertEqual(merged, existing)

        jar = muse_cookies.normalize_sso_jar([
            {"name": "hatch_sess", "value": "REAL_SESS", "domain": ".muse.ai", "path": "/"},
            {"name": "hatch_vml", "value": "deleted", "domain": ".muse.ai", "path": "/"},
            {"name": "xs", "value": "META_XS", "domain": ".meta.com", "path": "/"},
            {"name": "evil", "value": "NO", "domain": "evil.example", "path": "/"},
        ])
        names = {c["name"] for c in jar}
        self.assertEqual(names, {"hatch_sess", "xs"})

        updated_jar, jar_changed = muse_cookies.merge_set_cookies_into_jar(jar, poison_headers, default_domain="muse.ai")
        self.assertFalse(jar_changed)
        self.assertEqual({c["name"] for c in updated_jar}, {"hatch_sess", "xs"})

    def test_session_pool_isolates_direct_accounts(self) -> None:
        k1 = muse_client._session_pool_key("", "hatch_sess=ACCOUNT_ONE")
        k2 = muse_client._session_pool_key("", "hatch_sess=ACCOUNT_TWO")
        self.assertNotEqual(k1, k2)
        self.assertEqual(k1[1], "__direct__")
        self.assertEqual(k2[1], "__direct__")

    def test_electron_cookie_items_persistent_and_host_prefix_rfc6265(self) -> None:
        sso_jar = [
            {"name": "hatch_sess", "value": "S1", "domain": ".muse.ai", "path": "/", "httpOnly": True},
            {"name": "__Host-hatch_one_tap", "value": "OT1", "domain": "muse.ai", "path": "/", "secure": True},
            {"name": "c_user", "value": "999", "domain": ".meta.com", "path": "/", "httpOnly": True},
        ]
        items = desktop_bridge.parse_cookie_items("hatch_sess=S1", sso_jar=sso_jar)
        now = int(time.time())
        by_name = {c["name"]: c for c in items}
        self.assertIn("hatch_sess", by_name)
        self.assertIn("c_user", by_name)
        self.assertGreater(by_name["hatch_sess"]["expirationDate"], now + 86_400)
        # RFC 6265bis: __Host-* MUST omit domain, force path="/" and secure=True
        host_c = by_name["__Host-hatch_one_tap"]
        self.assertNotIn("domain", host_c)
        self.assertEqual(host_c["path"], "/")
        self.assertTrue(host_c["secure"])
        self.assertEqual(host_c["url"], "https://muse.ai/")

        # Round-trip encrypted_sso_jar through SQLite export/import
        with db.get_db() as conn:
            db.upsert_account(
                conn, account_id="muse-e1", name="ElecTest", kind="muse",
                ciphertext=self.hub.secrets.encrypt("hatch_sess=OLD", b"acct:muse-e1"),
            )
        imp = desktop_bridge.import_account_cookies(
            "muse-e1",
            [
                {"name": "hatch_sess", "value": "NEW_SESS", "domain": ".muse.ai", "path": "/", "httpOnly": True},
                {"name": "xs", "value": "META_XS_NEW", "domain": ".auth.meta.com", "path": "/", "httpOnly": True},
            ],
            data_dir=self.root,
        )
        self.assertTrue(imp["ok"])
        self.assertTrue(imp["changed"])
        exp = desktop_bridge.export_account_session("muse-e1", data_dir=self.root)
        exp_names = {c["name"]: c["value"] for c in exp["cookies"]}
        self.assertEqual(exp_names["hatch_sess"], "NEW_SESS")
        self.assertEqual(exp_names["xs"], "META_XS_NEW")

    def test_silent_aymh_refresh_recovers_307_session(self) -> None:
        saved: list[tuple[str, list[dict]]] = []

        class _FakeAymhSession:
            def __init__(self, **_kw):
                self.proxies = {}
                self.cookies = SimpleNamespace(set=lambda *_a, **_k: None)
                self._step = 0

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def get(self, url, **_kw):
                hops = {
                    "https://muse.ai/": (307, [("location", "https://auth.muse.ai/aymh/?origin=https%3A%2F%2Fmuse.ai")]),
                    "https://auth.muse.ai/aymh/?origin=https%3A%2F%2Fmuse.ai": (302, [("location", "https://auth.meta.com/aymh/redirect-cycle/?t=6")]),
                    "https://auth.meta.com/aymh/redirect-cycle/?t=6": (302, [("location", "https://auth.muse.ai/aymh/?rcs=ok")]),
                    "https://auth.muse.ai/aymh/?rcs=ok": (302, [
                        ("location", "https://muse.ai/?aymh_complete=1"),
                        ("set-cookie", "hatch_sess=FRESH_FROM_AYMH; Domain=.muse.ai; Path=/; Secure; HttpOnly"),
                    ]),
                    "https://muse.ai/?aymh_complete=1": (200, []),
                }
                code, hdrs = hops.get(url, (404, []))
                return _FakeResp(code, headers=hdrs)

            def post(self, url, **_kw):
                return _FakeResp(200, json_body={"access_token": "tok-fresh"})

        calls = {"n": 0}

        def _fake_req(method, url, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeResp(307, headers=[("location", "https://muse.ai/")])
            return _FakeResp(200, json_body={"vm_id": "vm-aymh-01"})

        fake_rq = SimpleNamespace(Session=_FakeAymhSession)
        with (
            patch.object(muse_client, "_request_with_retry", side_effect=_fake_req),
            patch.object(muse_client, "_rq", return_value=fake_rq),
        ):
            info = muse_client.fetch_session_info(
                "hatch_sess=STALE",
                sso_jar=[{"name": "xs", "value": "META_XS", "domain": ".meta.com", "path": "/"}],
                on_sso_refresh=lambda ck, jar: saved.append((ck, jar)),
            )
        self.assertEqual(info["vm_id"], "vm-aymh-01")
        self.assertEqual(len(saved), 1)
        self.assertIn("hatch_sess=FRESH_FROM_AYMH", saved[0][0])

    async def test_keepalive_refreshes_sleeping_account_auth_without_waking_vm(self) -> None:
        with db.get_db() as conn:
            db.upsert_account(
                conn, account_id="muse-sleep", name="Sleeper", kind="muse",
                ciphertext=self.hub.secrets.encrypt("hatch_sess=OK", b"acct:muse-sleep"),
                enabled=False, status="idle",
            )
        ka = SessionKeepalive(self.hub, interval_seconds=999, jitter_max_seconds=0)
        with (
            patch("app.keepalive.fetch_access_token", return_value="tok-ok") as mock_tok,
            patch("app.keepalive.fetch_session_info") as mock_sess,
        ):
            await ka.ping_all_once()
        mock_tok.assert_called_once()
        mock_sess.assert_not_called()
        with db.get_db() as conn:
            acct = db.get_account(conn, "muse-sleep")
        self.assertEqual(acct["enabled"], 0)


if __name__ == "__main__":
    unittest.main()
