"""Tests for Talk to Muse native voice endpoints, WAV wrapping, and zero-innerHTML UI."""

from __future__ import annotations

import io
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub
from app.muse_client import clean_text_for_speech, pcm_l16_to_wav


class TalkToMuseVoiceTests(unittest.TestCase):
    def test_pcm_l16_to_wav_produces_valid_24khz_mono_header(self):
        pcm = b"\x00\x00\x05\x00\xfb\xff" * 400
        wav_bytes = pcm_l16_to_wav(pcm, sample_rate=24000, channels=1)
        self.assertEqual(wav_bytes[:4], b"RIFF")
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 24000)
            self.assertEqual(wf.readframes(wf.getnframes()), pcm)

    def test_clean_text_for_speech_strips_markdown(self):
        raw = "**Halo** [Boss](https://muse.ai)! Lihat ```print(1)``` ya `ok`."
        cleaned = clean_text_for_speech(raw)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("```", cleaned)
        self.assertNotIn("https://muse.ai", cleaned)
        self.assertIn("Halo Boss", cleaned)
        self.assertIn("(kode terlampir)", cleaned)

    def test_voice_api_endpoints_and_ui(self):
        fake_wav = pcm_l16_to_wav(b"\x00\x00" * 100, 24000, 1)
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "up"))
            with (
                patch.object(db, "DB_FILE", td_path / "voice.db"),
                patch.object(main, "HUB", hub),
                patch.object(main.KEEPALIVE, "start", lambda: None),
                patch.object(main.SCHEDULER, "start", lambda: None),
                patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}),
            ):
                db.init_db()
                with db.get_db() as conn:
                    ct = hub.secrets.encrypt("hatch_sess=qa1", b"acct:v1")
                    db.upsert_account(conn, account_id="v1", name="VoiceBot", ciphertext=ct)

                client = TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
                with (
                    patch.object(hub, "voice_info", AsyncMock(return_value={
                        "active": {"voice_id": "v_upbeat", "voice_name": "Upbeat Trophy"},
                        "voices": [{"id": "v_aria", "name": "Aria", "tone": "Warm"}],
                    })),
                    patch.object(hub, "set_voice", AsyncMock(return_value={"ok": True})),
                    patch.object(hub, "speak_text", AsyncMock(return_value=fake_wav)),
                ):
                    r1 = client.get("/api/accounts/v1/voice")
                    self.assertEqual(r1.status_code, 200)
                    self.assertEqual(r1.json()["active"]["voice_name"], "Upbeat Trophy")

                    r2 = client.post("/api/accounts/v1/voice", json={"voice_id": "v_aria", "voice_name": "Aria"})
                    self.assertEqual(r2.status_code, 200)

                    r3 = client.post("/api/accounts/v1/voice/speak", json={"text": "Halo Boss"})
                    self.assertEqual(r3.status_code, 200)
                    self.assertEqual(r3.headers["content-type"], "audio/wav")
                    self.assertEqual(r3.content[:4], b"RIFF")

                    # Empty text rejected
                    self.assertEqual(client.post("/api/accounts/v1/voice/speak", json={"text": ""}).status_code, 422)

        static = Path(__file__).parent.parent / "app" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        for token in ("talkModal", "openTalkRailBtn", "roomTalkBtn", "talkMicBtn", "talkVoiceSelect", "talkLoopToggle"):
            self.assertIn(token, html)
        self.assertNotIn("innerHTML", (static / "voice.js").read_text(encoding="utf-8"))

    def test_delta_presentation_media_extracted_without_text_pollution(self):
        from app.muse_client import MuseAccountClient, event_resources, is_assistant_media_event, is_assistant_reply

        ev_text = {
            "seq": 251,
            "event_name": "message.assistant",
            "role": "assistant",
            "display_text": "Ini empat gambar avatar yang tadi kubuat.",
            "payload": {"display_text": "Ini empat gambar avatar yang tadi kubuat."},
        }
        ev_media = {
            "seq": 252,
            "event_name": "delta.presentation",
            "role": "assistant",
            "display_text": "Avatar 1, Avatar 2",
            "payload": {
                "data": {
                    "fallback_text": "![A1](sandbox://workspace/avatars/a1.webp)",
                    "images": [
                        {"path": "sandbox://workspace/avatars/a1.webp", "mime": "image/webp"},
                        {"path": "sandbox://workspace/avatars/a2.webp", "mime": "image/webp"},
                    ],
                }
            },
        }
        self.assertTrue(is_assistant_reply(ev_text))
        self.assertFalse(is_assistant_reply(ev_media))
        self.assertTrue(is_assistant_media_event(ev_media))
        self.assertEqual(event_resources(ev_media), ["workspace/avatars/a1.webp", "workspace/avatars/a2.webp"])

        c = MuseAccountClient("hatch_sess=qa", vm_id="vm-fake")
        txt, refs = c._snapshot_from_history({"chat_events": [ev_text, ev_media]}, baseline=250)
        self.assertEqual(txt, "Ini empat gambar avatar yang tadi kubuat.")
        self.assertEqual(refs, ["workspace/avatars/a1.webp", "workspace/avatars/a2.webp"])

    def test_serve_media_inline_preview_and_optional_download(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            store = AttachmentStore(td_path / "up")
            saved = store.save("preview.webp", b"RIFF\x10\x00\x00\x00WEBPVP8 ", "image/webp")
            with (
                patch.object(db, "DB_FILE", td_path / "media.db"),
                patch.object(main, "UPLOAD_STORE", store),
                patch.object(main.KEEPALIVE, "start", lambda: None),
                patch.object(main.SCHEDULER, "start", lambda: None),
                patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}),
            ):
                db.init_db()
                with db.get_db() as conn:
                    rid = db.create_room(conn, "MediaRoom", "group", [])
                    att = db.add_attachment(conn, rid, saved)
                client = TestClient(main.app, base_url="http://127.0.0.1:8765")
                r_inline = client.get(f"/api/media/{att['id']}")
                self.assertEqual(r_inline.status_code, 200)
                self.assertTrue(r_inline.headers.get("content-disposition", "").startswith("inline"))
                r_dl = client.get(f"/api/media/{att['id']}?download=1")
                self.assertEqual(r_dl.status_code, 200)
                self.assertTrue(r_dl.headers.get("content-disposition", "").startswith("attachment"))


if __name__ == "__main__":
    unittest.main()
