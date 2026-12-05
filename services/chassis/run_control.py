"""一次任务的文件读取记录、审批与取消状态。审批只能由产品 API 回答。"""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable


class ApprovalDenied(RuntimeError):
    pass


@dataclass
class RunControl:
    run_id: str
    session_id: str
    emit: Callable[[dict], Awaitable[None]]
    reads: dict[Path, str] = field(default_factory=dict)
    approvals: dict[str, asyncio.Future] = field(default_factory=dict)
    task: asyncio.Task | None = None
    cancel_requested: bool = False
    worker_started: bool = False
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    status: str = "queued"

    async def approve(self, kind: str, title: str, detail: str) -> None:
        if self.cancel_requested:
            raise asyncio.CancelledError
        approval_id = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self.approvals[approval_id] = future
        try:
            await self.emit({
                "type": "approval", "runId": self.run_id, "approvalId": approval_id,
                "kind": kind, "title": title, "detail": detail,
            })
            if not await future:
                raise ApprovalDenied("用户拒绝了这次操作。不要换用其他工具重试。")
            if self.cancel_requested:
                raise asyncio.CancelledError
        finally:
            self.approvals.pop(approval_id, None)
            await self.emit({"type": "approval_resolved", "approvalId": approval_id,
                             "runId": self.run_id})

    def resolve(self, approval_id: str, approved: bool) -> bool:
        future = self.approvals.get(approval_id)
        if future is None or future.done() or self.cancel_requested:
            return False
        future.set_result(approved)
        return True


CURRENT_RUN: ContextVar[RunControl | None] = ContextVar("moss_current_run", default=None)


def current_run() -> RunControl:
    control = CURRENT_RUN.get()
    if control is None:
        raise ApprovalDenied("此操作需要通过 MOSS 任务执行，并由桌面确认授权。")
    return control
