# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""processWorkflowExecutionOutput reads the reserved results object ``execution.outputs.json``.

A pipeline that writes files into the output asset itself (rather than staging them for the write-back)
lists them in this manifest. On the asset write-back path each entry that names a file of the output asset
becomes an output-file row (``directWrite``, or ``directWriteCopy`` for an unchanged copy) after the staged
rows; an entry that names no such file is dropped and counted in the result log. A malformed or oversized
manifest fails the run. The results-only path does not read it, and the manifest stays a results row.
"""

import json
import types
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.s3PathPatterns import EXECUTION_OUTPUTS_RESULTS_FILENAME
from backend.backend.models.executions import PipelineExecutionOutputFileRecord
from tests.handlers.workflows.test_processOutput_execution_status_file import (
    ASSET_BUCKET,
    RESULTS_PREFIX,
    RUN_BUCKET,
    _asset_event,
    _listing,
    _run_results_only,
    _s3_stub,
    _staged,
    po,
)

MANIFEST_KEY = RESULTS_PREFIX + EXECUTION_OUTPUTS_RESULTS_FILENAME
DEFAULT_ASSET = {"databaseId": "db1", "assetId": "asset1", "bucketId": "b1",
                 "assetLocation": {"Key": "assets/asset1/"}}


def _manifest(*entries, **extra):
    return json.dumps({"schemaVersion": 1, "directWrites": list(entries), **extra}).encode("utf-8")


def _run_with_manifest(objects, ranges=None, asset=None, keep=lambda key: True):
    """Drive the asset write-back path over staged ``objects``. Returns (record kwargs, reads, nested mock)."""
    s3, reads = _s3_stub(objects, ranges)
    nested = MagicMock(return_value=types.SimpleNamespace(keep=keep))
    with patch.object(po, "lookup_existing_asset", return_value=dict(asset or DEFAULT_ASSET)), \
         patch.object(po, "get_default_bucket_details",
                      return_value={"bucketId": "b1", "bucketName": ASSET_BUCKET, "baseAssetsPrefix": "assets/"}), \
         patch.object(po, "_fetch_execution_logs", return_value=("", "")), \
         patch.object(po, "verify_get_path_objects", side_effect=lambda _bucket, prefix: _listing(objects, prefix)), \
         patch.object(po, "process_metadata_file", return_value=[{"metadataKey": "k", "metadataValue": "v"}]), \
         patch.object(po, "nested_locations_of_asset", nested), \
         patch.object(po, "s3c", s3), \
         patch.object(po, "record_execution_outputs") as m_record:
        resp = po.lambda_handler(_asset_event(), MagicMock())
    assert resp["statusCode"] == 200
    assert m_record.call_count == 1
    return m_record.call_args.kwargs, reads, nested


def _direct_rows(kw):
    return [f for f in kw["output_files"] if f.get("fileType") in ("directWrite", "directWriteCopy")]


def _with_manifest(body):
    return _staged(extra={MANIFEST_KEY: body})


@pytest.mark.unit
class TestReservedName:
    def test_the_reserved_results_object_name(self):
        assert EXECUTION_OUTPUTS_RESULTS_FILENAME == "execution.outputs.json"


@pytest.mark.unit
class TestManifestShape:
    def test_a_minimal_manifest_parses(self):
        assert po._parse_execution_outputs_manifest(_manifest()) == {"schemaVersion": 1, "directWrites": []}

    def test_every_optional_field_parses(self):
        parsed = po._parse_execution_outputs_manifest(_manifest(
            {"relativeFileKey": "/a", "versionId": "v", "unchangedCopy": True, "bytes": 0},
            directWritesOmitted=4))
        assert parsed == {"schemaVersion": 1, "directWritesOmitted": 4, "directWrites": [
            {"relativeFileKey": "/a", "versionId": "v", "unchangedCopy": True, "bytes": 0}]}

    def test_unknown_fields_are_ignored(self):
        parsed = po._parse_execution_outputs_manifest(_manifest(
            {"relativeFileKey": "/a", "versionId": "v", "note": "x"}, producer="p"))
        assert parsed == {"schemaVersion": 1, "directWrites": [{"relativeFileKey": "/a", "versionId": "v"}]}

    @pytest.mark.parametrize("body", [
        b"not json",
        b"[]",
        json.dumps({"schemaVersion": 2, "directWrites": []}).encode(),
        json.dumps({"schemaVersion": True, "directWrites": []}).encode(),
        json.dumps({"directWrites": []}).encode(),
        json.dumps({"schemaVersion": 1}).encode(),
        json.dumps({"schemaVersion": 1, "directWrites": {}}).encode(),
        _manifest("not an object"),
        _manifest({"versionId": "v"}),
        _manifest({"relativeFileKey": "/a", "versionId": ""}),
        _manifest({"relativeFileKey": "/a", "versionId": "v", "bytes": -1}),
        _manifest({"relativeFileKey": "/a", "versionId": "v", "bytes": 1.5}),
        _manifest({"relativeFileKey": "/a", "versionId": "v", "bytes": True}),
        _manifest({"relativeFileKey": "/a", "versionId": "v", "unchangedCopy": "yes"}),
        _manifest(directWritesOmitted=-1),
        _manifest(directWritesOmitted="3"),
    ])
    def test_a_manifest_outside_v1_raises(self, body):
        with pytest.raises(ValueError):
            po._parse_execution_outputs_manifest(body)


@pytest.mark.unit
class TestAssetWriteBackPath:
    def test_entries_become_direct_write_rows_after_the_staged_rows(self):
        kw, _reads, _nested = _run_with_manifest(_with_manifest(_manifest(
            {"relativeFileKey": "/.vams-catalog/schema.json", "versionId": "v1", "bytes": 120},
            {"relativeFileKey": "/catalog/parts/p-0.parquet", "versionId": "v2", "unchangedCopy": True})))
        assert kw["output_files"][-2:] == [
            {"fileType": "directWrite", "relativeFilePath": ".vams-catalog/schema.json", "s3Bucket": ASSET_BUCKET,
             "s3Key": "assets/asset1/.vams-catalog/schema.json", "s3VersionId": "v1", "assetFileVersionId": "v1",
             "fileSize": 120},
            {"fileType": "directWriteCopy", "relativeFilePath": "catalog/parts/p-0.parquet",
             "s3Bucket": ASSET_BUCKET, "s3Key": "assets/asset1/catalog/parts/p-0.parquet", "s3VersionId": "v2",
             "assetFileVersionId": "v2"},
        ]
        assert kw["execution_status"] == "SUCCEEDED"

    def test_a_path_without_a_leading_slash_is_the_same_file(self):
        with_slash, _r, _n = _run_with_manifest(_with_manifest(_manifest(
            {"relativeFileKey": "/.vams-catalog/schema.json", "versionId": "v1"})))
        without, _r, _n = _run_with_manifest(_with_manifest(_manifest(
            {"relativeFileKey": ".vams-catalog/schema.json", "versionId": "v1"})))
        assert _direct_rows(with_slash) == _direct_rows(without) and _direct_rows(without)

    def test_an_asset_of_a_database_layout_registration_is_keyed_under_its_stored_location(self):
        asset = {**DEFAULT_ASSET, "assetLocation": {"Key": "team1/db1/asset1/"}}
        kw, _r, _n = _run_with_manifest(_with_manifest(_manifest(
            {"relativeFileKey": "/.vams-catalog/schema.json", "versionId": "v1"})), asset=asset)
        assert [r["s3Key"] for r in _direct_rows(kw)] == ["team1/db1/asset1/.vams-catalog/schema.json"]

    def test_the_manifest_is_read_once_with_a_bounded_range(self):
        ranges = []
        _run_with_manifest(_with_manifest(_manifest({"relativeFileKey": "/a.json", "versionId": "v1"})),
                           ranges=ranges)
        assert ranges.count((MANIFEST_KEY, "bytes=0-8388608")) == 1

    def _padded(self, size):
        body = _manifest({"relativeFileKey": "/a.json", "versionId": "v1"})
        return body + b" " * (size - len(body))

    def test_a_manifest_of_exactly_8_MiB_is_read(self):
        kw, _r, _n = _run_with_manifest(_with_manifest(self._padded(8 * 1024 * 1024)))
        assert kw["execution_status"] == "SUCCEEDED"
        assert len(_direct_rows(kw)) == 1

    def test_a_larger_file_is_an_ordinary_results_file_and_the_run_succeeds(self):
        kw, _r, _n = _run_with_manifest(_with_manifest(self._padded(8 * 1024 * 1024 + 1)))
        assert kw["execution_status"] == "SUCCEEDED"
        assert _direct_rows(kw) == []

    def test_a_malformed_file_is_an_ordinary_results_file_and_the_run_succeeds(self):
        kw, _r, _n = _run_with_manifest(_with_manifest(b"{"))
        assert kw["execution_status"] == "SUCCEEDED"
        assert _direct_rows(kw) == []

    def test_a_pipelines_own_file_of_the_reserved_name_is_an_ordinary_results_file(self):
        """A pipeline written before the name was reserved, writing its own report under it, keeps working: the
        run does not fail and the report is recorded as a results row."""
        body = json.dumps({"triangles": 18204, "status": "ok"}).encode()
        kw, _r, _n = _run_with_manifest(_with_manifest(body))
        assert kw["execution_status"] == "SUCCEEDED"
        assert not kw.get("execution_error")
        assert _direct_rows(kw) == []
        rows = {r["relativeFilePath"]: r for r in kw["output_results"]}
        assert json.loads(rows["/" + EXECUTION_OUTPUTS_RESULTS_FILENAME]["resultsContent"]) == json.loads(body)

    def test_the_manifest_is_still_recorded_as_a_results_row(self):
        body = _manifest({"relativeFileKey": "/a.json", "versionId": "v1"})
        kw, _r, _n = _run_with_manifest(_with_manifest(body))
        rows = {r["relativeFilePath"]: r for r in kw["output_results"]}
        assert json.loads(rows["/" + EXECUTION_OUTPUTS_RESULTS_FILENAME]["resultsContent"]) == json.loads(body)
        assert "/analysis-summary.json" in rows

    @pytest.mark.parametrize("path", [
        "/../x.csv", "/.vams-catalog/../../x", "/", "/.vams-catalog/", "s3://other/x", "s3:other/x", "https://h/x",
        "/output-asset-bucket/x", "/run-io-bucket/x",
    ])
    def test_a_path_that_is_not_a_file_of_the_asset_is_dropped_and_counted(self, path):
        kw, _r, _n = _run_with_manifest(_with_manifest(_manifest({"relativeFileKey": path, "versionId": "v1"})))
        assert _direct_rows(kw) == []
        assert po.DIRECT_WRITES_DROPPED_NOTE.format(count=1) in kw["result_log"]

    def test_a_file_of_the_asset_is_recorded_and_no_note_is_written(self):
        """Control for the drop test above."""
        kw, _r, _n = _run_with_manifest(_with_manifest(_manifest(
            {"relativeFileKey": "/catalog/ok.json", "versionId": "v1"})))
        assert len(_direct_rows(kw)) == 1
        assert "direct-write manifest entries" not in kw["result_log"]

    @pytest.mark.parametrize("path", ["//x.csv", "catalog//x", "/catalog//x"])
    def test_a_path_with_an_empty_segment_is_dropped_by_name_and_never_folded(self, path):
        objects = _with_manifest(_manifest({"relativeFileKey": path, "versionId": "v1"},
                                           {"relativeFileKey": "/x.csv", "versionId": "v2"}))
        with patch.object(po, "logger") as log:
            kw, _r, _n = _run_with_manifest(objects)
        assert [r["s3Key"] for r in _direct_rows(kw)] == ["assets/asset1/x.csv"]
        assert po.DIRECT_WRITES_DROPPED_NOTE.format(count=1) in kw["result_log"]
        tagged = [c for c in log.warning.call_args_list if "emptySegment" in str(c)]
        assert len(tagged) == 1

    def test_a_key_a_nested_location_holds_is_dropped(self):
        kw, _r, nested = _run_with_manifest(
            _with_manifest(_manifest({"relativeFileKey": "/catalog/ok.json", "versionId": "v1"},
                                     {"relativeFileKey": "/inner/n.csv", "versionId": "v2"})),
            keep=lambda key: not key.startswith("assets/asset1/inner/"))
        assert [r["relativeFilePath"] for r in _direct_rows(kw)] == ["catalog/ok.json"]
        assert po.DIRECT_WRITES_DROPPED_NOTE.format(count=1) in kw["result_log"]
        assert nested.call_count == 1
        assert nested.call_args.args[3] == ASSET_BUCKET

    def test_a_single_file_location_takes_no_direct_writes(self):
        asset = {**DEFAULT_ASSET, "assetLocation": {"Key": "assets/solo.glb"}}
        kw, _r, _n = _run_with_manifest(_with_manifest(_manifest(
            {"relativeFileKey": "/.vams-catalog/schema.json", "versionId": "v1"})), asset=asset)
        assert _direct_rows(kw) == []
        assert po.DIRECT_WRITES_DROPPED_NOTE.format(count=1) in kw["result_log"]

    def test_no_entries_reads_no_nested_locations(self):
        _kw, _r, nested = _run_with_manifest(_with_manifest(_manifest()))
        nested.assert_not_called()

    def test_the_omitted_count_is_passed_on(self):
        kw, _r, _n = _run_with_manifest(_with_manifest(_manifest(directWritesOmitted=3)))
        assert kw["direct_writes_omitted"] == 3
        kw, _r, _n = _run_with_manifest(_with_manifest(_manifest()))
        assert kw["direct_writes_omitted"] == 0

    def test_no_manifest_changes_nothing(self):
        kw, reads, nested = _run_with_manifest(_staged())
        assert _direct_rows(kw) == []
        assert kw["execution_status"] == "SUCCEEDED"
        assert kw["direct_writes_omitted"] == 0
        assert kw["result_log"] == "Workflow Execution Output Processing Complete"
        assert (RUN_BUCKET, MANIFEST_KEY) not in reads
        nested.assert_not_called()


@pytest.mark.unit
class TestResultsOnlyPath:
    def test_a_valid_manifest_records_no_direct_rows(self):
        kw, _reads = _run_results_only(_with_manifest(_manifest({"relativeFileKey": "/a.json", "versionId": "v1"})))
        assert not any(f.get("fileType", "").startswith("directWrite") for f in kw.get("output_files") or [])
        assert "/" + EXECUTION_OUTPUTS_RESULTS_FILENAME in {r["relativeFilePath"] for r in kw["output_results"]}

    def test_a_malformed_manifest_does_not_change_the_status(self):
        kw, _reads = _run_results_only(_with_manifest(b"{"))
        assert kw["execution_status"] == "SUCCEEDED"
        assert "/" + EXECUTION_OUTPUTS_RESULTS_FILENAME in {r["relativeFilePath"] for r in kw["output_results"]}


@pytest.mark.unit
class TestRowShape:
    def _row(self, file_size):
        return po.er.build_output_file_record(
            pipeline_execution_id="P1", file_type="directWrite", relative_file_path=".vams-catalog/schema.json",
            s3_bucket=ASSET_BUCKET, s3_key="assets/asset1/.vams-catalog/schema.json", file_size=file_size,
            content_type="", s3_version_id="v1", asset_file_version_id="v1")

    def test_a_sizeless_row_has_no_file_size(self):
        row = self._row(None)
        assert "fileSize" not in row
        assert row["assetFileVersionId"] == "v1"
        assert row["fileType:relativeFilePath"] == "directWrite:.vams-catalog/schema.json"

    def test_a_zero_size_is_kept(self):
        assert self._row(0)["fileSize"] == 0

    def test_the_model_reads_a_sizeless_row_as_zero(self):
        # Clients have always read 0 for an output row without a size; null would break the ones that
        # add or compare sizes.
        record = PipelineExecutionOutputFileRecord.parse_obj(self._row(None))
        assert record.fileSize == 0
        assert record.dict()["fileSize"] == 0


@pytest.mark.unit
class TestSortOrder:
    def test_direct_rows_sort_by_type_before_file_and_preview(self):
        keys = ["file:a.glb", "directWriteCopy:catalog/parts/p-0.parquet", "preview:a.glb.previewFile.png",
                "directWrite:.vams-catalog/schema.json", "directWrite:catalog/parts/p-1.parquet"]
        ordered = sorted(keys, key=lambda k: k.encode("utf-8"))
        types_in_order = [k.split(":", 1)[0] for k in ordered]
        assert types_in_order == ["directWrite", "directWrite", "directWriteCopy", "file", "preview"]

    def test_a_hyphenated_type_would_not_keep_that_order(self):
        """Negative control: the order depends on the type name."""
        assert "directWrite-copy:catalog/parts/p-0.parquet".encode() < "directWrite:.vams-catalog/schema.json".encode()

    def test_the_copy_type_extends_the_write_type_past_the_separator(self):
        copy, write = po.er.OUTPUT_FILE_TYPE_DIRECT_WRITE_COPY, po.er.OUTPUT_FILE_TYPE_DIRECT_WRITE
        assert copy.startswith(write) and copy[len(write)] > ":"
