# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import pytest

from common.fileAttribution import clear_registration_cache


@pytest.fixture
def fresh_registration_cache():
    clear_registration_cache()
    yield
    clear_registration_cache()
