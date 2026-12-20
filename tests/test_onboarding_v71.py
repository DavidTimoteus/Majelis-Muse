"""Tests for Opsi 1: Cloudflare trace proxy probe fallback + Batch Account Import + Creator Plan."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub
from app.proxy_utils import probe_proxy_exit_ip

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")


class OnboardingV71Tests(unittest.TestCase):
    def test_probe_proxy_falls_back_to_cloudflare_trace_on_429(self):
        resp_429 = MagicMock(status_code=429, text="rate limited")
        resp_429.json.return_value = {}
        resp_cf = MagicMock(
            status_code=200,
            text="fl=123\nip=2a09:bac5::57\nloc=ID\nwarp=on\ncolo=SIN\n",
        )

        def _fake_get(url, **_kw):
            if "ipwho.is" in url:
                return resp_429
            if "cdn-cgi/trace" in url:
                return resp_cf
            raise RuntimeError("unexpected url")

        fake_rq = MagicMock()
        fake_rq.get.side_effect = _fake_get
        with patch("curl_cffi.requests", fake_rq):
            res = probe_proxy_exit_ip("socks5h://127.0.0.1:40000")
        self.assertTrue(res["ok"])
        self.assertEqual(res["exit_ip"], "2a09:bac5::57")
        self.assertEqual(res["country"], "ID")
        self.assertEqual(res["isp"], "Cloudflare WARP")
        self.assertEqual(res["source"], "cloudflare-trace")
        self.assertTrue(res["is_datacenter"])

    def test_batch_import_and_creator_plan_referrals(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "batch.db"):
                db.init_db()
                hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "up"))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    # First import 2 valid + 1 invalid + 1 duplicate label
                    lines = "\n".join([
                        "Alpha | hatch_sess=secret_alpha_111",
                        "hatch_sess=secret_raw_222",
                        "Broken | not_a_valid_cookie",
                        "Alpha | hatch_sess=secret_dup_333",
                    ])
                    res = client.post("/api/accounts/batch-import", json={
                        "lines": lines,
                        "org_role": "karyawan",
                        "proxy_url": "socks5://127.0.0.1:40000",
                    })
                    self.assertEqual(res.status_code, 200, res.text)
                    body = res.json()
                    self.assertEqual(body["total"], 4)
                    self.assertEqual(body["imported"], 2)
                    # Zero raw cookie secret leaked in response
                    self.assertNotIn("secret_alpha_111", res.text)
                    self.assertNotIn("secret_raw_222", res.text)
                    # Check statuses
                    statuses = [(r["label"], r["ok"]) for r in body["results"]]
                    self.assertEqual(statuses[0], ("Alpha", True))
                    self.assertEqual(statuses[1], ("Muse-Batch-2", True))
                    self.assertEqual(statuses[2], ("Broken", False))
                    self.assertEqual(statuses[3], ("Alpha", False))

                    # Save referral on Alpha -> creator plan surfaces it
                    alpha_id = body["results"][0]["id"]
                    client.put(f"/api/accounts/{alpha_id}/referral", json={"code": "INV-ALPHA1", "uses_left": 3})
                    plan = client.get("/api/account-creator/plan").json()
                    self.assertEqual(len(plan["steps"]), 4)
                    self.assertEqual(plan["saved_referrals"][0]["code"], "INV-ALPHA1")
                    self.assertGreaterEqual(len(plan["skill_templates"]), 6)


if __name__ == "__main__":
    unittest.main()
