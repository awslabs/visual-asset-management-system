#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The version-pinned range reader (``catalogRangeReader``) against a fake S3 that serves ``Range`` and ``VersionId``
reads of a sparse object: windows, reads past the end, repeated ranges, version pinning, throttling and short reads."""

import pytest

from sysdata_catalog_harness import load_local
from sysdata_catalog_range_fixtures import GIB, MIB, BytesObject, FakeRangeS3, SparseObject

pytestmark = pytest.mark.unit


@pytest.fixture()
def lib():
    return load_local("catalogRangeReader")


def pattern(size):
    return bytes((i * 7 + i // 251) % 256 for i in range(size))


def source(lib, data=None, page=64, pages=4, **kwargs):
    data = pattern(1000) if data is None else data
    client = FakeRangeS3(BytesObject(data), script=kwargs.pop("script", None), always=kwargs.pop("always", None))
    sleeps = []
    reader = lib.VersionedRangeSource(client, "b", "k", "v1", len(data), etag='"e1"', page_bytes=page,
                                      cached_pages=pages, sleep=sleeps.append, jitter=lambda: 1.0, **kwargs)
    return reader, client, data, sleeps


def test_reads_match_the_object_across_page_boundaries(lib):
    reader, client, data, _ = source(lib)
    for offset, length in ((0, 10), (60, 10), (63, 2), (64, 64), (100, 500), (0, 1000), (999, 1)):
        assert reader.read(offset, length) == data[offset:offset + length]


def test_reads_past_the_end_return_what_is_left_and_then_nothing(lib):
    reader, client, data, _ = source(lib)
    assert reader.read(990, 100) == data[990:]
    assert reader.read(1000, 10) == b"" and reader.read(5000, 10) == b""
    assert reader.read(10, 0) == b"" and reader.read(10, -5) == b"" and reader.read(-1, 5) == b""
    assert all(int(call["Range"].split("-")[1]) < 1000 for call in client.gets)


def test_every_request_is_a_ranged_get_of_the_pinned_version_and_nothing_else(lib):
    reader, client, data, _ = source(lib)
    reader.read(0, 1000)
    assert client.gets and all(set(call) == {"Bucket", "Key", "VersionId", "Range"} for call in client.gets)
    assert {call["VersionId"] for call in client.gets} == {"v1"} and client.heads == []


def test_repeated_ranges_are_served_from_the_window_and_the_window_is_bounded(lib):
    reader, client, data, _ = source(lib, pages=2)
    reader.read(0, 10)
    reader.read(5, 10)
    reader.read(0, 64)
    assert len(client.gets) == 1
    reader.read(64, 10)
    reader.read(128, 10)                    # evicts page 0 (least recently used)
    assert len(reader._pages) == 2
    reader.read(0, 10)
    assert len(client.gets) == 4 and len(reader._pages) == 2


def test_the_least_recently_used_page_goes_first_not_the_oldest(lib):
    reader, client, data, _ = source(lib, pages=2)
    reader.read(0, 1)
    reader.read(64, 1)
    reader.read(0, 1)                       # page 0 is used again: page 1 is now the least recent
    reader.read(128, 1)
    assert sorted(reader._pages) == [0, 2]


def test_a_huge_sparse_object_is_read_without_being_built(lib):
    obj = SparseObject([(3 * 1024 * GIB, None)])
    client = FakeRangeS3(obj)
    reader = lib.VersionedRangeSource(client, "b", "k", "v1", obj.size, page_bytes=MIB, cached_pages=4)
    assert reader.read(obj.size - 5, 100) == bytes(5)
    assert reader.read(2 * 1024 * GIB, 7) == bytes(7)
    assert obj.generated == 2 * MIB
    assert len(reader._pages) <= 4


def test_an_empty_object_reads_as_empty(lib):
    reader, client, _, _ = source(lib, data=b"")
    assert reader.read(0, 10) == b"" and client.gets == []


def test_a_version_id_is_required(lib):
    for version in ("", "null", None):
        with pytest.raises(ValueError):
            lib.VersionedRangeSource(FakeRangeS3(BytesObject(b"x")), "b", "k", version, 1)


@pytest.mark.parametrize("fault", [("version", "v2"), ("etag", '"other"'), ("total", 999), ("span", 3),
                                   ("no_version", None), ("no_range", None)])
def test_an_answer_from_another_version_etag_length_or_range_ends_the_run(lib, fault):
    reader, client, _, _ = source(lib, script={2: fault})
    reader.read(0, 10)
    with pytest.raises(lib.ObjectChanged):
        reader.read(64, 10)


@pytest.mark.parametrize("code,status", [("NoSuchVersion", 404), ("NoSuchKey", 404), ("InvalidRange", 416),
                                         ("MethodNotAllowed", 405)])
def test_a_version_that_is_gone_or_a_range_the_object_cannot_answer_ends_the_run(lib, code, status):
    reader, client, _, sleeps = source(lib, script={2: ("error", code, status)})
    reader.read(0, 10)
    with pytest.raises(lib.ObjectChanged):
        reader.read(64, 10)
    assert sleeps == []


def test_a_first_etag_the_head_did_not_give_is_taken_from_the_first_answer(lib):
    data = pattern(300)
    client = FakeRangeS3(BytesObject(data), script={2: ("etag", '"different"')})
    reader = lib.VersionedRangeSource(client, "b", "k", "v1", 300, etag=None, page_bytes=64)
    reader.read(0, 10)
    with pytest.raises(lib.ObjectChanged):
        reader.read(64, 10)


def test_throttling_is_retried_with_bounded_doubling_waits_then_succeeds(lib):
    reader, client, data, sleeps = source(lib, script={1: ("error", "SlowDown", 503), 2: ("error", "SlowDown", 503),
                                                       3: ("error", "Throttling", 400)})
    assert reader.read(0, 10) == data[:10]
    assert len(client.gets) == 4 and reader.retries == 3
    assert sleeps == [0.5, 1.0, 2.0]


def test_the_wait_never_passes_its_ceiling_and_the_retries_are_bounded(lib):
    reader, client, data, sleeps = source(lib, always=("error", "SlowDown", 503))
    with pytest.raises(lib.RangeReadError):
        reader.read(0, 10)
    assert len(client.gets) == lib.ATTEMPTS == 6
    assert sleeps == [0.5, 1.0, 2.0, 4.0, 8.0] and max(sleeps) <= lib.BACKOFF_MAX_SECONDS


def test_a_5xx_with_an_unknown_code_is_retried_and_a_client_error_is_not(lib):
    reader, client, data, sleeps = source(lib, script={1: ("error", "WeirdFailure", 500)})
    assert reader.read(0, 10) == data[:10] and len(client.gets) == 2
    reader, client, data, sleeps = source(lib, always=("error", "AccessDenied", 403))
    with pytest.raises(lib.RangeReadError):
        reader.read(0, 10)
    assert len(client.gets) == 1 and sleeps == []


def test_the_deadline_is_checked_between_retries(lib):
    class Late(Exception):
        pass

    calls = []

    def check():
        calls.append(1)
        if len(calls) > 2:
            raise Late()

    data = pattern(500)
    client = FakeRangeS3(BytesObject(data), always=("error", "SlowDown", 503))
    reader = lib.VersionedRangeSource(client, "b", "k", "v1", 500, page_bytes=64, check=check,
                                      sleep=lambda _s: None)
    with pytest.raises(Late):
        reader.read(0, 10)
    assert len(client.gets) < lib.ATTEMPTS


def test_a_short_body_is_retried_and_a_persistently_short_one_is_a_read_error(lib):
    reader, client, data, sleeps = source(lib, script={1: ("short", 10)})
    assert reader.read(0, 64) == data[:64] and len(client.gets) == 2
    reader, client, data, sleeps = source(lib, always=("short", 10))
    with pytest.raises(lib.RangeReadError):
        reader.read(0, 64)
    assert len(client.gets) == 6


def test_a_dropped_connection_while_reading_the_body_is_retried(lib):
    reader, client, data, sleeps = source(lib, script={1: ("reset",)})
    assert reader.read(0, 20) == data[:20] and reader.retries == 1
    reader, client, data, sleeps = source(lib, always=("reset",))
    with pytest.raises(lib.RangeReadError):
        reader.read(0, 20)


def test_every_body_is_closed(lib):
    reader, client, data, _ = source(lib, script={1: ("short", 3), 2: ("reset",)})
    reader.read(0, 200)
    assert len(client.bodies) == len(client.gets) > 2 and all(body.closed for body in client.bodies)


def test_a_reader_that_asks_for_more_than_the_budget_is_stopped(lib):
    reader, client, data, _ = source(lib, budget_bytes=64 * 3)
    reader.read(0, 1)
    reader.read(64, 1)
    reader.read(128, 1)
    reader.read(0, 1)                       # cached: no new bytes
    with pytest.raises(lib.RangeBudgetExceeded):
        reader.read(192, 1)
    assert reader.fetched_bytes == 192


def test_a_hostile_index_going_back_and_forth_is_ended_by_the_budget_not_by_the_network(lib):
    reader, client, data, _ = source(lib, pages=1, budget_bytes=len(pattern(1000)) * 3)
    with pytest.raises(lib.RangeBudgetExceeded):
        for _ in range(1000):
            reader.read(0, 1)
            reader.read(512, 1)
    assert reader.fetched_bytes <= 3000


def test_the_range_file_follows_read_seek_and_tell(lib):
    reader, client, data, _ = source(lib)
    handle = lib.RangeFile(reader, len(data))
    assert handle.read(8) == data[:8] and handle.tell() == 8
    handle.seek(-8, 2)
    assert handle.read(8) == data[-8:] and handle.read(8) == b""
    handle.seek(8)
    handle.seek(4, 1)
    assert handle.tell() == 12 and handle.read(3) == data[12:15]
    handle.seek(-50)
    assert handle.tell() == 0
    with pytest.raises(ValueError):
        handle.read()
    with pytest.raises(ValueError):
        handle.read(-1)
    with pytest.raises(ValueError):
        handle.seek(0, 9)
