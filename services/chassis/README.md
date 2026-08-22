# 莫丝底盘 (chassis)

自有编排层 + 可插拔 harness（默认 `:8791`）。

- 旗舰 `default`：GPT-5.6-sol（Codex Responses），凭证优先 Hermes `daliou`，回退 `~/.codex/auth.json`
- 实验 `codex-harness`：官方 Codex App Server，具备持久 thread、中断、workspace-write 沙箱和官方 ChatGPT 登录
- 高级 `advanced`：Grok 4.5（xAI），凭证 Hermes `sexreba` 的 xai-oauth
- 极速 `fast`：Kimi K3（`k3` @ `api.kimi.com/coding/v1`），`KIMI_API_KEY`
- 工具：`web_search` / `web_fetch` / `memory_write` / `memory_list`
- 状态：本机 SQLite（`~/.moss/data/moss.db`）
- 密钥：`~/.moss/.env`，可回退读 `~/.hermes/.env`

Codex 实验底座默认工作目录是 `~/Documents/Codex`，可在 `~/.moss/.env` 修改：

```bash
MOSS_CODEX_WORKSPACE=/absolute/path/to/workspace
MOSS_CODEX_MODEL=gpt-5.6-sol
```

MOSS 自己保留产品会话和长期记忆，SQLite 只额外记录
`moss_session_id ↔ codex_thread_id` 的映射。前端停止请求时，适配器会向
App Server 发送 turn interrupt。

```bash
# 从仓库根目录
../.venv/bin/python app.py
```
