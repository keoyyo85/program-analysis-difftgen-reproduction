"""Counterexample reduction with mandatory three-version replay per attempt.

Only a genuinely distinguishing input with a reliable oracle is reduced.
Every attempted value set is rebuilt and re-executed on before/patch/reference
in fresh directories. An attempt is accepted only if the reference value is
unchanged and the regression property (before == reference, patch != reference)
still holds. The reference implementation and expected answers are never edited.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .executor import ROLES, run_one_version
from .oracle import reduction_eligible
from .runner import build_runner_source
from .values import (same_value, utf16_units, validate_java_value,
                     java_types_from_a, ValueErrorB)


def _length(value) -> int:
    if isinstance(value, str):
        return len(list(utf16_units(value)))
    if isinstance(value, list):
        return len(value)
    return None


def within_constraints(java_type: str, value, constraints: dict) -> tuple[bool, str]:
    try:
        validate_java_value(java_type, value)
    except ValueErrorB as e:
        return False, str(e)
    rule = constraints.get(java_type, {})
    if isinstance(value, (str, list)):
        n = _length(value)
        if "min_length" in rule and n < rule["min_length"]:
            return False, f"length {n} < min_length {rule['min_length']}"
        if "max_length" in rule and n > rule["max_length"]:
            return False, f"length {n} > max_length {rule['max_length']}"
    if java_type == "int":
        if "min" in rule and value < rule["min"]:
            return False, "int below min"
        if "max" in rule and value > rule["max"]:
            return False, "int above max"
    return True, "ok"


def _transforms(java_type: str, value):
    """Deterministic, length-first candidate transforms for one argument."""
    out = []
    if java_type == "java.lang.String":
        # Slice Python Unicode code points; constraints still count UTF-16.
        # Mixing UTF-16 counts with Python indices crashes on astral strings.
        n = len(value)
        for i in range(n):
            out.append((f"delete_one_at{i}", value[:i] + value[i + 1:]))
        # ddmin-style contiguous chunk deletion, coarsest first.
        chunk_counts = [2, 4, 8, 16]
        for k in chunk_counts:
            if k > n:
                break
            size = (n + k - 1) // k
            for start in range(0, n, size):
                cand = value[:start] + value[min(start + size, n):]
                out.append((f"delete_chunk_k{k}_at{start}", cand))
        # character simplification (keeps length, lowers complexity).
        for i in range(min(n, 8)):
            if value[i] != "a":
                out.append((f"simplify_char_at{i}", value[:i] + "a" + value[i + 1:]))
        out.append(("all_chars_a", "a" * n))
    elif java_type == "int":
        for cand in (0, 1, -1, value // 2, value - 1, value + 1):
            if cand != value and -(2 ** 31) <= cand < 2 ** 31:
                out.append((f"int_to_{cand}", cand))
    elif java_type in ("int[]", "boolean[]", "java.lang.String[]"):
        n = len(value)
        for i in range(n):
            out.append((f"delete_element_at{i}", value[:i] + value[i + 1:]))
        if java_type == "int[]":
            for i in range(min(n, 4)):
                if value[i] != 0:
                    cp = list(value)
                    cp[i] = 0
                    out.append((f"zero_element_at{i}", cp))
        elif java_type == "boolean[]":
            for i in range(min(n, 4)):
                if value[i]:
                    cp = list(value)
                    cp[i] = False
                    out.append((f"false_element_at{i}", cp))
        elif java_type == "java.lang.String[]":
            for i in range(min(n, 4)):
                if value[i] != "a":
                    cp = list(value)
                    cp[i] = "a"
                    out.append((f"simplify_element_at{i}", cp))
    return out


def _replay(cfg: dict, candidate: dict, values: list, attempt_dir: Path) -> dict:
    """Rebuild the runner and re-run ALL THREE versions from scratch."""
    attempt_dir.mkdir(parents=True, exist_ok=False)
    src = build_runner_source(cfg["target"]["class_name"],
                              cfg["target"]["method_name"],
                              java_types_from_a(candidate), values)
    (attempt_dir / "BRunner.java").write_text(src, encoding="utf-8")
    versions = {}
    for role in ROLES:
        if cfg["versions"][role] is None:
            versions[role] = {"status": "not_configured"}
        else:
            versions[role] = run_one_version(cfg, candidate, role, attempt_dir, src)
    return versions


def _preserves_property(cfg: dict, versions: dict, reference_value) -> tuple[bool, str, dict]:
    obs = {}
    for role in ROLES:
        v = versions[role]
        obs[role] = {
            "status": v.get("status"),
            "value": v.get("value"),
            "class_loading_verified": v.get("class_loading_verified"),
        }
    for role in ROLES:
        v = versions[role]
        if v.get("status") != "return" or v.get("class_loading_verified") is not True:
            return False, f"{role}={v.get('status')} (replay not a verified return)", obs
    b, p, r = (versions[x]["value"] for x in ("before", "patch", "reference"))
    if not same_value(r, reference_value):
        return False, "reference value changed (expected answer must stay fixed)", obs
    if same_value(p, r):
        return False, "patch no longer differs from reference (distinction lost)", obs
    original_kind = cfg.get('_reduction_classification', 'patch_regression')
    kind = ('patch_regression' if same_value(b,r) else
            'patch_incomplete' if same_value(b,p) else 'patch_new_divergence')
    if kind != original_kind:
        return False, 'oracle classification changed during reduction', obs
    return True, "distinction and oracle classification preserved", obs


def _skim(versions: dict) -> dict:
    return {
        r: {
            "status": versions[r].get("status"),
            "value": versions[r].get("value"),
            "value_type": versions[r].get("value_type"),
            "exception": versions[r].get("exception"),
            "source_sha256": versions[r].get("source_sha256"),
            "class_sha256_from_disk": versions[r].get("class_sha256_from_disk"),
            "loaded_class_source": versions[r].get("loaded_class_source"),
            "class_loading_verified": versions[r].get("class_loading_verified"),
        } for r in ROLES
    }


def complexity(java_type, value):
    """Strict order defining this reducer's finite, local neighbourhood."""
    if java_type == 'int':
        return (abs(value), value < 0)
    if isinstance(value, str):
        return (len(list(utf16_units(value))), sum(c != 'a' for c in value), tuple(utf16_units(value)))
    if isinstance(value, list):
        return (len(value), tuple(complexity(java_type[:-2], x) if java_type != 'boolean[]' else (int(x),) for x in value))
    return (int(value),)


