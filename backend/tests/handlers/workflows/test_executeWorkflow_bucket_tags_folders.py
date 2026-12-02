# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Execute answers for an unresolvable default bucket (#1926), dropped template tags (#1151) and folder
selections (#1040).

- #1926: a launch whose default bucket cannot be resolved answers 400 with the shared message (it was a
  500 with no reason), and nothing is started.
- #1151: templateTags sent for a pipeline that resolved no template and no override are ignored; the
  response says so in `warnings` (the run still starts). Tags with a template give no such warning.
- #1040: a folder selection (a key ending in '/') makes no per-file metadata read; its record stays in
  the envelope with no metadata.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.tests.handlers.workflows import test_executeWorkflow as t

ewv2 = t.ewv2
MOD = t.MOD
# The classes the handler itself imported (the test tree loads the backend under a second module path).
DEFAULT_BUCKET_UNRESOLVED_MESSAGE = ewv2.DEFAULT_BUCKET_UNRESOLVED_MESSAGE
DefaultBucketNotFoundError = ewv2.DefaultBucketNotFoundError
DefaultBucketAmbiguousError = ewv2.resolve_default_bucket.__globals__["DefaultBucketAmbiguousError"]
PIPELINE = dict(t._PIPELINE, pipelineId="pipe1")
WORKFLOW = dict(t._WORKFLOW, specifiedPipelines=[
    {"pipelineDatabaseId": "db1", "pipelineId": "pipe1", "jobName": "pipe1"}])
BODY = {"inputFiles": [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/f.glb"}]}


def _execute(body, patches=None, bucket_error=None):
    p = patches or t.TestExecuteOrchestration()._patches(workflow=WORKFLOW, pipeline=PIPELINE)
    default_bucket = (patch(f"{MOD}._default_run_bucket", side_effect=bucket_error)
                      if bucket_error else p["default_bucket"])
    with p["get_workflow"], p["get_pipeline"], p["get_asset"], default_bucket, p["asset_bucket"], \
            p["exists"], p["enforcer"], p["claims"], \
            patch(f"{MOD}._fetch_database_metadata", return_value=[]), \
            patch(f"{MOD}.s3c"), patch(f"{MOD}.sfn_client") as sfn, patch(f"{MOD}.dynamodb") as dynamo:
        sfn.start_execution.return_value = {"executionArn": "arn:exec"}
        dynamo.Table.return_value = MagicMock()
        response = ewv2.lambda_handler(t._event(body=body), MagicMock())
    return response, sfn


@pytest.mark.unit
class TestUnresolvableDefaultBucket:
    @pytest.mark.parametrize("error", [DefaultBucketNotFoundError("none"), DefaultBucketAmbiguousError("two")])
    def test_a_launch_answers_400_with_the_reason_and_starts_nothing(self, error):
        response, sfn = _execute(BODY, bucket_error=error)
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["message"] == DEFAULT_BUCKET_UNRESOLVED_MESSAGE
        sfn.start_execution.assert_not_called()

    def test_the_message_is_the_one_file_upload_gives(self):
        assert DEFAULT_BUCKET_UNRESOLVED_MESSAGE == "The workflow run bucket could not be resolved."


def _with_template_tags(tags, template_id=None, template_row=None):
    params = {"templateTags": tags}
    if template_id:
        params["templateId"] = template_id
    body = dict(BODY, pipelineExecutionParameters={"pipe1": params})
    p = t.TestExecuteOrchestration()._patches(workflow=WORKFLOW, pipeline=PIPELINE)
    if template_id:
        with patch(f"{MOD}._get_template_row", return_value=template_row), \
                patch(f"{MOD}._rehydrate_template_row", side_effect=lambda row, _bucket: row), \
                patch(f"{MOD}._load_tag_schema_fields",
                      return_value=[{"key": "T", "type": "string", "required": False}]):
            return _execute(body, p)
    return _execute(body, p)


@pytest.mark.unit
class TestIgnoredTemplateTags:
    def test_tags_without_a_template_warn_and_the_run_starts(self):
        response, sfn = _with_template_tags([{"key": "T", "value": "v"}])
        assert response["statusCode"] == 200
        sfn.start_execution.assert_called_once()
        warnings = json.loads(response["body"])["message"]["warnings"]
        assert warnings == ["pipeline 'db1:pipe1': templateTags were ignored because no template was selected."]

    def test_tags_with_a_template_give_no_warning(self):
        row = {"templateId": "tpl", "configBody": "{}", "configFormat": "json", "schemaVersion": 1}
        response, _sfn = _with_template_tags([{"key": "T", "value": "v"}], "tpl", row)
        assert response["statusCode"] == 200, response["body"]
        assert not json.loads(response["body"])["message"]["warnings"]

    def test_no_tags_give_no_warning(self):
        response, _sfn = _with_template_tags([])
        assert response["statusCode"] == 200
        assert not json.loads(response["body"])["message"]["warnings"]

    def test_one_warning_per_pipeline_however_many_steps_use_it(self):
        records = [{"databaseId": "db1", "pipelineId": "pipe1"}, {"databaseId": "db1", "pipelineId": "pipe1"}]
        warnings = ewv2._ignored_template_tag_warnings(
            records, {"pipe1": {"templateTags": [{"key": "T", "value": "v"}]}},
            {"db1:pipe1": {"templateId": "", "customTemplateOverrideUsed": False}})
        assert len(warnings) == 1

    def test_a_custom_override_uses_the_tags(self):
        records = [{"databaseId": "db1", "pipelineId": "pipe1"}]
        assert ewv2._ignored_template_tag_warnings(
            records, {"pipe1": {"templateTags": [{"key": "T", "value": "v"}]}},
            {"db1:pipe1": {"templateId": "", "customTemplateOverrideUsed": True}}) == []


@pytest.mark.unit
class TestFolderSelectionMetadata:
    SELECTED = [{"databaseId": "db", "assetId": "a1", "relativeFileKey": "/models/", "versionId": ""},
                {"databaseId": "db", "assetId": "a1", "relativeFileKey": "/f.glb", "versionId": ""}]
    ASSETS = {("db", "a1"): {"assetName": "A1"}}
    GATE = {"assetMetadata": True, "fileMetadata": True, "fileAttributes": True}

    def _envelope(self, selected):
        with patch(f"{MOD}._fetch_metadata", return_value=[]), \
                patch(f"{MOD}._fetch_file_metadata", return_value=[]) as file_reads:
            envelope = ewv2._build_grouped_metadata(selected, self.ASSETS, self.GATE, {"requestContext": {}})
        return envelope, file_reads

    def test_a_folder_makes_no_metadata_reads_and_a_file_makes_two(self):
        _envelope, reads = self._envelope(self.SELECTED)
        read_paths = [(c.args[2], c.args[3]) for c in reads.call_args_list]
        assert sorted(read_paths) == [("/f.glb", "attribute"), ("/f.glb", "metadata")]

    def test_the_folders_record_stays_with_no_metadata(self):
        envelope, _reads = self._envelope(self.SELECTED)
        files = {f["fileKey"]: f for f in envelope["assets"][0]["files"]}
        assert set(files) == {"/", "/models/", "/f.glb"}
        assert not files["/models/"].get("metadata") and not files["/models/"].get("attributes")

    def test_a_folder_only_selection_makes_zero_file_reads(self):
        _envelope, reads = self._envelope(self.SELECTED[:1])
        reads.assert_not_called()
