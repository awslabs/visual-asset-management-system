# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`has_unallowed_file_extension` decides every key as the extension half of the upload check does.

Both modules are loaded from their files against the real constants, so the result does not depend on which
`common` package the test path resolves first.
"""

import importlib.util
import os

import pytest

from tests.common.test_constants_extension_lanes import C, _common_constants

_BACKEND = os.path.join(os.path.dirname(__file__), "..", "..", "backend")

KEYS = [
    "/a/tool.exe", "/a/Tool.EXE", "/a/tool.exe.", "/a/tool.exe ", "/a/tool.exe/", "/a/..exe", "/a/tool.exe::$DATA",
    "/a/tool.exe:evil", "/a/x:tool.exe", "/a/model.glb", "/a/data.csv", "/a/notes:v2.txt", "/a/noextension", "",
    "/a/dir.exe/", "/a/.hidden", "/a/archive.tar.gz", "/a/x.jar", "/a/x.bak",
]


def _load(relative, name):
    with _common_constants(C):
        spec = importlib.util.spec_from_file_location(name, os.path.join(_BACKEND, "common", relative))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


HELPER = _load("unallowedFileExtensions.py", "_parity_extensions").has_unallowed_file_extension


@pytest.mark.unit
@pytest.mark.parametrize("key", KEYS)
def test_the_helper_agrees_with_the_upload_check(key):
    with _common_constants(C):
        upload_check = _load("s3.py", "_parity_s3").validateUnallowedFileExtensionAndContentType
    assert HELPER(key) is (not upload_check(key, ""))


@pytest.mark.unit
def test_the_corpus_has_blocked_and_allowed_keys():
    assert {HELPER(key) for key in KEYS} == {True, False}
