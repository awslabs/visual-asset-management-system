"""Compares two plans: new, changed and removed roles.

A statement is compared as the set of permissions it grants (effect, action, resource, condition), so a
different grouping of the same permissions is not a change. CDK token numbers are normalised, because
they change on every synth. Exit 0: no difference. Exit 10: additions or option changes only. Exit 11:
something is removed (a role, a renamed role, a permission, a managed policy, a boundary or a tag) or a
trust document changed: both need a person's review after the deploy, so a pipeline cannot auto-approve them.
"""

from __future__ import annotations

import fnmatch
import json
import re

from .errors import EXIT_DIFF_ADDITIVE, EXIT_DIFF_REMOVALS, EXIT_OK
from .trust import PLACEHOLDER_RE

FINALIZE_HINT = (
    "hint: the old plan carries `finalize` and `narrow` results that the new plan lacks (exact ARNs and real identity pool ids "
    "against patterns and placeholders); run `finalize` and `narrow` on the new plan before `diff` and `apply`"
)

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


def _asset_key_only(added: list, removed: list) -> bool:
    """True when each removed permission pairs with one added permission that differs only in the 64-hex asset key."""
    if not added or len(added) != len(removed):
        return False
    pool = list(added)
    for old in removed:
        effect, action, resource, condition = json.loads(old)
        resource = resource.split(":", 1)[1]
        if not ASSET_KEY_RE.match(resource):
            return False
        stem = resource[: resource.rindex("/")]
        for candidate in pool:
            c_effect, c_action, c_resource, c_condition = json.loads(candidate)
            c_resource = c_resource.split(":", 1)[1]
            if (c_effect, c_action, c_condition) == (effect, action, condition) and ASSET_KEY_RE.match(c_resource) and c_resource[: c_resource.rindex("/")] == stem:
                pool.remove(candidate)
                break
        else:
            return False
    return not pool


POOL_MARK = "<pool>"


def _mask_pools(value: object, known: set) -> object:
    """A trust document with each placeholder pool id replaced by one marker and each narrowed pool id by a marker that keeps the id."""
    if isinstance(value, str):
        if PLACEHOLDER_RE.match(value):
            return POOL_MARK
        return f"{POOL_MARK}:{value}" if value in known else value
    if isinstance(value, list):
        return [_mask_pools(v, known) for v in value]
    if isinstance(value, dict):
        return {k: _mask_pools(v, known) for k, v in value.items()}
    return value


def _same_trust(a: object, b: object) -> bool:
    """Equal, except that a placeholder pool (finalize and narrow) matches any narrowed pool; two different narrowed pools do not match."""
    if isinstance(a, str) and isinstance(b, str):
        return a == b or (POOL_MARK in (a, b) and a.startswith(POOL_MARK) and b.startswith(POOL_MARK))
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_trust(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_trust(a[k], b[k]) for k in a)
    return a == b


def _role_changes(old: dict, new: dict, old_known: set, new_known: set) -> dict:
    changes: dict = {}
    # a placeholder in one plan and its narrowed pool id in the other (finalize and narrow) is the same trust
    if not _same_trust(_mask_pools(_normalise(old["trust"]), old_known), _mask_pools(_normalise(new["trust"]), new_known)):
        changes["trust"] = True
    old_arns, new_arns = set(old["managedPolicyArns"]), set(new["managedPolicyArns"])
    if old_arns != new_arns:
        changes["managedPolicyArns"] = {"added": sorted(new_arns - old_arns), "removed": sorted(old_arns - new_arns)}
    old_atoms, new_atoms = atoms(old["statements"]), atoms(new["statements"])
    if old_atoms != new_atoms:
        changes["statements"] = {"added": sorted(new_atoms - old_atoms), "removed": sorted(old_atoms - new_atoms)}
    old_tags, new_tags = old.get("tags") or {}, new.get("tags") or {}
    if old_tags != new_tags:
        changes["tags"] = {
            "added": sorted(f"{k}={v}" for k, v in new_tags.items() if old_tags.get(k) != v),
            "removed": sorted(f"{k}={v}" for k, v in old_tags.items() if new_tags.get(k) != v),
        }
    return changes


