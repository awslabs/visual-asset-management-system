"""Offline syntax check of the IAM documents a plan will write (no AWS call).

`apply` must not discover a malformed document at `PutRolePolicy` after it has already created roles. These checks
refuse what IAM refuses for form: version, element names, effect, action names, resource ARN shape for the plan's
partition, and the IAM resource types that need a name. They are a subset of what IAM checks (IAM Access Analyzer
in `validate` covers the rest), so a document that passes can still be refused by IAM, but the known failure of the
live proof (`arn:<partition>:iam::<account>:role` with no role name) cannot reach the first write.
"""

from __future__ import annotations

import re

VERSIONS = ("2012-10-17", "2008-10-17")
IDENTITY_STATEMENT_KEYS = {"Sid", "Effect", "Action", "NotAction", "Resource", "NotResource", "Condition"}
TRUST_STATEMENT_KEYS = {"Sid", "Effect", "Action", "NotAction", "Principal", "NotPrincipal", "Condition"}
ACTION_RE = re.compile(r"^(\*|[A-Za-z0-9-]+:[A-Za-z0-9*?_]+)$")
SID_RE = re.compile(r"^[A-Za-z0-9]*$")
# IAM resource types whose ARN needs a name after the slash (`role/<name>`); `root` and `mfa` have their own forms.
IAM_NAMED_TYPES = ("role", "user", "group", "policy", "instance-profile", "server-certificate", "oidc-provider", "saml-provider", "mfa", "u2f", "sms-mfa")
IAM_RESOURCE_RE = re.compile(rf"^(?:{'|'.join(IAM_NAMED_TYPES)})/.+$|^root$|^\*$")
SERVICE_RE = re.compile(r"^[a-z0-9-*?]+$")


def _list(value) -> list:
    return value if isinstance(value, list) else [value]


def _arn_problem(value: str, partition: str) -> str | None:
    if value == "*":
        return None
    parts = value.split(":", 5)
    if len(parts) < 6 or parts[0] != "arn":
        return f"resource {value!r} is neither * nor an ARN"
    if parts[1] != partition:
        return f"resource ARN {value!r} is not in partition {partition}"
    if not SERVICE_RE.fullmatch(parts[2]):
        return f"resource ARN {value!r} has an invalid service"
    if not parts[5]:
        return f"resource ARN {value!r} has an empty resource part"
    if parts[2] == "iam" and not IAM_RESOURCE_RE.fullmatch(parts[5]):
        return f"IAM resource ARN {value!r} has no resource name after the type (for example role/<name>); the role it names is not known yet"
    return None


def identity_document_problems(doc, partition: str) -> list[str]:
    """Problems of an identity policy document (statement-indexed text, no policy body)."""
    problems: list[str] = []
    if not isinstance(doc, dict):
        return ["document is not an object"]
    if doc.get("Version", "2012-10-17") not in VERSIONS:
        problems.append(f"unsupported Version {doc.get('Version')!r}")
    statements = doc.get("Statement")
    statements = [statements] if isinstance(statements, dict) else statements
    if not isinstance(statements, list) or not statements:
        return problems + ["document has no statement"]
    sids: set = set()
    for index, stmt in enumerate(statements):
        tag = f"statement {index}"
        if not isinstance(stmt, dict):
            problems.append(f"{tag}: not an object")
            continue
        unknown = sorted(set(stmt) - IDENTITY_STATEMENT_KEYS)
        if unknown:
            problems.append(f"{tag}: unknown element {', '.join(unknown)}")
        if stmt.get("Effect") not in ("Allow", "Deny"):
            problems.append(f"{tag}: Effect must be Allow or Deny")
        if ("Action" in stmt) == ("NotAction" in stmt):
            problems.append(f"{tag}: needs exactly one of Action and NotAction")
        if ("Resource" in stmt) == ("NotResource" in stmt):
            problems.append(f"{tag}: needs exactly one of Resource and NotResource")
        sid = stmt.get("Sid")
        if sid is not None:
            if not isinstance(sid, str) or not SID_RE.fullmatch(sid):
                problems.append(f"{tag}: Sid must be letters and digits")
            elif sid in sids:
                problems.append(f"{tag}: Sid {sid} is used twice")
            else:
                sids.add(sid)
        for key in ("Action", "NotAction"):
            for action in _list(stmt.get(key, [])):
                if not isinstance(action, str) or not ACTION_RE.fullmatch(action):
                    problems.append(f"{tag}: invalid action name {action!r}")
        for key in ("Resource", "NotResource"):
            for resource in _list(stmt.get(key, [])):
                if not isinstance(resource, str):
                    problems.append(f"{tag}: {key} value is not a string")
                    continue
                found = _arn_problem(resource, partition)
                if found:
                    problems.append(f"{tag}: {found}")
        condition = stmt.get("Condition")
        if condition is not None and (not isinstance(condition, dict) or not all(isinstance(v, dict) for v in condition.values())):
            problems.append(f"{tag}: Condition must be an object of operator objects")
    return problems


def trust_document_problems(doc) -> list[str]:
    """Form problems of a role trust document; who may assume the role is decided by the trust guard."""
    problems: list[str] = []
    if not isinstance(doc, dict):
        return ["trust document is not an object"]
    if doc.get("Version", "2012-10-17") not in VERSIONS:
        problems.append(f"unsupported Version {doc.get('Version')!r}")
    statements = doc.get("Statement")
    statements = [statements] if isinstance(statements, dict) else statements
    if not isinstance(statements, list) or not statements:
        return problems + ["trust document has no statement"]
    for index, stmt in enumerate(statements):
        tag = f"trust statement {index}"
        if not isinstance(stmt, dict):
            problems.append(f"{tag}: not an object")
            continue
        unknown = sorted(set(stmt) - TRUST_STATEMENT_KEYS)
        if unknown:
            problems.append(f"{tag}: unknown element {', '.join(unknown)} (a trust document takes no Resource)")
        if stmt.get("Effect") not in ("Allow", "Deny"):
            problems.append(f"{tag}: Effect must be Allow or Deny")
        for action in _list(stmt.get("Action", [])):
            if not isinstance(action, str) or not re.fullmatch(r"sts:[A-Za-z]+", action):
                problems.append(f"{tag}: trust Action must be an sts action, found {action!r}")
        if "Action" not in stmt and "NotAction" not in stmt:
            problems.append(f"{tag}: no Action")
    return problems


def plan_syntax_problems(plan: dict) -> list[tuple[str, str]]:
    """(role name, problem) for every inline policy, customer-managed policy and trust document of the plan."""
    partition = plan["generatedFrom"]["partition"]
    out: list[tuple[str, str]] = []
    for role in plan["roles"]:
        name = role["name"]
        out += [(name, f"trust: {p}") for p in trust_document_problems(role.get("trust"))]
        for label, docs in (("inline policy", role.get("inline") or {}), ("customer-managed policy", role.get("customerPolicies") or {})):
            for policy_name, doc in sorted(docs.items()):
                out += [(name, f"{label} {policy_name}: {p}") for p in identity_document_problems(doc, partition)]
    return out
