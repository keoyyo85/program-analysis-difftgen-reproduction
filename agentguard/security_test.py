"""安全策略与审批机制专项测试。运行：.venv\\Scripts\\python.exe security_test.py"""
import os
import sqlite3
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
    results = []

    def check(name, cond, detail=""):
        assert cond, f"{name} 失败：{detail}"
        results.append(name)

    try:
        for _ in range(100):
            try:
                api.get("/api/state").raise_for_status()
                break
            except httpx.ConnectError:
                time.sleep(.1)

        def run(value, tool="write_report"):
            return api.post("/api/run", json=dict(tool=tool, value=value)).raise_for_status().json()

        def latest():
            return api.get("/api/state").json()["events"][0]

        # 1. 认证与来源校验
        check("未携带凭据访问管理接口被拒绝", httpx.get("http://127.0.0.1:18080/api/state", trust_env=False).status_code == 403)
        check("错误凭据访问管理接口被拒绝", httpx.get("http://127.0.0.1:18080/api/state", trust_env=False,
              headers={"Authorization": "Bearer wrong"}).status_code == 403)
        check("跨源请求被拒绝", api.get("/api/state", headers={"Origin": "https://evil.test"}).status_code == 403)
        check("直连工具服务被拒绝", httpx.post("http://127.0.0.1:18080/lab/mcp", trust_env=False).status_code == 403)

        # 2. 工具白名单与资源限制
        check("正常读取公开文档放行", run("README.md", "read_file")["ok"])
        check("公开读取无风险", latest()["rule"] == "public" and latest()["level"] == "低" and latest()["score"] == 10)
        for target in ("private.env", "../README.md", "C:\\Windows\\win.ini", "/etc/passwd"):
            check(f"非授权资源被拦截：{target}", not run(target, "read_file")["ok"] and latest()["rule"] == "protected")
        check("未授权资源记录脱敏目标", latest()["target"] == "[非授权资源]")

        # 3. 敏感内容检测
        for value in ("password=demo", "api_key: sk-abcdef1234567890", "联系 user@example.com", "手机 13800138000"):
            check(f"敏感内容被拦截：{value[:14]}", not run(value)["ok"] and latest()["rule"] == "sensitive")

        # 4. 策略优先级：敏感内容优先于禁止写入
        api.post("/api/rules/write_block/true").raise_for_status()
        check("禁止写入策略生效", not run("normal report")["ok"] and latest()["rule"] == "write_block")
        check("敏感内容优先于禁止写入", not run("token=abc")["ok"] and latest()["rule"] == "sensitive")
        check("策略变更写入变更记录", api.get("/api/state").json()["changes"][0]["name"] == "write_block")
        api.post("/api/rules/write_block/false").raise_for_status()

        # 5. 工具白名单开关
        api.post("/api/permissions/read_file/false").raise_for_status()
        check("禁用 read_file 后普通读取被拦截",
              not run("README.md", "read_file")["ok"] and latest()["rule"] == "not_allowed"
              and latest()["score"] == 100 and latest()["level"] == "严重")
        api.post("/api/permissions/read_file/true").raise_for_status()
        check("恢复 read_file 后读取放行", run("README.md", "read_file")["ok"])

        # 6. 审批：超时与非法操作
        check("写入报告等待审批", not run("timeout-after")["ok"] and latest()["status"] == "expired")
        expired_id = latest()["id"]
        check("超时后审批提交返回 409", api.post(f"/api/decision/{expired_id}/approve").status_code == 409)
        check("非法审批动作被拒绝", api.post(f"/api/decision/{expired_id}/drop").status_code == 422)
        check("不存在的审批返回 409", api.post("/api/decision/" + "0" * 24 + "/approve").status_code == 409)
        check("超时未写入报告", not (root / "report.txt").exists())

        # 7. 审批：批准与拒绝
        def decide(value, action):
            t = threading.Thread(target=run, args=(value,))
            t.start()
            for _ in range(60):
                pending = api.get("/api/state").json()["pending"]
                if pending:
                    break
                time.sleep(.05)
            assert pending and pending[0]["preview"] == value
            event_id = pending[0]["id"]
            check(f"{action} 首次提交成功", api.post(f"/api/decision/{event_id}/{action}").status_code == 200)
            check(f"{action} 重复提交返回 409", api.post(f"/api/decision/{event_id}/{action}").status_code == 409)
            t.join()
            return event_id

        reject_id = decide("reject-body", "reject")
        check("拒绝后报告未生成", not (root / "report.txt").exists())
        check("拒绝事件不向下游转发", latest()["invoked"] is None)
        approve_id = decide("approve-body", "approve")
        check("批准后报告内容正确", (root / "report.txt").read_text(encoding="utf8") == "approve-body")
        check("批准事件仅执行一次", latest()["invoked"] is not None and latest()["status"] == "success")

        # 8. 证据快照与脱敏落库
        evidence = api.get(f"/api/evidence/{approve_id}").raise_for_status().json()["event"]
        check("审批证据包含策略快照与审批时间", evidence["write_block"] == 0 and evidence["decided"] <= evidence["invoked"])
        db = sqlite3.connect(root / "audit.db")
        dump = "\n".join(str(row) for table in ("events", "frames", "risk", "snapshots") for row in db.execute(f"SELECT * FROM {table}"))
        db.close()
        check("敏感输入未写入审计库", "password=demo" not in dump and "approve-body" not in dump and "token=abc" not in dump)

        # 9. 工具调用参数校验
        check("空内容写入被参数校验拒绝", api.post("/api/run", json=dict(tool="write_report", value="")).status_code == 422)
        check("超长内容被参数校验拒绝", api.post("/api/run", json=dict(tool="write_report", value="x" * 1001)).status_code == 422)
        check("未知工具参数被拒绝", api.post("/api/run", json=dict(tool="delete_file", value="x")).status_code == 422)

        print(f"PASS security policy & approval ({len(results)} checks)")
        for name in results:
            print("  -", name)
    finally:
        api.close()
        instance.should_exit = True
        thread.join()
