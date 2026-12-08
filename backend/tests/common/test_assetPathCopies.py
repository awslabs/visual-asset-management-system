# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The three Python copies of the "path in the asset" rule answer every shared row alike (#2497).

The backend's ``relative_path_in`` (common/assetLocations.py) is the rule. The VAMS CLI
(``path_in_asset`` in tools/VamsCLI/vamscli/utils/asset_paths.py) and the Isaac Sim connector
(``stored_key_path_in_asset`` in its asset_paths.py) copy it to show an execution's stored input key as
its path in the asset, since neither can import the backend. Each row of
web/src/common/assetPathCases.testdata.json, the table the backend and web suites already read, is
asked of all three, and so is each row of ``FOLDER_NAME_ROWS`` below. The connector copies get the key as
the API stores it, with a leading "/", and as an S3 key, without one; the backend gets the S3 key. A copy
that answers a row differently fails here, named.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SHARED_CASES_FILE = REPO_ROOT / "web" / "src" / "common" / "assetPathCases.testdata.json"
CLI_COPY = REPO_ROOT / "tools" / "VamsCLI" / "vamscli" / "utils" / "asset_paths.py"
ISAAC_SIM_COPY = (REPO_ROOT / "tools" / "ExternalIntegrations" / "isaacsim_vams_integration" / "vams"
                  / "connector" / "isaacsim" / "asset_paths.py")

al = sys.modules['common.assetLocations']


def _load(name, path):
    """Both connector copies import nothing outside the standard library, so each loads from its file."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cli_copy = _load("parity_cli_asset_paths", CLI_COPY)
isaac_sim_copy = _load("parity_isaac_sim_asset_paths", ISAAC_SIM_COPY)


def _answers(location, key):
    """Each copy's answer for one location and one S3 key, keyed by the copy and the key form it was given."""
    return {
        "backend relative_path_in": al.relative_path_in(location, key),
        "CLI path_in_asset, stored key": cli_copy.path_in_asset("/" + key, location),
        "CLI path_in_asset, S3 key": cli_copy.path_in_asset(key, location),
        "Isaac Sim stored_key_path_in_asset, stored key": isaac_sim_copy.stored_key_path_in_asset("/" + key, location),
        "Isaac Sim stored_key_path_in_asset, S3 key": isaac_sim_copy.stored_key_path_in_asset(key, location),
    }


def _rows():
    with SHARED_CASES_FILE.open(encoding="utf-8") as handle:
        cases = json.load(handle)["cases"]
    return [pytest.param(case["location"], row["key"], row["path"], id=f"{case['name']} | {row['key']}")
            for case in cases for row in case["keys"]]


ROWS = _rows()

# A folder location's own name without its trailing "/": not held by the location in the backend and both
# connector copies. The web's storedKeyPathInAsset answers "/" for it, and every row of the shared table is
# one the web answers as the backend does (#2442), so these rows are asked of the three Python copies only.
FOLDER_NAME_ROWS = [
    pytest.param("projects/building-a/", "projects/building-a", None,
                 id="folder name without its / | projects/building-a"),
    pytest.param("fr-t1/db1/x1/", "fr-t1/db1/x1", None, id="folder name without its / | fr-t1/db1/x1"),
]


