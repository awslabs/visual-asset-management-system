# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The compliance handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import pytest

from backend.backend.handlers.compliance import (
    complianceAuditService, complianceEvaluateService, complianceQuarantineService,
    complianceSchemaBindingService)
from tests.handlers.auth.scopedChecksHarness import assert_case, cases_for

MODULES = {
    "complianceAuditService": complianceAuditService,
    "complianceEvaluateService": complianceEvaluateService,
    "complianceQuarantineService": complianceQuarantineService,
    "complianceSchemaBindingService": complianceSchemaBindingService,
}


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("compliance"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, MODULES[case.module.split(".")[1]], case)
