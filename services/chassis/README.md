# 莫丝底盘 (chassis)

自有编排层 + 薄 agent loop（默认 `:8791`）。

- step / kimi / deepseek → 薄 loop 直连模型 API
- 工具：`web_search` / `web_fetch` / `memory_write` / `memory_list`
- 状态：本机 SQLite（`~/.moss/data/moss.db`）
- 密钥：`~/.moss/.env`，可回退读 `~/.hermes/.env`

```bash
# 从仓库根目录
../.venv/bin/python app.py
```
