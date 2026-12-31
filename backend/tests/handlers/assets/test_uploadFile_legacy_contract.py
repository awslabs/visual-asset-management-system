# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The legacy upload contract stays as it was while upload sessions exist (#1528, committed equivalents of
the golden fixtures that need no stack): the request caps and bounds, the response shape and the
status route's id rule. Resumable sessions add routes beside these; none of them changes."""

import os

import pytest
from aws_lambda_powertools.utilities.parser import ValidationError, parse

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.models import assetsV3 as m  # noqa: E402
from backend.backend.handlers.assets import uploadFile as uf  # noqa: E402


def _init(files, **overrides):
    body = {"assetId": "asset-1", "databaseId": "db-one", "uploadType": "assetFile", "files": files}
    body.update(overrides)
    return parse(body, model=m.InitializeUploadRequestModel)


def _file(i=0, **extra):
    return {"relativeKey": f"/f{i}.txt", "file_size": 10, **extra}


@pytest.mark.unit
class TestDocumentedCaps:
    def test_constants_hold_the_documented_values(self):
        assert m.MAX_FILES_PER_UPLOAD_REQUEST == 1000
        assert m.MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST == 1500
        assert m.MAX_PARTS_PER_FILE == 10000
        assert m.MAX_S3_KEY_LENGTH == 1024
        assert m.MAX_UPLOAD_INITIALIZE_RESPONSE_BYTES == 5 * 1024 * 1024
        assert uf.MAX_PART_SIZE == 150 * 1024 * 1024
        assert uf.MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE == 20
        assert uf.LARGE_FILE_THRESHOLD_BYTES == 1024 ** 3

    def test_the_file_count_cap_is_1000(self):
        assert len(_init([_file(i) for i in range(1000)]).files) == 1000
        with pytest.raises(ValidationError):
            _init([_file(i) for i in range(1001)])

    def test_a_key_of_1024_characters_parses_and_1025_does_not(self):
        key = "/" + "a" * 1019 + ".txt"
        assert len(key) == 1024
        assert _init([{"relativeKey": key, "file_size": 1}]).files[0].relativeKey == key
        with pytest.raises(ValidationError):
            _init([{"relativeKey": key + "x", "file_size": 1}])

    def test_part_counts_are_bounded_per_file_at_10000_and_in_total_at_1500(self):
        assert _init([{"relativeKey": "/a.bin", "num_parts": 1500}]).files[0].num_parts == 1500
        with pytest.raises(ValidationError):
            _init([{"relativeKey": "/a.bin", "num_parts": 1501}])
        with pytest.raises(ValidationError):
            _init([{"relativeKey": "/a.bin", "num_parts": 10001}])

    def test_identifier_bounds(self):
        with pytest.raises(ValidationError):
            _init([_file()], databaseId="abc")  # database ids need at least four characters
        with pytest.raises(ValidationError):
            _init([_file()], assetId="")
        with pytest.raises(ValidationError):
            _init([_file()], uploadType="other")

    def test_zero_byte_files_have_no_parts_and_duplicates_are_refused(self):
        assert uf.calculate_num_parts(file_size=0) == 0
        assert uf.calculate_num_parts(file_size=1) == 1
        with pytest.raises(ValidationError):
            _init([_file(1), _file(1)])


@pytest.mark.unit
class TestLegacyShapes:
    def test_the_initialize_response_keeps_its_keys(self):
        response = m.InitializeUploadResponseModel(
            uploadId="y1", message="ok",
            files=[m.UploadFileResponseModel(relativeKey="/a", uploadIdS3="u", numParts=1,
                                             partUploadUrls=[m.UploadPartModel(PartNumber=1, UploadUrl="https://x")])])
        data = response.dict()
        assert set(data) == {"uploadId", "files", "message"}
        assert set(data["files"][0]) == {"relativeKey", "uploadIdS3", "numParts", "partUploadUrls"}
        assert set(data["files"][0]["partUploadUrls"][0]) == {"PartNumber", "UploadUrl"}

    def test_the_status_route_id_rule_is_unchanged(self):
        ok = m.GetUploadStatusRequestModel(uploadId="y" + "a" * 63, assetId="asset-1", databaseId="db-one")
        assert ok.uploadId.startswith("y")
        for bad in ("a" * 65, "a b", "a/b", ""):
            with pytest.raises(ValidationError):
                m.GetUploadStatusRequestModel(uploadId=bad, assetId="asset-1", databaseId="db-one")

    def test_session_routes_are_beside_the_legacy_routes_not_in_place_of_them(self):
        import sys
        routes = sys.modules["common.apiRoutes"]
        assert routes.API_UPLOADS.path == "/uploads" and routes.API_UPLOADS.methods == ("POST",)
        assert routes.API_UPLOAD_COMPLETE.path == "/uploads/{uploadId}/complete"
        assert routes.API_UPLOAD_STATUS.path == "/uploads/{uploadId}" and routes.API_UPLOAD_STATUS.methods == ("GET",)
        assert routes.API_UPLOAD_COMPLETE_EXTERNAL.internal is True
