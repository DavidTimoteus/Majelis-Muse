"""Tests for v10.1.0: Muse Trusted Network (live-verified 3-step internal auto-pair,
auto-mesh group rooms, manual external invites, shared peer spaces, and UI hygiene).
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main, muse_network, security
from app.hub import MuseHub
from app.muse_client import ROUTES


class _FakePeerClient:
    def __init__(self, muse_id: str, registry: dict[str, "_FakePeerClient"]):
        self.muse_id = muse_id
        self.registry = registry
        self.peers: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self._pending_gen: dict[str, tuple[str, str]] = {}

    async def call_peer_json(self, method: str, **kwargs):
        self.calls.append((method, kwargs))
        if method == "peers.status":
            return {"identity": {"muse_id": self.muse_id}, "supported": True, "availability": "enabled", "features": {"pairing": True, "peer_spaces": True}}
        if method == "peers.list":
            return {"items": list(self.peers.values())}
        if method == "peers.invites.list":
            return {"invites": []}
        if method == "peers.inbox.list":
            return {"items": []}
        if method == "spaces.list":
            return {"spaces": [{"slug": "draft-1", "name": "Draft 1"}]}
        if method == "peerSpaces.sharedWithMe.list":
            return {"items": []}
        if method == "peers.invites.create":
            gen_id = f"gen-{self.muse_id[-4:]}-{len(self.calls)}"
            frag = f"pc1.FAKE_{self.muse_id}_{gen_id}"
            self._pending_gen[gen_id] = (self.muse_id, "")
            return {
                "invite_id_b64": f"inv-{gen_id}",
                "relationship_generation_id": gen_id,
                "fragment": frag,
                "url": f"https://muse.ai/peer/accept?pv=x#{frag}",
            }
        if method == "peers.invites.accept":
            frag = kwargs["body"]["fragment"]
            parts = frag.split("_")
            owner_id, gen_id = parts[1], parts[2]
            owner = self.registry[owner_id]
            owner.peers[self.muse_id] = {"muse_id": self.muse_id, "status": "pending", "relationship_generation_id": gen_id}
            self.peers[owner_id] = {"muse_id": owner_id, "status": "pending", "relationship_generation_id": gen_id}
            owner._pending_gen[gen_id] = (owner_id, self.muse_id)
            return {"pending_remote_confirmation": True, "relationship_generation_id": gen_id}
        if method == "peers.requests.confirm":
            gen_id = kwargs["path_params"]["relationship_generation_id"]
            if gen_id not in self._pending_gen:
                raise RuntimeError("peer_request_not_waiting")
            owner_id, peer_id = self._pending_gen[gen_id]
            self.registry[owner_id].peers[peer_id]["status"] = "verified"
            self.registry[peer_id].peers[owner_id]["status"] = "verified"
            return {"state": "confirmed_local"}
        if method == "peers.update":
            mid = kwargs["path_params"]["muse_id"]
            if mid in self.peers:
                self.peers[mid]["trust_preset"] = kwargs["body"].get("trust_preset", "restricted")
            return {"ok": True}
        if method == "peerSpaces.share":
            return {"ok": True, "shared": kwargs["body"]}
        if method == "peers.invites.revoke":
            return {"ok": True}
        return {"ok": True}


class TestV101MuseNetwork(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "v101.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        with db.get_db() as conn:
            db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
        security.invalidate_lock_cache()
        self.registry: dict[str, _FakePeerClient] = {}
        self.hub = MuseHub(self.key_file)
        self.clients: dict[str, _FakePeerClient] = {}
        with db.get_db() as conn:
            for aid, name, mid in (
                ("a1", "Alpha", "muse1alpha"),
                ("a2", "Beta", "muse1beta"),
                ("a3", "Gamma", "muse1gamma"),
            ):
                ct = self.hub.secrets.encrypt("hatch_sess=1", f"acct:{aid}".encode())
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=ct, enabled=1)
                cli = _FakePeerClient(mid, self.registry)
                self.registry[mid] = cli
                self.clients[aid] = cli
                self.hub._clients[aid] = cli

    def tearDown(self) -> None:
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    def test_routes_registered(self) -> None:
        for key in (
            "peers.status", "peers.list", "peers.invites.create", "peers.invites.accept",
            "peers.requests.confirm", "peers.update", "peers.inbox.acceptById",
            "peerSpaces.share", "peerSpaces.sharedWithMe.list", "spaces.list",
        ):
            self.assertIn(key, ROUTES)

    async def test_auto_pair_internal_and_idempotent_and_reject_external(self) -> None:
        res = await muse_network.auto_pair_internal_accounts(self.hub, "a1", "a2")
        self.assertTrue(res["ok"])
        self.assertFalse(res["already_connected"])
        self.assertEqual(self.clients["a1"].peers["muse1beta"]["status"], "verified")
        self.assertEqual(self.clients["a2"].peers["muse1alpha"]["status"], "verified")
        self.assertEqual(self.clients["a1"].peers["muse1beta"]["trust_preset"], "trusted")

        res2 = await muse_network.auto_pair_internal_accounts(self.hub, "a1", "a2")
        self.assertTrue(res2["already_connected"])

        with self.assertRaises(KeyError):
            await muse_network.auto_pair_internal_accounts(self.hub, "a1", "external-stranger")

    async def test_auto_mesh_room_and_share_space(self) -> None:
        with db.get_db() as conn:
            rid = db.create_room(conn, "Tim3", "group", ["a1", "a2", "a3"])
            room = db.get_room(conn, rid)
            self.assertEqual(room["auto_mesh"], 1)

        mesh = await muse_network.auto_mesh_room(self.hub, rid, delay_seconds=0.0)
        self.assertTrue(mesh["ok"])
        self.assertEqual(mesh["paired"], 3)
        self.assertEqual(mesh["failed"], 0)
        self.assertEqual(len(self.clients["a1"].peers), 2)
        self.assertEqual(len(self.clients["a3"].peers), 2)

        shared = await muse_network.share_space_with_room(self.hub, "a1", "draft-1", rid)
        self.assertTrue(shared["ok"])
        self.assertEqual(set(shared["shared_with"]), {"Beta", "Gamma"})

    async def test_external_invite_helpers(self) -> None:
        inv = await muse_network.create_external_invite(self.clients["a1"], label="Teman Luar")
        self.assertTrue(inv["ok"])
        self.assertTrue(inv["url"].startswith("https://muse.ai/peer/accept"))
        frag = muse_network.extract_invite_fragment(inv["url"])
        self.assertTrue(frag.startswith("pc1."))
        with self.assertRaises(ValueError):
            muse_network.extract_invite_fragment("https://example.com/nope")

    def test_api_endpoints_and_static_hygiene(self) -> None:
        from app import routes_muse_network
        with patch.object(main, "HUB", self.hub), patch.object(routes_muse_network, "_hub_getter", lambda: self.hub):
            client = TestClient(main.app, base_url="http://127.0.0.1:8765")
            ov = client.get("/api/muse-network/overview")
            self.assertEqual(ov.status_code, 200)
            self.assertEqual(len(ov.json()["accounts"]), 3)
            pr = client.post("/api/muse-network/pair", json={"account_a_id": "a1", "account_b_id": "a2"})
            self.assertEqual(pr.status_code, 200)
            self.assertTrue(pr.json()["ok"])
            ext_fail = client.post("/api/muse-network/pair", json={"account_a_id": "a1", "account_b_id": "ghost"})
            self.assertEqual(ext_fail.status_code, 404)

        root = Path(__file__).parent.parent
        pkg = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], "10.1.0")
        static = root / "app" / "static"
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("majelis-shell-v54", sw)
        self.assertIn("/static/muse_network_ui.js", sw)
        for js in static.glob("*.js"):
            self.assertNotIn("inner" + "HTML", js.read_text(encoding="utf-8"), f"Unsafe markup in {js.name}")


if __name__ == "__main__":
    unittest.main()
