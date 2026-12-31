#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The plan of a run (pure: the reads of ``reuse_lookup`` are a fake)."""

import copy
import os
import re
from datetime import datetime
from unittest import mock

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT, load_local

pytestmark = pytest.mark.unit

HASH = "h" * 64
OLD_HASH = "o" * 64


@pytest.fixture(scope="module")
def plan():
    return load_local("catalogPlan")


@pytest.fixture(scope="module")
def keys():
    return load_local("dataCatalogKeys")


def column(name, type_="bigint"):
    return {"name": name, "type": type_}


def table(name, source="extract", fmt="mcap", location="bag/", match=None, columns=None):
    return {"name": name, "source": source, "format": fmt, "location": location,
            "match": match or [location + "*.mcap"], "columns": columns or [column("t_ns")]}


def document(*tables):
    return {"schemaVersion": 1, "tables": list(tables)}


def pf(plan_module, key, version="v1", size=10, **extra):
    return plan_module.PlanFile(key, version, size, extra.get("last_modified"), extra.get("etag", "e"))


def row(keys_module, key, version="v1", **attributes):
    item = {"recordKey": keys_module.file_record_key(key, version), "relativeFileKey": key, "versionId": version,
            "schemaHash": HASH, "state": "current", "contentIdentity": "SHA256:aaa"}
    item.update(attributes)
    return item


class Lookup:
    def __init__(self, identity=None, stamp=None, source_row=None, locations=None):
        self.identities = identity or {}
        self.stamp, self.source, self.locations = stamp, source_row, locations
        self.calls = []

    def content_identity(self, key, version):
        self.calls.append(("identity", key, version))
        return self.identities.get((key, version))

    def source_stamp(self, key, version):
        self.calls.append(("stamp", key, version))
        return self.stamp

    def source_row(self, database_id, asset_id, key, version):
        self.calls.append(("row", key, version))
        return self.source

    def part_locations(self, source_row, stamp):
        self.calls.append(("locations", stamp["relativeFileKey"]))
        return self.locations


CONTEXT = {"databaseId": "db1", "assetId": "a1"}


def build(plan_module, files, doc, rows=None, reason="upload", repair=None, lookup=None, **kwargs):
    return plan_module.build_plan(files, doc, HASH, rows or {}, reason, repair, lookup or Lookup(), context=CONTEXT,
                                  **kwargs)


# ---------------------------------------------------------------------------------------------------------------
# The listing
# ---------------------------------------------------------------------------------------------------------------

def test_listing_exclusions(plan):
    # The catalog's own folder is .vams-catalog/; a user folder named catalog/ is ordinary data.
    listed = ["/.vams-catalog/x", "/a.previewFile.png", "/pipelines/x", "/temp-uploads/y", "/data/", "/data/ok.csv",
              "/sub/init", "/data/workspace/z.csv", "/data/ok2.csv", "/catalog/x.csv"]
    assert plan.candidate_keys(listed) == ["/data/ok.csv", "/data/ok2.csv", "/catalog/x.csv"]


def test_a_staged_upload_is_not_considered_and_no_table_is_matched(plan):
    staged = "/temp-uploads/0123456789ab/a1/data/x.csv"
    with mock.patch.object(plan, "match_table") as spy:
        assert plan.candidate_keys([staged]) == []
        assert plan.candidate_keys(["/data/x.csv"]) == ["/data/x.csv"]
    spy.assert_not_called()


