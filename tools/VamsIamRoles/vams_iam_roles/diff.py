"""Compares two plans: new, changed and removed roles.

A statement is compared as the set of permissions it grants (effect, action, resource, condition), so a
different grouping of the same permissions is not a change. CDK token numbers are normalised, because
they change on every synth. Exit 0: no difference. Exit 10: additions only. Exit 11: something is
removed (a role, a permission or a managed policy).
"""

from __future__ import annotations

import json
import re

from .errors import EXIT_DIFF_ADDITIVE, EXIT_DIFF_REMOVALS, EXIT_OK

TOKEN_RE = re.compile(r"\$\{Token\[[^\]]+\]\}")
ASSET_KEY_RE = re.compile(r"^arn:[\w-]+:s3:::cdk-[a-z0-9]+-assets-[^/]+/[0-9a-f]{64}(\.\w+)?$")


def _normalise(value: object) -> object:
    return json.loads(TOKEN_RE.sub("${Token}", json.dumps(value)))


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else [value]


def atoms(statements: list) -> set[str]:
    """One string per granted permission: effect, action, resource and condition."""
    out: set[str] = set()
    for stmt in _normalise(statements):
        action_key = "Action" if "Action" in stmt else "NotAction"
        resource_key = "Resource" if "Resource" in stmt else "NotResource"
        condition = json.dumps(stmt.get("Condition", {}), sort_keys=True)
        for action in _as_list(stmt.get(action_key, [])):
            for resource in _as_list(stmt.get(resource_key, ["<none>"])):
                out.add(json.dumps([stmt.get("Effect"), action_key + ":" + str(action), resource_key + ":" + str(resource), condition]))
    return out


def _resource_of(atom: str) -> str:
    return json.loads(atom)[2].split(":", 1)[1]


def _role_changes(old: dict, new: dict) -> dict:
    changes: dict = {}
    if _normalise(old["trust"]) != _normalise(new["trust"]):
        changes["trust"] = True
    old_arns, new_arns = set(old["managedPolicyArns"]), set(new["managedPolicyArns"])
    if old_arns != new_arns:
        changes["managedPolicyArns"] = {"added": sorted(new_arns - old_arns), "removed": sorted(old_arns - new_arns)}
    old_atoms, new_atoms = atoms(old["statements"]), atoms(new["statements"])
    if old_atoms != new_atoms:
        changes["statements"] = {"added": sorted(new_atoms - old_atoms), "removed": sorted(old_atoms - new_atoms)}
    if old["name"] != new["name"]:
        changes["name"] = {"old": old["name"], "new": new["name"]}
    return changes


def diff_plans(old: dict, new: dict) -> dict:
    old_roles = {r["path"]: r for r in old["roles"]}
    new_roles = {r["path"]: r for r in new["roles"]}
    result = {
        "new": [{"path": p, "name": new_roles[p]["name"]} for p in sorted(set(new_roles) - set(old_roles))],
        "removed": [{"path": p, "name": old_roles[p]["name"]} for p in sorted(set(old_roles) - set(new_roles))],
        "changed": [],
        "context": [],
    }
    for key in ("account", "partition", "region"):
        if old["generatedFrom"].get(key) != new["generatedFrom"].get(key):
            result["context"].append(f"{key} differs between the plans")
    for path in sorted(set(old_roles) & set(new_roles)):
        changes = _role_changes(old_roles[path], new_roles[path])
        if not changes:
            continue
        entry = {"path": path, "name": new_roles[path]["name"], "changes": changes}
        moved = changes.get("statements")
        if moved and not (set(changes) - {"statements"}):
            touched = [_resource_of(a) for a in moved["added"] + moved["removed"]]
            if touched and all(ASSET_KEY_RE.match(r) for r in touched):
                entry["label"] = "asset-key-only"
        if "trust" in changes:
            entry["label"] = "trust-changed"
        result["changed"].append(entry)
    removals = bool(result["removed"]) or any(
        c["changes"].get("statements", {}).get("removed") or c["changes"].get("managedPolicyArns", {}).get("removed")
        for c in result["changed"]
    )
    additions = bool(result["new"]) or bool(result["changed"])
    result["exitCode"] = EXIT_DIFF_REMOVALS if removals else (EXIT_DIFF_ADDITIVE if additions else EXIT_OK)
    return result


def summary_line(result: dict) -> str:
    return (
        f"new roles: {len(result['new'])}, changed roles: {len(result['changed'])}, removed roles: {len(result['removed'])}"
        f" (exit {result['exitCode']})"
    )


def render(result: dict, summary_only: bool) -> str:
    lines = [summary_line(result)]
    lines += [f"note: {c}" for c in result["context"]]
    if summary_only:
        return "\n".join(lines) + "\n"
    for key in ("new", "removed"):
        lines += [f"  {key:<8}{r['path']}" for r in result[key]]
    for entry in result["changed"]:
        parts = []
        for what, value in entry["changes"].items():
            if what == "statements":
                parts.append(f"statements +{len(value['added'])} -{len(value['removed'])}")
            elif what == "managedPolicyArns":
                parts.append(f"managed policies +{len(value['added'])} -{len(value['removed'])}")
            else:
                parts.append(what.upper() if what == "trust" else what)
        label = f" [{entry['label']}]" if entry.get("label") else ""
        lines.append(f"  changed {entry['path']}{label}: {', '.join(parts)}")
    return "\n".join(lines) + "\n"
