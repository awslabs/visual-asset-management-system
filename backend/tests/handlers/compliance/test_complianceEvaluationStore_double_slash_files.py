# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compliance keeps `/x.glb` and `//x.glb` apart in every file rule (#2256).

The file list names `{location}x.glb` `/x.glb` and `{location}/x.glb` (an empty segment after the
location) `//x.glb`: two files. The compliance readers keyed the current files, the asset-version
file entries and the file metadata and attribute rows with a helper that removed every leading '/'
and added one back, so both files became `/x.glb`: the file-structure rule counted one file, the
version-coverage rule checked one of the two, and a file-scope metadata rule read the rows of both
files as `/x.glb`'s. Path patterns were searched in the path without every leading '/', so a
pattern written for `/x.glb` also matched `//x.glb`, and an `explicit` pipeline rule key `//x.glb`
was saved as `/x.glb`.

The current files come from a versioned moto bucket holding the keys real writers store; the
metadata, attribute and asset-version rows are the rows the metadata and version routes write. The
rules run through `_evaluate_rules_on_asset`, the path a dry run and an evaluation take. An asset
with only ordinary paths (`/x.glb` beside `/a/b/x.glb`) is the control.
"""

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.compliance._harness import DB, RULES_SCHEMA_BODY
from common.compliance import evaluationEngine as engine
from handlers.compliance import complianceEvaluationStore as store
from models.compliance import PipelineInputFiles, PipelineRule, VamsRulesV1Schema

ASSET = "x2256"
BUCKET = "vams-test-assets"
FOLDER = "p1/"
FILE_LOCATION = "p1/model.glb"
SCHEMA_REF = {"databaseId": DB, "schemaName": "File Schema"}
FILE_SCHEMA = {"fields": [{"field": "units", "required": True, "type": "STRING"}],
               "entityType": "fileMetadata", "fileKeyTypeRestriction": None}
ATTRIBUTE_SCHEMA = dict(FILE_SCHEMA, entityType="fileAttribute")


def _rules(**rules):
    """The typed rules and their groups, the way a schema body is read."""
    body = VamsRulesV1Schema(schemaFormat="vams-rules-v1", rules=rules)
    typed = body.parse_rules()
    return typed, engine.split_rules(typed)


def _structure(**check):
    return {"ruleType": "fileStructure", "enforcement": "warn", "checks": [dict(name="c", **check)]}


def _metadata(scope="files", **extra):
    return dict({"ruleType": "metadata", "enforcement": "warn", "metadataSchemaRef": SCHEMA_REF,
                 "scope": scope, "checks": [{"name": "units", "validateRequired": True}]}, **extra)


COVERAGE = {"ruleType": "versionCoverage", "enforcement": "warn", "checks": [{"name": "c"}]}


def _metadata_rows(paths, key="metadataKey", value="metadataValue"):
    """One `units` row per path, the way the metadata routes key them (`databaseId:assetId:path`)."""
    return [{key: "units", value: "mm", "databaseId:assetId:filePath": f"{DB}:{ASSET}:{path}"}
            for path in paths]


class Asset:
    """A versioned moto bucket and the asset's metadata, attribute and version rows."""

    def __init__(self, monkeypatch, location):
        self.monkeypatch = monkeypatch
        self.location = location
        self.client = boto3.client("s3", region_name="us-east-1")
        self.client.create_bucket(Bucket=BUCKET)
        self.client.put_bucket_versioning(Bucket=BUCKET,
                                          VersioningConfiguration={"Status": "Enabled"})
        self.version_ids = {}
        self.rows = {"metadata": [], "attributes": [], "versions": []}
        monkeypatch.setattr(store, "s3_client", self.client)
        monkeypatch.setattr(store, "asset_s3_location", lambda asset: (BUCKET, location))
        monkeypatch.setattr(store, "get_asset_item", lambda database_id, asset_id: {"assetId": ASSET})
        monkeypatch.setattr(store, "get_asset_metadata", lambda database_id, asset_id: {})
        monkeypatch.setattr(store, "get_asset_links", lambda database_id, asset_id: {})
        monkeypatch.setattr(store, "get_metadata_schema", lambda database_id, name, entity_type: (
            FILE_SCHEMA if entity_type == "fileMetadata" else ATTRIBUTE_SCHEMA))
        tables = {"metadata": store.asset_file_metadata_table,
                  "attributes": store.file_attribute_table,
                  "versions": store.asset_file_versions_table}

        def query_all_items(table, **kwargs):
            for name, known in tables.items():
                if table is known:
                    return list(self.rows[name])
            raise AssertionError("an unexpected table was read")
        monkeypatch.setattr(store, "query_all_items", query_all_items)

    def put(self, *keys):
        for key in keys:
            self.version_ids[key] = self.client.put_object(Bucket=BUCKET, Key=key, Body=key.encode())["VersionId"]
        return self

    def versioned(self, *pairs):
        """Asset-version rows: (fileKey as stored, the S3 key whose current version it records)."""
        self.rows["versions"] += [{"fileKey": file_key, "versionId": self.version_ids[key]}
                                  for file_key, key in pairs]
        return self

    def evaluate(self, **rules):
        typed, groups = _rules(**rules)
        results, _ = store._evaluate_rules_on_asset(DB, ASSET, typed, groups)
        return {result.ruleName: result for result in results}


