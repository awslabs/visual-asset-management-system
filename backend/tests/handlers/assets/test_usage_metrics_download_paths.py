# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One canonical file path reaches the usage counters, whatever form the request named the file in.

The file list reports a file as `relativePath` (`/scans/pump.glb`) and as `key` (`asset1/scans/pump.glb`),
and the routes accept the path with or without its leading `/` and the full key (what the web viewers
send on the stream route). The counters are keyed by path, so every form must record the listing's path;
otherwise `includeMetrics` and `GET .../metrics/files` show zero on the real file and a phantom row for
the other form, and the viewer dedupe counts one file twice.

The real `count_download` runs; the queue sender below it is replaced, so the tests read the file paths
of the queued event.
"""

import json

import pytest

from backend.tests import usageMetricsHarness
from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as base

_modules = usageMetricsHarness.load()
downloads = _modules["common.usageMetricsDownloads"]

LISTED_PATH = "/scans/pump.glb"
FORMS = ["/scans/pump.glb", "scans/pump.glb", "asset1/scans/pump.glb"]


class Sent:
    def __init__(self):
        self.events = []

    def __call__(self, metric_id, database_id, asset_id, user_id, file_paths=None, file_count=None,
                 delta=1, variant=None, event_time=None):
        self.events.append({"metric": metric_id, "paths": list(file_paths or []), "fileCount": file_count})
        return True


@pytest.fixture
def sent(monkeypatch):
    recorder = Sent()
    monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
    monkeypatch.setattr(downloads, "record_event", recorder)
    downloads.reset_dedupe_state()
    return recorder


def _download(body):
    event = base._download_event()
    event["body"] = json.dumps(body)
    return event


def _stream(proxy, query=None):
    event = base._stream_event("download/stream", proxy, "GET")
    event["queryStringParameters"] = query
    return event


def _run(file_name, s3_attr, event):
    module = base._load(file_name)
    base._wire(module, s3_attr, base._record("existing"))
    return module.lambda_handler(event, None)


@pytest.mark.unit
class TestDownloadRoute:
    @pytest.mark.parametrize("form", FORMS)
    def test_a_single_key_records_the_listing_path(self, sent, form):
        response = _run("downloadAsset.py", "s3", _download({"downloadType": "assetFile", "key": form}))
        assert response["statusCode"] == 200
        assert sent.events == [{"metric": "dl", "paths": [LISTED_PATH], "fileCount": 1}]

    def test_a_bulk_request_names_one_file_in_every_form_and_counts_it_once(self, sent):
        response = _run("downloadAsset.py", "s3",
                        _download({"downloadType": "assetFile", "keys": list(FORMS) + [FORMS[0]]}))
        assert response["statusCode"] == 200
        assert sent.events == [{"metric": "dl", "paths": [LISTED_PATH], "fileCount": 1}]

    def test_a_bulk_request_of_two_files_counts_two(self, sent):
        response = _run("downloadAsset.py", "s3", _download({
            "downloadType": "assetFile", "keys": ["/a.glb", "asset1/a.glb", "/b.glb"]}))
        assert response["statusCode"] == 200
        assert sent.events[0]["paths"] == ["/a.glb", "/b.glb"] and sent.events[0]["fileCount"] == 2

    def test_a_path_with_two_leading_slashes_is_another_file(self, sent):
        """`{prefix}/x` and `{prefix}x` are two files (#1977): the canonical form keeps the difference."""
        from backend.tests.handlers.assets import test_download_stream_authorize_before_existence as b
        module = b._load("downloadAsset.py")
        assert module.counted_file_path("asset1/", "/x") != module.counted_file_path("asset1/", "//x")

    def test_the_same_file_in_two_forms_is_one_viewer_row(self, sent):
        for form in ("/scans/pump.glb", "asset1/scans/pump.glb"):
            _run("downloadAsset.py", "s3", _download(
                {"downloadType": "assetFile", "key": form, "downloadContext": "viewer"}))
        assert len(sent.events) == 1 and sent.events[0]["paths"] == [LISTED_PATH]


@pytest.mark.unit
class TestStreamRoute:
    @pytest.mark.parametrize("proxy", ["scans/pump.glb", "asset1/scans/pump.glb", "/scans/pump.glb"])
    def test_a_stream_read_records_the_listing_path(self, sent, proxy):
        response = _run("streamAsset.py", "s3_client", _stream(proxy))
        assert response["statusCode"] == 307
        assert sent.events == [{"metric": "dl", "paths": [LISTED_PATH], "fileCount": 1}]

    def test_the_same_file_in_two_forms_is_deduplicated(self, sent):
        _run("streamAsset.py", "s3_client", _stream("asset1/scans/pump.glb"))
        _run("streamAsset.py", "s3_client", _stream("scans/pump.glb"))
        assert len(sent.events) == 1
