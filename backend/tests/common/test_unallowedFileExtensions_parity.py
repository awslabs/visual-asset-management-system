# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`has_unallowed_file_extension` decides every key as the extension half of the upload check does."""

import importlib.util
import os

import pytest

from common.unallowedFileExtensions import has_unallowed_file_extension

_BACKEND = os.path.join(os.path.dirname(__file__), "..", "..", "backend")

KEYS = [
    "/a/tool.exe", "/a/Tool.EXE", "/a/tool.exe.", "/a/tool.exe ", "/a/tool.exe/", "/a/..exe", "/a/tool.exe::$DATA",
    "/a/tool.exe:evil", "/a/x:tool.exe", "/a/model.glb", "/a/data.csv", "/a/notes:v2.txt", "/a/noextension", "",
    "/a/dir.exe/", "/a/.hidden", "/a/archive.tar.gz", "/a/x.jar", "/a/x.bak",
]


def _upload_check():
    spec = importlib.util.spec_from_file_location("_parity_s3", os.path.join(_BACKEND, "common", "s3.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validateUnallowedFileExtensionAndContentType


@pytest.mark.unit
@pytest.mark.parametrize("key", KEYS)
def test_the_helper_agrees_with_the_upload_check(key):
    assert has_unallowed_file_extension(key) is (not _upload_check()(key, ""))


@pytest.mark.unit
def test_the_corpus_has_blocked_and_allowed_keys():
    verdicts = {has_unallowed_file_extension(key) for key in KEYS}
    assert verdicts == {True, False}
