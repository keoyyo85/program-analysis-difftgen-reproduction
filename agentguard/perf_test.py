"""性能测试：网关/直连调用延迟、管理接口、并发吞吐与 CSV 导出耗时。

运行：.venv\\Scripts\\python.exe perf_test.py
结果默认写入 data/performance/性能测试结果.md（不提交仓库）。
"""
import asyncio
import json
import math
import os
import secrets
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import uvicorn

OUT_DIR = Path(os.getenv("AG_OUTPUT","data/performance"))
OUT_DIR.mkdir(parents=True,exist_ok=True)
N_CALLS = 30
N_STATE = 50
N_CONCURRENT, WORKERS = 40, 8


def p95(values):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)]


def summary(values):
    return {"n": len(values), "min": round(min(values), 2), "median": round(statistics.median(values), 2),
            "mean": round(statistics.mean(values), 2), "p95": round(p95(values), 2), "max": round(max(values), 2)}


with tempfile.TemporaryDirectory(dir=".") as tmp:
    root = Path(tmp)
    os.environ.update(AG_DATA=str(root), AG_ADMIN="test-only", AG_TTL="60", AG_PORT="18080")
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
    api = httpx.Client(base_url="http://127.0.0.1:18080", trust_env=False, timeout=30,
                       headers={"Authorization": "Bearer test-only"})
    report = {"env": {"python": os.sys.version.split()[0], "node": os.popen("node --version").read().strip(),
                      "calls": N_CALLS, "concurrency": f"{WORKERS} workers x {N_CONCURRENT} requests"}}
    lines = ["# AgentGuard 性能测试结果", "",
             f"- 环境：Python {report['env']['python']}，Node {report['env']['node']}，Windows 11 本机回环",
             "- 测量方式：`perf_test.py` 隔离实例（127.0.0.1:18080），固定连接，不计首次建链",
             ""]
    try:
        for _ in range(100):
            try:
                api.get("/api/state").raise_for_status()
                break
            except httpx.ConnectError:
                time.sleep(.1)

        # 预热一次，避免首次 MCP 会话与缓存影响非审批调用统计。
        api.post("/api/run", json={"tool": "read_file", "value": "README.md"}).raise_for_status()

        # 1. 经网关的非审批调用（/api/run → /gateway/mcp → /lab/mcp）
        gateway = []
        for _ in range(N_CALLS):
            start = time.perf_counter()
            res = api.post("/api/run", json={"tool": "read_file", "value": "README.md"}).raise_for_status().json()
            assert res["ok"]
            gateway.append((time.perf_counter() - start) * 1000)
        report["gateway_ms"] = summary(gateway)

        # 2. 直连工具服务 /lab/mcp 的同一非审批调用
        import server
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async def direct_calls(token, count):
            def client_factory(**kw):
                return httpx.AsyncClient(trust_env=False, **kw)
            latencies = []
            async with streamablehttp_client("http://127.0.0.1:18080/lab/mcp",
                                             headers={"Authorization": "Bearer " + token},
                                             httpx_client_factory=client_factory) as (rx, tx, _):
                async with ClientSession(rx, tx) as client:
                    await client.initialize()
                    for _ in range(count):
                        start = time.perf_counter()
                        result = await client.call_tool("execute", {
                            "event": secrets.token_hex(12), "action": "read_file", "content": ""})
                        assert not result.isError
                        latencies.append((time.perf_counter() - start) * 1000)
            return latencies

        direct = asyncio.run(direct_calls(server.WORKER, N_CALLS))
        report["direct_ms"] = summary(direct)

        # 3. 管理接口 /api/state
        state_lat = []
        for _ in range(N_STATE):
            start = time.perf_counter()
            api.get("/api/state").raise_for_status()
            state_lat.append((time.perf_counter() - start) * 1000)
        report["state_ms"] = summary(state_lat)

        # 4. 并发吞吐（8 并发 × 40 次非审批读取）
        def one_call(_):
            start = time.perf_counter()
            res = api.post("/api/run", json={"tool": "read_file", "value": "README.md"}).raise_for_status().json()
            assert res["ok"]
            return (time.perf_counter() - start) * 1000

        wall = time.perf_counter()
        with ThreadPoolExecutor(WORKERS) as pool:
            concurrent = list(pool.map(one_call, range(N_CONCURRENT)))
        elapsed = time.perf_counter() - wall
        report["concurrent"] = {**summary(concurrent), "total_s": round(elapsed, 2),
                                "qps": round(N_CONCURRENT / elapsed, 1), "success_rate": "100%"}

        # 5. CSV 导出耗时（1k / 10k 条合成审计记录）
        import csv
        import hashlib
        import io
        import sqlite3

        conn = sqlite3.connect(root / "audit.db", isolation_level=None)
        exports = {}
        base = time.time() - 11000
        for size in (1000, 10000):
            conn.execute("BEGIN")
            conn.execute("DELETE FROM events WHERE id LIKE 'perf%'")
            conn.execute("DELETE FROM risk WHERE event LIKE 'perf%'")
            conn.execute("DELETE FROM executions WHERE id LIKE 'perf%'")
            conn.execute("DELETE FROM snapshots WHERE event LIKE 'perf%'")
            conn.executemany("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                             [(f"perf{i:020d}", base + i, "write_report", "report.txt",
                               ["write_review", "blocked", "public"][i % 3],
                               ["success", "blocked", "rejected"][i % 3], "d" * 64, None, None, base + i + 0.1)
                              for i in range(size)])
            conn.executemany("INSERT INTO risk VALUES(?,?,?,?)",
                             [(f"perf{i:020d}", "lab", [65, 100, 10][i % 3], ["高", "严重", "低"][i % 3]) for i in range(size)])
            conn.executemany("INSERT INTO snapshots VALUES(?,?,?,?)",
                             [(f"perf{i:020d}", 0, 0, None) for i in range(size)])
            conn.commit()
            samples = []
            for _ in range(3):
                start = time.perf_counter()
                res = api.get("/api/audit/export",params={"query":"perf"}).raise_for_status()
                samples.append((time.perf_counter() - start) * 1000)
                rows = int(res.headers["x-audit-rows"])
                assert hashlib.sha256(res.content).hexdigest() == res.headers["x-audit-sha256"]
                assert len(list(csv.reader(io.StringIO(res.content.decode("utf-8-sig"))))) == rows + 1
            exports[size] = {"rows": rows, "median_ms": round(statistics.median(samples), 1),
                             "sha256": res.headers["x-audit-sha256"][:16],
                             "size_kb": round(len(res.content) / 1024, 1)}
        conn.close()
        report["export"] = exports

        # 输出报告
        g, d, s, c = report["gateway_ms"], report["direct_ms"], report["state_ms"], report["concurrent"]
        lines += ["## 1. 非审批读取调用延迟（30 次）", "",
                  "| 路径 | 最小(ms) | 中位数(ms) | 均值(ms) | P95(ms) | 最大(ms) |", "|---|---:|---:|---:|---:|---:|",
                  f"| 经网关 /api/run | {g['min']} | {g['median']} | {g['mean']} | {g['p95']} | {g['max']} |",
                  f"| 直连工具服务 /lab/mcp | {d['min']} | {d['median']} | {d['mean']} | {d['p95']} | {d['max']} |", "",
                  "## 2. 管理接口 /api/state 延迟（50 次）", "",
                  f"- 中位数 {s['median']} ms，P95 {s['p95']} ms，最大 {s['max']} ms", "",
                  "## 3. 并发吞吐（8 并发 × 40 次非审批读取）", "",
                  f"- 成功 {N_CONCURRENT}/{N_CONCURRENT}，总耗时 {c['total_s']} s，吞吐 {c['qps']} 次/秒，"
                  f"单请求中位数 {c['median']} ms，P95 {c['p95']} ms", "",
                  "## 4. 审计 CSV 导出耗时（3 次中位数）", "",
                  "| 记录数 | 导出耗时(ms) | 文件大小(KB) | 完整性校验 |", "|---:|---:|---:|---|"]
        for size, item in exports.items():
            lines.append(f"| {item['rows']} | {item['median_ms']} | {item['size_kb']} | PASS（行数/SHA-256 一致） |")
        lines += ["", "> 说明：本机回环单进程测量，含 MCP 双跳与 SQLite 读写；结果用于版本对比与趋势分析，不代表生产环境绝对性能。"]
        report["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        (OUT_DIR / "性能测试结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (OUT_DIR / "perf_results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PASS performance:", json.dumps(report, ensure_ascii=False))
    finally:
        api.close()
        instance.should_exit = True
        thread.join()
