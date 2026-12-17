"""Policy layout: one inline policy per role when it fits, else customer-managed policies.

IAM counts a policy without white space. An inline policy aggregate per role is limited to 10,240
characters and a customer-managed policy to 6,144 characters. A role with no statements gets no policy
at all (IAM rejects an empty Statement list).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

INLINE_LIMIT = 10_240
MANAGED_LIMIT = 6_144
MANAGED_POLICIES_PER_ROLE = 10  # default quota, attached AWS-managed policies count against it
POLICY_VERSION = "2012-10-17"


def compact_size(statements: list) -> int:
    """Characters of the policy document without white space, the way IAM counts them."""
    return len(json.dumps({"Version": POLICY_VERSION, "Statement": statements}, separators=(",", ":")))


def document(statements: list) -> dict:
    return {"Version": POLICY_VERSION, "Statement": statements}


@dataclass
class Layout:
    inline: dict = field(default_factory=dict)
    customer_policies: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)
    size: int = 0


def _split_statement(statement: dict, limit: int) -> list[dict]:
    """Split one statement that alone exceeds the limit by halving its Resource list."""
    resources = statement.get("Resource")
    if compact_size([statement]) <= limit:
        return [statement]
    if not isinstance(resources, list) or len(resources) < 2:
        return []
    half = len(resources) // 2
    out: list[dict] = []
    for part in (resources[:half], resources[half:]):
        piece = dict(statement, Resource=part if len(part) > 1 else part[0])
        pieces = _split_statement(piece, limit)
        if not pieces:
            return []
        out.extend(pieces)
    return out


def split_statements(statements: list, limit: int = MANAGED_LIMIT) -> tuple[list[list], list[str]]:
    """Greedy, order-preserving chunks that each fit `limit`; the errors name a statement that cannot fit."""
    chunks: list[list] = []
    current: list = []
    errors: list[str] = []
    for index, statement in enumerate(statements):
        pieces = _split_statement(statement, limit)
        if not pieces:
            errors.append(f"statement {index} cannot be split below {limit} characters")
            continue
        for piece in pieces:
            if current and compact_size(current + [piece]) > limit:
                chunks.append(current)
                current = []
            current.append(piece)
    if current:
        chunks.append(current)
    return chunks, errors


def build_layout(role_name: str, statements: list, inline_name: str, managed_attached: int) -> Layout:
    layout = Layout(size=compact_size(statements) if statements else 0)
    if not statements:
        return layout
    if layout.size <= INLINE_LIMIT:
        layout.inline = {inline_name: document(statements)}
        return layout
    chunks, errors = split_statements(statements)
    layout.errors.extend(errors)
    for number, chunk in enumerate(chunks, start=1):
        layout.customer_policies[f"{role_name}-p{number}"] = document(chunk)
    if managed_attached + len(chunks) > MANAGED_POLICIES_PER_ROLE:
        layout.errors.append(
            f"{len(chunks)} customer-managed policies plus {managed_attached} attached managed policies exceed "
            f"the default quota of {MANAGED_POLICIES_PER_ROLE} per role"
        )
    return layout
