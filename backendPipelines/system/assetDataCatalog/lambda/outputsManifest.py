#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``execution.outputs.json`` (spec 7.7, 17.6): the run's direct writes into the asset, which core's process-output
step records as ``directWrite`` rows (``directWriteCopy`` for a carry-over copy). Standard library only: the
backend parity test loads this file by path.

Three groups, each sorted by ``relativeFileKey``: the ``catalog/schema.json`` write, the new-content objects, the
carry-over copies (``unchangedCopy: true``). Every entry carries its version id and ``bytes``; keys are the
canonical leading-``/`` form. At most ``MAX_DIRECT_WRITES`` entries; the rest are counted in
``directWritesOmitted``.
"""

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

OUTPUTS_MANIFEST_FILENAME = "execution.outputs.json"
MAX_DIRECT_WRITES = 10000
MAX_MANIFEST_BYTES = 8388608
ENTRY_KEYS = ("relativeFileKey", "versionId", "bytes", "unchangedCopy")
MANIFEST_KEYS = ("schemaVersion", "directWritesOmitted", "directWrites")


def relative_key(asset_root: str, key: str) -> str:
    """The canonical path of ``key`` in the asset (``"/"`` plus the key after the root). Raises ``ValueError`` for
    a key outside the root."""
    if not asset_root.endswith("/") or not key.startswith(asset_root) or key == asset_root:
        raise ValueError("a write is not a key under the asset root")
    return "/" + key[len(asset_root):]


def ordered_entries(schema_write: Optional[Dict[str, Any]], write_list: Iterable[Dict[str, Any]],
                    asset_root: str) -> List[Dict[str, Any]]:
    """Every entry in the manifest's three-group order, before any cap."""
    schema: List[Dict[str, Any]] = []
    if schema_write and schema_write.get("key") and schema_write.get("versionId"):
        schema.append({"relativeFileKey": relative_key(asset_root, schema_write["key"]),
                       "versionId": schema_write["versionId"], "bytes": int(schema_write.get("bytes") or 0)})
    new, copies = [], []
    for write in write_list:
        entry = {"relativeFileKey": relative_key(asset_root, write["key"]), "versionId": write["versionId"],
                 "bytes": int(write.get("bytes") or 0)}
        if write.get("unchangedCopy"):
            entry["unchangedCopy"] = True
            copies.append(entry)
        else:
            new.append(entry)
    by_key = lambda entry: entry["relativeFileKey"]  # noqa: E731
    return schema + sorted(new, key=by_key) + sorted(copies, key=by_key)


def build_outputs_manifest(schema_write: Optional[Dict[str, Any]], write_list: Iterable[Dict[str, Any]],
                           asset_root: str) -> Tuple[Dict[str, Any], int]:
    """``(manifest, omitted)``."""
    entries = ordered_entries(schema_write, write_list, asset_root)
    kept = entries[:MAX_DIRECT_WRITES]
    omitted = len(entries) - len(kept)
    return {"schemaVersion": 1, "directWritesOmitted": omitted, "directWrites": kept}, omitted


def _non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def validate_outputs_manifest(manifest: Any) -> None:
    """The v1 shape process-output accepts, stricter: no unknown key, ``bytes`` on every entry, at most
    ``MAX_DIRECT_WRITES`` entries and ``MAX_MANIFEST_BYTES`` serialised. Raises ``ValueError`` naming the rule,
    never a value."""
    if not isinstance(manifest, dict) or set(manifest) - set(MANIFEST_KEYS):
        raise ValueError("the manifest has an unknown key")
    if manifest.get("schemaVersion") != 1 or isinstance(manifest.get("schemaVersion"), bool):
        raise ValueError("schemaVersion is not 1")
    if not _non_negative_int(manifest.get("directWritesOmitted")):
        raise ValueError("directWritesOmitted is not a non-negative integer")
    entries = manifest.get("directWrites")
    if not isinstance(entries, list) or len(entries) > MAX_DIRECT_WRITES:
        raise ValueError("directWrites is not a list within the cap")
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - set(ENTRY_KEYS):
            raise ValueError("an entry has an unknown key")
        key = entry.get("relativeFileKey")
        if not isinstance(key, str) or not key.startswith("/") or key.startswith("//") or len(key) < 2:
            raise ValueError("an entry's relativeFileKey is not a path")
        if not isinstance(entry.get("versionId"), str) or not entry["versionId"]:
            raise ValueError("an entry has no versionId")
        if not _non_negative_int(entry.get("bytes")):
            raise ValueError("an entry's bytes is not a non-negative integer")
        if "unchangedCopy" in entry and not isinstance(entry["unchangedCopy"], bool):
            raise ValueError("an entry's unchangedCopy is not a boolean")
    if len(serialise(manifest)) > MAX_MANIFEST_BYTES:
        raise ValueError("the manifest is over its byte bound")


def serialise(manifest: Dict[str, Any]) -> bytes:
    return json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