@pytest.fixture
def asset(monkeypatch):
    with mock_aws():
        yield lambda location=FOLDER: Asset(monkeypatch, location)


@pytest.mark.unit
class TestTheKeyForms:
    @pytest.mark.parametrize("key,listed", [
        ("/x.glb", "/x.glb"), ("x.glb", "/x.glb"), ("//x.glb", "//x.glb"), ("///x.glb", "///x.glb"),
        ("/a//b/x.glb", "/a//b/x.glb"), ("a//b/x.glb", "/a//b/x.glb"), ("", "/"), ("/", "/"),
    ])
    def test_a_slash_is_added_only_when_the_key_has_none(self, key, listed):
        assert engine.normalize_relative_key(key) == listed

    @pytest.mark.parametrize("key,subject", [
        ("/models/x.glb", "models/x.glb"), ("//x.glb", "/x.glb"), ("///x.glb", "//x.glb"),
        ("/a//b/x.glb", "a//b/x.glb"),
    ])
    def test_a_pattern_is_searched_in_the_path_without_one_slash(self, key, subject):
        assert engine.pattern_subject(key) == subject


@pytest.mark.unit
class TestTheReadersKeepEachFile:
    @pytest.mark.parametrize("location,keys,listed", [
        (FOLDER, ["p1/x.glb", "p1//x.glb", "p1///x.glb", "p1/a//b/x.glb", "p1/a/b/x.glb"],
         ["///x.glb", "//x.glb", "/a//b/x.glb", "/a/b/x.glb", "/x.glb"]),
        (FILE_LOCATION, [FILE_LOCATION, "p1/model.glb//x.glb", "p1/model.glb/x.glb"],
         ["//x.glb", "/model.glb", "/x.glb"]),
    ], ids=["folder", "single-file"])
    def test_every_file_is_listed_with_its_own_version(self, asset, location, keys, listed):
        seeded = asset(location).put(*keys)
        files = store.get_current_files(DB, ASSET)
        assert [f.relativeKey for f in files] == listed
        assert sorted(f.versionId for f in files) == sorted(seeded.version_ids.values())
        for current in files:
            key = store.object_key_for_path(location, current.relativeKey)
            assert current.versionId == seeded.version_ids[key]

    def test_metadata_rows_stay_with_their_own_file(self):
        rows = [{"metadataKey": "units", "metadataValue": value,
                 "databaseId:assetId:filePath": f"{DB}:{ASSET}:{path}"}
                for path, value in (("/x.glb", "one"), ("//x.glb", "two"), ("///x.glb", "three"),
                                    ("/a//b/x.glb", "four"), ("legacy.glb", "five"), ("/", "asset"))]
        grouped = store._metadata_by_file_path(rows, DB, ASSET, ("metadataKey",), ("metadataValue",),
                                               ("metadataValueType",))
        assert grouped == {"/x.glb": {"units": "one"}, "//x.glb": {"units": "two"},
                           "///x.glb": {"units": "three"}, "/a//b/x.glb": {"units": "four"},
                           "/legacy.glb": {"units": "five"}}

    @pytest.mark.parametrize("order", [1, -1], ids=["x-first", "double-slash-first"])
    def test_the_read_order_does_not_decide_whose_metadata_a_file_gets(self, order):
        rows = [{"metadataKey": "units", "metadataValue": value,
                 "databaseId:assetId:filePath": f"{DB}:{ASSET}:{path}"}
                for path, value in (("/x.glb", "one"), ("//x.glb", "two"))][::order]
        grouped = store._metadata_by_file_path(rows, DB, ASSET, ("metadataKey",), ("metadataValue",),
                                               ("metadataValueType",))
        assert grouped == {"/x.glb": {"units": "one"}, "//x.glb": {"units": "two"}}

    def test_version_entries_read_as_the_listed_path(self, monkeypatch):
        # The stored forms (assetVersions.stored_version_entry_key): 'x.glb' for /x.glb, '//x.glb'
        # for //x.glb, 'a//b/x.glb' for /a//b/x.glb; '/x.glb' is a legacy row for /x.glb.
        rows = [{"fileKey": key, "versionId": version} for key, version in (
            ("x.glb", "v1"), ("/x.glb", "v2"), ("//x.glb", "v3"), ("///x.glb", "v4"),
            ("a//b/x.glb", "v5"))]
        monkeypatch.setattr(store, "query_all_items", lambda table, **kwargs: rows)
        assert store.get_versioned_file_keys(DB, ASSET) == {
            ("/x.glb", "v1"), ("/x.glb", "v2"), ("//x.glb", "v3"), ("///x.glb", "v4"),
            ("/a//b/x.glb", "v5")}


