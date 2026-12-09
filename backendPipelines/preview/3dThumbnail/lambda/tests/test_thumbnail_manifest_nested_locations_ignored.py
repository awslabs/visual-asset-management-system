#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The manifest's optional ``assetNestedLocations`` (read only by the Cosmos control-path checks) changes
nothing for this pipeline: the run starts the same with the field absent, empty, listing locations, or
naming an answer VAMS could not read. Reuses the fixtures of ``test_manifest_refactor``."""

import json
from unittest.mock import MagicMock, patch

import pytest

import test_manifest_refactor as refactor

FIELDS = [
    None,
    [],
    [{"bucket": "abkt", "assetRootS3Key": "xidM/", "locations": ["xidM/inner/"]}],
    [{"bucket": "abkt", "assetRootS3Key": "xidM/", "locations": None}],
]


def _payload(field):
    base = refactor.TestVamsExecuteUsesManifest()
    mod = base._load_module()
    manifest = base._manifest()
    if field is not None:
        manifest["assetNestedLocations"] = field
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": MagicMock(read=lambda: json.dumps(manifest).encode("utf-8"))}
    invoke = MagicMock(return_value={"StatusCode": 200})
    with patch.object(mod, "s3_client", s3), patch.object(mod.lambda_client, "invoke", invoke):
        resp = mod.lambda_handler({"body": json.dumps(base._manifest_body())}, MagicMock())
    assert resp["statusCode"] == 200
    return json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))


@pytest.mark.unit
@pytest.mark.parametrize("field", FIELDS[1:])
def test_the_run_is_the_same_with_or_without_the_field(field):
    assert _payload(field) == _payload(None)
