# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every copy of an asset-location helper in the v2.6 to v2.7 migration scripts equals the backend's (#2392, #2354).

The scripts import no backend code, so ``v2.6_to_v2.7_migration.py``, ``asset_location_file_to_folder.py`` and
``buckets_asset_lifecycle_report.py`` each carry their own copy of the location normalizers and key helpers. A
change to ``common.assetLocations`` that does not reach a copy makes a step decide differently from the API. This
test loads each copy and compares it with the backend function over a fixed corpus of awkward inputs (repeated and
leading slashes, preview suffixes, names that spell their own location) and a seeded random one, so a drift fails
here. Add a new copy to ``ONE_ARGUMENT`` or ``TWO_ARGUMENTS`` when a script gains one.
"""

import importlib.util
import pathlib
import random
import sys

import pytest

from backend.backend.common import assetLocations as backend
from backend.backend.common.indexing.documentIds import vector_file_key_path

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
MIGRATION_DIR = REPO_ROOT / "infra" / "deploymentDataMigration"
UPGRADE_DIR = MIGRATION_DIR / "v2.6_to_v2.7" / "upgrade"


def _load(name, file):
    sys.path.insert(0, str(MIGRATION_DIR / "tools"))
    sys.path.insert(0, str(UPGRADE_DIR))
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in the migration tree
    try:
        spec = importlib.util.spec_from_file_location(name, UPGRADE_DIR / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous
        sys.path.remove(str(UPGRADE_DIR))
        sys.path.remove(str(MIGRATION_DIR / "tools"))


MAIN = _load("migration_parity_main", "v2.6_to_v2.7_migration.py")
FILE_TO_FOLDER = _load("migration_parity_file_to_folder", "asset_location_file_to_folder.py")
LIFECYCLE = _load("migration_parity_lifecycle", "buckets_asset_lifecycle_report.py")

# (copy, backend function) pairs of one argument
ONE_ARGUMENT = {
    "main.normalize_location": (MAIN.normalize_location, backend.normalize_location),
    "main.normalize_base_prefix": (MAIN.normalize_base_prefix, backend.normalize_base_prefix),
    "main.candidate_locations": (MAIN.candidate_locations, backend.candidate_locations),
    "fileToFolder.normalize_location": (FILE_TO_FOLDER.normalize_location, backend.normalize_location),
    "fileToFolder.normalize_base_prefix": (FILE_TO_FOLDER.normalize_base_prefix, backend.normalize_base_prefix),
    "lifecycle.normalize_prefix": (LIFECYCLE.normalize_prefix, backend.normalize_base_prefix),
    "lifecycle.normalize_location": (LIFECYCLE.normalize_location, backend.normalize_location),
    "fileToFolder.vector_key_path": (FILE_TO_FOLDER.vector_key_path, vector_file_key_path),
}
# (copy, backend function) pairs of two arguments
TWO_ARGUMENTS = {
    "main._is_preview_of": (MAIN._is_preview_of, backend._is_preview_of),
    "main.locations_share_key": (MAIN.locations_share_key, backend.locations_share_key),
    "fileToFolder._is_preview_of": (FILE_TO_FOLDER._is_preview_of, backend._is_preview_of),
    "fileToFolder.contains": (FILE_TO_FOLDER.contains, backend.contains),
    "fileToFolder.relative_path_in": (FILE_TO_FOLDER.relative_path_in, backend.relative_path_in),
    "fileToFolder.object_key_for": (FILE_TO_FOLDER.object_key_for, backend.object_key_for),
    "fileToFolder.object_key_for_path": (FILE_TO_FOLDER.object_key_for_path, backend.object_key_for_path),
    "fileToFolder.locations_share_key": (FILE_TO_FOLDER.locations_share_key, backend.locations_share_key),
}

FIXED = ["", "/", "//", "///", "a", "a/", "a//", "//a", "/a/", "a/b", "a/b/", "a/b//", "//a//b//", "assets", "/assets/",
         "assets//", "a.previewFile.png", "a/x.previewFile.png", "a/x.previewFile.", "a/x.previewFile.p/q",
         "a/x.previewFile.previewFile.z", "x/x", "x/x/x", "x/x/x.previewFile.jpg", "a b/c d", "a%b#c", "None", " ",
         "a/./b", "a/../b", "/projects/model.glb", "projects/model.glb", "model.glb/model.glb"]
_PIECES = ["a", "b", "x", "/", "//", ".", ".previewFile.", "png", "x/", " ", "%", "#", "é"]


def _random_strings(seed, count):
    rng = random.Random(seed)
    return ["".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 7))) for _ in range(count)]


CORPUS = FIXED + _random_strings(2392, 6000)
PAIRS = [(a, b) for a in FIXED for b in FIXED] + list(zip(_random_strings(1, 6000), _random_strings(2, 6000)))
# Pairs that share structure, which random strings almost never do
_rng = random.Random(2354)
PAIRS += [(a, a + "".join(_rng.choice(_PIECES) for _ in range(_rng.randint(0, 3)))) for a in CORPUS[:2000]]


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(ONE_ARGUMENT))
def test_a_one_argument_copy_equals_the_backend(name):
    copy, original = ONE_ARGUMENT[name]
    # Only the location helpers take None; the vector key path is always a string, and a long one hits its byte budget
    values = CORPUS + ["/" + "é" * 600 + "#%" + "x" * 400] if name.endswith("vector_key_path") else CORPUS + [None]
    differing = [value for value in values if copy(value) != original(value)]
    assert not differing, f"{name} differs from the backend for {len(differing)} input(s), e.g. {differing[:5]!r}"


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(TWO_ARGUMENTS))
def test_a_two_argument_copy_equals_the_backend(name):
    copy, original = TWO_ARGUMENTS[name]
    differing = [pair for pair in PAIRS if copy(*pair) != original(*pair)]
    assert not differing, f"{name} differs from the backend for {len(differing)} pair(s), e.g. {differing[:5]!r}"


@pytest.mark.unit
@pytest.mark.parametrize("layout", [None, backend.ASSET_LAYOUT_ASSET_ID, backend.ASSET_LAYOUT_DATABASE_ASSET_ID])
def test_the_lifecycle_report_derives_a_location_as_the_backend_does(layout):
    """`buckets_asset_lifecycle_report.derived_location` (the folder of a row with no stored location, which its
    temp-uploads/ check reads) equals `assetLocations.derive_location` for every prefix and layout."""
    differing = []
    for prefix in FIXED + [None]:
        row = {"baseAssetsPrefix": prefix}
        if layout:
            row["assetLayout"] = layout
        registration = {"prefix": LIFECYCLE.normalize_prefix(prefix),
                        "assetFolders": "{databaseId}" not in (layout or "")}
        for database_id, asset_id in (("db1", "temp-uploads"), ("db1", "a"), ("d b", "x/y")):
            if LIFECYCLE.derived_location(registration, database_id, asset_id) != backend.derive_location(
                    row, database_id, asset_id):
                differing.append((prefix, database_id, asset_id))
    assert not differing, f"derived_location differs from the backend for {differing[:5]!r}"


@pytest.mark.unit
def test_the_repeated_slash_cases_of_the_report_hold():
    """The cases #2354 names: the backend and the script agree that `//`, `a//`, `//a`, `a/b//` are `''`, `a/`, `a/`, `a/b/`."""
    cases = {"//": "", "a//": "a/", "//a": "a/", "a/b//": "a/b/"}
    for value, expected in cases.items():
        assert backend.normalize_base_prefix(value) == expected
        assert MAIN.normalize_base_prefix(value) == expected
        assert FILE_TO_FOLDER.normalize_base_prefix(value) == expected
