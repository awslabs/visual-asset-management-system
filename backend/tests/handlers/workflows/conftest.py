# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import pytest


@pytest.fixture(autouse=True)
def _named_external_upload_source(request, monkeypatch):
    """The workflow output step's end-to-end suites call the real external completion with a run bucket
    of their own (see tests/externalUploadSource.py); the source-bucket decision has its own tests."""
    from backend.tests.externalUploadSource import patch_external_upload_source
    patch_external_upload_source(request, monkeypatch)


@pytest.fixture(autouse=True)
def _no_registration_read_for_system_key_test(monkeypatch):
    """The consumers of a forwarded S3 record test a key against the bucket's registered prefixes
    (`fileAttribution.is_system_object`). These suites give no registrations table; the key is then tested as
    a bucket-root key. A test that needs registered prefixes patches `read_prefixes_registrations` itself."""
    from common import fileAttribution
    monkeypatch.setattr(fileAttribution, "read_prefixes_registrations", lambda table, bucket_name: [])
