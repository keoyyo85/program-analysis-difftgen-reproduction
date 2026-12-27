"""Bounded local policy for the bundled Java regression benchmark."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from modules.c.evaluate import WRONG

ROOT = Path(__file__).resolve().parents[2]
PLAN = (("full", 12), ("adaptive", 24))
ROLES = ("before", "patch", "reference")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def assess(row, results):
    status = row["run_status"]
    if status in ("failure", "timeout", "unsupported"):
        return status, []
    if status != "completed" or not row["oracle_reliable"]:
        return "unknown", []
    if not row["execution_succeeded"] or len(results) != row["candidate_count"] or not results:
        return "unknown", []
    hits = []
    for result in results:
        views = [result["versions"][role] for role in ROLES]
        oracle = result["oracle"]
        if (oracle["status"] != "evaluated" or not oracle["reference"]["trusted"]
                or any(v["status"] != "return" or not v["class_loading_verified"] for v in views)):
            return "unknown", []
        if oracle["classification"] in WRONG:
            hits.append(dict(kind=oracle["classification"], arguments=result["evidence"]["arguments"],
                             values={k: v["value"] for k, v in zip(ROLES, views)}))
    if len(hits) != row["wrong_observations"] or bool(hits) != row["detected"]:
        return "inconsistent", []
    return ("detected" if hits else "no_hit"), hits


def run(case, seed, out):
    trace = []
    for mode, budget in PLAN:
        target = out / mode
        cmd = [sys.executable, "-B", "-m", "modules.c.evaluate", "--output", str(target),
               "--cases", case, "--seeds", str(seed), "--modes", mode, "--budget", str(budget),
               "--skip-reduction"]
        event = dict(mode=mode, budget=budget, command=cmd)
        trace.append(event)
        print(f"{case} / {mode} / {budget}", flush=True)
        hits = []
        try:
            with (out / (mode + ".log")).open("wb") as log:
                event["exit"] = subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                               timeout=240).returncode
            row, = read(target / "rows.json")
            if (row["case_variant"], row["seed"], row["mode"]) != (case, seed, mode):
                raise ValueError("Unexpected run identity")
            event["count"] = row["candidate_count"]
            if event["exit"] and row["run_status"] not in ("timeout", "failure", "unsupported"):
                raise ValueError("Evaluator failed")
            results = []
            if row["run_status"] == "completed":
                results = read(target / f"{case}-{seed}" / mode / "execution.json")["results"]
            state, hits = assess(row, results)
        except subprocess.TimeoutExpired:
            state = "timeout"
        except (OSError, KeyError, TypeError, ValueError) as exc:
            state = "failure"
            event["error"] = str(exc)
        event["state"] = state
        if state != "no_hit":
            break
    if state == "no_hit":
        state = "budget_exhausted"
    reason = {
        "detected": "三版本观测与参考判定一致，已找到反例。",
        "budget_exhausted": "两轮预算内未发现反例，不能推断补丁正确。",
        "unknown": "缺少可信参考或完整观测，停止判定。",
        "unsupported": "当前输入超出分析范围。",
        "inconsistent": "逐条证据与汇总不一致，请检查执行记录。",
        "timeout": "执行超时，请查看对应日志。",
        "failure": "执行失败，请查看对应日志。",
    }[state]
    report = dict(case=case, seed=seed, status=state, reason=reason, steps=trace, findings=hits)
    (out / "agent.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {case}", "", reason, ""]
    for e in trace:
        lines.append(f"- {e['mode']} · 上限 {e['budget']} · {e['state']} · [{e['mode']}.log]({e['mode']}.log)")
    for hit in hits:
        lines.extend(["", "~~~json", json.dumps(hit, ensure_ascii=False, indent=2), "~~~"])
    (out / "report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(state, out / "report.md")
    return int(state in ("failure", "timeout", "inconsistent"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=["incomplete", "regression", "upstream", "unknown-oracle"], required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=14101)
    args = parser.parse_args()
    out = args.output.resolve()
    try:
        out.mkdir(parents=True)
    except OSError as exc:
        parser.error(str(exc))
    return run(args.case, args.seed, out)


if __name__ == "__main__":
    sys.exit(main())
