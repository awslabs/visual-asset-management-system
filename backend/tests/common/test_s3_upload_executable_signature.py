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

PE_HEADER = b"MZ" + b"\x90" * 58 + (128).to_bytes(4, "little") + b"\x00" * 68


def _load(client):
    with open(_MODULE_PATH, encoding="utf-8") as f:
        source = f.read()
    start = source.index("# Leading bytes of native executables")
    end = source.index("\ndef validateS3AssetExtensionsAndContentType(", start)
    namespace = {"logger": MagicMock(), "s3_asset_client": client}
    exec(compile(source[start:end], _MODULE_PATH, "exec"), namespace)
    return namespace["uploadHeaderIsExecutable"]


def _client(body, length=None):
    client = MagicMock()
    client.head_object.return_value = {
        "ContentType": "application/octet-stream",
        "ContentLength": len(body) if length is None else length,
    }
    client.get_object.return_value = {"Body": MagicMock(read=lambda: body[:64])}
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
    client.get_object.assert_called_once_with(Bucket="b", Key="temp/a.dat", Range="bytes=0-63")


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


def test_a_failed_ranged_read_refuses_the_file():
    client = _client(b"plain")
    client.get_object.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
    assert _load(client)("b", "temp/a.dat") is True


def test_a_failed_head_refuses_the_file():
    client = _client(b"plain")
    client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
    assert _load(client)("b", "temp/a.dat") is True
    client.get_object.assert_not_called()


def test_only_the_named_key_is_read_never_a_sibling():
    client = _client(b"plain")
    _load(client)("b", "temp/a")
    assert client.head_object.call_args.kwargs["Key"] == "temp/a"
    client.list_objects_v2.assert_not_called()


def _mz(offset):
    return b"MZ" + b"\x00" * 58 + offset.to_bytes(4, "little") + b"\x00" * 64


@pytest.mark.parametrize("offset,length", [(0x20000, 0x20100), (0x10001, 0x20000), (0xFFFFFFF0, 2**32 + 1)])
def test_pe_header_far_into_the_file_is_refused(offset, length):
    assert _load(_client(_mz(offset), length=length))("b", "temp/a.dat") is True


def test_mz_offset_beyond_the_file_is_not_a_pe():
    assert _load(_client(_mz(0x20000)))("b", "temp/a.dat") is False


def test_mz_file_with_unknown_length_fails_closed():
    client = _client(_mz(0x20000))
    client.head_object.return_value = {"ContentType": "application/octet-stream"}
    assert _load(client)("b", "temp/a.dat") is True
