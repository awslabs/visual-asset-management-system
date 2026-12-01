# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Every file version and delete marker shows a change source (#2151).

A file written straight to the asset bucket carries no ``vams-changesource`` metadata. The file routes give each
version one change source, by one rule: its file version history row when it has one; else the change source
the version's own metadata names (a VAMS write whose row is missing keeps what VAMS stamped on it); else
``direct``. A delete marker carries no metadata, so one without a row is ``direct``.

The list paths stay bounded: a version with a row costs no S3 call, a version without one costs one HeadObject
of that version, and the listing reads its archived files' rows with BatchGetItem, never one read per file.
"""

import os
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402

BUCKET = "asset-bucket"
BASE_KEY = "proj/x1/"
FULL_KEY = "proj/x1/a.glb"
CLAIMS = {"tokens": ["alice"]}
HISTORY_TABLE = "history-table"


def _row(version_id, path="/a.glb", **fields):
    return {"databaseId:assetId:filePath": f"db1:x1:{path}", "databaseId:assetId": "db1:x1", "filePath": path,
            "versionId": version_id, **fields}


class _HistoryTable:
    """The history table: the asset's rows (version list) and one row (file info)."""

    def __init__(self, rows):
        self.rows = rows
        self.get_item_calls = []

    def query(self, **kwargs):
        return {"Items": [dict(r) for r in self.rows]}

    def get_item(self, Key, **kwargs):
        self.get_item_calls.append(Key)
        for row in self.rows:
            if (row["databaseId:assetId:filePath"], row["versionId"]) == (Key["databaseId:assetId:filePath"],
                                                                         Key["versionId"]):
                return {"Item": dict(row)}
        return {}


class _DynamoResource:
    """The DynamoDB resource's BatchGetItem over the history rows."""

    def __init__(self, rows):
        self.rows = rows
        self.batch_calls = []

    def batch_get_item(self, RequestItems):
        keys = RequestItems[HISTORY_TABLE]["Keys"]
        self.batch_calls.append(keys)
        found = [dict(r) for r in self.rows
                 if {"databaseId:assetId:filePath": r["databaseId:assetId:filePath"], "versionId": r["versionId"]}
                 in keys]
        return {"Responses": {HISTORY_TABLE: found}, "UnprocessedKeys": {}}


def _version(version_id, latest=False):
    return {"Key": FULL_KEY, "VersionId": version_id, "IsLatest": latest, "Size": 4, "ETag": '"e"',
            "LastModified": datetime(2026, 11, 30, 10, int(version_id[-1]))}


def _marker(version_id, latest=False):
    return {"Key": FULL_KEY, "VersionId": version_id, "IsLatest": latest,
            "LastModified": datetime(2026, 11, 30, 11, int(version_id[-1]))}


class _S3:
    """head_object answers the current object (no VersionId) and each version by id."""

    def __init__(self, current, by_version, archived=False):
        self.current = current
        self.by_version = by_version
        self.archived = archived
        self.version_heads = []

    def head_object(self, Bucket, Key, VersionId=None, **kwargs):
        if VersionId is None:
            if self.archived:
                raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
            return {"ContentLength": 4, "ContentType": "model/gltf-binary", "LastModified": datetime(2026, 11, 30),
                    "ETag": '"e"', **self.current}
        self.version_heads.append(VersionId)
        return {"VersionId": VersionId, "Metadata": self.by_version.get(VersionId, {})}

    def list_objects_v2(self, **kwargs):
        return {"Contents": []}

    def get_paginator(self, name):
        paginator = MagicMock()
        paginator.paginate.return_value = []
        return paginator


