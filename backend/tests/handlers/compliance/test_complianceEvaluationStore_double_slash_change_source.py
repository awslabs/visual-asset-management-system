# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A pipeline rule's `matching` selection reads each file's change source from that file's own key (#2238).

The asset's files are listed by `relative_path_in` paths, so `{location}//x.glb` is the file `//x.glb`
and `{location}/x.glb` the other file `/x.glb`. The selection leaves out a file a workflow execution
wrote, read from `vams-changesource` with a HEAD on the key the path names. The key was built with
`object_key_for`, which drops every leading '/', so `//x.glb` took `/x.glb`'s change source. The
buckets here are moto buckets holding the keys real writers store: an upload's `{location}x.glb`
beside a direct write's `{location}/x.glb`, and empty segments further down.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.compliance._harness import DB, RULES_SCHEMA_BODY
from handlers.compliance import complianceEvaluationStore as store
from models.compliance import PipelineRule

ASSET_ID = "x2238"
BUCKET = "vams-test-assets"
FOLDER = "p1/"
FILE_LOCATION = "p1/model.glb"
WORKFLOW = "workflowExecution"

# One input file of the model extensions, the shape of the built-in 3D conversion pipeline.
PIPELINE = {"pipelineId": "pipe-1", "enabled": True, "archived": False, "systemConfig": {
    "inputFileArity": "one", "assetScope": {"wholeAsset": False},
    "inputFileFilters": {"allow": ["*.glb"], "exclude": []}}}
WORKFLOW_ROW = {"workflowId": "wf-1"}
RULE = PipelineRule(**dict(RULES_SCHEMA_BODY["rules"]["residual-bound"],
                           inputFiles={"mode": "matching", "filter": ["*.glb"]}))


def _bucket(objects):
    """A moto client with a versioned bucket holding `objects` ({key: change source or None})."""
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=BUCKET)
    client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    for key, source in objects.items():
        metadata = {"vams-changesource": source} if source else {}
        client.put_object(Bucket=BUCKET, Key=key, Body=key.encode(), Metadata=metadata)
    return client


def _select(location):
    """The rule's inputs the way `run_evaluation` wires them: the real listing and the real HEAD."""
    inputs, error = store.resolve_pipeline_rule_inputs(
        RULE, DB, ASSET_ID, WORKFLOW_ROW, PIPELINE, None,
        lambda: store.list_file_keys_under(BUCKET, location),
        lambda relative: store.asset_file_change_source((BUCKET, location), relative))
    return [entry["relativeFileKey"] for entry in inputs] if inputs is not None else None, error


@pytest.mark.unit
class TestChangeSourceKey:
    @pytest.mark.parametrize("relative,key", [
        ("/x.glb", "p1/x.glb"),
        ("//x.glb", "p1//x.glb"),
        ("///x.glb", "p1///x.glb"),
        ("/a//x.glb", "p1/a//x.glb"),
        ("/a//b/x.glb", "p1/a//b/x.glb"),
        ("/sub/y.glb", "p1/sub/y.glb"),
    ])
    def test_a_folder_location_reads_the_key_the_listed_path_names(self, monkeypatch, relative, key):
        heads = []
        monkeypatch.setattr(store, "object_change_source", lambda bucket, k: heads.append(k) or "upload")
        assert store.asset_file_change_source((BUCKET, FOLDER), relative) == "upload"
        assert heads == [key]

    @pytest.mark.parametrize("relative,key", [
        ("/model.glb", FILE_LOCATION),
        ("//x.glb", "p1/model.glb//x.glb"),
        ("/sub/x.glb", "p1/model.glb/sub/x.glb"),
        # A companion path that spells the location's own key is a companion entry, as listed
        ("/p1/model.glb/x.glb", "p1/model.glb/p1/model.glb/x.glb"),
    ])
    def test_a_single_file_location_reads_the_key_the_listed_path_names(self, monkeypatch, relative, key):
        heads = []
        monkeypatch.setattr(store, "object_change_source", lambda bucket, k: heads.append(k) or "upload")
        store.asset_file_change_source((BUCKET, FILE_LOCATION), relative)
        assert heads == [key]

    @pytest.mark.parametrize("location,keys", [
        (FOLDER, ["p1/x.glb", "p1//x.glb", "p1///x.glb", "p1/a//x.glb", "p1/a/x.glb", "p1/a//b/x.glb",
                  "p1/a/b/x.glb"]),
        (FILE_LOCATION, [FILE_LOCATION, "p1/model.glb//x.glb", "p1/model.glb/x.glb",
                         "p1/model.glb/p1/model.glb/x.glb"]),
    ], ids=["folder", "single-file"])
    def test_every_listed_file_reads_its_own_change_source(self, monkeypatch, location, keys):
        """Each object carries its own key as its change source, so a read of another key shows."""
        with mock_aws():
            client = _bucket({key: key for key in keys})
            monkeypatch.setattr(store, "s3_client", client)
            listed = store.list_file_keys_under(BUCKET, location)
            assert len(listed) == len(keys)
            read = {store.asset_file_change_source((BUCKET, location), relative) for relative in listed}
        assert read == set(keys)


