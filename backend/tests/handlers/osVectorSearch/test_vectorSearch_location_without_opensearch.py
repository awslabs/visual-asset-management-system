# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Natural-language search without OpenSearch still carries what the Map view plots (#1738).

With no OpenSearch mode the hits had no ``geo_MD_location`` or location ``MD_`` keys, because those come
from the OpenSearch documents. The handler now reads them from the metadata table, as the indexers do, for
the hits of the answer page only, after the per-hit Casbin check, and only the location keys. A fake
metadata table answers the one index Query by its key.
"""

import copy
import json
from unittest.mock import MagicMock

import pytest

from tests.handlers.osVectorSearch.test_vectorSearchService import FakeStore, call, item, rows, svc  # noqa: F401 -- the fixture

POLYGON = {"type": "Polygon", "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]]}


def record(key, value, value_type="string"):
    return {"metadataKey": key, "metadataValue": value, "metadataValueType": value_type}


class FakeMetadataTable:
    """Answers ``query`` for the metadata table's index by its key attribute, in pages of ``page_size``."""

    def __init__(self, by_key, fail_keys=(), page_size=1000):
        self.by_key, self.fail_keys, self.page_size = by_key, set(fail_keys), page_size
        self.queries = []

    def query(self, **kwargs):
        key = kwargs["KeyConditionExpression"]._values[1]
        self.queries.append(copy.deepcopy({"IndexName": kwargs["IndexName"], "key": key}))
        if key in self.fail_keys:
            raise RuntimeError("DynamoDB is unavailable")
        records = self.by_key.get(key, [])
        start = int(kwargs.get("ExclusiveStartKey", {}).get("n", 0))
        page = records[start:start + self.page_size]
        response = {"Items": page}
        if start + self.page_size < len(records):
            response["LastEvaluatedKey"] = {"n": start + self.page_size}
        return response


@pytest.fixture
def table(svc, monkeypatch):
    monkeypatch.setenv("ASSET_FILE_METADATA_STORAGE_TABLE_NAME", "test-asset-file-metadata")
    fake = FakeMetadataTable({})
    svc.dynamodb = MagicMock()
    svc.dynamodb.Table.return_value = fake
    svc.opensearch_disabled = True
    return fake


def hits_of(body):
    return body["hits"]["hits"]


@pytest.mark.unit
class TestAnAssetAnswer:
    def test_the_asset_hit_carries_its_location_from_the_metadata_table(self, svc, table):
        rows(svc, ("db1", "a1"))
        table.by_key["db1:a1:/"] = [
            record("location", json.dumps(POLYGON)), record("Latitude", "47.61"), record("color", "red"),
            record("VAMS_internal", "x"), record("REINDEX_METADATA_RECORD", "x"),
        ]
        status, body = call(svc, FakeStore([item(path="a.glb")]), {"query": "tractor", "entityTypes": ["asset"]})

        assert status == 200
        (hit,) = hits_of(body)
        assert hit["_source"]["geo_MD_location"] == POLYGON
        assert hit["_source"]["MD_"] == {"location": json.dumps(POLYGON), "Latitude": 47.61}  # numeric text is normalized as the indexers do
        assert table.queries == [{"IndexName": "DatabaseIdAssetIdFilePathIndex", "key": "db1:a1:/"}]
        assert body["warnings"] == []

    def test_latitude_and_longitude_strings_give_a_point(self, svc, table):
        rows(svc, ("db1", "a1"))
        table.by_key["db1:a1:/"] = [record("lat", "47.61"), record("lon", "-122.33")]
        _, body = call(svc, FakeStore([item()]), {"query": "x", "entityTypes": ["asset"]})
        assert hits_of(body)[0]["_source"]["geo_MD_location"]["type"] == "Point"

    def test_a_fractional_seconds_date_beside_a_location_still_gives_the_pin(self, svc, table):
        """D3 of the #2310 review: the metadata reader logged through an undefined name on this value, so the
        step turned it into a location:unavailable warning and no pin."""
        rows(svc, ("db1", "a1"))
        table.by_key["db1:a1:/"] = [record("observed", "2026-01-01T10:00:00.123Z"), record("lat", "47.61"),
                                    record("lon", "-122.33")]
        status, body = call(svc, FakeStore([item()]), {"query": "x", "entityTypes": ["asset"]})
        assert status == 200
        assert hits_of(body)[0]["_source"]["geo_MD_location"]["type"] == "Point"
        assert body["warnings"] == []

    def test_a_malformed_location_gives_no_geo_field_and_no_error(self, svc, table):
        rows(svc, ("db1", "a1"))
        table.by_key["db1:a1:/"] = [record("location", "not json at all")]
        status, body = call(svc, FakeStore([item()]), {"query": "x", "entityTypes": ["asset"]})
        assert status == 200
        assert "geo_MD_location" not in hits_of(body)[0]["_source"]
        assert body["warnings"] == []

    def test_an_asset_without_metadata_gains_no_field(self, svc, table):
        rows(svc, ("db1", "a1"))
        _, body = call(svc, FakeStore([item()]), {"query": "x", "entityTypes": ["asset"]})
        source = hits_of(body)[0]["_source"]
        assert "geo_MD_location" not in source and "MD_" not in source

    def test_metadata_on_a_second_page_is_read(self, svc, table):
        rows(svc, ("db1", "a1"))
        table.page_size = 1
        table.by_key["db1:a1:/"] = [record("color", "red"), record("lat", "47.61"), record("lon", "-122.33")]
        _, body = call(svc, FakeStore([item()]), {"query": "x", "entityTypes": ["asset"]})
        assert hits_of(body)[0]["_source"]["geo_MD_location"]["type"] == "Point"
        assert len(table.queries) == 3

    def test_only_the_first_size_assets_are_read(self, svc, table):
        count = 150
        rows(svc, *[("db1", f"a{i:03d}") for i in range(count)])
        store = FakeStore([item(asset=f"a{i:03d}", path=f"{i}.glb", distance=0.1 + i / 1000) for i in range(count)])
        _, body = call(svc, store, {"query": "x", "entityTypes": ["asset"], "size": 100})
        assert len(hits_of(body)) == 100
        assert len(table.queries) == 100

    def test_each_asset_is_read_once(self, svc, table):
        rows(svc, ("db1", "a1"))
        store = FakeStore([item(path="a.glb", distance=0.1), item(path="b.glb", distance=0.2)])
        call(svc, store, {"query": "x", "entityTypes": ["asset"]})
        assert [q["key"] for q in table.queries] == ["db1:a1:/"]


