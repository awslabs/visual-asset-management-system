"""Desired state of a plan role, live state of the IAM role, and the changes between them.

`apply` executes the additive changes (and, only on a removal plan with `--allow-removal`, the removals);
`audit` reports every change as drift. Both use `compare`, so what apply writes is what audit accepts.
The trust guard checks the document of every trust write immediately before it is sent.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from .aws import is_missing, paged
from .canon import canonical, compact_json, same_doc
from .diff import atoms
from .errors import InputError, TrustGuardError
from .trust import COGNITO_AUDIENCE_KEYS, PLACEHOLDER_RE, trust_problems

MAX_POLICY_VERSIONS = 5
# Every role the tool creates carries this tag, so a role that merely has a predictable name is not adopted or deleted by accident.
OWNER_TAG_KEY = "vams-iam-roles-owner"


# The other stacks VAMS puts next to the core stack `<name>-core-<base>`: `<name>-<kind>-<base>`, and
# `<name>-xregion-<base>-<Region>` for a cross-Region bucket notification stack (infra/bin/infra.ts, infra/lib/*-stack.ts).
DEPLOYMENT_STACK_KINDS = ("origin-verify", "waf", "waf-regional")
CROSS_REGION_STACK_KIND = "xregion"


def _is_core_like(name: str) -> bool:
    return "-core-" in name or name.startswith("vams-core")


def _core_of(name: str, others: list[str]) -> bool:
    """Whether `name` reads as `<name>-core-<base>` for a split that makes every other stack one of that deployment's."""
    start = 0
    while (cut := name.find("-core-", start)) > 0:
        prefix, base = name[:cut], name[cut + len("-core-"):]
        if all(
            other in {f"{prefix}-{kind}-{base}" for kind in DEPLOYMENT_STACK_KINDS}
            or (other.startswith(f"{prefix}-{CROSS_REGION_STACK_KIND}-{base}-") and len(other) > len(f"{prefix}-{CROSS_REGION_STACK_KIND}-{base}-"))
            for other in others
        ):
            return True
        start = cut + 1
    return False


def deployment_stack(plan: dict) -> str:
    """The stack that names the deployment: the core stack (the one `inspect` reports first), else the first stack name.

    Every plan of one deployment holds it (the unmapped, mapped, finalized and narrowed plans, and a plan made after a
    switch that adds or removes another stack), and two deployments in one account never share it. Refused: a plan that
    lists more than one core stack (a VAMS deployment has one, and the other stacks it lists are named after it; several
    names that contain `-core-` are accepted only when exactly one of them is the core stack of all the others), a plan
    whose roles are in a stack it does not list, and a plan whose core stack holds none of its roles. A plan whose stack
    list and role paths were both rewritten to another deployment's is not told apart here; the review file lists the
    stacks.
    """
    names = sorted(str(s.get("name", "")) for s in plan["generatedFrom"].get("stacks", []) if isinstance(s, dict))
    holding = {str(r.get("path", "")).split("/", 1)[0] for r in plan.get("roles", []) if isinstance(r, dict)}
    unlisted = sorted(holding - set(names))
    if unlisted:
        raise InputError(f"the plan's roles are in stack(s) the plan does not list ({', '.join(unlisted)}); plan again from the synth of this deployment")
    core = [name for name in names if _is_core_like(name)]
    if not core:
        return names[0] if names else ""
    if len(core) == 1:
        found = core
    else:
        found = [name for name in names if _core_of(name, [other for other in names if other != name])]
        if len(found) != 1:
            raise InputError(f"the plan lists more than one core stack ({', '.join(core)}): a VAMS deployment has one; plan again from the synth of this deployment")
    if holding and found[0] not in holding:
        raise InputError(f"the plan's core stack {found[0]} holds none of its roles; plan again from the synth of this deployment")
    return found[0]