def _file_info(monkeypatch, rows, entries, s3, include_versions):
    from backend.backend.handlers.assets import assetFiles as af

    monkeypatch.setattr(af, "s3_client", s3)
    monkeypatch.setattr(af, "list_all_object_versions", lambda bucket, key, client=None, **kw: {
        "Versions": [e for e in entries if "Size" in e], "DeleteMarkers": [e for e in entries if "Size" not in e]})
    table = _HistoryTable(rows)
    monkeypatch.setattr(af, "asset_file_version_history_table", table)
    monkeypatch.setattr(af, "asset_file_version_history_table_name", HISTORY_TABLE)
    versions_table = MagicMock()
    versions_table.query.return_value = {"Items": []}
    monkeypatch.setattr(af, "asset_version_files_table", versions_table, raising=False)
    monkeypatch.setattr(af, "get_asset_with_permissions",
                        lambda databaseId, assetId, op, claims, include_archived=False: {"assetId": assetId})
    monkeypatch.setattr(af, "get_asset_s3_location", lambda asset: (BUCKET, BASE_KEY))
    monkeypatch.setattr(af, "is_file_archived", lambda bucket, key, version_id=None: s3.archived)
    monkeypatch.setattr(af, "find_newest_preview_file_for_base", lambda bucket, key: None)
    return af.get_file_info("db1", "x1", "/a.glb", include_versions, CLAIMS), table


@pytest.mark.unit
class TestFileInfoOfADirectWrite:
    @pytest.mark.parametrize("include_versions", [True, False], ids=["with-versions", "info-only"])
    def test_a_version_with_no_metadata_and_no_row_is_direct(self, monkeypatch, include_versions):
        s3 = _S3({"VersionId": "v1", "Metadata": {}}, {})
        response, _ = _file_info(monkeypatch, [], [_version("v1", latest=True)], s3, include_versions)

        assert response.changeSource == "direct"
        assert response.changeUserId is None
        if include_versions:
            assert [v.changeSource for v in response.versions] == ["direct"]

    @pytest.mark.parametrize("include_versions", [True, False], ids=["with-versions", "info-only"])
    def test_bucket_syncs_direct_row_is_shown(self, monkeypatch, include_versions):
        s3 = _S3({"VersionId": "v1", "Metadata": {}}, {})
        response, _ = _file_info(monkeypatch, [_row("v1", changeSource="direct")], [_version("v1", latest=True)],
                                 s3, include_versions)

        assert response.changeSource == "direct"

    def test_a_vams_version_without_a_row_keeps_its_stamped_source(self, monkeypatch):
        s3 = _S3({"VersionId": "v1", "Metadata": {"vams-changesource": "upload", "vams-changeuserid": "alice"}}, {})
        response, _ = _file_info(monkeypatch, [], [_version("v1", latest=True)], s3, include_versions=False)

        assert response.changeSource == "upload" and response.changeUserId == "alice"


@pytest.mark.unit
class TestTheVersionListGivesEveryVersionASource:
    ENTRIES = [_version("v4", latest=True), _version("v3"), _version("v2"), _version("v1"),
               _marker("m1"), _marker("m2")]
    ROWS = [
        _row("v4", changeSource="upload", changeUserId="alice"),
        _row("m1", changeSource="fileArchive", changeUserId="bob"),
    ]
    METADATA = {
        "v3": {"vams-changesource": "workflowExecution", "vams-changeuserid": "SYSTEM_USER",
               "vams-changeworkflowid": "wf1", "vams-changeworkflowexecutionid": "ex1"},
        "v2": {},
        "v1": {"vams-changesource": "fileCopy", "vams-changeassetidfrom": "x0", "vams-changedatabaseidfrom": "db0",
               "vams-changeassetfilepathfrom": "/b.glb", "vams-changeassetfileversionfrom": "s9"},
    }

    def _versions(self, monkeypatch):
        s3 = _S3({"VersionId": "v4", "Metadata": {"vams-changesource": "upload"}}, self.METADATA)
        response, _ = _file_info(monkeypatch, self.ROWS, self.ENTRIES, s3, include_versions=True)
        return {v.versionId: v for v in response.versions}, s3

    def test_each_version_and_marker_has_a_change_source(self, monkeypatch):
        versions, _ = self._versions(monkeypatch)

        assert versions["v4"].changeSource == "upload" and versions["v4"].changeUserId == "alice"
        assert versions["v3"].changeSource == "workflowExecution"
        assert versions["v3"].changeWorkflowExecutionId == "ex1" and versions["v3"].changeWorkflowId == "wf1"
        assert versions["v2"].changeSource == "direct" and versions["v2"].changeUserId is None
        assert versions["v1"].changeSource == "fileCopy" and versions["v1"].changeAssetFileVersionFrom == "s9"
        assert versions["m1"].changeSource == "fileArchive" and versions["m1"].changeUserId == "bob"
        assert versions["m2"].changeSource == "direct"
        assert all(v.changeSource for v in versions.values())

    def test_only_versions_without_a_row_are_read_from_s3(self, monkeypatch):
        _, s3 = self._versions(monkeypatch)

        # v4 and the markers have rows or no metadata to read; one HeadObject per other version
        assert sorted(s3.version_heads) == ["v1", "v2", "v3"]


