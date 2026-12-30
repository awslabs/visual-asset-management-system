# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Usage counters in the search indexes (#3103, slice 4): field names, values, the infra mapping copy, and the
stream batch reduction."""

import os
import re

import pytest

from backend.tests import usageMetricsHarness

usageMetricsHarness.load_common()

import common.usageMetricsIndex as umi  # noqa: E402
from common.usageMetricsRegistry import ENTITY_ASSET, ENTITY_FILE  # noqa: E402

_DEPLOYSCHEMA = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "infra", "lib", "nestedStacks", "searchAndIndexing",
    "constructs", "schemaDeploy", "deployschema.ts"))


def _ts_list(source, name):
    match = re.search(rf"const {name} = \[(.*?)\];", source, re.S)
    assert match, name
    return re.findall(r'"([a-z_]+)"', match.group(1))


@pytest.mark.unit
class TestFields:
    def test_asset_fields(self):
        assert umi.field_names(ENTITY_ASSET) == [
            "num_um_dl_count", "num_um_dl_filecount", "date_um_dl_last",
            "num_um_dlviewer_count", "num_um_dlviewer_filecount", "date_um_dlviewer_last",
            "num_um_ul_count", "date_um_ul_last", "num_um_wf_count", "date_um_wf_last", "num_um_fav_count"]

    def test_file_fields(self):
        assert umi.field_names(ENTITY_FILE) == [
            "num_um_dl_count", "date_um_dl_last", "num_um_dlviewer_count", "date_um_dlviewer_last"]

    def test_no_actor_field_is_indexed(self):
        assert not [n for n in umi.all_field_names() if "by" in n.split("_")[-1]]

    @pytest.mark.parametrize("entity,counts,dates", [
        (ENTITY_ASSET, "USAGE_ASSET_COUNTS", "USAGE_ASSET_DATES"),
        (ENTITY_FILE, "USAGE_FILE_COUNTS", "USAGE_FILE_DATES"),
    ])
    def test_the_infra_mapping_declares_the_same_fields(self, entity, counts, dates):
        source = open(_DEPLOYSCHEMA).read()
        declared = set(_ts_list(source, counts)) | set(_ts_list(source, dates))
        assert declared == set(umi.field_names(entity))
        assert set(_ts_list(source, dates)) == {n for n in umi.field_names(entity) if n.startswith("date_")}
        assert f'"{umi.DATE_FORMAT}"' in source

    def test_mapping_types(self):
        props = umi.mapping_properties(ENTITY_ASSET)
        assert props["num_um_dl_count"] == {"type": "long"}
        assert props["date_um_dl_last"] == {"type": "date", "format": umi.DATE_FORMAT}


@pytest.mark.unit
class TestDocumentFields:
    def test_values_from_a_row(self):
        row = {"pk": "A#db#a", "sk": "#A", "dlCount": 7, "dlFileCount": 9, "lastDlAt": "2026-12-30T10:00:00.123Z",
               "lastDlBy": "alice", "favCount": 2}
        fields = umi.document_fields(row, ENTITY_ASSET)
        assert fields == {"num_um_dl_count": 7, "num_um_dl_filecount": 9,
                          "date_um_dl_last": "2026-12-30T10:00:00.123Z", "num_um_fav_count": 2}
        assert "alice" not in str(fields)

    def test_no_row_and_redirect_give_nothing(self):
        assert umi.document_fields(None, ENTITY_FILE) == {}
        assert umi.document_fields({"movedTo": "F#/b", "dlCount": 3}, ENTITY_FILE) == {}

    def test_a_negative_count_reads_zero(self):
        assert umi.document_fields({"favCount": -1}, ENTITY_ASSET) == {"num_um_fav_count": 0}


@pytest.mark.unit
class TestTargets:
    def test_asset_row(self):
        assert umi.document_target("A#db#my#asset", "#A") == (ENTITY_ASSET, "db", "my#asset", None)

    def test_file_row(self):
        assert umi.document_target("A#db#a", "F#/x/y.glb") == (ENTITY_FILE, "db", "a", "/x/y.glb")

    @pytest.mark.parametrize("pk,sk", [("D#db", "#D"), ("A#db#a", "F#sha256:abc"), ("A#db", "#A"), ("x", "#A")])
    def test_rows_no_document_carries(self, pk, sk):
        assert umi.document_target(pk, sk) is None


def _record(pk, sk, image=None, event="MODIFY", seq="1"):
    rec = {"eventName": event, "dynamodb": {"Keys": {"pk": {"S": pk}, "sk": {"S": sk}}, "SequenceNumber": seq}}
    if image is not None:
        rec["dynamodb"]["NewImage"] = {k: ({"N": str(v)} if isinstance(v, int) else {"S": v}) for k, v in image.items()}
    return rec


@pytest.mark.unit
class TestNewestImages:
    def test_the_last_image_per_key_wins(self):
        latest = umi.newest_images([
            _record("A#db#a", "#A", {"dlCount": 1}), _record("A#db#a", "#A", {"dlCount": 5}),
            _record("A#db#b", "#A", {"dlCount": 2})])
        assert latest[("A#db#a", "#A")]["dlCount"] == 5 and len(latest) == 2

    def test_a_remove_is_none(self):
        latest = umi.newest_images([_record("A#db#a", "#A", {"dlCount": 1}), _record("A#db#a", "#A", event="REMOVE")])
        assert latest[("A#db#a", "#A")] is None


@pytest.mark.unit
class TestReadDocumentFields:
    def test_switch_off_reads_nothing(self, monkeypatch):
        import common.usageMetrics as um
        monkeypatch.setattr(um, "usage_metrics_enabled", lambda: False)
        import common.usageMetricsRead as umr
        calls = []
        monkeypatch.setattr(umr, "batch_get_rows", lambda keys: calls.append(keys) or {})
        assert umi.read_document_fields(ENTITY_ASSET, "db", "a") == {}
        assert calls == []

    def test_reads_the_original_database_row(self, monkeypatch):
        import common.usageMetrics as um
        import common.usageMetricsRead as umr
        monkeypatch.setattr(um, "usage_metrics_enabled", lambda: True)
        seen = []

        def rows(keys):
            keys = list(keys)
            seen.extend(keys)
            return {keys[0]: {"dlCount": 4}}
        monkeypatch.setattr(umr, "batch_get_rows", rows)
        assert umi.read_document_fields(ENTITY_ASSET, "db#deleted", "a") == {"num_um_dl_count": 4}
        assert seen == [("A#db#a", "#A")]

    def test_a_failed_read_never_blocks_indexing(self, monkeypatch):
        import common.usageMetrics as um
        import common.usageMetricsRead as umr
        monkeypatch.setattr(um, "usage_metrics_enabled", lambda: True)

        def boom(keys):
            raise umr.UsageMetricsReadError("down")
        monkeypatch.setattr(umr, "batch_get_rows", boom)
        assert umi.read_document_fields(ENTITY_FILE, "db", "a", "/f") == {}