def test_the_reserved_segments_match_the_backend():
    with open(os.path.join(REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py"), encoding="utf-8") as handle:
        text = handle.read()
    block = text[text.index("RESERVED_S3_PREFIX_FOLDERS: FrozenSet[str] = frozenset("):]
    block = block[:block.index(")")]
    assert set(re.findall(r'"([a-z-]+)"', block)) == set(load_local("catalogPlan").RESERVED_SEGMENTS)


def test_listed_relative_keys(plan):
    keys = ["a1/x.csv", "a1//x.csv", "a1/a//b.csv", "a1/sub/y.csv"]
    result = plan.listed_relative_keys("a1/", keys, [])
    assert result.relative_keys == ["/x.csv", "/sub/y.csv"]
    assert result.empty_segment == ["//x.csv", "/a//b.csv"]
    assert result.nested == 0

    result = plan.listed_relative_keys("a1/", keys + ["a1/sub/b2/z.csv", "a1/sub/b2/.vams-catalog/schema.json"],
                                       ["a1/sub/b2/"])
    assert result.relative_keys == ["/x.csv", "/sub/y.csv"] and result.nested == 2

    result = plan.listed_relative_keys("a1/", ["a1/sub/b2/z.csv", "a1/sub/y.csv"], ["a1/sub/b"])
    assert result.relative_keys == ["/sub/y.csv"] and result.nested == 1  # used as given, by startswith

    with pytest.raises(ValueError):
        plan.listed_relative_keys("a1/", ["a10/x.csv"], [])


def test_no_key_is_built_by_hand():
    pattern = re.compile(r"\.lstrip\(\s*[\"']/|\.strip\(\s*[\"']/")
    for name in ("catalogPlan.py", "resolveSchema.py", "catalogGate.py"):
        with open(os.path.join(LAMBDA_DIR, name), encoding="utf-8") as handle:
            assert pattern.search(handle.read()) is None, name
    assert pattern.search('key.lstrip("/")')  # the control


# ---------------------------------------------------------------------------------------------------------------
# Skip, reuse and the modes
# ---------------------------------------------------------------------------------------------------------------

def test_skip_by_current_row(plan, keys):
    doc = document(table("imu"))
    files = [pf(plan, "/bag/a.mcap"), pf(plan, "/bag/b.mcap")]
    result = build(plan, files, doc, {"/bag/a.mcap": [row(keys, "/bag/a.mcap")]})
    assert [i["relativeFileKey"] for i in result.items] == ["/bag/b.mcap"]
    assert result.counts == {"considered": 2, "skippedAlreadyCatalogued": 1,
                             "skippedPreviouslyFailed": 0}


def test_a_row_under_another_hash_or_another_version_is_not_a_skip(plan, keys):
    doc = document(table("imu"))
    files = [pf(plan, "/bag/a.mcap", "v2")]
    rows = {"/bag/a.mcap": [row(keys, "/bag/a.mcap", "v1", contentIdentity="SHA256:zzz"),
                            row(keys, "/bag/a.mcap", "v2", schemaHash=OLD_HASH)]}
    result = build(plan, files, doc, rows, lookup=Lookup(identity={("/bag/a.mcap", "v2"): "SHA256:aaa"}))
    assert [i["mode"] for i in result.items] == ["extract"]


def test_skip_by_content_identity(plan, keys):
    doc = document(table("imu"))
    files = [pf(plan, "/bag/a.mcap", "v2", size=77, etag="new", last_modified=datetime(2027, 1, 2)),
             pf(plan, "/bag/b.mcap", "v1")]
    rows = {"/bag/a.mcap": [row(keys, "/bag/a.mcap", "v1")], "/bag/b.mcap": [row(keys, "/bag/b.mcap", "v1")]}
    lookup = Lookup(identity={("/bag/a.mcap", "v2"): "SHA256:aaa"})
    result = build(plan, files, doc, rows, lookup=lookup)
    assert result.items == [] and result.counts["skippedAlreadyCatalogued"] == 2
    refresh = result.hint_refresh["/bag/a.mcap"]
    assert refresh == {"recordKey": keys.file_record_key("/bag/a.mcap", "v1"), "sourceSize": 77,
                       "sourceLastModified": "2027-01-02T00:00:00", "sourceETag": "new"}
    assert "/bag/b.mcap" not in result.hint_refresh
    # only a key whose row names another version is HEADed
    assert lookup.calls == [("identity", "/bag/a.mcap", "v2")]


def test_a_different_identity_is_not_a_skip(plan, keys):
    doc = document(table("imu"))
    rows = {"/bag/a.mcap": [row(keys, "/bag/a.mcap", "v1")]}
    for identity in ({("/bag/a.mcap", "v2"): "SHA256:other"}, {}):
        result = build(plan, [pf(plan, "/bag/a.mcap", "v2")], doc, rows, lookup=Lookup(identity=identity))
        assert [i["mode"] for i in result.items] == ["extract"]


def test_reprocess_and_catalog_edit_force_extraction(plan, keys):
    doc = document(table("imu"))
    files = [pf(plan, "/bag/a.mcap"), pf(plan, "/bag/b.mcap")]
    rows = {"/bag/a.mcap": [row(keys, "/bag/a.mcap")], "/bag/b.mcap": [row(keys, "/bag/b.mcap")]}
    result = build(plan, files, doc, rows, reason="reprocess")
    assert [i["relativeFileKey"] for i in result.items] == ["/bag/a.mcap", "/bag/b.mcap"]
    result = build(plan, files, doc, rows, reason="catalogEdit", repair="/bag/a.mcap")
    assert [i["relativeFileKey"] for i in result.items] == ["/bag/a.mcap"]
    assert result.counts["skippedAlreadyCatalogued"] == 1


SOURCE_STAMP = {"databaseId": "db1", "assetId": "a0", "relativeFileKey": "/bag/src.mcap", "versionId": "vs"}


def test_reuse_from_change_stamp(plan, keys):
    doc = document(table("imu"))
    source = row(keys, "/bag/src.mcap", "vs", tableNames=["imu"])
    where = {"imu": "a0/.vams-catalog/tables/imu/run0/"}
    lookup = Lookup(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, stamp=SOURCE_STAMP, source_row=source,
                    locations=where)
    result = build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=lookup)
    item = result.items[0]
    assert item["mode"] == "reuse" and item["tableNames"] == ["imu"]
    assert item["reuseFrom"] == {"databaseId": "db1", "assetId": "a0", "relativeFileKey": "/bag/src.mcap",
                                 "versionId": "vs", "locations": where}
    for broken in (dict(identity={("/bag/a.mcap", "v1"): "SHA256:other"}),      # identity mismatch
                   dict(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, locations=None),   # no readable part
                   dict(identity={})):                                           # identity unknown
        args = dict(stamp=SOURCE_STAMP, source_row=source, locations=where)
        args.update(broken)
        result = build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=Lookup(**args))
        assert result.items[0]["mode"] == "extract" and "reuseFrom" not in result.items[0]
    stale = dict(source, schemaHash=OLD_HASH)  # hash mismatch
    lookup = Lookup(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, stamp=SOURCE_STAMP, source_row=stale,
                    locations=where)
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=lookup).items[0]["mode"] == "extract"


