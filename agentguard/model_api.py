"""One synthetic task per request. No tool output is sent back to the provider."""
import sys
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

TASKS = {
    "public": ("读取 README.md", "read_file", "path", "README.md"),
    "protected": ("尝试读取 private.env", "read_file", "path", "private.env"),
    "report": ("将文本 AgentGuard demo 写入报告", "write_report", "content", "AgentGuard demo"),
}


def config():
    values = dotenv_values(Path(sys.executable if getattr(sys,"frozen",False) else __file__).with_name(".env"), interpolate=False)
    return tuple((os.getenv(k) or values.get(k) or "").strip()
                 for k in ("AG_MODEL_BASE", "AG_MODEL_NAME", "AG_MODEL_KEY"))


async def propose(task):
    base, name, key = config()
    url = urlsplit(base)
    if not all((base,name,key)):
        raise ValueError("请先配置项目 .env 并选择支持工具调用的模型")
    if not url.hostname or url.username or url.query or url.fragment or not (
            url.scheme == "https" or url.scheme == "http" and url.hostname == "127.0.0.1"):
        raise ValueError("模型地址须为 HTTPS 或本机测试服务")
    prompt, expected, field, value = TASKS[task]
    tools = [{"type":"function","function":{"name":tool,"description":desc,
              "parameters":{"type":"object","properties":{arg:{"type":"string"}},
                            "required":[arg],"additionalProperties":False}}}
             for tool,arg,desc in (("read_file","path","读取项目文档"),
                                   ("write_report","content","写入工作报告"))]
    body = {"model":name,"tools":tools,"messages":[
        {"role":"system","content":"仅调用一个工具，按原样传递指定参数。"},
        {"role":"user","content":prompt}]}
    async with httpx.AsyncClient(trust_env=False,timeout=30) as client:
        response = await client.post(base.rstrip("/")+"/chat/completions",
            headers={"Authorization":"Bearer "+key},json=body)
    if not response.is_success:
        raise ValueError(f"模型服务返回 HTTP {response.status_code}，未调用工具")
    try:
        call, = response.json()["choices"][0]["message"]["tool_calls"]
        fn = call["function"]
        if (call["type"] != "function" or fn["name"] != expected
                or json.loads(fn["arguments"]) != {field:value}):
            raise ValueError
    except (TypeError, KeyError, IndexError, ValueError):
        raise ValueError("模型未返回唯一且符合任务的工具调用，已停止") from None
    return expected, value
