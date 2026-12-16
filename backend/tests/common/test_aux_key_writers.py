# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every backend path that creates an asset location, or makes one live again, checks the auxiliary base (#2355).

The auxiliary bucket keys an asset's preview and viewer data ``{databaseId}/{file key}/`` with no bucket in the
key, so two assets of one database in different buckets whose locations overlap share that data. The rule is
``common.auxBaseCollisions.assert_no_cross_bucket_aux_overlap``, called before anything is written. This test finds
the functions that write a new asset location (a create) or restore an archived asset (an unarchive, bucket sync's
restore) and fails when one does not call it, so a new path cannot skip it. A module that matches and is not a
checked writer needs an entry in ``REVIEWED`` with the reason it cannot create a cross-bucket overlap.
"""

import ast
import re
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"

# The check that must run: a module-level name, or an attribute of the shared helper
CHECKS = ("assert_no_cross_bucket_aux_overlap", "assert_location_unique_in_database")

# A write of a stored location, and the unarchive entry points
LOCATION_WRITE = re.compile(r"""['"]assetLocation['"]\s*:\s*\{""")
RESTORE_DEF = re.compile(r"def (unarchive_asset|restore_archived_asset)\(")

# (module, function) -> the paths that create or revive a location, each of which must call a check. The create
# function is the one that calls the check, not `_new_asset_record`, which only builds the row.
WRITERS = {
    ("handlers/assets/createAsset.py", "create_asset"):
        "both branches: a bucketExistingKey and the folder a registration derives (bucket sync's auto-create goes "
        "through it)",
    ("handlers/assets/assetService.py", "unarchive_asset"): "the unarchive route",
}
# Functions that call `restore_archived_asset` (bucket sync's DynamoDB-only restore) must also call a check
RESTORE_CALL = "restore_archived_asset("

# module -> why it matches the patterns and needs no check of its own
REVIEWED = {
    "handlers/indexing/sqsBucketSync.py":
        "its auto-create is create_asset (checked above) and its restore calls the check before "
        "restore_archived_asset; the `assetLocation` literal at the reindex walk only builds a read row",
}


def _modules():
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path.relative_to(BACKEND_ROOT).as_posix(), path.read_text(encoding="utf-8")


def _function_source(source, name):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(source, node)
    return None


def _calls_a_check(function_source):
    return any(check in function_source for check in CHECKS)


@pytest.mark.unit
class TestAuxBaseCheckSites:
    @pytest.mark.parametrize("module, function", sorted(WRITERS))
    def test_a_location_writer_calls_the_check(self, module, function):
        source = (BACKEND_ROOT / module).read_text(encoding="utf-8")
        body = _function_source(source, function)
        assert body, f"{module} has no function {function}; update WRITERS"
        assert _calls_a_check(body), (
            f"{module}:{function} creates or revives an asset location without calling "
            "assert_no_cross_bucket_aux_overlap (common/auxBaseCollisions.py): two buckets of one database could "
            "share auxiliary data")

    def test_every_caller_of_the_bucket_sync_restore_calls_the_check(self):
        callers = []
        for module, source in _modules():
            if RESTORE_CALL not in source:
                continue
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                body = ast.get_source_segment(source, node)
                if RESTORE_CALL in body and not body.lstrip().startswith("def restore_archived_asset"):
                    callers.append((module, node.name, _calls_a_check(body)))
        assert callers, "no caller of restore_archived_asset found; the guard would be vacuous"
        unchecked = [(m, f) for m, f, ok in callers if not ok]
        assert not unchecked, f"these revive an archived asset without the auxiliary base check: {unchecked}"

    def test_a_new_module_that_writes_a_location_is_checked_or_reviewed(self):
        known = {module for module, _ in WRITERS} | set(REVIEWED)
        found = {module for module, source in _modules()
                 if LOCATION_WRITE.search(source) or RESTORE_DEF.search(source)}
        unknown = sorted(found - known)
        assert not unknown, (
            f"{unknown} write an asset location or revive an archived asset. Call "
            "assert_no_cross_bucket_aux_overlap before the write and list the function in WRITERS, or list the "
            "module in REVIEWED with the reason it cannot create a cross-bucket overlap.")

    def test_the_corpus_is_the_backend_tree(self):
        found = {module for module, source in _modules() if LOCATION_WRITE.search(source)}
        assert "handlers/assets/createAsset.py" in found, "no location writer found; the guard would be vacuous"
