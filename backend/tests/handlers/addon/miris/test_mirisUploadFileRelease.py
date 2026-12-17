# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Miris upload's file release: the files a run is about to send to Miris pass the core download
checks (distributable asset, the asset's own keys, the version read exists, the extension and
content-type blocklist), one refused file refuses the run, and a released run writes one
file-download audit record per file. Nothing is recorded for a refused run."""

import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.miris import uploadFileRelease
from models.common import VAMSGeneralErrorResponse

from .conftest import real_blocklist_helper

pytestmark = pytest.mark.unit

DATABASE_ID = "db-1"
ASSET_ID = "asset-1"
BUCKET = "vams-asset-bucket"
ROOT = f"{ASSET_ID}/"
USER = "alice@example.com"
_UNSET = object()

REAL_IS_ALLOWED = real_blocklist_helper()


class FakeS3:
    """head_object over {(key, version): ContentType}; a str value is raised as that ClientError code."""

    def __init__(self, objects):
        self.objects = objects
        self.heads = []

    def head_object(self, Bucket, Key, VersionId=None):
        self.heads.append((Bucket, Key, VersionId))
        outcome = self.objects.get((Key, VersionId))
        if outcome is None:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        if outcome.startswith("error:"):
            raise ClientError({"Error": {"Code": outcome[len("error:"):]}}, "HeadObject")
        return {"ContentType": outcome}


def _asset(distributable=True, root_key=ROOT):
    return {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucketId": "bucket-1",
            "isDistributable": distributable, "assetLocation": {"Key": root_key}}


EXECUTION_ID = "0123456789abcdef0123456789abcdef"


def _event(files, bucket=BUCKET, cross_call=True, raw=None, user=USER, execution_id=EXECUTION_ID,
           on_behalf_of=_UNSET):
    body = raw if raw is not None else json.dumps(
        {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucket": bucket,
         "workflowExecutionId": execution_id, "files": files})
    event = {"body": body}
    if cross_call:
        event["lambdaCrossCall"] = {"userName": user} if user else {}
        if on_behalf_of is not _UNSET:
            event["lambdaCrossCall"]["onBehalfOf"] = on_behalf_of
    return event


def _execution(user=USER, status="RUNNING"):
    """The workflow execution row VAMS writes when the run starts."""
    return {"workflowExecutionId": EXECUTION_ID, "executionStatus": status,
            "triggeredByUserId": user}


def _input_row(database_id=DATABASE_ID, asset_id=ASSET_ID):
    return {"workflowExecutionId": EXECUTION_ID,
            "databaseId:assetId:inputAssetFileKey": f"{database_id}:{asset_id}:/scene.usda"}


TREE = [{"key": f"{ROOT}scene.usda", "versionId": "v-scene"},
        {"key": f"{ROOT}tex/albedo.png", "versionId": "v-tex"}]
CLEAN_OBJECTS = {(f"{ROOT}scene.usda", "v-scene"): "model/vnd.usda",
                 (f"{ROOT}tex/albedo.png", "v-tex"): "image/png"}


def _run(event, objects=None, asset=None, bucket_name=BUCKET, quarantine=None, failing=None,
         execution=_UNSET, inputs=_UNSET, module=None, audit=_UNSET):
    """Invoke the handler over fakes; `failing` names a read (a module attribute) that raises.

    `execution` is the recorded workflow execution row (None for none) and `inputs` its input rows
    matching the request's asset; by default a running execution of USER with the asset as input.
    `module` is the handler module (uploadFileRelease by default); `audit=None` keeps its own
    log_file_download_bulk instead of a MagicMock."""
    module = module or uploadFileRelease
    s3 = FakeS3(CLEAN_OBJECTS if objects is None else objects)
    audit = MagicMock() if audit is _UNSET else audit
    executions = MagicMock()
    execution = _execution() if execution is _UNSET else execution
    if isinstance(execution, Exception):
        executions.query.side_effect = execution
    else:
        executions.query.return_value = {"Items": [execution] if execution else []}
    execution_inputs = MagicMock()
    execution_inputs.query.return_value = {"Items": [_input_row()] if inputs is _UNSET else inputs}
    reads = {
        "get_asset_record": MagicMock(return_value=_asset() if asset is None else asset),
        "asset_bucket_name": MagicMock(return_value=bucket_name),
        "nested_locations_of_asset": MagicMock(return_value=None),
    }
    if failing:
        reads[failing] = MagicMock(side_effect=RuntimeError("ProvisionedThroughputExceeded"))
    if audit is not None:
        reads["log_file_download_bulk"] = audit
    with patch.object(module, "s3", s3), \
            patch.object(module, "executions_table", executions), \
            patch.object(module, "execution_inputs_table", execution_inputs), \
            patch.multiple(module, **reads), \
            patch.object(module, "check_quarantine_block", quarantine or MagicMock()), \
            patch.object(module, "validateUnallowedFileExtensionAndContentType", REAL_IS_ALLOWED):
        try:
            answer = module.lambda_handler(event, None)
        finally:
            _run.last_audit, _run.last_s3 = audit, s3
            _run.last_executions, _run.last_inputs = executions, execution_inputs
    return answer, s3, audit


def test_a_clean_tree_is_released_and_each_file_is_recorded_as_a_download():
    answer, s3, audit = _run(_event(TREE))

    assert answer == {"released": True, "fileCount": 2}
    # Each file is headed at the version the run read.
    assert sorted(s3.heads) == [(BUCKET, f"{ROOT}scene.usda", "v-scene"),
                                (BUCKET, f"{ROOT}tex/albedo.png", "v-tex")]
    audit.assert_called_once()
    event, database_id, asset_id, entries, custom = audit.call_args.args
    assert (database_id, asset_id) == (DATABASE_ID, ASSET_ID)
    assert event["lambdaCrossCall"]["userName"] == USER
    # The core bulk download's record: the file's path in the asset and the version served.
    assert sorted(entries, key=lambda e: e["filePath"]) == [
        {"filePath": "/scene.usda", "versionId": "v-scene"},
        {"filePath": "/tex/albedo.png", "versionId": "v-tex"},
    ]
    assert custom == {"downloadType": "mirisUpload"}


def test_a_referenced_file_with_a_blocked_content_type_refuses_the_whole_run():
    objects = {**CLEAN_OBJECTS, (f"{ROOT}tex/albedo.png", "v-tex"): "application/x-msdownload"}

    answer, _, audit = _run(_event(TREE), objects)

    assert answer["released"] is False
    assert answer["refusedCount"] == 1
    assert answer["refused"] == [{"key": f"{ROOT}tex/albedo.png",
                                  "reason": "Unallowed file extension or content type in asset file"}]
    audit.assert_not_called()


def test_a_root_with_a_blocked_content_type_is_refused():
    files = [{"key": f"{ROOT}single.usda", "versionId": "v1"}]

    answer, _, audit = _run(_event(files), {(f"{ROOT}single.usda", "v1"): "application/x-sh"})

    assert answer["released"] is False and answer["refused"][0]["key"] == f"{ROOT}single.usda"
    audit.assert_not_called()


def test_a_referenced_file_with_a_blocked_extension_is_refused_whatever_its_content_type():
    files = TREE + [{"key": f"{ROOT}tex/loader.bat", "versionId": "v-bat"}]
    objects = {**CLEAN_OBJECTS, (f"{ROOT}tex/loader.bat", "v-bat"): "image/png"}

    answer, _, audit = _run(_event(files), objects)

    assert answer["released"] is False
    assert [item["key"] for item in answer["refused"]] == [f"{ROOT}tex/loader.bat"]
    audit.assert_not_called()


def test_a_file_without_a_version_is_headed_at_its_current_version():
    files = [{"key": f"{ROOT}scene.usda", "versionId": ""}]

    answer, s3, audit = _run(_event(files), {(f"{ROOT}scene.usda", None): "model/vnd.usda"})

    assert answer["released"] is True
    assert s3.heads == [(BUCKET, f"{ROOT}scene.usda", None)]
    assert audit.call_args.args[3] == [{"filePath": "/scene.usda", "versionId": None}]


def test_a_non_distributable_asset_is_refused_before_any_file_is_read():
    answer, s3, audit = _run(_event(TREE), asset=_asset(distributable=False))

    assert answer["released"] is False and answer["message"] == "Asset not distributable"
    assert answer["refusedCount"] == 2
    assert s3.heads == []
    audit.assert_not_called()


def test_a_quarantined_asset_is_refused_before_any_file_is_read():
    quarantine = MagicMock(side_effect=VAMSGeneralErrorResponse("Asset is quarantined"))

    answer, s3, audit = _run(_event(TREE), quarantine=quarantine)

    quarantine.assert_called_once_with(DATABASE_ID, ASSET_ID)
    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()


def test_a_key_outside_the_asset_location_is_refused():
    files = TREE + [{"key": "other-asset/secret.png", "versionId": "v-other"}]
    objects = {**CLEAN_OBJECTS, ("other-asset/secret.png", "v-other"): "image/png",
               (f"{ROOT}other-asset/secret.png", "v-other"): "image/png"}

    answer, _, audit = _run(_event(files), objects)

    assert answer["released"] is False
    assert [item["key"] for item in answer["refused"]] == ["other-asset/secret.png"]
    audit.assert_not_called()


def test_files_in_another_bucket_are_refused():
    answer, s3, audit = _run(_event(TREE, bucket="another-bucket"))

    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()


def test_a_failed_head_is_a_check_that_cannot_run_and_raises():
    """An S3 error other than a missing file or version answers nothing about the file, so the function
    raises: the container reads the FunctionError and exits 1, never 20 (a refused file)."""
    objects = {(f"{ROOT}scene.usda", "v-scene"): "model/vnd.usda",
               (f"{ROOT}tex/albedo.png", "v-tex"): "error:InternalError"}

    with pytest.raises(Exception, match="1 of 2 files could not be checked") as raised:
        _run(_event(TREE), objects)
    assert raised.type.__name__ == "ReleaseCheckFailed"


def test_a_failed_head_raises_even_when_another_file_is_refused():
    objects = {(f"{ROOT}scene.usda", "v-scene"): "application/x-sh",
               (f"{ROOT}tex/albedo.png", "v-tex"): "error:SlowDown"}

    with pytest.raises(Exception, match="1 of 2 files could not be checked"):
        _run(_event(TREE), objects)


@pytest.mark.parametrize("failing", ["get_asset_record", "asset_bucket_name", "nested_locations_of_asset"])
def test_a_table_or_index_read_that_fails_raises_and_records_nothing(failing):
    with pytest.raises(RuntimeError, match="ProvisionedThroughputExceeded"):
        _run(_event(TREE), failing=failing)
    _run.last_audit.assert_not_called()


def test_a_missing_version_is_a_refused_file_not_a_failed_check():
    objects = {(f"{ROOT}scene.usda", "v-scene"): "model/vnd.usda"}

    answer, _, audit = _run(_event(TREE), objects)

    assert answer["released"] is False
    assert answer["refused"] == [{"key": f"{ROOT}tex/albedo.png", "reason": "File not found in S3"}]
    audit.assert_not_called()


def test_a_delete_marker_version_is_refused():
    objects = {**CLEAN_OBJECTS, (f"{ROOT}tex/albedo.png", "v-tex"): "error:405"}

    answer, _, audit = _run(_event(TREE), objects)

    assert answer["released"] is False
    assert answer["refused"] == [{"key": f"{ROOT}tex/albedo.png",
                                  "reason": "File version has been archived and cannot be downloaded"}]
    audit.assert_not_called()


def test_the_null_version_is_checked_as_sent_and_refused_when_blocked():
    """The object written before the bucket was versioned keeps the version "null"; a newer upload does
    not replace it. Its content type, not the current version's, decides."""
    files = [{"key": f"{ROOT}scene.usda", "versionId": "null"}]
    objects = {(f"{ROOT}scene.usda", "null"): "application/x-msdownload",
               (f"{ROOT}scene.usda", None): "model/vnd.usda"}

    answer, s3, audit = _run(_event(files), objects)

    assert s3.heads == [(BUCKET, f"{ROOT}scene.usda", "null")]
    assert answer["released"] is False and answer["refused"][0]["key"] == f"{ROOT}scene.usda"
    audit.assert_not_called()


