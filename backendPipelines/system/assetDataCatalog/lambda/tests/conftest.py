#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Pytest configuration for the system/assetDataCatalog pipeline lambda tests."""


def pytest_configure(config):
    config.addinivalue_line("markers", "unit: standalone unit test (no AWS calls)")
    config.addinivalue_line("markers", "temporary: pins one past edit; remove at release (root CLAUDE.md Rule 13)")
