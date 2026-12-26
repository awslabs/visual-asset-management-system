# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics hooks of the download, stream, export and zip handlers (#3103).

`count_download` is replaced in each handler module, so these tests read what the handler asked to
count: the database and asset, the caller, the delivered paths, the context and the resume flag. A
request that fails, is refused, or serves a preview asks for nothing. The counting rules themselves
are tested in tests/common/test_usageMetricsDownloads.py.
"""

import json
from unittest.mock import MagicMock

import pytest

from backend.tests.handlers.assets.test_download_stream_authorize_before_existence import (
    _ASSET,
    _DB,
    _download_event,
    _stream_event,
)


def _download_with(body):
    def factory():
        event = _download_event()
        event["body"] = json.dumps(body)
        return event
    return factory


def _stream_with(query=None, method="GET", proxy="scans/pump.glb"):
    def factory():
        event = _stream_event("download/stream", proxy, method)
        event["queryStringParameters"] = query
        return event
    return factory


def _run(file_name, s3_attr, factory, record_kind="existing", **decisions):
    from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as base
    module = base._load(file_name)
    counter = MagicMock()
    module.count_download = counter
    response, body, s3, enforcer, m = base._call(file_name, s3_attr, factory, record_kind, **decisions)
    # _call loads the module again from cache: the same object, with the counter still in place.
    assert m is module
    return response, body, counter


@pytest.fixture(autouse=True)
def _restore_counters():
    """The handler modules are cached by the loader; put their real `count_download` back after each test."""
    from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as base
    originals = {name: getattr(base._load(name), "count_download") for name in ("downloadAsset.py", "streamAsset.py")}
    yield
    for name, original in originals.items():
        base._load(name).count_download = original


@pytest.mark.unit
class TestDownloadRoute:
    def test_a_single_file_counts_once_with_its_key(self):
        response, _body, counter = _run("downloadAsset.py", "s3",
                                        _download_with({"downloadType": "assetFile", "key": "/m.glb"}))
        assert response["statusCode"] == 200
        counter.assert_called_once()
        args, kwargs = counter.call_args
        assert args[:3] == (_DB, _ASSET, "test-user")
        assert kwargs["file_paths"] == ["/m.glb"]
        assert kwargs["context"] == "standard" and kwargs["is_resume"] is False

    def test_the_context_and_resume_flag_are_passed_through(self):
        _r, _b, counter = _run("downloadAsset.py", "s3", _download_with(
            {"downloadType": "assetFile", "key": "/m.glb", "downloadContext": "viewer", "isResume": True}))
        kwargs = counter.call_args.kwargs
        assert kwargs["context"] == "viewer" and kwargs["is_resume"] is True

    def test_a_bulk_request_counts_only_the_files_that_got_a_url(self):
        from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as base
        module = base._load("downloadAsset.py")
        counter = MagicMock()
        module.count_download = counter
        s3, _enforcer = base._wire(module, "s3", base._record("existing"))

        def head(Bucket, Key, **kwargs):
            if Key.endswith("missing.glb"):
                from botocore.exceptions import ClientError
                raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
            return {"ContentType": "model/gltf-binary", "ContentLength": 10}
        s3.head_object.side_effect = head
        response = module.lambda_handler(
            _download_with({"downloadType": "assetFile",
                            "keys": ["/ok.glb", "/missing.glb", "/two.glb"]})(), None)
        assert response["statusCode"] == 200
        assert sorted(counter.call_args.kwargs["file_paths"]) == ["/ok.glb", "/two.glb"]

    def test_an_asset_preview_download_asks_for_no_count(self):
        response, _b, counter = _run("downloadAsset.py", "s3", _download_with({"downloadType": "assetPreview"}))
        assert response["statusCode"] == 200
        counter.assert_not_called()

    def test_an_unknown_context_is_refused_with_400_and_counts_nothing(self):
        response, _b, counter = _run("downloadAsset.py", "s3", _download_with(
            {"downloadType": "assetFile", "key": "/m.glb", "downloadContext": "bulk"}))
        assert response["statusCode"] == 400
        counter.assert_not_called()

    @pytest.mark.parametrize("record_kind, tier", [("existing", 1), ("existing", 2)])
    def test_a_refused_caller_counts_nothing(self, record_kind, tier):
        from backend.tests.handlers.assets.test_download_stream_authorize_before_existence import _refused_by
        response, _b, counter = _run("downloadAsset.py", "s3", _download_with(
            {"downloadType": "assetFile", "key": "/m.glb"}), record_kind, **_refused_by(tier))
        assert response["statusCode"] == 403
        counter.assert_not_called()

    def test_a_missing_or_undistributable_asset_counts_nothing(self):
        for kind in ("missing", "not-distributable"):
            response, _b, counter = _run("downloadAsset.py", "s3", _download_with(
                {"downloadType": "assetFile", "key": "/m.glb"}), kind)
            assert response["statusCode"] in (400, 404)
            counter.assert_not_called()

    def test_a_request_that_signs_no_file_counts_nothing(self):
        from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as base
        module = base._load("downloadAsset.py")
        counter = MagicMock()
        module.count_download = counter
        s3, _enforcer = base._wire(module, "s3", base._record("existing"))
        from botocore.exceptions import ClientError
        s3.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        response = module.lambda_handler(
            _download_with({"downloadType": "assetFile", "keys": ["/a.glb", "/b.glb"]})(), None)
        assert response["statusCode"] == 400
        counter.assert_not_called()


@pytest.mark.unit
class TestStreamRoute:
    def test_a_redirected_get_counts_the_requested_file_with_dedupe(self):
        response, _b, counter = _run("streamAsset.py", "s3_client", _stream_with())
        assert response["statusCode"] == 307
        counter.assert_called_once()
        args, kwargs = counter.call_args
        assert args[:3] == (_DB, _ASSET, "test-user")
        assert kwargs["file_paths"] == ["/scans/pump.glb"]
        assert kwargs["dedupe"] is True and kwargs["context"] == "standard"

    def test_the_viewer_context_comes_from_the_query_string(self):
        _r, _b, counter = _run("streamAsset.py", "s3_client", _stream_with({"downloadContext": "viewer"}))
        assert counter.call_args.kwargs["context"] == "viewer"

    def test_isResume_comes_from_the_query_string(self):
        _r, _b, counter = _run("streamAsset.py", "s3_client", _stream_with({"isResume": "true"}))
        assert counter.call_args.kwargs["is_resume"] is True

    def test_an_unknown_context_is_a_400_and_counts_nothing(self):
        response, _b, counter = _run("streamAsset.py", "s3_client", _stream_with({"downloadContext": "x"}))
        assert response["statusCode"] == 400
        counter.assert_not_called()

    def test_head_never_counts(self):
        response, _b, counter = _run("streamAsset.py", "s3_client", _stream_with(method="HEAD"))
        assert response["statusCode"] == 200
        counter.assert_not_called()

    def test_a_refused_caller_counts_nothing(self):
        from backend.tests.handlers.assets.test_download_stream_authorize_before_existence import _refused_by
        response, _b, counter = _run("streamAsset.py", "s3_client", _stream_with(), "existing",
                                     **_refused_by(2))
        assert response["statusCode"] == 403
        counter.assert_not_called()

    def test_a_missing_file_counts_nothing(self):
        from botocore.exceptions import ClientError
        from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as base
        module = base._load("streamAsset.py")
        counter = MagicMock()
        module.count_download = counter
        s3, _e = base._wire(module, "s3_client", base._record("existing"))
        s3.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        response = module.lambda_handler(_stream_with()(), None)
        assert response["statusCode"] == 404
        counter.assert_not_called()

    def test_the_auxiliary_preview_stream_has_no_counting_hook(self):
        import os
        path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "assets",
                            "streamAuxiliaryPreviewAsset.py")
        assert "count_download" not in open(path, encoding="utf-8").read()
