"""Assemble B's real output while staying byte-compatible with the frozen
`b.execution.v1` top level (additionalProperties: false, exactly 6 fields).

All rich evidence lives inside results[i].versions / .oracle / .reduction /
.evidence, plus a separate run_manifest.json. A's frozen schema files are
never modified. `contracts/b/b-execution.real.schema.json` is B's PROPOSAL
for the real result shape, to be agreed with A before freezing.
"""
from __future__ import annotations

import json
from pathlib import Path

FROZEN_TOP_FIELDS = {
    "schema_version", "case_id", "case_kind", "run_kind",
    "statistics_eligible", "results",
}
RESULT_REQUIRED = {"candidate_id", "execution_status", "versions",
                   "oracle", "reduction"}
VERSION_REQUIRED = {"before", "patch", "reference"}


def execution_status(versions: dict) -> str:
    statuses = {r: versions[r].get("status") for r in VERSION_REQUIRED}
    real = [statuses[r] for r in ("before", "patch")]
    if statuses["reference"] == "not_configured":
        return "completed_without_reference" if all(s == "return" for s in real) \
            else "completed_with_failures"
    if all(s == "return" for s in statuses.values()):
        return "completed"
    if any(s == "return" for s in statuses.values()):
        return "completed_with_failures"
    return "failed"


def build_execution_document(cfg: dict, results: list) -> dict:
    return {
        "schema_version": "b.execution.v1",
        "case_id": cfg["case_id"],
        "case_kind": cfg["case_kind"],
        "run_kind": "real",
        "statistics_eligible": False,
        "results": results,
    }


def validate_execution_document(doc: dict) -> None:
    """Strict check of the constraints in A's frozen b-execution.schema.json."""
    if set(doc) != FROZEN_TOP_FIELDS:
        raise ValueError(f"b.execution.v1 top-level fields mismatch: {sorted(set(doc) ^ FROZEN_TOP_FIELDS)}")
    if doc["schema_version"] != "b.execution.v1":
        raise ValueError("unsupported B execution version")
    if doc["case_kind"] not in ("teaching", "real"):
        raise ValueError("invalid case_kind")
    if doc["run_kind"] != "real":
        raise ValueError("B real runs must use run_kind=real")
    if doc["case_kind"] == "teaching" and doc["statistics_eligible"] is not False:
        raise ValueError("teaching cases must never be statistics eligible")
    if doc["statistics_eligible"] is not False:
        raise ValueError("B never claims statistics eligibility")
    for i, r in enumerate(doc["results"]):
        missing = RESULT_REQUIRED - set(r)
        if missing:
            raise ValueError(f"results[{i}] missing {sorted(missing)}")
        if set(r["versions"]) != VERSION_REQUIRED:
            raise ValueError(f"results[{i}].versions keys mismatch")
        if "status" not in r["oracle"] or "classification" not in r["oracle"]:
            raise ValueError(f"results[{i}].oracle missing status/classification")
        if "status" not in r["reduction"]:
            raise ValueError(f"results[{i}].reduction missing status")
        for role in VERSION_REQUIRED:
            if "status" not in r["versions"][role]:
                raise ValueError(f"results[{i}].versions.{role} missing status")


def reduction_summary(reduction: dict, report_path: Path | None) -> dict:
    return {
        "status": reduction["status"],
        "reason": reduction["reason"],
        "original_input": reduction["original_input"],
        "final_input": reduction["final_input"],
        "property_preserved": reduction["property_preserved"],
        "budget": reduction["budget"],
        "stop_reason": reduction["stop_reason"],
        "attempt_count": len(reduction["attempts"]),
        "replays_are_real": reduction["replays_are_real"],
        "reference_or_expected_answer_modified": reduction["reference_or_expected_answer_modified"],
        "report_path": str(report_path) if report_path else None,
        "local_fixed_point": reduction.get('local_fixed_point',False),
        "neighbourhood_completed": reduction.get('neighbourhood_completed',False),
        "final_replay_verified": reduction.get('final_replay_verified',False),
    }


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def text_summary(doc: dict) -> str:
    lines = [f"case_id={doc['case_id']} run_kind={doc['run_kind']} "
             f"statistics_eligible={doc['statistics_eligible']}"]
    for r in doc["results"]:
        v = r["versions"]
        obs = ", ".join(f"{k}={v[k].get('status')}"
                        + (f"({v[k]['value']!r})" if v[k].get("status") == "return" else "")
                        for k in ("before", "patch", "reference"))
        lines.append(f"  {r['candidate_id']}: {obs}")
        lines.append(f"    execution_status={r['execution_status']} "
                     f"oracle={r['oracle']['status']}/{r['oracle']['classification']} "
                     f"verdict={r['oracle']['patch_verdict']}")
        lines.append(f"    reduction={r['reduction']['status']} "
                     f"stop={r['reduction']['stop_reason']}")
    return "\n".join(lines)
