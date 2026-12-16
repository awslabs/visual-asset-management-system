# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The version-mismatch flag and an asset version's file listing read each file's own entry.

In an asset stored at ``a1/``, ``a1/x.glb`` is listed at ``/x.glb`` and its version entry is ``x.glb``;
``a1//x.glb`` is listed at ``//x.glb`` and its entry is ``//x.glb``. The file list and the asset export flag a
file whose S3 version differs from the current asset version's entry, and ``listFiles?assetVersionId=N`` lists
the files a version holds. Each looks a file up by its entry's stored form (exactly one leading ``/`` dropped,
``/`` put back when the path still starts with one), so the two files keep their own versions and previews.
"""

from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.assets import assetFiles as af  # noqa: E402
from tests.handlers.assets import test_asset_version_entry_keys as entry_keys  # noqa: E402
from tests.handlers.assets.test_asset_version_entry_keys import (  # noqa: E402,F401
    ASSET, DB, PREFIX, _EXPORT_PREFIX, _listed, _versions_table, aws,
)

PREVIEW = ".previewFile.png"

# Version 1 holds both files and their previews
ROWS = [(DB, ASSET, "1", "x.glb", "v-plain"), (DB, ASSET, "1", "//x.glb", "v-empty-segment"),
        (DB, ASSET, "1", "x.glb" + PREVIEW, "v-plain-preview"),
        (DB, ASSET, "1", "//x.glb" + PREVIEW, "v-empty-segment-preview")]


def _version_request(basic):
    return MagicMock(assetVersionId="1", basic=basic, maxItems=100, pageSize=100,
                     startingToken=None, prefix=None, includeArchived=False)


def _use_rows(monkeypatch, rows):
    monkeypatch.setattr(af, "asset_version_files_table", _versions_table(rows))


def _s3(deleted=()):
    """S3 for the permanent-delete check of the entries the listing does not match (every preview entry): each
    key has a version unless it is in `deleted`."""
    s3 = MagicMock()
    s3.list_object_versions.side_effect = lambda Bucket, Prefix, MaxKeys: {
        "Versions": [] if Prefix in deleted else [{"Key": Prefix}], "DeleteMarkers": []}
    return s3


def _detailed(listed, s3=None):
    s3 = s3 or _s3()
    with patch.object(af, "validate_asset_version_exists"), patch.object(af, "s3_client", s3), \
            patch.object(af, "list_s3_objects_with_archive_status",
                         return_value={"items": listed, "NextToken": None}):
        response = af.list_asset_files_from_version(DB, ASSET, {}, "bucket", PREFIX, _version_request(False))
    return sorted((i.relativePath, i.key, i.versionId, i.previewFile, bool(i.isPermanentlyDeleted))
                  for i in response.items)


def _basic():
    with patch.object(af, "validate_asset_version_exists"):
        response = af.list_asset_files_from_version(DB, ASSET, {}, "bucket", PREFIX, _version_request(True))
    return sorted((i.relativePath, i.key, i.versionId, i.previewFile) for i in response.items)


@pytest.mark.unit
@pytest.mark.usefixtures("aws")
class TestTheFileListFlag:
    def test_each_file_matches_its_own_entry(self, monkeypatch):
        flags = entry_keys.TestTheFileListFlag()._list(
            monkeypatch, ROWS, [_listed("/x.glb", "v-empty-segment"), _listed("x.glb", "v-plain")])
        assert flags == {"//x.glb": False, "/x.glb": False}

    def test_control_a_changed_empty_segment_file_still_differs(self, monkeypatch):
        flags = entry_keys.TestTheFileListFlag()._list(
            monkeypatch, ROWS, [_listed("/x.glb", "v-later"), _listed("x.glb", "v-plain")])
        assert flags == {"//x.glb": True, "/x.glb": False}

    def test_an_empty_segment_file_the_version_lacks_differs(self, monkeypatch):
        """The version was created before '//x.glb' existed; its S3 version equals the other file's."""
        flags = entry_keys.TestTheFileListFlag()._list(
            monkeypatch, [(DB, ASSET, "1", "x.glb", "v-same")],
            [_listed("/x.glb", "v-same"), _listed("x.glb", "v-same")])
        assert flags == {"//x.glb": True, "/x.glb": False}


