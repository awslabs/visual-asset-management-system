# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A change of the asset's capability list is never a provenance-only change (#3001), so the asset indexer
reindexes the asset document and its `list_assetcapabilities` field follows the row."""

from common.assetProvenance import PROVENANCE_STAMP_ATTRIBUTES, is_provenance_only_change

_OLD = {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}, "lastChangeSource": {"S": "metadataEdit"},
        "lastChangeAt": {"S": "2026-12-01T10:00:00+00:00"}}


def _with_capabilities(image, ids):
    return {**image, "assetCapabilities": {"L": [{"S": item} for item in ids]}}


def test_the_capability_attribute_is_not_a_stamp_attribute():
    assert "assetCapabilities" not in PROVENANCE_STAMP_ATTRIBUTES


def test_a_stamp_change_together_with_a_capability_change_is_not_provenance_only():
    new = _with_capabilities({**_OLD, "lastChangeAt": {"S": "2026-12-01T11:00:00+00:00"}}, ["probeAlpha"])
    assert is_provenance_only_change(_OLD, new) is False


def test_a_stamp_only_change_is_still_provenance_only():
    new = {**_OLD, "lastChangeAt": {"S": "2026-12-01T11:00:00+00:00"}}
    assert is_provenance_only_change(_OLD, new) is True
