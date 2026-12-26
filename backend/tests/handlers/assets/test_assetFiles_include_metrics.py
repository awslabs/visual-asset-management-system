# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`includeMetrics` on the file listing (#3103): one batched read keyed like the aggregator's file rows,
zero for a file with no row, folders skipped, the last actor only for an editor, and a failed read never
fails the listing."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.assets import assetFiles as af

DB, ASSET = "db1", "asset1"
CLAIMS = {"tokens": ["u1"], "roles": []}


def _item(path, folder=False):
    return SimpleNamespace(relativePath=path, isFolder=folder, metrics=None)


@pytest.fixture
def wired(monkeypatch):
    enforcer = MagicMock()
    enforcer.return_value.enforce.side_effect = lambda obj, act: act == "PUT" and wired.can_put
    monkeypatch.setattr(af, "CasbinEnforcer", enforcer)
    monkeypatch.setattr(af, "get_asset_record", MagicMock(return_value={"databaseId": DB, "assetId": ASSET}))
    rows = {("A#db1#asset1", "F#/a.glb"): {"pk": "A#db1#asset1", "sk": "F#/a.glb", "dlCount": 4,
                                           "lastDlAt": "2026-12-26T00:00:00.000Z", "lastDlBy": "alice"}}
    reader = MagicMock(side_effect=lambda keys: {k: rows[k] for k in keys if k in rows})
    monkeypatch.setattr(af, "batch_get_rows", reader)
    wired.can_put = False
    wired.reader = reader
    return wired


@pytest.mark.unit
class TestAttachFileMetrics:
    def test_files_get_their_counters_and_a_missing_row_reads_zero(self, wired):
        response = SimpleNamespace(items=[_item("/a.glb"), _item("/b.glb")])
        af.attach_file_metrics(response, DB, ASSET, CLAIMS)
        assert response.items[0].metrics["dl"]["count"] == 4
        assert response.items[1].metrics["dl"] == {"count": 0}

    def test_one_batched_read_with_the_aggregators_keys_and_no_folders(self, wired):
        response = SimpleNamespace(items=[_item("/a.glb"), _item("/dir/", folder=True)])
        af.attach_file_metrics(response, DB, ASSET, CLAIMS)
        wired.reader.assert_called_once()
        assert list(wired.reader.call_args.args[0]) == [("A#db1#asset1", "F#/a.glb")]
        assert response.items[1].metrics is None

    def test_the_actor_is_shown_only_to_an_editor(self, wired):
        response = SimpleNamespace(items=[_item("/a.glb")])
        af.attach_file_metrics(response, DB, ASSET, CLAIMS)
        assert "lastBy" not in response.items[0].metrics["dl"]
        wired.can_put = True
        response = SimpleNamespace(items=[_item("/a.glb")])
        af.attach_file_metrics(response, DB, ASSET, CLAIMS)
        assert response.items[0].metrics["dl"]["lastBy"] == "alice"

    def test_a_failed_read_never_fails_the_listing(self, wired):
        wired.reader.side_effect = RuntimeError("table gone")
        response = SimpleNamespace(items=[_item("/a.glb")])
        af.attach_file_metrics(response, DB, ASSET, CLAIMS)
        assert response.items[0].metrics is None

    def test_a_listing_without_files_reads_nothing(self, wired):
        af.attach_file_metrics(SimpleNamespace(items=[_item("/d/", folder=True)]), DB, ASSET, CLAIMS)
        wired.reader.assert_not_called()
