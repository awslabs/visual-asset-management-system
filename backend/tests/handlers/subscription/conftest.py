# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import pytest

TEST_DEPLOYMENT_MARKER = "/vams-test-us-east-1/resourceNames"


@pytest.fixture(autouse=True)
def deployment_marker_for_topic_names(monkeypatch):
    """The deployment marker the asset topic name is built from, set the way a deployed function has it."""
    monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", TEST_DEPLOYMENT_MARKER)
    yield
