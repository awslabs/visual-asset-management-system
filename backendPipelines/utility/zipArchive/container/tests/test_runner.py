#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""zipArchive job end to end against in-memory S3 and DynamoDB doubles: resolution, the refusal rules,
limits, status writes and their conditions, multipart abort on failure and on SIGTERM, and both modes.
Also pins the container's core blocklists to the backend's."""

import ast
import io
import json
import os
import re
import zipfile
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from zip_archive_pipeline import runner
from zip_archive_pipeline.resolve import expand_selection
from zip_archive_pipeline.rules import (ARCHIVED_IN_SELECTION, CORE_BLOCKED_CONTENT_TYPES,
                                        CORE_BLOCKED_EXTENSIONS, is_blocked)
from zip_archive_pipeline.status import StatusWriter

pytestmark = pytest.mark.unit
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), *[".."] * 5))
AUX, ASSETS = "aux", "assets"
BASE = "xasset1/"


def _err(code, delete_marker=False):
    response = {"Error": {"Code": code}}
    if delete_marker:
        # S3 marks a HeadObject 404 on a current delete marker with this header.
        response["ResponseMetadata"] = {"HTTPHeaders": {"x-amz-delete-marker": "true"}}
    return ClientError(response, "Op")


class FakeS3:
    def __init__(self):
        self.objects = {}   # (bucket, key) -> list of versions newest first
        self.uploads = {}
        self.completed = {}
        self.aborted = []

    def add(self, key, data=b"x", version="v1", bucket=ASSETS, content_type="model/gltf-binary",
            storage_class="STANDARD", metadata=None, delete_marker=False):
        self.objects.setdefault((bucket, key), []).insert(0, dict(
            VersionId=version, Data=data, ContentType=content_type, StorageClass=storage_class,
            Metadata=metadata or {}, DeleteMarker=delete_marker))

    def _version(self, bucket, key, version_id):
        versions = self.objects.get((bucket, key)) or []
        if not versions:
            raise _err("404")
        v = versions[0] if not version_id else next((x for x in versions if x["VersionId"] == version_id), None)
        if v is None:
            raise _err("404")
        if v["DeleteMarker"]:
            raise _err("405") if version_id else _err("404", delete_marker=True)
        return v

    def head_object(self, Bucket, Key, VersionId=None):
        v = self._version(Bucket, Key, VersionId)
        head = {"ContentLength": len(v["Data"]), "ContentType": v["ContentType"], "Metadata": v["Metadata"],
                "VersionId": v["VersionId"], "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        if v["StorageClass"] != "STANDARD":
            head["StorageClass"] = v["StorageClass"]
        return head

    def get_object(self, Bucket, Key, VersionId=None, Range=None):
        v = self._version(Bucket, Key, VersionId)
        data = v["Data"]
        if Range:
            start, end = (int(x) for x in Range.replace("bytes=", "").split("-"))
            data = data[start:end + 1]
        return {"Body": io.BytesIO(data)}

    def list_object_versions(self, Bucket, Prefix, **_):
        versions = []
        for (bucket, key), entries in sorted(self.objects.items()):
            if bucket == Bucket and key.startswith(Prefix):
                for i, v in enumerate(entries):
                    if not v["DeleteMarker"]:
                        versions.append({"Key": key, "VersionId": v["VersionId"], "IsLatest": i == 0,
                                         "Size": len(v["Data"]), "StorageClass": v["StorageClass"],
                                         "LastModified": datetime(2026, 1, 2, tzinfo=timezone.utc)})
        return {"Versions": versions, "IsTruncated": False}

    def put_object(self, Bucket, Key, Body, **_):
        self.add(Key, data=Body, bucket=Bucket, version="p")

    def create_multipart_upload(self, Bucket, Key, Metadata=None, **_):
        self.uploads[(Bucket, Key)] = {}
        self.upload_metadata = getattr(self, "upload_metadata", {})
        self.upload_metadata[(Bucket, Key)] = dict(Metadata or {})
        return {"UploadId": "u1"}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):
        self.uploads[(Bucket, Key)][PartNumber] = Body
        return {"ETag": str(PartNumber)}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload):
        if (Bucket, Key) not in self.uploads:
            # S3 refuses to complete an aborted upload.
            raise _err("NoSuchUpload")
        parts = self.uploads.pop((Bucket, Key))
        data = b"".join(parts[p["PartNumber"]] for p in MultipartUpload["Parts"])
        self.completed[(Bucket, Key)] = data
        version = f"m{len(self.completed)}"
        self.add(Key, data=data, bucket=Bucket, version=version, content_type="application/zip",
                 metadata=getattr(self, "upload_metadata", {}).get((Bucket, Key)))
        return {"VersionId": version}

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.aborted.append(Key)
        self.uploads.pop((Bucket, Key), None)

    def list_parts(self, Bucket, Key, UploadId, **_):
        if (Bucket, Key) not in self.uploads:
            raise _err("NoSuchUpload")
        return {"Parts": [{"PartNumber": n} for n in sorted(self.uploads[(Bucket, Key)])]}

    def list_multipart_uploads(self, Bucket, Prefix, **_):
        return {"Uploads": [{"Key": k, "UploadId": "u1"} for (b, k) in self.uploads
                            if b == Bucket and k.startswith(Prefix)], "IsTruncated": False}

    def delete_objects(self, Bucket, Delete):
        # The backend's working-object cleanup (common/zipDownloads.delete_working_objects).
        # Recorded apart from ``deleted`` (the container's own archive deletes the races pin).
        self.batch_deleted = getattr(self, "batch_deleted", [])
        for obj in Delete["Objects"]:
            self.batch_deleted.append((obj["Key"], obj.get("VersionId")))
            versions = self.objects.get((Bucket, obj["Key"])) or []
            self.objects[(Bucket, obj["Key"])] = [v for v in versions
                                                  if v["VersionId"] != obj.get("VersionId")]
        return {}

    def delete_object(self, Bucket, Key, VersionId=None):
        self.deleted = getattr(self, "deleted", []) + [(Key, VersionId)]
        versions = self.objects.get((Bucket, Key)) or []
        if VersionId:
            self.objects[(Bucket, Key)] = [v for v in versions if v["VersionId"] != VersionId]
        else:
            versions.insert(0, dict(VersionId="dm", Data=b"", ContentType="", StorageClass="STANDARD",
                                    Metadata={}, DeleteMarker=True))
        return {}


class FakeTable:
    def __init__(self, row=None):
        self.row = row
        self.updates = []

    def update_item(self, Key, UpdateExpression, ConditionExpression, ExpressionAttributeValues,
                    ExpressionAttributeNames=None):
        if UpdateExpression.startswith("ADD archiveUploadIds"):
            # StatusWriter.record_upload (#1125 D16): this run's row, whatever its status.
            row = self.row
            if row is None or row.get("workflowExecutionId", ExpressionAttributeValues[":eid"]) \
                    != ExpressionAttributeValues[":eid"]:
                raise _err("ConditionalCheckFailedException")
            row.setdefault("archiveUploadIds", set()).update(ExpressionAttributeValues[":ids"])
            return
        ExpressionAttributeNames = ExpressionAttributeNames or {}
        self.updates.append((UpdateExpression, ConditionExpression, dict(ExpressionAttributeValues)))
        row = self.row
        ok = row is not None and row["status"] in ("QUEUED", "RUNNING") and (
            "workflowExecutionId" not in row or row["workflowExecutionId"] == ExpressionAttributeValues[":eid"])
        if not ok:
            raise _err("ConditionalCheckFailedException")
        for assignment in UpdateExpression.replace("SET ", "").split(", "):
            left, right = [p.strip() for p in assignment.split("=")]
            row[ExpressionAttributeNames.get(left, left)] = ExpressionAttributeValues[right]

    def get_item(self, Key, ConsistentRead=False):
        return {"Item": dict(self.row)} if self.row is not None else {}


class FakeDynamo:
    def __init__(self, table):
        self.table = table

    def Table(self, name):
        return self.table


class FakeVersionsTable:
    """The asset file versions table: one asset version's rows, in one page."""

    def __init__(self, items):
        self.items = items

    def query(self, KeyConditionExpression, **_):
        return {"Items": list(self.items)}


