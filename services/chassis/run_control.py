"""云端任务上下文：绑定 user_id、取消信号、实时插话（steer）与引用收集。"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Awaitable, Callable


@dataclass
class RunControl:
    run_id: str
    session_id: str
    user_id: str
    emit: Callable[[dict], Awaitable[None]]
    steers: list[str] = field(default_factory=list)
    citations: list[dict] = field(default_factory=list)
    task: asyncio.Task | None = None
    cancel_requested: bool = False
    worker_started: bool = False
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    status: str = "queued"

    def push_steer(self, text: str) -> bool:
        cleaned = str(text or "").strip()
        if not cleaned or self.cancel_requested or self.finished.is_set():
            return False
        self.steers.append(cleaned)
        return True

    def drain_steers(self) -> list[str]:
        items, self.steers = self.steers, []
        return items

    def add_citation(self, title: str, url: str = "", source: str = "") -> None:
        key = (url or source or title).strip()
        if not key:
            return
        if not any((c.get("url") or c.get("source") or c.get("title")) == key for c in self.citations):
            self.citations.append({"title": title[:120], "url": url, "source": source})


CURRENT_RUN: ContextVar[RunControl | None] = ContextVar("trout_current_run", default=None)


def current_run() -> RunControl:
    control = CURRENT_RUN.get()
    if control is None:
        raise RuntimeError("当前不在活动任务上下文中")
    return control