def test_an_allowed_null_version_is_released_and_recorded_as_null():
    files = [{"key": f"{ROOT}scene.usda", "versionId": "null"}]
    objects = {(f"{ROOT}scene.usda", "null"): "model/vnd.usda",
               (f"{ROOT}scene.usda", None): "application/x-msdownload"}

    answer, s3, audit = _run(_event(files), objects)

    assert answer == {"released": True, "fileCount": 1}
    assert s3.heads == [(BUCKET, f"{ROOT}scene.usda", "null")]
    assert audit.call_args.args[3] == [{"filePath": "/scene.usda", "versionId": "null"}]


def test_an_event_that_is_not_a_cross_call_is_refused():
    answer, s3, audit = _run(_event(TREE, cross_call=False))

    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()


@pytest.mark.parametrize("raw", ["not json", json.dumps({"databaseId": DATABASE_ID}),
                                 # Every other field is valid, so only the empty file list refuses it.
                                 json.dumps({"databaseId": DATABASE_ID, "assetId": ASSET_ID,
                                             "bucket": BUCKET, "workflowExecutionId": EXECUTION_ID,
                                             "files": []})],
                         ids=["not-json", "missing-fields", "no-files"])
def test_a_request_that_does_not_parse_raises(raw):
    """A request the model refuses (for example a tree over the file limit) is a release that cannot
    be checked: the function raises, so the run exits 1, not 20."""
    with pytest.raises((uploadFileRelease.ValidationError, ValueError)):
        _run(_event(TREE, raw=raw))
    assert _run.last_s3.heads == []
    _run.last_audit.assert_not_called()


