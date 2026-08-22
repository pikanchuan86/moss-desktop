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
# http://127.0.0.1:8791/health
```

## 打包成 Mac App

```bash
cd apps/desktop
npm run dist:mac
# 产物：apps/desktop/release/莫丝-*.dmg
```

首次打开若被 Gatekeeper 拦截：系统设置 → 隐私与安全性 → 仍要打开。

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