class OneClient(runner.Clients):
    def __init__(self, s3):
        super().__init__(factory=lambda region: s3)


def _manifest(entries=None, pinned=None, fmt="zip", **extra):
    m = {"schemaVersion": 1, "mode": "zipDownload", "requestId": "r1", "userId": "alice", "databaseId": "db1",
         "assetId": "asset1", "assetBucket": ASSETS, "assetBaseKey": BASE, "archiveBucket": AUX,
         "archiveKey": "vams.preparedDownloads/db1/asset1/h/r1/out.zip",
         "resolvedManifestKey": "vams.preparedDownloads/db1/asset1/h/r1/resolved-manifest.jsonl",
         "archiveFormat": fmt, "compression": "store", "entries": entries or [], "pinnedFiles": pinned or [],
         "limits": {"maxFiles": 100, "maxTotalBytes": 10 ** 9},
         "blockedExtensions": list(CORE_BLOCKED_EXTENSIONS), "blockedContentTypes": list(CORE_BLOCKED_CONTENT_TYPES)}
    m.update(extra)
    return m


def _zip_job(s3, manifest, row=None, execution_id="exec-1"):
    s3.add("vams.preparedDownloads/db1/asset1/h/r1/manifest.json", json.dumps(manifest).encode(), bucket=AUX)
    table = FakeTable(row if row is not None else {"status": "QUEUED", "workflowExecutionId": "exec-1"})
    definition = {"mode": "zipDownload", "workflowExecutionId": execution_id,
                  "zipDownload": {"manifestBucket": AUX, "manifestKey": "vams.preparedDownloads/db1/asset1/h/r1/manifest.json",
                                  "requestId": "r1", "userId": "alice", "databaseId": "db1", "assetId": "asset1"}}
    return runner.Job(definition, OneClient(s3), FakeDynamo(table), logger=lambda *a: None), table