@pytest.mark.unit
class TestAFileAnswer:
    def test_the_file_hit_carries_its_own_files_location(self, svc, table):
        rows(svc, ("db1", "a1"))
        table.by_key["db1:a1:/"] = [record("location", json.dumps(POLYGON))]
        table.by_key["db1:a1:a.glb"] = [record("lat", "10.5"), record("lon", "20.5"), record("note", "hi")]
        status, body = call(svc, FakeStore([item(path="a.glb")]), {"query": "x"})

        assert status == 200
        source = hits_of(body)[0]["_source"]
        assert source["geo_MD_location"]["type"] == "Point"
        assert source["MD_"] == {"lat": 10.5, "lon": 20.5}
        assert [q["key"] for q in table.queries] == ["db1:a1:a.glb"]

    def test_the_file_hit_keeps_its_other_fields(self, svc, table):
        rows(svc, ("db1", "a1"))
        table.by_key["db1:a1:a.glb"] = [record("lat", "10.5"), record("lon", "20.5")]
        _, body = call(svc, FakeStore([item(path="a.glb")]), {"query": "x"})
        source = hits_of(body)[0]["_source"]
        assert source["str_key"] == "a.glb" and source["str_assetid"] == "a1"


@pytest.mark.unit
class TestWhatIsRead:
    def test_enrich_false_makes_no_read(self, svc, table):
        rows(svc, ("db1", "a1"))
        status, body = call(svc, FakeStore([item()]), {"query": "x", "enrich": False})
        assert status == 200
        assert table.queries == []

    def test_a_hit_the_caller_may_not_open_is_never_read(self, svc, table):
        rows(svc, ("db1", "a1"), ("db1", "a2"))
        svc.enforcer.enforce.side_effect = lambda obj, action: obj["assetName"] != "a2"
        store = FakeStore([item(asset="a1", path="a.glb", distance=0.1), item(asset="a2", path="b.glb", distance=0.05)])
        _, body = call(svc, store, {"query": "x"})
        assert [h["_source"]["str_assetid"] for h in hits_of(body)] == ["a1"]
        assert [q["key"] for q in table.queries] == ["db1:a1:a.glb"]

    def test_with_opensearch_on_the_metadata_table_is_not_read(self, svc, table):
        svc.opensearch_disabled = False
        svc._opensearch_step = MagicMock(side_effect=lambda request, hits, warnings, deadline: hits)
        svc._api_deadline = MagicMock(return_value=None)
        rows(svc, ("db1", "a1"))
        call(svc, FakeStore([item()]), {"query": "x"})
        assert table.queries == []
        assert svc._opensearch_step.called


@pytest.mark.unit
class TestAFailedRead:
    def test_the_hits_stay_and_the_answer_warns_once(self, svc, table):
        rows(svc, ("db1", "a1"), ("db1", "a2"))
        table.fail_keys = {"db1:a1:a.glb", "db1:a2:b.glb"}
        table.by_key["db1:a2:b.glb"] = [record("lat", "1"), record("lon", "2")]
        store = FakeStore([item(asset="a1", path="a.glb", distance=0.1), item(asset="a2", path="b.glb", distance=0.2)])
        status, body = call(svc, store, {"query": "x"})

        assert status == 200
        assert [h["_source"]["str_assetid"] for h in hits_of(body)] == ["a1", "a2"]
        warnings = [w for w in body["warnings"] if w["code"] == "location:unavailable"]
        assert len(warnings) == 1
        assert warnings[0]["message"]

    def test_a_good_read_still_lands_beside_a_failed_one(self, svc, table):
        rows(svc, ("db1", "a1"), ("db1", "a2"))
        table.fail_keys = {"db1:a1:a.glb"}
        table.by_key["db1:a2:b.glb"] = [record("lat", "1"), record("lon", "2")]
        store = FakeStore([item(asset="a1", path="a.glb", distance=0.1), item(asset="a2", path="b.glb", distance=0.2)])
        _, body = call(svc, store, {"query": "x"})
        by_asset = {h["_source"]["str_assetid"]: h["_source"] for h in hits_of(body)}
        assert "geo_MD_location" not in by_asset["a1"]
        assert by_asset["a2"]["geo_MD_location"]["type"] == "Point"

    def test_a_table_that_cannot_be_opened_warns_and_answers(self, svc, table):
        rows(svc, ("db1", "a1"))
        svc.dynamodb.Table.side_effect = RuntimeError("no table")
        status, body = call(svc, FakeStore([item()]), {"query": "x"})
        assert status == 200
        assert [w["code"] for w in body["warnings"]] == ["location:unavailable"]

    def test_reads_that_outlast_the_step_budget_warn(self, svc, table):
        rows(svc, ("db1", "a1"))
        svc.LOCATION_STEP_SECONDS = 0.0
        status, body = call(svc, FakeStore([item()]), {"query": "x"})
        assert status == 200
        assert [w["code"] for w in body["warnings"]] == ["location:unavailable"]
