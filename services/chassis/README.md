# 莫丝底盘 (chassis)

自有编排层 + 可插拔 harness。默认绑定本机空闲端口（`MOSS_PORT=0`），通过 stdout 的 `MOSS_READY` 握手报告端口和实例 ID；桌面不再终止端口占用者。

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

从仓库根目录单独启动：

```bash
.venv/bin/python services/chassis/app.py
```

读取 stdout 的 `MOSS_READY` 获取端口。所有 API（包括 `/health`）需 `Authorization: Bearer <token>`；令牌位于 `~/.moss/token`。桌面通过受限 IPC 自动取得连接信息，不需要手动复制令牌。

`MOSS_HOME` 可指定隔离数据目录；`MOSS_ALLOWED_ORIGINS` 是逗号分隔的精确来源列表，默认只接受 `moss://app`。不要使用通配符、`null` 或 `file://`。

停止接口 `POST /runs/{run_id}/cancel` 等待任务清理完成；审批通过 `POST /runs/{run_id}/approvals/{approval_id}` 提交 `{"approved": true}` 或 `false`。审批只能由持有本机令牌的 UI 响应，不能由模型的工具参数代替。

原薄 loop 的文件工具按当前任务保存完整读取版本，禁止未读覆盖和覆盖外部修改；重要配置与本机命令需要一次性确认。Codex 实验通道的原生工具仍沿用 SDK 沙箱/审批配置，未接入这套 MOSS 确认卡。