def test_a_tree_over_the_file_limit_raises():
    from models.addon.miris import MAX_UPLOAD_RELEASE_FILES

    files = [{"key": f"{ROOT}f{i}.png", "versionId": "v"} for i in range(MAX_UPLOAD_RELEASE_FILES + 1)]
    with pytest.raises((uploadFileRelease.ValidationError, ValueError)):
        _run(_event(files))
    assert _run.last_s3.heads == []
    _run.last_audit.assert_not_called()


def test_the_audit_records_name_the_user_the_execution_records():
    event = _event(TREE)
    answer, _, audit = _run(event)

    assert answer["released"] is True
    # The request's own event, which its audit context was opened for.
    assert audit.call_args.args[0] is event
    assert event["lambdaCrossCall"]["userName"] == USER
    query = _run.last_executions.query.call_args.kwargs
    assert query["KeyConditionExpression"].get_expression()["values"][1] == EXECUTION_ID


def test_a_run_with_no_user_is_the_system_user_its_execution_records():
    event = _event(TREE, user=None)
    answer, _, audit = _run(event, execution=_execution(user="SYSTEM_USER"))

    assert answer["released"] is True
    assert audit.call_args.args[0] is event
    assert event["lambdaCrossCall"]["userName"] == "SYSTEM_USER"


