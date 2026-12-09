# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workflows handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import pytest

from backend.backend.handlers.workflows import workflowService, workflowTriggerService
# Imported through the module that sets the table-name variables executionService reads at import.
from tests.handlers.workflows.test_executionService_batch_get_helper import le as executionService
from tests.handlers.auth.scopedChecksHarness import assert_case, cases_for

MODULES = {"executionService": executionService, "workflowService": workflowService,
           "workflowTriggerService": workflowTriggerService}


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("workflows"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, MODULES[case.module.split(".")[1]], case)