@pytest.fixture
def s3():
    s = FakeS3()
    s.add(BASE + "a.glb", b"A" * 100)
    s.add(BASE + "tex/t1.png", b"T1", content_type="image/png")
    s.add(BASE + "tex/t2.png", b"T2", content_type="image/png")
    s.add(BASE + "tex/empty/", b"", content_type="")
    return s


class TestZipDownloadMode:
    def test_whole_asset_archive(self, s3):
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]))
        result = job.run()
        assert result["status"] == "succeeded" and result["files"] == 3
        data = s3.completed[(AUX, "vams.preparedDownloads/db1/asset1/h/r1/out.zip")]
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert sorted(z.namelist()) == ["a.glb", "tex/empty/", "tex/t1.png", "tex/t2.png"]
            assert z.read("a.glb") == b"A" * 100
        assert table.row["status"] == "SUCCEEDED" and table.row["archiveSizeBytes"] == len(data)
        assert table.row["filesTotal"] == 3
        resolved = s3.objects[(AUX, "vams.preparedDownloads/db1/asset1/h/r1/resolved-manifest.jsonl")][0]["Data"]
        assert [json.loads(l)["relativePath"] for l in resolved.decode().splitlines()] == [
            "/a.glb", "/tex/t1.png", "/tex/t2.png"]

    def test_pinned_versions_are_read(self, s3):
        s3.add(BASE + "a.glb", b"NEW", version="v2")
        job, _ = _zip_job(s3, _manifest(pinned=[{"key": BASE + "a.glb", "relativePath": "/a.glb", "versionId": "v1", "size": 100}]))
        job.run()
        with zipfile.ZipFile(io.BytesIO(next(iter(s3.completed.values())))) as z:
            assert z.read("a.glb") == b"A" * 100

    @pytest.mark.parametrize("setup,needle", [
        (lambda s: s.add(BASE + "tex/run.exe", b"MZ"), "file type"),
        (lambda s: s.add(BASE + "tex/x.bin", b"1", content_type="application/x-msdownload; charset=binary"), "file type"),
        (lambda s: s.add(BASE + "tex/cold.png", b"1", storage_class="GLACIER"), "archived"),
        (lambda s: s.add(BASE + "tex/old.png", b"1", metadata={"vams-status": "archived"}), "archived"),
    ])
    def test_refusals_fail_the_whole_job(self, s3, setup, needle):
        setup(s3)
        job, table = _zip_job(s3, _manifest(entries=[{"type": "folder", "key": BASE + "tex/", "relativePath": "/tex/"}]))
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal and needle in e.value.reason
        assert table.row["status"] == "FAILED" and needle in table.row["errorMessage"]
        assert s3.completed == {} and s3.uploads == {}

    @pytest.mark.parametrize("key", ["tex/../x.glb", "tex/./x.glb", "tex/a\\b.glb", "tex/a\x00b.glb", "tex/../"])
    def test_a_name_the_writers_refuse_refuses_the_archive_before_the_upload(self, s3, key):
        if key.endswith("/"):
            s3.add(BASE + key, b"", content_type="")  # an empty folder's marker
        else:
            s3.add(BASE + key, b"X")
        job, table = _zip_job(s3, _manifest(entries=[{"type": "folder", "key": BASE + "tex/", "relativePath": "/tex/"}]))
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal and repr("/" + key) in e.value.reason
        assert table.row["status"] == "FAILED" and repr("/" + key) in table.row["errorMessage"]
        assert s3.completed == {} and s3.uploads == {} and s3.aborted == []

    def test_two_keys_with_one_archive_name_refuse_the_archive_before_the_upload(self, s3):
        s3.add(BASE + "/a.glb", b"B" * 100)  # relative path '//a.glb', named 'a.glb' like '/a.glb'
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]))
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal and "'//a.glb'" in e.value.reason and "'/a.glb'" in e.value.reason
        assert table.row["status"] == "FAILED"
        assert s3.completed == {} and s3.uploads == {} and s3.aborted == []

    @pytest.mark.parametrize("folder_key", ["a.glb/b.txt", "a.glb/"], ids=["file-in-folder", "empty-folder"])
    def test_a_file_and_a_folder_of_its_name_refuse_the_archive_before_the_upload(self, s3, folder_key):
        """#2070: 'a.glb' and 'a.glb/...' cannot both be extracted; the job fails with both paths in its
        errorMessage, which the job status shows, and nothing is uploaded."""
        s3.add(BASE + folder_key, b"" if folder_key.endswith("/") else b"B", content_type="")
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]))
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal
        for text in (e.value.reason, table.row["errorMessage"]):
            assert "'/a.glb'" in text and repr("/" + folder_key) in text and "download them separately" in text
        assert table.row["status"] == "FAILED"
        assert s3.completed == {} and s3.uploads == {} and s3.aborted == []

    def test_the_file_alone_and_the_folder_alone_still_archive(self, s3):
        s3.add(BASE + "a.glb/b.txt", b"B")
        job, _ = _zip_job(s3, _manifest(entries=[{"type": "file", "key": BASE + "a.glb", "relativePath": "/a.glb"}]))
        assert job.run()["status"] == "succeeded"
        s3.completed.clear()
        job, _ = _zip_job(s3, _manifest(entries=[{"type": "folder", "key": BASE + "a.glb/", "relativePath": "/a.glb/"}]))
        assert job.run()["status"] == "succeeded"
        with zipfile.ZipFile(io.BytesIO(next(iter(s3.completed.values())))) as z:
            assert z.namelist() == ["a.glb/b.txt"]

    def test_deleted_pinned_version_refused(self, s3):
        s3.add(BASE + "gone.glb", b"", version="dm", delete_marker=True)
        job, table = _zip_job(s3, _manifest(pinned=[{"key": BASE + "gone.glb", "relativePath": "/gone.glb", "versionId": "dm", "size": 0}]))
        with pytest.raises(runner.ArchiveFailure):
            job.run()
        assert "deleted version" in table.row["errorMessage"]

    def test_a_file_archived_after_create_reads_as_the_create_refusal(self, s3):
        """An explicit file whose current version became a delete marker between the create and the
        run fails the job with the create's wording, not '<path> was not found', and without naming
        the file."""
        s3.add(BASE + "r2-fail.txt", b"", version="dm", delete_marker=True)
        job, table = _zip_job(s3, _manifest(entries=[
            {"type": "file", "key": BASE + "r2-fail.txt", "relativePath": "/r2-fail.txt"}]))
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal
        assert table.row["errorMessage"] == ARCHIVED_IN_SELECTION
        assert "r2-fail" not in table.row["errorMessage"] and "not found" not in table.row["errorMessage"]

    def test_a_file_marked_archived_after_create_reads_as_the_create_refusal(self, s3):
        s3.add(BASE + "old.png", b"1", metadata={"vams-status": "archived"})
        job, table = _zip_job(s3, _manifest(entries=[
            {"type": "file", "key": BASE + "old.png", "relativePath": "/old.png"}]))
        with pytest.raises(runner.ArchiveFailure):
            job.run()
        assert table.row["errorMessage"] == ARCHIVED_IN_SELECTION

    def test_a_missing_file_still_reads_as_not_found(self, s3):
        job, table = _zip_job(s3, _manifest(entries=[
            {"type": "file", "key": BASE + "never.glb", "relativePath": "/never.glb"}]))
        with pytest.raises(runner.ArchiveFailure):
            job.run()
        assert "was not found" in table.row["errorMessage"]

    def test_limits(self, s3):
        manifest = _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}],
                             limits={"maxFiles": 2, "maxTotalBytes": 10 ** 9})
        job, table = _zip_job(s3, manifest)
        with pytest.raises(runner.ArchiveFailure):
            job.run()
        assert "more than 2 files" in table.row["errorMessage"]

    def test_an_archive_s3_could_not_store_is_refused_before_streaming(self, s3, monkeypatch):
        # #1125 L1: refused at resolution, not at CompleteMultipartUpload after hours of streaming.
        manifest = _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}])
        job, table = _zip_job(s3, manifest)
        # Data (104 bytes) fits any byte limit; the headers and end records do not fit this "S3".
        monkeypatch.setattr(runner, "S3_MAX_OBJECT_BYTES", 1024 * 1024 + 104)
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal and "larger than 5 TiB" in e.value.reason
        assert table.row["status"] == "FAILED" and "larger than 5 TiB" in table.row["errorMessage"]
        assert s3.completed == {} and s3.uploads == {}

    @pytest.mark.parametrize("fmt,compression", [
        ("zip", "store"), ("zip", "deflate"), ("tar", "store"), ("tar.gz", "store")])
    def test_the_upper_bound_holds_for_a_real_archive(self, s3, fmt, compression):
        s3.add(BASE + "deep/" + "n" * 180 + "/" + "é" * 60 + ".bin", os.urandom(70000))
        manifest = _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}], fmt=fmt,
                             compression=compression)
        job, _ = _zip_job(s3, manifest)
        job.run()
        data = next(iter(s3.completed.values()))
        members, dirs = expand_selection(s3, ASSETS, BASE, [{"type": "asset", "key": BASE}])
        assert len(data) <= runner.archive_upper_bound(members, dirs, fmt, compression)

    def test_manifest_identity_must_match_definition(self, s3):
        job, table = _zip_job(s3, _manifest(userId="mallory", entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]))
        with pytest.raises(runner.ArchiveFailure):
            job.run()
        assert table.updates == []

    def test_cancelled_job_is_left_alone(self, s3):
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]),
                              row={"status": "CANCELLED", "workflowExecutionId": "exec-1"})
        assert job.run() == {"status": "stopped"}
        assert table.row["status"] == "CANCELLED" and s3.completed == {}

    def test_other_runs_cannot_write_the_row(self, s3):
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]),
                              execution_id="exec-other")
        assert job.run() == {"status": "stopped"}
        assert all(":eid" in u[2] and u[2][":eid"] == "exec-other" for u in table.updates)
        assert "workflowExecutionId = :eid" in table.updates[0][1]

    def test_stream_failure_aborts_upload(self, s3, monkeypatch):
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]))

        def broken(*a, **k):
            raise IOError("network down")
        monkeypatch.setattr(runner, "write_archive", broken)
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.reason == runner.GENERIC_FAILURE
        assert s3.aborted == ["vams.preparedDownloads/db1/asset1/h/r1/out.zip"]
        assert table.row["errorMessage"] == runner.GENERIC_FAILURE

    def test_sigterm_stop_aborts_and_records_the_stop_without_finalizing(self, s3):
        job, table = _zip_job(s3, _manifest(entries=[{"type": "asset", "key": BASE, "relativePath": "/"}]))
        job.status = StatusWriter(table.__class__({"status": "RUNNING", "workflowExecutionId": "exec-1"}),
                                  "alice", "r1", "exec-1")

        class Sink:
            aborted = False

            def abort(self):
                Sink.aborted = True

            def head(self):
                return None
        job.sink = Sink()
        job.stop()
        row = job.status._table.row
        # #1125 D24: the stop is recorded, the outcome is left to the API's read-time reconcile.
        assert Sink.aborted and row["stopReason"] == runner.STOPPED
        assert row["status"] == "RUNNING" and "errorMessage" not in row

    @pytest.mark.parametrize("fmt", ["tar", "tar.gz"])
    def test_tar_formats(self, s3, fmt):
        import tarfile
        manifest = _manifest(entries=[{"type": "file", "key": BASE + "a.glb", "relativePath": "/a.glb"}], fmt=fmt)
        job, _ = _zip_job(s3, manifest)
        job.run()
        data = next(iter(s3.completed.values()))
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as t:
            assert t.extractfile("a.glb").read() == b"A" * 100


