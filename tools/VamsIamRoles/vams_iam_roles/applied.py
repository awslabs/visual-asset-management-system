"""roles-applied.json: what `apply --apply` created (logical role -> role name and ARN), written beside the plan.

The developer checks it against `plan.mapping.json` before the CDK deploy; `audit` reports a mismatch as drift (exit 7).
No timestamp: the file is the same for the same plan and account.
"""

from __future__ import annotations

import json
from pathlib import Path

from .plan import output_paths

ROLES_APPLIED_FILE = "roles-applied.json"


def roles_applied_document(plan: dict, arns: dict[str, str]) -> dict:
    return {
        "account": plan["generatedFrom"]["account"],
        "partition": plan["generatedFrom"]["partition"],
        "roles": {r["path"]: {"name": r["name"], "arn": arns[r["name"]]} for r in sorted(plan["roles"], key=lambda r: r["path"])},
    }


def applied_path(plan_file: str | Path) -> Path:
    return Path(plan_file).with_name(ROLES_APPLIED_FILE)


def applied_mismatches(plan_file: str | Path) -> list[dict]:
    """Drift entries when roles-applied.json beside the plan disagrees with plan.mapping.json beside it. None file: nothing to check."""
    applied_file = applied_path(plan_file)
    mapping_file = output_paths(Path(plan_file))["mapping"]
    if not applied_file.is_file() or not mapping_file.is_file():
        return []
    try:
        applied = {path: entry["name"] for path, entry in json.loads(applied_file.read_text(encoding="utf-8"))["roles"].items()}
        mapped = json.loads(mapping_file.read_text(encoding="utf-8"))["vamsStacks"]["precreatedRoles"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [{"role": "*", "kind": "roles-applied-mismatch", "detail": "roles-applied.json or plan.mapping.json is not readable", "removal": False}]
    out = []
    for path in sorted(set(applied) | set(mapped)):
        if applied.get(path) != mapped.get(path):
            what = "not applied" if path not in applied else "not in the mapping" if path not in mapped else f"applied as {applied[path]}, mapped as {mapped[path]}"
            out.append({"role": path, "kind": "roles-applied-mismatch", "detail": f"roles-applied.json and plan.mapping.json disagree: {what}", "removal": False})
    return out
