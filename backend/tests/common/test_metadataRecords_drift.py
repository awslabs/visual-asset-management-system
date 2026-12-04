# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``common/indexing/metadataRecords.py`` reads a record's metadata as the two OpenSearch indexers do (#1738).

``normalize_metadata_value`` is copied there from ``osAssetIndexer.py`` and ``osFileIndexer.py``, which cannot
be imported without their table and OpenSearch clients. These tests fail when either indexer's function, or the
record filtering its ``get_*_metadata`` applies, stops matching the shared module.
"""

import ast
import os

import pytest

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
_SHARED = os.path.join(_BACKEND, "common", "indexing", "metadataRecords.py")
_INDEXERS = {
    "asset": os.path.join(_BACKEND, "handlers", "osSemanticSearch", "osAssetIndexer.py"),
    "file": os.path.join(_BACKEND, "handlers", "osSemanticSearch", "osFileIndexer.py"),
}


def _function(path, name):
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    (node,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return node


def _without_docstring(node):
    body = node.body[1:] if ast.get_docstring(node) is not None else node.body
    return [ast.dump(statement) for statement in body]


@pytest.mark.unit
@pytest.mark.parametrize("indexer", sorted(_INDEXERS))
def test_normalize_metadata_value_matches_the_indexer(indexer):
    shared = _function(_SHARED, "normalize_metadata_value")
    theirs = _function(_INDEXERS[indexer], "normalize_metadata_value")
    assert ast.dump(shared.args) == ast.dump(theirs.args)
    assert _without_docstring(shared) == _without_docstring(theirs)


@pytest.mark.unit
@pytest.mark.parametrize("indexer, helper", [("asset", "get_asset_metadata"), ("file", "get_file_metadata")])
def test_the_indexers_still_skip_the_records_the_shared_reader_skips(indexer, helper):
    """Both indexers drop system and internal keys; the shared reader names the same two checks."""
    with open(_INDEXERS[indexer], encoding="utf-8") as handle:
        source = ast.get_source_segment(handle.read(), _function(_INDEXERS[indexer], helper))
    assert "is_excluded_metadata_record(metadata_key)" in source
    assert "is_internal_metadata_field(metadata_key)" in source
    assert "normalize_metadata_value(" in source
    # the asset indexer drops an empty value, the file indexer keeps any value that is not None
    assert ("metadata_value is not None" in source) == (indexer == "file")