@pytest.mark.unit
class TestMatchingSelectionBesideTheOtherFile:
    @pytest.fixture
    def bucket(self, monkeypatch):
        with mock_aws():
            def seed(objects):
                client = _bucket(objects)
                monkeypatch.setattr(store, "s3_client", client)
                return client
            yield seed

    def test_a_users_double_slash_file_beside_a_workflow_written_file_is_the_input(self, bucket):
        bucket({"p1/x.glb": WORKFLOW, "p1//x.glb": None})
        assert _select(FOLDER) == (["//x.glb"], None)

    def test_a_workflow_written_double_slash_file_beside_a_users_file_is_left_out(self, bucket):
        bucket({"p1/x.glb": "upload", "p1//x.glb": WORKFLOW})
        assert _select(FOLDER) == (["/x.glb"], None)

    def test_a_workflow_written_double_slash_file_alone_is_left_out(self, bucket):
        bucket({"p1//x.glb": WORKFLOW, "p1/m.glb": "upload"})
        assert _select(FOLDER) == (["/m.glb"], None)

    def test_three_slashes_beside_two_and_one(self, bucket):
        bucket({"p1/x.glb": WORKFLOW, "p1//x.glb": WORKFLOW, "p1///x.glb": None})
        assert _select(FOLDER) == (["///x.glb"], None)

    @pytest.mark.parametrize("written,kept", [
        ("p1/a//b/x.glb", "/a/b/x.glb"),
        ("p1/a/b/x.glb", "/a//b/x.glb"),
        ("p1/a//x.glb", "/a/x.glb"),
    ])
    def test_an_empty_segment_further_down_keeps_its_own_change_source(self, bucket, written, kept):
        pair = {"p1/a//b/x.glb": "p1/a/b/x.glb", "p1/a/b/x.glb": "p1/a//b/x.glb", "p1/a//x.glb": "p1/a/x.glb"}
        bucket({written: WORKFLOW, pair[written]: "upload"})
        assert _select(FOLDER) == ([kept], None)

    def test_a_single_file_assets_double_slash_companion_keeps_its_own_change_source(self, bucket):
        # A workflow wrote a new version of the asset's own file and the companion /x.glb
        bucket({FILE_LOCATION: WORKFLOW, "p1/model.glb//x.glb": "upload", "p1/model.glb/x.glb": WORKFLOW})
        assert _select(FILE_LOCATION) == (["//x.glb"], None)

    def test_both_files_written_by_a_workflow_leave_nothing_to_select(self, bucket):
        bucket({"p1/x.glb": WORKFLOW, "p1//x.glb": WORKFLOW})
        assert _select(FOLDER) == (None, store.INPUT_SELECTION_NOT_ONE_FILE)


@pytest.mark.unit
def test_one_head_per_surviving_file_on_its_own_key(monkeypatch):
    """`/x.glb` and `//x.glb` are two reads, each a HEAD on the file's own key."""
    client = MagicMock(name="s3_client")
    heads = {"p1/x.glb": WORKFLOW, "p1//x.glb": "upload"}
    client.head_object.side_effect = lambda Bucket, Key: {"Metadata": {"vams-changesource": heads[Key]}}
    monkeypatch.setattr(store, "s3_client", client)
    monkeypatch.setattr(store, "list_all_objects",
                        lambda bucket, prefix, client=None: [{"Key": "p1/x.glb"}, {"Key": "p1//x.glb"}])
    assert _select(FOLDER) == (["//x.glb"], None)
    assert sorted(c.kwargs["Key"] for c in client.head_object.call_args_list) == ["p1//x.glb", "p1/x.glb"]
