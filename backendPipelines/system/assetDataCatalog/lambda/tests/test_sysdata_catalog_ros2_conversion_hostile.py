#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Hostile bags for the whole-bag reader (ros2BagIO.iter_bag): a mutation sweep over valid MCAP and ``.db3`` files,
a chunk compression bomb, lying record and schema lengths. Each ends in a clean reason code or finishes; nothing
else escapes, and the bomb allocates nothing near its claimed size."""

import random
import struct

import pytest

from sysdata_catalog_db3_fixtures import db3_bytes, mcap_of
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

MAGIC = b"\x89MCAP0\r\n"


class Guard:
    def check(self):
        pass

    def charge(self, size):
        pass


@pytest.fixture(scope="module")
def io():
    load_local("catalogExtract")
    return load_local("ros2BagIO")


def drain(io, path, kind):
    size = path.stat().st_size
    try:
        for _ in io.iter_bag(str(path), size, kind, Guard()):
            pass
    except io.BagUnreadable as unreadable:
        assert unreadable.reason
        return unreadable.reason
    return None


def record(opcode, body):
    return struct.pack("<BQ", opcode, len(body)) + body


def mcap_string(text):
    raw = text.encode()
    return struct.pack("<I", len(raw)) + raw


def footer():
    return record(0x02, struct.pack("<QQI", 0, 0, 0))


def test_the_mutation_sweep_never_raises_anything_but_a_reason(io, tmp_path):
    rng = random.Random(7)
    seeds = {"mcap": mcap_of(), "db3": db3_bytes()}
    for kind, blob in seeds.items():
        for round_number in range(80):
            data = bytearray(blob)
            mode = round_number % 4
            if mode == 0:
                data = data[: rng.randrange(0, len(data))]
            elif mode == 1:
                for _ in range(rng.randrange(1, 8)):
                    data[rng.randrange(len(data))] = rng.randrange(256)
            elif mode == 2:
                at = rng.randrange(len(data))
                data[at:at + rng.randrange(1, 64)] = rng.randbytes(rng.randrange(1, 64))
            else:
                at = rng.randrange(len(data))
                del data[at:at + rng.randrange(1, 512)]
            path = tmp_path / f"{kind}-{round_number}"
            path.write_bytes(bytes(data))
            drain(io, path, kind)


def test_a_chunk_that_decompresses_far_beyond_its_bound_is_refused(io, tmp_path):
    import catalogExtract
    import zstandard
    claimed = catalogExtract.BAG_CHUNK_BYTES_LIMIT
    bomb = zstandard.ZstdCompressor(level=3).compress(b"\x00" * (claimed + 4 * 1024 * 1024))
    body = struct.pack("<QQQI", 0, 0, claimed, 0) + mcap_string("zstd") + struct.pack("<Q", len(bomb)) + bomb
    path = tmp_path / "bomb.mcap"
    path.write_bytes(MAGIC + record(0x06, body) + footer() + MAGIC)
    assert drain(io, path, "mcap") == "unreadableFile"


def test_a_chunk_that_claims_more_than_its_bound_is_refused_without_reading_it(io, tmp_path):
    import catalogExtract
    body = (struct.pack("<QQQI", 0, 0, 2 ** 62, 0) + mcap_string("zstd") + struct.pack("<Q", 8) + b"\x00" * 8)
    path = tmp_path / "claim.mcap"
    path.write_bytes(MAGIC + record(0x06, body) + footer() + MAGIC)
    assert drain(io, path, "mcap") == "unreadableFile"
    assert catalogExtract.BAG_CHUNK_BYTES_LIMIT < 2 ** 62


@pytest.mark.parametrize("schema_length", [2 ** 32 - 1, 2 ** 20 + 1, 10])
def test_a_schema_that_lies_about_its_length_is_refused(io, tmp_path, schema_length):
    body = struct.pack("<H", 1) + mcap_string("t") + mcap_string("ros2msg") + struct.pack("<I", schema_length) + b"x"
    path = tmp_path / "schema.mcap"
    path.write_bytes(MAGIC + record(0x03, body) + footer() + MAGIC)
    assert drain(io, path, "mcap") is not None


def test_a_record_longer_than_the_file_is_truncation(io, tmp_path):
    path = tmp_path / "long.mcap"
    path.write_bytes(MAGIC + struct.pack("<BQ", 0x05, 2 ** 40) + b"\x00" * 16 + MAGIC)
    assert drain(io, path, "mcap") in ("unreadableFile", "truncatedContainer")


def test_a_message_for_an_unknown_channel_is_refused(io, tmp_path):
    body = struct.pack("<HIQQ", 9, 0, 1, 1) + b"data"
    path = tmp_path / "chan.mcap"
    path.write_bytes(MAGIC + record(0x05, body) + footer() + MAGIC)
    assert drain(io, path, "mcap") == "unreadableFile"


def test_an_unsupported_kind_is_a_reason_code(io, tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"x")
    assert drain(io, path, "bag") is not None
