# 丁元英（Ding Yuanying）— 市场规律与增长策略大师云端 Agent

**丁元英（Ding Yuanying）** 是一个面向公网部署、多用户强隔离的 **云端市场与增长策略 AI Agent**，原生适配 **手机端与桌面端浏览器**，既支持 **Vercel 一键上线（`https://dingyuanying.vercel.app`）**，也支持 **Docker / 云主机持久化单容器部署**。

## 核心能力

- **战略对话工作台**：最多 4 会话并发运行、运行中实时纠偏（`steer`）、随时停止、图片与文档附件分析、引用来源条与工具执行轨迹。
- **内置 5 大营销 `/` 斜杠技能**：`/竞品拆解`、`/舆情研判`、`/营销策略`、`/爆款文案`、`/周报复盘`，并支持在 `$DING_HOME/skills` 下扩展自定义 `SKILL.md`。
- **确定性情报雷达（Intel Radar）**：配置竞品档案与 RSS/新闻信源，支持 URL/哈希去重、相关性分级、结构化解读与一键生成「市场情报简报」投递至收件箱。
- **三层安全闸门（Safety Gate）**：
  1. **事实溯源**：无信源出处的情报自动拦截转入待审（`pending_review`）。
  2. **数字一致性**：核对中英文关键数字（百分比、金额、规模），拦截无依据编造数字。
  3. **品牌安全与违禁词扫描**：拦截广告法绝对化极限词及自定义禁用词。
- **共享知识库（Draft → Approved）**：团队沉淀品牌语境、卖点库与 SOP，支持编辑/管理员审核发布。
- **多用户隔离与云端安全**：首位注册自动为 `admin`，支持 `member / editor / admin` 角色；会话、记忆、定时任务、收件箱按 `user_id` 强隔离；无宿主机 Shell 工具，内置 SSRF 私有网段拦截。
- **智能路由与多模型支持**：支持 `auto` 智能路由、OpenAI、Claude、通义千问 Qwen、DeepSeek、Kimi，既可通过环境变量配置，也可由管理员在 Web「设置中心」动态配置。

## 目录结构

```text
├── api/index.py              # Vercel Serverless Python FastAPI 入口
├── apps/web/                 # React 19 + Vite 响应式 Web 前端（手机抽屉 + 桌面侧栏）
├── services/chassis/         # FastAPI 云端后端（多用户鉴权、Agent 循环、情报雷达、三层闸门、调度器）
├── assets/dingyuanying/      # 丁元英人设 SOUL.md 与 5 个内置营销 SKILL.md
├── scripts/                  # start-cloud.sh / dev.sh / setup-chassis.sh
├── tests/                    # 隔离回归测试入口 run-chassis-tests.py
├── vercel.json               # Vercel 前端构建 + /api/* Python 路由配置
├── Dockerfile                # 多阶段构建单镜像（Node 20 构建前端 -> Python 3.11 托管 API + SPA）
└── docker-compose.yml        # 单容器持久化部署配置（./data:/data）
```

## 快速部署

### 方式一：Vercel 一键上线（`https://dingyuanying.vercel.app`）

```bash
# 安装并登录 Vercel CLI 后，在项目根目录执行：
vercel --name dingyuanying --prod
```

在 Vercel 项目环境变量中配置：
- `DING_SECRET_KEY`（32 位以上随机字符串，保证登录态跨冷启动稳定）
- 至少一个模型 Key（如 `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `DASHSCOPE_API_KEY` / `DEEPSEEK_API_KEY` / `KIMI_API_KEY`）
- 可选：`CRON_SECRET`（用于保护 `/api/cron/intel` 定时情报巡检）

> **存储说明**：Vercel Serverless 默认使用临时文件系统 `/tmp/dingyuanying`（适合对外演示与体验）；若需要长期持久化数据与 24 小时后台调度，可使用下方 Docker 部署后端，并在 Vercel 前端配置 `VITE_API_BASE` 指向你的持久化 API 域名。

### 方式二：Docker 持久化部署（推荐团队长期使用）

```bash
cp .env.example .env
docker compose up -d --build
```

访问 `http://<服务器IP>:8080`，首个注册账号即管理员。

### 方式三：本机一键体验

```bash
./scripts/start-cloud.sh
```

访问 `http://127.0.0.1:8080`。

## 运行测试

```bash
# 后端隔离回归测试
.venv/bin/python -B tests/run-chassis-tests.py

# 前端测试与生产构建
npm --prefix apps/web test
npm --prefix apps/web run build
```
