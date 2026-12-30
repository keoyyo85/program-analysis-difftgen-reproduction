"""Single-worker localhost gateway. Run python server.py and open the printed link."""
import asyncio
import hashlib
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import Response
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import PlainTextResponse

import sys
if __name__ == "__main__" and "--connector" in sys.argv:
    from workbuddy import app as connector
    connector.run(transport="stdio")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent
HOME = Path(sys.executable).parent if getattr(sys,"frozen",False) else ROOT
DATA = Path(os.getenv("AG_DATA", HOME / "data"))
DATA.mkdir(exist_ok=True)
PORT = int(os.getenv("AG_PORT", "8000"))
URL = f"http://127.0.0.1:{PORT}"
TTL = int(os.getenv("AG_TTL", "60"))
ADMIN = os.getenv("AG_ADMIN") or secrets.token_hex(32)
GATE, WORKER = secrets.token_hex(32), secrets.token_hex(32)
BUDDY = secrets.token_hex(32)
DOC, REPORT = DATA / "README.md", DATA / "report.txt"
if not DOC.exists():
    DOC.write_text("AgentGuard · 本地项目文档\n普通文档允许读取，报告写入需要审批。", encoding="utf8")

db = sqlite3.connect(DATA / "audit.db", isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS events(
 id TEXT PRIMARY KEY, started REAL, tool TEXT, target TEXT, rule TEXT,
 status TEXT, digest TEXT, deadline REAL, decision TEXT, finished REAL);
CREATE TABLE IF NOT EXISTS policy(name TEXT PRIMARY KEY, enabled INTEGER);
INSERT OR IGNORE INTO policy VALUES('read_review',0);
CREATE TABLE IF NOT EXISTS executions(id TEXT PRIMARY KEY, tool TEXT, at REAL);
""")
# A crash during a file operation leaves an uncertain result. Never replay it.
db.execute("UPDATE events SET status='interrupted',finished=? WHERE status IN ('pending','running')",
           (time.time(),))
waiting = {}
from policy import Rules, sensitive, assess
import model_api
from workspace import Workspace, Tool, WRITES
from typing import get_args
space = Workspace(DATA / "workspace")
plans = {}
gateway = FastMCP("AgentGuard", stateless_http=True, json_response=True)
worker = FastMCP("Lab", stateless_http=True, json_response=True)
gw_app, lab_app = gateway.streamable_http_app(), worker.streamable_http_app()


@asynccontextmanager
async def lifespan(app):
    async with gateway.session_manager.run(), worker.session_manager.run():
        (DATA / 'connector.key').write_text(BUDDY, encoding='ascii')
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class Guard:
    """Protect mounted MCP endpoints without buffering streaming responses."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = dict(scope["headers"])
            prefix = scope["path"].split("/")[1]
            key = {"buddy": BUDDY, "api": ADMIN, "gateway": GATE, "lab": WORKER}.get(prefix)
            if (h.get(b"host") != URL[7:].encode() or h.get(b"origin", URL.encode()) != URL.encode()
                    or key and not secrets.compare_digest(h.get(b"authorization", b""), ("Bearer "+key).encode())):
                return await PlainTextResponse("Forbidden", 403)(scope, receive, send)
        await self.app(scope, receive, send)


app.add_middleware(Guard)
app.mount("/gateway", gw_app)
app.mount("/lab", lab_app)


import json

db.executescript("""
CREATE TABLE IF NOT EXISTS frames(
 event TEXT, stamp REAL, route TEXT, direction TEXT, method TEXT, code INTEGER, info TEXT);
CREATE INDEX IF NOT EXISTS frames_event ON frames(event);
INSERT OR IGNORE INTO policy VALUES('write_block',0);
CREATE TABLE IF NOT EXISTS permissions(tool TEXT PRIMARY KEY, allowed INTEGER);
INSERT OR IGNORE INTO permissions VALUES('read_file',1),('write_report',1);
CREATE TABLE IF NOT EXISTS risk(event TEXT PRIMARY KEY, source TEXT, score INTEGER, level TEXT);
CREATE TABLE IF NOT EXISTS snapshots(
 event TEXT PRIMARY KEY, read_review INTEGER, write_block INTEGER, decided REAL);
CREATE TABLE IF NOT EXISTS changes(stamp REAL, name TEXT, enabled INTEGER);
""")


@asynccontextmanager
async def session(route, key, trace):
    # Persist only protocol metadata. Never retain headers, arguments or tool output.
    def record(direction, method, code, packet):
        meta = {k: packet[k] for k in ("id","jsonrpc","method") if k in packet}
        body = packet.get("params") or packet.get("result") or {}
        for k in ("protocolVersion","name","isError"):
            if k in body:
                meta[k] = body[k]
        if "error" in packet:
            meta["errorCode"] = packet["error"].get("code")
        db.execute("INSERT INTO frames VALUES(?,?,?,?,?,?,?)",
                   (trace,time.time(),route,direction,method,code,json.dumps(meta)))

    async def outgoing(request):
        if request.method == "POST":
            packet = json.loads(request.content)
            request.extensions["rpc_method"] = packet["method"]
            record("request", packet["method"], None, packet)

    async def incoming(response):
        method = response.request.extensions.get("rpc_method")
        if method:
            packet = {}
            if "application/json" in response.headers.get("content-type",""):
                await response.aread()
                packet = response.json() if response.content.strip() else {}
            record("response", method, response.status_code, packet)

    def local_client(**kw):
        return httpx.AsyncClient(trust_env=False,
            event_hooks={"request":[outgoing],"response":[incoming]}, **kw)

    async with streamablehttp_client(URL + route + "/mcp", headers={"Authorization": "Bearer "+key},
                                    timeout=TTL+15, httpx_client_factory=local_client) as (rx, tx, _):
        async with ClientSession(rx, tx) as client:
            await client.initialize()
            yield client


for op in get_args(Tool):
    db.execute("INSERT OR IGNORE INTO permissions VALUES(?,1)",(op,))


@worker.tool()
async def file_operation(event: str) -> str:
    tool,name,text,old = plans.pop(event)
    output = space.execute(tool,name,text,old)
    db.execute("INSERT INTO executions VALUES(?,?,?)",(event,tool,time.time()))
    return output


@worker.tool()
async def execute(event: str, action: Literal["read_file","write_report"], content: str) -> str:
    # Only fixed resources are exposed, never user-supplied filesystem paths.
    path = DOC if action == "read_file" else REPORT
    if not re.fullmatch("[0-9a-f]{24}", event) or path.is_symlink() or sensitive.search(content):
        raise ValueError("Unsafe resource")
    db.execute("INSERT INTO executions VALUES(?,?,?)", (event, action, time.time()))
    if action == "read_file":
        text = DOC.read_text(encoding="utf8")
        return "[敏感输出已隐藏]" if sensitive.search(text) else text[:4096]
    tmp = DATA / (event + ".tmp")
    with tmp.open("x", encoding="utf8") as f:
        f.write(content)
    tmp.replace(REPORT)
    return "已写入 report.txt"


def review_reads():
    return bool(db.execute("SELECT enabled FROM policy WHERE name='read_review'").fetchone()[0])


@contextmanager
def atomic():
    # SQLite is in autocommit mode; never await inside this transaction.
    db.execute("BEGIN")
    try:
        yield
        db.commit()
    except Exception:
        db.rollback()
        raise


import regression
regression.install(app, db, atomic)


async def process(tool, target, content=""):
    meta = gateway.get_context().request_context.meta
    event = getattr(meta, "trace", None)
    if not isinstance(event, str) or not re.fullmatch("[a-f0-9]{24}",event):
        event = secrets.token_hex(12)
    source = getattr(meta,"origin","lab")
    start = time.time()
    workspace = tool in get_args(Tool)
    write = tool == "write_report" or tool in WRITES
    rules = Rules(**dict(db.execute("SELECT name,enabled FROM policy")))
    old = None
    if workspace:
        rule,state,old = space.prepare(tool,target,content,rules)
    else:
        rule,state = rules.evaluate(tool,target,content)
    permission = db.execute("SELECT allowed FROM permissions WHERE tool=?", (tool,)).fetchone()
    if rule == "protected":
        target = "[非授权资源]"
    if not permission or not permission[0]:
        rule,state = "not_allowed","blocked"
    score,level = assess(rule)
    deadline = start + TTL if state == "pending" else None
    digest = hashlib.sha256(content.encode()).hexdigest() if write else None
    # Commit both records before yielding to another request.
    with atomic():
        db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (event,start,tool,target,rule,state,digest,deadline,None,None))
        db.execute("INSERT INTO risk VALUES(?,?,?,?)",(event,source,score,level))
        db.execute("INSERT INTO snapshots VALUES(?,?,?,NULL)",
                   (event,rules.read_review,rules.write_block))
    try:
        if state == "blocked":
            raise ValueError("DENY " + event)
        if state == "pending":
            # The immutable original arguments stay here. The browser sends only a decision.
            future = asyncio.get_running_loop().create_future()
            waiting[event] = (future, deadline, content, tool, target, old if tool=="replace_text" else None)
            try:
                approved = await asyncio.wait_for(future, TTL)
            except TimeoutError:
                state = "expired"
                raise ValueError("TIMEOUT " + event)
            finally:
                waiting.pop(event, None)
            if not approved:
                state = "rejected"
                raise ValueError("REJECT " + event)
            state = "running"
            db.execute("UPDATE events SET status=? WHERE id=?", (state,event))
        async with session("/lab", WORKER, event) as client:
            if workspace:
                plans[event]=(tool,target,content,old)
                result = await client.call_tool("file_operation",{"event":event})
            else:
                result = await client.call_tool("execute", {"event":event,"action":tool,"content":content})
            if result.isError:
                raise ValueError("Worker error")
            output = result.content[0].text
        state = "success"
        return output
    finally:
        plans.pop(event,None)
        if state in ("pending","running"):
            state = "failed"
        db.execute("UPDATE events SET status=?,finished=? WHERE id=?", (state,time.time(),event))