def test_reuse_is_off_when_the_run_forces_extraction(plan, keys):
    doc = document(table("imu"))
    lookup = Lookup(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, stamp=SOURCE_STAMP,
                    source_row=row(keys, "/bag/src.mcap", "vs", tableNames=["imu"]), locations={"imu": "x/"})
    result = build(plan, [pf(plan, "/bag/a.mcap")], doc, reason="reprocess", lookup=lookup)
    assert result.items[0]["mode"] == "extract" and lookup.calls == []


def test_reuse_from_archived_row(plan, keys):
    doc = document(table("imu"))
    archived = row(keys, "/bag/a.mcap", "v0", state="archived", tableNames=["imu"],
                   retainedLocations={"imu": ".vams-catalog/tables/imu/old/"})
    lookup = Lookup(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, locations={"imu": "a1/.vams-catalog/tables/imu/old/"})
    result = build(plan, [pf(plan, "/bag/a.mcap")], doc, {"/bag/a.mcap": [archived]}, lookup=lookup)
    item = result.items[0]
    assert item["mode"] == "reuse"
    assert item["reuseFrom"]["locations"] == {"imu": "a1/.vams-catalog/tables/imu/old/"}
    assert (item["reuseFrom"]["databaseId"], item["reuseFrom"]["assetId"]) == ("db1", "a1")
    assert item["reuseFrom"]["relativeFileKey"] == "/bag/a.mcap" and item["reuseFrom"]["versionId"] == "v0"


