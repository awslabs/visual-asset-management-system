#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The vendored name and key patterns end with \\Z, so a trailing newline is refused."""

import pytest

from sysdata_catalog_harness import load_local

glue_types = load_local("dataCatalogGlueTypes")
keys = load_local("dataCatalogKeys")

pytestmark = pytest.mark.unit

CASES = [
    (glue_types._FIELD_NAME, "field_one"),
    (keys._SCHEMA_HASH, "a" * 64),
    (keys._CANONICAL_IDENTITY, "ETAG:abc123"),
]


@pytest.mark.parametrize("pattern,valid", CASES, ids=[c[1] for c in CASES])
def test_a_trailing_newline_is_refused(pattern, valid):
    assert pattern.match(valid) is not None
    assert pattern.match(valid + "\n") is None