def owner_tag_value(plan: dict) -> str:
    """Names the deployment a role belongs to: account, partition, name prefix and core stack name, hashed (no new information in IAM)."""
    generated = plan["generatedFrom"]
    text = f"{generated['account']}:{generated['partition']}:{plan['options'].get('namePrefix', '')}:{deployment_stack(plan)}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


@dataclass
class Desired:
    name: str
    path: str
    trust: dict
    tags: dict
    boundary: str
    managed: list
    inline: dict
    customer: dict
    customer_arns: dict = field(default_factory=dict)

    @property
    def attached(self) -> set:
        return set(self.managed) | set(self.customer_arns.values())


@dataclass
class Live:
    trust: dict
    tags: dict
    boundary: str
    attached: set
    inline: dict
    customer: dict  # policy name -> (document, version count); absent when the policy does not exist


@dataclass
class Change:
    role: str
    kind: str
    detail: str
    removal: bool = False
    data: Any = None
    doc: Any = None  # the document to write when it is not the planned one (the additive union of a gain-and-loss change)

    def as_dict(self) -> dict:
        return {"role": self.role, "kind": self.kind, "detail": self.detail, "removal": self.removal}


def desired_roles(plan: dict, account: str, partition: str) -> list[Desired]:
    options = plan["options"]
    out = []
    for role in plan["roles"]:
        customer = role.get("customerPolicies") or {}
        out.append(
            Desired(
                name=role["name"],
                path=role["path"],
                trust=role["trust"],
                # The plan's tags, the role's own (the run-time bucket access tags, #1735) and the owner tag.
                tags={**dict(options.get("tags") or {}), **dict(role.get("tags") or {}), OWNER_TAG_KEY: owner_tag_value(plan)},
                boundary=options.get("permissionsBoundary") or "",
                managed=sorted(role["managedPolicyArns"]),
                inline=dict(role.get("inline") or {}),
                customer=dict(customer),
                customer_arns={name: f"arn:{partition}:iam::{account}:policy/{name}" for name in customer},
            )
        )
    return out


def _statements(doc: Any) -> list:
    statements = doc.get("Statement", []) if isinstance(doc, dict) else doc
    return [statements] if isinstance(statements, dict) else list(statements)


def _shrinks(live_doc: Any, desired_doc: Any) -> bool:
    """True when the live document grants something the desired one does not (replacing it removes a permission)."""
    return not atoms(_statements(live_doc)) <= atoms(_statements(desired_doc))


def union_document(live_doc: Any, desired_doc: Any) -> dict:
    """The live statements plus every planned statement the live document lacks: gains a permission, loses none."""
    have = {json.dumps(s, sort_keys=True) for s in canonical(live_doc)["Statement"]}
    live_statements = _statements(live_doc)
    added = [s for s in _statements(desired_doc) if json.dumps(canonical({"Statement": [s]})["Statement"][0], sort_keys=True) not in have]
    return {"Version": desired_doc.get("Version", "2012-10-17"), "Statement": live_statements + added}


def _policy_changes(role: str, kind: str, label: str, have: Any, want: Any, data: Any, forced_removal: bool) -> list[Change]:
    """One additive change when the planned document only gains; otherwise the union (if it gains) plus a removal change."""
    if same_doc(have, want):
        return []
    if not _shrinks(have, want):
        return [Change(role, kind, label, removal=forced_removal, data=data)]
    out: list[Change] = []
    union = union_document(have, want)
    if not same_doc(union, have):
        out.append(Change(role, kind, label, removal=forced_removal, data=data, doc=union))
    out.append(Change(role, kind, label, removal=True, data=data))
    return out


def audiences(doc: Any) -> list[str]:
    """Every literal Cognito audience value of a trust document."""
    found: list[str] = []
    for statement in _statements(doc):
        for pairs in (statement.get("Condition") or {}).values():
            for key, value in pairs.items():
                if key in COGNITO_AUDIENCE_KEYS:
                    found.extend(v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str))
    return found


def verified_audiences(doc: Any, verify: Callable[[str], bool] | None) -> tuple:
    """The audiences of `doc` that are real identity pools of this account (looked up, never trusted)."""
    if verify is None:
        return ()
    return tuple(sorted({a for a in audiences(doc) if not PLACEHOLDER_RE.match(a) and verify(a)}))


