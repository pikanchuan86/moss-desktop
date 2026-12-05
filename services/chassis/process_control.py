"""只管理本任务启动的进程组，取消/超时/服务退出时完整回收。"""

from __future__ import annotations

import asyncio
import os
import signal
from contextlib import suppress

_PROCESSES: set[asyncio.subprocess.Process] = set()


def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, sig)


async def terminate(proc: asyncio.subprocess.Process) -> None:
    _signal_group(proc, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), 1.0)
    except asyncio.TimeoutError:
        pass
    # shell 可能已退出，但同组孙进程仍存活；不能只看 shell.returncode。
    _signal_group(proc, signal.SIGKILL)
    await proc.wait()


async def shutdown_processes() -> None:
    await asyncio.gather(*(terminate(proc) for proc in list(_PROCESSES)), return_exceptions=True)


async def run_process(*args: str, timeout: float = 60, **kwargs):
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, start_new_session=True,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **kwargs,
    ))
    try:
        proc = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        # 取消恰好发生在 fork/exec 之间，也必须拿到句柄并清理。
        proc = await spawn
        await terminate(proc)
        raise
    _PROCESSES.add(proc)
    communicate = asyncio.create_task(proc.communicate())
    try:
        stdout, stderr = await asyncio.wait_for(asyncio.shield(communicate), timeout)
        return proc.returncode, stdout, stderr
    except (asyncio.CancelledError, asyncio.TimeoutError):
        cleanup = asyncio.create_task(terminate(proc))
        await asyncio.shield(cleanup)
        with suppress(Exception):
            await asyncio.wait_for(asyncio.shield(communicate), 2)
        raise
    finally:
        _PROCESSES.discard(proc)
        if not communicate.done():
            communicate.cancel()
            with suppress(asyncio.CancelledError):
                await communicate