@pytest.mark.unit
class TestFileStructureRules:
    def test_max_files_fails_and_min_files_passes_on_two_files(self, asset):
        results = asset().put("p1/x.glb", "p1//x.glb").evaluate(
            **{"max-one": _structure(maxFiles=1), "min-two": _structure(minFiles=2)})
        assert results["max-one"].passed is False
        assert results["max-one"].measured["fileCount"] == 2
        assert "found 2 files, maximum is 1" in results["max-one"].message
        assert results["min-two"].passed is True

    def test_three_slashes_beside_two_and_one_are_three_files(self, asset):
        results = asset().put("p1/x.glb", "p1//x.glb", "p1///x.glb").evaluate(
            **{"count": _structure(minFiles=3, maxFiles=3)})
        assert results["count"].passed is True
        assert results["count"].measured["fileCount"] == 3

    def test_a_required_root_file_is_not_met_by_the_double_slash_file(self, asset):
        results = asset().put("p1//x.glb", "p1/m.glb").evaluate(
            **{"needs-x": _structure(requiredPaths=[r"^x\.glb$"])})
        assert results["needs-x"].passed is False
        assert results["needs-x"].measured["unmatchedRequired"] == [r"^x\.glb$"]

    def test_a_required_root_file_is_met_by_the_root_file(self, asset):
        results = asset().put("p1/x.glb", "p1//x.glb").evaluate(
            **{"needs-x": _structure(requiredPaths=[r"^x\.glb$"]),
               "needs-empty-folder": _structure(requiredPaths=[r"^/x\.glb$"])})
        assert results["needs-x"].passed is True
        assert results["needs-empty-folder"].passed is True

    def test_a_forbidden_root_file_names_only_the_root_file(self, asset):
        results = asset().put("p1/x.glb", "p1//x.glb").evaluate(
            **{"no-x": _structure(forbiddenPaths=[r"^x\.glb$"])})
        assert results["no-x"].measured["forbiddenMatches"] == ["/x.glb"]

    def test_a_pattern_anywhere_matches_both(self, asset):
        results = asset().put("p1/x.glb", "p1//x.glb").evaluate(
            **{"no-glb": _structure(forbiddenPaths=[r"\.glb$"])})
        assert results["no-glb"].measured["forbiddenMatches"] == ["//x.glb", "/x.glb"]

    def test_the_plain_asset_control(self, asset):
        results = asset().put("p1/x.glb", "p1/a/b/x.glb").evaluate(
            **{"max-one": _structure(maxFiles=1), "needs-x": _structure(requiredPaths=[r"^x\.glb$"])})
        assert results["max-one"].measured["fileCount"] == 2
        assert results["max-one"].passed is False
        assert results["needs-x"].passed is True


