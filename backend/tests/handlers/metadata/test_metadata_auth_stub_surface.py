# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The metadata conftest's ``handlers.auth`` stub carries every name the backend imports from it (#2169).

The conftest installs the stub into ``sys.modules`` once, when this directory is collected. A backend
module imported while it is in place, such as ``customLogging.auditLogging`` with
``AUTH_METHOD_API_KEY``, takes its ``handlers.auth`` names from the stub, so a test subset that
collects these tests before another directory's first ``auditLogging`` import
(``pytest tests/handlers/metadata tests/common/test_logMasking.py``) failed at collection.

Other conftests and the root harness may replace ``sys.modules['handlers.auth']`` before a test here
runs, so the stub's attributes are read from the conftest source. The imported names are read from
the backend source, as ``addon/physna/test_physna_auth_stub_surface.py`` does for the Physna stub.
"""

import ast
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_BACKEND = _HERE.parents[2] / "backend"
_AUTH_PACKAGE = _BACKEND / "handlers" / "auth"
_CONFTEST = _HERE / "conftest.py"


def _names_imported_from_handlers_auth():
    names = set()
    for path in _BACKEND.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "handlers.auth":
                names.update(alias.name for alias in node.names)
    # A submodule of the package (`from handlers.auth import apiKeyService`) is not a stubbed attribute.
    return sorted(name for name in names if not (_AUTH_PACKAGE / f"{name}.py").exists())


def _stub_attributes():
    """Every ``auth_mod.<name> = <value>`` the conftest assigns, with its literal value when it has one."""
    assigned = {}
    for node in ast.walk(ast.parse(_CONFTEST.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                    and target.value.id == "auth_mod"):
                value = node.value.value if isinstance(node.value, ast.Constant) else None
                assigned[target.attr] = value
    return assigned


NAMES = _names_imported_from_handlers_auth()
STUB = _stub_attributes()


@pytest.mark.unit
def test_the_backend_imports_names_from_handlers_auth():
    assert "request_to_claims" in NAMES
    assert "AUTH_METHOD_API_KEY" in NAMES


@pytest.mark.unit
@pytest.mark.parametrize("name", NAMES)
def test_the_stub_carries_every_imported_name(name):
    assert name in STUB, f"the metadata handlers.auth stub lacks {name}"


@pytest.mark.unit
def test_the_auth_method_values_match_the_real_module():
    real = (_AUTH_PACKAGE / "__init__.py").read_text(encoding="utf-8")
    assert f'AUTH_METHOD_JWT = "{STUB["AUTH_METHOD_JWT"]}"' in real
    assert f'AUTH_METHOD_API_KEY = "{STUB["AUTH_METHOD_API_KEY"]}"' in real
