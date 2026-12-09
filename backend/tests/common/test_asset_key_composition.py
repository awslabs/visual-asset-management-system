# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One place composes the keys of an asset's folder and previews (#1979, requirement 6).

A registration's layout (`{assetId}` or `{databaseId}/{assetId}`) decides where a new asset's folder and its
own previews go, so every handler builds those keys through `common.assetLocations.derive_location` and
`derive_asset_preview_prefix`. This test reads the backend source and fails on any other place that joins a
prefix to an asset id itself (`f"{baseAssetsPrefix}{assetId}/"`, `f"{prefix}{PREVIEW_PREFIX}{assetId}/..."`,
`prefix + asset_id + '/'`), which would put a `{databaseId}/{assetId}` registration's asset in the wrong folder.
"""

import ast
import os
import re
from typing import List, Tuple

import pytest

BACKEND_ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "backend")

# The one module that composes the folders.
COMPOSER = os.path.join("common", "assetLocations.py")

_ID = r"[A-Za-z_.]*(?:asset_?[Ii]d|assetId)[A-Za-z_]*"
_PREFIX = r"[A-Za-z_.]*[Pp]refix[A-Za-z_]*"
COMPOSITION_PATTERNS = (
    # f"{baseAssetsPrefix}{assetId}/"
    re.compile(r"\{\s*" + _PREFIX + r"\s*\}\{\s*" + _ID + r"\s*\}/"),
    # f"{baseAssetsPrefix}{PREVIEW_PREFIX}{assetId}/{name}"
    re.compile(r"\{\s*PREVIEW_PREFIX\s*\}\{\s*" + _ID + r"\s*\}"),
    # prefix + asset_id + '/'
    re.compile(_PREFIX + r"\)?\s*\+\s*" + _ID + r"\s*\+\s*['\"]/['\"]"),
)


def composition_sites(root: str) -> List[Tuple[str, int, str]]:
    """(path relative to root, line number, expression) of every f-string or string concatenation outside the
    composer that builds an asset folder or preview key from a prefix and an asset id. Comments and docstrings
    are not code and are not read."""
    found = []
    for directory, _, files in os.walk(root):
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(directory, name)
            relative = os.path.relpath(path, root)
            if relative == COMPOSER:
                continue
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr) or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)):
                    expression = ast.unparse(node)
                    if any(pattern.search(expression) for pattern in COMPOSITION_PATTERNS):
                        found.append((relative, node.lineno, expression))
    # A concatenation is reported once, at its outermost expression.
    unique = {}
    for relative, line, expression in found:
        unique.setdefault((relative, line), expression)
    return [(relative, line, expression) for (relative, line), expression in sorted(unique.items())]


@pytest.mark.unit
class TestOnePlaceComposesAssetKeys:
    def test_no_handler_composes_an_asset_folder_or_preview_key_itself(self):
        assert composition_sites(BACKEND_ROOT) == []

    def test_the_reading_finds_each_shape(self, tmp_path):
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "a.py").write_text(
            'key = asset.get("Key", f"{baseAssetsPrefix}{assetId}/")\n'
            'preview = f"{baseAssetsPrefix}{PREVIEW_PREFIX}{assetId}/{filename}"\n'
            "folder = base_prefix + asset_id + '/'\n"
            "# f\"{baseAssetsPrefix}{assetId}/\" in a comment is not a composition\n"
            'staged = f"{PREPARED_DOWNLOADS_PREFIX}{database_id}/{asset_id}/"\n',
            encoding="utf-8")
        assert [number for _, number, _ in composition_sites(str(tmp_path))] == [1, 2, 3]
