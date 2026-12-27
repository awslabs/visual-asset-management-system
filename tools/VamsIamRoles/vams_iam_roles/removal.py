"""Removal plans: the plan body plus the exact removals that `diff` found, bound to the body by a hash.

`apply --allow-removal` executes only the removals listed here. Any other removal (for example a policy a person
attached to a planned role) stays blocked. The hash ties the list to the plan body that `diff` wrote, so a
list cannot be moved onto another plan without the mismatch being found.
"""

from __future__ import annotations

import hashlib

from .diff import atoms, diff_plans
from .errors import InputError, PolicyError
from .plan import dumps

BODY_KEYS_EXCLUDED = ("mode", "removal")


def body_hash(plan: dict) -> str:
    body = {k: v for k, v in plan.items() if k not in BODY_KEYS_EXCLUDED}
    return hashlib.sha256(dumps(body).encode("utf-8")).hexdigest()


def refuse_other_deployment(old: dict, new: dict) -> None:
    """A removal list must come from an earlier plan of the same deployment: its `delete-role` entries name roles to delete."""
    different = [
        label
        for label, a, b in (
            ("account", old["generatedFrom"].get("account"), new["generatedFrom"].get("account")),
            ("partition", old["generatedFrom"].get("partition"), new["generatedFrom"].get("partition")),
            ("region", old["generatedFrom"].get("region"), new["generatedFrom"].get("region")),
            ("name prefix", old["options"].get("namePrefix"), new["options"].get("namePrefix")),
            ("name suffix", old["options"].get("nameSuffix"), new["options"].get("nameSuffix")),
            ("role path", old["options"].get("rolePath"), new["options"].get("rolePath")),
            ("stack names", sorted(s.get("name") for s in old["generatedFrom"].get("stacks", [])), sorted(s.get("name") for s in new["generatedFrom"].get("stacks", []))),
        )
        if a != b
    ]
    if different:
        raise PolicyError(
            f"refused: the old plan is not from the same deployment as the new one ({', '.join(different)} differ), so a removal plan from it could delete roles of another stack. Nothing was written"
        )


def removal_entries(old: dict, new: dict, result: dict) -> list[dict]:
    entries = [{"role": r["name"], "kind": "delete-role", "detail": ""} for r in result["removed"]]
    old_roles = {r["path"]: r for r in old["roles"]}
    new_roles = {r["path"]: r for r in new["roles"]}
    for path in sorted(set(old_roles) & set(new_roles)):
        before, after = old_roles[path], new_roles[path]
        if before["name"] != after["name"]:
            continue  # a rename is a removal of the old role, listed above
        name = after["name"]
        if before["trust"] != after["trust"]:
            entries.append({"role": name, "kind": "update-trust", "detail": ""})
        for arn in sorted(set(before["managedPolicyArns"]) - set(after["managedPolicyArns"])):
            entries.append({"role": name, "kind": "detach", "detail": arn})
        if atoms(before["statements"]) - atoms(after["statements"]):
            entries.append({"role": name, "kind": "put-inline", "detail": ""})
            entries.append({"role": name, "kind": "update-policy", "detail": ""})
        for policy in sorted(set(before.get("inline") or {}) - set(after.get("inline") or {})):
            entries.append({"role": name, "kind": "delete-inline", "detail": policy})
    old_boundary = old["options"].get("permissionsBoundary", "")
    if old_boundary and old_boundary != new["options"].get("permissionsBoundary", ""):
        entries.append({"role": "*", "kind": "remove-boundary", "detail": ""})
        entries.append({"role": "*", "kind": "boundary", "detail": ""})
    return sorted(entries, key=lambda e: (e["role"], e["kind"], e["detail"]))


def make_removal_plan(old: dict, new: dict, result: dict, old_text_sha: str, extra_old: list[dict] | None = None) -> dict:
    """The removal list is the union over every old plan applied since the last removal pass."""
    entries = removal_entries(old, new, result)
    for other in extra_old or []:
        entries += removal_entries(other, new, diff_plans(other, new))
    unique = {(e["role"], e["kind"], e["detail"]): e for e in entries}
    marked = dict(new, mode="removal")
    marked["removal"] = {
        "basePlanSha256": old_text_sha,
        "diffExitCode": result["exitCode"],
        "finalizeReversalOnly": bool(result.get("finalizeReversalOnly")),
        "planBodySha256": body_hash(new),
        "removals": [unique[k] for k in sorted(unique)],
    }
    return marked


def read_removal(plan: dict) -> dict | None:
    """The validated removal section of a removal plan, or None for an ordinary plan."""
    if plan.get("mode") != "removal":
        return None
    info = plan.get("removal")
    entries = info.get("removals") if isinstance(info, dict) else None
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("role", "kind", "detail")) for e in entries
    ):
        raise InputError("the removal plan has no valid removal list; write it again with `diff --removal-plan`")
    if info.get("planBodySha256") != body_hash(plan):
        raise InputError("the removal list does not belong to this plan body (the plan was edited after `diff`); write it again with `diff --removal-plan`")
    return info


def is_listed(info: dict, role: str, kind: str, detail: str) -> bool:
    """Whether a removal change is named in the removal list."""
    for e in info["removals"]:
        if e["kind"] != kind or e["role"] not in (role, "*"):
            continue
        if kind in ("detach", "delete-inline") and e["detail"] != detail:
            continue
        return True
    return False
