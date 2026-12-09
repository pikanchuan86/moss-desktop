"""一次任务的文件读取记录、权限档位、审批、插话与取消状态。"""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable


class ApprovalDenied(RuntimeError):
    pass


# 会话级临时放行记录（如用户点击“本会话允许同类”），仅存活在当前进程内存。
SESSION_ALLOWS: dict[str, set[str]] = {}


def clear_session_allows(session_id: str) -> None:
    SESSION_ALLOWS.pop(session_id, None)


@dataclass
class RunControl:
    run_id: str
    session_id: str
    emit: Callable[[dict], Awaitable[None]]
    working_dir: Path | None = None
    permission_mode: str = "strict"
    reads: dict[Path, str] = field(default_factory=dict)
    approvals: dict[str, asyncio.Future] = field(default_factory=dict)
    approval_kinds: dict[str, str] = field(default_factory=dict)
    steers: list[str] = field(default_factory=list)
    task: asyncio.Task | None = None
    cancel_requested: bool = False
    worker_started: bool = False
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    status: str = "queued"

    def is_session_allowed(self, kind: str) -> bool:
        return kind in SESSION_ALLOWS.get(self.session_id, set())

    def push_steer(self, text: str) -> bool:
        cleaned = str(text or "").strip()
        if not cleaned or self.cancel_requested or self.finished.is_set():
            return False
        self.steers.append(cleaned)
        return True

    def drain_steers(self) -> list[str]:
        items, self.steers = self.steers, []
        return items

    async def approve(self, kind: str, title: str, detail: str, *, allow_session_scope: bool = True) -> None:
        if self.cancel_requested:
            raise asyncio.CancelledError
        if allow_session_scope and kind != "protected_file" and self.is_session_allowed(kind):
            return
        approval_id = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self.approvals[approval_id] = future
        self.approval_kinds[approval_id] = kind
        try:
            await self.emit({
                "type": "approval", "runId": self.run_id, "approvalId": approval_id,
                "kind": kind, "title": title, "detail": detail,
                "canAllowSession": allow_session_scope and kind != "protected_file",
            })
            if not await future:
                raise ApprovalDenied("用户拒绝了这次操作。不要换用其他工具重试。")
            if self.cancel_requested:
                raise asyncio.CancelledError
        finally:
            self.approvals.pop(approval_id, None)
            self.approval_kinds.pop(approval_id, None)
            await self.emit({"type": "approval_resolved", "approvalId": approval_id, "runId": self.run_id})

    def resolve(self, approval_id: str, approved: bool, scope: str = "once") -> bool:
        future = self.approvals.get(approval_id)
        if future is None or future.done() or self.cancel_requested:
            return False
        kind = self.approval_kinds.get(approval_id, "")
        if approved and scope == "session" and kind and kind != "protected_file":
            SESSION_ALLOWS.setdefault(self.session_id, set()).add(kind)
        future.set_result(approved)
        return True


CURRENT_RUN: ContextVar[RunControl | None] = ContextVar("moss_current_run", default=None)


def current_run() -> RunControl:
    control = CURRENT_RUN.get()
    if control is None:
        raise ApprovalDenied("此操作需要通过 MOSS 任务执行，并由桌面确认授权。")
    return control
