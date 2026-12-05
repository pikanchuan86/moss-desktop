from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

CHASSIS_DIR = Path(__file__).resolve().parents[1]
if str(CHASSIS_DIR) not in sys.path:
    sys.path.insert(0, str(CHASSIS_DIR))

import codex_harness


def envelope(session_id: str = "session-1") -> dict:
    return {
        "metadata": {"requestId": "request-1"},
        "sessionId": session_id,
        "model": {"provider": "codex-harness"},
        "messages": [{"role": "user", "content": "hello"}],
        "context": {},
    }


class FakeTurn:
    def __init__(self, events=None, wait_forever: bool = False):
        self.id = "turn-1"
        self.events = events or []
        self.wait_forever = wait_forever
        self.stopped = asyncio.Event()
        self.interrupt = AsyncMock(side_effect=self.stopped.set)

    async def stream(self):
        for event in self.events:
            yield event
        if self.wait_forever:
            await self.stopped.wait()
            yield SimpleNamespace(method="turn/completed", payload=SimpleNamespace(
                turn=SimpleNamespace(status=SimpleNamespace(value="interrupted"), error=None)))


class FakeThread:
    id = "thread-1"

    def __init__(self, turn: FakeTurn):
        self._turn = turn

    async def turn(self, _prompt):
        return self._turn


class CodexHarnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_maps_text_and_done_events(self):
        turn = FakeTurn(
            [
                SimpleNamespace(
                    method="item/agentMessage/delta",
                    payload=SimpleNamespace(delta="MOSS_OK"),
                ),
                SimpleNamespace(
                    method="turn/completed",
                    payload=SimpleNamespace(
                        turn=SimpleNamespace(status=SimpleNamespace(value="completed"), error=None)
                    ),
                ),
            ]
        )
        thread = FakeThread(turn)
        events = []

        async def emit(event):
            events.append(event)

        with (
            patch.object(codex_harness, "_codex", AsyncMock(return_value=object())),
            patch.object(
                codex_harness,
                "_thread_for",
                AsyncMock(return_value=(thread, False)),
            ),
        ):
            await codex_harness.run_codex(envelope(), emit)

        self.assertEqual(
            "".join(event.get("text", "") for event in events if event["type"] == "text"),
            "MOSS_OK",
        )
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["meta"]["threadId"], "thread-1")

    async def test_cancel_during_turn_start_still_interrupts_created_turn(self):
        turn = FakeTurn(wait_forever=True)
        started = asyncio.Event()
        release = asyncio.Event()

        class SlowThread(FakeThread):
            async def turn(self, _prompt):
                started.set()
                await release.wait()
                return self._turn

        async def emit(_event):
            return None

        with (
            patch.object(codex_harness, "_codex", AsyncMock(return_value=object())),
            patch.object(codex_harness, "_thread_for", AsyncMock(return_value=(SlowThread(turn), False))),
        ):
            task = asyncio.create_task(codex_harness.run_codex(envelope("start-cancel"), emit))
            await started.wait()
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        turn.interrupt.assert_awaited_once()

    async def test_cancel_waits_for_terminal_event_after_interrupt_ack(self):
        release = asyncio.Event()
        interrupted = asyncio.Event()
        class SlowStopTurn(FakeTurn):
            async def stream(self):
                await release.wait()
                yield SimpleNamespace(method="turn/completed", payload=SimpleNamespace(
                    turn=SimpleNamespace(status=SimpleNamespace(value="interrupted"), error=None)))
        turn = SlowStopTurn()
        turn.interrupt = AsyncMock(side_effect=interrupted.set)
        with (
            patch.object(codex_harness, "_codex", AsyncMock(return_value=object())),
            patch.object(codex_harness, "_thread_for", AsyncMock(return_value=(FakeThread(turn), False))),
        ):
            task = asyncio.create_task(codex_harness.run_codex(envelope("slow-stop"), AsyncMock()))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            task.cancel()
            await interrupted.wait()
            self.assertFalse(task.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_cancellation_interrupts_active_turn(self):
        turn = FakeTurn(wait_forever=True)
        thread = FakeThread(turn)

        async def emit(_event):
            return None

        with (
            patch.object(codex_harness, "_codex", AsyncMock(return_value=object())),
            patch.object(
                codex_harness,
                "_thread_for",
                AsyncMock(return_value=(thread, False)),
            ),
        ):
            task = asyncio.create_task(codex_harness.run_codex(envelope("session-2"), emit))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        turn.interrupt.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
