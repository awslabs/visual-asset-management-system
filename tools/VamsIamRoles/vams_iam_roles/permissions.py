"""Permission rules for what `apply` is about to write (no AWS call).

The trust guard protects who may assume a role. These rules protect what a role may do, so a plan that was edited
after review cannot attach an administrator policy or grant `*`. They are deliberately narrow: they refuse what no
VAMS role needs, and they are listed in the README.

Allowed managed policies: an AWS-managed policy under the `service-role/` path (the execution-role policies VAMS
attaches), an AWS-managed policy on `ALLOWED_AWS_MANAGED` (the policies VAMS constructs attach outside `service-role/`),
a policy the plan lists under `allowedManagedPolicies` (a reviewed exception, recorded by
`validate --approve --allow-managed-policy ARN` and covered by the plan hash), or a customer-managed policy of the plan's
own account. Refused whatever the path and whatever the plan lists: AdministratorAccess (and its variants), PowerUserAccess,
IAMFullAccess and any policy whose name ends in `FullAccess` (which includes the IAM, Organizations and STS-wide ones).

Refused statements (Effect Allow): an Action of `*` or `*:*`, `iam:*`, `sts:*`, `NotAction`, and the IAM actions that
change who can do what (attach or put a policy, set a policy version, update a trust, create a role, user or policy, put or delete a permissions boundary, create credentials) on any resource, including a wildcard action that covers one of them (`iam:Attach*`, `iam:Put*`), and `sts:AssumeRole` or `iam:PassRole` on every role of an account.

Reviewed or refused: an action with a wildcard (`s3:*`, `s3:Get*`) on `Resource: "*"` is a review finding. `apply` refuses it
unless the plan lists the statement's hash under `reviewedAllow`, which a person adds after reading the statement (the refusal
message prints the hash). `iam:PassRole` on `Resource: "*"` is always refused: scope it to the role ARNs. A wildcard action on
a scoped resource (for example `aoss:*` on the collections of the account) is not a finding.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re

from .canon import canonical
from .resolver import statement_findings

DENIED_MANAGED_NAMES = re.compile(r"^(AdministratorAccess.*|PowerUserAccess|IAMFullAccess|.*FullAccess)$")
# AWS-managed policies outside `service-role/` that VAMS constructs attach (found with
# `grep -rn "fromAwsManagedPolicyName" infra/lib`; a test keeps this table equal to the source). Name -> why VAMS attaches it.
ALLOWED_AWS_MANAGED = {
    "AWSXrayWriteOnlyAccess": "X-Ray tracing of Lambda functions (Splat Toolbox, Miris, coordinate transform, CAD STEP agent, Image to 3D)",
    "AmazonEC2ContainerRegistryReadOnly": "image pull by the RapidPipeline EKS node role",
    "AmazonEC2ContainerRegistryPullOnly": "image pull by the RapidPipeline EKS roles",
    "AmazonEKSClusterPolicy": "RapidPipeline EKS control-plane role",
    "AmazonEKSWorkerNodePolicy": "RapidPipeline EKS node role",
    "AmazonEKS_CNI_Policy": "RapidPipeline EKS node role",
    "AmazonSSMManagedInstanceCore": "EC2 Image Builder build instance of the workstation AMI",
    "EC2InstanceProfileForImageBuilder": "EC2 Image Builder build instance of the workstation AMI",
}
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
        "iam:CreateRole",
        "iam:UpdateRole",
        "iam:CreateUser",
        "iam:CreatePolicy",
        "iam:PutRolePermissionsBoundary",
        "iam:DeleteRolePermissionsBoundary",
        "iam:PutUserPermissionsBoundary",
        "iam:DeleteUserPermissionsBoundary",
    )
)
WILDCARD_ACTIONS = frozenset({"*", "*:*", "iam:*", "sts:*"})


def _expands_to_escalation(action: str) -> str | None:
    """The first escalation action that a wildcard action (`iam:Attach*`, `iam:Put*`, `iam:*Role*`) also grants."""
    if "*" not in action and "?" not in action:
        return None
    return next((name for name in sorted(ESCALATION_ACTIONS) if fnmatch.fnmatchcase(name, action.lower())), None)


def _glob(pattern: str, text: str) -> bool:
    """IAM pattern match: `*` and `?` only (fnmatch would also read `[...]` as a character class)."""
    return re.fullmatch("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern), text, re.DOTALL) is not None


# arn:<partition>:iam::<account>:role/<literal path and name>, the name optionally ending in one `*` after at least one literal character
_NAMED_OR_PREFIXED_ROLE = re.compile(r"arn:[^:*?]+:iam::[^:*?]+:role/[^*?]*[^*?/]\*?")


def _covers_every_role(resource) -> bool:
    """True for a resource that matches a role the plan does not name (`*`, `arn:...:role/*`, `role/?*`, `<account>:*`, `arn:aws:*`).

    The pattern is matched as an IAM glob against role ARNs of a name no plan uses, with and without a path.
    The partition and account of the probe are the pattern's own when they are literal.
    """
    if not isinstance(resource, str):
        return False
    if resource == "*" or re.fullmatch(r"arn:[^:]*:iam::[^:]*:role/(.*/)?\*", resource):  # every role, or every role under a path
        return True
    parts = resource.split(":")
    if len(parts) > 4 and re.search(r"[*?]", parts[4]):  # an account wildcard reaches roles of other accounts
        return True
    literal = lambda i, default: parts[i] if len(parts) > i and parts[i] and not re.search(r"[*?]", parts[i]) else default  # noqa: E731
    base = f"arn:{literal(1, 'aws')}:iam::{literal(4, '123456789012')}:role/"
    if any(_glob(resource, base + name) for name in ("zz9-outside-the-plan", "zz9/outside/the-plan")):
        return True
    # Probes only prove a match for names that start with the probe name. A wildcard anywhere else (`role/*Admin`, `role/?dmin`,
    # `role/*/vams`, `ro?e/x`) is accepted only as a literal name or a literal prefix with one trailing `*` (`role/vams-prod-*`).
    return re.search(r"[*?]", resource) is not None and not _NAMED_OR_PREFIXED_ROLE.fullmatch(resource)


def has_policy_variable(resource) -> bool:
    """True for a resource string holding `${...}`: IAM substitutes it per request (`${aws:username}`), so the plan does not show what it names.

    The resolver leaves no CDK token or `${AWS::...}` text in a plan (its R8 check refuses it), so any `${` left in a Resource is a variable.
    """
    return isinstance(resource, str) and "${" in resource


def reviewed_allow(plan: dict) -> frozenset:
    """The statement hashes a person reviewed (`reviewedAllow` in the plan); a malformed list reviews nothing."""
    raw = plan.get("reviewedAllow")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(h for h in raw if isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h))


def allowed_managed(plan: dict) -> frozenset:
    """The managed policy ARNs a person accepted for this plan (`allowedManagedPolicies`); a malformed list accepts nothing."""
    raw = plan.get("allowedManagedPolicies")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(a for a in raw if isinstance(a, str))


def managed_policy_problem(arn: str, account: str, partition: str, allowed: frozenset = frozenset()) -> str | None:
    match = re.fullmatch(rf"arn:{re.escape(partition)}:iam::(aws|{account}):policy/(.+)", arn if isinstance(arn, str) else "")
    if not match:
        return f"managed policy {arn!r} is outside partition {partition} and account {account}"
    owner, path_and_name = match.groups()
    name = path_and_name.rsplit("/", 1)[-1]
    if DENIED_MANAGED_NAMES.match(name):
        return f"managed policy {name} is refused (broad access)"
    if owner == "aws" and not path_and_name.startswith("service-role/") and path_and_name not in ALLOWED_AWS_MANAGED and arn not in allowed:
        return (
            f"AWS-managed policy {arn} is not under service-role/ and is not on the tool's allow list; if the role needs it, review it and run "
            f"`validate <plan> --approve --allow-managed-policy {arn}`"
        )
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
        if any(has_policy_variable(r) for r in _list(statement.get("Resource", []))):
            problems.append(f"statement {index}: Allow with a policy variable (${{...}}) in Resource; name the resource instead, a variable makes the scope depend on the caller")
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
            elif _expands_to_escalation(str(action)):
                problems.append(f"statement {index}: Allow with {action}, which includes {_expands_to_escalation(str(action))} and so changes who can do what")
            elif fnmatch.fnmatchcase("sts:assumerole", lowered):
                if any(_covers_every_role(r) for r in _list(statement.get("Resource", []))):
                    problems.append(f"statement {index}: Allow with {action} on every role; scope it to the role ARNs")
        on_everything = "*" in _list(statement.get("Resource", []))
        if any(_covers_every_role(r) for r in _list(statement.get("Resource", []))) and not on_everything and any(fnmatch.fnmatchcase("iam:passrole", str(a).lower()) for a in _list(actions)):
            problems.append(f"statement {index}: Allow with iam:PassRole on every role of an account; scope it to the role ARNs")
        elif on_everything and "iam:passrole" in [str(a).lower() for a in _list(actions)]:
            problems.append(f"statement {index}: Allow with iam:PassRole on Resource *; scope it to the role ARNs")
        elif on_everything and any("*" in str(a) and str(a).lower() not in WILDCARD_ACTIONS for a in _list(actions)):
            digest = statement_hash(statement)
            if digest not in reviewed:
                problems.append(f"statement {index}: wildcard action on Resource * needs review; add its hash {digest} to the plan's reviewedAllow after reading it")
    for finding in statement_findings([s for s in statements if isinstance(s, dict)]):
        if finding.severity == "error":
            problems.append(f"statement {finding.statement}: {finding.kind}")
    return problems


def role_permission_problems(role: dict, account: str, partition: str, reviewed: frozenset = frozenset(), allowed: frozenset = frozenset()) -> list[str]:
    name = role["name"]
    out = [f"{name}: {p}" for p in (managed_policy_problem(a, account, partition, allowed) for a in role["managedPolicyArns"]) if p]
    documents = list((role.get("inline") or {}).values()) + list((role.get("customerPolicies") or {}).values())
    for doc in documents:
        statements = doc.get("Statement", [])
        out += [f"{name}: {p}" for p in statement_problems([statements] if isinstance(statements, dict) else statements, reviewed)]
    return out


def add_allowed_managed(plan: dict, arns: list[str]) -> None:
    """Record reviewed AWS-managed policy ARNs in the plan (`validate --approve --allow-managed-policy`); refuse an ARN that cannot be accepted."""
    from .errors import UsageError

    generated = plan["generatedFrom"]
    partition = generated["partition"]
    attached = {a for role in plan["roles"] for a in role["managedPolicyArns"]}
    accepted = set(allowed_managed(plan))
    for arn in arns:
        match = re.fullmatch(rf"arn:{re.escape(partition)}:iam::aws:policy/(.+)", arn)
        if not match:
            raise UsageError(f"--allow-managed-policy takes an AWS-managed policy ARN of partition {partition} (arn:{partition}:iam::aws:policy/...): {arn!r}")
        if DENIED_MANAGED_NAMES.match(match.group(1).rsplit("/", 1)[-1]):
            raise UsageError(f"{arn} is refused whatever the plan says (administrator-equivalent or FullAccess policy)")
        if arn not in attached:
            raise UsageError(f"{arn} is not attached by any role of this plan")
        accepted.add(arn)
    plan["allowedManagedPolicies"] = sorted(accepted)
