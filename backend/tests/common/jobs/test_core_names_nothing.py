# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Core job code names no add-on, no pipeline and no kind of another lane.

The Jobs framework (``common/jobs``, ``handlers/jobs``, the core kind list ``common/jobKinds.py`` and the
core CDK files) is shared by every feature. A kind is registered from a lane file, and the framework finds
it through the registry; a name of an add-on or a pipeline in the framework would turn a shared layer into
a list of features (and make a deployment without the add-on carry its code).

The names come from the tree itself: the add-on handler folders, the add-on feature switches and the
pipeline folders under ``backendPipelines``, so a new add-on or pipeline is covered without editing this
test. A name of several words (``assetDataCatalog``, ``rapidPipeline``, ``metadata-extraction``) matches however
the words are joined: run together, with spaces, hyphens or underscores, in any case ("Data Catalog"). ``test_the_scan_can_fail``
plants names in a temporary file and proves the scan reports them.
"""

import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[4]
BACKEND = REPO / "backend" / "backend"

# The core files and folders the rule covers. The lane files (addonJobKinds, customJobKinds and their
# infra twins) are the places a feature may be named, so they are not listed.
CORE_PATHS = [
    BACKEND / "common" / "jobs",
    BACKEND / "handlers" / "jobs",
    BACKEND / "common" / "jobKinds.py",
    REPO / "infra" / "lib" / "lambdaBuilder" / "jobsFunctions.ts",
    REPO / "infra" / "common" / "jobKinds.ts",
]

# Names too short or too common to scan for as a word (a pipeline folder called "common" or "ci").
STOP = {"common", "multi", "preview", "system", "addon", "utility", "tests", "conversion", "simulation",
        "genai", "python", "asset", "__pycache__"}
# ("asset" is the first word of the Asset Data Catalog feature value; the core names assets everywhere, and the
# catalog itself is still caught by "asset data catalog" and "data catalog" below.)


_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+")


def words_of(name):
    """A name as its lower-case words joined by one space: assetDataCatalog, asset-data-catalog and
    asset_data_catalog are all "asset data catalog"."""
    return " ".join(w.lower() for w in _WORD.findall(name))


def _addon_names():
    names = {words_of(p.name) for p in (BACKEND / "handlers" / "addon").iterdir()
             if p.is_dir() and not p.name.startswith("__")}
    features = (BACKEND / "common" / "addonFeatures.py").read_text()
    for value in re.findall(r'^ADDON_FEATURE_[A-Z_]+ = "([A-Z_]+)"', features, re.M):
        names.add(value.split("_")[0].lower())
    return names


def _pipeline_names():
    names = set()
    for group in (REPO / "backendPipelines").iterdir():
        if group.is_dir():
            for pipeline in group.iterdir():
                if pipeline.is_dir():
                    names.add(words_of(pipeline.name))
    return names


def _forbidden():
    names = {n for n in (_addon_names() | _pipeline_names())
             if n not in STOP and len(n.replace(" ", "")) >= 3}
    # The folder "garnetFramework" is named by its first word in code, and an add-on's data catalog by
    # its feature name, with or without "asset".
    names |= {"garnet", "data catalog", "asset data catalog"}
    return names


def _files():
    files = []
    for path in CORE_PATHS:
        if path.is_dir():
            files.extend(p for p in path.rglob("*") if p.suffix in (".py", ".ts") and "__pycache__" not in p.parts)
        elif path.exists():
            files.append(path)
    return files


def find_names(text, names):
    """The forbidden names a text mentions as a word (case-insensitive); the words of a name of several
    words may be run together or joined by whitespace, hyphens or underscores."""
    found = set()
    for name in names:
        pattern = r"[\s_-]*".join(re.escape(word) for word in name.split(" "))
        if re.search(r"(?<![A-Za-z0-9])" + pattern + r"(?![a-z0-9])", text, re.I):
            found.add(name)
    return found


@pytest.mark.unit
def test_the_lists_are_read_from_the_tree_and_the_covered_files_exist():
    names = _forbidden()
    # Control: an empty list would make the scan below pass for any content.
    assert {"physna", "miris", "edh"} <= names
    assert len(_pipeline_names()) >= 10
    files = _files()
    assert any(p.name == "service.py" for p in files)
    assert any(p.name == "jobsService.py" for p in files)
    assert any(p.name == "jobsFunctions.ts" for p in files)


@pytest.mark.unit
def test_core_job_code_names_no_addon_and_no_pipeline():
    names = _forbidden()
    hits = {}
    for path in _files():
        found = find_names(path.read_text(encoding="utf-8"), names)
        if found:
            hits[str(path.relative_to(REPO))] = sorted(found)
    assert hits == {}, f"core job code names a feature: {hits}"


@pytest.mark.unit
def test_core_job_code_names_no_kind_of_another_lane():
    for path in _files():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""["'](addon|custom)\.[A-Z][A-Za-z0-9]+""", text), path


@pytest.mark.unit
def test_the_scan_can_fail(tmp_path):
    planted = tmp_path / "service.py"
    planted.write_text("# starts the Physna sync and the rapidPipeline run\n", encoding="utf-8")
    found = find_names(planted.read_text(), _forbidden())
    assert "physna" in found and "rapid pipeline" in found
    # A name of several words in any spelling (D-L1: "the Asset Data Catalog query kind" slipped through).
    for spelling in ("the Asset Data Catalog query kind", "a Data Catalog kind", "data_catalog", "ASSET-DATA-CATALOG",
                     "the rapid pipeline run", "assetDataCatalog"):
        assert find_names(spelling, _forbidden()) & {"data catalog", "asset data catalog", "rapid pipeline"}, spelling
    clean = tmp_path / "clean.py"
    clean.write_text("# nothing of any feature here\n", encoding="utf-8")
    assert find_names(clean.read_text(), _forbidden()) == set()
