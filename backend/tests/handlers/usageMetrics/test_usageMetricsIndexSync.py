# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics index sync (#3103, slice 4): stream batches become partial document updates."""

import importlib.util
import os
import sys

import pytest

from backend.tests import usageMetricsHarness

usageMetricsHarness.load_common()



@pytest.fixture(autouse=True)
def _parameter_names(monkeypatch):
    """The parameter names the sync reads, set per test and restored after it, so no value leaks into
    another test file in the same process (the osSemanticSearch tests set their own)."""
    for name, value in (("OPENSEARCH_ENDPOINT_SSM_PARAM", "/t/e"), ("OPENSEARCH_ASSET_INDEX_SSM_PARAM", "/t/a"),
                        ("OPENSEARCH_FILE_INDEX_SSM_PARAM", "/t/f")):
        monkeypatch.setenv(name, value)

_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers",
                                     "usageMetrics", "usageMetricsIndexSync.py"))
_REAL = ("common.indexing.documentIds", "common/indexing/documentIds.py")


def _load():
    base = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend"))
    saved = sys.modules.get(_REAL[0])
    spec = importlib.util.spec_from_file_location(_REAL[0], os.path.join(base, _REAL[1]))
    ids = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ids)
    sys.modules[_REAL[0]] = ids
    try:
        spec = importlib.util.spec_from_file_location("usageMetricsIndexSync_under_test", _PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if saved is not None:
            sys.modules[_REAL[0]] = saved
    return module


sync_module = _load()


def _record(pk, sk, image=None, event="MODIFY", seq="1"):
    rec = {"eventName": event, "dynamodb": {"Keys": {"pk": {"S": pk}, "sk": {"S": sk}}, "SequenceNumber": seq}}
    if image is not None:
        rec["dynamodb"]["NewImage"] = {k: ({"N": str(v)} if isinstance(v, int) else {"S": v}) for k, v in image.items()}
    return rec


class _Client:
    def __init__(self, statuses=None, raise_on=None):
        self.statuses = statuses or {}
        self.raise_on = raise_on
        self.calls = []

    def bulk(self, body, index):
        self.calls.append((index, body))
        if self.raise_on == index:
            raise RuntimeError("cluster busy")
        items = []
        for action in body[0::2]:
            doc_id = action["update"]["_id"]
            items.append({"update": {"_id": doc_id, "status": self.statuses.get(doc_id, 200)}})
        return {"items": items}


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setattr(sync_module, "usage_metrics_enabled", lambda: True)
    monkeypatch.setattr(sync_module, "_settings", lambda: ("https://x", "assets", "files"))
    client = _Client()
    monkeypatch.setattr(sync_module, "_client", lambda: client)
    return client


@pytest.mark.unit
class TestSync:
    def test_ten_changes_to_one_asset_are_one_update_with_the_newest_values(self, wired):
        records = [_record("A#db#a", "#A", {"dlCount": i}, seq=str(i)) for i in range(1, 11)]
        result = sync_module.lambda_handler({"Records": records}, None)
        assert result == {"batchItemFailures": []}
        (index, body), = wired.calls
        assert index == "assets" and body == [{"update": {"_id": "db#a"}}, {"doc": {"num_um_dl_count": 10}}]

    def test_file_rows_update_the_file_document(self, wired):
        sync_module.lambda_handler({"Records": [_record("A#db#a", "F#/x.glb", {"dlCount": 2})]}, None)
        (index, body), = wired.calls
        assert index == "files" and body[0] == {"update": {"_id": "db#a#/x.glb"}}

    def test_a_missing_live_asset_document_tries_the_archived_one_then_drops(self, wired):
        wired.statuses = {"db#a": 404, "db#deleted#a": 404}
        result = sync_module.lambda_handler({"Records": [_record("A#db#a", "#A", {"dlCount": 1})]}, None)
        assert [c[1][0]["update"]["_id"] for c in wired.calls] == ["db#a", "db#deleted#a"]
        assert result == {"batchItemFailures": []}

    def test_a_failed_item_is_reported_for_retry(self, wired):
        wired.statuses = {"db#a": 429}
        records = [_record("A#db#a", "#A", {"dlCount": 1}, seq="11"), _record("A#db#b", "#A", {"dlCount": 1}, seq="12")]
        result = sync_module.lambda_handler({"Records": records}, None)
        assert result == {"batchItemFailures": [{"itemIdentifier": "11"}]}

    def test_a_failed_bulk_request_fails_its_records(self, wired):
        wired.raise_on = "assets"
        result = sync_module.lambda_handler({"Records": [_record("A#db#a", "#A", {"dlCount": 1}, seq="5")]}, None)
        assert result == {"batchItemFailures": [{"itemIdentifier": "5"}]}

    @pytest.mark.parametrize("record", [
        _record("D#db", "#D", {"dlCount": 1}),
        _record("A#db#a", "F#sha256:abc", {"dlCount": 1}),
        _record("A#db#a", "F#/old", {"movedTo": "F#/new"}),
        _record("A#db#a", "#A", event="REMOVE"),
    ], ids=["database", "hashed-path", "redirect", "remove"])
    def test_rows_no_document_carries_send_nothing(self, wired, record):
        assert sync_module.lambda_handler({"Records": [record]}, None) == {"batchItemFailures": []}
        assert wired.calls == []

    def test_the_last_actor_is_never_sent(self, wired):
        sync_module.lambda_handler({"Records": [_record("A#db#a", "#A", {"dlCount": 1, "lastDlBy": "alice",
                                                                          "lastDlAt": "2026-12-30T00:00:00.000Z"})]},
                                   None)
        assert "alice" not in str(wired.calls)

    def test_switch_off_sends_nothing(self, wired, monkeypatch):
        monkeypatch.setattr(sync_module, "usage_metrics_enabled", lambda: False)
        assert sync_module.lambda_handler({"Records": [_record("A#db#a", "#A", {"dlCount": 1})]}, None) == {
            "batchItemFailures": []}
        assert wired.calls == []
