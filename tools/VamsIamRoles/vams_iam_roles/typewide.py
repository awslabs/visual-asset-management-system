"""Type-wide scopes on sensitive actions: what `validate --approve` and `apply` refuse until a person accepts them.

A type-wide scope is a resource that names every resource of a type in the account and Region (`kms:...:key/*`,
`cognito-idp:...:userpool/<region>_*`, `es:...:domain/*`, `aoss:...:collection/*`, `ecr:...:repository/*`,
`bedrock:...:guardrail/*`, `cloudfront:...:distribution/*`, `wafv2:...:*/webacl/*`). Before the first deploy the plan cannot
name the resource, so it holds the pattern, and `finalize` replaces it by the exact ARN once the stack exists. On an action
that reads secrets, decrypts, or changes configuration or data, the pattern lets the role act on resources that are not
VAMS's: those statements must be accepted with `validate <plan> --approve --accept-type-wide`, which prints each one and
records its SHA-256 in the plan (`acceptedTypeWide`, covered by the plan hash). A statement that changes is no longer accepted.
"""

from __future__ import annotations

import re

from .permissions import _glob as iam_glob
from .permissions import statement_hash
from .resolver import statement_findings

# The services whose type-wide scope reaches data or access that belongs to something else in the account.
SENSITIVE_SERVICES = frozenset({"kms", "cognito-idp", "es", "aoss", "ecr", "bedrock", "cloudfront", "wafv2"})
# Services where only a resource that names no bucket or secret of its own (`arn:aws:s3:::*`, `secret:*`) counts, for any action.
NAMELESS_SCOPE_SERVICES = frozenset({"s3", "secretsmanager"})
# Read-only by name (Describe, List and Get). Everything else, and the Get actions that return content, is sensitive.
_READ_ONLY = re.compile(r"^(describe|list|get)", re.IGNORECASE)


def is_sensitive_action(action: str) -> bool:
    service, _sep, name = action.partition(":")
    if "*" in service or "?" in service:  # `*` or `*:*` reach every service
        if not any(iam_glob(service.lower(), s) for s in SENSITIVE_SERVICES):
            return False
    elif service.lower() not in SENSITIVE_SERVICES:
        return False
    if action.lower() == "ecr:getdownloadurlforlayer":  # returns image content although it is a Get
        return True
    return not _READ_ONLY.match(name)


def pattern_is_type_wide(resource: str) -> bool:
    """True when the ARN pattern names no resource of its own: the name part (after the type word) holds only wildcards and separators.

    `key/*`, `key/???`, `domain/*/*`, `secret:*`, `arn:aws:s3:::*`, and an account field that is a wildcard.
    A pattern with a literal in the name (`bucket-name/*`, `domain/vams-domain/*`) is not.
    """
    if not resource.startswith("arn:"):
        return False
    parts = resource.split(":", 5)
    if len(parts) < 6:
        return True  # `arn:aws:*`: the fields after the partition are wildcard too
    _arn, _partition, service, _region, account, tail = parts
    if re.search(r"[*?]", account):
        return True
    if service != "s3":  # the first segment is the resource type word, except for S3 where it is the bucket
        tail = re.sub(r"^[\w.-]+[:/]", "", tail, count=1) if re.match(r"^[\w.-]+[:/]", tail) else tail
    return re.search(r"[*?]", tail) is not None and re.fullmatch(r"[*?/:]*", tail) is not None


def _list(value) -> list:
    return value if isinstance(value, list) else [value]


def type_wide_statements(role: dict) -> list[dict]:
    """The Allow statements of a role that carry a type-wide resource and at least one sensitive action."""
    statements = role.get("statements") or []
    wide_indexes = {f.statement for f in statement_findings([s for s in statements if isinstance(s, dict)]) if f.kind == "type-wide"}
    fragments = [e["fragment"] for e in role.get("typeWideRefs") or []]
    found = []
    for index, statement in enumerate(statements):
        if not isinstance(statement, dict) or statement.get("Effect") != "Allow":
            continue
        resources = [r for r in _list(statement.get("Resource", [])) if isinstance(r, str)]
        wide = index in wide_indexes or any(f in r for r in resources for f in fragments) or any(pattern_is_type_wide(r) for r in resources)
        actions = [a for a in _list(statement.get("Action", [])) if isinstance(a, str)]
        sensitive = [a for a in actions if is_sensitive_action(a)]
        if any(pattern_is_type_wide(r) for r in resources):
            sensitive += [a for a in actions if a not in sensitive and a.partition(":")[0].lower() in NAMELESS_SCOPE_SERVICES]
        if wide and sensitive:
            found.append({"role": role["name"], "statement": index, "actions": sorted(sensitive), "resources": sorted(resources), "hash": statement_hash(statement)})
    return found


def accepted_type_wide(plan: dict) -> frozenset:
    raw = plan.get("acceptedTypeWide")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(h for h in raw if isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h))


def all_type_wide(plan: dict) -> list[dict]:
    return [item for role in plan["roles"] for item in type_wide_statements(role)]


def unaccepted_type_wide(plan: dict) -> list[dict]:
    accepted = accepted_type_wide(plan)
    return [item for item in all_type_wide(plan) if item["hash"] not in accepted]


def accept_type_wide(plan: dict) -> list[dict]:
    """Record the statements as they are now; returns them so the caller can print what was accepted."""
    items = all_type_wide(plan)
    plan["acceptedTypeWide"] = sorted({item["hash"] for item in items})
    return items


def describe(item: dict) -> str:
    return f"{item['role']} statement {item['statement']}: {', '.join(item['actions'])} on {', '.join(item['resources'])} (hash {item['hash']})"