@pytest.mark.unit
class TestThreeCopiesAgree:
    def test_the_table_exercises_each_rule(self):
        """The table keeps at least one row for each rule below, so dropping every row of one of them fails here
        and names the rule. A rule not listed here is not guarded against such a trim.

        - No location: nothing is held.
        - A folder location: its marker; an entry named like the folder, at its own path (a folder has no
          chain); its name without the trailing "/", not held (a row of ``FOLDER_NAME_ROWS``); a sibling
          folder that shares its characters, not held; and the same path without the location's first segment
          (a base prefix), not held.
        - A single-file location: its own object; its own preview; a preview marker with no extension, not
          held; a sibling that shares its characters, not held; its companion folder's marker; a file in the
          companion folder whose first segment is not named after the file; a companion entry whose name
          begins with the file's name but is not it; the chain named only after the file, one link deep and
          two or more links deep; a chain key's preview, one link deep and two or more links deep; a key under
          a chain link that keeps the path after the file key; and, for a file named like a preview, its chain
          key and its own preview.
        - An empty segment in a held key.
        """
        rows = [tuple(row.values) for row in ROWS]
        folder = [(loc, key, path) for loc, key, path in rows if loc.endswith("/")]
        folder_names = [tuple(row.values) for row in FOLDER_NAME_ROWS]
        single = [(loc, key, path) for loc, key, path in rows if loc and not loc.endswith("/")]

        def name(loc):
            return loc.rstrip("/").rsplit("/", 1)[-1]

        def link(loc, depth=1):
            return loc + f"/{name(loc)}" * depth

        def chain_depth(loc, key):
            """``n`` when ``key`` is the file key followed by ``n`` segments named like the file, else 0."""
            segments = key[len(loc) + 1:].split("/") if key and key.startswith(loc + "/") else []
            return len(segments) if segments and all(segment == name(loc) for segment in segments) else 0

        def preview_base(key):
            base, marker, extension = key.rpartition(".previewFile.")
            return base if marker and extension and "/" not in extension else None

        def chain_preview_depth(loc, key):
            return chain_depth(loc, preview_base(key))

        def first_segment(loc, key):
            return key[len(loc) + 1:].split("/")[0] if key.startswith(loc + "/") else None

        def named_like_preview(loc):
            return ".previewFile." in name(loc)

        rules = {
            "no location": any(not loc for loc, _, _ in rows),
            "a folder's marker": any(key == loc and path == "/" for loc, key, path in folder),
            "an entry named like the folder": any(key == loc + name(loc) and path for loc, key, path in folder),
            "a folder's name without its /": any(
                loc.endswith("/") and key == loc[:-1] and path is None for loc, key, path in folder_names),
            "a sibling folder sharing the location's characters": any(
                path is None and key.startswith(loc[:-1]) and not key.startswith(loc) and key != loc[:-1]
                for loc, key, path in folder),
            "a key without the location's base prefix": any(
                path is None and "/" in loc[:-1] and key.startswith(loc.split("/", 1)[1])
                for loc, key, path in folder),
            "a single file's own object": any(key == loc and path for loc, key, path in single),
            "a single file's own preview": any(
                key.startswith(loc + ".previewFile.") and path for loc, key, path in single),
            "a preview marker with no extension": any(
                key in (loc + ".previewFile", loc + ".previewFile.") and path is None for loc, key, path in single),
            "a sibling sharing the file's characters": any(
                path is None and key.startswith(loc) and not key.startswith(loc + ".previewFile")
                for loc, key, path in single),
            "the companion folder's marker": any(key == loc + "/" and path == "/" for loc, key, path in single),
            "a file in the companion folder": any(
                path and first_segment(loc, key) and not first_segment(loc, key).startswith(name(loc))
                for loc, key, path in single),
            "a companion entry whose name begins with the file's name": any(
                path and first_segment(loc, key) not in (None, name(loc))
                and first_segment(loc, key).startswith(name(loc)) and not chain_preview_depth(loc, key)
                for loc, key, path in single),
            "the chain, one link deep": any(chain_depth(loc, key) == 1 and path for loc, key, path in single),
            "the chain, two or more links deep": any(
                chain_depth(loc, key) >= 2 and path for loc, key, path in single),
            "a chain key's preview, one link deep": any(
                chain_preview_depth(loc, key) == 1 and path for loc, key, path in single),
            "a chain key's preview, two or more links deep": any(
                chain_preview_depth(loc, key) >= 2 and path for loc, key, path in single),
            "a key under a chain link that keeps the path after the file key": any(
                key.startswith(link(loc) + "/") and path == key[len(loc):] for loc, key, path in single),
            "a file named like a preview: its chain key and its own preview": any(
                named_like_preview(loc) and chain_depth(loc, key) for loc, key, _ in single) and any(
                named_like_preview(loc) and key.startswith(loc + ".previewFile.") for loc, key, _ in single),
            "an empty segment in a held key": any("//" in key and path for _, key, path in rows),
        }
        assert [rule for rule, held in rules.items() if not held] == []

    @pytest.mark.parametrize("location,key,path", ROWS + FOLDER_NAME_ROWS)
    def test_every_copy_answers_the_row(self, location, key, path):
        answers = _answers(location, key)
        assert answers == {copy: path for copy in answers}

    @pytest.mark.parametrize("stored_key,location", [
        (None, "projects/building-a/"),
        ("", "projects/building-a/"),
        (None, "projects/model.glb"),
        ("projects/model.glb", None),
        ("projects/building-a/x", None),
    ])
    def test_a_missing_key_or_location_is_not_held_by_any_copy(self, stored_key, location):
        assert al.relative_path_in(location, stored_key) is None
        assert cli_copy.path_in_asset(stored_key, location) is None
        assert isaac_sim_copy.stored_key_path_in_asset(stored_key, location) is None
