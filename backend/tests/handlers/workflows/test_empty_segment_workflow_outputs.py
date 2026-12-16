# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow output staged for a file whose key has an empty segment is written to that file (#2126).

In an asset stored at ``A1/``, ``//x.glb`` is the file ``A1//x.glb`` and ``/x.glb`` the file ``A1/x.glb``
(#1977). A pipeline's output folder is read the way an asset folder is: the key below it is the output's path
in the asset without its leading ``/``. So ``files//x.glb`` is written to ``//x.glb`` and ``files/x.glb`` to
``/x.glb``. Output processing dropped every leading ``/`` of an output's path, so ``files//x.glb`` became a new
file ``/x.glb``, or a new version of that other file, and ``//x.glb`` never got it. The same held for the
output-file record, the next step's input list in a chained workflow, and a file-level metadata or attribute
output (``metadata//x.glb.metadata.json``). Paths without an empty segment are written and recorded as before.
"""

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# Sets every table name processWorkflowExecutionOutput reads at import, then imports it
from backend.tests.handlers.workflows.test_output_metadata_type_key import po  # noqa: E402
from backend.tests.handlers.workflows.test_processOutput_ingestion_outcome import (  # noqa: E402
    FILES_PREFIX, METADATA_PREFIX, RUN_BUCKET, _event)
from backend.backend.common.workflows import executionOutputs as eo  # noqa: E402
from backend.backend.common.workflows import executionRecords as er  # noqa: E402
from backend.tests.handlers.workflows.test_listExecutions_v2 import le  # noqa: E402

ASSET_BUCKET = "output-asset-bucket"
LOCATION = "A1/"
EMPTY_SEGMENT_FILE = "A1//x.glb"
ROOT_FILE = "A1/x.glb"


@pytest.mark.unit
class TestTheRecordedPath:
    @pytest.mark.parametrize("path, recorded", [
        ("/x.glb", "x.glb"),
        ("//x.glb", "//x.glb"),
        ("///x.glb", "///x.glb"),
        ("/a//b.glb", "a//b.glb"),
        ("/sub/x.glb", "sub/x.glb"),
        ("x.glb", "x.glb"),
        ("//sub/x.glb", "//sub/x.glb"),
        ("/", ""),
        ("", ""),
    ])
    def test_each_path_is_recorded_so_it_reads_back_as_itself(self, path, recorded):
        assert er.output_file_record_path(path) == recorded
        assert er.normalize_file_key(recorded) == er.normalize_file_key(path)


def _asset_bucket(s3, with_root_file):
    s3.create_bucket(Bucket=ASSET_BUCKET)
    s3.put_bucket_versioning(Bucket=ASSET_BUCKET, VersioningConfiguration={"Status": "Enabled"})
    s3.put_object(Bucket=ASSET_BUCKET, Key=EMPTY_SEGMENT_FILE, Body=b"input")
    if with_root_file:
        s3.put_object(Bucket=ASSET_BUCKET, Key=ROOT_FILE, Body=b"other")


def _versions(s3, key):
    listing = s3.list_object_versions(Bucket=ASSET_BUCKET, Prefix=key)
    return [v for v in listing.get("Versions", []) if v["Key"] == key]


def _body(s3, key):
    return s3.get_object(Bucket=ASSET_BUCKET, Key=key)["Body"].read()


def _fake_ingestion(s3, refused=()):
    """The upload completion as the file upload handler runs it: each relativeKey is resolved in the asset's
    location (common.assetLocations.object_key_for_request, which uploadFile.normalize_s3_path applies) and the
    staged object is copied there. A relativeKey in `refused` is answered as not written."""
    written = []

    def ingest(payload):
        results = []
        for f in json.loads(payload["body"])["files"]:
            if f["relativeKey"] in refused:
                results.append({"relativeKey": f["relativeKey"], "success": False, "error": "refused"})
                continue
            final_key = po.object_key_for_request(LOCATION, f["relativeKey"])
            s3.copy_object(Bucket=ASSET_BUCKET, Key=final_key,
                           CopySource={"Bucket": RUN_BUCKET, "Key": f["tempKey"]})
            written.append((f["relativeKey"], final_key))
            results.append({"relativeKey": f["relativeKey"], "success": True})
        return {"Payload": MagicMock(read=lambda: json.dumps({"statusCode": 200, "body": json.dumps(
            {"overallSuccess": not refused, "fileResults": results})}).encode("utf-8"))}
    return ingest, written


def _run_output_step(staged, with_root_file=True, extension="/", refused=()):
    """Run the end-state output step on the objects `staged` ({key below the files folder: body}) against a
    versioned moto asset bucket holding A1//x.glb (and A1/x.glb when `with_root_file`). Returns the moto
    client, the (relativeKey, final key) pairs written, and the record_execution_outputs keyword args."""
    s3 = boto3.client("s3", region_name="us-east-1")
    _asset_bucket(s3, with_root_file)
    s3.create_bucket(Bucket=RUN_BUCKET)
    for below, body in staged.items():
        s3.put_object(Bucket=RUN_BUCKET, Key=FILES_PREFIX + below, Body=body)
    ingest, written = _fake_ingestion(s3, refused)
    with patch.object(po, "s3c", s3), \
            patch.object(po, "lookup_existing_asset", return_value={
                "databaseId": "db1", "assetId": "A1", "bucketId": "b1", "assetLocation": {"Key": LOCATION}}), \
            patch.object(po, "get_default_bucket_details", return_value={
                "bucketId": "b1", "bucketName": ASSET_BUCKET, "baseAssetsPrefix": ""}), \
            patch.object(po, "_fetch_execution_logs", return_value=("", "")), \
            patch.object(po, "create_external_upload_record", return_value="upl-1"), \
            patch.object(po, "_stamp_output_objects", return_value=True), \
            patch.object(po, "_lambda_file_ingestion", side_effect=ingest), \
            patch.object(po, "record_execution_outputs") as m_record:
        po.lambda_handler(_event(outputAssetId="A1", filesPathKey=FILES_PREFIX,
                                 outputFileBaseExecutionPathExtension=extension), MagicMock())
    return s3, written, m_record.call_args.kwargs


def _recorded_files(kw):
    return sorted(f["relativeFilePath"] for f in kw["output_files"] if f["fileType"] == "file")


@pytest.mark.unit
class TestAnOutputIsWrittenToTheFileItIsStagedFor:
    @pytest.mark.parametrize("with_root_file", [True, False], ids=["asset-with-/x.glb", "asset-without-/x.glb"])
    def test_an_output_staged_at_the_empty_segment_path_is_a_new_version_of_that_file(self, with_root_file):
        with mock_aws():
            s3, written, kw = _run_output_step({"/x.glb": b"output"}, with_root_file=with_root_file)
            assert written == [("//x.glb", EMPTY_SEGMENT_FILE)]
            assert _body(s3, EMPTY_SEGMENT_FILE) == b"output"
            assert len(_versions(s3, EMPTY_SEGMENT_FILE)) == 2
            # The other file is untouched, or still absent
            if with_root_file:
                assert _body(s3, ROOT_FILE) == b"other"
                assert len(_versions(s3, ROOT_FILE)) == 1
            else:
                assert _versions(s3, ROOT_FILE) == []
            assert _recorded_files(kw) == ["//x.glb"]
            assert kw["execution_status"] == "SUCCEEDED"

    @pytest.mark.parametrize("with_root_file", [True, False], ids=["asset-with-/x.glb", "asset-without-/x.glb"])
    def test_an_output_staged_at_the_plain_path_is_written_as_before(self, with_root_file):
        with mock_aws():
            s3, written, kw = _run_output_step({"x.glb": b"output"}, with_root_file=with_root_file)
            assert written == [("/x.glb", ROOT_FILE)]
            assert _body(s3, ROOT_FILE) == b"output"
            assert len(_versions(s3, ROOT_FILE)) == (2 if with_root_file else 1)
            assert _body(s3, EMPTY_SEGMENT_FILE) == b"input"
            assert len(_versions(s3, EMPTY_SEGMENT_FILE)) == 1
            assert _recorded_files(kw) == ["x.glb"]

    def test_both_forms_in_one_run_each_reach_their_own_file(self):
        with mock_aws():
            s3, written, kw = _run_output_step({"/x.glb": b"for-empty", "x.glb": b"for-root"})
            assert sorted(written) == [("//x.glb", EMPTY_SEGMENT_FILE), ("/x.glb", ROOT_FILE)]
            assert _body(s3, EMPTY_SEGMENT_FILE) == b"for-empty"
            assert _body(s3, ROOT_FILE) == b"for-root"
            assert _recorded_files(kw) == ["//x.glb", "x.glb"]

    @pytest.mark.parametrize("below, relative_key, final_key, recorded", [
        ("//x.glb", "///x.glb", "A1///x.glb", "///x.glb"),
        ("a//b.glb", "/a//b.glb", "A1/a//b.glb", "a//b.glb"),
        ("sub/x.glb", "/sub/x.glb", "A1/sub/x.glb", "sub/x.glb"),
        ("/sub/x.glb", "//sub/x.glb", "A1//sub/x.glb", "//sub/x.glb"),
    ])
    def test_other_paths_keep_every_segment(self, below, relative_key, final_key, recorded):
        with mock_aws():
            s3, written, kw = _run_output_step({below: b"output"})
            assert written == [(relative_key, final_key)]
            assert _body(s3, EMPTY_SEGMENT_FILE) == b"input"
            assert _body(s3, ROOT_FILE) == b"other"
            assert _recorded_files(kw) == [recorded]

    def test_the_path_extension_goes_before_the_file_name_of_the_empty_segment_path(self):
        with mock_aws():
            s3, written, kw = _run_output_step({"/x.glb": b"output"}, extension="/exec-1/")
            assert written == [("//exec-1/x.glb", "A1//exec-1/x.glb")]
            assert _body(s3, ROOT_FILE) == b"other"
            assert _recorded_files(kw) == ["//exec-1/x.glb"]

    def test_a_refused_output_is_named_by_its_own_path(self):
        with mock_aws():
            s3, _written, kw = _run_output_step({"/x.glb": b"output"}, refused=("//x.glb",))
            assert kw["execution_status"] == "FAILED"
            assert "Writing output file '//x.glb' into the asset failed." in kw["execution_error"]
            assert _body(s3, ROOT_FILE) == b"other"

    @pytest.mark.parametrize("relative, expected", [
        ("//x.glb", EMPTY_SEGMENT_FILE), ("x.glb", ROOT_FILE), ("a//b.glb", "A1/a//b.glb")])
    def test_the_destination_check_names_the_recorded_path(self, relative, expected):
        # A retried attempt reads the destination to tell whether a taken-over output already landed
        asset = {"assetId": "A1", "assetLocation": {"Key": LOCATION}}
        assert po._destination_key({"relativeFilePath": relative}, asset, "") == expected


@pytest.mark.unit
class TestAFileMetadataOutputTargetsItsOwnFile:
    @pytest.mark.parametrize("below, extension, expected", [
        ("/x.glb.metadata.json", "/", "//x.glb"),
        ("/x.glb.attribute.json", "/", "//x.glb"),
        ("//x.glb.metadata.json", "/", "///x.glb"),
        ("/x.glb.metadata.json", "/exec-1/", "//exec-1/x.glb"),
        ("x.glb.metadata.json", "/", "x.glb"),
        ("a//b.glb.attribute.json", "/", "a//b.glb"),
        ("sub/x.glb.metadata.json", "/exec-1/", "sub/exec-1/x.glb"),
    ])
    def test_the_target_is_read_from_the_metadata_files_path(self, below, extension, expected):
        assert po.extract_file_path_from_metadata_filename(
            METADATA_PREFIX + below, METADATA_PREFIX, file_base_execution_path_extension=extension) == expected

    def _run(self, names):
        listing = {"Contents": [{"Key": METADATA_PREFIX + name, "Size": 5} for name in names]}
        with patch.object(po, "lookup_existing_asset", return_value={
                "databaseId": "db1", "assetId": "A1", "bucketId": "b1", "assetLocation": {"Key": LOCATION}}), \
                patch.object(po, "get_default_bucket_details", return_value={
                    "bucketId": "b1", "bucketName": ASSET_BUCKET, "baseAssetsPrefix": ""}), \
                patch.object(po, "_fetch_execution_logs", return_value=("", "")), \
                patch.object(po, "verify_get_path_objects", return_value=listing), \
                patch.object(po, "s3c") as s3c, \
                patch.object(po, "_lambda_metadata_service", return_value={"Payload": MagicMock(
                    read=lambda: json.dumps({"statusCode": 200, "body": "{}"}).encode("utf-8"))}) as m_service, \
                patch.object(po, "record_execution_outputs") as m_record:
            s3c.get_object.return_value = {"Body": MagicMock(read=lambda: json.dumps(
                {"metadata": [{"metadataKey": "color", "metadataValue": "red", "metadataValueType": "string"}]}
            ).encode("utf-8"))}
            po.lambda_handler(_event(outputAssetId="A1", metadataPathKey=METADATA_PREFIX), MagicMock())
        sent = sorted((json.loads(call.args[0]["body"])["filePath"], json.loads(call.args[0]["body"])["type"])
                      for call in m_service.call_args_list)
        targets = sorted({row["targetFilePath"] for row in m_record.call_args.kwargs["output_metadata"]})
        return sent, targets

    def test_metadata_and_attributes_for_the_empty_segment_file_reach_that_file(self):
        sent, targets = self._run(["/x.glb.metadata.json", "/x.glb.attribute.json"])
        assert sent == [("//x.glb", "attribute"), ("//x.glb", "metadata")]
        assert targets == ["//x.glb"]

    def test_metadata_for_the_plain_path_reaches_that_file_as_before(self):
        sent, targets = self._run(["x.glb.metadata.json", "x.glb.attribute.json"])
        assert sent == [("/x.glb", "attribute"), ("/x.glb", "metadata")]
        assert targets == ["/x.glb"]

    def test_both_forms_in_one_run_reach_their_own_files(self):
        sent, targets = self._run(["/x.glb.metadata.json", "x.glb.metadata.json"])
        assert sent == [("//x.glb", "metadata"), ("/x.glb", "metadata")]
        assert targets == ["//x.glb", "/x.glb"]


class _RecordingTable:
    def __init__(self):
        self.items = []

    def batch_writer(self, **_kwargs):
        table = self

        class _Writer:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def put_item(self, Item):
                table.items.append(Item)
        return _Writer()


@pytest.mark.unit
class TestAChainedStep:
    PREFIX = "out/files/"

    def _inputs(self, with_root_input):
        inputs = [{"relativePath": "//x.glb", "databaseId": "db1", "assetId": "A1", "bucket": ASSET_BUCKET,
                   "key": EMPTY_SEGMENT_FILE, "versionId": "v1"}]
        if with_root_input:
            inputs.insert(0, {"relativePath": "/x.glb", "databaseId": "db1", "assetId": "A1",
                              "bucket": ASSET_BUCKET, "key": ROOT_FILE, "versionId": "v1"})
        return inputs

    @pytest.mark.parametrize("below, path", [
        ("/x.glb", "//x.glb"), ("x.glb", "/x.glb"), ("//x.glb", "///x.glb"), ("a//b.glb", "/a//b.glb"),
        ("sub/x.glb", "/sub/x.glb")])
    def test_an_output_is_listed_at_the_path_it_is_written_to(self, below, path):
        assert eo._output_file_entry(self.PREFIX + below, self.PREFIX, "", 1)["relativePath"] == path

    @pytest.mark.parametrize("with_root_input", [True, False], ids=["inputs-/x.glb-and-//x.glb", "input-//x.glb"])
    def test_the_next_step_reads_the_output_in_place_of_its_own_input(self, with_root_input):
        listing = [eo._output_file_entry(self.PREFIX + "/x.glb", self.PREFIX, "v9", 5)]
        resolved = eo.resolve_manifest_input_files(
            MagicMock(), self._inputs(with_root_input), "run-bkt", self.PREFIX, current_output_files=listing)
        by_path = {e["relativePath"]: (e["bucket"], e["key"]) for e in resolved}
        expected = {"//x.glb": ("run-bkt", self.PREFIX + "/x.glb")}
        if with_root_input:
            expected["/x.glb"] = (ASSET_BUCKET, ROOT_FILE)
        assert by_path == expected

    @pytest.mark.parametrize("with_root_input", [True, False], ids=["inputs-/x.glb-and-//x.glb", "input-//x.glb"])
    def test_a_plain_path_output_shadows_or_adds_as_before(self, with_root_input):
        listing = [eo._output_file_entry(self.PREFIX + "x.glb", self.PREFIX, "v9", 5)]
        resolved = eo.resolve_manifest_input_files(
            MagicMock(), self._inputs(with_root_input), "run-bkt", self.PREFIX, current_output_files=listing)
        by_path = {e["relativePath"]: (e["bucket"], e["key"]) for e in resolved}
        assert by_path == {"/x.glb": ("run-bkt", self.PREFIX + "x.glb"), "//x.glb": (ASSET_BUCKET, EMPTY_SEGMENT_FILE)}

    def test_the_step_records_each_output_at_its_own_path(self):
        listing = [eo._output_file_entry(self.PREFIX + below, self.PREFIX, "v9", 5)
                   for below in ("/x.glb", "x.glb", "a//b.glb", "sub/x.glb")]
        table = _RecordingTable()
        dynamo = MagicMock()
        dynamo.Table.return_value = table
        eo.record_pipeline_output_files(dynamo, "t-of", "P1", "run-bkt", listing)
        assert sorted(item["relativeFilePath"] for item in table.items) == [
            "//x.glb", "a//b.glb", "sub/x.glb", "x.glb"]
        assert len({item["fileType:relativeFilePath"] for item in table.items}) == 4


@pytest.mark.unit
class TestTheExecutionViewJoinsTheRecordedPath:
    def test_each_recorded_output_is_joined_to_its_own_files_version(self, monkeypatch):
        history = [
            {"databaseId": "db1", "assetId": "A1", "filePath": "//x.glb", "versionId": "v-empty-segment"},
            {"databaseId": "db1", "assetId": "A1", "filePath": "/x.glb", "versionId": "v-root"},
        ]
        table = MagicMock()
        table.query.return_value = {"Items": history}
        monkeypatch.setattr(le, "asset_file_version_history_table", table)
        rows = [{"relativeFilePath": "//x.glb", "fileType": "file"},
                {"relativeFilePath": "x.glb", "fileType": "file"}]
        result = le._enrich_output_files_with_asset_versions(
            rows, "E1", {"outputLocationType": "asset", "outputDatabaseId": "db1", "outputAssetId": "A1"})
        assert [r["assetFileVersionId"] for r in result] == ["v-empty-segment", "v-root"]


@pytest.mark.unit
class TestALargeOutputOfTheEmptySegmentFile:
    """An output over the copy threshold is handed to a copy job; the job is asked for the output's own path, and
    finalize records the file and applies its deferred metadata there."""

    def _ingest(self):
        from backend.tests.copyEngineRouting import route_to_engine
        from backend.tests.handlers.workflows import test_processOutput_large_output_ingestion as large
        listing = {"Contents": [{"Key": FILES_PREFIX + "/big.e57", "Size": 3 * large.GIB}]}
        md_listing = {"Contents": [{"Key": METADATA_PREFIX + "/big.e57.metadata.json", "Size": 5}]}
        sent = []

        def ingest(payload):
            files = json.loads(payload["body"])["files"]
            sent.extend(f["relativeKey"] for f in files)
            return {"Payload": MagicMock(read=lambda: json.dumps({"statusCode": 200, "body": json.dumps({
                "overallSuccess": True, "fileResults": [
                    {"relativeKey": f["relativeKey"], "success": True, "largeFileAsynchronousHandling": True,
                     "ingestionJobId": "E1#abc"} for f in files]})}).encode("utf-8"))}

        with patch.object(po, "lookup_existing_asset", return_value={
                "databaseId": "db1", "assetId": "A1", "bucketId": "b1", "assetLocation": {"Key": LOCATION}}), \
                patch.object(po, "get_default_bucket_details", return_value={
                    "bucketId": "b1", "bucketName": ASSET_BUCKET, "baseAssetsPrefix": ""}), \
                patch.object(po, "_fetch_execution_logs", return_value=("", "")), \
                patch.object(po, "verify_get_path_objects",
                             side_effect=lambda _b, prefix: md_listing if prefix == METADATA_PREFIX else listing), \
                patch.object(po, "create_external_upload_record", return_value="upl-1"), \
                patch.object(po, "_stamp_output_objects", return_value=True), \
                patch.object(po, "_lambda_file_ingestion", side_effect=ingest), \
                patch.object(po, "process_metadata_file", return_value=large.APPLIED) as metadata, \
                patch.object(po, "record_execution_outputs"), \
                route_to_engine(po, MagicMock()), \
                patch.object(po, "_mark_ingesting", return_value=True), \
                patch.object(po.loc, "record_batch"), \
                patch.object(po, "s3c") as s3:
            po.lambda_handler(_event(outputAssetId="A1", filesPathKey=FILES_PREFIX, metadataPathKey=METADATA_PREFIX,
                                     awaitOutputIngestion=True), MagicMock())
        return sent, json.loads(s3.put_object.call_args.kwargs["Body"]), metadata

    def test_the_copy_job_is_asked_for_the_outputs_own_path(self):
        sent, state, metadata = self._ingest()
        assert sent == ["//big.e57"]
        assert po.object_key_for_request(LOCATION, sent[0]) == "A1//big.e57"
        assert state["pendingJobs"] == {"//big.e57": "E1#abc"}
        assert [d["relativeFilePath"] for d in state["collectedOutputFiles"]] == ["//big.e57"]
        # Its metadata waits for the copy, and names the same file
        metadata.assert_not_called()
        assert [(d["filePath"], d["type"]) for d in state["deferredMetadata"]] == [("//big.e57", "metadata")]

    def test_finalize_records_the_file_and_its_metadata_at_its_own_path(self):
        from backend.tests.handlers.workflows import test_processOutput_large_output_ingestion as large
        state = large._state(
            collectedOutputFiles=[{"fileType": "file", "relativeFilePath": "//big.e57",
                                   "s3Key": FILES_PREFIX + "/big.e57"}],
            pendingJobs={"//big.e57": "E1#abc"},
            deferredMetadata=[{"key": METADATA_PREFIX + "/big.e57.metadata.json", "filePath": "//big.e57",
                               "type": "metadata"}])
        # The copy engine reports the job by the path it was keyed by (every leading '/' dropped)
        result, (_e, _b, files, metadata_rows, _r, failures), metadata = large._finalize(
            {"big.e57": {"status": "SUCCEEDED", "destVersionId": "v9"}}, state=state)
        assert result["failedFiles"] == 0 and failures == []
        assert [(f["relativeFilePath"], f.get("ingestionStatus")) for f in files] == [("//big.e57", "SUCCEEDED")]
        assert metadata.call_args.args[5] == "//big.e57"
        assert {r["targetFilePath"] for r in metadata_rows} == {"//big.e57"}
