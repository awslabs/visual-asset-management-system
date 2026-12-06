# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local development API server and the mock sign-in server listen on 127.0.0.1 only.

Each file's one `app.run(...)` call is read from its source (CI installs no Flask), and its `host`
must be the literal "127.0.0.1", passed by keyword with no positional or `**` arguments that could
supply another host.
"""

import ast
import os

import pytest

_BACKEND = os.path.join(os.path.dirname(__file__), "..", "..", "..")
_SERVERS = (
    os.path.join(_BACKEND, "backend", "localDev_api_server.py"),
    os.path.join(_BACKEND, "localDev_oauth2_server.py"),
)


def _app_run_calls(path):
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "app"
    ]


@pytest.mark.parametrize("path", _SERVERS, ids=os.path.basename)
def test_local_server_listens_on_loopback_only(path):
    calls = _app_run_calls(path)
    assert len(calls) == 1, f"expected one app.run call in {path}"
    (call,) = calls
    assert not call.args, "app.run takes keyword arguments only"
    assert all(keyword.arg is not None for keyword in call.keywords), "app.run takes no **kwargs"
    host = {keyword.arg: keyword.value for keyword in call.keywords}.get("host")
    assert isinstance(host, ast.Constant) and host.value == "127.0.0.1"
