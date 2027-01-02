# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Name and key patterns that mean a full match end with \\Z, so a trailing newline is refused.

A pattern ending in ``$`` accepts ``value + "\\n"`` when it is applied with ``match`` or ``fullmatch``
on most inputs; each case here would pass on the old ``$`` and fails on ``\\Z``."""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import (
    assetDataCatalogAssetSync as asset_sync,
    assetDataCatalogReconcileSweep as sweep,
    dataCatalogGlueTypes as glue_types,
    dataCatalogKeys as keys,
    dataCatalogQueryCompiler as compiler,
)

pytestmark = pytest.mark.unit

CASES = [
    (asset_sync._TABLE_NAME, "table_one"),
    (asset_sync._INDEX_FOLDER, ".vams-catalog/tables/file_index/0123456789ab/"),
    (sweep._ORPHAN_TABLE, "a_" + "0" * 32 + "_orders"),
    (glue_types._FIELD_NAME, "field_one"),
    (keys._SCHEMA_HASH, "a" * 64),
    (keys._CANONICAL_IDENTITY, "ETAG:abc123"),
    (compiler.HEX32, "b" * 32),
    (compiler.IDENT, "column_one"),
]


@pytest.mark.parametrize("pattern,valid", CASES, ids=[c[1] for c in CASES])
def test_a_trailing_newline_is_refused(pattern, valid):
    assert pattern.match(valid) is not None
    assert pattern.match(valid + "\n") is None
    assert pattern.fullmatch(valid + "\n") is None
