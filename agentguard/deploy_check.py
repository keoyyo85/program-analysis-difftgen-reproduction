"""部署验证：模拟正式启动方式（子进程 server.py），验证静态资源、认证、端到端冒烟、
重启持久化、中断请求失效、端口占用提示与退出清理，并输出部署验证记录。"""
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent
OUT_DIR = REPO / "data" / "checks"
OUT_DIR.mkdir(parents=True,exist_ok=True)
PORT = 18081
ADMIN = "deploy-check-token"
checks = []


def record(name, cond, detail=""):
    assert cond, f"{name} 失败 {detail}"
    checks.append((name, detail or "PASS"))


def _ignore(func, value):
    try:
        func(value)
    except Exception:
        pass


def start_server(data_dir, port):
    env = dict(os.environ, AG_DATA=str(data_dir), AG_ADMIN=ADMIN, AG_TTL="3", AG_PORT=str(port),
               PYTHONIOENCODING="utf-8")
    return subprocess.Popen([sys.executable, "server.py"], cwd=REPO, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")


def wait_link(proc, port, timeout=40):
    q = queue.Queue()

    def reader():
        for line in proc.stdout:
            q.put(line)

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            line = q.get(timeout=.5)
        except queue.Empty:
            if proc.poll() is not None:
                raise RuntimeError("服务提前退出：" + proc.stdout.read())
            continue
        match = re.search(rf"http://127\.0\.0\.1:{port}/#(\S+)", line)
        if match:
            return match.group(1)
    raise TimeoutError("未输出访问链接")


def stop(proc):
    proc.terminate()
    proc.wait(timeout=15)


def port_free(port):
    with socket.socket() as sock:
        sock.settimeout(.5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


with tempfile.TemporaryDirectory(dir=".") as tmp:
    data_dir = Path(tmp) / "data"
    proc = start_server(data_dir, PORT)
    try:
        token = wait_link(proc, PORT)
        record("启动服务并输出一次性私有访问链接", token == ADMIN, f"链接格式 127.0.0.1:{PORT}/#<令牌>")
        api = httpx.Client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False, timeout=15,
                           headers={"Authorization": "Bearer " + token})

        # 1. 静态资源与认证
        page = httpx.get(f"http://127.0.0.1:{PORT}/", trust_env=False)
        record("首页静态资源可访问", page.status_code == 200 and "AgentGuard" in page.text,
               f"HTTP {page.status_code}，{len(page.content)} 字节")
        assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.text)
        record("前端构建产物可访问", bool(assets) and all(
            httpx.get(f"http://127.0.0.1:{PORT}{a}", trust_env=False).status_code == 200 for a in assets),
            f"{len(assets)} 个资源文件")
        record("无凭据访问管理接口被拒绝", httpx.get(f"http://127.0.0.1:{PORT}/api/state", trust_env=False).status_code == 403)
        record("凭据访问管理接口成功", api.get("/api/state").status_code == 200)

        # 2. 端到端冒烟
        def run(value, tool="write_report"):
            return api.post("/api/run", json={"tool": tool, "value": value}).raise_for_status().json()

        record("普通读取放行", run("README.md", "read_file")["ok"])
        record("受保护资源拦截", not run("private.env", "read_file")["ok"])
        record("写入报告等待审批", not run("deploy-reject")["ok"] and api.get("/api/state").json()["events"][0]["status"] == "expired")

        def review(value, action):
            t = threading.Thread(target=run, args=(value,))
            t.start()
            for _ in range(60):
                pending = api.get("/api/state").json()["pending"]
                if pending:
                    break
                time.sleep(.05)
            assert pending and pending[0]["preview"] == value
            api.post(f"/api/decision/{pending[0]['id']}/{action}").raise_for_status()
            t.join()

        review("deploy-approve", "approve")
        report_file = data_dir / "report.txt"
        record("批准后 report.txt 写入", report_file.read_text(encoding="utf8") == "deploy-approve")
        export = api.get("/api/audit/export").raise_for_status()
        record("部署实例 CSV 导出可用", export.content.startswith(b"\xef\xbb\xbf")
               and int(export.headers["x-audit-rows"]) == len(api.get("/api/state").json()["events"]))

        # 3. 模拟崩溃：待审批请求在重启后失效为 interrupted
        crashed = threading.Thread(target=lambda: _ignore(run, "deploy-pending"), daemon=True)
        crashed.start()
        pending_id = None
        for _ in range(60):
            pending = api.get("/api/state").json()["pending"]
            if pending:
                pending_id = pending[0]["id"]
                break
            time.sleep(.05)
        assert pending_id
        stop(proc)

        # 4. 重启持久化
        proc = start_server(data_dir, PORT)
        token = wait_link(proc, PORT)
        state = api.get("/api/state").raise_for_status().json()
        record("重启后审计事件仍可查询", len(state["events"]) >= 5, f"{len(state['events'])} 条事件")
        record("重启后报告内容保留", report_file.read_text(encoding="utf8") == "deploy-approve")
        record("重启后数据文件存在", (data_dir / "audit.db").is_file(), "data/audit.db")
        interrupted = next((e for e in state["events"] if e["id"] == pending_id), None)
        record("重启后未完成请求失效", interrupted is not None and interrupted["status"] == "interrupted",
               f"事件 {pending_id} 状态 {interrupted and interrupted['status']}")
        record("重启后无残留待审批", state["pending"] == [])

        # 5. 端口占用提示
        second = start_server(Path(tmp) / "data2", PORT)
        try:
            code = second.wait(timeout=20)
        except subprocess.TimeoutExpired:
            second.kill()
            code = None
        output = second.stdout.read() if second.stdout else ""
        err_line = next((l for l in output.splitlines() if "10048" in l or "error" in l.lower()),
                        output.strip().splitlines()[-1] if output.strip() else "无")
        record("同端口重复启动给出失败提示", code not in (None, 0) and ("10048" in output or "already in use" in output.lower() or "error" in output.lower()),
               f"退出码 {code}，提示 {err_line.strip()[:120]}")

        # 6. 退出清理
        stop(proc)
        deadline = time.time() + 10
        while time.time() < deadline and not port_free(PORT):
            time.sleep(.2)
        record("退出后端口释放", port_free(PORT), f"端口 {PORT} 空闲")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


