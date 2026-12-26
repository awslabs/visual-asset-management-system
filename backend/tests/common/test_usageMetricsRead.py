# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics reader: the API shape of a counter row and the batched read."""

from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from backend.tests import usageMetricsHarness

_MODULES = usageMetricsHarness.load()
read = _MODULES["common.usageMetricsRead"]
registry = _MODULES["common.usageMetricsRegistry"]


@pytest.fixture(autouse=True)
def _table(monkeypatch):
    monkeypatch.setattr(read, "_table_name", "usage-table")


@pytest.mark.unit
class TestSerialize:
    def test_an_absent_row_reads_zero_for_every_metric_of_the_entity(self):
        assert set(read.serialize_entity_metrics(None, "asset")) == {"dl", "dlViewer", "ul", "wf", "fav"}
        assert set(read.serialize_entity_metrics(None, "file")) == {"dl", "dlViewer"}
        assert read.serialize_entity_metrics(None, "file")["dl"] == {"count": 0}

    def test_decimals_become_ints_and_extra_counters_are_named(self):
        row = {"dlCount": Decimal("5"), "dlFileCount": Decimal("12")}
        assert read.serialize_entity_metrics(row, "asset")["dl"] == {"count": 5, "fileCount": 12}
        assert read.serialize_entity_metrics(row, "file")["dl"] == {"count": 5}

    def test_the_actor_needs_a_time_a_value_and_the_flag(self):
        row = {"dlCount": 1, "lastDlAt": "2026-12-26T00:00:00.000Z", "lastDlBy": "alice"}
        assert "lastBy" not in read.serialize_entity_metrics(row, "asset")["dl"]
        assert read.serialize_entity_metrics(row, "asset", include_actors=True)["dl"]["lastBy"] == "alice"
        no_actor = {"dlCount": 1, "lastDlAt": "2026-12-26T00:00:00.000Z"}
        assert "lastBy" not in read.serialize_entity_metrics(no_actor, "asset", include_actors=True)["dl"]

    def test_a_negative_stored_count_reads_zero(self):
        """The database favorites roll-up is a best-effort sum of +1 and -1 events and can drift below zero;
        the API never shows it."""
        row = {"favCount": -3, "dlCount": -1, "dlFileCount": -2}
        assert read.serialize_entity_metrics(row, "database")["fav"] == {"count": 0}
        assert read.serialize_entity_metrics(row, "asset")["fav"] == {"count": 0}
        assert read.serialize_entity_metrics(row, "asset")["dl"] == {"count": 0, "fileCount": 0}
        assert read.serialize_entity_metrics({"favCount": 2}, "database")["fav"] == {"count": 2}

    def test_wf_has_a_time_but_no_actor_field(self):
        row = {"wfCount": 2, "lastWfAt": "2026-12-26T00:00:00.000Z", "lastWfBy": "ignored"}
        entry = read.serialize_entity_metrics(row, "asset", include_actors=True)["wf"]
        assert entry == {"count": 2, "lastAt": "2026-12-26T00:00:00.000Z"}

    def test_every_registry_metric_of_the_entity_is_present(self):
        for entity in ("asset", "database", "file"):
            expected = {m.metric_id for m in registry.USAGE_METRICS if m.carries(entity)}
            assert set(read.serialize_entity_metrics({}, entity)) == expected


@pytest.mark.unit
class TestBatchRead:
    def _resource(self, monkeypatch, responses):
        resource = MagicMock()
        resource.batch_get_item.side_effect = responses
        monkeypatch.setattr(read, "_dynamodb", resource)
        return resource

    def test_keys_are_read_100_at_a_time_and_deduplicated(self, monkeypatch):
        resource = self._resource(monkeypatch, [{"Responses": {"usage-table": []}}] * 3)
        keys = [(f"A#db#a{i}", "#A") for i in range(250)] + [("A#db#a0", "#A")]
        read.batch_get_rows(keys)
        sizes = [len(c.kwargs["RequestItems"]["usage-table"]["Keys"]) for c in resource.batch_get_item.call_args_list]
        assert sizes == [100, 100, 50]

    def test_unprocessed_keys_are_retried(self, monkeypatch):
        first = {"Responses": {"usage-table": [{"pk": "A#db#a1", "sk": "#A", "dlCount": 1}]},
                 "UnprocessedKeys": {"usage-table": {"Keys": [{"pk": "A#db#a2", "sk": "#A"}]}}}
        second = {"Responses": {"usage-table": [{"pk": "A#db#a2", "sk": "#A", "dlCount": 2}]}}
        self._resource(monkeypatch, [first, second])
        rows = read.batch_get_rows([("A#db#a1", "#A"), ("A#db#a2", "#A")])
        assert set(rows) == {("A#db#a1", "#A"), ("A#db#a2", "#A")}

    def test_a_failed_read_raises_and_is_not_zero(self, monkeypatch):
        self._resource(monkeypatch, [RuntimeError("throttled")])
        with pytest.raises(read.UsageMetricsReadError):
            read.batch_get_rows([("A#db#a1", "#A")])

    def test_keys_left_unprocessed_after_the_retries_raise(self, monkeypatch):
        leftover = {"Responses": {"usage-table": []},
                    "UnprocessedKeys": {"usage-table": {"Keys": [{"pk": "A#db#a1", "sk": "#A"}]}}}
        self._resource(monkeypatch, [leftover] * 3)
        with pytest.raises(read.UsageMetricsReadError):
            read.batch_get_rows([("A#db#a1", "#A")])

    def test_a_missing_row_is_absent_not_an_error(self, monkeypatch):
        self._resource(monkeypatch, [{"Responses": {"usage-table": []}}])
        assert read.batch_get_rows([("A#db#a1", "#A")]) == {}

    def test_asset_metrics_for_reads_zero_for_a_missing_row(self, monkeypatch):
        self._resource(monkeypatch, [{"Responses": {"usage-table": [
            {"pk": "A#db#a1", "sk": "#A", "dlCount": 4}]}}])
        result = read.asset_metrics_for([("db", "a1"), ("db", "a2")])
        assert result[("db", "a1")]["dl"]["count"] == 4
        assert result[("db", "a2")]["dl"]["count"] == 0
