"""Canonical form and content hash of IAM policy and trust documents (standard library only).

IAM treats a one-element list like the scalar, ignores the order of statements and of list values, and
returns documents decoded. Comparing canonical forms makes `apply` and `audit` idempotent: a role that
already holds the planned content is never written again.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _canon(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _canon(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        items = sorted((_canon(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
        return items[0] if len(items) == 1 else items
    return value


def canonical(doc: Any) -> Any:
    """Order- and wrapper-insensitive form of a policy or trust document."""
    if isinstance(doc, str):
        doc = json.loads(doc)
    doc = dict(doc)
    statements = doc.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]
    doc["Statement"] = sorted((_canon(s) for s in statements), key=lambda s: json.dumps(s, sort_keys=True))
    doc.setdefault("Version", "2012-10-17")
    return {key: (value if key == "Statement" else _canon(value)) for key, value in sorted(doc.items())}


def doc_hash(doc: Any) -> str:
    return hashlib.sha256(json.dumps(canonical(doc), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def same_doc(a: Any, b: Any) -> bool:
    return doc_hash(a) == doc_hash(b)


def compact_json(doc: Any) -> str:
    return json.dumps(doc, separators=(",", ":"))