@pytest.mark.unit
class TestAnArchivedFilesCurrentVersionIsItsMarker:
    @pytest.mark.parametrize("rows,expected", [
        ([_row("m2", changeSource="fileArchive", changeUserId="bob")], "fileArchive"),
        ([], "direct"),
    ], ids=["vams-archive", "direct-delete"])
    @pytest.mark.parametrize("include_versions", [True, False], ids=["with-versions", "info-only"])
    def test_the_marker_names_the_change_source(self, monkeypatch, rows, expected, include_versions):
        s3 = _S3({}, {"v1": {}}, archived=True)
        response, _ = _file_info(monkeypatch, rows, [_version("v1"), _marker("m2", latest=True)], s3,
                                 include_versions)

        assert response.isArchived is True
        assert response.changeSource == expected
        if include_versions:
            assert {v.versionId: v.changeSource for v in response.versions} == {"v1": "direct", "m2": expected}


def _listing(monkeypatch, rows, contents, metadata, version_pages=None, include_archived=False):
    from backend.backend.handlers.assets import assetFiles as af

    s3 = MagicMock()
    s3.list_objects_v2.return_value = {"Contents": contents}
    s3.head_object.side_effect = lambda Bucket, Key, **kw: {"VersionId": "v1", "Metadata": metadata.get(Key, {})}
    s3.get_paginator.return_value.paginate.return_value = version_pages or []
    monkeypatch.setattr(af, "s3_client", s3)
    table = _HistoryTable(rows)
    monkeypatch.setattr(af, "asset_file_version_history_table", table)
    monkeypatch.setattr(af, "asset_file_version_history_table_name", HISTORY_TABLE)
    resource = _DynamoResource(rows)
    monkeypatch.setattr(af, "dynamodb", resource)
    result = af.list_s3_objects_with_archive_status(BUCKET, BASE_KEY, {}, include_archived=include_archived,
                                                    basic_mode=False, history_owner=("db1", "x1"))
    return {item["key"]: item for item in result["items"]}, table, resource, s3


def _object(key):
    return {"Key": key, "Size": 4, "ETag": '"e"', "LastModified": datetime(2026, 11, 30), "StorageClass": "STANDARD"}


@pytest.mark.unit
class TestTheListingGivesEveryFileASource:
    def test_a_direct_write_is_listed_as_direct(self, monkeypatch):
        items, table, resource, _ = _listing(
            monkeypatch, [], [_object("proj/x1/direct.bin"), _object("proj/x1/up.bin")],
            {"proj/x1/up.bin": {"vams-changesource": "upload", "vams-changeuserid": "alice"}})

        assert items["proj/x1/direct.bin"]["changeSource"] == "direct"
        assert items["proj/x1/direct.bin"]["changeUserId"] is None
        assert items["proj/x1/up.bin"]["changeSource"] == "upload"
        # A live file costs only the HeadObject the listing already makes
        assert table.get_item_calls == [] and resource.batch_calls == []

    def test_archived_files_take_their_markers_rows_in_one_batch(self, monkeypatch):
        markers = [{"Key": f"proj/x1/{name}", "VersionId": f"m-{name}", "IsLatest": True,
                    "LastModified": datetime(2026, 11, 30)} for name in ("arch.bin", "gone.bin")]
        rows = [_row("m-arch.bin", path="/arch.bin", changeSource="fileArchive", changeUserId="bob")]
        items, table, resource, s3 = _listing(monkeypatch, rows, [], {},
                                              version_pages=[{"DeleteMarkers": markers, "Versions": []}],
                                              include_archived=True)

        assert items["proj/x1/arch.bin"]["changeSource"] == "fileArchive"
        assert items["proj/x1/arch.bin"]["changeUserId"] == "bob"
        assert items["proj/x1/gone.bin"]["changeSource"] == "direct"
        assert len(resource.batch_calls) == 1 and len(resource.batch_calls[0]) == 2
        assert table.get_item_calls == []
        s3.head_object.assert_not_called()


