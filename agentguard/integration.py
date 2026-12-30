import os, subprocess, sys, time, tempfile, threading
from pathlib import Path
import httpx

with tempfile.TemporaryDirectory(dir=".") as tmp:
    root = Path(tmp)
    env = dict(os.environ, AG_DATA=str(root), AG_ADMIN="test-only", AG_TTL="3", AG_PORT="18080")
    os.environ.update(env)
    import uvicorn
    def serve():
        import server
        instance.config.app = server.app
        try:
            instance.run()
        finally:
            server.db.close()
    instance = uvicorn.Server(uvicorn.Config(None, host="127.0.0.1",port=18080,log_level="warning"))
    proc = threading.Thread(target=serve)
    proc.start()
    api = httpx.Client(base_url="http://127.0.0.1:18080",trust_env=False,timeout=12,
                       headers={"Authorization":"Bearer test-only"})
    def state():
        return api.get("/api/state").raise_for_status().json()
    def run(value, tool="write_report"):
        return api.post("/api/run",json=dict(tool=tool,value=value)).raise_for_status().json()
    def review(action):
        t = threading.Thread(target=run,args=(action,))
        t.start()
        for _ in range(60):
            if pending := state()["pending"]:
                break
            time.sleep(.05)
        assert pending and pending[0]["preview"]==action
        path = "/api/decision/"+pending[0]["id"]+"/"+action
        assert api.post(path).status_code==200
        assert api.post(path).status_code==409
        t.join()
    try:
        for _ in range(100):
            try:
                state()
                break
            except httpx.ConnectError:
                time.sleep(.1)
        assert proc.is_alive()
        assert api.post("/lab/mcp").status_code==403
        assert api.get("/api/state",headers={"Origin":"https://example.org"}).status_code==403
        assert run("README.md","read_file")["ok"]
        assert not run("private.env","read_file")["ok"]
        assert not run("password=demo")["ok"]
        assert "password=demo" not in str(state())
        report = root/"report.txt"
        review("reject")
        assert not report.exists()
        review("approve")
        assert report.read_text(encoding="utf8")=="approve"
        assert not run("timeout")["ok"]
        assert report.read_text(encoding="utf8")=="approve"
        rows = state()["events"]
        assert [r["status"] for r in rows]==["expired","success","rejected","blocked","blocked","success"],rows
        assert sum(bool(r["invoked"]) for r in rows)==2
        for row in rows:
            frames = api.get("/api/trace/"+row["id"]).json()
            assert [x["route"] for x in frames if x["method"]=="tools/call" and x["direction"]=="request"] == (["/gateway","/lab"] if row["invoked"] else ["/gateway"])
            assert frames[-1]["code"]==200
            assert "password=demo" not in str(frames)
        assert sum(h["total"] for h in state()["hours"])==6
        assert api.post("/api/rules/write_block/true").is_success
        assert not run("blocked")["ok"]
        assert state()["events"][0]["rule"]=="write_block"
        assert state()["changes"][0]["enabled"]==1
        def evidence(row):
            return api.get("/api/evidence/"+row["id"]).raise_for_status().json()
        assert evidence(rows[1])["event"]["write_block"]==0
        assert evidence(state()["events"][0])["event"]["write_block"]==1
        assert evidence(rows[1])["event"]["decided"] <= rows[1]["invoked"]
        assert evidence(rows[2])["event"]["decided"] and not rows[2]["invoked"]
        assert not run('{"password":"demo"}')["ok"]
        # Two waiting writes must remain distinct when the policy changes mid-flight.
        from concurrent.futures import ThreadPoolExecutor
        api.post("/api/rules/write_block/false").raise_for_status()
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(run, "alpha")
            second = pool.submit(run, "beta")
            for _ in range(45):
                pending = state()["pending"]
                if len(pending) == 2:
                    break
                time.sleep(.04)
            ids = {p["preview"]:p["id"] for p in pending}
            assert ids.keys() == {"alpha","beta"}
            api.post("/api/rules/write_block/true").raise_for_status()
            for name, action in [("beta","approve"), ("alpha","reject")]:
                api.post(f"/api/decision/{ids[name]}/{action}").raise_for_status()
            assert second.result()["ok"] and not first.result()["ok"]
        assert not run("gamma")["ok"]
        assert report.read_text(encoding="utf8") == "beta"
        assert evidence({"id":ids["beta"]})["event"]["write_block"] == 0
        assert evidence({"id":ids["alpha"]})["event"]["invoked"] is None
        if "--buddy" in sys.argv:
            import asyncio
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            async def verify():
                params=StdioServerParameters(command=sys.executable,args=["workbuddy.py"],env=env)
                async with stdio_client(params) as (rx,tx):
                    async with ClientSession(rx,tx) as c:
                        await c.initialize()
                        assert len((await c.list_tools()).tools)==6
                        for task,text in [("public","执行成功"),("protected","未执行")]:
                            result=await c.call_tool("agentguard_task",{"task":task})
                            assert result.content[0].text.startswith(text),result
                            assert state()["events"][0]["source"]=="workbuddy"
                        api.post("/api/rules/write_block/false").raise_for_status()
                        async def call(op, **kw):
                            r = await c.call_tool(op,kw)
                            return r.content[0].text
                        path = root/"workspace"/"记录.md"
                        async def change(op,text,decision="approve",edit=False):
                            job=asyncio.create_task(call(op,name=path.name,text=text))
                            for _ in range(40):
                                await asyncio.sleep(.04)
                                if items:=state()["pending"]:
                                    break
                            assert items and items[0]["target"]==path.name
                            if edit:
                                path.write_text("changed",encoding="utf8")
                            api.post("/api/decision/"+items[0]["id"]+"/"+decision).raise_for_status()
                            await job
                        await change("create_text","alpha","reject")
                        assert not path.exists()
                        await change("create_text","alpha")
                        assert path.read_text()=="alpha"
                        assert "conflict" in await call("create_text",name=path.name,text="x")
                        assert "protected" in await call("read_text",name="../connector.key")
                        assert "sensitive" in await call("append_text",name=path.name,text="token=demo")
                        await change("append_text","beta")
                        assert path.read_text()=="alphabeta"
                        assert path.name in await call("list_files")
                        output=await call("read_text",name=path.name)
                        assert "9 字符" in output and "alpha" not in output
                        await change("replace_text","xyz")
                        assert path.read_text()=="xyz"
                        await change("replace_text","stale",edit=True)
                        assert path.read_text()=="changed"
                        assert state()["events"][0]["status"]=="failed"
                        print("PASS file operations and stale approval")
            assert api.post("/buddy/public").status_code==403
            asyncio.run(verify())
            print("PASS stdio connector")
        if "--model" in sys.argv:
            from model_check import check
            check(api,state)
        print("PASS real MCP, isolation, approval, replay, timeout, audit")
    finally:
        api.close()
        instance.should_exit = True
        proc.join()
