"""特劳特云端市场大师 Agent 综合回归测试。

覆盖：
1. 多用户注册/登录/Cookie+Bearer 鉴权 & RBAC 权限边界
2. 串话红线测试（双用户隔离：会话、消息、记忆、Prompt 上下文、收件箱、运行态）
3. 三层安全闸门（事实溯源、中文/英文数字一致、品牌安全禁词）
4. 确定性情报雷达管道（RSS 解析、去重、相关性、安全闸门分流、人工审核、晨报投递）
5. 云端安全工具集（SSRF 拦截、知识库/情报/竞品查询、安全草稿、个人记忆隔离）
6. 营销技能库与斜杠命令解析
7. 运行中 steer 纠偏与停止回收 + 定时任务执行
"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

CHASSIS_DIR = Path(__file__).resolve().parents[1]
if str(CHASSIS_DIR) not in sys.path:
    sys.path.insert(0, str(CHASSIS_DIR))

import app as trout_app  # noqa: E402
import intel_pipeline  # noqa: E402
import promptkit  # noqa: E402
import run_control  # noqa: E402
import safety_gate  # noqa: E402
import scheduler  # noqa: E402
import skills  # noqa: E402
import store  # noqa: E402
import tools  # noqa: E402


def _asgi_client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=trout_app.app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


class TestTroutCloud(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        store.init_db()

    async def _register(self, client: httpx.AsyncClient, email: str, name: str, password: str = "Pass123456!") -> dict:
        res = await client.post("/api/auth/register", json={"email": email, "name": name, "password": password})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    async def test_01_auth_rbac_and_strict_multi_user_isolation_redline(self) -> None:
        """红线测试：双用户会话、记忆、Prompt 组装与收件箱 100% 隔离，禁止任何串话。"""
        async with _asgi_client() as client:
            health = await client.get("/api/health")
            self.assertEqual(health.status_code, 200)
            hdata = health.json()
            self.assertEqual(hdata["product"], "trout")
            self.assertEqual(hdata["name"], "特劳特")
            self.assertEqual(hdata["mode"], "cloud")

            # 未登录访问受保护接口返回 401
            unauth = await client.get("/api/sessions")
            self.assertEqual(unauth.status_code, 401)

            # 首位用户自动成为 admin，第二位为 member
            alice = await self._register(client, "alice@example.com", "Alice")
            bob = await self._register(client, "bob@example.com", "Bob")
            self.assertEqual(alice["user"]["role"], "admin")
            self.assertEqual(bob["user"]["role"], "member")

            alice_hdr = {"Authorization": f"Bearer {alice['token']}"}
            bob_hdr = {"Authorization": f"Bearer {bob['token']}"}

            # Member 尝试修改团队设置 / 配置模型供应商 / 审知识库必须返回 403
            r_settings = await client.put("/api/settings", headers=bob_hdr, json={"brandContext": "hijack"})
            self.assertEqual(r_settings.status_code, 403)
            r_prov = await client.post("/api/settings/providers", headers=bob_hdr, json={"id": "openai", "apiKey": "sk-x"})
            self.assertEqual(r_prov.status_code, 403)

            # Alice 与 Bob 分别写入唯一私有标记到会话、记忆与收件箱
            alice_secret = "ALICE_PRIVATE_Q4_BUDGET_98765"
            bob_secret = "BOB_PRIVATE_CAMPAIGN_12345"

            s_a = (await client.post("/api/sessions", headers=alice_hdr, json={"title": f"方案-{alice_secret}"})).json()
            s_b = (await client.post("/api/sessions", headers=bob_hdr, json={"title": f"方案-{bob_secret}"})).json()
            store.add_message(alice["user"]["id"], s_a["id"], "user", f"请保密：{alice_secret}")
            store.add_message(bob["user"]["id"], s_b["id"], "user", f"请保密：{bob_secret}")

            await client.post("/api/memory", headers=alice_hdr, json={"content": f"偏好：{alice_secret}", "kind": "preference"})
            await client.post("/api/memory", headers=bob_hdr, json={"content": f"偏好：{bob_secret}", "kind": "preference"})

            store.create_inbox_item(alice["user"]["id"], "Alice专属晨报", f"内容含 {alice_secret}")
            store.create_inbox_item(bob["user"]["id"], "Bob专属晨报", f"内容含 {bob_secret}")

            # 1) Bob 无法读取/修改/删除 Alice 的会话
            self.assertEqual((await client.get(f"/api/sessions/{s_a['id']}", headers=bob_hdr)).status_code, 404)
            self.assertEqual((await client.delete(f"/api/sessions/{s_a['id']}", headers=bob_hdr)).status_code, 404)

            # 2) 会话列表、记忆列表、收件箱互不可见
            bob_sessions_txt = json.dumps((await client.get("/api/sessions", headers=bob_hdr)).json(), ensure_ascii=False)
            bob_memory_txt = json.dumps((await client.get("/api/memory", headers=bob_hdr)).json(), ensure_ascii=False)
            bob_inbox_txt = json.dumps((await client.get("/api/inbox", headers=bob_hdr)).json(), ensure_ascii=False)
            self.assertNotIn(alice_secret, bob_sessions_txt)
            self.assertNotIn(alice_secret, bob_memory_txt)
            self.assertNotIn(alice_secret, bob_inbox_txt)
            self.assertIn(bob_secret, bob_memory_txt)
            self.assertIn(bob_secret, bob_inbox_txt)

            # 3) Prompt 组装红线：为 Bob 组装系统上下文时绝对不可泄露 Alice 的个人记忆
            bob_prompt = promptkit.system_prompt(user_id=bob["user"]["id"], query="帮我复盘一下预算和活动偏好")
            self.assertIn(bob_secret, bob_prompt)
            self.assertNotIn(alice_secret, bob_prompt)

            # 4) 管理员将 Bob 升级为 editor 后，Bob 可以审批知识库草稿
            draft = (await client.post("/api/knowledge", headers=bob_hdr, json={
                "title": "新客转化话术",
                "category": "messaging",
                "content": "强调核心痛点解决与可验证案例。",
                "status": "approved",  # member 即使提交 approved 也必须被降级为 draft
            })).json()
            self.assertEqual(draft["status"], "draft")
            deny_approve = await client.patch(f"/api/knowledge/{draft['id']}", headers=bob_hdr, json={"status": "approved"})
            self.assertEqual(deny_approve.status_code, 403)

            role_res = await client.patch(f"/api/users/{bob['user']['id']}/role", headers=alice_hdr, json={"role": "editor"})
            self.assertEqual(role_res.status_code, 200)
            ok_approve = await client.patch(f"/api/knowledge/{draft['id']}", headers=bob_hdr, json={"status": "approved"})
            self.assertEqual(ok_approve.status_code, 200)
            self.assertEqual(ok_approve.json()["status"], "approved")

    async def test_02_three_layer_safety_gate(self) -> None:
        """三层安全闸门：缺来源拦截、编造数字拦截、禁词拦截、干净有源放行。"""
        # 1) 缺少溯源
        r1 = safety_gate.run_safety_gate("某竞品上线了春季促销活动。", citations=[], require_citation=True)
        self.assertFalse(r1["passed"])
        self.assertFalse(r1["layers"]["fact_citation"]["ok"])

        # 2) 中文文本数字一致性拦截（原文 35%，解读编造 88%）
        r2 = safety_gate.run_safety_gate(
            "该竞品季度营收同比大涨88%，客户规模达到900万元。",
            citations=[{"title": "官方财报", "url": "https://example.com/report"}],
            source_text="该竞品季度营收同比增长35%，客户规模达到500万元。",
        )
        self.assertFalse(r2["passed"])
        self.assertFalse(r2["layers"]["data_consistency"]["ok"])
        self.assertIn("88%", r2["layers"]["data_consistency"]["unverifiedNumbers"])

        # 3) 品牌安全禁词拦截
        r3 = safety_gate.run_safety_gate(
            "这是全网第一的国家级产品，保证100%有效。",
            citations=[{"title": "官网", "url": "https://example.com"}],
            source_text="这是全网第一的国家级产品，保证100%有效。",
        )
        self.assertFalse(r3["passed"])
        self.assertFalse(r3["layers"]["brand_safety"]["ok"])
        self.assertTrue(len(r3["layers"]["brand_safety"]["hits"]) >= 1)

        # 4) 完全合规且数字一致的文案放行
        r4 = safety_gate.run_safety_gate(
            "竞品在春季推出订阅制方案，新客留存提升35%，建议我方跟进差异化权益。",
            citations=[{"title": "行业快讯", "url": "https://example.com/news"}],
            source_text="春季订阅制方案上线后，新客留存提升35%。",
        )
        self.assertTrue(r4["passed"], r4)

    async def test_03_intel_pipeline_dedup_review_and_brief(self) -> None:
        """情报雷达：RSS 解析、URL 去重、安全闸门分流与晨报投递。"""
        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Marketing Feed</title>
          <item>
            <title>AlphaCloud 发布全新订阅定价与渠道激励计划</title>
            <link>https://news.example.com/alphacloud-pricing</link>
            <description>AlphaCloud 宣布推出企业订阅包，获客成本下降20%。</description>
            <pubDate>Thu, 10 Dec 2026 08:00:00 GMT</pubDate>
          </item>
        </channel></rss>"""
        parsed = intel_pipeline.parse_rss_xml(rss)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["url"], "https://news.example.com/alphacloud-pricing")

        store.upsert_competitor("AlphaCloud", category="SaaS", positioning="中大型企业客户")
        async with httpx.AsyncClient() as client:
            first = await intel_pipeline.ingest_single_intel(
                client,
                title=parsed[0]["title"],
                content=parsed[0]["content"],
                url=parsed[0]["url"],
                source_name="行业RSS",
            )
            self.assertFalse(first["duplicate"])
            self.assertIn(first["insight"]["review_status"], ("published", "pending_review"))

            # 相同 URL 二次入库必须去重
            second = await intel_pipeline.ingest_single_intel(
                client,
                title=parsed[0]["title"],
                content=parsed[0]["content"],
                url=parsed[0]["url"],
                source_name="行业RSS",
            )
            self.assertTrue(second["duplicate"])

            # 命中品牌违禁词的情报必须被闸门拦下进入 pending_review
            blocked = await intel_pipeline.ingest_single_intel(
                client,
                title="某厂商宣称世界第一且100%有效",
                content="某厂商宣传世界第一且保证100%有效。",
                url="https://news.example.com/hype-claim",
                source_name="测试源",
            )
            self.assertEqual(blocked["insight"]["review_status"], "pending_review")

        brief = intel_pipeline.format_morning_brief()
        self.assertIn("特劳特市场情报简报", brief)
        self.assertIn("AlphaCloud", brief)

    async def test_04_cloud_tools_ssrf_and_skills(self) -> None:
        """云端工具集无宿主机 Shell，SSRF 拒绝内网地址，斜杠技能正确发现与解析。"""
        specs, _dispatch = await tools.tools_for_intent()
        names = {s["name"] for s in specs}
        self.assertNotIn("shell", names)
        self.assertNotIn("write_file", names)
        self.assertIn("brand_safety_check", names)
        self.assertIn("report_draft", names)

        # SSRF 拒绝 localhost / 私有网段 / 非 http 协议
        for bad in ("http://127.0.0.1:8080/api/health", "http://localhost/admin", "http://169.254.169.254/latest", "file:///etc/passwd"):
            with self.assertRaises(tools.ToolError):
                tools._assert_public_url(bad)

        # knowledge_search 与 report_draft 绑定当前用户上下文：记录引用、拦截禁词、放行干净简报到收件箱
        u = store.create_user("tool_tester@example.com", "ToolTester", "hash", role="member")
        ctrl = run_control.RunControl(run_id="r-tool", user_id=u["id"], session_id="s-tool", emit=lambda _e: None)
        tok = run_control.CURRENT_RUN.set(ctrl)
        try:
            ks = await tools.knowledge_search("三层")
            self.assertIn("三层安检", ks)
            ks_js = await tools.knowledge_search("破圈三化")
            self.assertIn("创意绝对化", ks_js)
            ks_zj = await tools.knowledge_search("三段式报价")
            self.assertIn("稀缺门槛计价", ks_zj)
            ks_crowd = await tools.knowledge_search("宝妈心智")
            self.assertIn("权力货币", ks_crowd)
            ks_bp = await tools.knowledge_search("少女峰")
            self.assertIn("甲方砍价三信号", ks_bp)
            ks_pr = await tools.knowledge_search("粗糙打败精美")
            self.assertIn("舆论三原色", ks_pr)
            self.assertTrue(len(ctrl.citations) >= 1)
            with self.assertRaises(tools.ToolError):
                await tools.report_draft("测试稿", "我们是世界第一的绝对领先方案")
            ok_draft = await tools.report_draft("Q4 市场增长方案", "聚焦留存与内容种草，分三阶段执行。")
            self.assertIn("已生成成果并投递至你的收件箱", ok_draft)
            inbox = store.list_inbox(u["id"])
            self.assertEqual(len(inbox), 1)
            self.assertEqual(inbox[0]["title"], "Q4 市场增长方案")
        finally:
            run_control.CURRENT_RUN.reset(tok)

        # 内置 8 个营销技能全部可发现且 /竞品拆解 /借势营销 /主角破局 /人群心智 可正确解析
        found = {s["name"] for s in skills.discover_skills()}
        for expected in ("竞品拆解", "舆情研判", "营销策略", "爆款文案", "周报复盘", "借势营销", "主角破局", "人群心智"):
            self.assertIn(expected, found)
        sk, cleaned = skills.resolve_slash_skill("/竞品拆解 分析 AlphaCloud 定价策略")
        self.assertIsNotNone(sk)
        self.assertEqual(sk["name"], "竞品拆解")
        self.assertEqual(cleaned, "分析 AlphaCloud 定价策略")
        sk2, cleaned2 = skills.resolve_slash_skill("/借势营销 新品饮料暑期怎么破圈")
        self.assertIsNotNone(sk2)
        self.assertEqual(sk2["name"], "借势营销")
        self.assertEqual(cleaned2, "新品饮料暑期怎么破圈")
        sk3, cleaned3 = skills.resolve_slash_skill("/人群心智 宝妈和下沉市场怎么定价与写钩子")
        self.assertIsNotNone(sk3)
        self.assertEqual(sk3["name"], "人群心智")
        self.assertEqual(cleaned3, "宝妈和下沉市场怎么定价与写钩子")

    async def test_05_steer_and_scheduler_intel_execution(self) -> None:
        """运行中 steer 实时纠偏队列 + 定时任务执行并投递收件箱。"""
        ctrl = run_control.RunControl(run_id="r-steer", user_id="u1", session_id="s1", emit=lambda _e: None)
        ctrl.push_steer("补充对比一下海外市场定价")
        ctrl.push_steer("加上移动端转化数据")
        self.assertEqual(ctrl.drain_steers(), ["补充对比一下海外市场定价", "加上移动端转化数据"])
        self.assertEqual(ctrl.drain_steers(), [])

        u = store.create_user("sched_tester@example.com", "SchedTester", "hash", role="admin")
        sched = store.create_schedule(
            u["id"],
            title="每日晨报巡检",
            prompt="抓取情报并生成晨报",
            job_type="intel_pipeline",
            daily_time="08:30",
            next_run_at=scheduler.compute_next_run(daily_time="08:30"),
        )

        async def fake_runner(sc: dict, _sid: str) -> tuple[str, str]:
            return "ok", f"已执行 {sc['title']}：晨报正文内容"

        res = await scheduler.execute_schedule(sched["id"], fake_runner, user_id=u["id"])
        self.assertEqual(res["status"], "ok")
        inbox = store.list_inbox(u["id"])
        self.assertTrue(any("每日晨报巡检" in item["title"] for item in inbox))

    async def test_06_spa_and_end_to_end_cloud_workflow(self) -> None:
        """端到端冒烟：登录鉴权 -> 录入竞品与情报 -> 生成晨报 -> 收件箱可读 -> SPA 首页托管。"""
        async with _asgi_client() as client:
            reg = await self._register(client, "smoke@example.com", "SmokeUser")
            hdr = {"Authorization": f"Bearer {reg['token']}"}

            # 验证登录接口
            login = await client.post("/api/auth/login", json={"email": "smoke@example.com", "password": "Pass123456!"})
            self.assertEqual(login.status_code, 200)
            self.assertIn("trout_token", login.cookies)

            # 录入情报并生成晨报
            ing = await client.post("/api/intel/ingest", headers=hdr, json={
                "title": "BetaApp 推出秋季增长激励方案",
                "url": "https://news.example.com/betaapp-autumn",
                "content": "BetaApp 上线创作者激励计划，内容分发量提升40%。",
                "sourceName": "手工录入",
            })
            self.assertEqual(ing.status_code, 200, ing.text)

            brief = await client.post("/api/intel/brief", headers=hdr)
            self.assertEqual(brief.status_code, 200, brief.text)
            self.assertIn("特劳特市场情报简报", brief.json()["item"]["content"])

            inbox = await client.get("/api/inbox", headers=hdr)
            self.assertEqual(inbox.status_code, 200)
            self.assertTrue(any("情报简报" in it["title"] for it in inbox.json()["items"]))

            # 已构建 SPA 静态页可由同一服务托管
            root = await client.get("/")
            self.assertEqual(root.status_code, 200)
            self.assertIn("特劳特", root.text)

            # Vercel Cron 入口鉴权校验
            deny_cron = await client.get("/api/cron/intel")
            self.assertEqual(deny_cron.status_code, 401)
            ok_cron = await client.get("/api/cron/intel", headers={"Authorization": "Bearer test-cron-secret"})
            self.assertEqual(ok_cron.status_code, 200)
            self.assertTrue(ok_cron.json()["ok"])

    async def test_07_bridge_secret_middleware(self) -> None:
        """配置 TROUT_BRIDGE_SECRET 时，无密钥直连返回 403，带正确密钥正常返回 200。"""
        import settings as trout_settings
        old = trout_settings.BRIDGE_SECRET
        trout_settings.BRIDGE_SECRET = "super-bridge-secret-token"
        try:
            async with _asgi_client() as client:
                r_no = await client.get("/api/health")
                self.assertEqual(r_no.status_code, 403)
                r_bad = await client.get("/api/health", headers={"X-Trout-Bridge-Secret": "wrong"})
                self.assertEqual(r_bad.status_code, 403)
                r_ok = await client.get("/api/health", headers={"X-Trout-Bridge-Secret": "super-bridge-secret-token"})
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.json()["product"], "trout")
        finally:
            trout_settings.BRIDGE_SECRET = old

    async def test_08_open_access_guest_direct_chat_isolation(self) -> None:
        """免注册直聊模式：两位访客自动获得隔离会话，不可篡改全局设置，关闭模式后返回 403。"""
        import settings as trout_settings
        old = trout_settings.OPEN_ACCESS
        trout_settings.OPEN_ACCESS = True
        try:
            async with _asgi_client() as c1, _asgi_client() as c2:
                g1 = (await c1.post("/api/auth/guest")).json()
                g1_again = (await c1.post("/api/auth/guest")).json()
                g2 = (await c2.post("/api/auth/guest")).json()
                self.assertEqual(g1["user"]["id"], g1_again["user"]["id"])
                self.assertNotEqual(g1["user"]["id"], g2["user"]["id"])
                self.assertEqual(g1["user"]["role"], "member")
                h1 = {"Authorization": f"Bearer {g1['token']}"}
                h2 = {"Authorization": f"Bearer {g2['token']}"}

                # 访客 A 建会话，访客 B 不可见；且访客不可改全局设置
                s1 = (await c1.post("/api/sessions", headers=h1, json={"title": "GUEST1_SECRET_PLAN"})).json()
                self.assertEqual((await c2.get(f"/api/sessions/{s1['id']}", headers=h2)).status_code, 404)
                self.assertEqual((await c1.put("/api/settings", headers=h1, json={"brandContext": "x"})).status_code, 403)

                # 关闭免注册模式后 /api/auth/guest 返回 403
                trout_settings.OPEN_ACCESS = False
                self.assertEqual((await c2.post("/api/auth/guest")).status_code, 403)
        finally:
            trout_settings.OPEN_ACCESS = old


if __name__ == "__main__":
    unittest.main()
