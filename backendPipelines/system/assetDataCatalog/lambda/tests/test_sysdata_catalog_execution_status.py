#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""execution.status.json carries only the thirteen catalog codes (R27)."""

import os
import re

import pytest

from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit


def test_the_status_and_the_cause_cap():
    m = load_local("executionStatus")
    status = m.failed_status("DataCatalogCommitFailed", "x" * 2000)
    assert status["status"] == "FAILED" and status["error"] == "DataCatalogCommitFailed"
    assert len(status["cause"]) == m.CAUSE_MAX_CHARS == 1024


@pytest.mark.parametrize("error", ["glueTableQuotaExceeded", "AssetDataCatalogPipelineError", "bucketNotConnected",
                                   "emptySegment", "", None])
def test_other_values_are_refused(error):
    with pytest.raises(ValueError):
        load_local("executionStatus").failed_status(error, "x")


def test_every_catalog_code_is_accepted():
    m = load_local("executionStatus")
    codes = load_local("catalogConstants").CATALOG_ERROR_CODES
    assert len(codes) == 13 and "DataCatalogAssetLocationShared" in codes
    for code in codes:
        assert m.failed_status(code, "c")["error"] == code


def test_the_file_name_is_core_s():
    text = open(os.path.join(REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py")).read()
    name = re.search(r'^EXECUTION_STATUS_RESULTS_FILENAME = "([^"]+)"$', text, re.M).group(1)
    assert load_local("executionStatus").STATUS_FILENAME == name