def _option_changes(old: dict, new: dict) -> tuple[list, bool]:
    """(notes, loosened): changes of the plan options, and whether one of them removes a boundary or a tag."""
    notes: list[str] = []
    loosened = False
    o, n = old.get("options", {}), new.get("options", {})
    if o.get("permissionsBoundary", "") != n.get("permissionsBoundary", ""):
        notes.append("permissions boundary differs between the plans")
        loosened = loosened or bool(o.get("permissionsBoundary")) and o.get("permissionsBoundary") != n.get("permissionsBoundary")
    if o.get("tags", {}) != n.get("tags", {}):
        notes.append("tags differ between the plans")
        loosened = loosened or any(k not in n.get("tags", {}) or n["tags"][k] != v for k, v in o.get("tags", {}).items())
    for key, label in (("namePrefix", "name prefix"), ("nameSuffix", "name suffix"), ("scopeMatch", "scope match"), ("rolePath", "role path")):
        if o.get(key) != n.get(key):
            notes.append(f"{label} differs between the plans")
    return notes, loosened


def _only_finalize_reversals(result: dict) -> bool:
    """True when every removal replaces an exact ARN by a pattern that matches it (what `finalize` had narrowed)."""
    if result["removed"] or result["context"]:
        return False
    for entry in result["changed"]:
        changes = entry["changes"]
        if set(changes) - {"statements"} or not changes["statements"]["removed"]:
            return False
        patterns = [json.loads(a) for a in changes["statements"]["added"]]
        for atom in changes["statements"]["removed"]:
            effect, action, resource, condition = json.loads(atom)
            exact = resource.split(":", 1)[1]
            if not any(
                (effect, action, condition) == (p[0], p[1], p[3]) and p[2].split(":", 1)[0] == resource.split(":", 1)[0] and fnmatch.fnmatchcase(exact, p[2].split(":", 1)[1])
                for p in patterns
            ):
                return False
    return True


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
    if sorted(x.get("name") for x in old["generatedFrom"].get("stacks", [])) != sorted(x.get("name") for x in new["generatedFrom"].get("stacks", [])):
        result["context"].append("stack names differ between the plans")
    option_notes, loosened = _option_changes(old, new)
    result["context"].extend(option_notes)
    old_known, new_known = set(old.get("knownAudiences") or ()), set(new.get("knownAudiences") or ())
    result["hints"] = [FINALIZE_HINT] if old.get("stage") == "finalized" and new.get("stage") != "finalized" else []
    for path in sorted(set(old_roles) & set(new_roles)):
        if old_roles[path]["name"] != new_roles[path]["name"]:
            # a new name is a new IAM role: the old one is removed after the deploy
            result["new"].append({"path": path, "name": new_roles[path]["name"], "renamed": True})
            result["removed"].append({"path": path, "name": old_roles[path]["name"], "renamed": True})
            continue
        changes = _role_changes(old_roles[path], new_roles[path], old_known, new_known)
        if not changes:
            continue
        entry = {"path": path, "name": new_roles[path]["name"], "changes": changes}
        moved = changes.get("statements")
        if moved and not (set(changes) - {"statements"}) and _asset_key_only(moved["added"], moved["removed"]):
            entry["label"] = "asset-key-only"
        if "trust" in changes:
            entry["label"] = "trust-changed"
        result["changed"].append(entry)
    result["new"].sort(key=lambda r: (r["path"], r["name"]))
    result["removed"].sort(key=lambda r: (r["path"], r["name"]))
    removals = (
        bool(result["removed"])
        or loosened
        or any(
            c["changes"].get("statements", {}).get("removed") or c["changes"].get("managedPolicyArns", {}).get("removed") or "trust" in c["changes"]
            for c in result["changed"]
        )
    )
    additions = bool(result["new"]) or bool(result["changed"]) or bool(option_notes)
    result["finalizeReversalOnly"] = bool(result["hints"]) and removals and _only_finalize_reversals(result)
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
    lines += result.get("hints", [])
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
