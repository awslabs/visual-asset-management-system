# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A trigger's `excludeAssetCapabilities`: request model validation. Ids are made up (`testCapA`); no
capability is named in core code."""

import pytest
from aws_lambda_powertools.utilities.parser import parse
from pydantic import ValidationError

from models.workflows import MAX_TRIGGER_EXCLUDE_CAPABILITIES, SetTriggerRequestModel


def _parse(**body):
    return parse(body, model=SetTriggerRequestModel)


@pytest.mark.unit
class TestExcludeAssetCapabilitiesModel:
    def test_an_absent_field_is_none_so_a_save_keeps_the_stored_list(self):
        assert _parse().excludeAssetCapabilities is None

    def test_an_empty_list_is_kept_as_empty_so_a_save_clears_the_stored_list(self):
        assert _parse(excludeAssetCapabilities=[]).excludeAssetCapabilities == []

    def test_valid_ids_are_accepted(self):
        assert _parse(excludeAssetCapabilities=["testCapA", "testCapB"]).excludeAssetCapabilities == [
            "testCapA", "testCapB"]

    @pytest.mark.parametrize("bad", ["", "ab", "TestCap", "1testCap", "test-cap", "test cap", "a" * 65, 7, None, "testCapA\n", "testCapA ", "\ntestCapA"])
    def test_an_id_that_is_not_a_capability_id_is_refused(self, bad):
        with pytest.raises(ValidationError):
            _parse(excludeAssetCapabilities=["testCapA", bad])

    def test_a_repeated_id_is_refused(self):
        with pytest.raises(ValidationError):
            _parse(excludeAssetCapabilities=["testCapA", "testCapA"])

    def test_the_list_is_capped(self):
        at_cap = [f"testCap{chr(97 + i)}" for i in range(MAX_TRIGGER_EXCLUDE_CAPABILITIES)]
        assert len(_parse(excludeAssetCapabilities=at_cap).excludeAssetCapabilities) == MAX_TRIGGER_EXCLUDE_CAPABILITIES
        with pytest.raises(ValidationError):
            _parse(excludeAssetCapabilities=at_cap + ["testCapZ"])

    def test_a_non_list_is_refused(self):
        with pytest.raises(ValidationError):
            _parse(excludeAssetCapabilities="testCapA")

    def test_the_audit_cap_holds_for_the_longest_list(self):
        longest = ["a" + "b" * 63 for _ in range(MAX_TRIGGER_EXCLUDE_CAPABILITIES)]
        assert sum(len(i) + 4 for i in longest) < 2048