def adopt_narrowing(desired_trust: dict, live_trust: dict, verify: Callable[[str], bool] | None) -> dict:
    """Desired trust with each placeholder audience replaced by the live value when that is a verified pool.

    A role narrowed after the first deploy then compares equal to its plan. Only a placeholder is replaced and
    only by a looked-up pool of this account, so this never widens a document.
    """
    live_values = verified_audiences(live_trust, verify)
    if len(live_values) != 1:
        return desired_trust
    pool = live_values[0]

    def walk(value: Any, key: str | None = None) -> Any:
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, key) for v in value]
        if key in COGNITO_AUDIENCE_KEYS and isinstance(value, str) and PLACEHOLDER_RE.match(value):
            return pool
        return value

    return walk(desired_trust)


def read_live(iam: Any, desired: Desired) -> Live | None:
    try:
        role = iam.get_role(RoleName=desired.name)["Role"]
    except Exception as error:
        if is_missing(error):
            return None
        raise
    tags = {t["Key"]: t["Value"] for t in paged(iam, "list_role_tags", "Tags", RoleName=desired.name)}
    attached = {p["PolicyArn"] for p in paged(iam, "list_attached_role_policies", "AttachedPolicies", RoleName=desired.name)}
    inline = {}
    for policy_name in paged(iam, "list_role_policies", "PolicyNames", RoleName=desired.name):
        inline[policy_name] = iam.get_role_policy(RoleName=desired.name, PolicyName=policy_name)["PolicyDocument"]
    customer = {}
    for policy_name, arn in desired.customer_arns.items():
        try:
            policy = iam.get_policy(PolicyArn=arn)["Policy"]
            document = iam.get_policy_version(PolicyArn=arn, VersionId=policy["DefaultVersionId"])["PolicyVersion"]["Document"]
            versions = len(iam.list_policy_versions(PolicyArn=arn).get("Versions", []))
        except Exception as error:
            if is_missing(error):
                continue
            raise
        customer[policy_name] = (document, versions)
    return Live(
        trust=role["AssumeRolePolicyDocument"],
        tags=tags,
        boundary=(role.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn", ""),
        attached=attached,
        inline=inline,
        customer=customer,
    )


def compare(desired: Desired, live: Live | None, verify: Callable[[str], bool] | None = None, max_versions: int = MAX_POLICY_VERSIONS) -> list[Change]:
    name = desired.name
    changes: list[Change] = []
    if live is None:
        changes.append(Change(name, "create-role", desired.path))
        live = Live(trust=desired.trust, tags=dict(desired.tags), boundary=desired.boundary, attached=set(), inline={}, customer={})
    else:
        wanted_trust = adopt_narrowing(desired.trust, live.trust, verify)
        if not same_doc(wanted_trust, live.trust):
            live_statements = {json.dumps(s, sort_keys=True) for s in canonical(live.trust)["Statement"]}
            wanted_statements = {json.dumps(s, sort_keys=True) for s in canonical(wanted_trust)["Statement"]}
            changes.append(Change(name, "update-trust", "trust document differs", removal=not live_statements <= wanted_statements, data=wanted_trust))
        for key, value in sorted(desired.tags.items()):
            if live.tags.get(key) != value:
                changes.append(Change(name, "tag", key, data=(key, value)))
        if desired.boundary != live.boundary:
            if desired.boundary:
                changes.append(Change(name, "boundary", "set the permissions boundary", removal=bool(live.boundary)))
            else:
                changes.append(Change(name, "remove-boundary", "the live role has a permissions boundary the plan does not", removal=True))
    for policy_name, document in sorted(desired.customer.items()):
        arn = desired.customer_arns[policy_name]
        have = live.customer.get(policy_name)
        if have is None:
            changes.append(Change(name, "create-policy", policy_name, data=(policy_name, arn)))
        else:
            changes += _policy_changes(name, "update-policy", policy_name, have[0], document, (policy_name, arn), have[1] >= max_versions)
    for arn in sorted(desired.attached - live.attached):
        changes.append(Change(name, "attach", arn, data=arn))
    for arn in sorted(live.attached - desired.attached):
        changes.append(Change(name, "detach", arn, removal=True, data=arn))
    for policy_name, document in sorted(desired.inline.items()):
        have_doc = live.inline.get(policy_name)
        if have_doc is None:
            changes.append(Change(name, "put-inline", policy_name, data=policy_name))
        else:
            changes += _policy_changes(name, "put-inline", policy_name, have_doc, document, policy_name, False)
    for policy_name in sorted(set(live.inline) - set(desired.inline)):
        changes.append(Change(name, "delete-inline", policy_name, removal=True, data=policy_name))
    return changes


def trust_audit(doc: Any, account: str, partition: str, verify: Callable[[str], bool] | None) -> list[str]:
    return trust_problems(doc, account, partition, verified_audiences(doc, verify))


def guarded_trust(doc: Any, account: str, partition: str, verify: Callable[[str], bool] | None) -> str:
    """The compact JSON of a trust document that passed the guard; raises TrustGuardError before anything is sent."""
    problems = trust_audit(doc, account, partition, verify)
    if problems:
        raise TrustGuardError("trust guard refused the document that would be sent: " + "; ".join(problems))
    return compact_json(doc)


def execute(iam: Any, desired: Desired, change: Change, account: str, partition: str, verify: Callable[[str], bool] | None) -> None:
    name = desired.name
    kind = change.kind
    if kind == "create-role":
        body = guarded_trust(desired.trust, account, partition, verify)
        tags = [{"Key": k, "Value": v} for k, v in sorted(desired.tags.items())]
        args: dict = {"RoleName": name, "Path": "/", "AssumeRolePolicyDocument": body, "Tags": tags, "Description": "Pre-created VAMS role"}
        if desired.boundary:
            args["PermissionsBoundary"] = desired.boundary
        iam.create_role(**args)
    elif kind == "update-trust":
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=guarded_trust(change.data, account, partition, verify))
    elif kind == "tag":
        iam.tag_role(RoleName=name, Tags=[{"Key": change.data[0], "Value": change.data[1]}])
    elif kind == "boundary":
        iam.put_role_permissions_boundary(RoleName=name, PermissionsBoundary=desired.boundary)
    elif kind == "remove-boundary":
        iam.delete_role_permissions_boundary(RoleName=name)
    elif kind == "create-policy":
        policy_name, _arn = change.data
        iam.create_policy(PolicyName=policy_name, Path="/", PolicyDocument=compact_json(desired.customer[policy_name]))
    elif kind == "update-policy":
        policy_name, arn = change.data
        versions = iam.list_policy_versions(PolicyArn=arn).get("Versions", [])
        if len(versions) >= MAX_POLICY_VERSIONS:  # the service limit is five; pruning is a removal change
            oldest = sorted((v for v in versions if not v.get("IsDefaultVersion")), key=lambda v: v["CreateDate"])[0]
            iam.delete_policy_version(PolicyArn=arn, VersionId=oldest["VersionId"])
        iam.create_policy_version(PolicyArn=arn, PolicyDocument=compact_json(change.doc or desired.customer[policy_name]), SetAsDefault=True)
    elif kind == "attach":
        iam.attach_role_policy(RoleName=name, PolicyArn=change.data)
    elif kind == "detach":
        iam.detach_role_policy(RoleName=name, PolicyArn=change.data)
    elif kind == "put-inline":
        iam.put_role_policy(RoleName=name, PolicyName=change.data, PolicyDocument=compact_json(change.doc or desired.inline[change.data]))
    elif kind == "delete-inline":
        iam.delete_role_policy(RoleName=name, PolicyName=change.data)
    else:  # pragma: no cover - every kind compare() produces is handled above
        raise ValueError(kind)