@pytest.mark.unit
class TestTheAssetVersionListingShowsTheSnapshotVersionsSource:
    def test_each_file_shows_the_source_of_the_version_the_snapshot_holds(self, monkeypatch):
        from backend.backend.handlers.assets import assetFiles as af
        from backend.backend.models.assetsV3 import ListAssetFilesRequestModel

        monkeypatch.setattr(af, "validate_asset_version_exists", lambda *a, **kw: None)
        monkeypatch.setattr(af, "get_asset_file_versions", lambda *a, **kw: {"files": [
            {"relativeKey": "a.glb", "versionId": "v1", "size": 4, "lastModified": "2026-11-30T10:00:00"},
            {"relativeKey": "b.glb", "versionId": "w1", "size": 4, "lastModified": "2026-11-30T10:00:00"},
        ]})
        monkeypatch.setattr(af, "nested_locations_for", lambda *a, **kw: None)
        monkeypatch.setattr(af, "list_s3_objects_with_archive_status", lambda *a, **kw: {"items": [
            {"fileName": n, "key": f"proj/x1/{n}", "relativePath": f"/{n}", "isFolder": False, "size": 4,
             "dateCreatedCurrentVersion": "2026-11-30T12:00:00", "versionId": "current", "isArchived": False,
             "changeSource": "upload", "changeUserId": "carol"} for n in ("a.glb", "b.glb")]})
        s3 = _S3({}, {"w1": {}})
        monkeypatch.setattr(af, "s3_client", s3)
        monkeypatch.setattr(af, "asset_file_version_history_table_name", HISTORY_TABLE)
        monkeypatch.setattr(af, "dynamodb", _DynamoResource([_row("v1", changeSource="fileRevert",
                                                                  changeUserId="dave")]))

        response = af.list_asset_files_from_version(
            "db1", "x1", {"assetId": "x1"}, BUCKET, BASE_KEY,
            ListAssetFilesRequestModel(assetVersionId="2", basic=False))

        items = {item.relativePath: item for item in response.items}
        assert (items["/a.glb"].changeSource, items["/a.glb"].changeUserId) == ("fileRevert", "dave")
        assert (items["/b.glb"].changeSource, items["/b.glb"].changeUserId) == ("direct", None)
        assert s3.version_heads == ["w1"]


# --- A read that fails never becomes direct (#2151, in-dev D3) ------------------------------------------------

_THROTTLED = ClientError({"Error": {"Code": "SlowDown", "Message": "Reduce your request rate"}}, "HeadObject")


class _FailingS3(_S3):
    """head_object of a version raises for the version ids in `failing`."""

    def __init__(self, current, by_version, failing, archived=False):
        super().__init__(current, by_version, archived=archived)
        self.failing = set(failing)

    def head_object(self, Bucket, Key, VersionId=None, **kwargs):
        if VersionId in self.failing:
            self.version_heads.append(VersionId)
            raise _THROTTLED
        return super().head_object(Bucket, Key, VersionId=VersionId, **kwargs)


class _FailingHistory(_HistoryTable):
    def query(self, **kwargs):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "Query")

    def get_item(self, Key, **kwargs):
        self.get_item_calls.append(Key)
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "GetItem")