class TestZipArchiveRunMode:
    def _job(self, s3, inputs, config=None, dynamodb=None):
        s3.add("pipelines/run/manifest.json", json.dumps({"inputFiles": inputs}).encode(), bucket=ASSETS)
        definition = {"mode": "archiveRun", "archiveRun": {
            "runManifest": {"bucket": ASSETS, "key": "pipelines/run/manifest.json"}, "assetId": "xasset1",
            "databaseId": "db1", "outputBucket": ASSETS, "outputDir": "pipelines/run/output/files/",
            "config": config or {}}}
        return runner.Job(definition, OneClient(s3), dynamodb, logger=lambda *a: None)

    def test_a_pinned_file_selects_itself_and_not_a_sibling_its_path_prefixes(self, s3, monkeypatch):
        monkeypatch.setenv("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "versions")
        s3.add(BASE + "scan", b"S")
        s3.add(BASE + "scan2.las", b"S2")
        s3.add(BASE + "texture.png", b"TX", content_type="image/png")
        rows = [{"fileKey": key, "versionId": "v1", "size": size} for key, size in (
            ("/scan", 1), ("/scan2.las", 2), ("/tex/t1.png", 2), ("/tex/t2.png", 2), ("/texture.png", 2))]
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE + "scan"}, {"bucket": ASSETS, "key": BASE + "tex/"}],
                        {"format": "zip", "assetVersionId": "3"}, FakeDynamo(FakeVersionsTable(rows)))
        result = job.run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert sorted(z.namelist()) == ["scan", "tex/t1.png", "tex/t2.png"]

    def test_a_pinned_empty_segment_entry_reads_its_own_key(self, s3, monkeypatch):
        """D7 (#1977): a version entry stored as '//x.las' is the key '{base}/x.las' at its version; it was read
        as '{base}x.las' at that version id and failed ("/x.las was not found")."""
        monkeypatch.setenv("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "versions")
        s3.add(BASE + "/x.las", b"EMPTY-SEGMENT")
        s3.add(BASE + "m.txt", b"M", content_type="text/plain")
        rows = [{"fileKey": "//x.las", "versionId": "v1", "size": 13}, {"fileKey": "m.txt", "versionId": "v1", "size": 1}]
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE, "versionId": ""}],
                        {"format": "zip", "assetVersionId": "10"}, FakeDynamo(FakeVersionsTable(rows)))
        assert sorted(m["key"] for m in job._pinned_members(job._run_inputs(job.definition["archiveRun"]), "10")) == [
            BASE + "/x.las", BASE + "m.txt"]
        result = job.run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert sorted(z.namelist()) == ["m.txt", "x.las"]
            assert z.read("x.las") == b"EMPTY-SEGMENT"

    def test_an_unpinned_empty_segment_file_reads_its_own_key(self, s3):
        """#2197: without an asset version, a file stored at '{base}/x.las' ('//x.las') is read at that key; it
        was read as '{base}x.las' and failed ("/x.las was not found"), or took the other file's bytes."""
        s3.add(BASE + "/x.las", b"EMPTY-SEGMENT")
        s3.add(BASE + "m.txt", b"M", content_type="text/plain")
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE + "/x.las"}, {"bucket": ASSETS, "key": BASE + "m.txt"}],
                        {"format": "zip"})
        result = job.run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert sorted(z.namelist()) == ["m.txt", "x.las"]
            assert z.read("x.las") == b"EMPTY-SEGMENT"

    def test_an_unpinned_empty_segment_file_is_not_read_as_the_file_beside_it(self, s3):
        """#2197: '{base}/x.las' selected alone is never archived with the bytes of '{base}x.las'."""
        s3.add(BASE + "/x.las", b"EMPTY-SEGMENT")
        s3.add(BASE + "x.las", b"ROOT")
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE + "/x.las"}], {"format": "zip"})
        result = job.run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert z.namelist() == ["x.las"]
            assert z.read("x.las") == b"EMPTY-SEGMENT"

    def test_an_unpinned_empty_segment_folder_lists_its_own_prefix(self, s3):
        """#2197: the folder '{base}/scans/' ('//scans/') lists that prefix, not '{base}scans/'."""
        s3.add(BASE + "/scans/a.las", b"EMPTY-SEGMENT")
        s3.add(BASE + "scans/b.las", b"ROOT")
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE + "/scans/"}], {"format": "zip"})
        result = job.run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert z.namelist() == ["scans/a.las"]
            assert z.read("scans/a.las") == b"EMPTY-SEGMENT"

    @pytest.mark.parametrize("plain", ["x.las", "/x.las"], ids=["stored", "legacy"])
    def test_a_version_holding_both_files_is_refused_naming_both(self, s3, monkeypatch, plain):
        """D6: '/x.las' and '//x.las' would both be the member 'x.las'; the run is refused with both paths,
        never archived with one file read at the other's key or version."""
        monkeypatch.setenv("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "versions")
        s3.add(BASE + "/x.las", b"EMPTY-SEGMENT")
        s3.add(BASE + "x.las", b"ROOT")
        rows = [{"fileKey": "//x.las", "versionId": "v1", "size": 13}, {"fileKey": plain, "versionId": "v1", "size": 4}]
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE, "versionId": ""}],
                        {"format": "zip", "assetVersionId": "10"}, FakeDynamo(FakeVersionsTable(rows)))
        assert sorted(m["key"] for m in job._pinned_members(job._run_inputs(job.definition["archiveRun"]), "10")) == [
            BASE + "/x.las", BASE + "x.las"]
        with pytest.raises(runner.ArchiveFailure) as failure:
            job.run()
        assert failure.value.refusal
        message = str(failure.value)
        assert "'//x.las'" in message and "'/x.las'" in message and "download them separately" in message

    def test_archive_into_outputs(self, s3):
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE, "versionId": ""}],
                        {"format": "zip", "outputFileName": "../bundle", "excludePatterns": ["*.png"]})
        result = job.run()
        assert result["archiveKey"] == "pipelines/run/output/files/bundle.zip"
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert "a.glb" in z.namelist() and not any(n.endswith(".png") for n in z.namelist())

    def test_input_from_another_asset_refused(self, s3):
        job = self._job(s3, [{"bucket": ASSETS, "key": "xother/a.glb"}])
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal

    def test_an_asset_on_an_existing_bucket_folder_is_archived_from_its_root(self, s3):
        # The keys carry no asset ID: without the manifest root the run was refused.
        s3.add("projects/site-a/left/part.glb", b"L" * 10)
        s3.add("projects/site-a/right/part.glb", b"R" * 10)
        entry = {"bucket": ASSETS, "key": "projects/site-a/", "versionId": "", "relativePath": "/"}
        with pytest.raises(runner.ArchiveFailure):
            self._job(s3, [entry]).run()
        entry.update(assetRootS3Key="projects/site-a/", assetRootBucket=ASSETS)
        result = self._job(s3, [entry], {"format": "zip"}).run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert sorted(z.namelist()) == ["left/part.glb", "right/part.glb"]
            assert z.read("left/part.glb") == b"L" * 10

    def test_a_folder_of_an_asset_on_an_existing_bucket_folder(self, s3):
        s3.add("projects/site-a/left/part.glb", b"L" * 10)
        s3.add("projects/site-a/right/part.glb", b"R" * 10)
        entry = {"bucket": ASSETS, "key": "projects/site-a/left/", "versionId": "", "relativePath": "/left/",
                 "assetRootS3Key": "projects/site-a/", "assetRootBucket": ASSETS}
        result = self._job(s3, [entry], {"format": "zip"}).run()
        with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
            assert z.namelist() == ["left/part.glb"]

    def test_an_earlier_steps_output_with_no_path_to_its_original_is_refused(self, s3):
        entry = {"bucket": "run-bkt", "key": "pipelines/p0/J/output/E1/files/a.glb", "versionId": "v1",
                 "assetRootS3Key": "projects/site-a/", "assetRootBucket": ASSETS}
        with pytest.raises(runner.ArchiveFailure) as e:
            self._job(s3, [entry]).run()
        assert e.value.refusal and "outside the run's asset" in e.value.reason

    @pytest.mark.parametrize("entry,expected", [
        ({"bucket": "b", "key": "projects/site-a/x/a.glb", "assetRootS3Key": "projects/site-a/"}, "projects/site-a/"),
        ({"bucket": "b", "key": "projects/site-a/", "assetRootS3Key": "/projects/site-a"}, "projects/site-a/"),
        ({"bucket": "b", "key": "base/xasset1/a.glb"}, "base/xasset1/"),
        ({"bucket": "b", "key": "projects/other/a.glb", "assetRootS3Key": "projects/site-a/"}, None),
        ({"bucket": "run", "key": "projects/site-a/a.glb", "assetRootS3Key": "projects/site-a/",
          "assetRootBucket": "b"}, None),
        ({"bucket": "b", "key": "other/a.glb"}, None),
    ])
    def test_input_asset_root(self, entry, expected):
        assert runner.input_asset_root(entry, "xasset1") == expected

    def test_blocked_type_refused(self, s3):
        s3.add(BASE + "evil.bat", b"x")
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE, "versionId": ""}])
        with pytest.raises(runner.ArchiveFailure):
            job.run()

    def test_a_name_the_writers_refuse_refuses_the_run_before_the_upload(self, s3):
        s3.add(BASE + "d/../e.glb", b"E")
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE, "versionId": ""}])
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal and "'/d/../e.glb'" in e.value.reason
        assert s3.completed == {} and s3.uploads == {} and s3.aborted == []

    def test_an_archive_s3_could_not_store_is_refused_before_streaming(self, s3, monkeypatch):
        # #1125 L1, the workflow run (mode 2): refused before the output upload starts.
        monkeypatch.setattr(runner, "S3_MAX_OBJECT_BYTES", 1024 * 1024 + 104)
        job = self._job(s3, [{"bucket": ASSETS, "key": BASE, "versionId": ""}], {"format": "zip"})
        with pytest.raises(runner.ArchiveFailure) as e:
            job.run()
        assert e.value.refusal and "larger than 5 TiB" in e.value.reason
        assert s3.completed == {} and s3.uploads == {}


