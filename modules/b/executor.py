"""Isolated three-version build & execution.

One candidate -> one directory; one version -> one fresh javac output tree and
one fresh JVM process. Nothing is shared between versions except read-only
dependency jars. Every command, hash, exit code, stream and duration is saved.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from .config import sha256_file
from .runner import build_runner_source
from .values import arguments_from_a, java_types_from_a, parse_canonical, validate_input_preconditions

ROLES = ("before", "patch", "reference")


def _cmd_text(cmd) -> str:
    return subprocess.list2cmdline([str(x) for x in cmd])


def _cp(*parts) -> str:
    return os.pathsep.join(str(p) for p in parts if p)


def _run(cmd, cwd: Path, timeout_s: float) -> dict:
    started = time.monotonic()
    p = subprocess.Popen([str(x) for x in cmd], cwd=str(cwd),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    timed_out = False
    try:
        out, err = p.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        timed_out = True
    elapsed_ms = round((time.monotonic() - started) * 1000, 2)
    return {
        "command": [str(x) for x in cmd],
        "command_text": _cmd_text(cmd),
        "exit_code": p.returncode,
        "stdout": out.decode("utf-8", "replace"),
        "stderr": err.decode("utf-8", "replace"),
        "duration_ms": elapsed_ms,
        "timed_out": timed_out,
        "timeout_s": timeout_s,
    }


def _decode_b64(d: dict, key: str) -> str:
    if key not in d:
        raise ValueError(f"runner output missing {key}")
    return base64.b64decode(d[key]).decode("utf-8", "replace")


def _parse_lines(stdout: str):
    fields, program = {}, []
    for line in stdout.splitlines():
        if line.startswith("B_") and "=" in line:
            k, v = line.split("=", 1)
            fields[k] = v
        else:
            program.append(line)
    return fields, "\n".join(program)


def _class_source_path(url: str) -> Path | None:
    if not url or url == "NULL":
        return None
    parsed = urlparse(url)
    if parsed.scheme != "file":
        return None
    p = unquote(parsed.path)
    if os.name == "nt" and p.startswith("/") and len(p) > 2 and p[2] == ":":
        p = p[1:]
    return Path(p)


def _write_logs(vdir: Path, blocks: dict) -> dict:
    logs = vdir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, proc in blocks.items():
        if proc is None:
            continue
        for stream in ("stdout", "stderr"):
            fn = f"{name}.{stream}.log"
            (logs / fn).write_text(proc[stream], encoding="utf-8")
            paths[f"{name}_{stream}"] = str(logs / fn)
    (logs / "commands.json").write_text(
        json.dumps({k: {kk: vv for kk, vv in v.items() if kk not in ("stdout", "stderr")}
                    for k, v in blocks.items() if v is not None}, indent=2, ensure_ascii=False),
        encoding="utf-8")
    paths["commands"] = str(logs / "commands.json")
    return paths


def run_one_version(cfg: dict, candidate: dict, role: str,
                    cand_dir: Path, runner_source: str) -> dict:
    """Build and run ONE version in its own directory tree."""
    vdir = cand_dir / role
    if vdir.exists():
        raise RuntimeError(f"version dir already exists (no reuse allowed): {vdir}")
    (vdir / "src").mkdir(parents=True)
    (vdir / "classes").mkdir()
    (vdir / "runner").mkdir()

    version = cfg["versions"][role]
    src = version["source_abs"]
    source_bytes = src.read_bytes()
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    local_src = vdir / "src" / src.name
    local_src.write_bytes(source_bytes)  # byte-exact copy; never modify A sources

    deps = [d["path"] for d in cfg["_deps"]]
    javac, java = cfg["java"]["javac"], cfg["java"]["java"]
    compile_rec = _run(
        [javac, "-encoding", "UTF-8", "-cp", _cp(*deps) or ".",
         "-d", vdir / "classes", local_src],
        cwd=vdir, timeout_s=float(cfg["timeouts"]["compile_s"]))
    runner_rec = None
    run_rec = None

    result = {
        "role": role,
        "status": "infrastructure_error",
        "source_path": str(src),
        "source_sha256": source_sha,
        "dependency_jars": [{"path": str(p), "sha256": sha256_file(p)} for p in deps],
        "work_dir": str(vdir),
        "compile": compile_rec,
        "runner_compile": None,
        "run": None,
        "loaded_class_source": None,
        "loaded_class_sha256": None,
        "class_loading_verified": False,
        "class_loading_violation": None,
        "class_sha256_from_disk": None,
        "value": None,
        "value_type": None,
        "exception": None,
        "reason": None,
        "program_stdout": None,
        "log_paths": {},
    }

    if compile_rec["timed_out"] or compile_rec["exit_code"] != 0:
        result["status"] = "compile_error"
        result["reason"] = "javac_timeout" if compile_rec["timed_out"] else "javac_nonzero_exit"
        result["log_paths"] = _write_logs(vdir, {"compile": compile_rec})
        return result

    runner_java = vdir / "runner_src" / "BRunner.java"
    runner_java.parent.mkdir(exist_ok=True)
    runner_java.write_text(runner_source, encoding="utf-8")
    result["runner_source_path"] = str(runner_java)

    runner_rec = _run(
        [javac, "-encoding", "UTF-8",
         "-cp", _cp(vdir / "classes", *deps),
         "-d", vdir / "runner", runner_java],
        cwd=vdir, timeout_s=float(cfg["timeouts"]["compile_s"]))
    result["runner_compile"] = runner_rec
    if runner_rec["timed_out"] or runner_rec["exit_code"] != 0:
        result["reason"] = "runner_compile_failed"
        result["log_paths"] = _write_logs(vdir, {"compile": compile_rec, "runner-compile": runner_rec})
        return result

    # classes BEFORE runner BEFORE dependency jars: this ordering is what makes
    # each JVM load its own version's .class instead of the jar's stale copy.
    run_rec = _run(
        [java, "-Dfile.encoding=UTF-8",
         "-cp", _cp(vdir / "classes", vdir / "runner", *deps), "BRunner"],
        cwd=vdir, timeout_s=float(cfg["timeouts"]["run_s"]))
    result["run"] = run_rec

    blocks = {"compile": compile_rec, "runner-compile": runner_rec, "run": run_rec}
    if run_rec["timed_out"]:
        result["status"] = "timeout"
        result["reason"] = "jvm_run_timeout"
        result["log_paths"] = _write_logs(vdir, blocks)
        return result

    fields, program_stdout = _parse_lines(run_rec["stdout"])
    result["program_stdout"] = program_stdout
    result["loaded_class_source"] = fields.get("B_CLASS_SOURCE")
    result["loaded_class_sha256"] = fields.get("B_CLASS_SHA256")
    result["value_type"] = fields.get("B_RETURN_TYPE")

    # Evidence: where did the JVM actually load the target class from?
    loaded = _class_source_path(fields.get("B_CLASS_SOURCE", ""))
    classes = (vdir / "classes").resolve()
    if loaded is None:
        result["class_loading_violation"] = "runner did not report a file: class URL"
    else:
        loaded = loaded.resolve()
        try:
            loaded.relative_to(classes)
        except ValueError:
            result["class_loading_violation"] = (
                f"loaded class is outside this version's classes dir: {loaded}")
        if not loaded.is_file():
            result["class_loading_violation"] = f"loaded class file missing: {loaded}"
        else:
            disk_sha = sha256_file(loaded)
            result["class_sha256_from_disk"] = disk_sha
            if disk_sha != fields.get("B_CLASS_SHA256"):
                result["class_loading_violation"] = "loaded class bytes differ from disk hash"
    result["class_loading_verified"] = result["class_loading_violation"] is None

    status = fields.get("B_STATUS")
    if fields.get("B_PROTOCOL") != "b.runner.v1" or status is None:
        result["reason"] = "runner_protocol_missing_or_unparsable"
        result["log_paths"] = _write_logs(vdir, blocks)
        return result

    if status == "return":
        raw = _decode_b64(fields, "B_VALUE_B64")
        result["value"] = parse_canonical(raw)
        result["value_canonical"] = raw
        result["status"] = "return"
    elif status == "exception":
        result["status"] = "exception"
        result["exception"] = {
            "type": fields.get("B_EXCEPTION_TYPE"),
            "message": _decode_b64(fields, "B_EXCEPTION_MESSAGE_B64"),
        }
    elif status == "infrastructure_error":
        result["status"] = "infrastructure_error"
        result["reason"] = _decode_b64(fields, "B_REASON_B64")
    elif status == "unsupported_non_static":
        result["status"] = "infrastructure_error"
        result["reason"] = "target method is not static (B v1 scope)"
    else:
        result["status"] = "infrastructure_error"
        result["reason"] = f"unknown runner status {status!r}"

    # A class-loading violation invalidates the observation, whatever it was.
    if not result["class_loading_verified"]:
        result["status"] = "infrastructure_error"
        result["reason"] = f"class_loading_violation: {result['class_loading_violation']}"
        result["value"] = None
        result["exception"] = None
    elif run_rec["exit_code"] != 0 and result["status"] == "return":
        result["status"] = "infrastructure_error"
        result["reason"] = "jvm nonzero exit with a return observation"

    result["log_paths"] = _write_logs(vdir, blocks)
    return result


def execute_candidate(cfg: dict, candidate: dict, cand_dir: Path) -> dict:
    """Run every configured version for one candidate (declaration-ordered)."""
    validate_input_preconditions(cfg,candidate)
    cand_dir.mkdir(parents=True, exist_ok=False)
    java_types = java_types_from_a(candidate)
    values = arguments_from_a(candidate)
    runner_source = build_runner_source(
        cfg["target"]["class_name"], cfg["target"]["method_name"], java_types, values)
    (cand_dir / "BRunner.java").write_text(runner_source, encoding="utf-8")

    versions = {}
    for role in ROLES:
        if cfg["versions"][role] is None:
            versions[role] = {
                "role": role,
                "status": "not_configured",
                "reason": "no reference implementation supplied by B config",
                "source_path": None, "source_sha256": None,
                "class_loading_verified": None,
            }
        else:
            versions[role] = run_one_version(cfg, candidate, role, cand_dir, runner_source)
    return {
        "candidate_id": candidate["candidate_id"],
        "case_id": candidate["case_id"],
        "method": {
            "class_name": candidate["method"]["class_name"],
            "name": candidate["method"]["name"],
            "signature": candidate["method"]["signature"],
            "parameters": candidate["method"]["parameters"],
            "return_type": candidate["method"]["return_type"],
            "is_static": candidate["method"].get("is_static"),
        },
        "arguments": candidate["arguments"],
        "java_declaration_order": java_types,
        "input_values": values,
        "runner_source_sha256": hashlib.sha256(runner_source.encode("utf-8")).hexdigest(),
        "versions": versions,
    }
