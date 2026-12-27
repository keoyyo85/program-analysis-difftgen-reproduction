"""B's own run configuration (`b.run.v1`) -- deliberately separate from A.

A's frozen analysis.json contains NO reference, NO oracle and NO execution
settings. All of that lives here, held by B only. Paths are resolved relative
to the package root unless absolute.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

SCHEMA_VERSION = "b.run.v1"
_REQUIRED_TOP = {
    "schema_version", "case_id", "case_kind", "run_tag", "analysis_path",
    "source_role_map", "versions", "oracle", "target", "dependencies",
    "timeouts", "java", "reduction", "statistics_eligible", "statistics_note",
}
_OPTIONAL_TOP = {"input_mode", "standalone_inputs", "source_provenance"}
ROLES_LOCAL = ("before", "patch", "reference")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ConfigError(ValueError):
    pass


def _resolve(root: Path, p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else (root / q)


def load_config(config_path: str | Path, root: Path) -> dict:
    """Load and validate a b.run.v1 config; returns a normalized copy."""
    cfg_path = Path(config_path)
    cfg_path = cfg_path if cfg_path.is_absolute() else (root / cfg_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    if cfg.get("schema_version") != SCHEMA_VERSION:
        raise ConfigError(f"unknown b run config version: {cfg.get('schema_version')!r}")
    if not _REQUIRED_TOP <= set(cfg):
        raise ConfigError(f"b.run.v1 missing fields: {sorted(_REQUIRED_TOP - set(cfg))}")
    if set(cfg) - (_REQUIRED_TOP | _OPTIONAL_TOP):
        raise ConfigError(f"b.run.v1 unknown fields: {sorted(set(cfg) - (_REQUIRED_TOP | _OPTIONAL_TOP))}")
    cfg["input_mode"] = cfg.get("input_mode", "from_a")
    if cfg["input_mode"] not in ("from_a", "standalone_inputs"):
        raise ConfigError("input_mode must be from_a or standalone_inputs")
    if cfg["case_kind"] not in ("teaching", "real"):
        raise ConfigError("case_kind must be teaching or real")
    if cfg["input_mode"] == "standalone_inputs":
        if not isinstance(cfg.get("standalone_inputs"), list) or not cfg["standalone_inputs"]:
            raise ConfigError("standalone_inputs must be a non-empty list")
        if cfg["analysis_path"] is not None:
            raise ConfigError("standalone_inputs mode must NOT link an A analysis artifact")
        if "historical_baseline_replay" not in cfg["run_tag"] and cfg["case_kind"] == "real":
            raise ConfigError("real standalone inputs must be tagged historical_baseline_replay")
    if cfg["statistics_eligible"] is not False:
        raise ConfigError("B must never claim statistics eligibility on its own")
    if cfg["case_kind"] == "teaching" and cfg["statistics_eligible"]:
        raise ConfigError("teaching cases cannot be statistics eligible")
    if "historical_baseline_replay" in cfg["run_tag"] and cfg["statistics_eligible"]:
        raise ConfigError("historical replay cannot be statistics eligible")

    cfg["_config_path"] = str(cfg_path)
    cfg["analysis_abs"] = (
        None if cfg["analysis_path"] is None else _resolve(root, cfg["analysis_path"])
    )
    cfg["source_role_map"] = {
        k: _resolve(root, v) for k, v in cfg["source_role_map"].items()
    }
    if cfg["input_mode"] == "from_a":
        if set(cfg["source_role_map"]) != {"before_source", "patch_source", "diff_path"}:
            raise ConfigError("source_role_map must map exactly A's three source roles")
        if cfg["analysis_abs"] is None or not cfg["analysis_abs"].is_file():
            raise ConfigError(f"A analysis artifact not found: {cfg['analysis_abs']}")
    elif cfg["source_role_map"]:
        raise ConfigError("standalone_inputs mode must not claim A source roles")

    versions = cfg["versions"]
    if set(versions) != {"before", "patch", "reference"}:
        raise ConfigError("versions must contain before/patch/reference (reference may be null)")
    for role in ("before", "patch"):
        item = versions[role]
        if not isinstance(item, dict) or "source_path" not in item:
            raise ConfigError(f"{role} version needs source_path")
        item["source_abs"] = _resolve(root, item["source_path"])
        if not item["source_abs"].is_file():
            raise ConfigError(f"{role} source not found: {item['source_abs']}")
    ref = versions["reference"]
    if ref is not None:
        if not isinstance(ref, dict) or "source_path" not in ref:
            raise ConfigError("reference version needs source_path")
        ref["source_abs"] = _resolve(root, ref["source_path"])
        if not ref["source_abs"].is_file():
            raise ConfigError(f"reference source not found: {ref['source_abs']}")
    # Every version may declare its own expected bytes; B verifies them here.
    for role in ROLES_LOCAL:
        item = versions[role]
        if item is None:
            continue
        if "expected_sha256" in item:
            actual = sha256_file(item["source_abs"])
            if actual != item["expected_sha256"]:
                raise ConfigError(f"{role} expected_sha256 mismatch: {actual}")
            item["_hash_verified"] = True
    if cfg["input_mode"] == "standalone_inputs":
        for role in ("before", "patch", "reference"):
            if not versions[role].get("_hash_verified"):
                raise ConfigError(f"standalone mode requires expected_sha256 for {role}")
        if not cfg.get("source_provenance"):
            raise ConfigError("standalone mode requires source_provenance")

    oracle = cfg["oracle"]
    if oracle.get("kind") != "reference_implementation":
        raise ConfigError("only reference_implementation oracle is supported")
    if oracle.get("trusted"):
        if ref is None or not oracle.get("provenance"):
            raise ConfigError("a trusted reference requires a reference source AND provenance")
        if not ref.get("_hash_verified") or not oracle.get("provenance_sha256_verified"):
            raise ConfigError("trusted reference requires an actually verified source hash")
        oracle["_trusted_verified"] = True
    else:
        oracle["_trusted_verified"] = False

    target = cfg["target"]
    for key in ("class_name", "method_name", "parameters", "return_type"):
        if key not in target:
            raise ConfigError(f"target.{key} missing")
    if target.get("is_static") is not True:
        raise ConfigError("B v1 executes static methods only (matching A's scope)")

    deps = []
    for dep in cfg["dependencies"]:
        p = _resolve(root, dep["path"])
        # Explicit opt-in relocation of an unavailable historical path; hash
        # verification below is mandatory, so no dependency silently changes.
        if not p.is_file() and os.environ.get('DIFFTGEN_B_DEPENDENCY_ROOT'):
            name = dep['path'].replace('\\', '/').rsplit('/', 1)[-1]
            p = Path(os.environ['DIFFTGEN_B_DEPENDENCY_ROOT']) / name
        if not p.is_file():
            raise ConfigError(f"dependency not found: {p}")
        actual = sha256_file(p)
        if actual != dep["sha256"]:
            raise ConfigError(f"dependency sha256 mismatch for {p}: {actual}")
        deps.append({"path": p, "sha256": actual})
    cfg["_deps"] = deps

    for key in ("compile_s", "run_s"):
        if float(cfg["timeouts"][key]) <= 0:
            raise ConfigError(f"timeouts.{key} must be positive")
    cfg["reduction"].setdefault("enabled", False)
    cfg["reduction"].setdefault("max_attempts", 40)
    if type(cfg['reduction']['max_attempts']) is not int or cfg['reduction']['max_attempts'] < 0:
        raise ConfigError('reduction.max_attempts must be a nonnegative integer')
    if float(cfg['reduction'].get('max_seconds',600)) <= 0:
        raise ConfigError('reduction.max_seconds must be positive')
    return cfg


def check_target_matches_a(cfg: dict, candidate: dict) -> None:
    """B's declared method/parameter order must match A's declaration order."""
    m = candidate["method"]
    t = cfg["target"]
    if t["class_name"] != m["class_name"] or t["method_name"] != m["name"]:
        raise ConfigError("B target does not match A candidate method")
    want = [(p["name"], p["java_type"]) for p in t["parameters"]]
    got = [(p["name"], p["java_type"]) for p in m["parameters"]]
    if want != got:
        raise ConfigError("B target parameter order/types do not match A declaration")
    if m.get("is_static") is not True:
        raise ConfigError("A candidate method is not static; B v1 refuses to guess instantiation")


def check_source_hashes(cfg: dict, analysis: dict | None) -> dict:
    """Verify source bytes; returns evidence for the run manifest.

    from_a mode: explicit role mapping of A's historical absolute paths onto
    B's local files (byte hashes must match). A's artifact is never rewritten.
    standalone_inputs mode: B verifies its own declared expected hashes plus
    the written provenance. No A artifact is involved.
    """
    evidence = {}
    if cfg["input_mode"] == "from_a":
        if analysis is None:
            raise ConfigError("from_a mode needs A analysis artifact")
        for role, local in cfg["source_role_map"].items():
            recorded = analysis["sources"][role]["sha256"]
            actual = sha256_file(local)
            if actual != recorded:
                raise ConfigError(f"A {role} sha256 mismatch: recorded={recorded} local={actual}")
            evidence[role] = {
                "a_recorded_path": analysis["sources"][role]["path"],
                "b_local_path": str(local),
                "sha256": actual,
                "matches_a": True,
            }
        for role in ("before", "patch"):
            v = cfg["versions"][role]
            expected = analysis["sources"][f"{role}_source"]["sha256"]
            actual = sha256_file(v["source_abs"])
            if actual != expected:
                raise ConfigError(f"version {role} is not A's {role}_source bytes")
            evidence[f"version_{role}_source_sha256"] = actual
    else:
        evidence["source_provenance"] = cfg.get("source_provenance")
        evidence["a_linkage"] = "none: historical baseline replay, not an A candidate"
    for role in ROLES_LOCAL:
        v = cfg["versions"][role]
        if v is None:
            evidence[f"version_{role}_source_sha256"] = None
            continue
        actual = sha256_file(v["source_abs"])
        evidence[f"version_{role}_source_sha256"] = actual
        evidence[f"version_{role}_source_path"] = str(v["source_abs"])
        if not v.get("_hash_verified") and f"version_{role}_source_sha256" in evidence:
            evidence[f"version_{role}_hash_verified"] = (
                actual == v.get("expected_sha256", actual))
        else:
            evidence[f"version_{role}_hash_verified"] = True
    return evidence
