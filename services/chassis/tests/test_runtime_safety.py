from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shlex
import signal
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import app
import desktop_control as control
import store
from local_auth import installation_token
from process_control import run_process, shutdown_processes
from run_control import ApprovalDenied, CURRENT_RUN, RunControl


class TokenTests(unittest.TestCase):
    def test_installation_migrates_only_legacy_token_and_restricts_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "token"
            path.write_text("moss-desktop-dev")
            token = installation_token(root)
            self.assertEqual(len(token), 64)
            self.assertNotEqual(token, "moss-desktop-dev")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(installation_token(root), token)
            path.write_text("existing-custom-token")
            self.assertEqual(installation_token(root), "existing-custom-token")

    def test_rejects_symlink_without_overwriting_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "original"
            target.write_text("keep")
            (root / "token").symlink_to(target)
            with self.assertRaises(RuntimeError):
                installation_token(root)
            self.assertEqual(target.read_text(), "keep")


class SafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.patches = [patch.object(store, "DB_PATH", self.root / "db.sqlite"),
                        patch.object(control, "HOME", self.root),
                        patch.object(control, "WORKSPACE_DEFAULT", self.root)]
        for item in self.patches:
            item.start()
        store.init_db()
        self.events = []
        async def emit(event):
            self.events.append(event)
        self.run = RunControl("test-run", "test-session", emit)
        self.context = CURRENT_RUN.set(self.run)

    async def asyncTearDown(self):
        await shutdown_processes()
        CURRENT_RUN.reset(self.context)
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    async def test_file_requires_complete_read_and_matching_version(self):
        p = self.root / "note.txt"
        p.write_text("initial")
        with self.assertRaisesRegex(control.ControlError, "完整读取"):
            await control.write_file(str(p), "new")
        await control.read_file(str(p))
        p.write_text("external change")
        with self.assertRaisesRegex(control.ControlError, "已改变"):
            await control.write_file(str(p), "new")
        self.assertEqual(p.read_text(), "external change")
        await control.read_file(str(p))
        p.chmod(0o640)
        await control.write_file(str(p), "accepted")
        self.assertEqual(p.read_text(), "accepted")
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o640)
        with self.assertRaises(control.ControlError):
            await control.write_file(str(p), "second overwrite")

    async def test_truncated_read_and_other_run_do_not_authorize_overwrite(self):
        p = self.root / "large.txt"
        p.write_text("x" * 1500)
        await control.read_file(str(p), max_chars=500)
        with self.assertRaises(control.ControlError):
            await control.write_file(str(p), "lost")
        await control.read_file(str(p), max_chars=2000)
        other = CURRENT_RUN.set(RunControl("other", "other", AsyncMock()))
        try:
            with self.assertRaises(control.ControlError):
                await control.write_file(str(p), "lost")
        finally:
            CURRENT_RUN.reset(other)

    async def test_config_requires_explicit_approval_and_rechecks_after_wait(self):
        p = self.root / ".zshrc"
        p.write_text("old\n")
        await control.read_file(str(p))
        task = asyncio.create_task(control.write_file(str(p), "new\n"))
        await asyncio.sleep(0)
        event = self.events[-1]
        self.assertEqual(event["kind"], "protected_file")
        self.assertIn("-old", event["detail"])
        self.assertEqual(p.read_text(), "old\n")
        self.run.resolve(event["approvalId"], False)
        with self.assertRaises(ApprovalDenied):
            await task
        self.assertEqual(p.read_text(), "old\n")
        task = asyncio.create_task(control.write_file(str(p), "new\n"))
        await asyncio.sleep(0)
        event = self.events[-1]
        p.write_text("changed during approval\n")
        self.run.resolve(event["approvalId"], True)
        with self.assertRaisesRegex(control.ControlError, "确认期间"):
            await task
        self.assertEqual(p.read_text(), "changed during approval\n")

    async def test_config_approved_once_can_write_and_new_file_needs_no_read(self):
        p = self.root / ".zshrc"
        task = asyncio.create_task(control.write_file(str(p), "safe\n"))
        await asyncio.sleep(0)
        self.run.resolve(self.events[-1]["approvalId"], True)
        await task
        self.assertEqual(p.read_text(), "safe\n")
        normal = self.root / "new.txt"
        await control.write_file(str(normal), "created")
        self.assertEqual(normal.read_text(), "created")

    async def test_shell_cannot_bypass_approval(self):
        p = self.root / "marker"
        cmd = f"printf bad > {shlex.quote(str(p))}"
        task = asyncio.create_task(control.shell(cmd, cwd=str(self.root)))
        await asyncio.sleep(0)
        self.assertFalse(p.exists())
        self.run.resolve(self.events[-1]["approvalId"], False)
        with self.assertRaises(ApprovalDenied):
            await task
        self.assertFalse(p.exists())

    async def test_run_cancellation_kills_shell_and_descendant(self):
        pidfile = self.root / "child.pid"
        cmd = f"sleep 30 & child=$!; printf '%s' \"$child\" > {shlex.quote(str(pidfile))}; wait"
        task = asyncio.create_task(run_process("/bin/sh", "-c", cmd, timeout=40))
        for _ in range(100):
            if pidfile.exists():
                break
            await asyncio.sleep(0.02)
        self.assertTrue(pidfile.exists())
        pid = int(pidfile.read_text())
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.02)
        else:
            self.fail("descendant survived cancellation")

    async def test_process_timeout_reaps_process(self):
        pidfile = self.root / "timeout.pid"
        script = f"import os,time; open({str(pidfile)!r},'w').write(str(os.getpid())); time.sleep(30)"
        with self.assertRaises(asyncio.TimeoutError):
            await run_process(sys.executable, "-c", script, timeout=0.3)
        pid = int(pidfile.read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_api_rejects_untrusted_origin_and_legacy_token(self):
        transport = httpx.ASGITransport(app=app.app)
        with patch.object(app, "TOKEN", "test-secret"), patch.object(app, "ALLOWED_ORIGINS", ("moss://app",)):
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for origin in ("https://evil.invalid", "null", "http://127.0.0.1:8888"):
                    response = await client.post("/sessions", headers={"Origin": origin, "Authorization": "Bearer test-secret"}, json={})
                    self.assertEqual(response.status_code, 403)
                self.assertEqual((await client.get("/health")).status_code, 401)
                self.assertEqual((await client.get("/sessions", headers={"Authorization": "Bearer moss-desktop-dev"})).status_code, 401)
                response = await client.post("/sessions", headers={"Origin": "moss://app", "Authorization": "Bearer test-secret"}, json={"title": "valid"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(store.list_sessions()), 1)

    async def test_cancel_waits_for_cleanup_and_next_run_is_possible(self):
        session = store.create_session()
        run_id = store.create_run(session["id"], "default", "test")
        started, cleaned = asyncio.Event(), asyncio.Event()
        async def pending(_client, envelope, emit):
            await emit({"type": "run"})
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.02)
                cleaned.set()
        with patch.object(app, "run_loop", pending):
            stream = app.run_ndjson({"model": {"provider": "default"}}, session["id"], run_id)
            async def drain():
                return [json.loads(line) async for line in stream]
            reader = asyncio.create_task(drain())
            await started.wait()
            result = await app.run_cancel(run_id)
            self.assertTrue(cleaned.is_set())
            self.assertEqual(result["status"], "cancelled")
            events = await reader
            self.assertTrue(any(item["type"] == "cancelled" for item in events))
            self.assertNotIn(run_id, app.ACTIVE_RUNS)
        next_id = store.create_run(session["id"], "default", "test")
        with patch.object(app, "run_loop", AsyncMock()):
            _ = [line async for line in app.run_ndjson({"model": {}}, session["id"], next_id)]
        self.assertEqual(store.get_run(next_id)["status"], "ok")

    async def test_cancel_before_worker_starts_finishes_instead_of_hanging(self):
        session = store.create_session()
        run_id = store.create_run(session["id"], "default", "test")
        with patch.object(app, "run_loop", AsyncMock()) as runner:
            stream = app.run_ndjson({"model": {}}, session["id"], run_id)
            async with asyncio.timeout(1):
                await app.run_cancel(run_id)
            _ = [line async for line in stream]
            runner.assert_not_awaited()
        self.assertEqual(store.get_run(run_id)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
