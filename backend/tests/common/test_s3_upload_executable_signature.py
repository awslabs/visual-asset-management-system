# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Executable signature check at upload completion.

VAMS stores every upload as application/octet-stream, so the blocked MIME list cannot refuse an
upload. common.s3.validateS3AssetExtensionsAndContentType(..., sniff_header=True) reads the first bytes
of each object and refuses PE, ELF, Mach-O, Java class and shebang headers.

tests/conftest.py replaces ``common.s3`` with a stand-in, so the functions are loaded from source into a
private namespace, as in tests/common/test_s3_blocklist_trailing_dot.py.
"""

import os
from unittest.mock import MagicMock

import pytest

_MODULE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "backend", "common", "s3.py"
)

PE_HEADER = b"MZ" + b"\x90" * 58 + (128).to_bytes(4, "little") + b"\x00" * 64


def _load(client, objects):
    with open(_MODULE_PATH, encoding="utf-8") as f:
        source = f.read()
    start = source.index("# Leading bytes of native executables")
    end = source.index("\n\n# Response overrides signed", start)
    namespace = {
        "logger": MagicMock(),
        "s3_asset_client": client,
        "list_all_objects": lambda bucket, prefix: objects,
        "validateUnallowedFileExtensionAndContentType": lambda key, content_type: True,
    }
    exec(compile(source[start:end], _MODULE_PATH, "exec"), namespace)
    return namespace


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
        b"\xca\xfe\xba\xbe" + b"\x00" * 60,
        b"#!/bin/sh\necho hi\n",
        PE_HEADER,
    ],
)
def test_executable_header_is_refused(header):
    client = _client(header)
    ns = _load(client, [{"Key": "temp/a.dat"}])
    assert ns["validateS3AssetExtensionsAndContentType"]("b", "temp/a.dat", sniff_header=True) is False
    client.get_object.assert_called_once_with(Bucket="b", Key="temp/a.dat", Range="bytes=0-63")


@pytest.mark.parametrize(
    "body",
    [
        b"MZ is the start of this text file, not a PE header" + b"." * 40,
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 60,
        b"plain text\n",
        b"MZ" + b"\x00" * 58 + (4).to_bytes(4, "little"),
        b"MZ short",
    ],
)
def test_allowed_content_passes(body):
    ns = _load(_client(body), [{"Key": "temp/a.dat"}])
    assert ns["validateS3AssetExtensionsAndContentType"]("b", "temp/a.dat", sniff_header=True) is True


def test_zero_byte_object_is_not_read():
    client = _client(b"", length=0)
    ns = _load(client, [{"Key": "temp/a.dat"}])
    assert ns["validateS3AssetExtensionsAndContentType"]("b", "temp/a.dat", sniff_header=True) is True
    client.get_object.assert_not_called()


def test_default_does_not_read_the_object():
    client = _client(b"\x7fELF" + b"\x00" * 60)
    ns = _load(client, [{"Key": "temp/a.dat"}])
    assert ns["validateS3AssetExtensionsAndContentType"]("b", "temp/a.dat") is True
    client.get_object.assert_not_called()
