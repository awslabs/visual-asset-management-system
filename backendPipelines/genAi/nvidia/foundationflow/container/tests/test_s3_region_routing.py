#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Every AWS CLI command of the FoundationFlow container that addresses an asset bucket carries that
bucket's Region, and its routing helpers are the NVIDIA containers' (compared with Cosmos Reason's copy)."""

import ast
import importlib.util
import os
import re
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

CONTAINER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REASON_MANIFEST_IO = os.path.join(CONTAINER, "..", "..", "cosmos", "reason", "container", "manifest_io.py")
_AWS_S3_ARGV = re.compile(r'\[\s*"aws",\s*"s3(?:api)?"')
ROUTING_HELPERS = ("register_bucket_regions", "bucket_region", "s3_region_args")


def argv_lists(source):
    spans = []
    for match in _AWS_S3_ARGV.finditer(source):
        depth, i = 0, match.start()
        while i < len(source):
            depth += {"[": 1, "]": -1}.get(source[i], 0)
            if source[i] == "]" and depth == 0:
                break
            i += 1
        spans.append(source[match.start():i + 1])
    return spans


def helper_shapes(path):
    shapes = {}
    for node in ast.parse(open(path, encoding="utf-8").read()).body:
        if isinstance(node, ast.FunctionDef) and node.name in ROUTING_HELPERS:
            body = node.body[1:] if isinstance(node.body[0], ast.Expr) else node.body
            shapes[node.name] = ast.dump(ast.Module(body=body, type_ignores=[]))
    return shapes


def test_the_routing_helpers_match_the_cosmos_copy():
    ours = helper_shapes(os.path.join(CONTAINER, "manifest_io.py"))
    assert set(ours) == set(ROUTING_HELPERS)
    assert ours == helper_shapes(REASON_MANIFEST_IO)


def test_every_asset_bucket_command_carries_the_region_args_and_the_cache_commands_none():
    for module in ("__main__.py", "manifest_io.py"):
        lists = argv_lists(open(os.path.join(CONTAINER, module), encoding="utf-8").read())
        assert lists, module
        for argv in lists:
            assert "s3_region_args(" in argv, f"{module}: {argv}"
    cache = argv_lists(open(os.path.join(CONTAINER, "model_manager.py"), encoding="utf-8").read())
    assert cache and not any("s3_region_args(" in argv for argv in cache)


def test_downloads_and_uploads_address_a_remote_bucket_in_its_region(tmp_path, monkeypatch):
    sys.path.insert(0, CONTAINER)
    try:
        spec = importlib.util.spec_from_file_location("foundationflow_entry_routing",
                                                      os.path.join(CONTAINER, "__main__.py"))
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
    finally:
        sys.path.remove(CONTAINER)
    entry.manifest_io.register_bucket_regions({"remote-bkt": "eu-west-1"})
    calls = []

    def fake_run(argv, *args, **kwargs):
        calls.append(list(argv))
        stdout = '{"ContentLength": 10}' if argv[:3] == ["aws", "s3api", "head-object"] else ""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(entry.subprocess, "run", fake_run)
    entry.download_input("s3://remote-bkt/xid/pair.zip", tmp_path / "in" / "pair.zip", "v1")
    out = tmp_path / "files"
    out.mkdir()
    (out / "a.sceneflow.png").write_bytes(b"x")
    entry.upload_tree(out, "s3://local-bkt/out/files/")
    head, get, upload = calls
    assert head[:3] == ["aws", "s3api", "head-object"] and head[head.index("--region") + 1] == "eu-west-1"
    assert get[:3] == ["aws", "s3api", "get-object"] and get[-2:] == ["--region", "eu-west-1"]
    assert "--region" not in upload
