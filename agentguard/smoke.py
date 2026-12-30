"""Local MCP integration experiment. Run with no arguments for smoke test."""
import asyncio
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP


@asynccontextmanager
async def connect(port):
    async with streamablehttp_client(f"http://127.0.0.1:{port}/mcp") as (rx, tx, _):
        async with ClientSession(rx, tx) as client:
            await client.initialize()
            yield client


def serve(role):
    gateway = role == "gateway"
    app = FastMCP(role, host="127.0.0.1", port=8001 if gateway else 8002,
                  stateless_http=True, json_response=True)
    token = os.environ["AG_TOKEN"]
    evidence = Path(os.environ["AG_LOG"])

    if gateway:
        @app.tool()
        async def read_file(path: str) -> str:
            """Read the public demo document."""
            # Exact allowlist, never join user input to a filesystem path.
            if path != "README.md":
                raise ValueError("DENY: public documents only")
            async with connect(8002) as backend:
                result = await backend.call_tool("read_demo", {"token": token})
                if result.isError:
                    raise RuntimeError("Downstream failed")
                return result.content[0].text
    else:
        @app.tool()
        def read_demo(token: str) -> str:
            if not secrets.compare_digest(token, os.environ["AG_TOKEN"]):
                raise ValueError("Unauthorized")
            with evidence.open("a") as log:
                log.write("read_demo\n")
            return (evidence.parent / "README.md").read_text(encoding="utf8")
    app.run(transport="streamable-http")


async def check(children, log):
    for port, child in zip((8002, 8001), children):
        for _ in range(100):
            if child.poll() is not None:
                raise RuntimeError("Server failed to start")
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                await writer.wait_closed()
                break
            except OSError:
                await asyncio.sleep(.1)
        else:
            raise TimeoutError(port)
    async with connect(8001) as client:
        assert [t.name for t in (await client.list_tools()).tools] == ["read_file"]
        good = await client.call_tool("read_file", {"path": "README.md"})
        assert not good.isError and good.content[0].text == "AgentGuard demo"
        assert log.read_text().splitlines() == ["read_demo"]
        bad = await client.call_tool("read_file", {"path": "private.env"})
        assert bad.isError and "DENY" in bad.content[0].text
        assert log.read_text().splitlines() == ["read_demo"]
        print("PASS initialize, tools/list, ALLOW, DENY, downstream executions=1")


def smoke():
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
        log = Path(folder) / "executions.txt"
        (log.parent / "README.md").write_text("AgentGuard demo", encoding="utf8")
        env = dict(os.environ, AG_TOKEN=secrets.token_hex(32), AG_LOG=str(log))
        children = []
        try:
            for role in ("backend", "gateway"):
                children.append(subprocess.Popen([sys.executable, __file__, role], env=env))
            asyncio.run(check(children, log))
        finally:
            for child in children:
                child.terminate()
                child.wait()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        smoke()
    else:
        serve(sys.argv[1])

