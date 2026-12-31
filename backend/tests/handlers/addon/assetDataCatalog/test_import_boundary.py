# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog add-on's modules and the shared envelope walker import no search family.

The add-on deploys with or without OpenSearch and vector search, so a module-level import of either family
from its handlers, or from the walker they share, would fail at cold start wherever that family is off.
"""

import ast
from pathlib import Path
from typing import List, Tuple

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[4] / "backend"
FAMILIES = ("handlers.osSemanticSearch", "opensearchpy", "handlers.osVectorSearch", "common.vectorsearch",
            "models.vectorsearch")
ADDON_DIR = BACKEND_ROOT / "handlers" / "addon" / "assetDataCatalog"
WALKER = BACKEND_ROOT / "common" / "indexing" / "envelopeWalker.py"


def _imported_names(path: Path) -> List[Tuple[str, int]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.append((node.module, node.lineno))
    prefix = "backend.backend."
    return [(n[len(prefix):] if n.startswith(prefix) else n, line) for n, line in names]


def _is_family(name: str) -> bool:
    return any(name == family or name.startswith(family + ".") for family in FAMILIES)


def _scanned() -> List[Path]:
    return sorted(ADDON_DIR.rglob("*.py")) + [WALKER]


def _offenders(paths) -> List[Tuple[str, str, int]]:
    return [(str(p), name, line) for p in paths for name, line in _imported_names(p) if _is_family(name)]


@pytest.mark.unit
class TestImportBoundary:
    def test_no_scanned_module_imports_a_search_family(self):
        assert _offenders(_scanned()) == []

    def test_the_scan_is_not_empty(self):
        assert WALKER in _scanned() and WALKER.is_file()

    def test_the_detector_reports_an_offender(self, tmp_path):
        module = tmp_path / "offender.py"
        module.write_text("from handlers.osVectorSearch import x\nimport opensearchpy\n", encoding="utf-8")
        assert [(name, line) for _p, name, line in _offenders([module])] == [
            ("handlers.osVectorSearch", 1), ("opensearchpy", 2)]