@pytest.mark.parametrize("cross_call", [{}, {"userName": ""}, None],
                         ids=["no-user-name", "empty-user-name", "not-an-object"])
def test_a_run_that_names_no_user_is_the_user_its_execution_records(cross_call):
    """A cross-call that names no user runs as the user the execution records, and its records name
    that user."""
    event = _event(TREE, cross_call=False)
    event["lambdaCrossCall"] = cross_call
    answer, _, audit = _run(event, execution=_execution(user=USER))

    assert answer == {"released": True, "fileCount": 2}
    assert audit.call_args.args[0] is event
    assert event["lambdaCrossCall"]["userName"] == USER


@pytest.mark.parametrize("claimed, recorded", [
    ("mallory@example.com", USER),
    (USER, "SYSTEM_USER"),
], ids=["other-user", "user-for-a-system-run"])
def test_a_run_naming_another_user_than_its_execution_records_is_refused(claimed, recorded):
    answer, s3, audit = _run(_event(TREE, user=claimed), execution=_execution(user=recorded))

    assert answer["released"] is False
    assert answer["message"] == uploadFileRelease.MSG_USER_MISMATCH
    assert s3.heads == []
    audit.assert_not_called()


def test_a_run_whose_execution_names_no_user_is_the_system_users():
    """An execution row without triggeredByUserId is a system run: a user the container names is
    refused, not taken."""
    execution = _execution()
    del execution["triggeredByUserId"]
    answer, s3, audit = _run(_event(TREE, user=USER), execution=execution)

    assert (answer["released"], answer["message"]) == (False, uploadFileRelease.MSG_USER_MISMATCH)
    assert s3.heads == []
    audit.assert_not_called()


