"""MuseLink read-only client and tool-marker tests."""

import unittest
from unittest.mock import patch

import httpx

from app.muselink import MuseLinkClient, decode_read_payload
from app.orchestration import RoomOrchestrator


class MuseLinkClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch(
            "app.providers.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_health(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path.rstrip("/"), "/agent/v1/health")
            self.assertIn("Bearer", request.headers.get("authorization", ""))
            return httpx.Response(200, json={"ok": True, "version": "1"})

        client = MuseLinkClient(
            "https://muse.example.com/agent/v1", "token", transport=httpx.MockTransport(handler)
        )
        result = await client.health()
        self.assertTrue(result.ok)

    async def test_list_dir(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.params["root"], "project")
            return httpx.Response(200, json={"entries": [{"name": "a.txt", "kind": "file", "size": 3}], "truncated": False})

        client = MuseLinkClient(
            "https://muse.example.com/agent/v1", "t", transport=httpx.MockTransport(handler)
        )
        result = await client.list_dir("project", "")
        self.assertTrue(result.ok)
        self.assertIn("a.txt", result.text)

    async def test_read_payload_decoding(self):
        text, version = decode_read_payload(
            '{"encoding":"base64","content":"aGVsbG8=","edit_version":"sha256-abc"}'
        )
        self.assertEqual(text, "hello")
        self.assertEqual(version, "sha256-abc")

    async def test_http_non_loopback_is_rejected(self):
        with self.assertRaises(ValueError):
            MuseLinkClient("http://example.com/agent/v1", "t")


class ToolMarkerTests(unittest.TestCase):
    def test_valid_read_marker(self):
        parsed = RoomOrchestrator._parse_tool_marker(
            'teks [[MUSELINK:{"op":"read","root":"proj","path":"cat.txt"}]]'
        )
        self.assertEqual(parsed, {"operation": "read", "root": "proj", "path": "cat.txt"})

    def test_write_is_rejected(self):
        self.assertIsNone(RoomOrchestrator._parse_tool_marker(
            '[[MUSELINK:{"op":"write","root":"proj","path":"x"}]]'
        ))

    def test_traversal_is_rejected(self):
        self.assertIsNone(RoomOrchestrator._parse_tool_marker(
            '[[MUSELINK:{"op":"read","root":"proj","path":"..\\secret"}]]'
        ))

    def test_invalid_json_is_ignored(self):
        self.assertIsNone(RoomOrchestrator._parse_tool_marker("[[MUSELINK:{oops}]]"))


if __name__ == "__main__":
    unittest.main()
