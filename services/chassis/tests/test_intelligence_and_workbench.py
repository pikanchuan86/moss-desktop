from __future__ import annotations

import asyncio
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import app
import config_store
import desktop_control as control
import extensions
import memory_engine
import providers
import scheduler
import store
from run_control import ApprovalDenied, CURRENT_RUN, RunControl, clear_session_allows


class WorkbenchIntelligenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.moss_home = self.root / ".moss"
        self.moss_home.mkdir()
        self.patches = [
            patch.object(store, "DB_PATH", self.moss_home / "db.sqlite"),
            patch.object(control, "HOME", self.root),
            patch.object(control, "WORKSPACE_DEFAULT", self.root),
            patch.object(control, "MOSS_HOME", self.moss_home),
            patch.object(config_store, "MOSS_HOME", self.moss_home),
            patch.object(extensions, "MOSS_HOME", self.moss_home),
        ]
        for p in self.patches:
            p.start()
        store.init_db()
        self.events = []

        async def emit(ev):
            self.events.append(ev)

        self.run = RunControl("run-1", "sess-1", emit, working_dir=self.root, permission_mode="balanced")
        self.ctx = CURRENT_RUN.set(self.run)

    async def asyncTearDown(self):
        clear_session_allows("sess-1")
        CURRENT_RUN.reset(self.ctx)
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def test_edit_find_and_grep_files(self):
        (self.root / "src").mkdir()
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "ignored.py").write_text("target_needle = 1\n")
        f = self.root / "src" / "demo.py"
        f.write_text("alpha = 1\nbeta = 2\nalpha = 3\n")

        found = await control.find_files("*.py")
        self.assertIn(str(f), found)
        self.assertNotIn("node_modules", found)

        grepped = await control.grep_files("alpha")
        self.assertIn("demo.py:1:", grepped)
        self.assertIn("demo.py:3:", grepped)

        # Must read first
        with self.assertRaises(control.ControlError):
            await control.edit_file(str(f), "beta = 2", "beta = 20")
        await control.read_file(str(f))
        # Ambiguous match rejected unless replace_all=True
        with self.assertRaisesRegex(control.ControlError, "2 处"):
            await control.edit_file(str(f), "alpha", "gamma")
        out = await control.edit_file(str(f), "beta = 2", "beta = 20")
        self.assertIn("```diff", out)
        self.assertIn("-beta = 2", out)
        self.assertIn("+beta = 20", out)
        # Chained edit succeeds without forcing redundant full re-read
        await control.edit_file(str(f), "alpha", "gamma", replace_all=True)
        self.assertEqual(f.read_text(), "gamma = 1\nbeta = 20\ngamma = 3\n")

    async def test_balanced_permission_and_session_scope(self):
        # Safe read-only command auto-approves in balanced mode
        out = await control.shell("pwd")
        self.assertIn(str(self.root), out)
        self.assertEqual(len(self.events), 0)

        # Shell chaining / redirection still requires approval even in balanced mode
        marker = self.root / "out.txt"
        task = asyncio.create_task(control.shell(f"echo hi > {marker}"))
        await asyncio.sleep(0)
        ev = self.events[-1]
        self.assertEqual(ev["kind"], "shell")
        self.assertTrue(ev["canAllowSession"])
        self.run.resolve(ev["approvalId"], True, scope="session")
        await task
        self.assertEqual(marker.read_text().strip(), "hi")

        # Subsequent shell in same session auto-allowed after "session" approval
        prev_count = len(self.events)
        await control.shell(f"echo second > {marker}")
        self.assertEqual(len(self.events), prev_count)
        self.assertEqual(marker.read_text().strip(), "second")

        # Protected config NEVER allows session scope
        rc = self.root / ".zshrc"
        task2 = asyncio.create_task(control.write_file(str(rc), "export A=1\n"))
        await asyncio.sleep(0)
        ev2 = self.events[-1]
        self.assertEqual(ev2["kind"], "protected_file")
        self.assertFalse(ev2["canAllowSession"])
        self.run.resolve(ev2["approvalId"], False)
        with self.assertRaises(ApprovalDenied):
            await task2

    async def test_memory_relevance_distillation_and_compaction(self):
        store.upsert_memory("部署脚本都在 ~/ops/deploy.sh", kind="fact")
        store.upsert_memory("我喜欢喝美式咖啡", kind="preference")
        ranked = memory_engine.relevant_memories("帮我看看部署脚本 deploy.sh")
        self.assertIn("deploy.sh", ranked[0]["content"])

        saved = memory_engine.maybe_distill_memory("记住：代码评审先给风险再给建议")
        self.assertIsNotNone(saved)
        self.assertIn("代码评审", saved["content"])

        s = store.create_session("长对话")
        for i in range(25):
            store.add_message(s["id"], "user" if i % 2 == 0 else "assistant", f"第 {i} 轮讨论内容")
        summary = memory_engine.compact_session_summary(s["id"])
        self.assertIn("第 0 轮讨论内容", summary)
        self.assertEqual(store.get_session(s["id"])["summary"], summary)

    async def test_skills_config_and_multimodal_formatting(self):
        sk_dir = self.moss_home / "skills" / "code-review"
        sk_dir.mkdir(parents=True)
        (sk_dir / "SKILL.md").write_text("---\nname: code-review\ndescription: 严格审查变更\n---\n按风险优先输出结论。")
        skill, rest = extensions.resolve_slash_skill("/code-review 检查 app.py", str(self.root))
        self.assertIsNotNone(skill)
        self.assertEqual(skill["name"], "code-review")
        self.assertEqual(rest, "检查 app.py")

        pub = config_store.upsert_custom_provider("my-llm", {"label": "My LLM", "style": "openai", "base": "https://example.invalid/v1", "model": "m1", "key": "sk-secret-1234567890"})
        self.assertTrue(pub["customProviders"]["my-llm"]["hasKey"])
        self.assertNotIn("key", pub["customProviders"]["my-llm"])
        self.assertEqual(stat.S_IMODE(config_store.config_path().stat().st_mode), 0o600)

        msg = {"role": "user", "content": "看图", "attachments": [
            {"kind": "image", "name": "a.png", "dataUrl": "data:image/png;base64,AAAA"},
            {"kind": "file", "name": "note.txt", "text": "hello file"},
        ]}
        oai = providers._messages_openai("", [msg])
        self.assertIsInstance(oai[0]["content"], list)
        self.assertEqual(oai[0]["content"][1]["type"], "image_url")
        self.assertIn("hello file", oai[0]["content"][0]["text"])
        ant = providers._messages_anthropic([msg])
        self.assertEqual(ant[0]["content"][0]["type"], "image")
        cdx = providers._messages_codex([msg])
        self.assertEqual(cdx[0]["content"][1]["type"], "input_image")

    async def test_scheduler_inbox_and_steer_api(self):
        sched = store.create_schedule("早报", "汇总昨日进展", interval_minutes=60)

        async def fake_runner(_sched, _sid):
            return "ok", "昨日完成 3 项优化"

        res = await scheduler.execute_schedule(sched["id"], fake_runner)
        self.assertTrue(res["ok"])
        inbox = store.list_inbox()
        self.assertEqual(len(inbox), 1)
        self.assertTrue(inbox[0]["unread"])
        self.assertIn("3 项优化", inbox[0]["content"])

        # Steer API reaches active run
        app.ACTIVE_RUNS["run-1"] = self.run
        try:
            transport = httpx.ASGITransport(app=app.app)
            with patch.object(app, "TOKEN", "tok"), patch.object(app, "ALLOWED_ORIGINS", ("moss://app",)):
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r = await client.post("/runs/run-1/steer", headers={"Origin": "moss://app", "Authorization": "Bearer tok"}, json={"text": "改用英文输出"})
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(self.run.drain_steers(), ["改用英文输出"])
        finally:
            app.ACTIVE_RUNS.pop("run-1", None)


if __name__ == "__main__":
    unittest.main()
