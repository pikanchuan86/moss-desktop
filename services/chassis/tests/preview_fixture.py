"""离线交互验收：临时 SQLite + 真实 API/文件工具，模型用确定性响应替代。

只能手动运行本测试入口；不会被正式 app.py 导入，不读取用户数据或调用模型。
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix="moss-preview-"))
# 固定值仅用于隔离测试；正式 settings 不提供固定令牌回退。
FIXTURE_TOKEN = "moss-isolated-preview-20261030-token"
os.environ.update({
    "MOSS_HOME": str(ROOT), "MOSS_DATA": str(ROOT / "data"),
    "MOSS_CODEX_WORKSPACE": str(ROOT / "workspace"), "MOSS_TOKEN": FIXTURE_TOKEN,
    "MOSS_INSTANCE_ID": "moss-isolated-preview", "HERMES_HOME": str(ROOT / "empty-hermes"),
    "MOSS_ALLOWED_ORIGINS": "http://127.0.0.1:5189,http://localhost:5189,moss://app",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app
import desktop_control
import store
import uvicorn


async def fixture_run(_client, envelope, emit):
    prompt = envelope["messages"][-1]["content"]
    session_id = envelope["sessionId"]
    await emit({"type": "run", "text": "started"})
    if "命令授权" in prompt:
        command = f"{shlex.quote(sys.executable)} -c 'print(\"MOSS_APPROVAL_OK\")'"
        result = await desktop_control.shell(command, cwd=str(ROOT))
        await emit({"type": "text", "text": result})
    elif "停止测试" in prompt:
        command = f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(90)'"
        await desktop_control.shell(command, cwd=str(ROOT), timeout_sec=120)
        await emit({"type": "text", "text": "这个响应不应在停止后出现"})
    else:
        delay = 12 if "等待" in prompt else 0.2
        await emit({"type": "status", "text": "离线验收任务执行中…"})
        await emit({"type": "thinking", "text": f"此任务属于 {session_id}"})
        await asyncio.sleep(delay)
        await emit({"type": "text", "text": f"离线验收完成：{prompt}\n\n会话：{session_id}"})
    await emit({"type": "done"})


app.run_loop = fixture_run
app.describe_auth_readiness = lambda: {}
app.provider_ready = lambda _cfg: True

if __name__ == "__main__":
    store.init_db()
    for title in ("验收会话 A", "验收会话 B"):
        session = store.create_session(title)
        store.add_message(session["id"], "assistant", f"{title}，使用临时数据。")
    print(json.dumps({"fixture_root": str(ROOT), "port": 8879}), flush=True)
    uvicorn.run(app.app, host="127.0.0.1", port=8879, timeout_graceful_shutdown=5)
