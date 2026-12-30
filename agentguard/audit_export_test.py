"""审计 CSV 导出、脱敏与完整性检查测试。"""
import csv
import hashlib
import io
import os
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn

with tempfile.TemporaryDirectory(dir=".") as tmp:
    root = Path(tmp)
    os.environ.update(AG_DATA=str(root), AG_ADMIN="test-only", AG_TTL="2", AG_PORT="18080")
    instance = uvicorn.Server(uvicorn.Config(None, host="127.0.0.1", port=18080, log_level="warning"))

    def serve():
        import server
        instance.config.app = server.app
        try:
            instance.run()
        finally:
            server.db.close()

    thread = threading.Thread(target=serve)
    thread.start()
    api = httpx.Client(base_url="http://127.0.0.1:18080", trust_env=False, timeout=12,
                       headers={"Authorization": "Bearer test-only"})
    try:
        for _ in range(100):
            try:
                api.get("/api/state").raise_for_status()
                break
            except httpx.ConnectError:
                time.sleep(.1)
        assert instance.started

        def run(value, tool="write_report"):
            return api.post("/api/run", json=dict(tool=tool, value=value)).raise_for_status().json()

        def review(action):
            payload = threading.Thread(target=run, args=(action,))
            payload.start()
            for _ in range(60):
                pending = api.get("/api/state").json()["pending"]
                if pending:
                    break
                time.sleep(.05)
            assert pending
            api.post(f"/api/decision/{pending[0]['id']}/{action}").raise_for_status()
            payload.join()

        assert run("README.md", "read_file")["ok"]
        assert not run("private.env", "read_file")["ok"]
        assert not run("password=demo")["ok"]
        review("reject")
        review("approve")
        assert not run("timeout")["ok"]

        # 模拟历史脏数据：含敏感值与公式注入前缀，验证导出侧兜底脱敏。
        import sqlite3
        conn = sqlite3.connect(root / "audit.db", isolation_level=None)
        conn.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                     ("dirty00000000000000000001", time.time(), "read_file",
                      '=HYPERLINK("http://evil.test") token=abc123456789', "protected",
                      "blocked", None, None, None, time.time()))
        conn.close()

        res = api.get("/api/audit/export").raise_for_status()
        assert res.headers["content-type"].startswith("text/csv")
        assert "attachment" in res.headers["content-disposition"]
        raw = res.content
        assert raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM 缺失"
        assert hashlib.sha256(raw).hexdigest() == res.headers["x-audit-sha256"], "摘要不一致"
        text = raw.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text, newline="")))
        assert len(rows) == 8, len(rows)  # 表头 + 7 条事件
        assert all(len(r) == len(rows[0]) == 17 for r in rows)
        assert rows[0][0] == "事件编号"
        assert int(res.headers["x-audit-rows"]) == 7
        assert "token=abc123456789" not in text, "脱敏失败"
        assert "[已脱敏]" in text and "'=HYPERLINK" in text, "公式注入未转义"
        assert "password=demo" not in text and "abc123456789" not in text
        assert any(r[16] == "是" for r in rows[1:])

        abnormal = api.get("/api/audit/export", params={"scope": "abnormal"}).raise_for_status()
        abnormal_rows = list(csv.reader(io.StringIO(abnormal.content.decode("utf-8-sig"))))
        assert int(abnormal.headers["x-audit-rows"]) == len(abnormal_rows) - 1 == 5
        assert all(r[14] not in ("成功", "待审批", "执行中") for r in abnormal_rows[1:])

        blocked = api.get("/api/audit/export", params={"status": "blocked"}).raise_for_status()
        assert int(blocked.headers["x-audit-rows"]) == 3
        assert all(r[14] == "已拦截" for r in list(csv.reader(io.StringIO(blocked.content.decode("utf-8-sig"))))[1:])

        searched = api.get("/api/audit/export", params={"query": "README.md"}).raise_for_status()
        assert int(searched.headers["x-audit-rows"]) == 1

        empty = api.get("/api/audit/export", params={"query": "not-exist"}).raise_for_status()
        assert int(empty.headers["x-audit-rows"]) == 0
        assert len(empty.content.decode("utf-8-sig").splitlines()) == 1

        logs = api.get("/api/audit/exports").raise_for_status().json()
        assert len(logs) == 5 and logs[0]["sha256"] == hashlib.sha256(empty.content).hexdigest()
        assert httpx.get("http://127.0.0.1:18080/api/audit/export", trust_env=False).status_code == 403
        assert api.get("/api/audit/export", params={"status": "unknown"}).status_code == 400
        assert api.get("/api/audit/export", params={"scope": "unknown"}).status_code == 400
        def filtered(**params):
            response = api.get("/api/audit/export", params=params).raise_for_status()
            result = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
            assert len(result) == int(response.headers["x-audit-rows"])
            return result

        assert filtered(query=" Read_File readme.MD ", risk="低", status="success")[0]["目标资源"] == "README.md"
        assert not filtered(query="README", risk="严重")
        assert len(filtered(risk="高", scope="abnormal", status="rejected")) == 1
        assert api.get("/api/audit/exports").json()[0]["risk"] == "高"
        assert api.get("/api/audit/export", params={"risk": "unknown"}).status_code == 400
        print("PASS audit CSV export, desensitization, integrity, trace")
    finally:
        api.close()
        instance.should_exit = True
        thread.join()
