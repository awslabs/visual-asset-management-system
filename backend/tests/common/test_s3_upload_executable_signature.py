# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Executable signature check at upload completion.

VAMS stores every upload as application/octet-stream, so the blocked MIME list cannot refuse an
upload. common.s3.uploadHeaderIsExecutable reads the first bytes of one object and refuses DOS/PE, ELF,
Mach-O and Java class headers. A script with a shebang line is accepted.

tests/conftest.py replaces ``common.s3`` with a stand-in, so the functions are loaded from source into a
private namespace, as in tests/common/test_s3_blocklist_trailing_dot.py.
"""

import os
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

_MODULE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "backend", "common", "s3.py"
)

PE_HEADER = b"MZ" + b"\x90" * 58 + (128).to_bytes(4, "little") + b"\x00" * 64 + b"PE\x00\x00"


def _load(client):
    with open(_MODULE_PATH, encoding="utf-8") as f:
        source = f.read()
    start = source.index("# Leading bytes of native executables")
    end = source.index("\ndef validateS3AssetExtensionsAndContentType(", start)
    namespace = {"logger": MagicMock(), "s3_asset_client": client}
    exec(compile(source[start:end], _MODULE_PATH, "exec"), namespace)
    return namespace["uploadHeaderIsExecutable"]


def _client(body, length=None, at=None):
    """A client whose ranged reads answer from ``body`` and, past it, from ``at`` ({offset: bytes})."""
    at = at or {}

    def get_object(Bucket, Key, Range):
        first, last = (int(x) for x in Range.removeprefix("bytes=").split("-"))
        data = at[first] if first in at else body[first:last + 1]
        return {"Body": MagicMock(read=lambda: data[: last - first + 1])}

    client = MagicMock()
    client.head_object.return_value = {
        "ContentType": "application/octet-stream",
        "ContentLength": len(body) if length is None else length,
    }
    client.get_object.side_effect = get_object
    return client


@pytest.mark.parametrize(
    "header",
    [
        b"\x7fELF\x02\x01\x01" + b"\x00" * 57,
        b"\xcf\xfa\xed\xfe" + b"\x00" * 60,
        b"\xfe\xed\xfa\xce" + b"\x00" * 60,
        b"\xfe\xed\xfa\xcf" + b"\x00" * 60,
        b"\xce\xfa\xed\xfe" + b"\x00" * 60,
        b"\xca\xfe\xba\xbe" + b"\x00" * 60,
        b"\xca\xfe\xba\xbf" + b"\x00" * 60,
        PE_HEADER,
    ],
)
def test_executable_header_is_refused(header):
    client = _client(header)
    assert _load(client)("b", "temp/a.dat") is True
    assert client.get_object.call_args_list[0].kwargs["Range"] == "bytes=0-63"


@pytest.mark.parametrize(
    "body",
    [
        b"MZ is the start of this text file, not a PE header" + b"." * 40,
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 60,
        b"plain text\n",
        b"#!/bin/sh\necho hi\n",
        b"#!/usr/bin/env python3\nprint(1)\n",
        b"MZ" + b"\x00" * 58 + (4).to_bytes(4, "little"),
        b"MZ short",
    ],
)
def test_allowed_content_passes(body):
    assert _load(_client(body))("b", "temp/a.dat") is False


def test_zero_byte_object_is_not_read():
    client = _client(b"", length=0)
    assert _load(client)("b", "temp/a.dat") is False
    client.get_object.assert_not_called()


def test_a_failed_ranged_read_propagates():
    client = _client(b"plain")
    client.get_object.side_effect = ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
    with pytest.raises(ClientError):
        _load(client)("b", "temp/a.dat")


def test_a_failed_head_propagates():
    client = _client(b"plain")
    client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
    with pytest.raises(ClientError):
        _load(client)("b", "temp/a.dat")
    client.get_object.assert_not_called()


def test_a_known_length_skips_the_head():
    client = _client(PE_HEADER)
    assert _load(client)("b", "temp/a.dat", len(PE_HEADER)) is True
    client.head_object.assert_not_called()


def _mz(offset):
    return b"MZ" + b"\x00" * 58 + offset.to_bytes(4, "little") + b"\x00" * 64


@pytest.mark.parametrize("signature", [b"PE\x00\x00", b"NE\x00\x00", b"LE\x00\x00", b"LX\x00\x00"])
@pytest.mark.parametrize("offset,length", [(0x20000, 0x20100), (0x10001, 0x20000), (0xFFFFFFF0, 2**32 + 1)])
def test_a_new_header_far_into_the_file_is_refused(signature, offset, length):
    client = _client(_mz(offset), length=length, at={offset: signature})
    assert _load(client)("b", "temp/a.dat") is True
    assert client.get_object.call_args_list[1].kwargs["Range"] == f"bytes={offset}-{offset + 3}"


@pytest.mark.parametrize("length", [0x20100, 2**30, 2**33])
def test_mz_text_with_a_large_offset_is_accepted_at_any_size(length):
    text = b"MZ is the start of this file" + b"\t" * 40
    client = _client(text, length=length, at={int.from_bytes(text[60:64], "little"): b"data"})
    assert _load(client)("b", "temp/a.dat") is False


def test_mz_with_another_signature_at_the_offset_is_accepted():
    client = _client(_mz(0x20000), length=0x20100, at={0x20000: b"abcd"})
    assert _load(client)("b", "temp/a.dat") is False


def test_mz_offset_beyond_the_file_is_not_read():
    client = _client(_mz(0x20000))
    assert _load(client)("b", "temp/a.dat") is False
    assert client.get_object.call_count == 1


def test_a_failed_read_at_the_offset_propagates():
    client = _client(_mz(0x20000), length=0x20100)
    first = client.get_object.side_effect

    def get_object(Bucket, Key, Range):
        if Range == "bytes=131072-131075":
            raise ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
        return first(Bucket, Key, Range)

    client.get_object.side_effect = get_object
    with pytest.raises(ClientError):
        _load(client)("b", "temp/a.dat")


def test_mz_file_with_unknown_length_reads_the_offset():
    client = _client(_mz(0x20000), at={0x20000: b"PE\x00\x00"})
    client.head_object.return_value = {"ContentType": "application/octet-stream"}
    assert _load(client)("b", "temp/a.dat") is True


# The MZ check, the NULs of PE\0\0 and the 64-byte lower bound of the pointer are pinned below.

def _stub(offset, magic=b"MZ"):
    """A 64-byte DOS stub: ``magic``, then zeros, then e_lfanew in bytes 60-63."""
    return magic + b"\x00" * 58 + offset.to_bytes(4, "little")


def _no_second_read(client):
    return client.get_object.call_count == 1


@pytest.mark.parametrize("offset", [64, 65])
def test_a_pointer_at_or_past_64_reads_the_signature_at_that_offset(offset):
    client = _client(_stub(offset) + b"\x00" * 8, at={offset: b"PE\x00\x00"})
    assert _load(client)("b", "temp/a.dat") is True
    assert client.get_object.call_args_list[1].kwargs["Range"] == f"bytes={offset}-{offset + 3}"


def test_a_pointer_of_63_is_not_read_again():
    # bytes 61-63 hold the zero high bytes of e_lfanew, so no signature can start there
    client = _client(_stub(63) + b"\x00" * 8)
    assert _load(client)("b", "temp/a.dat") is False
    assert _no_second_read(client)


@pytest.mark.parametrize("signature", [b"PE\x00\x00", b"NE\x00\x00", b"LE\x00\x00", b"LX\x00\x00"])
@pytest.mark.parametrize("offset", [4, 8, 16, 32, 56])
def test_a_signature_inside_the_dos_header_is_refused_without_another_read(signature, offset):
    """The tiny-PE layout: the new header overlaps the DOS header. The signature is among the 64 bytes read."""
    header = bytearray(_stub(offset))
    header[offset:offset + 4] = signature
    client = _client(bytes(header))
    assert _load(client)("b", "temp/a.dat") is True
    assert _no_second_read(client)


def test_a_pointer_under_64_to_other_bytes_is_accepted_without_another_read():
    client = _client(_stub(16))
    assert _load(client)("b", "temp/a.dat") is False
    assert _no_second_read(client)


def test_pe_without_its_two_nuls_is_accepted():
    for other in (b"PE\x00\x01", b"PE\x01\x00", b"PE  ", b"PEab"):
        client = _client(_stub(0x20000), length=0x20100, at={0x20000: other})
        assert _load(client)("b", "temp/a.dat") is False


def test_a_header_that_is_not_mz_is_not_followed():
    client = _client(_stub(0x20000, magic=b"ZM"), length=0x20100, at={0x20000: b"PE\x00\x00"})
    assert _load(client)("b", "temp/a.dat") is False
    assert _no_second_read(client)


def test_a_pointer_equal_to_the_length_is_not_read():
    client = _client(_stub(0x20000), length=0x20000, at={0x20000: b"PE\x00\x00"})
    assert _load(client)("b", "temp/a.dat") is False
    assert _no_second_read(client)


def test_a_pointer_one_before_the_end_is_read():
    client = _client(_stub(0x20000), length=0x20001, at={0x20000: b"PE\x00\x00"})
    assert _load(client)("b", "temp/a.dat") is True


def test_a_pinned_version_is_read_by_that_version_only():
    """A file staged for days is read as it was staged: every ranged read and the head carry the version."""
    client = MagicMock()
    client.head_object.return_value = {"ContentLength": 70}
    client.get_object.return_value = {"Body": MagicMock(read=lambda: b"\x7fELF" + b"\x00" * 60)}
    assert _load(client)("b", "temp/a.dat", None, "v1") is True
    assert client.head_object.call_args.kwargs["VersionId"] == "v1"
    assert client.get_object.call_args_list
    assert all(call.kwargs["VersionId"] == "v1" for call in client.get_object.call_args_list)


def test_no_version_pin_sends_no_version_id():
    client = _client(b"plain text\n")
    _load(client)("b", "temp/a.dat")
    assert client.get_object.call_args_list
    assert all("VersionId" not in call.kwargs for call in client.get_object.call_args_list)
