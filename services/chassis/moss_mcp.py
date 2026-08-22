"""Codex App Server 可调用的 MOSS 产品层工具（stdio MCP）。"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from desktop_control import open_path, open_url, screenshot
from store import init_db, list_memory, upsert_memory

mcp = FastMCP(
    "moss",
    instructions="MOSS 的本机长期记忆和 macOS 产品操作。",
    log_level="ERROR",
)


@mcp.tool()
def memory_list(limit: int = 30) -> list[dict]:
    """读取主人的 MOSS 本机长期记忆。"""
    return list_memory(max(1, min(100, int(limit or 30))))


@mcp.tool()
def memory_write(content: str, kind: str = "note") -> dict:
    """仅在主人要求记住偏好、规则或长期事实时，写入 MOSS 本机记忆。"""
    text = str(content or "").strip()
    if not text:
        raise ValueError("content 不能为空")
    return upsert_memory(text, str(kind or "note"))


@mcp.tool()
async def mac_open_url(url: str) -> str:
    """用 macOS 默认浏览器打开 http(s) URL。"""
    return await open_url(url)


@mcp.tool()
async def mac_open_path(path: str, app: str = "") -> str:
    """用 macOS 打开本地文件、目录或 App。"""
    return await open_path(path, app or None)


@mcp.tool()
async def mac_screenshot(path: str = "") -> str:
    """截取当前 Mac 屏幕，返回图片绝对路径。"""
    return await screenshot(path or None)


if __name__ == "__main__":
    init_db()
    mcp.run(transport="stdio")
