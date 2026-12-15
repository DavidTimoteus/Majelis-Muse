"""Scheduled discussions runner with time windows, date ranges, and atomic dedup.

Adapted from chungvpn/musehub (MIT). Supports:
- daily, weekdays, weekly, interval (every N minutes)
- Daily active window (supports overnight e.g. 21:30–04:00)
- Date range (date_start..date_end)
- Atomic SQLite claim so restarts/multiple ticks never double-fire
- 15-minute grace window: older missed slots skip forward cleanly
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from typing import Final
from zoneinfo import ZoneInfo

from app import auditlog, database as db, db_v2
from app.events import bus

SCHEDULE_TYPES: Final[frozenset[str]] = frozenset({"daily", "weekdays", "weekly", "interval"})
GRACE_MINUTES: Final[int] = 15
TICK_SECONDS: Final[float] = 20.0
DEFAULT_TZ: Final[str] = "Asia/Jakarta"


class ScheduleError(ValueError):
    """Raised on invalid schedule definition."""


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except Exception as exc:
        raise ScheduleError(f"Zona waktu tidak valid: {name}") from exc


def _parse_hm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ScheduleError(f"Format jam harus HH:MM ({value!r}).")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScheduleError(f"Jam di luar rentang: {value!r}.")
    return time(hour, minute)


def _parse_weekdays(raw: str) -> set[int]:
    """1=Mon .. 7=Sun (ISO weekday)."""
    days: set[int] = set()
    for tok in (raw or "").split(","):
        tok = tok.strip()
        if tok:
            val = int(tok)
            if 1 <= val <= 7:
                days.add(val)
    return days


def _in_time_window(hm: time, start_s: str, end_s: str) -> bool:
    if not start_s and not end_s:
        return True
    start = _parse_hm(start_s) if start_s else time(0, 0)
    end = _parse_hm(end_s) if end_s else time(23, 59)
    if start <= end:
        return start <= hm <= end
    # Overnight window (e.g. 21:30–04:00)
    return hm >= start or hm <= end


def _in_date_range(d: date, start_s: str, end_s: str) -> bool:
    if start_s and d < date.fromisoformat(start_s):
        return False
    if end_s and d > date.fromisoformat(end_s):
        return False
    return True


def _next_interval_run(fields: dict, now_local: datetime, tz: ZoneInfo) -> str | None:
    interval = max(1, min(int(fields.get("interval_minutes") or 60), 1440))
    allowed_days = _parse_weekdays(fields.get("weekdays") or "1,2,3,4,5,6,7") or {1, 2, 3, 4, 5, 6, 7}
    date_start = (fields.get("date_start") or "").strip()
    date_end = (fields.get("date_end") or "").strip()
    win_start = (fields.get("window_start") or "").strip()
    win_end = (fields.get("window_end") or "").strip()
    step = interval if not win_start else min(interval, 15)
    candidate = (now_local + timedelta(minutes=interval)).replace(second=0, microsecond=0)
    for _ in range(60 * 24 * 14):
        if date_end and candidate.date() > date.fromisoformat(date_end):
            return None
        if (
            _in_date_range(candidate.date(), date_start, date_end)
            and candidate.isoweekday() in allowed_days
            and _in_time_window(candidate.time(), win_start, win_end)
        ):
            return candidate.astimezone(timezone.utc).isoformat()
        candidate += timedelta(minutes=step)
    return None


def _calendar_days(stype: str, raw_weekdays: str) -> set[int]:
    if stype == "daily":
        return {1, 2, 3, 4, 5, 6, 7}
    if stype == "weekdays":
        return {1, 2, 3, 4, 5}
    days = _parse_weekdays(raw_weekdays or "1")
    if not days:
        raise ScheduleError("Pilih minimal satu hari untuk jadwal mingguan.")
    return days


def _next_calendar_run(fields: dict, now_local: datetime, tz: ZoneInfo) -> str | None:
    target_hm = _parse_hm(fields.get("time_hm") or "09:00")
    win_start = (fields.get("window_start") or "").strip()
    win_end = (fields.get("window_end") or "").strip()
    if not _in_time_window(target_hm, win_start, win_end):
        raise ScheduleError("Jam jadwal harus berada di dalam jendela waktu aktif.")
    allowed_days = _calendar_days(fields.get("schedule_type", "daily"), fields.get("weekdays") or "")
    date_start = (fields.get("date_start") or "").strip()
    date_end = (fields.get("date_end") or "").strip()
    day = now_local.date()
    for offset in range(366):
        cand_date = day + timedelta(days=offset)
        if date_end and cand_date > date.fromisoformat(date_end):
            return None
        if not _in_date_range(cand_date, date_start, date_end) or cand_date.isoweekday() not in allowed_days:
            continue
        cand_dt = datetime.combine(cand_date, target_hm, tzinfo=tz)
        if cand_dt > now_local:
            return cand_dt.astimezone(timezone.utc).isoformat()
    return None


def compute_next_run(fields: dict, *, after_utc: datetime | None = None) -> str | None:
    """Compute the next UTC ISO timestamp matching schedule rules, or None if expired."""
    stype = fields.get("schedule_type", "daily")
    if stype not in SCHEDULE_TYPES:
        raise ScheduleError(f"Tipe jadwal tidak valid: {stype}")
    tz = _tz(fields.get("timezone", DEFAULT_TZ))
    now_local = (after_utc or datetime.now(timezone.utc)).astimezone(tz)
    date_end = (fields.get("date_end") or "").strip()
    if date_end and now_local.date() > date.fromisoformat(date_end):
        return None
    if stype == "interval":
        return _next_interval_run(fields, now_local, tz)
    return _next_calendar_run(fields, now_local, tz)


def enqueue_scheduled_prompt(conn, room_id: str, prompt: str, label: str = "") -> int:
    """Insert owner-attributed message and queued task into the room."""
    if not db.get_room(conn, room_id):
        raise ScheduleError(f"Ruang {room_id} tidak ditemukan.")
    prefix = f"[Terjadwal: {label}] " if label else ""
    db.add_message(conn, room_id, "owner", "Owner", f"{prefix}{prompt}", "user")
    deadline = (datetime.now(timezone.utc) + timedelta(seconds=600)).isoformat()
    task_id = db.create_task(conn, room_id, prompt, "auto", deadline_at=deadline)
    bus.publish("message.created", {"room_id": room_id, "task_id": task_id})
    return task_id


class DiscussionScheduler:
    def __init__(self, *, tick_seconds: float = TICK_SECONDS) -> None:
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
            except Exception as exc:
                auditlog.log_event("scheduler_tick_error", error=str(exc))
            await asyncio.sleep(self.tick_seconds)

    def tick_once(self, *, now_utc: datetime | None = None) -> int:
        now = now_utc or datetime.now(timezone.utc)
        fired = 0
        with db.get_db() as conn:
            schedules = db_v2.list_schedules(conn)
            for item in schedules:
                if not item.get("enabled") or not item.get("next_run_at"):
                    continue
                due = datetime.fromisoformat(item["next_run_at"])
                if due.tzinfo is None:
                    due = due.replace(tzinfo=timezone.utc)
                if now < due:
                    continue
                new_next = compute_next_run(item, after_utc=now)
                if not db_v2.claim_due_schedule(conn, item["id"], item["next_run_at"], new_next):
                    continue
                # Skip stale missed slot beyond grace window without re-firing old prompts.
                if (now - due) > timedelta(minutes=GRACE_MINUTES):
                    db_v2.record_schedule_result(conn, item["id"], "skipped_missed", "Lewat masa tenggang 15 menit")
                    continue
                try:
                    task_id = enqueue_scheduled_prompt(conn, item["room_id"], item["prompt"], item.get("name", ""))
                    db_v2.record_schedule_result(conn, item["id"], "ok", "")
                    auditlog.log_event("schedule_fired", schedule_id=item["id"], room=item["room_id"], task_id=task_id)
                    fired += 1
                except Exception as exc:
                    db_v2.record_schedule_result(conn, item["id"], "error", str(exc)[:100])
                bus.publish("schedules.changed", {"room_id": item["room_id"], "schedule_id": item["id"]})
        return fired
