#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Extraction of a bag above the whole-file bound by ranged reads (``ros2.rangeReads``): the same rows as the
download path, the requests made, the reason codes of a changed, truncated, hostile or slow object, and the limits
the deployment sets through its environment (moto, with the Fargate limits scaled down so small real bags count as
large)."""

import dataclasses
import struct

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_db3_fixtures import db3_bytes
from sysdata_catalog_extract_world import ROS2_DEF, ExtractWorld, cdr_message, real_mcap
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_range_fixtures import cdr_int, client_error, mcap_head, mcap_message, mcap_tail, record

pytestmark = pytest.mark.unit

DROPPED = ("relative_key", "version_id")
OTHER = "a2/"
GIB = 1024 ** 3


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def ranged(world, max_file=64, range_max=10 ** 9, seconds=600.0):
    """The Fargate limits scaled so a small bag is above the whole-file bound and inside the ranged bound."""
    return dataclasses.replace(world.extract.FARGATE_LIMITS, max_file_bytes=max_file, range_max_bytes=range_max,
                               range_seconds=seconds)


def mcap_data():
    return real_mcap([("/imu", "pkg/msg/Imu", "ros2msg", ROS2_DEF.encode(),
                       [(1000 + i, cdr_message(1.5 + i, [i, i + 1], "base", b"\x07" * 10)) for i in range(40)])])


def rows(world, table, key, root):
    source = world.keys.source_key(key)
    out = []
    for part in world.part_keys(table, root):
        if "part-%s-" % source in part:
            out += world.read_part(part).read().to_pylist()
    return sorted(({k: v for k, v in row.items() if k not in DROPPED} for row in out),
                  key=lambda row: (row["log_time_ns"], row["sequence"]))


def names_of(document):
    return [t["name"] for t in document["tables"]]


def both(world, key, data):
    """The same bag extracted by download (root a1/) and by range (root a2/)."""
    document = FakeAsset().put(key, data).infer().document
    names = names_of(document)
    normal = world.put(key, data)
    first = world.extract_one(world.item(key, normal, tables=names), document, limits=world.extract.FARGATE_LIMITS)
    version = world.put(key, data, root=OTHER)
    second = world.extract_one(world.item(key, version, tables=names), document, root=OTHER, limits=ranged(world))
    return first, second, rows(world, names[0], key, "a1/"), rows(world, names[0], key, OTHER)


def test_an_mcap_bag_read_by_range_gives_the_rows_of_the_download(world):
    first, second, plain, by_range = both(world, "/bag/a.mcap", mcap_data())
    assert first["status"] == second["status"] == "ok" and len(plain) == 40
    assert by_range == plain
    for field in ("topics", "message_count", "start_time_ns", "end_time_ns"):
        assert second["fileIndexRow"][field] == first["fileIndexRow"][field]


def test_the_ranged_item_downloads_nothing_and_asks_only_for_ranges_of_its_version(world):
    data = mcap_data()
    key = "/bag/a.mcap"
    document = FakeAsset().put(key, data).infer().document
    version = world.put(key, data)
    world.extract_one(world.item(key, version, tables=names_of(document)), document, limits=ranged(world))
    gets = [call for call in world.s3.named("get_object") if call["Key"] == "a1/bag/a.mcap"]
    assert gets and all(call["VersionId"] == version and call["Range"].startswith("bytes=") for call in gets)
    assert not [name for name in ("download_file", "download_fileobj") if world.s3.named(name)]
    assert max(int(call["Range"].split("-")[1]) for call in gets) < len(data)


def test_a_ranged_item_takes_the_objects_own_checksum_as_its_identity(world):
    first, second, _, _ = both(world, "/bag/a.mcap", mcap_data())
    identity = second["fileIndexRow"]["content_identity"]
    assert identity and identity.startswith("crc32:")           # the checksum S3 holds, not one of bytes it never read
    assert identity == first["fileIndexRow"]["content_identity"]


def test_a_ranged_item_of_an_object_without_a_checksum_has_no_identity(world, monkeypatch):
    monkeypatch.setattr(world.extract, "plan_identity", lambda head: None)
    key = "/bag/a.mcap"
    data = mcap_data()
    document = FakeAsset().put(key, data).infer().document
    version = world.put(key, data, root=OTHER)
    result = world.extract_one(world.item(key, version, tables=names_of(document)), document, root=OTHER,
                               limits=ranged(world))
    assert result["status"] == "ok"
    assert result["fileIndexRow"]["content_identity"] is None


@pytest.mark.parametrize("variant", ["in_file", "humble"])
def test_a_db3_bag_read_by_range_gives_the_rows_of_the_download(world, monkeypatch, variant):
    monkeypatch.setattr(world.extract, "RANGE_DB3_PAGE_BYTES", 4096)
    monkeypatch.setattr(world.extract, "RANGE_DB3_CACHED_PAGES", 3)
    data = db3_bytes() if variant == "in_file" else db3_bytes(schema_version=3, distro="humble")
    first, second, plain, by_range = both(world, "/bag/a_0.db3", data)
    assert first["status"] == second["status"] == "ok" and plain
    assert by_range == plain
    assert second["fileIndexRow"]["message_count"] == first["fileIndexRow"]["message_count"]


def test_a_db3_read_by_range_stays_inside_the_fetch_budget(world, monkeypatch):
    monkeypatch.setattr(world.extract, "RANGE_DB3_PAGE_BYTES", 4096)
    monkeypatch.setattr(world.extract, "RANGE_DB3_CACHED_PAGES", 2)
    data = db3_bytes()
    key = "/bag/a_0.db3"
    document = FakeAsset().put(key, data).infer().document
    version = world.put(key, data)
    result = world.extract_one(world.item(key, version, tables=names_of(document)), document, limits=ranged(world))
    assert result["status"] == "ok"
    fetched = sum(int(c["Range"].split("-")[1]) - int(c["Range"].split("=")[1].split("-")[0]) + 1
                  for c in world.s3.named("get_object") if c["Key"] == "a1/bag/a_0.db3" and "Range" in c)
    assert 0 < fetched <= world.extract.RANGE_FETCH_FACTOR * len(data)


def test_a_bag_above_the_ranged_bound_is_too_large_and_one_with_ranges_off_keeps_the_old_skip(world):
    data = mcap_data()
    document = FakeAsset().put("/bag/a.mcap", data).infer().document
    for key, limits in (("/bag/a.mcap", ranged(world, range_max=len(data) - 1)),
                        ("/bag/b.mcap", dataclasses.replace(ranged(world), range_max_bytes=0))):
        version = world.put(key, data)
        result = world.extract_one(world.item(key, version, tables=names_of(document)), document, limits=limits)
        assert (result["status"], result["reason"]) == ("skipped", "fileTooLargeForExtractor")
    assert not [c for c in world.s3.named("get_object") if c["Key"].startswith("a1/bag/")]


@pytest.mark.parametrize("key", ["/bag/a_0.db3.zstd", "/bag/a.bag", "/data/a.csv"])
def test_only_mcap_and_plain_db3_are_read_by_range(world, key):
    version = world.put(key, b"x" * 500)
    item = world.item(key, version, tables=["t"])
    document = {"schemaVersion": 1, "tables": [{"name": "t", "source": "extract", "format": "csv", "location": "d/",
                                                "match": ["*"], "columns": [{"name": "a", "type": "string"}]}]}
    result = world.extract_one(item, document, limits=ranged(world))
    assert (result["status"], result["reason"]) == ("skipped", "fileTooLargeForExtractor")
    assert [c for c in world.s3.named("get_object") if "Range" in c] == []


def test_a_planned_in_place_check_of_a_large_bag_is_not_a_ranged_read(world):
    data = mcap_data()
    key = "/bag/a.mcap"
    document = FakeAsset().put(key, data).infer().document
    version = world.put(key, data)
    result = world.extract_one(world.item(key, version, mode="inPlaceCheck", tables=names_of(document)), document,
                               limits=ranged(world))
    assert result["status"] == "skipped" and result["reason"] == "fileTooLargeForExtractor"


def test_a_version_that_vanishes_mid_run_ends_the_item_as_object_changed_and_writes_nothing(world, monkeypatch):
    data = mcap_data()
    key = "/bag/a.mcap"
    document = FakeAsset().put(key, data).infer().document
    version = world.put(key, data)
    monkeypatch.setattr(world.extract, "RANGE_MCAP_PAGE_BYTES", 128)
    state = {"calls": 0}
    real = world.raw.get_object

    def delete_on_third(**kwargs):
        state["calls"] += 1
        if state["calls"] == 3:
            world.raw.delete_object(Bucket=kwargs["Bucket"], Key=kwargs["Key"], VersionId=kwargs["VersionId"])
        return real(**kwargs)

    monkeypatch.setattr(world.raw, "get_object", delete_on_third)
    result = world.extract_one(world.item(key, version, tables=names_of(document)), document, limits=ranged(world))
    assert (result["status"], result["reason"]) == ("skipped", "objectChanged")
    assert world.part_keys(document["tables"][0]["name"]) == []


def test_a_truncated_bag_ends_with_the_container_reason_and_writes_nothing(world):
    key = "/bag/a.mcap"
    document = FakeAsset().put(key, mcap_data()).infer().document
    version = world.put(key, mcap_data()[:-60])
    result = world.extract_one(world.item(key, version, tables=names_of(document)), document, limits=ranged(world))
    assert (result["status"], result["reason"]) == ("skipped", "truncatedContainer")
    assert world.part_keys(document["tables"][0]["name"]) == []


def hostile_table():
    return {"name": "t", "source": "extract", "format": "mcap", "location": "bag/", "match": ["*.mcap"],
            "topics": ["/t"], "columns": [{"name": "n", "type": "int"}]}


def hostile(world, data, limits=None):
    version = world.put("/bag/h.mcap", data)
    return world.extract_one(world.item("/bag/h.mcap", version, tables=["t"]),
                             {"schemaVersion": 1, "tables": [hostile_table()]},
                             limits=limits or ranged(world, max_file=16))


def test_a_record_that_claims_more_than_the_record_bound_is_unreadable_not_fetched(world):
    lying = mcap_head() + struct.pack("<BQ", 0x90, 2 ** 40) + b"\x00" * 64 + mcap_tail()
    result = hostile(world, lying)
    assert (result["status"], result["reason"]) == ("skipped", "unreadableFile")
    assert max(int(c["Range"].split("-")[1]) for c in world.s3.named("get_object") if "Range" in c) < len(lying)


def test_a_record_that_runs_past_the_end_of_the_object_is_truncated(world):
    lying = mcap_head() + struct.pack("<BQ", 0x90, 5000) + b"\x00" * 64 + mcap_tail()
    result = hostile(world, lying)
    assert (result["status"], result["reason"]) == ("skipped", "truncatedContainer")


def test_a_message_of_an_unknown_channel_is_unreadable(world):
    data = mcap_head() + record(0x05, struct.pack("<HIQQ", 9, 0, 1, 1) + cdr_int(1)) + mcap_tail()
    assert hostile(world, data)["reason"] == "unreadableFile"


def test_a_good_hand_built_mcap_decodes_by_range(world):
    data = mcap_head() + b"".join(mcap_message(i, 100 + i, cdr_int(i)) for i in range(6)) + mcap_tail()
    result = hostile(world, data)
    assert result["status"] == "ok" and result["fileIndexRow"]["message_count"] == 6


def test_the_fetch_budget_ends_a_reader_that_needs_more_than_the_object_size_times_the_factor(world, monkeypatch):
    monkeypatch.setattr(world.extract, "RANGE_FETCH_FACTOR", 0)
    data = mcap_head() + mcap_message(0, 1, cdr_int(1)) + mcap_tail()
    result = hostile(world, data)
    assert (result["status"], result["reason"]) == ("skipped", "extractLimitExceeded")


def test_the_parts_are_bounded_by_the_disk_the_job_has(world, monkeypatch):
    monkeypatch.setattr(world.extract, "RANGE_PARTS_DISK_BYTES", 100)
    data = mcap_head() + b"".join(mcap_message(i, 100 + i, cdr_int(i)) for i in range(50)) + mcap_tail()
    result = hostile(world, data)
    assert (result["status"], result["reason"]) == ("skipped", "extractLimitExceeded")


def test_the_item_takes_the_ranged_read_time(world, monkeypatch):
    clock = {"now": 0.0}
    monkeypatch.setattr(world.extract, "_clock", lambda: clock["now"])
    data = mcap_head() + b"".join(mcap_message(i, 100 + i, cdr_int(i)) for i in range(3000)) + mcap_tail()
    real = world.extract._Deadline.check

    def advance(self):
        clock["now"] += 1.0
        return real(self)

    monkeypatch.setattr(world.extract._Deadline, "check", advance)
    result = hostile(world, data, ranged(world, max_file=16, seconds=60.0))
    assert (result["status"], result["reason"]) == ("failed", "extractTimeout")


def test_throttling_that_does_not_clear_is_a_read_error_for_the_step_not_a_verdict_on_the_file(world, monkeypatch):
    data = mcap_data()
    key = "/bag/a.mcap"
    document = FakeAsset().put(key, data).infer().document
    version = world.put(key, data)
    real = world.raw.get_object

    def throttled(**kwargs):
        if "Range" in kwargs:
            raise client_error("SlowDown", 503)
        return real(**kwargs)

    monkeypatch.setattr(world.raw, "get_object", throttled)
    monkeypatch.setattr(world.extract.catalogRangeReader.time, "sleep", lambda _s: None)
    with pytest.raises(world.extract.ExtractReadError):
        world.extract_one(world.item(key, version, tables=names_of(document)), document, limits=ranged(world))


# -- the deployment's switch ------------------------------------------------------------------------------------

def test_the_limits_carry_ranged_reads_only_from_two_valid_variables(world):
    ex = world.extract
    b, s = ex.RANGE_READS_BYTES_VARIABLE, ex.RANGE_READS_SECONDS_VARIABLE
    on = ex.fargate_limits({b: str(256 * GIB), s: "6000"})
    assert on.range_max_bytes == 256 * GIB and on.range_seconds == 6000.0
    assert on.max_file_bytes == ex.FARGATE_MAX_FILE_BYTES
    for environ in ({}, {b: str(256 * GIB)}, {s: "6000"}, {b: "abc", s: "6000"}, {b: str(63 * GIB), s: "6000"},
                    {b: str(513 * GIB), s: "6000"}, {b: str(256 * GIB), s: "6001"}, {b: str(256 * GIB), s: "59"},
                    {b: "-1", s: "6000"}):
        assert ex.fargate_limits(environ) == ex.FARGATE_LIMITS
    assert ex.FARGATE_LIMITS.range_max_bytes == 0


def test_the_lambda_limits_never_read_by_range(world):
    assert world.extract.LAMBDA_LIMITS.range_max_bytes == 0
    assert world.extract.RANGE_BAG_BYTES_MIN == world.extract.FARGATE_MAX_FILE_BYTES


def test_the_failed_file_fingerprint_is_unchanged_until_ranged_reads_are_set_and_then_follows_them(world):
    import hashlib
    import json

    from sysdata_catalog_harness import load_local
    failures = load_local("catalogFailures")
    base = {"DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB": "2048",
            "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR": "true"}
    old = hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()[:12]
    assert failures.limits_fingerprint(base) == old
    on = dict(base, DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES=str(256 * GIB),
              DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS="6000")
    assert failures.limits_fingerprint(on) != old
    assert failures.limits_fingerprint(dict(on, DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES=str(128 * GIB))) \
        != failures.limits_fingerprint(on)
