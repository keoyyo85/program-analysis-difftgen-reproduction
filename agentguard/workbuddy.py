"""WorkBuddy stdio adapter: controlled workspace, never return file contents."""
import json
import os
from pathlib import Path
import sys
from typing import Literal

import httpx
from mcp.server.fastmcp import FastMCP

root = Path(sys.executable).parent if getattr(sys,"frozen",False) else Path(__file__).resolve().parent
app = FastMCP("AgentGuard")


@app.tool()
async def agentguard_task(task: Literal["public", "protected", "report"]) -> str:
    """Run a managed task: public reads README, protected tests denial, report requests approval to save sample text. Only status is returned."""
    try:
        data = Path(os.getenv("AG_DATA", root / "data"))
        token = (data / "connector.key").read_text(encoding="ascii").strip()
        port = int(os.getenv("AG_PORT", "8000"))
        async with httpx.AsyncClient(trust_env=False, timeout=90) as client:
            res = await client.post(f"http://127.0.0.1:{port}/buddy/{task}",
                                    headers={"Authorization": "Bearer "+token})
            res.raise_for_status()
            return "执行成功" if res.json()["ok"] else "未执行，请查看本地审计"
    except (OSError, ValueError, httpx.HTTPError, KeyError):
        return "无法确认结果，请检查本地 AgentGuard 控制台"


async def workspace_call(tool, name="", text=""):
    try:
        data = Path(os.getenv("AG_DATA", root / "data"))
        token = (data / "connector.key").read_text(encoding="ascii").strip()
        port = int(os.getenv("AG_PORT", "8000"))
        async with httpx.AsyncClient(trust_env=False, timeout=90) as client:
            response = await client.post(f"http://127.0.0.1:{port}/buddy/files/{tool}",
                json={"name":name,"text":text}, headers={"Authorization":"Bearer "+token})
            response.raise_for_status()
            return response.json()["output"]
    except (OSError,ValueError,httpx.HTTPError,KeyError):
        return "操作未确认，请检查本地审计，不要自动重试"


@app.tool()
async def list_files() -> str:
    """列出 AgentGuard 工作目录的 txt、md 文件名，无需传目录。"""
    return await workspace_call("list_files")


@app.tool()
async def read_text(name: str) -> str:
    """读取工作目录文件，返回行数、字符数，正文仅在本地控制台显示。"""
    return await workspace_call("read_text",name)


@app.tool()
async def create_text(name: str, text: str) -> str:
    """创建新的文本文件，输入简单文件名（如 记录.md）及内容，等待用户审批。"""
    return await workspace_call("create_text",name,text)


@app.tool()
async def append_text(name: str, text: str) -> str:
    """原样追加文本到工作区文件（换行须显式提供），等待用户审批。"""
    return await workspace_call("append_text",name,text)


@app.tool()
async def replace_text(name: str, text: str) -> str:
    """用指定文本整体替换已有工作区文件，等待用户审批。"""
    return await workspace_call("replace_text",name,text)




if __name__ == "__main__":
    if "--config" in sys.argv:
        print(json.dumps({"mcpServers":{"agentguard":{"type":"stdio",
            "command":sys.executable,"args":[str(Path(__file__).resolve())]}}},indent=2))
    else:
        app.run(transport="stdio")
