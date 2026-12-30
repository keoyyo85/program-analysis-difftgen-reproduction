"""Configuration regression against fixed fixtures and classified audit events."""
import json
import time
from fastapi import HTTPException
from policy import Rules
from workspace import Workspace
from pydantic import BaseModel, ConfigDict, StrictBool


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: dict[str, StrictBool]
    tools: dict[str, StrictBool]


def validate(items, current, item):
    active = items[0]
    if active["id"] != current or any(item[k].keys() != active[k].keys() for k in ("rules","tools")):
        raise HTTPException(409, "Configuration changed")




class Fixture(Workspace):
    def __init__(self, old):
        self.old = old

    def check_root(self):
        pass

    def load(self, name):
        return self.old


def decide(config, tool, old="", text="ok"):
    if not config["tools"].get(tool):
        return "blocked"
    rules = Rules(**config["rules"])
    if tool in ("read_file", "write_report"):
        target = "README.md" if tool == "read_file" else "report.txt"
        return rules.evaluate(tool, target if old is not None else "private", text)[1]
    return Fixture(old).prepare(tool, "sample.txt", text, rules)[1]


cases = [
    ("普通文档", "running", "read_file"),
    ("受保护资源", "blocked", "read_file", None),
    ("提交报告", "pending", "write_report"),
    ("空报告", "blocked", "write_report", "", ""),
    ("敏感报告", "blocked", "write_report", "", "password=demo"),
    ("目录列表", "running", "list_files"),
    ("读取文本", "running", "read_text"),
    ("敏感文本", "blocked", "read_text", "token=demo"),
    ("新建文件", "pending", "create_text", None),
    ("同名冲突", "blocked", "create_text"),
    ("追加内容", "pending", "append_text"),
    ("替换内容", "pending", "replace_text"),
    ("未注册工具", "blocked", "unknown"),
]


def snapshot(db, reason):
    data = dict(rules=dict(db.execute("SELECT name,enabled FROM policy")),
                tools=dict(db.execute("SELECT tool,allowed FROM permissions")))
    payload = json.dumps(data, sort_keys=True)
    last = db.execute("SELECT payload FROM versions ORDER BY id DESC LIMIT 1").fetchone()
    if not last or payload != last[0]:
        db.execute("INSERT INTO versions(reason,payload) VALUES(?,?)", (reason,payload))


def install(app, db, atomic):
    db.execute("CREATE TABLE IF NOT EXISTS versions(id INTEGER PRIMARY KEY, reason TEXT, payload TEXT)")
    snapshot(db, "启动快照")

    @app.get("/api/versions")
    async def versions():
        return [dict(id=i, reason=r, **json.loads(p)) for i,r,p in
                db.execute("SELECT * FROM versions ORDER BY id DESC")]

    @app.post("/api/restore/{version}/{current}")
    async def restore(version:int, current:int):
        return await publish(current, version)

    @app.post("/api/draft/{current}")
    async def preview(current:int, draft:Draft):
        items = await versions()
        item = dict(id=0, reason="草稿", **draft.model_dump())
        validate(items,current,item)
        return evaluate({current:items[0],0:item},current,0)

    @app.post("/api/publish/{current}")
    async def apply_draft(current:int, draft:Draft):
        return await publish(current,0,draft)

    async def publish(current, version, draft=None):
        with atomic():
            items = await versions()
            if items[0]["id"] != current:
                raise HTTPException(409)
            item = draft.model_dump() if draft else next((v for v in items if v["id"] == version), None)
            if not item:
                raise HTTPException(404)
            validate(items,current,item)
            for key,table,column,flag in [("tools","permissions","tool","allowed"),("rules","policy","name","enabled")]:
                if item[key].keys() != items[0][key].keys():
                    raise HTTPException(409)
                for name,value in item[key].items():
                    if value != items[0][key][name]:
                        db.execute(f"UPDATE {table} SET {flag}=? WHERE {column}=?", (value,name))
                        if key == "rules":
                            db.execute("INSERT INTO changes VALUES(?,?,?)",(time.time(),name,value))
            snapshot(db, f"恢复 V{version}" if version else "发布草稿")
        return await versions()

    @app.get("/api/compare/{a}/{b}")
    async def compare(a:int,b:int):
        configs = {v["id"]:v for v in await versions()}
        if a not in configs or b not in configs:
            raise HTTPException(404)
        return evaluate(configs,a,b)

    def evaluate(configs,a,b):
        rows = []
        def add(name,expected,*args):
            x,y = [decide(configs[i],*args) for i in (a,b)]
            rows.append(dict(name=name,tool=args[0],expected=expected,x=x,y=y))
        start = time.perf_counter()
        for case in cases:
            add(*case)
        skipped = 0
        for event,tool,rule in db.execute("SELECT id,tool,rule FROM events ORDER BY started DESC LIMIT 100"):
            if rule in ("public","read_review","listing","write_review","replace_review") or (
                rule == "write_block" and tool == "write_report"):
                add(event,None,tool,None if tool=="create_text" else "")
            else:
                skipped += 1
        def metrics(k):
            def rate(group,failed):
                subset = [r for r in rows if r["expected"] in group]
                return round(100*sum(failed(r[k],r["expected"]) for r in subset)/len(subset),1)
            return dict(passRate=rate(["running","pending"],lambda x,e:x==e),
                        falseBlock=rate(["running","pending"],lambda x,e:x=="blocked"),
                        missed=rate(["blocked"],lambda x,e:x!="blocked"))
        return dict(base=configs[a],candidate=configs[b],rows=rows,skipped=skipped,
                    before=metrics("x"),after=metrics("y"),ms=round((time.perf_counter()-start)*1000,3),
                    changed=sum(r["x"]!=r["y"] for r in rows),
                    regressions=sum(bool(r["expected"]) and r["x"]==r["expected"]!=r["y"] for r in rows))
