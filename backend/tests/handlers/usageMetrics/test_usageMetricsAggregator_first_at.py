# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`ulFirstAt`: the time of the first counted upload, written once on the asset and database rows
(#3103, slice 2b). The migration tool's exact cutover check reads it."""

import pytest

from tests.handlers.usageMetrics.test_usageMetricsAggregator import (  # noqa: F401
    _call, _event, _item, _record, agg, table,
)

ASSET = ("A#db1#ast1", "#A")
DATABASE = ("D#db1", "#D")


@pytest.mark.unit
class TestUploadFirstAt:
    def test_the_first_counted_upload_sets_it_on_the_asset_and_the_database(self, table):  # noqa: F811
        _call(_record("r1", _event("e1", metric="ul", time="2026-12-25T10:00:00.000Z")))
        for pk, sk in (ASSET, DATABASE):
            item = _item(table, pk, sk)
            assert item["ulFirstAt"] == "2026-12-25T10:00:00.000Z"
            assert item["ulCount"] == 1
            assert item["lastUlAt"] == "2026-12-25T10:00:00.000Z"

    def test_a_later_upload_never_moves_it(self, table):  # noqa: F811
        _call(_record("r1", _event("e1", metric="ul", time="2026-12-25T10:00:00.000Z")))
        _call(_record("r2", _event("e2", metric="ul", time="2026-12-25T11:00:00.000Z")))
        item = _item(table, *ASSET)
        assert item["ulFirstAt"] == "2026-12-25T10:00:00.000Z"
        assert item["lastUlAt"] == "2026-12-25T11:00:00.000Z"
        assert item["ulCount"] == 2

    def test_a_late_batch_with_an_earlier_event_does_not_overwrite_it(self, table):  # noqa: F811
        # Batches arrive out of order: the first one applied sets the value and it stays.
        _call(_record("r1", _event("e1", metric="ul", time="2026-12-25T11:00:00.000Z")))
        _call(_record("r2", _event("e2", metric="ul", time="2026-12-25T10:00:00.000Z")))
        item = _item(table, *ASSET)
        assert item["ulFirstAt"] == "2026-12-25T11:00:00.000Z"
        assert item["ulCount"] == 2
        assert item["lastUlAt"] == "2026-12-25T11:00:00.000Z"

    def test_one_batch_takes_its_earliest_event_time(self, table):  # noqa: F811
        _call(_record("r1", _event("e1", metric="ul", time="2026-12-25T12:00:00.000Z"),
                      _event("e2", metric="ul", time="2026-12-25T09:00:00.000Z")))
        assert _item(table, *ASSET)["ulFirstAt"] == "2026-12-25T09:00:00.000Z"

    def test_a_stale_last_time_condition_failure_still_applies_the_first_time_once(self, table):  # noqa: F811
        # lastUlAt is newer than the batch (the combined write's condition fails and the counters are
        # applied alone): ulFirstAt must still be written, and once.
        _call(_record("r1", _event("e1", metric="ul", time="2026-12-25T12:00:00.000Z")))
        table.update_item(Key={"pk": ASSET[0], "sk": ASSET[1]}, UpdateExpression="REMOVE ulFirstAt")
        _call(_record("r2", _event("e2", metric="ul", time="2026-12-25T10:00:00.000Z")))
        item = _item(table, *ASSET)
        assert item["ulFirstAt"] == "2026-12-25T10:00:00.000Z"
        assert item["lastUlAt"] == "2026-12-25T12:00:00.000Z"
        assert item["ulCount"] == 2

    def test_other_metrics_carry_no_first_time(self, table):  # noqa: F811
        _call(_record("r1", _event("e1", metric="wf", time="2026-12-25T10:00:00.000Z")))
        _call(_record("r2", _event("e2", metric="dl", time="2026-12-25T10:00:00.000Z", paths=["/a.glb"])))
        item = _item(table, *ASSET)
        assert not [k for k in item if k.endswith("FirstAt")]

    def test_a_continuation_event_with_no_action_sets_nothing(self, table):  # noqa: F811
        _call(_record("r1", _event("e1", metric="ul", delta=0, time="2026-12-25T10:00:00.000Z")))
        assert _item(table, *ASSET) is None or "ulFirstAt" not in _item(table, *ASSET)

    def test_a_file_row_never_carries_it(self, table):  # noqa: F811
        _call(_record("r1", _event("e1", metric="ul", paths=["/a.glb"], time="2026-12-25T10:00:00.000Z")))
        assert _item(table, "A#db1#ast1", "F#/a.glb") is None
