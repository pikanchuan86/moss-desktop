# Ding Yuanying Cloud Chassis（丁元英云端后端）

基于 FastAPI + SQLite + httpx 的轻量化云端 Agent 后端，支持 **Vercel Serverless (`api/index.py`)** 与 **Docker/云主机持久化单进程** 双模式运行。

## 模块说明

- `app.py`：`/api/*` 路由、多用户鉴权、RBAC 权限校验、流式会话运行、Vercel Cron 入口 `/api/cron/intel` 与 SPA 托管。
- `auth.py`：PBKDF2-HMAC-SHA256 密码哈希 + HMAC-SHA256 签名令牌（HttpOnly Cookie + Bearer Header）。
- `store.py`：SQLite 多用户强隔离存储与内置营销方法论种子知识。
- `safety_gate.py`：三层安全闸门（事实溯源 + 中英文数字一致性 + 品牌安全违禁词）。
- `intel_pipeline.py`：RSS 解析、URL/哈希去重、相关性打分、解读入库与市场简报生成。
- `tools.py`：9 个云端安全营销工具（无宿主机 Shell/文件工具，含 `web_fetch` SSRF 防护）。
- `loop.py` / `providers.py` / `promptkit.py`：智能模型路由、斜杠技能、多模态附件、运行中 `steer` 纠偏、记忆蒸馏与上下文压缩。
- `scheduler.py`：常驻后台异步调度器（非 Serverless 模式下自动启用）。

## 隔离测试

```bash
.venv/bin/python -B tests/run-chassis-tests.py
```