@gateway.tool()
async def workspace_action(operation: Tool, name: str, text: str) -> str:
    return await process(operation, name, text)


@gateway.tool()
async def read_file(path: str) -> str:
    return await process("read_file", path)


@gateway.tool()
async def write_report(content: str) -> str:
    return await process("write_report", "report.txt", content)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal["read_file","write_report"]
    value: str = Field(min_length=1,max_length=1000)


@app.post("/api/run")
async def run(req: Request):
    return await invoke(req,"lab")


@app.post("/buddy/{task}")
async def buddy(task: Literal["public","protected","report"]):
    _,tool,_,value = model_api.TASKS[task]
    result = await invoke(Request(tool=tool,value=value),"workbuddy")
    return {"ok":result["ok"]}


@app.post("/api/model/{task}")
async def model_run(task: Literal["public","protected","report"]):
    try:
        tool, value = await model_api.propose(task)
    except (httpx.HTTPError, ValueError) as exc:
        return {"ok":False,"output":str(exc) if type(exc) is ValueError else "模型连接失败，请检查本机配置"}
    return await invoke(Request(tool=tool,value=value),"model")


@app.post("/api/permissions/{tool}/{allowed}")
async def permission(tool: Tool | Literal["read_file","write_report"], allowed: bool):
    with atomic():
        db.execute("UPDATE permissions SET allowed=? WHERE tool=?", (int(allowed),tool))
        regression.snapshot(db,tool)
    return {"allowed":allowed}


class FileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="",max_length=256)
    text: str = Field(default="",max_length=16384)


@app.post("/buddy/files/{tool}")
async def files(tool: Tool, args: FileArgs):
    trace = secrets.token_hex(12)
    params = {"operation":tool,"name":"workspace" if tool=="list_files" else args.name,
              "text":args.text if tool in WRITES else ""}
    async with session("/gateway",GATE,trace) as client:
        result = await client.call_tool("workspace_action",params,meta={"trace":trace,"origin":"workbuddy"})
    if result.isError:
        row = db.execute("SELECT status,rule FROM events WHERE id=?", (trace,)).fetchone()
        return {"ok":False,"output":"未执行或未确认，请查看审计 " + (" / ".join(row) if row else "")}
    return {"ok":True,"output":result.content[0].text}


async def invoke(req, origin):
    arg = "path" if req.tool == "read_file" else "content"
    trace = secrets.token_hex(12)
    async with session("/gateway", GATE, trace) as client:
        result = await client.call_tool(req.tool, {arg:req.value}, meta={"trace":trace,"origin":origin})
        text = result.content[0].text
        if result.isError:
            messages = {"DENY": "策略已拦截，请查看调用审计", "REJECT": "审批已拒绝，工具未执行",
                        "TIMEOUT": "审批已超时，工具未执行"}
            text = next((v for k,v in messages.items() if k in text), "执行失败，请检查审计记录")
        return {"ok":not result.isError,"output":text}


@app.post("/api/decision/{event}/{action}")
async def decide(event: str, action: Literal["approve","reject"]):
    item = waiting.get(event)
    if not item or item[0].done() or time.time() >= item[1]:
        raise HTTPException(409,"请求已处理或超时")
    with atomic():
        db.execute("UPDATE events SET decision=? WHERE id=?", (action,event))
        db.execute("UPDATE snapshots SET decided=? WHERE event=?", (time.time(),event))
    item[0].set_result(action == "approve")
    return {"ok":True}


