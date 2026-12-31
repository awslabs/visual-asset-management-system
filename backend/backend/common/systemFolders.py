# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""System-owned folder names: folders VAMS components write their own data under inside an asset.

A system-owned folder is reserved at ANY depth below an asset, because an IAM grant on
``<prefix>*/<name>/*`` reaches every folder of that name (IAM ``*`` spans ``/``). This is a different
rule from ``s3PathPatterns.RESERVED_S3_PREFIX_FOLDERS``, which names system folders below a bucket's base
prefix.

The list is core + add-on + custom, merged once at import, in the order of every VAMS extension lane:

* core: ``CORE_SYSTEM_OWNED_FOLDERS`` / ``CORE_SYSTEM_OWNED_USER_PATHS`` below (empty today);
* add-on: ``ADDON_SYSTEM_OWNED_FOLDERS`` / ``ADDON_SYSTEM_OWNED_USER_PATHS`` in ``common/addonConstants.py``;
* custom: ``CUSTOM_SYSTEM_OWNED_FOLDERS`` / ``CUSTOM_SYSTEM_OWNED_USER_PATHS`` in ``custom/customConstants.py``.

A name is reserved whether or not the add-on that registers it is enabled, so a user key can never collide
with a later enablement. A user write (upload, copy, move, rename, create folder, ingest, the copy engine,
``bucketExistingKey``) is refused when a path segment of its key equals a system-owned folder name, with one
message that names neither the folder nor the component. The one exception is an exact asset-relative path
in ``SYSTEM_OWNED_USER_PATHS`` (for example a schema file a user declares), which the upload routes, revert
and set-primary-file accept. Objects already in a bucket under such a folder are system data: bucket sync
and the indexers skip them.

Merge rules (fail closed: a broken entry raises ``SystemFoldersExtensionError`` at import, naming the lane
file and the entry, so every Lambda import and the backend tests fail rather than loosening a write check):

* a folder name matches ``SYSTEM_FOLDER_NAME_PATTERN``, is not ``.`` or ``..``, and is not repeated within
  or across lanes;
* a user path is ``/<system-owned folder>/<name>[/...]`` with a folder from the merged list, no empty, ``.``
  or ``..`` segment, and is not repeated.

Pure: it imports only the two pure-data lane files.
"""

import re
from typing import FrozenSet, Iterable, List, Optional, Sequence, Tuple

from common.addonConstants import ADDON_SYSTEM_OWNED_FOLDERS, ADDON_SYSTEM_OWNED_USER_PATHS
from custom.customConstants import CUSTOM_SYSTEM_OWNED_FOLDERS, CUSTOM_SYSTEM_OWNED_USER_PATHS

ADDON_SOURCE = "common/addonConstants.py"
CUSTOM_SOURCE = "custom/customConstants.py"
CORE_SOURCE = "common/systemFolders.py"

CORE_SYSTEM_OWNED_FOLDERS: Tuple[str, ...] = ()
CORE_SYSTEM_OWNED_USER_PATHS: Tuple[str, ...] = ()

SYSTEM_FOLDER_NAME_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
_NAME = re.compile(SYSTEM_FOLDER_NAME_PATTERN)

SYSTEM_OWNED_FOLDER_REFUSAL = ("A folder name in this path is reserved by VAMS for system data "
                               "and cannot be used in a file path.")


class SystemFoldersExtensionError(ValueError):
    """A system-owned folder entry of a lane breaks a merge rule; raised at import (fail closed)."""


def _require(condition: bool, source: str, message: str) -> None:
    if not condition:
        raise SystemFoldersExtensionError(f"{source}: {message}")


def merge_folders(lanes: Sequence[Tuple[str, Iterable[str]]]) -> FrozenSet[str]:
    """The merged folder names of ``(source, names)`` lanes, checked by the rules in the module docstring."""
    merged: List[str] = []
    for source, names in lanes:
        _require(isinstance(names, (list, tuple)), source, "the system-owned folders must be a list")
        for name in names:
            _require(isinstance(name, str) and _NAME.fullmatch(name) is not None and name not in (".", ".."),
                     source, f"system-owned folder {name!r} must match {SYSTEM_FOLDER_NAME_PATTERN} "
                             "and not be '.' or '..'")
            _require(name not in merged, source, f"system-owned folder {name!r} is already registered")
            merged.append(name)
    return frozenset(merged)


def merge_user_paths(lanes: Sequence[Tuple[str, Iterable[str]]], folders: FrozenSet[str]) -> FrozenSet[str]:
    """The merged user-writable paths of ``(source, paths)`` lanes, each under a folder of ``folders``."""
    merged: List[str] = []
    for source, paths in lanes:
        _require(isinstance(paths, (list, tuple)), source, "the system-owned user paths must be a list")
        for path in paths:
            ok = isinstance(path, str) and path.startswith("/")
            parts = path.split("/")[1:] if ok else []
            ok = ok and len(parts) >= 2 and all(p not in ("", ".", "..") for p in parts)
            _require(ok, source, f"user path {path!r} must be /<folder>/<name> with no empty, '.' or '..' segment")
            _require(parts[0] in folders, source, f"user path {path!r} is not under a system-owned folder")
            _require(path not in merged, source, f"user path {path!r} is already registered")
            merged.append(path)
    return frozenset(merged)


SYSTEM_OWNED_FOLDERS: FrozenSet[str] = merge_folders([
    (CORE_SOURCE, CORE_SYSTEM_OWNED_FOLDERS),
    (ADDON_SOURCE, ADDON_SYSTEM_OWNED_FOLDERS),
    (CUSTOM_SOURCE, CUSTOM_SYSTEM_OWNED_FOLDERS),
])

SYSTEM_OWNED_USER_PATHS: FrozenSet[str] = merge_user_paths([
    (CORE_SOURCE, CORE_SYSTEM_OWNED_USER_PATHS),
    (ADDON_SOURCE, ADDON_SYSTEM_OWNED_USER_PATHS),
    (CUSTOM_SOURCE, CUSTOM_SYSTEM_OWNED_USER_PATHS),
], SYSTEM_OWNED_FOLDERS)


def key_has_system_owned_segment(object_key: Optional[str], folders: Optional[FrozenSet[str]] = None) -> bool:
    """True when any path segment of the key is a system-owned folder name (exact, case-sensitive, as S3 keys
    are). ``folders`` defaults to the merged ``SYSTEM_OWNED_FOLDERS``; tests inject their own."""
    if not object_key:
        return False
    names = SYSTEM_OWNED_FOLDERS if folders is None else folders
    return any(part in names for part in object_key.split("/"))


def system_owned_key_refusal(object_key: Optional[str], asset_base_key: str = "", allow_user_paths: bool = False,
                             folders: Optional[FrozenSet[str]] = None,
                             user_paths: Optional[FrozenSet[str]] = None) -> Optional[str]:
    """``SYSTEM_OWNED_FOLDER_REFUSAL`` for a key a user write may not create, or None.

    Args:
        object_key: The full S3 key, or an asset-relative path (leading ``/``), being written.
        asset_base_key: The asset's stored location, used to read the key's asset-relative path.
        allow_user_paths: True on the upload routes, revert and set-primary-file: the exact paths in
            ``SYSTEM_OWNED_USER_PATHS`` are then allowed.
        folders, user_paths: Default to the merged lists; tests inject their own.
    """
    if not key_has_system_owned_segment(object_key, folders):
        return None
    if allow_user_paths:
        allowed = SYSTEM_OWNED_USER_PATHS if user_paths is None else user_paths
        key = object_key or ""
        base = (asset_base_key or "").strip("/")
        if key.startswith("/"):
            relative = key
        elif base and key.lstrip("/").startswith(base + "/"):
            relative = "/" + key.lstrip("/")[len(base) + 1:]
        else:
            relative = key
        if relative in allowed:
            return None
    return SYSTEM_OWNED_FOLDER_REFUSAL
