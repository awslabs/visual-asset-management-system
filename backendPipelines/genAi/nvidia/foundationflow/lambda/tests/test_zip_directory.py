#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The launch Lambda reads a bundle's central directory with bounded ranged GETs, never the whole file."""

import io
import struct
import zipfile

import pytest

import zipDirectory
from conftest import FakeS3, PAIR_MEMBERS, make_zip

pytestmark = pytest.mark.unit


def entries_of(data, key="b.zip"):
    s3 = FakeS3({key: data})
    return zipDirectory.read_entries(s3, "bucket", key, "v1"), s3


def test_a_pair_bundle_is_read_from_its_tail_in_one_request(pair_zip):
    entries, s3 = entries_of(pair_zip)
    assert sorted(e["name"] for e in entries) == sorted(PAIR_MEMBERS)
    assert all(e["method"] == zipfile.ZIP_DEFLATED and not e["encrypted"] and not e["symlink"] for e in entries)
    assert len(s3.gets) == 1 and s3.gets[0][1].startswith("bytes=") and s3.gets[0][2] == "v1"


def test_sizes_are_the_central_directorys():
    data = make_zip({"depth1.npy": b"\0" * 100000})
    (entry,), _ = entries_of(data)
    assert entry["uncompressed"] == 100000 and entry["compressed"] < 1000


def test_a_large_archive_reads_the_tail_then_the_directory_only():
    # A central directory larger than the tail the first request reads (about 64 KiB), over 2 MB of data.
    members = {f"rgb/{'frame-' * 15}{i:06d}.png": bytes([i % 251]) * 3000 for i in range(700)}
    data = make_zip(members, compression=zipfile.ZIP_STORED)
    entries, s3 = entries_of(data)
    assert len(entries) == 700
    assert len(s3.gets) == 2
    fetched = sum(int(r[len("bytes="):].split("-")[1]) - int(r[len("bytes="):].split("-")[0]) + 1
                  for _k, r, _v in s3.gets)
    assert fetched < len(data) // 10


def test_a_symbolic_link_member_is_flagged():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("rgb1.png")
        info.create_system = 3
        info.external_attr = (0o120777 << 16)
        archive.writestr(info, "/etc/passwd")
    (entry,), _ = entries_of(buffer.getvalue())
    assert entry["symlink"]


def test_an_encrypted_member_is_flagged():
    data = bytearray(make_zip({"rgb1.png": b"x"}))
    central = data.index(zipDirectory.CENTRAL_HEADER_SIGNATURE)
    flags = struct.unpack_from("<H", data, central + 8)[0]
    struct.pack_into("<H", data, central + 8, flags | 0x1)
    (entry,), _ = entries_of(bytes(data))
    assert entry["encrypted"]


@pytest.mark.parametrize("data,match", [
    (b"not a zip at all" * 10, "not a ZIP archive"),
    (b"tiny", "too small"),
])
def test_a_file_that_is_not_a_zip(data, match):
    with pytest.raises(zipDirectory.ZipDirectoryError, match=match):
        entries_of(data)


def test_a_directory_that_claims_more_than_the_file_holds_is_refused_by_arithmetic(pair_zip):
    data = bytearray(pair_zip)
    eocd = data.rindex(zipDirectory.EOCD_SIGNATURE)
    struct.pack_into("<I", data, eocd + 12, 10 * 1024 * 1024)  # central directory size
    with pytest.raises(zipDirectory.ZipDirectoryError, match="more than|beyond the end"):
        entries_of(bytes(data))


def test_too_many_members_is_refused_before_the_directory_is_read():
    data = make_zip({f"x{i}.txt": b"" for i in range(30)})
    s3 = FakeS3({"b.zip": data})
    with pytest.raises(zipDirectory.ZipDirectoryError, match="30 members, more than 16"):
        zipDirectory.read_entries(s3, "bucket", "b.zip", max_entries=16)


def test_a_zip64_archive_is_read():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", allowZip64=True) as archive:
        for name, payload in PAIR_MEMBERS.items():
            with archive.open(name, "w", force_zip64=True) as handle:
                handle.write(payload)
    entries, _ = entries_of(buffer.getvalue())
    assert {e["name"]: e["uncompressed"] for e in entries} == {n: len(p) for n, p in PAIR_MEMBERS.items()}