@app.post("/api/policy/{enabled}")
async def policy(enabled: bool):
    return await configure("read_review", enabled)


@app.post("/api/rules/{name}/{enabled}")
async def configure(name: Literal["read_review","write_block"], enabled: bool):
    with atomic():
        db.execute("UPDATE policy SET enabled=? WHERE name=?", (int(enabled),name))
        db.execute("INSERT INTO changes VALUES(?,?,?)",(time.time(),name,int(enabled)))
        regression.snapshot(db,name)
    return {"review":review_reads()}


@app.get("/api/evidence/{event}")
async def evidence(event: str):
    row = db.execute("""SELECT e.id,e.tool,e.rule,e.status,e.decision,e.started,e.finished,
        s.read_review,s.write_block,s.decided,r.source,r.score,r.level,x.at invoked FROM events e LEFT JOIN risk r ON r.event=e.id
        LEFT JOIN snapshots s ON e.id=s.event LEFT JOIN executions x USING(id)
        WHERE e.id=?""",(event,)).fetchone()
    if not row:
        raise HTTPException(404,"Unknown event")
    calls = list(db.execute("""SELECT route, direction, code, info FROM frames
        WHERE event=? AND method='tools/call' ORDER BY rowid""",(event,)))
    return {"event":dict(row), "calls":[dict(r) for r in calls]}


@app.get("/api/trace/{event}")
async def frames(event: str):
    return [dict(r) for r in db.execute("SELECT * FROM frames WHERE event=? ORDER BY rowid",(event,))]


def metrics():
    hour = int(time.time()//3600)
    base = (hour-23)*3600
    buckets = [{"at":base+i*3600,"total":0,"risk":0} for i in range(24)]
    for r in db.execute("""SELECT cast(started/3600 AS INT) h,count(*) n,
            sum(status IN ('blocked','rejected','expired')) risk
            FROM events WHERE started>=? GROUP BY h""",(base,)):
        buckets[r["h"]-hour+23].update(total=r["n"],risk=r["risk"])
    return dict(hours=buckets,counts=dict(db.execute(
        "SELECT status,count(*) FROM events WHERE started>=? GROUP BY status",(base,))),
        settings=dict(db.execute("SELECT * FROM policy")),
        changes=[dict(r) for r in db.execute("SELECT * FROM changes ORDER BY rowid DESC LIMIT 10")])


@app.get("/api/state")
async def snapshot():
    rows = [dict(r) for r in db.execute("""SELECT e.*, r.source,r.score,r.level, x.at AS invoked FROM events e LEFT JOIN risk r ON r.event=e.id
            LEFT JOIN executions x USING(id) ORDER BY started DESC LIMIT 200""")]
    return {**metrics(),"permissions":dict(db.execute("SELECT * FROM permissions")),
            "configured":all(model_api.config()),"events":rows,"review":review_reads(),"ttl":TTL,
            "localPreview":space.preview,"pending":[dict(id=k,deadline=d,preview=c,tool=t,target=n,before=o) for k,(f,d,c,t,n,o) in waiting.items() if not f.done()]}


import audit_export
audit_export.init(db)

@app.get("/api/audit/export")
async def audit_export_csv(query: str = "", status: str = "", scope: str = "all", risk: str = ""):
    if risk not in ("", "低", "中", "高", "严重") or scope not in ("all", "abnormal") or (status and status not in audit_export.LABELS):
        raise HTTPException(400, "Invalid export filter")
    data, meta = audit_export.export_csv(db, query, status, scope, risk)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(content=data, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="agentguard-audit-{stamp}.csv"',
        "X-Audit-Rows": str(meta["rows"]),
        "X-Audit-SHA256": meta["sha256"],
        "X-Audit-Desensitized": str(meta["desensitized"]),
        "Cache-Control": "no-store",
    })


@app.get("/api/audit/exports")
async def audit_exports():
    return [dict(r) for r in db.execute("SELECT * FROM exports ORDER BY rowid DESC LIMIT 20")]


if (ROOT / "web/dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))

if __name__ == "__main__":
    import webbrowser
    async def main():
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                               access_log=False, log_level="warning"))
        async def launch():
            while not server.started:
                await asyncio.sleep(.1)
            link = URL + "/#" + ADMIN
            print(link, flush=True)
            if "--open" in sys.argv or (getattr(sys,"frozen",False) and "--no-open" not in sys.argv):
                await asyncio.to_thread(webbrowser.open, link)
        task = asyncio.create_task(launch())
        try:
            await server.serve()
        finally:
            task.cancel()
            db.close()
    asyncio.run(main())
