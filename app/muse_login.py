"""Headless Playwright auto-login manager for muse.ai (zero visible windows, zero zombies).

Uses system Edge/Chrome when available (falling back to bundled Chromium),
isolates browser context per login attempt, and automatically reaps idle
sessions after TTL (default 300s).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


class BrowserLoginError(RuntimeError):
    """Raised when automated headless login cannot proceed."""


@dataclass
class _LoginSession:
    session_id: str
    email: str
    stage: str = "awaiting_code"
    created_at: float = field(default_factory=time.monotonic)
    pw: Any = None
    browser: Any = None
    context: Any = None
    page: Any = None


class BrowserLoginManager:
    def __init__(self, *, ttl_seconds: float = 300.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._sessions: dict[str, _LoginSession] = {}
        self._sweeper: asyncio.Task | None = None

    def start_sweeper(self) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep_loop())

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(30.0)
            now = time.monotonic()
            expired = [sid for sid, s in self._sessions.items() if (now - s.created_at) > self.ttl_seconds]
            for sid in expired:
                await self.cancel(sid)

    async def start(self, email: str) -> dict[str, Any]:
        email = email.strip()
        if not email or "@" not in email:
            raise BrowserLoginError("Masukkan alamat email muse.ai yang valid.")
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise BrowserLoginError("Playwright belum terpasang; gunakan metode tempel Cookie.") from exc

        sid = uuid.uuid4().hex[:16]
        sess = _LoginSession(session_id=sid, email=email)
        try:
            sess.pw = await async_playwright().start()
            browser = None
            for channel in ("msedge", "chrome", None):
                try:
                    kwargs: dict[str, Any] = {"headless": True}
                    if channel:
                        kwargs["channel"] = channel
                    browser = await sess.pw.chromium.launch(**kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                raise BrowserLoginError("Tidak ada browser Chromium/Edge yang dapat dijalankan secara headless.")
            sess.browser = browser
            sess.context = await browser.new_context()
            sess.page = await sess.context.new_page()
            await sess.page.goto("https://muse.ai/", wait_until="domcontentloaded", timeout=30_000)
            email_input = sess.page.locator("input[type='email'], input[name='email']").first
            await email_input.wait_for(state="visible", timeout=15_000)
            await email_input.fill(email)
            submit = sess.page.locator("button[type='submit']").first
            await submit.click()
            self._sessions[sid] = sess
            return {"session_id": sid, "stage": "awaiting_code", "ttl_seconds": int(self.ttl_seconds)}
        except Exception as exc:
            await self._close_session(sess)
            raise BrowserLoginError(f"Gagal memulai login Muse: {exc}") from exc

    async def complete(self, session_id: str, code_or_password: str) -> str:
        sess = self._sessions.get(session_id)
        if not sess:
            raise BrowserLoginError("Sesi login tidak ditemukan atau sudah kedaluwarsa.")
        try:
            field_loc = sess.page.locator("input[type='text'], input[type='password'], input[inputmode='numeric']").first
            await field_loc.wait_for(state="visible", timeout=10_000)
            await field_loc.fill(code_or_password.strip())
            submit = sess.page.locator("button[type='submit']").first
            await submit.click()
            await sess.page.wait_for_timeout(4_000)
            cookies = await sess.context.cookies("https://muse.ai")
            raw = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
            if "hatch_sess=" not in raw:
                raise BrowserLoginError("Verifikasi belum berhasil (hatch_sess belum diterima).")
            return raw
        finally:
            await self.cancel(session_id)

    async def cancel(self, session_id: str) -> None:
        sess = self._sessions.pop(session_id, None)
        if sess:
            await self._close_session(sess)

    @staticmethod
    async def _close_session(sess: _LoginSession) -> None:
        for obj, method in ((sess.context, "close"), (sess.browser, "close"), (sess.pw, "stop")):
            if obj is not None:
                try:
                    await getattr(obj, method)()
                except Exception:
                    pass

    async def aclose(self) -> None:
        if self._sweeper and not self._sweeper.done():
            self._sweeper.cancel()
        for sid in list(self._sessions.keys()):
            await self.cancel(sid)
