# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The three Python copies of the "path in the asset" rule answer every shared row alike (#2497).

The backend's ``relative_path_in`` (common/assetLocations.py) is the rule. The VAMS CLI
(``path_in_asset`` in tools/VamsCLI/vamscli/utils/asset_paths.py) and the Isaac Sim connector
(``stored_key_path_in_asset`` in its asset_paths.py) copy it to show an execution's stored input key as
its path in the asset, since neither can import the backend. Each row of
web/src/common/assetPathCases.testdata.json, the table the backend and web suites already read, is
asked of all three. The connector copies get the key as the API stores it, with a leading "/", and as an
S3 key, without one; the backend gets the S3 key. A copy that answers a row differently fails here, named.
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


@pytest.mark.unit
class TestThreeCopiesAgree:
    def test_the_table_exercises_each_rule(self):
        """The rows reach every branch the copies have, so trimming the table cannot leave one unchecked."""
        rows = [tuple(row.values) for row in ROWS]
        folder = [(loc, key, path) for loc, key, path in rows if loc.endswith("/")]
        single = [(loc, key, path) for loc, key, path in rows if loc and not loc.endswith("/")]

        def name(loc):
            return loc.rsplit("/", 1)[-1]

        assert any(not loc for loc, _, _ in rows), "no location"
        assert any(path == "/" for _, _, path in folder), "a folder's marker"
        assert any(path is None and key == loc[:-1] for loc, key, path in folder), "a folder's name without its /"
        assert any(path is None and key.startswith(loc[:-1]) and not key.startswith(loc)
                   for loc, key, path in folder), "a sibling folder sharing the location's characters"
        assert any(path == f"/{name(loc)}" for loc, _, path in single), "a single file's own object"
        assert any(path == f"/{name(loc)}/{name(loc)}" for loc, _, path in single), "the chain"
        assert any(key.startswith(loc + ".previewFile.") and path for loc, key, path in single), "a preview"
        assert any(path is None and key.startswith(loc) for loc, key, path in single), "a sibling of the file"
        assert any(".previewFile." in name(loc) for loc, _, _ in single), "a file named like a preview"
        assert any("//" in key and path for _, key, path in rows), "an empty segment"

    @pytest.mark.parametrize("location,key,path", ROWS)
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
