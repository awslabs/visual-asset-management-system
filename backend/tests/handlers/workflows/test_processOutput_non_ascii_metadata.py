# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow output written into an asset whose ID is not ASCII is sent with the ID encoded (#2578).

The output step copies each output object onto itself with the asset's IDs in its user metadata. The copy's
arguments are sent through a REAL botocore client (tests/common/s3RealClient.py; only the transport is
local): on a tree without the encoding botocore refuses the non-ASCII value and the step reports failure.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

# The names the handler resolves at import, as environment overrides (no Parameter Store read)
for _name, _value in [
    ("WORKFLOW_STORAGE_TABLE_V2_NAME", "t-wf-v2"),
    ("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "t-wf-inputs"),
    ("WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME", "t-wf-locks"),
    ("WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME", "t-wf-cfg"),
    ("LARGE_OBJECT_COPY_FUNCTION_NAME", "t-copy-engine"),
]:
    os.environ.setdefault(_name, _value)

# That test module sets the rest of the environment and the stub the handler package needs, then imports it
from tests.handlers.workflows.test_processOutput_ingestion_outcome import po  # noqa: E402

from backend.backend.common.s3MetadataKeys import ASSET_ID_METADATA_KEY, DATABASE_ID_METADATA_KEY
from tests.common.s3RealClient import RecordingS3, encoded_word

ASSET_ID = "\u8d44\u4ea7-1"  # 资产-1
DATABASE_ID = "db-001"


@pytest.mark.unit
def test_a_workflow_output_copy_is_sent_with_the_asset_id_encoded():
    resource = MagicMock()
    with patch.object(po, "s3r", resource):
        assert po.update_s3_object_metadata(ASSET_ID + "/out.glb", ASSET_ID, DATABASE_ID, "y1", "asset-bucket",
                                            content_type="model/gltf-binary", existing_metadata={},
                                            content_headers={"ContentType": "model/gltf-binary"}) is True

    extra_args = resource.Object.return_value.copy.call_args.kwargs["ExtraArgs"]
    sent = RecordingS3().copy_with(extra_args)
    assert sent[ASSET_ID_METADATA_KEY] == encoded_word(ASSET_ID)
    assert sent[DATABASE_ID_METADATA_KEY] == DATABASE_ID