@pytest.mark.parametrize("fmt,compression", [("zip", "store"), ("zip", "deflate"), ("tar", "store"),
                                             ("tar.gz", "store")])
def test_a_selection_at_the_5_tib_limit_is_refused_and_one_with_headroom_fits(fmt, compression):
    # #1125 L1: maxTotalBytesPerRequest allows exactly 5 TiB of data, whose archive S3 cannot store.
    at_limit = [{"relativePath": "/big.bin", "size": runner.S3_MAX_OBJECT_BYTES}]
    with pytest.raises(runner.Refusal):
        runner.check_archive_fits(at_limit, [], fmt, compression)
    headroom = [{"relativePath": "/big.bin", "size": runner.S3_MAX_OBJECT_BYTES - 6 * 1024 ** 3}]
    runner.check_archive_fits(headroom, [], fmt, compression)


def test_expand_dedupes_and_finds_empty_dirs(s3):
    members, dirs = expand_selection(s3, ASSETS, BASE, [
        {"type": "folder", "key": BASE + "tex/"}, {"type": "file", "key": BASE + "tex/t1.png"}])
    assert [m["relativePath"] for m in members] == ["/tex/t1.png", "/tex/t2.png"]
    assert dirs == ["/tex/empty/"]


def test_output_names_are_safe():
    assert runner.safe_output_name("../../x/évil.zip", "zip") == "_vil.zip"
    assert runner.safe_output_name("", "tar.gz") == "archive.tar.gz"