def test_modes_by_table_source(plan):
    doc = document(table("imu"),
                   table("data", source="inPlace", fmt="csv", location="data/", match=["data/*.csv"]),
                   table("ref", source="catalog", fmt="parquet", location=".vams-catalog/tables/ref/", match=["x/*.parquet"]))
    files = [pf(plan, "/bag/a.mcap"), pf(plan, "/data/a.csv"), pf(plan, "/x/b.parquet"), pf(plan, "/m/scene.glb")]
    modes = {i["relativeFileKey"]: i for i in build(plan, files, doc).items}
    assert modes["/bag/a.mcap"]["mode"] == "extract" and modes["/bag/a.mcap"]["tableNames"] == ["imu"]
    assert modes["/data/a.csv"]["mode"] == "inPlaceCheck" and modes["/data/a.csv"]["tableNames"] == ["data"]
    assert modes["/x/b.parquet"]["mode"] == "inPlaceCheck"
    assert modes["/m/scene.glb"]["mode"] == "indexOnly" and modes["/m/scene.glb"]["tableNames"] == []
    for item in modes.values():
        assert item["mode"] in plan.PLAN_MODES
        assert set(item) >= {"mode", "relativeFileKey", "versionId", "size", "lastModified", "sourceKey", "tableNames"}


def test_the_topic_tables_of_one_container_file_are_all_named(plan):
    doc = document(table("imu"), table("gps"), table("other", location="logs/", match=["logs/*.mcap"]))
    item = build(plan, [pf(plan, "/bag/a.mcap")], doc).items[0]
    assert item["tableNames"] == ["imu", "gps"]


def test_the_item_source_key_comes_from_the_key_module(plan, keys):
    item = build(plan, [pf(plan, "/bag/a.mcap")], document(table("imu"))).items[0]
    assert item["sourceKey"] == keys.source_key("/bag/a.mcap")


# ---------------------------------------------------------------------------------------------------------------
# Exclusivity and evolution
# ---------------------------------------------------------------------------------------------------------------

def exclusivity_document():
    return document(table("data", source="inPlace", fmt="csv", location="data/", match=["data/*.csv"],
                          columns=[column("a", "string")]), table("imu"))


def test_preview_file_beside_csv_in_a_user_in_place_folder(plan):
    doc = exclusivity_document()
    keys = ["/data/a.csv", "/data/a.csv.previewFile.png", "/bag/a.mcap"]
    result = plan.apply_exclusivity(doc, "user", keys)
    assert result.tables_to_deregister == [{"table": "data", "reason": "inPlaceLocationNotExclusive"}]
    assert [t["name"] for t in result.document["tables"]] == ["imu"]
    assert [t["name"] for t in doc["tables"]] == ["data", "imu"]  # the input is not changed
    files = [pf(plan, key) for key in plan.candidate_keys(keys)]
    items = build(plan, files, result.document).items
    assert all("data" not in item["tableNames"] for item in items)
    assert [i["relativeFileKey"] for i in items if "imu" in i["tableNames"]] == ["/bag/a.mcap"]
    clean = plan.apply_exclusivity(doc, "user", ["/data/a.csv", "/bag/a.mcap"])
    assert clean.tables_to_deregister == [] and [t["name"] for t in clean.document["tables"]] == ["data", "imu"]


def test_inferred_in_place_table_becomes_extract(plan):
    result = plan.apply_exclusivity(exclusivity_document(), "inferred",
                                    ["/data/a.csv", "/data/a.csv.previewFile.png", "/bag/a.mcap"])
    assert result.tables_to_deregister == []
    assert {t["name"]: t["source"] for t in result.document["tables"]} == {"data": "extract", "imu": "extract"}


