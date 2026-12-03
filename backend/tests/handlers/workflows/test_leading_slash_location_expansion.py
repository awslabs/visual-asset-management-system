# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A whole-asset or folder selection of an asset stored at a location with a leading ``/`` adds one metadata
record per file (#2255).

Some folder assets keep a location key such as ``/scans/`` while their files are stored under ``scans/...``, the
keys uploads write and the file routes and the file list use (#2240). With ``metadataInputs.assetFileMetadata``
on, a workflow execution lists the files under a whole-asset (``/``) or folder (``/sub/``) selection and adds a
record for each. The listing used the stored key, ``/scans/`` or ``/scans/sub/``, which holds none of the asset's
files, so the run carried no per-file record. It now lists the location without its leading ``/``. The
pipeline input of a whole-asset selection had the same gap: its key was the stored ``/scans/`` (checked for
existence there and named in step 1's manifest), while every file and folder selection already named
``scans/...``. Each case below is checked against the same asset stored at ``scans/``: the two must agree.
"""

from unittest.mock import MagicMock, patch

import pytest

from backend.tests.handlers.workflows.test_executeWorkflow import ewv2 as ew

MOD = "backend.backend.handlers.workflows.executeWorkflow"
EXPAND = {"assetFileMetadata": True}

LEADING_SLASH = "/scans/"
CONTROL = "scans/"
STORED = pytest.mark.parametrize("stored", [LEADING_SLASH, CONTROL], ids=["leading-slash", "control"])

# The bucket: the marker the leading-'/' location was made with, a key written under the stored form (out of
# reach of the file routes, so not a file of the asset), the asset's uploads with a preview, a folder marker, a
# key with an empty segment after the location ('scans//c.glb' is the path '//c.glb', #1977) and a neighbour
# whose key only shares the location's characters.
BUCKET_KEYS = [
    "/scans/", "/scans/lit.txt",
    "scans/a.glb", "scans/a.glb.previewFile.png", "scans/sub/", "scans/sub/b.glb", "scans//c.glb",
    "scans2/z.glb",
]
# A single-file asset at 'scans/model.glb' and its companion folder; the single-file branch already listed it
# without the leading '/' (common.assetLocations.folder_listing_prefix) and must stay as it was.
SINGLE_FILE_KEYS = ["scans/model.glb", "scans/model.glb/extras/n.txt", "scans/model.glbx"]

FILE_METADATA = {
    "/a.glb": {"material": "wood"},
    "/sub/b.glb": {"material": "glass"},
    "//c.glb": {"material": "clay"},
    "/lit.txt": {"material": "paper"},
    "/extras/n.txt": {"material": "ink"},
}


def _list_objects(keys):
    """A ListObjectsV2 stub over one bucket: the keys under the requested Prefix in key order, one page."""
    def _call(**kwargs):
        prefix = kwargs["Prefix"]
        return {"Contents": [{"Key": k} for k in sorted(k for k in keys if k.startswith(prefix))],
                "IsTruncated": False}
    return _call


def _build(stored, selections, keys=BUCKET_KEYS):
    """The envelope's group for asset db1:a1 stored at `stored`, with `selections` selected, plus the
    prefixes the expansion listed."""
    inputs = [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": s, "versionId": ""} for s in selections]
    records = {("db1", "a1"): {"assetName": "a1", "description": "", "tags": [], "bucketId": "bkt-id",
                               "assetLocation": {"Key": stored}}}
    s3 = MagicMock()
    s3.list_objects_v2.side_effect = _list_objects(keys)

    def _file_metadata(_d, _a, relative, kind, _e):
        values = FILE_METADATA.get(relative, {}) if kind == "metadata" else {}
        return [{"metadataKey": k, "metadataValue": v} for k, v in values.items()]

    with patch(f"{MOD}._fetch_metadata", return_value=[]), \
            patch(f"{MOD}._fetch_file_metadata", side_effect=_file_metadata), \
            patch(f"{MOD}._fetch_database_metadata", return_value=[]), \
            patch(f"{MOD}._asset_bucket_details", return_value={"bucketName": "bkt"}), \
            patch(f"{MOD}.s3c", s3):
        envelope = ew._build_grouped_metadata(inputs, records, EXPAND, {})
    group = next(g for g in envelope["assets"] if g["assetId"] == "a1")
    prefixes = [c.kwargs["Prefix"] for c in s3.list_objects_v2.call_args_list]
    return group, prefixes


def _keys(group):
    return [record["fileKey"] for record in group["files"]]


def _expanded(group):
    return {record["fileKey"]: record["metadata"] for record in group["files"] if record.get("expanded")}


@pytest.mark.unit
class TestAWholeAssetSelection:

    @STORED
    def test_every_file_of_the_asset_gets_a_record(self, stored):
        group, prefixes = _build(stored, ["/"])
        assert prefixes == ["scans/"]
        assert _expanded(group) == {"//c.glb": {"material": "clay"}, "/a.glb": {"material": "wood"},
                                    "/sub/b.glb": {"material": "glass"}}
        assert group["fileExpansion"] == {"selections": ["/"], "expandedFileCount": 3,
                                          "omittedFileCount": 0, "omittedFileCountExact": True}

    def test_a_key_written_under_the_stored_form_is_not_a_file_of_the_asset(self):
        # '/scans/lit.txt' is not listed by the file list, nor reached by the file routes (#2240)
        group, _prefixes = _build(LEADING_SLASH, ["/"])
        assert "/lit.txt" not in _keys(group)
        assert "/scans/lit.txt" not in _keys(group)


@pytest.mark.unit
class TestAFolderSelection:

    @STORED
    def test_the_files_under_the_folder_get_a_record(self, stored):
        group, prefixes = _build(stored, ["/sub/"])
        assert prefixes == ["scans/sub/"]
        assert _keys(group) == ["/", "/sub/", "/sub/b.glb"]
        assert _expanded(group) == {"/sub/b.glb": {"material": "glass"}}

    @STORED
    def test_the_folder_with_an_empty_name_lists_its_own_keys(self, stored):
        # Exactly one leading '/' marks the path, so '//' is the folder of 'scans//...', not the whole asset
        group, prefixes = _build(stored, ["//"])
        assert prefixes == ["scans//"]
        assert _expanded(group) == {"//c.glb": {"material": "clay"}}


@pytest.mark.unit
class TestTheLeadingSlashMatchesItsControl:

    @pytest.mark.parametrize("selections", [["/"], ["/sub/"], ["//"], ["/sub/", "/"], ["/a.glb", "/sub/"]],
                             ids=["whole", "folder", "empty-named-folder", "folder-and-whole", "file-and-folder"])
    def test_the_records_are_those_of_the_asset_stored_without_it(self, selections):
        leading, leading_prefixes = _build(LEADING_SLASH, selections)
        control, control_prefixes = _build(CONTROL, selections)
        assert leading["files"] == control["files"]
        assert leading.get("fileExpansion") == control.get("fileExpansion")
        assert leading_prefixes == control_prefixes
        assert not any(prefix.startswith("/") for prefix in leading_prefixes)


def _input(selection):
    return {"databaseId": "db1", "assetId": "a1", "relativeFileKey": selection, "versionId": ""}


def _records(stored):
    return {("db1", "a1"): {"bucketId": "bkt-id", "assetLocation": {"Key": stored}}}


@pytest.mark.unit
class TestAWholeAssetInput:
    """The pipeline input of a whole-asset selection is the asset's folder without the stored leading '/', as
    every file and folder selection's key already is: step 1's manifest named 's3://<bucket>//scans/', which
    holds none of the asset's files, while later steps read 'scans/'."""

    @STORED
    @pytest.mark.parametrize("selection, expected", [
        ("/", "scans/"), ("", "scans/"), ("/sub/", "scans/sub/"), ("//", "scans//"), ("/a.glb", "scans/a.glb")])
    def test_the_input_key_is_the_key_the_file_routes_use(self, stored, selection, expected):
        assert ew._input_key(stored, selection) == expected

    @STORED
    def test_the_input_is_found_under_the_keys_of_its_files(self, stored):
        # No marker at '/scans/': the bucket holds only the files uploads wrote
        s3 = MagicMock()
        s3.list_objects_v2.side_effect = _list_objects(["scans/a.glb", "scans/sub/b.glb"])
        nested = MagicMock()
        nested.holder.return_value = None
        selected = [_input("/")]
        with patch(f"{MOD}._asset_bucket_details", return_value={"bucketName": "bkt"}), \
                patch(f"{MOD}.nested_locations_of_asset", return_value=nested), \
                patch(f"{MOD}._asset_table", return_value=MagicMock()), \
                patch(f"{MOD}._buckets_table", return_value=MagicMock()), \
                patch(f"{MOD}.s3c", s3):
            missing = ew._verify_inputs_exist(selected, _records(stored))
        assert missing == []
        assert [c.kwargs["Prefix"] for c in s3.list_objects_v2.call_args_list] == ["scans/"]

    @STORED
    def test_step_one_reads_the_folder_of_the_files(self, stored):
        with patch(f"{MOD}._asset_bucket_details", return_value={"bucketName": "bkt"}), \
                patch(f"{MOD}.folder_input_exclude_locations", return_value=[]), \
                patch(f"{MOD}._asset_table", return_value=MagicMock()):
            (whole, folder) = ew._build_input_manifest_entries([_input("/"), _input("/sub/")], _records(stored))
        assert (whole["relativePath"], whole["key"]) == ("/", "scans/")
        assert (folder["relativePath"], folder["key"]) == ("/sub/", "scans/sub/")
        assert whole["auxPreviewPrefix"] == "db1/scans/preview"


@pytest.mark.unit
class TestOtherLocationsAreUnchanged:

    @pytest.mark.parametrize("stored", ["/scans/model.glb", "scans/model.glb"], ids=["leading-slash", "control"])
    def test_a_single_file_assets_companion_folder(self, stored):
        group, prefixes = _build(stored, ["/extras/"], keys=SINGLE_FILE_KEYS)
        assert prefixes == ["scans/model.glb/extras/"]
        assert _expanded(group) == {"/extras/n.txt": {"material": "ink"}}
        assert group["fileExpansion"]["selections"] == ["/extras/"]

    @pytest.mark.parametrize("stored", ["/scans/model.glb", "scans/model.glb"], ids=["leading-slash", "control"])
    def test_a_single_file_assets_whole_asset_selection_is_not_expanded(self, stored):
        # A single-file asset's whole-asset selection is its object, not a folder to expand
        group, prefixes = _build(stored, ["/"], keys=SINGLE_FILE_KEYS)
        assert prefixes == []
        assert "fileExpansion" not in group

    def test_a_location_that_is_only_a_slash_is_not_listed(self):
        # Without its '/' it names no folder; listing an empty prefix would read the whole bucket
        group, prefixes = _build("/", ["/"])
        assert prefixes == []
        assert _keys(group) == ["/"]
        assert "fileExpansion" not in group