@pytest.mark.parametrize("user, on_behalf_of, recorded", [
    (USER, "mallory@example.com", USER),
    (None, "mallory@example.com", USER),
    (None, USER, "SYSTEM_USER"),
    (USER, "", USER),
], ids=["other-user", "other-user-without-user-name", "user-for-a-system-run", "empty"])
def test_a_run_on_behalf_of_another_user_than_its_execution_records_is_refused(user, on_behalf_of, recorded):
    """The audit record's actor names the cross-call's onBehalfOf when it carries one, so it must be
    the recorded user too."""
    answer, s3, audit = _run(_event(TREE, user=user, on_behalf_of=on_behalf_of),
                             execution=_execution(user=recorded))

    assert (answer["released"], answer["message"]) == (False, uploadFileRelease.MSG_USER_MISMATCH)
    assert s3.heads == []
    audit.assert_not_called()


def test_a_run_on_behalf_of_the_user_its_execution_records_is_released():
    event = _event(TREE, on_behalf_of=USER)
    answer, _, audit = _run(event)

    assert answer == {"released": True, "fileCount": 2}
    assert audit.call_args.args[0] is event
    assert event["lambdaCrossCall"] == {"userName": USER, "onBehalfOf": USER}


@pytest.mark.parametrize("execution", [None, _execution(status="SUCCEEDED"), _execution(status="ABORTED"),
                                       _execution(status="SKIPPED")],
                         ids=["not-recorded", "succeeded", "aborted", "skipped"])
def test_a_run_whose_execution_is_not_in_progress_is_refused(execution):
    answer, s3, audit = _run(_event(TREE), execution=execution)

    assert (answer["released"], answer["message"]) == (False, uploadFileRelease.MSG_RUN_NOT_RECORDED)
    assert s3.heads == []
    audit.assert_not_called()


def test_an_asset_that_is_not_an_input_of_the_run_is_refused():
    answer, s3, audit = _run(_event(TREE), inputs=[])

    assert (answer["released"], answer["message"]) == (False, uploadFileRelease.MSG_ASSET_NOT_RUN_INPUT)
    assert s3.heads == []
    audit.assert_not_called()


def test_the_input_check_reads_only_the_request_asset_of_the_run():
    _run(_event(TREE))

    condition = _run.last_inputs.query.call_args.kwargs["KeyConditionExpression"].get_expression()
    execution_key, asset_prefix = condition["values"]
    assert execution_key.get_expression()["values"][1] == EXECUTION_ID
    # The trailing ":" keeps "asset-1" from matching the rows of "asset-10".
    assert asset_prefix.get_expression()["operator"] == "begins_with"
    assert asset_prefix.get_expression()["values"][1] == f"{DATABASE_ID}:{ASSET_ID}:"


def test_a_request_without_its_execution_id_raises():
    with pytest.raises((uploadFileRelease.ValidationError, ValueError)):
        _run(_event(TREE, execution_id=None))
    assert _run.last_s3.heads == []
    _run.last_audit.assert_not_called()


def test_a_failed_execution_read_raises_and_releases_nothing():
    """A run whose execution cannot be read is a release that cannot be checked (exit 1)."""
    with pytest.raises(RuntimeError):
        _run(_event(TREE), execution=RuntimeError("ProvisionedThroughputExceeded"))
    assert _run.last_s3.heads == []
    _run.last_audit.assert_not_called()
