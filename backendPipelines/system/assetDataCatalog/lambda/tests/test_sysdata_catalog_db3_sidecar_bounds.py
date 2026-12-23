#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The sidecar definitions file is untrusted: bounds on what its references can build, the pin that ties the
extractor to the file inference read, and the sweep of work directories a stopped invocation left."""

import hashlib
import os
import time
import tracemalloc

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_db3_fixtures import custom_cdr, db3_bytes, standard_recording, string_cdr
from sysdata_catalog_extract_world import ExtractWorld
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

NAME = "ros2-message-definitions.txt"
SIDECAR = (b"MSG: vams_test_msgs/Custom\nint32 value\n")
CUSTOM = [("/custom", "vams_test_msgs/msg/Custom", [(10, custom_cdr(7)), (11, custom_cdr(8))])]


def mutual_sidecar(count: int) -> bytes:
    """``count`` sections that each name every other section as a field: the closure of any type is all of them."""
    bodies = []
    for number in range(count):
        lines = ["int32 v"] + ["pkg/T%d x%d" % (other, other) for other in range(count) if other != number]
        bodies.append("MSG: pkg/T%d\n" % number + "\n".join(lines) + "\n" + "=" * 80 + "\n")
    return "".join(bodies).encode()


def recording(count: int):
    return [("/t%d" % number, "pkg/msg/T%d" % number, [(1, b"\x00\x01\x00\x00\x00\x00\x00\x00")])
            for number in range(count)]


# -- the bounds ---------------------------------------------------------------------------------------------------

def test_what_one_sidecar_builds_is_bounded_in_total_and_per_definition():
    module = load_local("catalogRosDb3")
    sidecar = module.parse_sidecar(mutual_sidecar(120))
    started = time.time()
    built = [sidecar.get("pkg/T%d" % number) for number in range(120)]
    assert time.time() - started < 10
    assert sum(len(item) for item in built if item) <= module.SIDECAR_BUILT_TOTAL_LIMIT
    assert all(len(item) <= module.SIDECAR_DEFINITION_BYTES_LIMIT for item in built if item)
    assert sidecar.refused > 0 and b"" in built


def test_the_seven_hundred_type_sidecar_costs_little_time_and_memory():
    module = load_local("catalogRosDb3")
    data = mutual_sidecar(700)
    assert len(data) > 6 * 1024 * 1024
    tracemalloc.start()
    started = time.time()
    sidecar = module.parse_sidecar(data)
    for number in range(700):
        assert len(sidecar.get("pkg/T%d" % number) or b"") <= module.SIDECAR_DEFINITION_BYTES_LIMIT
    elapsed = time.time() - started
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert elapsed < 30
    # The parsed text and the dependency lists, plus at most the built total, not hundreds of megabytes.
    assert peak < 256 * 1024 * 1024


def test_a_closure_over_the_section_bound_is_refused_and_stays_refused():
    module = load_local("catalogRosDb3")
    count = module.SIDECAR_CLOSURE_SECTIONS_LIMIT + 5
    parts = ["MSG: p/Root\n" + "".join("p/C%d f%d\n" % (n, n) for n in range(count))]
    parts += ["MSG: p/C%d\nint8 x\n" % n for n in range(count)]
    sidecar = module.parse_sidecar(("=" * 80 + "\n").join(parts).encode())
    assert sidecar.get("p/Root") == module.REFUSED
    assert sidecar.get("p/msg/Root") == module.REFUSED and sidecar.refused == 1
    assert sidecar.get("p/C1") != module.REFUSED     # a leaf type of the same file still builds


def test_one_section_over_the_definition_bound_is_refused():
    module = load_local("catalogRosDb3")
    big = "MSG: p/Big\n" + "# " + "x" * module.SIDECAR_DEFINITION_BYTES_LIMIT + "\nint8 x\n"
    assert module.parse_sidecar(big.encode()).get("p/Big") == module.REFUSED


def test_a_definition_built_before_the_total_is_spent_is_still_served():
    module = load_local("catalogRosDb3")
    # Forty small types that each name one shared 500 KB section: each build is about 500 KB, so the total passes
    # its bound after sixteen builds, though the file is far below 8 MiB.
    shared = "MSG: p/Shared\n# " + "y" * 500_000 + "\nint8 x\n"
    pieces = ["MSG: p/Small\nint8 x\n", shared] + ["MSG: p/U%d\np/Shared s\n" % n for n in range(40)]
    sidecar = module.parse_sidecar(("=" * 80 + "\n").join(pieces).encode())
    first = sidecar.get("p/Small")
    results = [sidecar.get("p/U%d" % number) for number in range(40)]
    assert first and sidecar.get("p/Small") == first
    assert all(item for item in results[:10]) and any(item == module.REFUSED for item in results)
    assert sum(len(item) for item in results) + len(first) <= module.SIDECAR_BUILT_TOTAL_LIMIT
    assert sidecar.get("p/U0") == results[0] and results[0]       # what was built stays served


def test_the_guard_runs_while_a_closure_is_walked_and_between_topics():
    module = load_local("catalogRosDb3")
    sidecar = module.parse_sidecar(("=" * 80 + "\n").join(
        ["MSG: p/A\n" + "".join("p/N%d f%d\n" % (n, n) for n in range(100))] +
        ["MSG: p/N%d\nint8 x\n" % n for n in range(100)]).encode())
    calls = []
    assert sidecar.get("p/A", None, lambda: calls.append(1))
    assert len(calls) >= 1

    class Stop(Exception):
        pass

    def stop():
        raise Stop()
    other = module.parse_sidecar(("=" * 80 + "\n").join(
        ["MSG: p/A\n" + "".join("p/N%d f%d\n" % (n, n) for n in range(100))] +
        ["MSG: p/N%d\nint8 x\n" % n for n in range(100)]).encode())
    with pytest.raises(Stop):
        other.get("p/A", None, stop)
    bag_module = load_local("catalogSqlite")
    source = bag_module.BytesPageSource(db3_bytes(standard_recording()))
    bag = module.Db3Bag(source, len(source._data))
    with pytest.raises(Stop):
        module.topic_entries(bag, sidecar, stop)


def test_a_refused_type_is_envelope_only_and_the_shipped_definition_does_not_take_its_place():
    module = load_local("catalogRosDb3")
    big = "MSG: std_msgs/String\n" + "# " + "x" * module.SIDECAR_DEFINITION_BYTES_LIMIT + "\nstring data\n"
    sidecar = module.parse_sidecar(big.encode())
    bag_module = load_local("catalogSqlite")
    source = bag_module.BytesPageSource(db3_bytes([("/c", "std_msgs/msg/String", [(1, string_cdr("x"))])],
                                                  schema_version=3))
    bag = module.Db3Bag(source, len(source._data))
    assert module.topic_definition(bag, bag.topics[0], sidecar) == ("", b"")
    assert module.topic_definition(bag, bag.topics[0], None)[0] == "ros2msg"


def test_the_digest_is_the_sha256_of_the_file_even_when_it_is_refused():
    module = load_local("catalogRosDb3")
    for data in (SIDECAR, b"\xff\xfe", b"x" * (module.SIDECAR_BYTES_LIMIT + 1), b""):
        assert module.parse_sidecar(data).digest == hashlib.sha256(data).hexdigest()


# -- through inference ------------------------------------------------------------------------------------------------

def test_four_hundred_topics_and_a_mutual_sidecar_do_not_stop_the_run():
    inference = load_local("catalogInference")
    asset = FakeAsset()
    asset.put("/f/bag.db3", db3_bytes(recording(400), schema_version=4, distro=None))
    asset.put("/f/" + NAME, mutual_sidecar(400))
    tracemalloc.start()
    started = time.time()
    result = asset.infer()
    elapsed = time.time() - started
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert elapsed < 20 and peak < 200 * 1024 * 1024
    assert len(result.document["tables"]) == inference.MAX_TABLES
    assert all([column["name"] for column in table["columns"]] == ["payload_bytes"]
               for table in result.document["tables"])
    assert not any(entry.get("reason") == "unreadableFile" for entry in result.skipped)


def test_the_run_deadline_is_honoured_between_topics(monkeypatch):
    inference = load_local("catalogInference")
    asset = FakeAsset()
    asset.put("/f/bag.db3", db3_bytes(recording(60), schema_version=4, distro=None))
    asset.put("/f/" + NAME, mutual_sidecar(60))
    ticks = iter(range(10 ** 6))
    monkeypatch.setattr(asset._inference, "_clock", lambda: next(ticks) * 5.0)
    result = asset.infer()
    assert result.skipped == [{"relativeFileKey": "/f/bag.db3", "reason": "unreadableFile"}]


# -- the pin ------------------------------------------------------------------------------------------------------------

def infer(files):
    asset = FakeAsset()
    for key, data in files.items():
        asset.put(key, data)
    return asset.infer()


def test_inference_pins_the_sidecar_it_read_on_each_db3_table():
    bag = db3_bytes(standard_recording() + CUSTOM)
    pinned = infer({"/b/a.db3": bag, "/b/" + NAME: SIDECAR})
    digest = hashlib.sha256(SIDECAR).hexdigest()
    assert pinned.document["tables"] and all(table["definitionsSha256"] == digest
                                             for table in pinned.document["tables"])
    assert not any("definitionsSha256" in table for table in infer({"/b/a.db3": bag}).document["tables"])
    assert not any("definitionsSha256" in table for table in
                   infer({"/b/a.db3": bag, "/b/" + NAME: b"\xff\xfe"}).document["tables"])
    assert not any("definitionsSha256" in table for table in
                   infer({"/b/a.parquet": b"PAR1"}).document["tables"])


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def extract(world, bag, sidecar_at_inference, sidecar_now, key="/bag/a_0.db3"):
    files = {key: bag}
    if sidecar_at_inference is not None:
        files["/bag/" + NAME] = sidecar_at_inference
    document = infer(files).document
    version = world.put(key, bag)
    if sidecar_now is not None:
        world.put("/bag/" + NAME, sidecar_now)
    names = [table["name"] for table in document["tables"]]
    return world.extract_one(world.item(key, version, tables=names), document), document


def test_the_extractor_uses_the_sidecar_inference_read(world):
    result, _ = extract(world, db3_bytes(standard_recording() + CUSTOM), SIDECAR, SIDECAR)
    assert result["status"] == "ok"


@pytest.mark.parametrize("now", [b"MSG: vams_test_msgs/Custom\nint64 value\n", b"", b"\xff\xfe", None])
def test_a_changed_or_missing_sidecar_skips_the_file_with_a_stable_reason(world, now):
    result, _ = extract(world, db3_bytes(standard_recording() + CUSTOM), SIDECAR, now)
    assert result["status"] == "skipped" and result["reason"] == "sidecarChanged"
    assert result["tables"] == [] and result["fileIndexRow"]["format"] == "db3"


def test_an_oversized_sidecar_now_is_a_change(world):
    module = load_local("catalogRosDb3")
    result, _ = extract(world, db3_bytes(standard_recording() + CUSTOM), SIDECAR,
                        b"x" * (module.SIDECAR_BYTES_LIMIT + 1))
    assert result["status"] == "skipped" and result["reason"] == "sidecarChanged"


def test_a_table_without_a_pin_ignores_a_sidecar_that_appeared_later(world):
    result, _ = extract(world, db3_bytes(standard_recording() + CUSTOM), None, SIDECAR)
    assert result["status"] == "ok"


def test_the_extractor_survives_the_mutual_sidecar(world):
    bag = db3_bytes(recording(150), schema_version=4, distro=None)
    started = time.time()
    result, _ = extract(world, bag, mutual_sidecar(150), mutual_sidecar(150))
    assert result["status"] == "ok" and time.time() - started < 30


def test_the_extractor_guard_runs_between_topics(world, monkeypatch):
    extractor = world.extract
    bag = db3_bytes(recording(30), schema_version=4, distro=None)
    document = infer({"/bag/a_0.db3": bag}).document
    version = world.put("/bag/a_0.db3", bag)
    ticks = {"count": 0}
    original = extractor._Deadline.check

    def counting(self):
        ticks["count"] += 1
        return original(self)
    monkeypatch.setattr(extractor._Deadline, "check", counting)
    world.extract_one(world.item("/bag/a_0.db3", version, tables=[t["name"] for t in document["tables"]]), document)
    assert ticks["count"] > 30


# -- the schema contract ----------------------------------------------------------------------------------------------

def test_the_pipeline_schema_takes_the_digest_on_a_db3_table_only():
    schema = load_local("catalogSchema")
    digest = "ab" * 32

    def document(fmt, value):
        table = {"name": "t", "source": "extract", "format": fmt, "location": "d/", "match": ["d/*.x"],
                 "columns": [{"name": "payload_bytes", "type": "bigint"}], "topics": ["/a"],
                 "timeColumn": "log_time_ns", "timeUnit": "ns"}
        if value is not None:
            table["definitionsSha256"] = value
        return schema.serialise_schema({"schemaVersion": 1, "tables": [table]}) if hasattr(schema, "serialise_schema") \
            else __import__("json").dumps({"schemaVersion": 1, "tables": [table]}).encode()
    schema.parse_catalog_schema(document("db3", digest))
    for fmt, value in (("db3", "xyz"), ("db3", "AB" * 32), ("mcap", digest), ("bag", digest)):
        with pytest.raises(schema.CatalogSchemaInvalid):
            schema.parse_catalog_schema(document(fmt, value))


# -- stale work directories ---------------------------------------------------------------------------------------------

def test_the_sweep_removes_the_directories_of_dead_processes_and_of_this_one_only(tmp_path):
    module = load_local("catalogRosDb3")
    own = tmp_path / ("catalog-db3-%d-abc" % os.getpid())
    dead = tmp_path / "catalog-db3-4194999-abc"
    alive = tmp_path / ("catalog-db3-%d-abc" % os.getppid())
    legacy = tmp_path / "catalog-db3-abc123"
    other = tmp_path / ("other-%d-abc" % os.getpid())
    plain_file = tmp_path / ("catalog-db3-%d-file" % os.getpid())
    for directory in (own, dead, alive, legacy, other):
        directory.mkdir()
        (directory / "bag.db3").write_bytes(b"x" * 10)
    plain_file.write_bytes(b"x")
    assert module.remove_stale_directories(str(tmp_path), "catalog-db3-") == 2
    assert not own.exists() and not dead.exists()
    assert alive.exists() and legacy.exists() and other.exists() and plain_file.exists()
    assert module.remove_stale_directories(str(tmp_path / "missing"), "catalog-db3-") == 0


def test_the_work_prefix_carries_the_process_id():
    module = load_local("catalogRosDb3")
    assert module.work_directory_prefix("catalog-db3-") == "catalog-db3-%d-" % os.getpid()


def test_a_compressed_bag_read_removes_what_a_stopped_invocation_left(tmp_path, monkeypatch):
    import tempfile
    import zstandard
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    module = load_local("catalogRosDb3")
    leftover = tmp_path / (module.work_directory_prefix("catalog-db3-") + "stopped")
    leftover.mkdir()
    (leftover / "bag.db3").write_bytes(b"\x00" * 1000)
    asset = FakeAsset().put("/b/a.db3.zstd", zstandard.ZstdCompressor().compress(db3_bytes()))
    result = asset.infer()
    assert len(result.document["tables"]) == 3 and os.listdir(tmp_path) == []


def test_the_extract_handler_sweeps_before_it_makes_its_directory():
    source = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extractFile.py")).read()
    assert source.index("remove_stale_directories(WORK_ROOT, WORK_PREFIX)") < source.index("tempfile.mkdtemp(")
