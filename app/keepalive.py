"""Background adaptive session keepalive & vm_id backfill for many muse.ai accounts (v8.8)."""

from __future__ import annotations

import asyncio
import logging
import random
import time

from app import db, resilience
from app.events import bus
from app.muse_client import classify_error, fetch_access_token, fetch_session_info
from app.proxy_utils import sanitize_error_text

log = logging.getLogger("majelis.keepalive")


class SessionKeepalive:
    """Periodically pings muse.ai /api/session with jitter, 3-state circuit breakers, and auto proxy failover."""

    def __init__(
        self,
        hub,
        *,
        interval_seconds: float = 10_800.0,
        startup_delay: float = 4.0,
        jitter_max_seconds: float = 2.0,
        tunnel_interval_seconds: float = 90.0,
    ) -> None:
        self.hub = hub
        self.interval_seconds = interval_seconds
        self.startup_delay = startup_delay
        self.jitter_max_seconds = jitter_max_seconds
        self.tunnel_interval_seconds = tunnel_interval_seconds
        self._task: asyncio.Task | None = None
        self._tunnel_task: asyncio.Task | None = None
        self._last_ping: dict[str, dict] = {}
        self._avatar_tried: dict[str, float] = {}

    def _maybe_backfill_avatar(self, acct: dict) -> None:
        aid = acct["id"]
        if acct.get("avatar_image") and acct.get("avatar_videos"):
            return
        now = time.monotonic()
        if (now - self._avatar_tried.get(aid, 0.0)) < 1800.0:
            return
        self._avatar_tried[aid] = now
        if hasattr(self.hub, "schedule_avatar_sync"):
            self.hub.schedule_avatar_sync(aid)

    def get_last_ping(self, account_id: str) -> dict | None:
        return self._last_ping.get(account_id)

    async def ping_account_now(self, account_id: str) -> dict:
        with db.get_db() as conn:
            accounts = db.list_accounts(conn, include_secret=True)
        acct = next((a for a in accounts if a["id"] == account_id), None)
        if not acct:
            return {"ok": False, "error": "Akun tidak ditemukan."}
        ok = await self._ping_one(acct, asyncio.Semaphore(1), skip_breaker=True, jitter=False)
        info = self._last_ping.get(account_id) or {}
        return {"ok": ok, **info}

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())
        if self._tunnel_task is None or self._tunnel_task.done():
            self._tunnel_task = asyncio.create_task(self._tunnel_loop())

    async def aclose(self) -> None:
        for task in (self._task, self._tunnel_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    async def _tunnel_loop(self) -> None:
        try:
            await asyncio.sleep(self.tunnel_interval_seconds)
            while True:
                if hasattr(self.hub, "keep_open_tunnels_warm"):
                    await self.hub.keep_open_tunnels_warm()
                await asyncio.sleep(self.tunnel_interval_seconds)
        except asyncio.CancelledError:
            return

    async def _loop(self) -> None:
        try:
            await asyncio.sleep(self.startup_delay)
            while True:
                await self.ping_all_once()
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            return

    def _should_skip_account(self, account_id: str) -> bool:
        with db.get_db() as conn:
            breaker = resilience.get_breaker(conn, "account", account_id)
        return breaker.get("state") == "open" and int(breaker.get("remaining_seconds") or 0) > 0

    async def _maybe_auto_failover(self, account_id: str, proxy_breaker: dict | None) -> None:
        if not proxy_breaker or proxy_breaker.get("state") != "open":
            return
        if proxy_breaker.get("last_domain") != "proxy_net":
            return
        try:
            res = await self.hub.auto_failover_proxy(account_id, verify_live=True, mark_old_dead=True)
            if res.get("ok"):
                log.info("auto-failover proxy %s: %s -> %s", account_id, res["old_proxy"], res["new_proxy_label"])
        except Exception as exc:
            log.debug("auto-failover skipped for %s: %s", account_id, exc)

    def _auth_refresh_kwargs(self, acct: dict) -> dict:
        aid = acct["id"]
        return {
            "proxy_url": self.hub.resolve_proxy(acct),
            "on_cookie_refresh": self.hub._make_cookie_saver(aid),
            "sso_jar": self.hub.resolve_sso_jar(acct) if hasattr(self.hub, "resolve_sso_jar") else None,
            "profile_dir": self.hub.profile_dir_for_account(aid) if hasattr(self.hub, "profile_dir_for_account") else None,
            "on_sso_refresh": self.hub._make_sso_saver(aid) if hasattr(self.hub, "_make_sso_saver") else None,
        }

    async def _ping_one(self, acct: dict, sem: asyncio.Semaphore, *, skip_breaker: bool = False, jitter: bool = True) -> bool:
        aid = acct["id"]
        if not skip_breaker and self._should_skip_account(aid):
            return False
        async with sem:
            if jitter and self.jitter_max_seconds > 0:
                await asyncio.sleep(random.uniform(0.0, self.jitter_max_seconds))  # noqa: S311 jitter
            _t0 = time.monotonic()
            try:
                cookies = self.hub.secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{aid}".encode("utf-8"))
                info = await asyncio.wait_for(
                    asyncio.to_thread(fetch_session_info, cookies, **self._auth_refresh_kwargs(acct)),
                    timeout=40,
                )
                lat_ms = int((time.monotonic() - _t0) * 1000)
                vm_id = str(info.get("vm_id") or acct.get("vm_id") or "")
                self.hub.put_cached_session_info(aid, info)
                with db.get_db() as conn:
                    self.hub._record_breaker_outcome(conn, aid, True)
                    db.set_account_status(conn, aid, "online", error="", vm_id=vm_id or None)
                    db.set_latency(conn, aid, lat_ms)
                self._last_ping[aid] = {"at": db.now_iso(), "ok": True, "latency_ms": lat_ms, "error": "", "vm_id": vm_id}
                await self.hub.sync_usage(aid)
                self._maybe_backfill_avatar(acct)
                return True
            except Exception as exc:
                lat_ms = int((time.monotonic() - _t0) * 1000)
                clean = sanitize_error_text(str(exc))
                err_msg = f"[{classify_error(clean)}] {clean}"[:240]
                log.debug("keepalive failed for %s: %s", aid, clean)
                self._last_ping[aid] = {"at": db.now_iso(), "ok": False, "latency_ms": lat_ms, "error": err_msg}
                with db.get_db() as conn:
                    acct_b, proxy_b = self.hub._record_breaker_outcome(conn, aid, False, err_msg)
                    if acct_b.get("state") == "open":
                        db.set_account_status(conn, aid, "error", error=err_msg)
                await self._maybe_auto_failover(aid, proxy_b)
                return False
            finally:
                bus.publish("accounts.changed", {"account_id": aid})

    async def _refresh_sleeping_auth_once(self, acct: dict, sem: asyncio.Semaphore) -> bool:
        """0-token sliding cookie refresh for disabled muse.ai accounts without waking their VM."""
        aid = acct["id"]
        if str(acct.get("last_error") or "").startswith("[auth]"):
            return False
        async with sem:
            try:
                cookies = self.hub.secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{aid}".encode("utf-8"))
                await asyncio.wait_for(
                    asyncio.to_thread(fetch_access_token, cookies, force_refresh=True, **self._auth_refresh_kwargs(acct)),
                    timeout=30,
                )
                return True
            except Exception as exc:
                log.debug("sleeping auth refresh skipped for %s: %s", aid, sanitize_error_text(str(exc)))
                return False

    async def ping_all_once(self) -> int:
        with db.get_db() as conn:
            all_accts = db.list_accounts(conn, include_secret=True)
        enabled = [a for a in all_accts if a.get("enabled", 1)]
        sleeping = [a for a in all_accts if not a.get("enabled", 1) and (a.get("kind") or "muse") == "muse"]
        sem = asyncio.Semaphore(4)
        results = await asyncio.gather(*(self._ping_one(a, sem) for a in enabled))
        if sleeping:
            sleep_sem = asyncio.Semaphore(2)
            await asyncio.gather(*(self._refresh_sleeping_auth_once(a, sleep_sem) for a in sleeping))
        return sum(1 for ok in results if ok)
