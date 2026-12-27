"""Oracle / comparison policy for B.

Design rules (from the assignment and A's handoff):
  * return / exception / timeout / compile_error / infrastructure_error are
    OBSERVATION KINDS, never values. An exception or timeout is never `false`.
  * a boolean `false` RETURN is a value. `difference` is a separate boolean
    field with a different name, so the two can never be confused.
  * the reference implementation must be supplied by B with a written,
    hash-verified provenance. If it is missing, untrusted, timed out, or failed
    to build, the result is `undetermined` -- never "patch is correct".
"""
from __future__ import annotations

from .values import same_value

OBSERVATION_KINDS = (
    "return", "exception", "timeout", "compile_error",
    "infrastructure_error", "not_configured",
)

CLASSIFICATIONS = (
    "patch_regression",          # before == reference, patch != reference
    "patch_repair",              # before != reference, patch == reference
    "patch_incomplete",          # before != reference, patch == before
    "patch_new_divergence",      # all three differ
    "no_observable_difference",  # all three equal
)

COMPARE_POLICY = {
    "equality": "typed_value_equality_on_canonical_json",
    "boolean_false": "a_return_value_not_a_mismatch_flag",
    "difference_field": "behavior_difference.*_equal (explicit booleans or null)",
    "value_normalization": "JVM runner canonical JSON text; bool/int/String/array preserved",
    "exception_handling": "exception is an observation kind, never coerced to a value",
    "timeout_handling": "timeout is an observation kind, never coerced to a value",
    "reference_requirement": "B-supplied, provenance-documented, sha256-verified",
    "undetermined_policy": "any non-return observation or unreliable reference -> undetermined",
    "never_claim": "patch_correct is never emitted by B",
}


def _returned(versions: dict, role: str) -> bool:
    v = versions.get(role, {})
    return v.get("status") == "return" and v.get("class_loading_verified") is True


def evaluate(cfg: dict, execution: dict) -> dict:
    """Produce the oracle object for one candidate's execution record."""
    versions = execution["versions"]
    obs = {r: versions[r].get("status") for r in ("before", "patch", "reference")}
    ref_v = versions["reference"]
    trusted = bool(cfg["oracle"].get("_trusted_verified"))

    oracle = {
        "status": "undetermined",
        "classification": None,
        "patch_verdict": "undetermined",
        "compare_policy": COMPARE_POLICY,
        "reference": {
            "kind": cfg["oracle"]["kind"],
            "trusted": trusted,
            "provenance": cfg["oracle"].get("provenance"),
            "source_path": str(cfg["versions"]["reference"]["source_abs"])
            if cfg["versions"]["reference"] is not None else None,
            "source_sha256": (
                ref_v.get("source_sha256") if ref_v.get("status") != "not_configured" else None
            ),
        },
        "observations": obs,
        "reasons": [],
        "behavior_difference": {
            "before_vs_reference_equal": None,
            "patch_vs_reference_equal": None,
            "before_vs_patch_equal": None,
            "patch_vs_before_equal": None,
        },
        "regression_detected": None,
        "statistics_eligible": False,
    }

    if ref_v.get("status") == "not_configured" or not trusted:
        oracle["status"] = "not_evaluated"
        oracle["reasons"].append(
            "no trusted reference implementation; oracle not evaluated (unknown)")
        return oracle

    problems = [f"{r}={obs[r]}" for r in ("before", "patch", "reference")
                if not _returned(versions, r)]
    if problems:
        oracle["status"] = "undetermined"
        oracle["reasons"].append(
            "not all three versions produced a verifiable return observation: "
            + ", ".join(problems))
        oracle["reasons"].append("timeout/build failure/unreliable reference -> cannot judge patch")
        return oracle

    b = versions["before"]["value"]
    p = versions["patch"]["value"]
    r = versions["reference"]["value"]
    d = oracle["behavior_difference"]
    d["before_vs_reference_equal"] = same_value(b, r)
    d["patch_vs_reference_equal"] = same_value(p, r)
    d["before_vs_patch_equal"] = same_value(b, p)
    d["patch_vs_before_equal"] = same_value(p, b)

    if same_value(b, r) and not same_value(p, r):
        classification = "patch_regression"
        verdict = "patch_changed_behavior_that_should_have_been_preserved"
    elif not same_value(b, r) and same_value(p, r):
        classification = "patch_repair"
        verdict = "patch_matches_reference_on_this_input"
    elif not same_value(b, r) and same_value(p, b):
        classification = "patch_incomplete"
        verdict = "patch_left_this_input_behaving_like_the_buggy_version"
    elif not same_value(b, r) and not same_value(p, r) and not same_value(p, b):
        classification = "patch_new_divergence"
        verdict = "patch_produced_a_third_behavior"
    else:
        classification = "no_observable_difference"
        verdict = "no_observable_difference_on_this_input"

    oracle["status"] = "evaluated"
    oracle["classification"] = classification
    oracle["patch_verdict"] = verdict
    oracle["regression_detected"] = classification == "patch_regression"
    oracle["reasons"].append(
        "typed equality against a hash-verified reference implementation")
    return oracle


def reduction_eligible(cfg: dict, oracle: dict) -> tuple[bool, str]:
    """Reduction is allowed ONLY on a really distinguished, oracle-reliable input."""
    if not cfg["reduction"].get("enabled"):
        return False, "reduction_disabled_in_B_config"
    if oracle["status"] != "evaluated":
        return False, "oracle_not_evaluated"
    if oracle["classification"] not in ("patch_regression", "patch_incomplete", "patch_new_divergence"):
        return False, f"classification_{oracle['classification']}_is_not_a_distinguishing_regression"
    return True, "eligible"
