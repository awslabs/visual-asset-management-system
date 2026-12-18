# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The database request and response models' capability lists: id pattern, no repeats, at most 32 ids, and
an older record reading as two empty lists."""

import pytest

from backend.backend.models.databases import (
    CreateDatabaseRequestModel, CreateDatabaseResponseModel, GetDatabaseResponseModel, UpdateDatabaseRequestModel,
)

BUCKET = "aa11bb22-c092-475f-978a-d39e5d5a2657"
FIELDS = ("allowedAssetCapabilities", "defaultAssetCapabilities")


def _create(**extra):
    return CreateDatabaseRequestModel(databaseId="new-db", description="new database", defaultBucketId=BUCKET, **extra)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("builder", [_create, lambda **kw: UpdateDatabaseRequestModel(description="text here", **kw)],
                         ids=["create", "update"])
class TestListRules:
    def test_a_valid_list_is_kept(self, builder, field):
        assert getattr(builder(**{field: ["probeAlpha", "probeBeta"]}), field) == ["probeAlpha", "probeBeta"]

    def test_omitted_is_none(self, builder, field):
        assert getattr(builder(), field) is None

    @pytest.mark.parametrize("bad", [["Bad Id"], ["1abc"], ["ab"], [""], ["a" * 65]])
    def test_a_bad_id_is_rejected(self, builder, field, bad):
        with pytest.raises(ValueError):
            builder(**{field: bad})

    def test_a_repeated_id_is_rejected(self, builder, field):
        with pytest.raises(ValueError):
            builder(**{field: ["probeAlpha", "probeAlpha"]})

    def test_thirty_two_pass_and_thirty_three_are_rejected(self, builder, field):
        ids = [f"probe{chr(97 + i // 26)}{chr(97 + i % 26)}x" for i in range(33)]
        assert len(getattr(builder(**{field: ids[:32]}), field)) == 32
        with pytest.raises(ValueError):
            builder(**{field: ids})


class TestUpdateAtLeastOne:
    def test_only_the_allowed_list_passes_even_when_empty(self):
        assert UpdateDatabaseRequestModel(allowedAssetCapabilities=[]).allowedAssetCapabilities == []

    def test_only_the_default_list_passes(self):
        assert UpdateDatabaseRequestModel(defaultAssetCapabilities=["probeAlpha"]).defaultAssetCapabilities

    def test_an_empty_body_is_rejected(self):
        with pytest.raises(ValueError):
            UpdateDatabaseRequestModel()

    def test_exclude_unset_keeps_a_sent_empty_list(self):
        assert UpdateDatabaseRequestModel(allowedAssetCapabilities=[]).dict(exclude_unset=True) == {
            "allowedAssetCapabilities": []}


class TestResponses:
    def test_an_older_record_reads_as_two_empty_lists(self):
        model = GetDatabaseResponseModel(databaseId="db1", description="desc")
        assert model.allowedAssetCapabilities == [] and model.defaultAssetCapabilities == []

    def test_the_create_response_carries_the_lists(self):
        model = CreateDatabaseResponseModel(databaseId="db1", message="ok")
        assert model.allowedAssetCapabilities == [] and model.defaultAssetCapabilities == []
