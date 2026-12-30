"""审计日志 CSV 导出、脱敏与完整性校验。"""
import csv
import hashlib
import io
import re
import time
from datetime import datetime

from policy import sensitive

# policy.sensitive 负责阻断常见敏感正文；导出侧补充兜底模式，防止历史脏数据外泄。
EXTRA_SENSITIVE = re.compile(
    r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk|ghp|gho|xox[baprs])-[\w-]{8,}"
    r"|(?<!\d)\d{17}[\dXx](?!\d)|\b\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}\b)"
)
FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")
MASK = "[已脱敏]"

RULES = {
    "not_allowed": "工具未授权", "write_block": "禁止写入", "public": "公开文档",
    "protected": "资源未授权", "write_review": "写入审批", "read_review": "读取审批",
    "sensitive": "内容限制", "listing": "列出文件", "conflict": "文件存在性冲突",
    "invalid_text": "正文限制", "replace_review": "全文替换审批",
}
LABELS = {
    "success": "成功", "failed": "失败", "pending": "待审批", "running": "执行中",
    "expired": "超时", "rejected": "已拒绝", "blocked": "已拦截", "interrupted": "已中断",
}
SOURCE = {"workbuddy": "WorkBuddy", "model": "模型", "lab": "手动"}
HEADERS = [
    "事件编号", "开始时间", "结束时间", "工具", "目标资源", "调用来源",
    "风险分", "风险等级", "命中策略", "策略快照_读取审批", "策略快照_禁止写入",
    "审批决策", "审批时间", "下游调用时间", "结果状态", "耗时(ms)", "脱敏标记",
]
REQUIRED = {"事件编号", "开始时间", "工具", "结果状态"}


def init(db):
    """导出留痕表：记录每次导出的筛选条件、行数与校验摘要。"""
    db.execute("""CREATE TABLE IF NOT EXISTS exports(
        stamp REAL, scope TEXT, query TEXT, status TEXT,
        rows INTEGER, sha256 TEXT, desensitized INTEGER, risk TEXT DEFAULT '')""")
    if "risk" not in {row[1] for row in db.execute("PRAGMA table_info(exports)")}:
        db.execute("ALTER TABLE exports ADD COLUMN risk TEXT DEFAULT ''")


def sanitize(value):
    """返回 (安全单元格文本, 是否脱敏)。局部替换敏感片段，保留其余审计信息。"""
    if value is None:
        return "", False
    text = str(value)
    text, n0 = re.subn(r"""(?i)(?:password|token|secret|api[_-]?key|密码|密钥)["']?\s*[:=].*""", MASK, text, flags=re.S)
    text, n1 = sensitive.subn(MASK, text)
    text, n2 = EXTRA_SENSITIVE.subn(MASK, text)
    masked = bool(n0 or n1 or n2)
    # 防止表格软件将导出内容当作公式执行。
    if text.lstrip(" ").startswith(FORMULA_PREFIX):
        text = "'" + text
        masked = True
    return text, masked


def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else ""


def fetch_rows(db, query="", status="", scope="all", risk=""):
    """按审计列表的筛选语义查询事件；导出不截断，覆盖全部匹配记录。"""
    sql = """SELECT e.*, r.source, r.score, r.level, x.at AS invoked,
             s.read_review, s.write_block, s.decided
             FROM events e LEFT JOIN risk r ON r.event=e.id
             LEFT JOIN executions x USING(id)
             LEFT JOIN snapshots s ON e.id=s.event"""
    clauses, args = [], []
    if status:
        clauses.append("e.status=?")
        args.append(status)
    if scope == "abnormal":
        clauses.append("e.status NOT IN ('pending','running','success')")
    if risk:
        clauses.append("r.level=?")
        args.append(risk)
    if query.strip():
        # 与页面相同，跨字段按空格拼接并做 Unicode 小写匹配。
        db.create_function("audit_lower", 1, str.lower)
        clauses.append("instr(audit_lower(coalesce(e.id,'') || ' ' || coalesce(e.tool,'') || ' ' || coalesce(e.target,'')),?)")
        args.append(query.strip().lower())
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY e.started DESC"
    return [dict(r) for r in db.execute(sql, args)]


def build_csv(rows):
    """生成带 BOM 的 CSV 字节，并执行完整性自检；返回 (csv_bytes, meta)。"""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(HEADERS)
    masked_count = 0
    for row in rows:
        duration = round((row["finished"] - row["started"]) * 1000) if row["finished"] else ""
        cells = [
            row["id"], fmt_time(row["started"]), fmt_time(row["finished"]),
            row["tool"], row["target"], SOURCE.get(row["source"], row["source"] or "—"),
            "" if row["score"] is None else row["score"], row["level"] or "未评分",
            RULES.get(row["rule"], row["rule"]),
            "" if row["read_review"] is None else int(row["read_review"]),
            "" if row["write_block"] is None else int(row["write_block"]),
            {"approve": "批准", "reject": "拒绝"}.get(row["decision"], "无"),
            fmt_time(row["decided"]), fmt_time(row["invoked"]),
            LABELS.get(row["status"], row["status"]), duration, "",
        ]
        safe, flags = zip(*(sanitize(c) for c in cells))
        masked_count += sum(flags)
        writer.writerow([*safe[:-1], "是" if any(flags) else "否"])

    text = "\ufeff" + buf.getvalue()  # UTF-8 BOM，兼容 Excel 中文
    data = text.encode("utf-8")
    check = csv.reader(io.StringIO(buf.getvalue(), newline=""))
    parsed = list(check)
    ok = (
        len(parsed) == len(rows) + 1
        and parsed[0] == HEADERS
        and all(len(line) == len(HEADERS) for line in parsed)
        and all(line[0] and line[1] and line[3] and line[14] for line in parsed[1:])
    )
    if not ok:
        raise RuntimeError("CSV 完整性校验失败：行数、列数或必填字段不一致")
    digest = hashlib.sha256(data).hexdigest()
    return data, {"rows": len(rows), "sha256": digest, "desensitized": masked_count}


def export_csv(db, query="", status="", scope="all", risk=""):
    """查询、脱敏、生成并留痕；返回 (csv_bytes, meta)。"""
    rows = fetch_rows(db, query, status, scope, risk)
    data, meta = build_csv(rows)
    db.execute("INSERT INTO exports(stamp,scope,query,status,rows,sha256,desensitized,risk) VALUES(?,?,?,?,?,?,?,?)",
               (time.time(), scope, sanitize(query)[0], status, meta["rows"], meta["sha256"], int(meta["desensitized"] > 0), risk))
    return data, meta
