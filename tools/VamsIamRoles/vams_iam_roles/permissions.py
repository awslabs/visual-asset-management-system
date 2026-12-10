"""Permission rules for what `apply` is about to write (no AWS call).

The trust guard protects who may assume a role. These rules protect what a role may do, so a plan that was edited
after review cannot attach an administrator policy or grant `*`. They are deliberately narrow: they refuse what no
VAMS role needs, and they are listed in the README.

Allowed managed policies: an AWS-managed policy under the `service-role/` path (the execution-role policies VAMS
attaches), or a customer-managed policy of the plan's own account. Refused whatever the path: AdministratorAccess,
PowerUserAccess, IAMFullAccess and any policy whose name ends in `FullAccess`.

Refused statements (Effect Allow): an Action of `*` or `*:*`, `iam:*`, `sts:*`, `NotAction`, and the IAM actions that
change who can do what (attach or put a policy, set a policy version, update a trust, create credentials) on any resource.

Reviewed or refused: an action with a wildcard (`s3:*`, `s3:Get*`) on `Resource: "*"` is a review finding. `apply` refuses it
unless the plan lists the statement's hash under `reviewedAllow`, which a person adds after reading the statement (the refusal
message prints the hash). `iam:PassRole` on `Resource: "*"` is always refused: scope it to the role ARNs. A wildcard action on
a scoped resource (for example `aoss:*` on the collections of the account) is not a finding.
"""

from __future__ import annotations

import hashlib
import json
import re

from .canon import canonical
from .resolver import statement_findings

DENIED_MANAGED_NAMES = re.compile(r"^(AdministratorAccess|PowerUserAccess|IAMFullAccess|.*FullAccess)$")
ESCALATION_ACTIONS = frozenset(
    action.lower()
    for action in (
        "iam:AttachRolePolicy",
        "iam:AttachUserPolicy",
        "iam:AttachGroupPolicy",
        "iam:PutRolePolicy",
        "iam:PutUserPolicy",
        "iam:PutGroupPolicy",
        "iam:CreatePolicyVersion",
        "iam:SetDefaultPolicyVersion",
        "iam:UpdateAssumeRolePolicy",
        "iam:CreateAccessKey",
        "iam:CreateLoginProfile",
        "iam:UpdateLoginProfile",
        "iam:AddUserToGroup",
    )
)
WILDCARD_ACTIONS = frozenset({"*", "*:*", "iam:*", "sts:*"})


def reviewed_allow(plan: dict) -> frozenset:
    """The statement hashes a person reviewed (`reviewedAllow` in the plan); a malformed list reviews nothing."""
    raw = plan.get("reviewedAllow")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(h for h in raw if isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h))


def managed_policy_problem(arn: str, account: str, partition: str) -> str | None:
    match = re.fullmatch(rf"arn:{re.escape(partition)}:iam::(aws|{account}):policy/(.+)", arn if isinstance(arn, str) else "")
    if not match:
        return f"managed policy {arn!r} is outside partition {partition} and account {account}"
    owner, path_and_name = match.groups()
    name = path_and_name.rsplit("/", 1)[-1]
    if DENIED_MANAGED_NAMES.match(name):
        return f"managed policy {name} is refused (broad access)"
    if owner == "aws" and not path_and_name.startswith("service-role/"):
        return f"AWS-managed policy {name} is not under service-role/ and is not on the allow rule"
    return None


def statement_hash(statement: dict) -> str:
    """SHA-256 of the canonical form of one statement: what `reviewedAllow` lists."""
    form = canonical({"Statement": [statement]})["Statement"][0]
    return hashlib.sha256(json.dumps(form, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _list(value) -> list:
    return value if isinstance(value, list) else [value]


def statement_problems(statements: list, reviewed: frozenset = frozenset()) -> list[str]:
    problems: list[str] = []
    for index, statement in enumerate(statements):
        if not isinstance(statement, dict) or statement.get("Effect") != "Allow":
            continue
        if "NotAction" in statement:
            problems.append(f"statement {index}: Allow with NotAction")
            continue
        actions = statement.get("Action", [])
        for action in actions if isinstance(actions, list) else [actions]:
            lowered = str(action).lower()
            if lowered in WILDCARD_ACTIONS:
                problems.append(f"statement {index}: Allow with Action {action}")
            elif lowered in ESCALATION_ACTIONS:
                problems.append(f"statement {index}: Allow with {action}, which changes who can do what")
        on_everything = "*" in _list(statement.get("Resource", []))
        if on_everything and "iam:passrole" in [str(a).lower() for a in _list(actions)]:
            problems.append(f"statement {index}: Allow with iam:PassRole on Resource *; scope it to the role ARNs")
        elif on_everything and any("*" in str(a) and str(a).lower() not in WILDCARD_ACTIONS for a in _list(actions)):
            digest = statement_hash(statement)
            if digest not in reviewed:
                problems.append(f"statement {index}: wildcard action on Resource * needs review; add its hash {digest} to the plan's reviewedAllow after reading it")
    for finding in statement_findings([s for s in statements if isinstance(s, dict)]):
        if finding.severity == "error":
            problems.append(f"statement {finding.statement}: {finding.kind}")
    return problems


def role_permission_problems(role: dict, account: str, partition: str, reviewed: frozenset = frozenset()) -> list[str]:
    name = role["name"]
    out = [f"{name}: {p}" for p in (managed_policy_problem(a, account, partition) for a in role["managedPolicyArns"]) if p]
    documents = list((role.get("inline") or {}).values()) + list((role.get("customerPolicies") or {}).values())
    for doc in documents:
        statements = doc.get("Statement", [])
        out += [f"{name}: {p}" for p in statement_problems([statements] if isinstance(statements, dict) else statements, reviewed)]
    return out