@pytest.mark.unit
class TestFileMetadataRules:
    @pytest.mark.parametrize("scope,table,key,value", [
        ("files", "metadata", "metadataKey", "metadataValue"),
        ("fileAttributes", "attributes", "attributeKey", "attributeValue"),
    ])
    @pytest.mark.parametrize("with_units,without_units", [
        ("//x.glb", "/x.glb"), ("/x.glb", "//x.glb"),
    ], ids=["only-double-slash-has-it", "only-x-has-it"])
    def test_each_file_is_checked_with_its_own_rows(self, asset, scope, table, key, value,
                                                    with_units, without_units):
        seeded = asset().put("p1/x.glb", "p1//x.glb")
        seeded.rows[table] = _metadata_rows([with_units], key=key, value=value)
        result = seeded.evaluate(units=_metadata(scope))["units"]
        assert result.passed is False
        assert result.measured["evaluatedCount"] == 2
        assert [entry["path"] for entry in result.measured["failing"]] == [without_units]

    def test_both_files_with_their_rows_pass(self, asset):
        seeded = asset().put("p1/x.glb", "p1//x.glb")
        seeded.rows["metadata"] = _metadata_rows(["/x.glb", "//x.glb"])
        result = seeded.evaluate(units=_metadata())["units"]
        assert result.passed is True
        assert result.measured["evaluatedCount"] == 2

    def test_a_root_include_path_checks_only_the_root_file(self, asset):
        seeded = asset().put("p1/x.glb", "p1//x.glb")
        seeded.rows["metadata"] = _metadata_rows(["/x.glb"])
        result = seeded.evaluate(units=_metadata(includePaths=[r"^x\.glb$"]))["units"]
        assert result.passed is True
        assert result.measured["evaluatedCount"] == 1

    def test_the_plain_asset_control(self, asset):
        seeded = asset().put("p1/x.glb", "p1/a/b/x.glb")
        seeded.rows["metadata"] = _metadata_rows(["/a/b/x.glb"])
        result = seeded.evaluate(units=_metadata())["units"]
        assert result.measured["evaluatedCount"] == 2
        assert [entry["path"] for entry in result.measured["failing"]] == ["/x.glb"]


@pytest.mark.unit
class TestVersionCoverageRules:
    def test_the_double_slash_file_needs_its_own_version_entry(self, asset):
        seeded = asset().put("p1/x.glb", "p1//x.glb").versioned(("x.glb", "p1/x.glb"))
        result = seeded.evaluate(coverage=COVERAGE)["coverage"]
        assert result.passed is False
        assert result.measured["fileCount"] == 2
        assert result.measured["uncovered"] == ["//x.glb"]

    def test_the_root_file_needs_its_own_version_entry(self, asset):
        seeded = asset().put("p1/x.glb", "p1//x.glb").versioned(("//x.glb", "p1//x.glb"))
        result = seeded.evaluate(coverage=COVERAGE)["coverage"]
        assert result.measured["uncovered"] == ["/x.glb"]

    def test_both_recorded_pass(self, asset):
        seeded = asset().put("p1/x.glb", "p1//x.glb").versioned(
            ("x.glb", "p1/x.glb"), ("//x.glb", "p1//x.glb"))
        assert seeded.evaluate(coverage=COVERAGE)["coverage"].passed is True

    def test_the_plain_asset_control(self, asset):
        seeded = asset().put("p1/x.glb", "p1/a/b/x.glb").versioned(("x.glb", "p1/x.glb"))
        result = seeded.evaluate(coverage=COVERAGE)["coverage"]
        assert result.measured["uncovered"] == ["/a/b/x.glb"]


@pytest.mark.unit
class TestExplicitPipelineInputs:
    PIPELINE = {"pipelineId": "pipe-1", "enabled": True, "archived": False, "systemConfig": {
        "inputFileArity": "one", "assetScope": {"wholeAsset": False},
        "inputFileFilters": {"allow": ["*.glb"], "exclude": []}}}

    def _select(self, key, listed):
        rule = PipelineRule(**dict(RULES_SCHEMA_BODY["rules"]["residual-bound"],
                                   inputFiles={"mode": "explicit", "keys": [key]}))
        inputs, error = store.resolve_pipeline_rule_inputs(
            rule, DB, ASSET, {"workflowId": "wf-1"}, self.PIPELINE, None, lambda: listed)
        return [entry["relativeFileKey"] for entry in inputs] if inputs else None, error

    def test_a_double_slash_key_names_that_file(self):
        assert self._select("//x.glb", ["//x.glb", "/x.glb"]) == (["//x.glb"], None)

    def test_a_double_slash_key_is_not_the_root_file(self):
        assert self._select("//x.glb", ["/x.glb"]) == (None, store.INPUT_SELECTION_MISSING_FILE)

    def test_the_root_key_names_the_root_file(self):
        assert PipelineInputFiles(mode="explicit", keys=["x.glb"]).keys == ["/x.glb"]
        assert self._select("/x.glb", ["//x.glb", "/x.glb"]) == (["/x.glb"], None)