# (extension, the registered MIME type as Amazon S3 reports it)
MACRO_ENABLED_TYPES = [
    (".dotm", "application/vnd.ms-word.template.macroEnabled.12"),
    (".xlsm", "application/vnd.ms-excel.sheet.macroEnabled.12"),
    (".xltm", "application/vnd.ms-excel.template.macroEnabled.12"),
    (".xlam", "application/vnd.ms-excel.addin.macroEnabled.12"),
    (".pptm", "application/vnd.ms-powerpoint.presentation.macroEnabled.12"),
    (".potm", "application/vnd.ms-powerpoint.template.macroEnabled.12"),
    (".ppsm", "application/vnd.ms-powerpoint.slideshow.macroEnabled.12"),
    (".ppam", "application/vnd.ms-powerpoint.addin.macroEnabled.12"),
    (".sldm", "application/vnd.ms-powerpoint.slide.macroEnabled.12"),
]


@pytest.mark.parametrize("key,ctype,blocked", [
    ("a.EXE", "", True), ("a.exe.", "", True), ("a.exe::$DATA", "", True), ("a:b.exe", "", True),
    ("notes:v2.txt", "", False), ("a.glb", "Application/X-MSDownload", True), ("a.glb", "model/gltf-binary", False),
    # A Word document and a JavaScript file stored with their real types are archived; the
    # macro-enabled Word document is refused by its extension and by its type.
    ("report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", False),
    ("viewer.js", "application/javascript", False),
    ("macro.docm", "application/octet-stream", True),
    ("renamed.docx", "application/vnd.ms-word.document.macroEnabled.12", True),
    # Macro-free Excel and PowerPoint files and the Excel binary workbook are archived; every macro-enabled Office file is refused
    # by its extension and by its type.
    ("sheet.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", False),
    ("deck.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", False),
    ("module.mjs", "text/javascript", False),
    ("book.xlsb", "application/vnd.ms-excel.sheet.binary.macroEnabled.12", False),
    *[case for ext, ctype in MACRO_ENABLED_TYPES
      for case in ((f"macro{ext}", "application/octet-stream", True), ("renamed.dat", ctype, True))]])
