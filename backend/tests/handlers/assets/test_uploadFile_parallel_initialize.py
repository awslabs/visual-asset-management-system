# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Upload initialization creates a request's multipart uploads in parallel (#2914), pairs each S3 upload id with
its own file, and aborts the uploads it created when another create fails."""

import threading

import pytest
from botocore.exceptions import ClientError

from backend.tests.handlers.assets import test_uploadFile_preview_extension_init as upload_init
from backend.tests.handlers.assets.test_uploadFile_response_size_limit import CLAIMS, _asset, _request


def _files(count):
    return [(f"/scans/{i:04d}.glb", 1) for i in range(count)]


def _s3_error():
    return ClientError({"Error": {"Code": "InternalError", "Message": "x"}}, "CreateMultipartUpload")


@pytest.mark.unit
class TestParallelInitialize:
    def test_creates_overlap_up_to_the_worker_bound(self):
        with upload_init._initialize_upload_env(_asset()) as (uf, mock_s3):
            # Each create waits until a full pool of them has started, so creates in sequence time out here.
            barrier = threading.Barrier(uf.MAX_PARALLEL_S3_WORKERS, timeout=10)

            def create(**kwargs):
                barrier.wait()
                return {"UploadId": "id"}

            mock_s3.create_multipart_upload.side_effect = create
            uf.initialize_upload(_request(*_files(uf.MAX_PARALLEL_S3_WORKERS * 2)), CLAIMS)
        assert mock_s3.create_multipart_upload.call_count == uf.MAX_PARALLEL_S3_WORKERS * 2

    def test_each_file_keeps_its_own_upload_id_in_request_order(self):
        files = _files(40)
        files.insert(7, ("/scans/empty.txt", 0))
        with upload_init._initialize_upload_env(_asset()) as (uf, mock_s3):
            mock_s3.create_multipart_upload.side_effect = lambda **kw: {"UploadId": "id-of-" + kw["Key"]}
            response = uf.initialize_upload(_request(*files), CLAIMS)
        assert [f.relativeKey for f in response.files] == [key for key, _ in files]
        for file in response.files:
            if file.numParts == 0:
                assert file.uploadIdS3 == "zero-byte"
            else:
                assert file.uploadIdS3.startswith("id-of-") and file.uploadIdS3.endswith(file.relativeKey)

    def test_only_zero_byte_files_create_no_multipart_upload(self):
        with upload_init._initialize_upload_env(_asset()) as (uf, mock_s3):
            response = uf.initialize_upload(_request(("/a.txt", 0), ("/b.txt", 0)), CLAIMS)
        assert [f.uploadIdS3 for f in response.files] == ["zero-byte", "zero-byte"]
        mock_s3.create_multipart_upload.assert_not_called()

    @pytest.mark.parametrize("abort_error", [None, RuntimeError("abort failed")])
    def test_a_failed_create_aborts_every_upload_created_and_saves_no_record(self, abort_error):
        created, lock = [], threading.Lock()

        def create(**kwargs):
            if kwargs["Key"].endswith("0020.glb"):
                raise _s3_error()
            with lock:
                created.append((kwargs["Key"], "id-of-" + kwargs["Key"]))
            return {"UploadId": "id-of-" + kwargs["Key"]}

        with upload_init._initialize_upload_env(_asset()) as (uf, mock_s3):
            mock_s3.create_multipart_upload.side_effect = create
            mock_s3.abort_multipart_upload.side_effect = abort_error
            with pytest.raises(ClientError, match="InternalError"):
                uf.initialize_upload(_request(*_files(400)), CLAIMS)
            uf.save_upload_details.assert_not_called()
        aborted = [(c.kwargs["Key"], c.kwargs["UploadId"]) for c in mock_s3.abort_multipart_upload.call_args_list]
        assert created and sorted(aborted) == sorted(created)
