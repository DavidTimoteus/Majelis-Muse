"""Background session keepalive & vm_id backfill for connected muse.ai accounts."""

from __future__ import annotations

import asyncio
import logging
import time

from app import db
from app.events import bus
from app.muse_client import classify_error, fetch_session_info
from app.proxy_utils import sanitize_error_text

log = logging.getLogger("majelis.keepalive")


class SessionKeepalive:
    """Periodically pings muse.ai /api/session to keep sessions fresh and backfill vm_id."""

    def __init__(self, hub, *, interval_seconds: float = 10_800.0, startup_delay: float = 4.0) -> None:
        self.hub = hub
        self.interval_seconds = interval_seconds
        self.startup_delay = startup_delay
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def aclose(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        try:
            await asyncio.sleep(self.startup_delay)
            while True:
                await self.ping_all_once()
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            return

    async def _ping_one(self, acct: dict, sem: asyncio.Semaphore) -> bool:
        aid = acct["id"]
        async with sem:
            try:
                cookies = self.hub.secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{aid}".encode("utf-8"))
                real_proxy = self.hub.resolve_proxy(acct)
                _t0 = time.monotonic()
                info = await asyncio.wait_for(
                    asyncio.to_thread(
                        fetch_session_info,
                        cookies,
                        proxy_url=real_proxy,
                        on_cookie_refresh=self.hub._make_cookie_saver(aid),
                    ),
                    timeout=40,
                )
                vm_id = str(info.get("vm_id") or acct.get("vm_id") or "")
                with db.get_db() as conn:
                    db.set_account_status(conn, aid, "online", error="", vm_id=vm_id or None)
                    db.set_latency(conn, aid, (time.monotonic() - _t0) * 1000)
                await self.hub.sync_usage(aid)
                return True
            except Exception as exc:
                clean = sanitize_error_text(str(exc))
                log.debug("keepalive failed for %s: %s", aid, clean)
                with db.get_db() as conn:
                    db.set_account_status(conn, aid, "error", error=f"[{classify_error(clean)}] {clean}"[:240])
                return False
            finally:
                bus.publish("accounts.changed", {"account_id": aid})

    async def ping_all_once(self) -> int:
        with db.get_db() as conn:
            accounts = [a for a in db.list_accounts(conn, include_secret=True) if a.get("enabled", 1)]
        sem = asyncio.Semaphore(4)
        results = await asyncio.gather(*(self._ping_one(a, sem) for a in accounts))
        return sum(1 for ok in results if ok)
