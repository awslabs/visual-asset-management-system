# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lower-cased copies of a document's metadata and attribute values, for case-insensitive "contains" search.

``MD_`` and ``AB_`` are ``flat_object`` fields, whose ``<root>._value`` subfield holds each leaf value as a
case-sensitive keyword term. A ``wildcard`` or ``regexp`` query with ``case_insensitive`` on it matches
nothing on OpenSearch 3.x (provisioned 3.5 and OpenSearch Serverless NEXTGEN), while classic Serverless
answers it (#1302, measured in the P5 S0 spike). No flat_object feature gives a case-insensitive match on
every engine, and a flat_object takes no normalizer.

The indexers therefore also write each document's leaf values, lower-cased, into one plain ``keyword`` array
field per root: ``txt_md_values`` (metadata, both indexes) and ``txt_ab_values`` (attributes, file index). A
plain keyword field answers a case-sensitive ``wildcard`` on every engine, and a search lower-cases its term to
read it. The field is added to the mapping without changing any existing field, so the old ``_value`` clauses
keep matching until the documents have been re-indexed (``infra/deploymentDataMigration/v2.6_to_v2.7``).
"""

from typing import Any, Dict, List

METADATA_VALUES_FIELD = "txt_md_values"
ATTRIBUTE_VALUES_FIELD = "txt_ab_values"

# The mapping's ignore_above for these fields (characters). A longer value is stored but not indexed, so one
# long value never fails the whole document (Lucene refuses a term over 32,766 bytes, 4 bytes a character).
VALUES_IGNORE_ABOVE = 8191

# Bounds that keep one document's copy from growing without limit
MAX_COPIED_VALUES = 5000
MAX_NESTING_DEPTH = 8


def _leaves(node: Any, out: List[str], depth: int) -> None:
    if len(out) >= MAX_COPIED_VALUES or depth > MAX_NESTING_DEPTH or node is None:
        return
    if isinstance(node, dict):
        for child in node.values():
            _leaves(child, out, depth + 1)
    elif isinstance(node, (list, tuple, set)):
        for child in node:
            _leaves(child, out, depth + 1)
    elif isinstance(node, bool):
        out.append("true" if node else "false")
    else:
        out.append(str(node))


def lowercase_value_copy(values: Dict[str, Any]) -> List[str]:
    """The distinct leaf values of ``values`` (a metadata or attribute object), lower-cased, in order of first
    appearance. A boolean reads ``true`` / ``false``; nested objects and lists contribute their leaves."""
    leaves: List[str] = []
    _leaves(values, leaves, 0)
    return list(dict.fromkeys(value.lower() for value in leaves if value != ""))