@pytest.mark.unit
class TestAReadErrorLeavesTheChangeSourceUnknown:
    def test_a_version_whose_head_object_fails_has_no_change_source(self, monkeypatch):
        s3 = _FailingS3({"VersionId": "v2", "Metadata": {"vams-changesource": "upload"}}, {"v1": {}}, failing={"v1"})
        response, _ = _file_info(monkeypatch, [_row("v2", changeSource="upload")],
                                 [_version("v2", latest=True), _version("v1")], s3, include_versions=True)

        versions = {v.versionId: v for v in response.versions}
        assert versions["v1"].changeSource is None
        assert versions["v2"].changeSource == "upload"

    def test_a_failed_history_query_leaves_every_version_and_marker_unknown(self, monkeypatch):
        from backend.backend.handlers.assets import assetFiles as af

        s3 = _S3({"VersionId": "v1", "Metadata": {}}, {"v1": {}})
        entries = [_version("v1", latest=True), _marker("m1")]
        _file_info(monkeypatch, [], entries, s3, include_versions=True)
        monkeypatch.setattr(af, "asset_file_version_history_table", _FailingHistory([]))
        s3.version_heads.clear()
        response = af.get_file_info("db1", "x1", "/a.glb", True, CLAIMS)

        assert {v.versionId: v.changeSource for v in response.versions} == {"v1": None, "m1": None}
        assert response.changeSource is None  # the current version's row could not be read either
        assert s3.version_heads == []  # nothing is read from Amazon S3 to stand in for the rows

    def test_a_failed_row_read_leaves_the_current_version_unknown(self, monkeypatch):
        from backend.backend.handlers.assets import assetFiles as af

        s3 = _S3({"VersionId": "v1", "Metadata": {}}, {})
        _file_info(monkeypatch, [], [_version("v1", latest=True)], s3, include_versions=False)
        monkeypatch.setattr(af, "asset_file_version_history_table", _FailingHistory([]))
        response = af.get_file_info("db1", "x1", "/a.glb", False, CLAIMS)

        assert response.changeSource is None

    def test_a_listed_file_whose_head_object_fails_has_no_change_source(self, monkeypatch):
        from backend.backend.handlers.assets import assetFiles as af

        s3 = MagicMock()
        s3.list_objects_v2.return_value = {"Contents": [_object("proj/x1/a.bin")]}
        s3.head_object.side_effect = _THROTTLED
        monkeypatch.setattr(af, "s3_client", s3)
        result = af.list_s3_objects_with_archive_status(BUCKET, BASE_KEY, {}, include_archived=False,
                                                        basic_mode=False, history_owner=("db1", "x1"))

        assert result["items"][0].get("changeSource") is None

    @pytest.mark.parametrize("failure", ["raises", "unprocessed"])
    def test_archived_items_whose_rows_cannot_be_read_have_no_change_source(self, monkeypatch, failure):
        from backend.backend.handlers.assets import assetFiles as af

        markers = [{"Key": "proj/x1/arch.bin", "VersionId": "m-arch", "IsLatest": True,
                    "LastModified": datetime(2026, 11, 30)}]
        items, _, resource, _ = _listing(monkeypatch, [], [], {},
                                         version_pages=[{"DeleteMarkers": markers, "Versions": []}],
                                         include_archived=True)
        assert items["proj/x1/arch.bin"]["changeSource"] == "direct"  # the lookup succeeded and found none

        class _Unreadable:
            def batch_get_item(self, RequestItems):
                if failure == "raises":
                    raise ClientError({"Error": {"Code": "InternalServerError", "Message": "x"}}, "BatchGetItem")
                return {"Responses": {HISTORY_TABLE: []}, "UnprocessedKeys": RequestItems}

        monkeypatch.setattr(af, "dynamodb", _Unreadable())
        result = af.list_s3_objects_with_archive_status(BUCKET, BASE_KEY, {}, include_archived=True,
                                                        basic_mode=False, history_owner=("db1", "x1"))
        assert result["items"][0]["changeSource"] is None


