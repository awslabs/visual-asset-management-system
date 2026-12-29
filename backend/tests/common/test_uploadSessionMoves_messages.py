# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#1528: a reserved folder name is refused only as the first folder below the bucket's base prefix; inside an asset any folder name is asset data."""

import pytest

from backend.backend.common import uploadSessionChecks as checks
from backend.backend.common import uploadSessionMoves as moves


class _NoNested:
    def holder(self, _key):
        return None

    def is_shared_key(self, _key):
        return False


def _check(relative_key, base_key="assets/a1/", base_prefix=""):
    return checks.check_file(relative_key, "", None, base_key, _NoNested(), 1024, "a test file",
                             base_prefix=base_prefix)


@pytest.mark.unit
@pytest.mark.parametrize("key", [
    "/3dRecon/splatToolbox/container/src/pipeline/pipeline.py",
    "/pipeline/readme.txt",
    "/a/preview/b.txt",
    "/workspace/x.txt",
    "/temp-uploads/x.txt",
])
def test_a_reserved_folder_below_the_asset_is_accepted(key):
    reason, final_key = _check(key)
    assert reason is None and final_key.startswith("assets/a1/")


@pytest.mark.unit
@pytest.mark.parametrize("base_key,base_prefix", [
    ("temp-uploads/", ""),
    ("previews/a1/", ""),
    ("pipelines/run/", ""),
    ("vams.preparedDownloads/", ""),
    ("area/pipelines/x/", "area/"),
    ("pipeline/", ""),
    ("previews/", "exports/"),
])
def test_a_final_key_under_a_system_prefix_at_the_bucket_root_is_still_refused(base_key, base_prefix):
    if base_prefix == "exports/":
        base_key = "exports/previews/"
    reason, final_key = _check("/a.txt", base_key=base_key, base_prefix=base_prefix)
    assert reason == "reservedPath" and final_key is None


@pytest.mark.unit
def test_a_folder_named_like_a_system_prefix_below_the_asset_is_not_the_system_prefix():
    reason, _ = _check("/pipelines/a.txt", base_key="area/assets/a1/", base_prefix="area/")
    assert reason is None


@pytest.mark.unit
@pytest.mark.parametrize("final_key,base_prefix,expected", [
    ("pipelines/x/a.txt", "", "pipelines"),
    ("/workspace/a.txt", "", "workspace"),
    ("area/previews/a.txt", "area/", "previews"),
    ("area/a1/src/pipeline/run.py", "area/", None),
    ("a1/temp-uploads/x", "", None),
    ("exports/workspace/a1/f.txt", "exports/workspace/", None),
    ("a1/f.txt", "", None),
    ("", "", None),
])
def test_a_reserved_name_is_system_data_only_as_the_first_folder_below_the_base_prefix(final_key, base_prefix, expected):
    assert checks.system_folder_of(final_key, base_prefix) == expected
    assert checks.lands_in_system_prefix(final_key, base_prefix) is (expected is not None)


@pytest.mark.unit
def test_failure_messages_stay_generic():
    assert moves.failure_message("reservedPath", {"relativeKey": "/a/pipeline/b"}) == \
        "The file path is reserved for system data."
    assert moves.failure_message("invalidPath") == "The file path is not allowed."
    assert moves.failure_message("unknownCode") == moves.MOVE_FAILURE_MESSAGES["moveFailed"]
