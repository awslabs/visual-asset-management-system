"""An asset archive that cannot archive its files in S3 fails and leaves the asset active (#2204).

``archive_multi_assetFiles`` logged each failed S3 call and returned, so ``archive_asset`` moved the
record to the archived state while the objects were untouched. A failed key now makes the archive
raise; the delete markers the archive already created are removed again, so the files stay as they
were, and no assetArchive history is written for markers that no longer exist.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.assets.test_assetService_selective_unarchive import _load

BUCKET = "asset-bucket"


@pytest.fixture
def service():
    m = _load()
    saved = {name: getattr(m, name) for name in ("s3", "mark_file_as_archived", "asset_file_version_history_table")}
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key in ("a1/one.txt", "a1/two.txt", "a1/sub/three.txt"):
            s3.put_object(Bucket=BUCKET, Key=key, Body=b"x")
        m.s3 = s3
        m.asset_file_version_history_table = MagicMock()
        m.mark_file_as_archived = saved["mark_file_as_archived"]
        yield m, s3
    for name, value in saved.items():
        setattr(m, name, value)


def _current_keys(s3):
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", []))


def _refuse(m, refused_key):
    real = m.mark_file_as_archived

    def mark(key, bucket):
        if key == refused_key:
            raise RuntimeError("AccessDenied")
        return real(key, bucket)

    m.mark_file_as_archived = mark


@pytest.mark.unit
class TestArchiveFailsWhenS3Fails:
    def test_a_failed_file_raises_and_restores_the_files_already_archived(self, service):
        m, s3 = service
        _refuse(m, "a1/two.txt")

        with pytest.raises(m.AssetFilesNotArchivedError):
            m.archive_multi_assetFiles({"Key": "a1/"}, BUCKET, "db1", "a1", "tester")

        assert _current_keys(s3) == ["a1/one.txt", "a1/sub/three.txt", "a1/two.txt"]
        markers = s3.list_object_versions(Bucket=BUCKET).get("DeleteMarkers", [])
        assert markers == []
        m.asset_file_version_history_table.put_item.assert_not_called()

    def test_the_message_is_unchanged_when_every_marker_is_removed(self, service):
        m, _s3 = service
        _refuse(m, "a1/two.txt")

        with pytest.raises(m.AssetFilesNotArchivedError) as raised:
            m.archive_multi_assetFiles({"Key": "a1/"}, BUCKET, "db1", "a1", "tester")

        assert str(raised.value) == "1 of 3 file(s) could not be archived"

    def test_a_marker_that_cannot_be_removed_is_counted_in_the_message(self, service):
        m, s3 = service
        _refuse(m, "a1/two.txt")
        real_s3 = m.s3
        removals = []

        class FailingRemoval:
            def __getattr__(self, name):
                return getattr(real_s3, name)

            def delete_object(self, **kwargs):
                if "VersionId" not in kwargs:
                    return real_s3.delete_object(**kwargs)  # the archive itself creates the markers
                removals.append(kwargs["Key"])
                if kwargs["Key"] == "a1/one.txt":
                    raise RuntimeError("AccessDenied")
                return real_s3.delete_object(**kwargs)

        m.s3 = FailingRemoval()
        with pytest.raises(m.AssetFilesNotArchivedError) as raised:
            m.archive_multi_assetFiles({"Key": "a1/"}, BUCKET, "db1", "a1", "tester")

        message = str(raised.value)
        assert message.startswith("1 of 3 file(s) could not be archived; 1 delete marker(s) could not be removed")
        assert "a1/" not in message
        assert sorted(removals) == ["a1/one.txt", "a1/sub/three.txt"]
        m.asset_file_version_history_table.put_item.assert_not_called()

    def test_every_file_failing_raises_and_changes_nothing(self, service):
        m, s3 = service
        m.mark_file_as_archived = MagicMock(side_effect=RuntimeError("AccessDenied"))

        with pytest.raises(m.AssetFilesNotArchivedError):
            m.archive_multi_assetFiles({"Key": "a1/"}, BUCKET, "db1", "a1", "tester")

        assert _current_keys(s3) == ["a1/one.txt", "a1/sub/three.txt", "a1/two.txt"]
        m.asset_file_version_history_table.put_item.assert_not_called()

    def test_a_successful_archive_archives_every_file_and_records_each_marker(self, service):
        m, s3 = service

        m.archive_multi_assetFiles({"Key": "a1/"}, BUCKET, "db1", "a1", "tester")

        assert _current_keys(s3) == []
        markers = {d["Key"]: d["VersionId"] for d in s3.list_object_versions(Bucket=BUCKET)["DeleteMarkers"]}
        recorded = {
            c.kwargs["Item"]["filePath"]: c.kwargs["Item"]["versionId"]
            for c in m.asset_file_version_history_table.put_item.call_args_list
        }
        assert recorded == {
            "/one.txt": markers["a1/one.txt"],
            "/two.txt": markers["a1/two.txt"],
            "/sub/three.txt": markers["a1/sub/three.txt"],
        }


@pytest.mark.unit
class TestArchiveAssetKeepsTheAssetActive:
    def test_the_record_is_not_moved_when_the_files_could_not_be_archived(self, monkeypatch):
        m = _load()
        asset = {"databaseId": "db1", "assetId": "a1", "assetLocation": {"Key": "a1/"}}
        table = MagicMock()
        monkeypatch.setattr(m, "asset_table", table)
        monkeypatch.setattr(m, "get_asset_details", lambda db, a: dict(asset))
        monkeypatch.setattr(m, "authorize_single_asset", lambda *a, **k: True)
        monkeypatch.setattr(m, "get_asset_bucket_details", lambda a: {"bucketName": BUCKET})
        monkeypatch.setattr(m, "nested_locations_for", lambda a, b: None)
        monkeypatch.setattr(m, "archive_multi_assetFiles",
                            MagicMock(side_effect=m.AssetFilesNotArchivedError("1 of 3 file(s) could not be archived")))
        request = MagicMock(reason=None)

        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            m.archive_asset("db1", "a1", request, {"tokens": ["tester"]})

        assert raised.value.user_message == "Error archiving asset: 1 of 3 file(s) could not be archived"

        table.put_item.assert_not_called()
        table.delete_item.assert_not_called()