@pytest.mark.unit
@pytest.mark.usefixtures("aws")
class TestTheAssetExportFlag:
    def test_each_file_matches_its_own_entry(self):
        plain, empty_segment = f"{_EXPORT_PREFIX}x.glb", f"{_EXPORT_PREFIX}/x.glb"
        rows = [(entry_keys._EXPORT_DB, entry_keys._EXPORT_ASSET, "1", "x.glb", f"current-{plain}"),
                (entry_keys._EXPORT_DB, entry_keys._EXPORT_ASSET, "1", "//x.glb", f"current-{empty_segment}")]
        flags = entry_keys.TestTheAssetExport()._export(rows, [plain, empty_segment])
        assert flags == {"/x.glb": False, "//x.glb": False}

    def test_control_a_changed_empty_segment_file_still_differs(self):
        plain, empty_segment = f"{_EXPORT_PREFIX}x.glb", f"{_EXPORT_PREFIX}/x.glb"
        rows = [(entry_keys._EXPORT_DB, entry_keys._EXPORT_ASSET, "1", "x.glb", f"current-{plain}"),
                (entry_keys._EXPORT_DB, entry_keys._EXPORT_ASSET, "1", "//x.glb", f"older-{empty_segment}")]
        flags = entry_keys.TestTheAssetExport()._export(rows, [plain, empty_segment])
        assert flags == {"/x.glb": False, "//x.glb": True}


@pytest.mark.unit
@pytest.mark.usefixtures("aws")
class TestTheVersionFileListing:
    def test_the_detailed_listing_shows_each_file_with_its_own_version_and_preview(self, monkeypatch):
        # S3 lists 'a1//x.glb' before 'a1/x.glb'
        _use_rows(monkeypatch, ROWS)
        items = _detailed([_listed("/x.glb", "v-now-1"), _listed("x.glb", "v-now-2")])
        assert items == [
            ("//x.glb", PREFIX + "/x.glb", "v-empty-segment", "//x.glb" + PREVIEW, False),
            ("/x.glb", PREFIX + "x.glb", "v-plain", "/x.glb" + PREVIEW, False),
        ]

    def test_a_permanently_deleted_empty_segment_file_keeps_its_path(self, monkeypatch):
        s3 = _s3(deleted={PREFIX + "/x.glb"})
        _use_rows(monkeypatch, ROWS[:2])
        items = _detailed([_listed("x.glb", "v-plain")], s3=s3)
        assert items == [
            ("//x.glb", PREFIX + "/x.glb", "v-empty-segment", "", True),
            ("/x.glb", PREFIX + "x.glb", "v-plain", "", False),
        ]
        assert [call.kwargs["Prefix"] for call in s3.list_object_versions.call_args_list] == [PREFIX + "/x.glb"]

    def test_the_basic_listing_shows_each_file_at_its_own_path_and_preview(self, monkeypatch):
        _use_rows(monkeypatch, ROWS)
        assert _basic() == [
            ("//x.glb", PREFIX + "/x.glb", "v-empty-segment", "//x.glb" + PREVIEW),
            ("/x.glb", PREFIX + "x.glb", "v-plain", "/x.glb" + PREVIEW),
        ]

    def test_control_plain_and_nested_files_are_listed_as_before(self, monkeypatch):
        rows = [(DB, ASSET, "1", "a.glb", "v-a"), (DB, ASSET, "1", "a.glb" + PREVIEW, "v-ap"),
                (DB, ASSET, "1", "sub/b.glb", "v-b"), (DB, ASSET, "1", "sub/b.glb" + PREVIEW, "v-bp"),
                (DB, ASSET, "1", "sub//c.glb", "v-c")]
        expected = [("/a.glb", PREFIX + "a.glb", "v-a", "/a.glb" + PREVIEW),
                    ("/sub//c.glb", PREFIX + "sub//c.glb", "v-c", ""),
                    ("/sub/b.glb", PREFIX + "sub/b.glb", "v-b", "/sub/b.glb" + PREVIEW)]
        _use_rows(monkeypatch, rows)
        assert _basic() == expected
        detailed = _detailed([_listed("a.glb", "v-a2"), _listed("sub//c.glb", "v-c2"), _listed("sub/b.glb", "v-b2")])
        assert detailed == [one + (False,) for one in expected]
