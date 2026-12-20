"""Scheduled discussions runner for multi-account Muse rooms."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from typing import Final
from zoneinfo import ZoneInfo

from app import db
from app.events import bus

SCHEDULE_TYPES: Final[frozenset[str]] = frozenset({"daily", "weekdays", "weekly", "interval"})
GRACE_MINUTES: Final[int] = 15
DEFAULT_TZ: Final[str] = "Asia/Jakarta"
log = logging.getLogger("majelis.scheduler")


class ScheduleError(ValueError):
    pass


def _parse_hm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ScheduleError("Format jam harus HH:MM.")
    try:
        return time(int(parts[0]), int(parts[1]))
    except ValueError as exc:
        raise ScheduleError("Format jam harus HH:MM (00:00-23:59).") from exc


def _parse_days(raw: str) -> set[int]:
    days: set[int] = set()
    for tok in (raw or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            day = int(tok)
        except ValueError as exc:
            raise ScheduleError("Hari harus angka 1-7 dipisah koma.") from exc
        if not 1 <= day <= 7:
            raise ScheduleError("Hari harus angka 1-7 dipisah koma.")
        days.add(day)
    return days


def _in_window(hm: time, start_s: str, end_s: str) -> bool:
    if not start_s and not end_s:
        return True
    s = _parse_hm(start_s) if start_s else time(0, 0)
    e = _parse_hm(end_s) if end_s else time(23, 59)
    return (s <= hm <= e) if s <= e else (hm >= s or hm <= e)


def compute_next_run(fields: dict, *, after_utc: datetime | None = None) -> str | None:
    stype = fields.get("schedule_type", "daily")
    if stype not in SCHEDULE_TYPES:
        raise ScheduleError(f"Tipe jadwal tidak valid: {stype}")
    try:
        tz = ZoneInfo(fields.get("timezone") or DEFAULT_TZ)
    except Exception as exc:
        raise ScheduleError("Zona waktu tidak dikenal.") from exc
    now_local = (after_utc or datetime.now(timezone.utc)).astimezone(tz)
    win_s, win_e = (fields.get("window_start") or "").strip(), (fields.get("window_end") or "").strip()

    if stype == "interval":
        interval = max(1, min(int(fields.get("interval_minutes") or 60), 1440))
        days = _parse_days(fields.get("weekdays") or "1,2,3,4,5,6,7") or {1, 2, 3, 4, 5, 6, 7}
        cand = (now_local + timedelta(minutes=interval)).replace(second=0, microsecond=0)
        for _ in range(60 * 24 * 7):
            if cand.isoweekday() in days and _in_window(cand.time(), win_s, win_e):
                return cand.astimezone(timezone.utc).isoformat()
            cand += timedelta(minutes=min(interval, 15))
        return None

    hm = _parse_hm(fields.get("time_hm") or "09:00")
    days = {1, 2, 3, 4, 5, 6, 7} if stype == "daily" else ({1, 2, 3, 4, 5} if stype == "weekdays" else _parse_days(fields.get("weekdays") or "1"))
    for offset in range(14):
        d = now_local.date() + timedelta(days=offset)
        if d.isoweekday() not in days:
            continue
        dt = datetime.combine(d, hm, tzinfo=tz)
        if dt > now_local:
            return dt.astimezone(timezone.utc).isoformat()
    return None


class DiscussionScheduler:
    def __init__(self, hub, *, tick_seconds: float = 20.0) -> None:
        self.hub = hub
        self.tick_seconds = tick_seconds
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
        while True:
            try:
                self.tick_once()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(self.tick_seconds)

    def _room_has_awake_member(self, conn, room_id: str) -> bool:
        room = db.get_room(conn, room_id)
        if not room:
            return False
        return any(m.get("enabled", 1) for m in (room.get("members") or []))

    def tick_once(self, *, now_utc: datetime | None = None) -> int:
        now = now_utc or datetime.now(timezone.utc)
        fired = 0
        with db.get_db() as conn:
            for item in db.list_schedules(conn):
                if not item.get("enabled") or not item.get("next_run_at"):
                    continue
                due = datetime.fromisoformat(item["next_run_at"])
                if due.tzinfo is None:
                    due = due.replace(tzinfo=timezone.utc)
                if now < due:
                    continue
                nxt = compute_next_run(item, after_utc=now)
                if not db.claim_due_schedule(conn, item["id"], item["next_run_at"], nxt):
                    continue
                if (now - due) > timedelta(minutes=GRACE_MINUTES):
                    db.record_schedule_result(conn, item["id"], "skipped", "Lewat 15 menit")
                    continue
                if not self._room_has_awake_member(conn, item["room_id"]):
                    db.record_schedule_result(conn, item["id"], "skipped", "Semua akun tidur")
                    continue
                try:
                    self._dispatch_schedule(conn, item)
                    db.record_schedule_result(conn, item["id"], "ok")
                    fired += 1
                except Exception as exc:
                    db.record_schedule_result(conn, item["id"], "error", str(exc)[:100])
                bus.publish("schedules.changed", {"room_id": item["room_id"]})
        return fired

    def _dispatch_schedule(self, conn, item: dict) -> None:
        if item.get("isolated"):
            room = db.get_room(conn, item["room_id"])
            members = [m for m in ((room or {}).get("members") or []) if m.get("enabled", 1)]
            if room and room.get("kind") == "direct" and len(members) == 1 and hasattr(self.hub, "run_isolated_prompt"):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self.hub.run_isolated_prompt(members[0]["id"], item["prompt"]))
                    return
                except RuntimeError:
                    pass
        self.hub.submit_user_message(item["room_id"], item["prompt"])
