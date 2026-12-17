#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Resolution order 1 to 4 (spec 5.4)."""

import copy
import json
import os

import pytest

from sysdata_catalog_harness import REPO_ROOT, load_local

resolve = load_local("catalogResolve")
schema = load_local("catalogSchema")
keys = load_local("dataCatalogKeys")

pytestmark = pytest.mark.unit

CORPUS_PATH = os.path.join(REPO_ROOT, "backend", "tests", "handlers", "addon", "assetDataCatalog", "fixtures",
                           "catalog_schema_corpus.json")
with open(CORPUS_PATH, "r", encoding="utf-8") as _handle:
    MINIMAL_EXAMPLE = next(case["document"] for case in json.load(_handle) if case["id"] == "minimal")

STAMP = {"vams-changesource": "workflowExecution", "vams-changeworkflowid": "system-asset-data-catalog"}


class Inferred:
    def __init__(self, document):
        self.document = document


def schema_file(document, metadata=None, version="v7"):
    return resolve.SchemaFile(json.dumps(document).encode("utf-8"), version, metadata or {})


def infer_returning(document, calls=None):
    def infer():
        if calls is not None:
            calls.append(1)
        return Inferred(copy.deepcopy(document))
    return infer


OTHER = {"schemaVersion": 1, "tables": []}


def test_valid_user_file_is_used():
    calls = []
    result = resolve.resolve_schema(schema_file(MINIMAL_EXAMPLE), {}, "upload", infer_returning(OTHER, calls))
    assert (result.status, result.schema_source, result.write_inferred) == ("use", "user", False)
    assert result.schema_version_id == "v7" and calls == []
    assert result.schema_hash == keys.schema_hash(schema.parse_catalog_schema(
        json.dumps(MINIMAL_EXAMPLE).encode("utf-8")))


@pytest.mark.parametrize("metadata", [
    {"vams-changesource": "workflowExecution"},
    {"vams-changeworkflowid": "system-asset-data-catalog"},
    {"vams-changesource": "api", "vams-changeworkflowid": "system-asset-data-catalog"},
    {"vams-changesource": "workflowExecution", "vams-changeworkflowid": "other-workflow"},
])
def test_partial_or_foreign_provenance_is_a_user_file(metadata):
    result = resolve.resolve_schema(schema_file(MINIMAL_EXAMPLE, metadata), {}, "upload", infer_returning(OTHER))
    assert result.status == "use" and result.schema_source == "user"


def test_provenance_keys_match_in_any_case():
    assert resolve.is_catalog_provenanced({"Vams-ChangeSource": "workflowExecution",
                                           "VAMS-CHANGEWORKFLOWID": "system-asset-data-catalog"})
    assert not resolve.is_catalog_provenanced(None)


def test_provenanced_file_is_reinferred_and_written_only_on_change():
    same = resolve.resolve_schema(schema_file(OTHER, STAMP), {}, "upload", infer_returning(OTHER))
    assert (same.status, same.schema_source, same.write_inferred) == ("inferred", "inferred", False)
    changed = resolve.resolve_schema(schema_file(OTHER, STAMP), {}, "upload", infer_returning(MINIMAL_EXAMPLE))
    assert (changed.status, changed.write_inferred) == ("inferred", True)
    assert changed.schema_hash == keys.schema_hash(schema.parse_catalog_schema(
        json.dumps(MINIMAL_EXAMPLE).encode("utf-8")))


def test_the_written_by_stamp_does_not_change_the_fixed_point():
    stamped = resolve.with_written_by(OTHER, "exec-1", "2026-12-12T00:00:00Z")
    result = resolve.resolve_schema(schema_file(stamped, STAMP), {}, "upload", infer_returning(OTHER))
    assert result.write_inferred is False
    assert stamped["writtenBy"]["workflowId"] == "system-asset-data-catalog" and "writtenBy" not in OTHER


def test_invalid_file_is_a_folder_conflict():
    broken = resolve.SchemaFile(b"{", "v3", {})
    for metadata in ({}, STAMP):
        result = resolve.resolve_schema(resolve.SchemaFile(broken.raw, "v3", metadata), {}, "upload",
                                        infer_returning(OTHER))
        assert (result.status, result.document, result.write_inferred) == ("folderConflict", None, False)


def test_absent_file_after_a_user_schema_keeps_the_last_registration():
    record = {"schemaSource": "user", "schemaHash": "a" * 64}
    kept = resolve.resolve_schema(None, record, "upload", infer_returning(OTHER))
    assert (kept.status, kept.document, kept.write_inferred) == ("schemaMissing", None, False)
    reprocess = resolve.resolve_schema(None, record, "reprocess", infer_returning(OTHER))
    assert (reprocess.status, reprocess.write_inferred) == ("inferred", True)


def test_absent_file_infers_and_writes():
    result = resolve.resolve_schema(None, {"schemaSource": "inferred"}, "upload", infer_returning(MINIMAL_EXAMPLE))
    assert (result.status, result.schema_source, result.write_inferred) == ("inferred", "inferred", True)
    assert resolve.resolve_schema(None, {}, "capabilityEnabled", infer_returning(OTHER)).write_inferred is True


@pytest.mark.parametrize("reason", ["upload", "reprocess", "reconcile", "capabilityEnabled", ""])
def test_user_file_is_never_overwritten(reason):
    result = resolve.resolve_schema(schema_file(MINIMAL_EXAMPLE), {"schemaSource": "user"}, reason,
                                    infer_returning(OTHER))
    assert result.status == "use" and result.write_inferred is False


def test_schema_file_bytes_round_trip():
    parsed = schema.parse_catalog_schema(resolve.schema_file_bytes(MINIMAL_EXAMPLE))
    assert parsed == schema.parse_catalog_schema(json.dumps(MINIMAL_EXAMPLE).encode("utf-8"))
    raw = resolve.schema_file_bytes({"schemaVersion": 1, "tables": [], "description": "é"})
    assert "é".encode("utf-8") in raw and raw.startswith(b"{\n  ")


class Body:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class FakeS3:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def get_object(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class Boom(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def test_read_schema_file_reads_one_byte_past_the_limit_and_lower_cases_metadata():
    s3 = FakeS3({"Body": Body(b"{}"), "VersionId": "v9", "Metadata": {"Vams-ChangeSource": "x"}})
    result = resolve.read_schema_file(s3, "bucket", "root/")
    assert result.raw == b"{}" and result.version_id == "v9" and result.metadata == {"vams-changesource": "x"}
    assert s3.calls[0]["Key"] == "root/catalog/schema.json"
    assert s3.calls[0]["Range"] == f"bytes=0-{schema.MAX_SCHEMA_BYTES}"


def test_read_schema_file_maps_absence_and_empty_objects_and_raises_the_rest():
    assert resolve.read_schema_file(FakeS3(error=Boom("NoSuchKey")), "b", "r/") is None
    assert resolve.read_schema_file(FakeS3(error=Boom("InvalidRange")), "b", "r/").raw == b""
    with pytest.raises(Boom):
        resolve.read_schema_file(FakeS3(error=Boom("AccessDenied")), "b", "r/")
