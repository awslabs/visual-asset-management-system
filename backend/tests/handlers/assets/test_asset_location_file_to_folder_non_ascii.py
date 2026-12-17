# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The upgrade step assetLocationFileToFolder moves a file whose name or asset ID is not ASCII (#2578).

In ``move`` mode the step copies every version of a single-file asset's file into its companion folder with a
REPLACE copy that stamps the relocation provenance, the source asset ID and the source file path among them. S3
user metadata must be ASCII and botocore refuses any other character before sending (ParamValidationError), so
the step sends such a value as an RFC 2047 encoded word, as the backend does (common/s3MetadataKeys.py), and the
backend and the history backfill read it back as text. A copy refused before it is sent gives the row its file
location back, or leaves a partly copied move pending, as a refusal by Amazon S3 does; it never leaves the row
pending with nothing copied. The S3 and DynamoDB calls go to moto, through botocore's own parameter checks.
"""

import importlib.util
import pathlib
import sys

import boto3
import pytest
from botocore.exceptions import ParamValidationError
from moto import mock_aws

from backend.backend.common import s3MetadataKeys as backend_keys
from tests.common.s3RealClient import encoded_word, s3_returned

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"
TOOLS_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "tools"


def _load(name, file):
    sys.path.insert(0, str(TOOLS_DIR))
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
        sys.path.remove(str(TOOLS_DIR))


STEP = _load("file_to_folder_for_non_ascii_tests", "asset_location_file_to_folder.py")
BACKFILL = _load("history_backfill_for_non_ascii_tests", "file_version_history_backfill.py")

BUCKET = "asset-bucket"
ASSET_ID = "\u8d44\u4ea7-1"            # 资产-1
NAME = "\u8bbe\u8ba1.glb"               # 设计.glb
FILE_KEY = "proj/" + NAME               # a v2.6-shaped single-file location
TARGET = FILE_KEY + "/"
MOVED = TARGET + NAME
ASSET_TABLE = "asset-table"


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        yield client


def _write_versions(client, count=2):
    return [client.put_object(Bucket=BUCKET, Key=FILE_KEY, Body=f"v{n}".encode(),
                              Metadata={"databaseid": "db1"})["VersionId"] for n in range(1, count + 1)]


@pytest.mark.unit
class TestTheMoveCopies:
    def test_a_non_ascii_file_name_and_asset_id_move_with_their_provenance_encoded(self, s3):
        sources = _write_versions(s3)

        outcome, mapping = STEP.move_object(s3, BUCKET, FILE_KEY, MOVED, "db1", ASSET_ID, "/" + NAME, False)

        assert outcome == "moved"
        assert set(mapping) == set(sources)
        stored = s3.head_object(Bucket=BUCKET, Key=MOVED)["Metadata"]
        assert stored["vams-changeassetidfrom"] == encoded_word(ASSET_ID)
        assert stored["vams-changeassetfilepathfrom"] == encoded_word("/" + NAME)
        assert all(value.isascii() for value in stored.values())
        # The backend reads the provenance back as text
        decoded = backend_keys.change_fields_from_metadata(stored)
        assert decoded["changeAssetIdFrom"] == ASSET_ID
        assert decoded["changeAssetFilePathFrom"] == "/" + NAME

    def test_the_form_amazon_s3_returns_reads_as_text_too(self):
        fields = backend_keys.change_fields_from_metadata({
            "vams-changesource": "fileRelocate", "vams-changeassetidfrom": s3_returned(ASSET_ID),
            "vams-changeassetfilepathfrom": s3_returned("/" + NAME)})

        assert fields["changeAssetIdFrom"] == ASSET_ID
        assert fields["changeAssetFilePathFrom"] == "/" + NAME

    def test_an_ascii_move_stores_its_provenance_as_before(self, s3):
        """Control."""
        s3.put_object(Bucket=BUCKET, Key="proj/model.glb", Body=b"v1")

        outcome, _ = STEP.move_object(s3, BUCKET, "proj/model.glb", "proj/model.glb/model.glb", "db1", "a1",
                                      "/model.glb", False)

        stored = s3.head_object(Bucket=BUCKET, Key="proj/model.glb/model.glb")["Metadata"]
        assert outcome == "moved"
        assert stored["vams-changeassetidfrom"] == "a1"
        assert stored["vams-changeassetfilepathfrom"] == "/model.glb"

    def test_a_move_refused_before_it_is_sent_resumes_where_it_stopped(self, s3, monkeypatch):
        sources = _write_versions(s3, count=3)
        real_copy, calls = STEP._copy_version, []

        def refuse_the_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise ParamValidationError(report="refused before sending")
            return real_copy(*args, **kwargs)

        monkeypatch.setattr(STEP, "_copy_version", refuse_the_second)
        with pytest.raises(ParamValidationError):
            STEP.move_object(s3, BUCKET, FILE_KEY, MOVED, "db1", ASSET_ID, "/" + NAME, False)
        monkeypatch.setattr(STEP, "_copy_version", real_copy)

        outcome, mapping = STEP.move_object(s3, BUCKET, FILE_KEY, MOVED, "db1", ASSET_ID, "/" + NAME, False)

        assert outcome == "moved"
        assert set(mapping) == set(sources)
        copies = [v for v in s3.list_object_versions(Bucket=BUCKET, Prefix=MOVED).get("Versions", [])
                  if v["Key"] == MOVED]
        assert len(copies) == 3  # the copy made before the refusal is reused, not written again


@pytest.fixture
def dynamodb():
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(TableName=ASSET_TABLE, BillingMode="PAY_PER_REQUEST",
                            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                                  {"AttributeName": "assetId", "AttributeType": "S"}],
                            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                                       {"AttributeName": "assetId", "KeyType": "RANGE"}])
        client.put_item(TableName=ASSET_TABLE, Item={
            "databaseId": {"S": "db1"}, "assetId": {"S": ASSET_ID}, "bucketId": {"S": "reg-1"},
            "assetLocation": {"M": {"Key": {"S": FILE_KEY}}}})
        yield client


@pytest.mark.unit
class TestARefusedMoveLeavesTheRowResumable:
    def _run(self, dynamodb, s3, monkeypatch, error):
        _write_versions(s3)

        def refuse(*args, **kwargs):
            raise error

        monkeypatch.setattr(STEP, "move_object", refuse)
        counts = {name: 0 for name in STEP.COUNTERS}
        lines = []
        context = STEP.Context({"reg-1": (BUCKET, "")}, {}, {}, {})
        candidate = STEP.Candidate("db1", ASSET_ID, "reg-1", FILE_KEY, False, {}, FILE_KEY)
        STEP._execute(dynamodb, s3, {"asset_storage_table_name": ASSET_TABLE}, context, candidate,
                      STEP.Plan("move", target=TARGET), counts, lines.append, {})
        row = dynamodb.get_item(TableName=ASSET_TABLE, ConsistentRead=True,
                                Key={"databaseId": {"S": "db1"}, "assetId": {"S": ASSET_ID}})["Item"]
        return counts, lines, row

    def test_a_copy_refused_before_it_is_sent_gives_the_row_its_file_location_back(self, dynamodb, s3, monkeypatch):
        counts, lines, row = self._run(dynamodb, s3, monkeypatch,
                                       ParamValidationError(report="Non ascii characters found in S3 metadata"))

        assert row["assetLocation"]["M"]["Key"]["S"] == FILE_KEY
        assert STEP.CONVERSION_ATTRIBUTE not in row  # not left pending: the next run plans the asset again
        assert counts["errors"] == 1
        failed = [line for line in lines if line.get("action") == "failed"]
        assert failed and "ParamValidationError" in failed[0]["detail"]
        assert "fix its cause" in failed[0]["detail"]

    def test_a_copy_refused_by_amazon_s3_still_names_the_permissions(self, dynamodb, s3, monkeypatch):
        """Control: the refusal the step handled before."""
        from botocore.exceptions import ClientError
        counts, lines, row = self._run(dynamodb, s3, monkeypatch,
                                       ClientError({"Error": {"Code": "AccessDenied"}}, "CopyObject"))

        assert row["assetLocation"]["M"]["Key"]["S"] == FILE_KEY
        assert STEP.CONVERSION_ATTRIBUTE not in row
        assert "AccessDenied" in lines[-1]["detail"] and "permissions" in lines[-1]["detail"]


@pytest.mark.unit
class TestTheHistoryBackfillReadsEncodedProvenance:
    def test_an_encoded_source_asset_and_path_fill_the_row_as_text(self):
        fields = BACKFILL.change_fields({
            "vams-changesource": "fileRelocate", "vams-changeuserid": "SYSTEM_USER",
            "vams-changeassetidfrom": s3_returned(ASSET_ID), "vams-changeassetfilepathfrom": s3_returned("/" + NAME)})

        assert fields["changeAssetIdFrom"] == ASSET_ID
        assert fields["changeAssetFilePathFrom"] == "/" + NAME
        assert fields["relocatedBy"] == "fileRelocate"

    def test_ascii_provenance_fills_the_row_as_stored(self):
        """Control."""
        fields = BACKFILL.change_fields({"vams-changesource": "fileMove", "vams-changeassetidfrom": "a1"})

        assert fields["changeAssetIdFrom"] == "a1"


CORPUS = ["", "a1", "/model.glb", ASSET_ID, "/" + NAME, "caf\u00e9", "\U0001F600", encoded_word(ASSET_ID),
          s3_returned(ASSET_ID), s3_returned("/" + "\u957f" * 60), "=?UTF-8?B?YWJj?=", "=?UTF-8?Q?a=ZZ?=",
          "=?x-unknown?Q?=C3=A9?=", "x =?UTF-8?B?5Lit?=", None]


@pytest.mark.unit
@pytest.mark.parametrize("value", CORPUS)
def test_the_steps_copies_of_the_metadata_value_rules_equal_the_backend(value):
    assert STEP.encode_metadata_value(value) == backend_keys.encode_metadata_value(value)
    assert STEP.decode_metadata_value(value) == backend_keys.decode_metadata_value(value)
