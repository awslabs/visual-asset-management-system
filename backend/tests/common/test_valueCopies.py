# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The lower-cased value copies the indexers write beside ``MD_`` and ``AB_`` (#1302).

A case-insensitive wildcard on a flat_object ``_value`` matches nothing on OpenSearch 3.x, so keyword search
matches the lower-cased copy instead. These tests pin what the copy holds, that both document models write it, and
that a fractional-seconds date no longer breaks the metadata reader (D3 of the #2310 review).
"""

import pytest

from common.indexing.valueCopies import (
    ATTRIBUTE_VALUES_FIELD, METADATA_VALUES_FIELD, lowercase_value_copy,
)
from models.indexing import AssetDocumentModel, FileDocumentModel


@pytest.mark.unit
class TestLowercaseValueCopy:
    def test_each_leaf_value_is_lower_cased_once_in_order(self):
        assert lowercase_value_copy({"a": "Operator Notes", "b": "operator notes", "c": "Night NOTES"}) == [
            "operator notes", "night notes"]

    def test_numbers_booleans_nested_objects_and_lists_contribute_their_leaves(self):
        values = {"n": 325, "ok": True, "no": False, "nested": {"k": "PRJ-1", "l": ["A", ["B"]]}, "none": None}
        assert lowercase_value_copy(values) == ["325", "true", "false", "prj-1", "a", "b"]

    def test_empty_strings_and_empty_objects_give_nothing(self):
        assert lowercase_value_copy({}) == []
        assert lowercase_value_copy({"a": "", "b": None}) == []

    def test_the_copy_is_bounded(self):
        assert len(lowercase_value_copy({str(i): f"v{i}" for i in range(20000)})) <= 5000
        deep = current = {}
        for _ in range(30):
            current["k"] = {}
            current = current["k"]
        current["k"] = "deep"
        assert lowercase_value_copy(deep) == []


FILE = dict(str_key="a.txt", str_databaseid="db", str_assetid="a1")
ASSET = dict(str_databaseid="db", str_assetid="a1")


@pytest.mark.unit
class TestTheDocumentModelsWriteTheCopy:
    def test_a_file_document_carries_metadata_and_attribute_copies(self):
        doc = FileDocumentModel(**FILE)
        doc.add_metadata_fields({"Remark": "Operator Notes"})
        doc.add_attribute_fields({"Shift": "Night NOTES"})
        body = doc.dict(exclude_unset=True)
        assert body[METADATA_VALUES_FIELD] == ["operator notes"]
        assert body[ATTRIBUTE_VALUES_FIELD] == ["night notes"]
        assert body["MD_"] == {"Remark": "Operator Notes"}

    def test_a_second_metadata_call_recomputes_the_copy_from_the_merged_object(self):
        doc = FileDocumentModel(**FILE)
        doc.add_metadata_fields({"Remark": "One"})
        doc.add_metadata_fields({"s3_x": "Two", "Remark": "Three"})
        assert doc.dict(exclude_unset=True)[METADATA_VALUES_FIELD] == ["three", "two"]

    def test_an_asset_document_carries_the_metadata_copy_and_no_attribute_copy(self):
        doc = AssetDocumentModel(**ASSET)
        doc.add_metadata_fields({"Remark": "Operator Notes"})
        body = doc.dict(exclude_unset=True)
        assert body[METADATA_VALUES_FIELD] == ["operator notes"]
        assert ATTRIBUTE_VALUES_FIELD not in body

    def test_a_document_without_metadata_has_no_copy(self):
        body = FileDocumentModel(**FILE).dict(exclude_unset=True)
        assert METADATA_VALUES_FIELD not in body


@pytest.mark.unit
class TestMetadataRecordsReader:
    """D3: ``normalize_metadata_value`` in common/indexing/metadataRecords.py logged through an undefined name."""

    def _module(self):
        import importlib.util
        import os
        path = os.path.join(os.path.dirname(__file__), "..", "..", "backend", "common", "indexing", "metadataRecords.py")
        spec = importlib.util.spec_from_file_location("metadataRecords_under_test", os.path.abspath(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_a_fractional_seconds_date_is_normalized_without_error(self):
        module = self._module()
        value = module.normalize_metadata_value("2026-01-01T10:00:00.123Z")
        assert isinstance(value, str) and value.startswith("2026-01-01T10:00:00")

    def test_a_failing_typed_parse_is_logged_not_raised(self):
        module = self._module()
        assert module.normalize_metadata_value("not a date", "date") == "not a date"

    def test_the_module_defines_the_logger_its_function_calls(self):
        assert hasattr(self._module(), "logger")
