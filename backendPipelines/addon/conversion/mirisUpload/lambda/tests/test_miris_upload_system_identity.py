#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Miris upload Lambda's own copy of the system identity equals the backend constant."""

import pathlib
import re

import pytest

@pytest.mark.unit
def test_system_user_equals_the_backend_constant():
    constants = pathlib.Path(__file__).resolve().parents[6] / "backend" / "backend" / "common" / "constants.py"
    match = re.search(r'^SYSTEM_USER_ID\s*=\s*"([^"]+)"', constants.read_text(encoding="utf-8"), re.M)
    assert match is not None
    lambda_source = (pathlib.Path(__file__).resolve().parents[1] / "vamsExecuteMirisUpload.py").read_text(encoding="utf-8")
    local = re.search(r'^SYSTEM_USER\s*=\s*"([^"]+)"', lambda_source, re.M)
    assert local is not None
    assert local.group(1) == match.group(1)