def replay_failure(versions):
    if any(v.get('status') == 'timeout' for v in versions.values()):
        return 'timeout'
    if any(v.get('status') != 'return' or v.get('class_loading_verified') is not True for v in versions.values()):
        return 'execution_failed'
    return None


def _safe_replay(cfg, candidate, values, directory):
    try:
        return _replay(cfg, candidate, values, directory)
    except Exception as exc:
        directory.mkdir(parents=True, exist_ok=True)
        error={'status':'infrastructure_error','error_type':type(exc).__name__,'reason':str(exc)}
        (directory/'infrastructure-error.json').write_text(json.dumps(error,indent=2))
        return {r:dict(error) for r in ROLES}


def reduce_candidate(cfg: dict, candidate: dict, execution: dict,
                     oracle: dict, cand_dir: Path) -> dict:
    """Return the reduction object for b.execution.v1 results[i].reduction."""
    constraints = cfg["reduction"].get("constraints", {})
    budget = int(cfg["reduction"].get("max_attempts", 40))
    max_seconds = float(cfg['reduction'].get('max_seconds', 600))
    started = time.monotonic()
    java_types = java_types_from_a(candidate)
    original = list(execution["input_values"])
    versions = execution["versions"]
    reference_value = versions["reference"].get("value") if oracle["status"] == "evaluated" else None

    base = {
        "status": "not_eligible",
        "reason": None,
        "original_input": original,
        "final_input": list(original),
        "original_observations": _skim(versions),
        "final_replay": None,
        "attempts": [],
        "budget": {"max_attempts": budget, "used": 0},
        "stop_reason": None,
        "property_preserved": None,
        "constraints": constraints,
        "replays_are_real": True,
        "reference_or_expected_answer_modified": False,
        "local_fixed_point": False,
        "neighbourhood": "unique legal single-argument transforms with strictly smaller per-type complexity; fixed reference value and classification",
        "neighbourhood_completed": False,
        "final_replay_verified": False,
        "implementation_version": "b.reduction.v2",
        "time_limit_seconds": max_seconds,
    }
    ok, why = reduction_eligible(cfg, oracle)
    if not ok:
        base["reason"] = why
        base["stop_reason"] = f"ineligible:{why}"
        return base

    base["status"] = "applied"
    cfg = dict(cfg, _reduction_classification=oracle['classification'])
    current = list(original)
    reduce_root = cand_dir / "reduction"
    reduce_root.mkdir(parents=True, exist_ok=True)
    used = 0
    stop = "budget_exhausted"
    rounds = 0
    while rounds < 6:
        rounds += 1
        accepted_this_round = False
        interrupted = False
        seen = set()
        for idx, (jtype, value) in enumerate(zip(java_types, current)):
            for label, cand_value in _transforms(jtype, value):
                trial = list(current)
                trial[idx] = cand_value
                if complexity(jtype, cand_value) >= complexity(jtype, value):
                    continue
                trial_key = json.dumps(trial, ensure_ascii=True)
                if trial_key in seen:
                    continue
                seen.add(trial_key)
                legal, legal_reason = within_constraints(jtype, cand_value, constraints)
                for other_idx, other_type in enumerate(java_types):
                    if other_idx == idx:
                        continue
                    ok2, why2 = within_constraints(other_type, trial[other_idx], constraints)
                    if not ok2:
                        legal, legal_reason = False, why2
                # Legal exclusions are part of neighbourhood enumeration, not
                # target executions. Never claim complete if budget interrupts it.
                if not legal:
                    continue
                if used >= budget or time.monotonic() - started >= max_seconds:
                    stop = 'budget_exhausted' if used >= budget else 'timeout'
                    interrupted = True
                    break
                used += 1
                attempt = {
                    "attempt": used,
                    "round": rounds,
                    "parameter_index": idx,
                    "parameter_name": candidate["method"]["parameters"][idx]["name"],
                    "java_type": jtype,
                    "transform": label,
                    "trial_input": list(trial),
                    "accepted": False,
                    "reason": None,
                    "observations": None,
                }
                replay = _safe_replay(cfg, candidate, trial, reduce_root / f"attempt-{used:03d}")
                preserved, reason, obs = _preserves_property(cfg, replay, reference_value)
                attempt["observations"] = obs
                attempt["reason"] = reason
                if preserved:
                    attempt["accepted"] = True
                    current = trial
                    accepted_this_round = True
                    base["final_input"] = list(current)
                    base["final_replay"] = _skim(replay)
                base["attempts"].append(attempt)
                failed = replay_failure(replay)
                if failed:
                    stop = failed
                    interrupted = True
                    break
                if accepted_this_round:
                    break
            if accepted_this_round or interrupted:
                break
        if interrupted:
            break
        if not accepted_this_round:
            stop = "fixed_point_no_improving_transform"
            base['neighbourhood_completed'] = True
            break
    else:
        stop = 'round_limit'

    base["budget"]["used"] = used
    base["stop_reason"] = stop
    # Always independently rebuild and replay the returned counterexample,
    # including an unchanged original after budget=0 or a failed trial.
    final = _safe_replay(cfg, candidate, current, reduce_root / 'final-independent')
    base['final_replay'] = _skim(final)
    base['property_preserved'], final_reason, _ = _preserves_property(cfg, final, reference_value)
    base['final_replay_verified'] = base['property_preserved']
    base['final_replay_reason'] = final_reason
    if not base['property_preserved']:
        base['stop_reason'] = 'final_replay_' + (replay_failure(final) or 'property_lost')
        base['status'] = 'validation_failed'
    base['local_fixed_point'] = (base['stop_reason'] == 'fixed_point_no_improving_transform'
                                 and base['neighbourhood_completed'] and base['final_replay_verified'])
    base['elapsed_seconds'] = time.monotonic() - started
    return base


def write_reduction_report(report: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
