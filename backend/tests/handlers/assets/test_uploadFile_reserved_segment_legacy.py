# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#1528: the legacy upload route accepts a path with a reserved system-data folder name inside it.

The upload-session route refuses such a path (``reservedPath``). This pins what the one-shot route does
with the same path, so the decision on the session route rests on evidence.
"""

import pytest

from backend.tests.handlers.assets import test_uploadFile_key_length as kl
from backend.tests.handlers.assets import test_uploadFile_preview_extension_init as upload_init


@pytest.mark.unit
@pytest.mark.parametrize("key", [
    "/3dRecon/splatToolbox/container/src/pipeline/pipeline.py",
    "/pipeline/readme.txt",
    "/a/preview/b.txt",
    "/workspace/x.txt",
])
def test_legacy_initialize_accepts_a_reserved_segment_in_the_path(key):
    with upload_init._initialize_upload_env(kl._upload_asset()) as (uf, mock_s3):
        response = uf.initialize_upload(kl._upload_request(key), kl.CLAIMS)

    assert response.uploadId
    assert mock_s3.create_multipart_upload.called
