# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""System-owned folder names (`common/systemFolders.py`): core + add-on + custom, merged fail closed.

Core holds the mechanism and an empty core list; the names come from the add-on and custom lanes. A name is
refused at any depth; the exact user paths a lane registers are allowed on upload routes only.
"""

import sys

import pytest

from common.systemFolders import (
    SYSTEM_OWNED_FOLDER_REFUSAL,
    SystemFoldersExtensionError,
    key_has_system_owned_segment,
    merge_folders,
    merge_user_paths,
    system_owned_key_refusal,
)

NAME = ".example-system"
FOLDERS = frozenset({NAME})
USER = frozenset({"/" + NAME + "/schema.json"})
sf = sys.modules["common.systemFolders"]


def refusal(key, base="a1/", allow=False):
    return system_owned_key_refusal(key, base, allow_user_paths=allow, folders=FOLDERS, user_paths=USER)


def test_core_names_no_folder():
    assert sf.CORE_SYSTEM_OWNED_FOLDERS == ()
    assert sf.CORE_SYSTEM_OWNED_USER_PATHS == ()


def test_the_merged_lists_are_the_lanes_in_order():
    addon = sys.modules["common.addonConstants"]
    from custom.customConstants import CUSTOM_SYSTEM_OWNED_FOLDERS, CUSTOM_SYSTEM_OWNED_USER_PATHS
    ADDON_SYSTEM_OWNED_FOLDERS = addon.ADDON_SYSTEM_OWNED_FOLDERS
    ADDON_SYSTEM_OWNED_USER_PATHS = addon.ADDON_SYSTEM_OWNED_USER_PATHS
    assert sf.SYSTEM_OWNED_FOLDERS == frozenset(
        list(sf.CORE_SYSTEM_OWNED_FOLDERS) + ADDON_SYSTEM_OWNED_FOLDERS + CUSTOM_SYSTEM_OWNED_FOLDERS)
    assert sf.SYSTEM_OWNED_USER_PATHS == frozenset(
        list(sf.CORE_SYSTEM_OWNED_USER_PATHS) + ADDON_SYSTEM_OWNED_USER_PATHS + CUSTOM_SYSTEM_OWNED_USER_PATHS)
    assert CUSTOM_SYSTEM_OWNED_FOLDERS == [] and CUSTOM_SYSTEM_OWNED_USER_PATHS == []


@pytest.mark.parametrize("key", [
    NAME + "/x",
    "/" + NAME + "/tables/t/part-0.parquet",
    "a1/" + NAME + "/tables/t/p.parquet",
    "a1/d1/d2/d3/" + NAME + "/x",
    "a1/x/" + NAME,
    "a1/" + NAME + "/",
])
def test_a_name_is_refused_at_any_depth(key):
    assert key_has_system_owned_segment(key, FOLDERS) is True
    assert refusal(key) == SYSTEM_OWNED_FOLDER_REFUSAL


@pytest.mark.parametrize("key", [
    "a1/example-system/x",
    "a1/" + NAME + ".bak/x",
    "a1/x" + NAME + "/y",
    "a1/" + NAME.upper() + "/x",
    "",
    None,
])
def test_other_names_are_ordinary(key):
    assert key_has_system_owned_segment(key, FOLDERS) is False
    assert refusal(key) is None


@pytest.mark.parametrize("key, base", [
    ("/" + NAME + "/schema.json", "a1/"),
    ("a1/" + NAME + "/schema.json", "a1/"),
    ("a1/" + NAME + "/schema.json", "a1"),
    ("team/a1/" + NAME + "/schema.json", "team/a1/"),
])
def test_a_registered_user_path_is_allowed_on_upload_only(key, base):
    assert refusal(key, base, allow=True) is None
    assert refusal(key, base) == SYSTEM_OWNED_FOLDER_REFUSAL


@pytest.mark.parametrize("key, base", [
    ("a1/d/" + NAME + "/schema.json", "a1/"),
    ("a1/" + NAME + "/schema.json.bak", "a1/"),
    ("a1/" + NAME + "/tables/schema.json", "a1/"),
    ("b2/" + NAME + "/schema.json", "a1/"),
])
def test_nothing_else_under_the_folder_is_allowed_on_upload(key, base):
    assert refusal(key, base, allow=True) == SYSTEM_OWNED_FOLDER_REFUSAL


def test_the_refusal_names_no_folder_and_no_component():
    assert NAME not in SYSTEM_OWNED_FOLDER_REFUSAL
    assert "catalog" not in SYSTEM_OWNED_FOLDER_REFUSAL.lower()


def test_with_every_lane_empty_nothing_is_refused():
    empty = frozenset()
    assert system_owned_key_refusal("a1/" + NAME + "/x", "a1/", folders=empty, user_paths=empty) is None


@pytest.mark.parametrize("lanes", [
    [("lane.py", ["."])],
    [("lane.py", [".."])],
    [("lane.py", ["a/b"])],
    [("lane.py", [""])],
    [("lane.py", [3])],
    [("lane.py", "abc")],
    [("lane.py", ["x"]), ("other.py", ["x"])],
])
def test_a_broken_folder_entry_fails_closed_naming_its_lane(lanes):
    with pytest.raises(SystemFoldersExtensionError) as error:
        merge_folders(lanes)
    assert str(error.value).split(":")[0] in {"lane.py", "other.py"}


@pytest.mark.parametrize("path", [
    NAME + "/schema.json",
    "/" + NAME,
    "/" + NAME + "/",
    "/" + NAME + "//x",
    "/" + NAME + "/../x",
    "/other/schema.json",
])
def test_a_broken_user_path_fails_closed(path):
    with pytest.raises(SystemFoldersExtensionError):
        merge_user_paths([("lane.py", [path])], FOLDERS)


def test_a_repeated_user_path_fails_closed():
    with pytest.raises(SystemFoldersExtensionError):
        merge_user_paths([("a.py", ["/" + NAME + "/s"]), ("b.py", ["/" + NAME + "/s"])], FOLDERS)


def test_the_indexing_exclusion_reads_the_merged_list(monkeypatch):
    fe = sys.modules["common.indexing.fileEnumeration"]
    monkeypatch.setattr(fe, "SYSTEM_OWNED_FOLDERS", FOLDERS)
    assert fe.is_excluded_s3_key("a1/" + NAME + "/tables/t/p.parquet") is True
    assert fe.is_excluded_s3_key("a1/deep/er/" + NAME + "/schema.json") is True
    assert fe.is_excluded_s3_key("a1/data/x.csv") is False
