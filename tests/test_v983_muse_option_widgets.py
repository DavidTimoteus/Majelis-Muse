"""Tests for v9.8.3: muse.ai interactive text-option widgets (hatch_widget),
follow-up widget capture during live streaming & trailing history merge,
side-chat history preservation, and zero innerHTML.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from app.muse_client import (
    MuseAccountClient,
    _SubscribeTracker,
    _vm_event_to_msg,
    event_text,
)

LIVE_WIDGET_EVENT = {
    "seq": 438,
    "event_name": "message.assistant",
    "message_id": "assistant-msg-01a29627",
    "occurred_at_ms": 1797815480464,
    "payload": {
        "session_id": "sid-1",
        "message_id": "assistant-msg-01a29627",
        "chat_event_seq": 438,
        "display_text": (
            "Tinggal Mr. pilih cara membuka blocker-nya.\n\n"
            "[[hatch_widget:widget-06826934-7718-4da8-a95e-38c2e108d9d5]]"
        ),
        "widgets": [
            {
                "kind": "option",
                "widget_id": "widget-06826934-7718-4da8-a95e-38c2e108d9d5",
                "data": {
                    "button_style": "dotted_lines",
                    "options": [
                        "Saya lampirkan draft awal thumbnail-kof-tes1-2x3-v11.jpg, mustein polish sesuai brief",
                        "Saya lampirkan versi watermarked saja sebagai referensi, watermark tidak boleh ikut ke final",
                        "Izinkan mustein buat konsep baru dari nol tanpa kunci wajah host dan karakter",
                    ],
                },
                "fallback_text": "- Opsi 1\n- Opsi 2\n- Opsi 3",
            }
        ],
        "status": "completed",
    },
}


class TestV983MuseOptionWidgets(unittest.IsolatedAsyncioTestCase):
    def test_event_text_resolves_live_hatch_widget_options(self) -> None:
        out = event_text(LIVE_WIDGET_EVENT)
        self.assertIn("Tinggal Mr. pilih cara membuka blocker-nya.", out)
        self.assertIn("[PILIHAN-MUSE]", out)
        self.assertIn("[/PILIHAN-MUSE]", out)
        self.assertIn("- Saya lampirkan draft awal thumbnail-kof-tes1-2x3-v11.jpg", out)
        self.assertIn("- Izinkan mustein buat konsep baru dari nol", out)
        self.assertNotIn("[[hatch_widget:", out)

    def test_subscribe_tracker_captures_followup_option_widget_only(self) -> None:
        tr = _SubscribeTracker("sid-1", after_seq=435)
        tr.apply({
            "event": "delta.message_start",
            "payload": {"session_id": "sid-1", "message_id": "m-436", "message_seq": 436},
        })
        tr.apply({
            "event": "delta.text_append",
            "payload": {"session_id": "sid-1", "message_id": "m-436", "text": "Hasil belum ada."},
        })
        # Plain replayed assistant message must still be ignored
        self.assertIsNone(tr.apply({
            "event": "message.assistant",
            "payload": {"session_id": "sid-1", "message_id": "m-old", "message_seq": 437, "display_text": "LAMA"},
        }))
        # Fresh follow-up message carrying interactive option widget MUST be captured
        updated = tr.apply(LIVE_WIDGET_EVENT)
        self.assertIsNotNone(updated)
        self.assertIn("Hasil belum ada.", updated)
        self.assertIn("[PILIHAN-MUSE]", updated)
        self.assertEqual(tr.last_seq, 438)

    async def test_merge_trailing_widgets_captures_seq_after_stream(self) -> None:
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
        emitted: list[str] = []

        class _GW:
            def call_json(self, method, *, query=None, **_kw):
                return {
                    "chat_events": [
                        LIVE_WIDGET_EVENT,
                        {
                            "seq": 437,
                            "event_name": "delta.presentation",
                            "payload": {"data": {"file": {"path": "sandbox://workspace/brief.md"}}},
                        },
                    ]
                }

        merged_text, merged_refs, new_seq = await c._merge_trailing_widgets(
            _GW(), "sid-1", "Ringkasan awal.", [], 436, on_delta=emitted.append,
        )
        self.assertIn("Ringkasan awal.", merged_text)
        self.assertIn("[PILIHAN-MUSE]", merged_text)
        self.assertIn("workspace/brief.md", merged_refs)
        self.assertEqual(new_seq, 438)
        self.assertEqual(len(emitted), 1)

    def test_sidechat_history_preserves_option_widgets(self) -> None:
        msg, _pending = _vm_event_to_msg(LIVE_WIDGET_EVENT, "sid-1", "a1", "Muse (4)", "r1", [], 0)
        self.assertIsNotNone(msg)
        self.assertIn("[PILIHAN-MUSE]", msg["content"])
        self.assertNotIn("[[hatch_widget:", msg["content"])

    def test_frontend_zero_innerhtml_and_sw_v50(self) -> None:
        static = Path(__file__).parent.parent / "app" / "static"
        app_js = (static / "app.js").read_text(encoding="utf-8")
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("majelis-shell-v54", sw)
        self.assertIn("_extractMuseOptions", app_js)
        self.assertIn("muse-option-btn", app_js)
        self.assertNotIn("inner" + "HTML", app_js)


if __name__ == "__main__":
    unittest.main()