def _snapshot_listing(monkeypatch, snapshot, listed, rows, s3, deleted=()):
    from backend.backend.handlers.assets import assetFiles as af
    from backend.backend.models.assetsV3 import ListAssetFilesRequestModel

    monkeypatch.setattr(af, "validate_asset_version_exists", lambda *a, **kw: None)
    monkeypatch.setattr(af, "get_asset_file_versions", lambda *a, **kw: {"files": snapshot})
    monkeypatch.setattr(af, "nested_locations_for", lambda *a, **kw: None)
    monkeypatch.setattr(af, "list_s3_objects_with_archive_status", lambda *a, **kw: {"items": listed})
    monkeypatch.setattr(af, "s3_client", s3)
    monkeypatch.setattr(af, "asset_file_version_history_table_name", HISTORY_TABLE)
    monkeypatch.setattr(af, "dynamodb", _DynamoResource(rows))
    response = af.list_asset_files_from_version("db1", "x1", {"assetId": "x1"}, BUCKET, BASE_KEY,
                                                ListAssetFilesRequestModel(assetVersionId="2", basic=False))
    return {item.relativePath: item for item in response.items}


class _SnapshotS3(_S3):
    """The snapshot listing's S3: version heads, and an empty version listing for a deleted file."""

    def list_object_versions(self, **kwargs):
        return {"Versions": [], "DeleteMarkers": []}


def _listed(name, version_id, **fields):
    return {"fileName": name, "key": f"proj/x1/{name}", "relativePath": f"/{name}", "isFolder": False, "size": 4,
            "dateCreatedCurrentVersion": "2026-11-30T12:00:00", "versionId": version_id, "isArchived": False,
            **fields}


@pytest.mark.unit
class TestTheSnapshotListingReadsEachVersionOnceAndOnlyWhenItExists:
    def test_a_permanently_deleted_file_is_not_read_and_has_no_change_source(self, monkeypatch):
        s3 = _SnapshotS3({}, {})
        items = _snapshot_listing(monkeypatch, [
            {"relativeKey": "gone.glb", "versionId": "g1", "size": 4, "lastModified": "2026-11-30T10:00:00"}],
            [], [], s3)

        assert items["/gone.glb"].isPermanentlyDeleted is True
        assert items["/gone.glb"].changeSource is None
        assert s3.version_heads == []

    def test_the_current_version_the_listing_read_is_not_read_again(self, monkeypatch):
        """D4: a snapshot that holds a file's current version reuses the fields the listing read."""
        s3 = _SnapshotS3({}, {"v-old": {"vams-changesource": "upload", "vams-changeuserid": "alice"}})
        items = _snapshot_listing(monkeypatch, [
            {"relativeKey": "a.glb", "versionId": "v-cur", "size": 4, "lastModified": "2026-11-30T10:00:00"},
            {"relativeKey": "b.glb", "versionId": "v-old", "size": 4, "lastModified": "2026-11-30T10:00:00"},
        ], [_listed("a.glb", "v-cur", changeSource="direct"),
            _listed("b.glb", "v-new", changeSource="workflowExecution")], [], s3)

        assert items["/a.glb"].changeSource == "direct"
        assert (items["/b.glb"].changeSource, items["/b.glb"].changeUserId) == ("upload", "alice")
        assert s3.version_heads == ["v-old"]


# --- The null version is read by its id (#2151, in-dev D8) ----------------------------------------------------

UPLOADED = {"vams-changesource": "upload", "vams-changeuserid": "alice"}


def _null_version():
    """The version written before the bucket had versioning; S3 lists its version id as "null"."""
    return {"Key": FULL_KEY, "VersionId": "null", "IsLatest": False, "Size": 4, "ETag": '"e"',
            "LastModified": datetime(2026, 11, 30, 9, 0)}


