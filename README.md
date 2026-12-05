# 莫丝 · 桌面数字员工

macOS 桌面版数字员工「莫丝」。架构对齐《数字员工底盘》：

**数字员工 = 底盘(共用代码) + 资产包(人设/工具/知识/评估集) + 授权策略 + 选配任务面**

本仓库是**实例三（桌面单用户）**：Electron 壳 + 本机 FastAPI 产品层 + SQLite 状态层 + 可插拔执行底座。当前保留自写薄 loop，并新增官方 **Codex App Server** 实验通道。

## 架构

```
apps/desktop/          Electron 壳 + React 聊天 UI（渠道层）
services/chassis/      编排层 + 薄 loop + 工具 + SQLite（底盘）
assets/moss/           SOUL / 人设资产包
docs/数字员工底盘架构.md  定稿架构
evals/                 冒烟评估题
```

一次对话：

```
消息进 → 会话 → 组装上下文(SOUL+记忆+历史) → 开 run
→ HarnessAdapter(薄 loop / Codex App Server) → 安检式写回 → NDJSON 流式送达
```

## 环境要求

- macOS 12+
- Node.js 20+
- Python 3.10+（推荐 3.11：`~/.local/bin/python3.11`）

## 配置密钥

在 `~/.moss/.env` 写入（也可复用已有的 `~/.hermes/.env`）：

```bash
STEP_KEY=...
# 或
KIMI_API_KEY=...
# 或
DEEPSEEK_KEY=...

# 可选：联网搜索
TAVILY_API_KEY=...

# 可选：Codex 实验底座的沙箱工作目录
MOSS_CODEX_WORKSPACE=~/Documents/Codex
```

## 开发运行

```bash
# 1) 底盘依赖
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r services/chassis/requirements.txt

# 2) 桌面端
cd apps/desktop
npm install
npm run dev
```

单独起底盘（调试 API）：

```bash
source .venv/bin/activate
cd services/chassis
python app.py
# stdout 的 MOSS_READY 显示实际空闲端口；所有 API（包括 /health）需 Bearer token
# token 位于 ~/.moss/token；桌面通过受限 IPC 自动取得连接信息
```

## 打包成 Mac App

```bash
cd apps/desktop
npm run dist:mac
# 产物：apps/desktop/release/莫丝-*.dmg
```

首次打开若被 Gatekeeper 拦截：系统设置 → 隐私与安全性 → 仍要打开。

## 0.1.1 本机可靠性修复

- 后端自动使用空闲端口，启动握手核对实例 ID；桌面仅停止自己启动的进程，不再清理端口占用者。
- 首次启动生成安装级随机令牌；旧开发令牌会自动迁移，文件权限为 `0600`。所有 API 校验 Bearer 令牌和浏览器来源。
- 停止操作等待执行任务和命令进程组回收；无法确认停止时明确显示“停止未确认”，可以重试。
- 排队消息固定绑定会话、模型和请求 ID；切换会话不会改变任务归属，也不会自动清理旧会话。
- 原薄 loop 的文件工具要求在当前任务完整读取目标后才能覆盖，且写入前检查内容是否被其他程序改动。修改重要配置展示差异并请求“允许一次／拒绝”；本机命令同样逐次确认。

Codex 实验通道仍使用原有 SDK 的 `workspace_write` 沙箱及 `auto_review` 策略；其原生 shell/文件工具尚未接入上述 MOSS 确认卡，不能视为具有同样的覆盖保护。默认模型及既有会话、记忆存储位置保持原样。

本次本地交付包：`apps/desktop/release/0.1.1/莫丝-0.1.1-arm64.dmg`（Apple Silicon，未签名、未公证）。详细验证记录见 [0.1.1 交付说明](docs/0.1.1-交付说明.md)。

回归测试：

```bash
npm --prefix apps/desktop test
```

```bash
.venv/bin/python -B tests/run-chassis-tests.py
```

`tests/packaged-smoke.cjs` 使用临时 `MOSS_HOME` 驱动真实打包窗口，验证连接、历史读取、默认模型和退出回收，不发送模型请求。`services/chassis/tests/preview_fixture.py` 提供只用临时数据的离线交互验收入口，不会打进正式安装包。

## 与建联/马凯特的关系

| | 建联 | 马凯特 | 莫丝(本仓) |
|---|---|---|---|
| 渠道 | Web | Web/钉钉(规划) | **macOS 桌面** |
| 用户 | 多用户 | 多用户 | **本机单用户** |
| 状态 | Supabase | Postgres | **SQLite** |
| 引擎 | 薄 loop | 薄 loop | **同一薄 loop 思路** |
| 资产包 | 推演 IP | 营销情报 | **莫丝 SOUL** |

## License

私有仓库默认；代码结构可复用于更多数字员工实例。
