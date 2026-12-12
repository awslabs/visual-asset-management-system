#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Byte parity of the files this pipeline vendors from the backend."""

import hashlib
import os

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT

pytestmark = pytest.mark.unit

CANONICAL_DIR = os.path.join(REPO_ROOT, "backend", "backend", "handlers", "addon", "assetDataCatalog")


def _md5(path):
    with open(path, "rb") as handle:
        return hashlib.md5(handle.read(), usedforsecurity=False).hexdigest()  # nosec B324 - a parity digest


def test_glue_types_copy_is_byte_identical():
    canonical = os.path.join(CANONICAL_DIR, "dataCatalogGlueTypes.py")
    copy = os.path.join(LAMBDA_DIR, "dataCatalogGlueTypes.py")
    assert os.path.isfile(canonical) and os.path.isfile(copy)
    assert _md5(canonical) == _md5(copy)


def test_preflight_copy_is_byte_identical():
    canonical = os.path.join(CANONICAL_DIR, "dataCatalogPreflight.py")
    copy = os.path.join(LAMBDA_DIR, "dataCatalogPreflight.py")
    assert os.path.isfile(canonical) and os.path.isfile(copy)
    assert _md5(canonical) == _md5(copy)