@pytest.mark.unit
class TestTheNullVersionIsReadByItsId:
    """A read without a version id gets the key's current version: a later upload, or nothing behind a delete
    marker. The null version is read as VersionId "null"."""

    def test_a_null_version_a_later_upload_overwrote_is_direct(self, monkeypatch):
        s3 = _S3({"VersionId": "v2", "Metadata": UPLOADED}, {"v2": UPLOADED, "null": {}})
        response, _ = _file_info(monkeypatch, [_row("v2", changeSource="upload", changeUserId="alice")],
                                 [_version("v2", latest=True), _null_version()], s3, include_versions=True)

        versions = {v.versionId: v for v in response.versions}
        assert (versions["null"].changeSource, versions["null"].changeUserId) == ("direct", None)
        assert versions["v2"].changeSource == "upload"
        assert s3.version_heads == ["null"]

    def test_a_null_version_behind_a_delete_marker_is_direct(self, monkeypatch):
        s3 = _S3({}, {"null": {}}, archived=True)
        response, _ = _file_info(monkeypatch, [], [_marker("m2", latest=True), _null_version()], s3,
                                 include_versions=True)

        assert {v.versionId: v.changeSource for v in response.versions} == {"m2": "direct", "null": "direct"}
        assert s3.version_heads == ["null"]

    def test_a_snapshot_that_holds_the_null_version_shows_its_source(self, monkeypatch):
        s3 = _SnapshotS3({"VersionId": "v-new", "Metadata": UPLOADED}, {"null": {}})
        items = _snapshot_listing(monkeypatch, [
            {"relativeKey": "a.glb", "versionId": "null", "size": 4, "lastModified": "2026-11-30T09:00:00"}],
            [_listed("a.glb", "v-new", changeSource="upload", changeUserId="alice")], [], s3)

        assert (items["/a.glb"].changeSource, items["/a.glb"].changeUserId) == ("direct", None)
        assert s3.version_heads == ["null"]


# --- A relocated version without a row shows relocatedBy from its metadata (#2151, in-dev D6) -----------------

RELOCATED = {"vams-changesource": "fileRelocate", "vams-changeuserid": "SYSTEM_USER",
             "vams-changeassetfileversionfrom": "src-1", "vams-changeassetfilepathfrom": "/a.glb"}


@pytest.mark.unit
class TestARelocatedVersionWithoutARowIsMarkedRelocated:
    """The upgrade's backfill writes relocatedBy: fileRelocate for such a version; the read rule says the same
    before the backfill has run."""

    @pytest.mark.parametrize("include_versions", [True, False], ids=["with-versions", "info-only"])
    def test_file_info_and_the_version_list(self, monkeypatch, include_versions):
        s3 = _S3({"VersionId": "v2", "Metadata": RELOCATED}, {"v2": RELOCATED, "v1": RELOCATED})
        response, _ = _file_info(monkeypatch, [], [_version("v2", latest=True), _version("v1")], s3,
                                 include_versions)

        assert (response.changeSource, response.relocatedBy) == ("fileRelocate", "fileRelocate")
        if include_versions:
            assert {v.versionId: (v.changeSource, v.relocatedBy, v.changeAssetFileVersionFrom)
                    for v in response.versions} == {"v2": ("fileRelocate", "fileRelocate", "src-1"),
                                                    "v1": ("fileRelocate", "fileRelocate", "src-1")}

    def test_the_listing(self, monkeypatch):
        items, _, _, _ = _listing(monkeypatch, [], [_object("proj/x1/a.glb")], {"proj/x1/a.glb": RELOCATED})

        assert (items["proj/x1/a.glb"]["changeSource"], items["proj/x1/a.glb"]["relocatedBy"]) == (
            "fileRelocate", "fileRelocate")

    def test_any_other_version_has_no_relocation_mark(self, monkeypatch):
        s3 = _S3({"VersionId": "v1", "Metadata": {"vams-changesource": "upload"}}, {})
        response, _ = _file_info(monkeypatch, [], [_version("v1", latest=True)], s3, include_versions=False)

        assert (response.changeSource, response.relocatedBy) == ("upload", None)