def test_blocklist_matching_mirrors_backend(key, ctype, blocked):
    assert is_blocked(key, ctype, CORE_BLOCKED_EXTENSIONS, CORE_BLOCKED_CONTENT_TYPES) is blocked


def test_core_blocklists_match_backend():
    """The container's core lists (used by zipArchive runs) must equal backend CORE_UNALLOWED_*."""
    path = os.path.join(REPO, "backend", "backend", "common", "constants.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    values = {n.targets[0].id: ast.literal_eval(n.value) for n in tree.body
              if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
              and n.targets[0].id in ("CORE_UNALLOWED_FILE_EXTENSION_LIST", "CORE_UNALLOWED_MIME_LIST")}
    assert set(CORE_BLOCKED_EXTENSIONS) == set(values["CORE_UNALLOWED_FILE_EXTENSION_LIST"])
    assert set(CORE_BLOCKED_CONTENT_TYPES) == set(values["CORE_UNALLOWED_MIME_LIST"])


def test_archived_refusal_matches_backend():
    """The container's archived refusal uses the create's words (backend MSG_ARCHIVED_IN_SELECTION)."""
    path = os.path.join(REPO, "backend", "backend", "common", "zipDownloads.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    value = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "MSG_ARCHIVED_IN_SELECTION")
    assert ARCHIVED_IN_SELECTION == value


def test_part_size_matches_backend():
    from zip_archive_pipeline.engine.sink import part_size_bytes
    path = os.path.join(REPO, "backend", "backend", "common", "zipDownloads.py")
    source = open(path, encoding="utf-8").read()
    assert "ceil(max(int(estimated_total_bytes), 0) / 9500)" in source
    assert part_size_bytes(1024 ** 4) == 111 * 1024 * 1024
