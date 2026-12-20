"""Regression tests for v8.2 real-time /chat/subscribe push streaming & instant completion."""

from __future__ import annotations

import unittest

from app.muse_client import (
    IDLE_CLOSE_SECONDS,
    MuseAccountClient,
    _drain_ndjson,
    _SubscribeTracker,
    is_event_completed,
)


class StreamingProtocolTests(unittest.TestCase):
    def test_idle_close_keeps_tunnel_warm(self):
        self.assertGreaterEqual(IDLE_CLOSE_SECONDS, 60.0)
        self.assertLessEqual(IDLE_CLOSE_SECONDS, 120.0)

    def test_is_event_completed(self):
        self.assertTrue(is_event_completed({"payload": {"status": "completed"}}))
        self.assertTrue(is_event_completed({"status": "done"}))
        self.assertFalse(is_event_completed({"payload": {"status": "running"}}))
        self.assertFalse(is_event_completed({"event_name": "message.assistant"}))

    def test_drain_ndjson_handles_split_and_multi_line_chunks(self):
        buf = bytearray()
        self.assertEqual(_drain_ndjson(buf, b'{"event":"delta.text_append","pay'), [])
        evs = _drain_ndjson(buf, b'load":{"text":"hi"}}\n{"event":"delta.message_done"}\n')
        self.assertEqual(len(evs), 2)
        self.assertEqual(evs[0]["payload"]["text"], "hi")
        self.assertEqual(evs[1]["event"], "delta.message_done")

    def test_subscribe_tracker_live_deltas_self_correction_and_replay_isolation(self):
        tr = _SubscribeTracker("sid-1", after_seq=100)
        # Replayed stale assistant event before turn starts must be ignored
        self.assertIsNone(tr.apply({
            "event": "message.assistant",
            "payload": {"session_id": "sid-1", "message_id": "old-1", "message_seq": 99, "display_text": "LAMA", "status": "completed"},
        }))
        self.assertFalse(tr.done)
        # Start + incremental tokens
        self.assertIsNone(tr.apply({
            "event": "delta.message_start",
            "payload": {"session_id": "sid-1", "message_id": "m-new", "message_seq": 102},
        }))
        self.assertEqual(tr.apply({
            "event": "delta.text_append",
            "payload": {"session_id": "sid-1", "message_id": "m-new", "text": "2."},
        }), "2.")
        self.assertEqual(tr.apply({
            "event": "delta.text_append",
            "payload": {"session_id": "sid-1", "message_id": "m-new", "text": "792 km/s"},
        }), "2.792 km/s")
        # Media presentation captured without polluting text
        tr.apply({
            "event": "delta.presentation",
            "payload": {"session_id": "sid-1", "data": {"images": [{"url": "sandbox://outputs/light.png"}]}},
        })
        self.assertEqual(tr.refs, ["outputs/light.png"])
        # Authoritative done replaces self-corrected text & marks done immediately
        self.assertEqual(tr.apply({
            "event": "delta.message_done",
            "payload": {"session_id": "sid-1", "message_id": "m-new", "message_seq": 102, "display_text": "299.792 km/s"},
        }), "299.792 km/s")
        self.assertTrue(tr.done)
        self.assertEqual(tr.last_seq, 102)
        # Late replayed message.assistant must NOT append duplicate text
        self.assertIsNone(tr.apply({
            "event": "message.assistant",
            "payload": {"session_id": "sid-1", "message_id": "other-id", "message_seq": 103, "display_text": "LAMA", "status": "completed"},
        }))
        self.assertEqual(tr.current_text(), "299.792 km/s")

    def test_subscribe_tracker_ignores_other_sessions(self):
        tr = _SubscribeTracker("sid-A", after_seq=1)
        self.assertIsNone(tr.apply({
            "event": "delta.text_append",
            "payload": {"session_id": "sid-B", "message_id": "m-b", "text": "salah"},
        }))
        self.assertEqual(tr.current_text(), "")


class FastFallbackAndCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_poll_history_exits_immediately_on_completed(self):
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
        calls = 0

        class _GW:
            def call_json(self, method, *, query=None, body=None, path_params=None, timeout=40.0):
                nonlocal calls
                calls += 1
                return {
                    "chat_events": [{
                        "seq": 5,
                        "event_name": "message.assistant",
                        "payload": {"display_text": "Cepat!", "status": "completed"},
                    }]
                }

        text, refs = await c._poll_history(_GW(), "s1", 4, None, None, 10.0)
        self.assertEqual(text, "Cepat!")
        self.assertEqual(refs, [])
        self.assertEqual(calls, 1)

    async def test_reply_once_skips_redundant_hist_before_with_cached_seq(self):
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
        calls: list[str] = []

        class _StreamGW:
            vm_id = "vm-1"

            def call_json(self, method, **_kw):
                calls.append(method)
                return {"chat_events": [{"seq": 10, "event_name": "message.assistant", "content": "prev"}]}

            def stream_reply(self, sid, body, *, after_seq=0, on_delta=None, is_cancelled=None, timeout=210.0):
                calls.append(f"stream:{after_seq}")
                if on_delta:
                    on_delta("Balasan instan")
                return "Balasan instan", [], after_seq + 2

            def upload_file(self, *a, **kw):
                pass

            def close(self):
                pass

        c._gw = _StreamGW()
        c._last_used = 1e12
        # Turn 1: cold session -> queries chat.history once
        r1 = await c._reply_once("Hi", session_id="s-warm", attachments=None, on_delta=None, cancel_event=None, timeout=10.0)
        self.assertEqual(r1.text, "Balasan instan")
        self.assertEqual(calls, ["chat.history", "stream:10"])
        self.assertEqual(c._session_seq["s-warm"], 12)
        # Turn 2: warm session -> skips chat.history completely!
        calls.clear()
        r2 = await c._reply_once("Lagi", session_id="s-warm", attachments=None, on_delta=None, cancel_event=None, timeout=10.0)
        self.assertEqual(r2.text, "Balasan instan")
        self.assertEqual(calls, ["stream:12"])


if __name__ == "__main__":
    unittest.main()
