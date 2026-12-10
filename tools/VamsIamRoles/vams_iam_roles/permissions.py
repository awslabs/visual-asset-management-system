"""Permission rules for what `apply` is about to write (no AWS call).

The trust guard protects who may assume a role. These rules protect what a role may do, so a plan that was edited
after review cannot attach an administrator policy or grant `*`. They are deliberately narrow: they refuse what no
VAMS role needs, and they are listed in the README.

Allowed managed policies: an AWS-managed policy under the `service-role/` path (the execution-role policies VAMS
attaches), or a customer-managed policy of the plan's own account. Refused whatever the path: AdministratorAccess,
PowerUserAccess, IAMFullAccess and any policy whose name ends in `FullAccess`.

Refused statements (Effect Allow): an Action of `*` or `*:*`, `iam:*`, `sts:*`, `NotAction`, and the IAM actions that
change who can do what (attach or put a policy, set a policy version, update a trust, create credentials) on any resource.
"""

from __future__ import annotations

import re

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


def statement_problems(statements: list) -> list[str]:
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
    for finding in statement_findings([s for s in statements if isinstance(s, dict)]):
        if finding.severity == "error":
            problems.append(f"statement {finding.statement}: {finding.kind}")
    return problems


def role_permission_problems(role: dict, account: str, partition: str) -> list[str]:
    name = role["name"]
    out = [f"{name}: {p}" for p in (managed_policy_problem(a, account, partition) for a in role["managedPolicyArns"]) if p]
    documents = list((role.get("inline") or {}).values()) + list((role.get("customerPolicies") or {}).values())
    for doc in documents:
        statements = doc.get("Statement", [])
        out += [f"{name}: {p}" for p in statement_problems([statements] if isinstance(statements, dict) else statements)]
    return out