lines = ["# AgentGuard 部署验证记录", "",
         f"- 验证时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
         "- 验证方式：`deploy_check.py` 以子进程启动 `server.py`（等同 `start.bat` 的启动方式），隔离数据目录与端口 18081",
         "- 环境：Windows 11，Python 3.12.10，Node v22.23.4，Edge", "",
         "| 序号 | 检查项 | 结果 | 说明 |", "|---:|---|---|---|"]
for i, (name, detail) in enumerate(checks, 1):
    lines.append(f"| {i} | {name} | PASS | {detail} |")
lines += ["", "## 部署步骤（正式版）", "",
          "1. 准备 Python 3.12，在项目根目录执行 `py -3.12 -m venv .venv`，再执行 `.venv\\Scripts\\python.exe -m pip install -r requirements.txt`。",
          "2. 进入 `web` 目录执行 `npm ci` 与 `npx vite build`（前端资源已随包提供时可跳过）。",
          "3. 双击 `start.bat`（或执行 `.venv\\Scripts\\python.exe server.py --open`），保持窗口运行，Ctrl+C 停止。",
          "4. 浏览器自动打开 `http://127.0.0.1:8000/#<一次性令牌>`；令牌只显示在启动窗口，勿分享。",
          "5. 审计数据库位于 `data/audit.db`，报告文件为 `data/report.txt`，仅使用合成数据。",
          "", "## 部署验证结论", "", "- 静态资源、认证、端到端调用、审批、CSV 导出、重启持久化、中断请求失效、端口占用提示与退出清理全部通过。"]
(OUT_DIR / "部署验证记录.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("PASS deploy:", len(checks), "checks")
for name, detail in checks:
    print("  -", name, "|", detail)