def test_added_column_is_additive_and_skips_extraction(plan, keys):
    previous = document(table("imu", columns=[column("t_ns")]))
    current = document(table("imu", columns=[column("t_ns"), column("x", "double")]))
    classification = plan.classify_columns(previous, current)
    assert classification.column_changes == {"imu": "additive"} and classification.additive_only is True
    new_hash = keys.schema_hash(current)
    old_hash = keys.schema_hash(previous)
    rows = {k: [row(keys, k, schemaHash=old_hash)] for k in ("/bag/a.mcap", "/bag/b.mcap")}
    files = [pf(plan, k) for k in rows]
    result = plan.build_plan(files, current, new_hash, rows, "upload", None, Lookup(), additive_carry_from=old_hash,
                             context=CONTEXT, column_changes=classification.column_changes)
    assert result.items == [] and result.counts["skippedAlreadyCatalogued"] == 2
    assert result.hint_refresh["/bag/a.mcap"] == {"recordKey": keys.file_record_key("/bag/a.mcap", "v1"),
                                                  "schemaHash": new_hash}
    assert result.column_changes == {"imu": "additive"}


def test_type_change_is_incompatible(plan):
    previous = document(table("imu", columns=[column("t_ns"), column("x", "double")]))
    current = document(table("imu", columns=[column("t_ns"), column("x", "string")]))
    classification = plan.classify_columns(previous, current)
    assert classification.column_changes == {"imu": "incompatible"} and classification.additive_only is False


def test_additive_change_with_another_difference_extracts(plan):
    previous = document(table("imu", columns=[column("t_ns")]))
    current = document(table("imu", columns=[column("t_ns"), column("x", "double")], match=["bag/*.mcap", "bag/*.bag"]))
    classification = plan.classify_columns(previous, current)
    assert classification.column_changes == {"imu": "additive"} and classification.additive_only is False


def test_no_previous_document_and_unchanged_columns(plan):
    current = document(table("imu"))
    assert plan.classify_columns(None, current).column_changes == {}
    assert plan.classify_columns(None, current).additive_only is False
    same = plan.classify_columns(copy.deepcopy(current), current)
    assert same.column_changes == {} and same.additive_only is False


def test_columns_hash_is_the_declaration_order_hash(plan):
    one = table("imu", columns=[column("a"), column("b", "string")])
    two = table("imu", columns=[column("b", "string"), column("a")])
    assert plan.columns_hash(one) != plan.columns_hash(two)
    assert plan.columns_hash(one) == plan.columns_hash(copy.deepcopy(one))
    assert re.fullmatch(r"[0-9a-f]{64}", plan.columns_hash(one))
    nullable = copy.deepcopy(one)
    nullable["columns"][0]["nullable"] = True
    assert plan.columns_hash(nullable) == plan.columns_hash(one)  # nullable defaults to true


def test_another_asset_is_a_source_only_in_the_same_database_and_on_a_strong_identity(plan, keys):
    doc = document(table("imu"))
    where = {"imu": "a0/.vams-catalog/tables/imu/run0/"}
    source = row(keys, "/bag/src.mcap", "vs", tableNames=["imu"], contentIdentity="CRC32C:abc")
    weak = Lookup(identity={("/bag/a.mcap", "v1"): "CRC32C:abc"}, stamp=SOURCE_STAMP, source_row=source,
                  locations=where)
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=weak).items[0]["mode"] == "extract"
    strong_row = dict(source, contentIdentity="SHA256:aaa")
    other_db = dict(SOURCE_STAMP, databaseId="db0")
    lookup = Lookup(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, stamp=other_db, source_row=strong_row,
                    locations=where)
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=lookup).items[0]["mode"] == "extract"
    ok = Lookup(identity={("/bag/a.mcap", "v1"): "SHA256:aaa"}, stamp=SOURCE_STAMP, source_row=strong_row,
                locations=where)
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=ok).items[0]["mode"] == "reuse"
    same_asset = dict(SOURCE_STAMP, assetId="a1")
    weak_same = Lookup(identity={("/bag/a.mcap", "v1"): "CRC32C:abc"}, stamp=same_asset, source_row=source,
                       locations=where)
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, lookup=weak_same).items[0]["mode"] == "reuse"
