# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The provenance stamp a workflow puts on an object it writes into an asset directly."""

import ast
import sys
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

from backend.backend.common import s3MetadataKeys as keys
from backend.backend.common.workflows import workflowProvenance as wp
from common.workflows.triggerMatching import chaining_allows_trigger

BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"
LITERALS = (
    "DATABASE_ID_METADATA_KEY",
    "ASSET_ID_METADATA_KEY",
    "VAMS_CHANGE_SOURCE_METADATA_KEY",
    "VAMS_CHANGE_USER_ID_METADATA_KEY",
    "VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY",
    "VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY",
    "VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION",
)


@pytest.mark.unit
class TestWorkflowProvenance:
    def test_the_six_keys(self):
        assert wp.build_workflow_provenance_metadata("db1", "asset1", "alice", "wf1", "E1") == {
            keys.DATABASE_ID_METADATA_KEY: "db1",
            keys.ASSET_ID_METADATA_KEY: "asset1",
            keys.VAMS_CHANGE_SOURCE_METADATA_KEY: keys.VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
            keys.VAMS_CHANGE_USER_ID_METADATA_KEY: "alice",
            keys.VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY: "wf1",
            keys.VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY: "E1",
        }

    @pytest.mark.parametrize("name", LITERALS)
    def test_each_literal_matches_its_s3MetadataKeys_constant(self, name):
        assert getattr(wp, name) == getattr(keys, name)

    def test_the_system_user_literal_matches_the_core_constant(self):
        from backend.backend.common.constants import SYSTEM_USER_ID
        assert wp.SYSTEM_USER_ID == SYSTEM_USER_ID

    @pytest.mark.parametrize("position", range(4))
    @pytest.mark.parametrize("empty", ["", None])
    def test_each_empty_id_raises(self, position, empty):
        args = ["db1", "asset1", "alice", "wf1", "E1"]
        args[[0, 1, 3, 4][position]] = empty
        with pytest.raises(ValueError):
            wp.build_workflow_provenance_metadata(*args)

    @pytest.mark.parametrize("user", [None, ""])
    def test_the_user_defaults_to_SYSTEM_USER(self, user):
        meta = wp.build_workflow_provenance_metadata("db1", "a1", user, "wf1", "E1")
        assert meta[keys.VAMS_CHANGE_USER_ID_METADATA_KEY] == "SYSTEM_USER"

    def test_change_keys_keep_the_upload_semantics(self):
        assert wp.workflow_change_keys(None, "wf1", "") == {
            "vams-changesource": "workflowExecution",
            "vams-changeuserid": "SYSTEM_USER",
            "vams-changeworkflowid": "wf1",
            "vams-changeworkflowexecutionid": "",
        }

    def test_the_module_imports_only_the_standard_library(self):
        tree = ast.parse((BACKEND_ROOT / "common" / "workflows" / "workflowProvenance.py").read_text("utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or "").split(".")[0])
        assert names <= set(sys.stdlib_module_names)

    def test_chaining_refuses_the_writing_workflow(self):
        meta = wp.build_workflow_provenance_metadata("db1", "a1", None, "wf1", "E1")
        source = meta[keys.VAMS_CHANGE_SOURCE_METADATA_KEY]
        writer = meta[keys.VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY]
        assert chaining_allows_trigger("wf1", source, writer, True) is False
        assert chaining_allows_trigger("wf2", source, writer, True) is True
        assert chaining_allows_trigger("wf2", source, writer, False) is False

    def test_a_unicode_asset_id_is_refused_by_botocore_before_any_request(self):
        """U-CE-05 expected S3 user metadata to accept a non-ASCII `assetid`. It does not: botocore's
        client-side validation refuses the call (ParamValidationError), so a direct write for such an
        asset cannot carry the stamp as the helper builds it. The helper stays as planned; the finding
        is in planning/feature-2530-dc-p2a-helpers/handoffs/findings.md. A fix (a different stamp for
        such ids) changes this test."""
        from botocore.exceptions import ParamValidationError
        s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="testing",
                          aws_secret_access_key="testing")
        meta = wp.build_workflow_provenance_metadata("db1", "资产-1", None, "wf1", "E1")
        with Stubber(s3) as stub:
            # A response is queued so that, were the call accepted, it would answer from the stub.
            stub.add_response("put_object", {"VersionId": "v1"})
            with pytest.raises(ParamValidationError, match="Non ascii"):
                s3.put_object(Bucket="b", Key="assets/资产-1/catalog/schema.json", Body=b"{}",
                              Metadata=meta, ACL="bucket-owner-full-control")

    def test_an_ascii_asset_id_passes_a_botocore_stub(self):
        s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="testing",
                          aws_secret_access_key="testing")
        meta = wp.build_workflow_provenance_metadata("db1", "asset-1", None, "wf1", "E1")
        with Stubber(s3) as stub:
            stub.add_response(
                "put_object", {"VersionId": "v1"},
                {"Bucket": "b", "Key": "assets/asset-1/catalog/schema.json", "Body": b"{}",
                 "Metadata": meta, "ACL": "bucket-owner-full-control"})
            response = s3.put_object(Bucket="b", Key="assets/asset-1/catalog/schema.json", Body=b"{}",
                                     Metadata=meta, ACL="bucket-owner-full-control")
        assert response["VersionId"] == "v1"


@pytest.mark.unit
@pytest.mark.temporary  # pins the delegation of build_workflow_change_metadata to workflowProvenance.py
class TestBothCopiesDelegate:
    @pytest.mark.parametrize("relative", ["handlers/assets/uploadFile.py", "handlers/assets/sqsUploadFileLarge.py"])
    def test_the_copy_calls_workflow_change_keys(self, relative):
        tree = ast.parse((BACKEND_ROOT / relative).read_text(encoding="utf-8"))
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "build_workflow_change_metadata")
        calls = {c.func.id for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
        assert "workflow_change_keys" in calls
        assert not any(isinstance(n, ast.Dict) and n.keys for n in ast.walk(fn))
