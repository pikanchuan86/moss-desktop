"""主动值班调度器：按间隔或每日时刻自动跑任务并把成果投递到收件箱。"""

from __future__ import annotations

import asyncio
import datetime
from contextlib import suppress
from typing import Awaitable, Callable

from store import create_inbox_item, create_session, get_schedule, get_session, list_schedules, update_schedule

_TASK: asyncio.Task | None = None
_RUNNING: set[str] = set()


def compute_next_run(interval_minutes: int = 0, daily_time: str = "", *, now: datetime.datetime | None = None) -> str:
    cur = now or datetime.datetime.now(datetime.timezone.utc)
    if daily_time and ":" in daily_time:
        try:
            hh, mm = (int(x) for x in daily_time.strip().split(":", 1))
            local_now = datetime.datetime.now().astimezone()
            candidate = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if candidate <= local_now:
                candidate += datetime.timedelta(days=1)
            return candidate.astimezone(datetime.timezone.utc).isoformat()
        except Exception:
            pass
    if interval_minutes and interval_minutes > 0:
        return (cur + datetime.timedelta(minutes=max(1, int(interval_minutes)))).isoformat()
    return ""


async def execute_schedule(schedule_id: str, runner: Callable[[dict, str], Awaitable[tuple[str, str]]]) -> dict:
    sched = get_schedule(schedule_id)
    if not sched:
        raise KeyError("schedule not found")
    if schedule_id in _RUNNING:
        return {"ok": False, "error": "该定时任务正在运行中"}
    _RUNNING.add(schedule_id)
    try:
        sid = sched.get("session_id") or ""
        if not sid or not get_session(sid):
            s = create_session(f"值班 · {sched['title']}", working_dir=sched.get("working_dir") or "", provider=sched.get("provider") or "auto")
            sid = s["id"]
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        nxt = compute_next_run(sched.get("interval_minutes") or 0, sched.get("daily_time") or "")
        update_schedule(schedule_id, session_id=sid, last_run_at=now_iso, next_run_at=nxt, last_status="running")
        status, content = await runner(sched, sid)
        update_schedule(schedule_id, last_status=status)
        item = create_inbox_item(
            f"{sched['title']}" + ("（失败）" if status != "ok" else ""),
            content or f"任务结束（{status}）",
            schedule_id=schedule_id,
            session_id=sid,
        )
        return {"ok": status == "ok", "status": status, "sessionId": sid, "inboxItem": item}
    finally:
        _RUNNING.discard(schedule_id)


async def _loop(runner: Callable[[dict, str], Awaitable[tuple[str, str]]]) -> None:
    while True:
        await asyncio.sleep(30)
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for sched in list_schedules():
            if not sched.get("enabled") or sched["id"] in _RUNNING:
                continue
            nxt = sched.get("next_run_at") or ""
            if nxt and nxt <= now_iso:
                asyncio.create_task(execute_schedule(sched["id"], runner))


def start_scheduler(runner: Callable[[dict, str], Awaitable[tuple[str, str]]]) -> None:
    global _TASK
    if _TASK is None or _TASK.done():
        _TASK = asyncio.create_task(_loop(runner))


async def stop_scheduler() -> None:
    global _TASK
    if _TASK and not _TASK.done():
        _TASK.cancel()
        with suppress(asyncio.CancelledError):
            await _TASK
    _TASK = None
