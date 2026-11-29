# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The web asset ingestion page's jest test asserts the key the upload route stores a file at from
`web/src/components/single/ingestionRelativeKey.testdata.json`. This test runs every row through
`object_key_for_request`, the resolution the upload route's `normalize_s3_path` applies to a
relativeKey, so the two cannot drift (#2087)."""

import json
import pathlib

import pytest

from common.assetLocations import object_key_for_request

TESTDATA = (pathlib.Path(__file__).resolve().parents[4] / "web" / "src" / "components" / "single"
            / "ingestionRelativeKey.testdata.json")


def _cases():
    return json.loads(TESTDATA.read_text(encoding="utf-8"))["cases"]


@pytest.mark.unit
class TestWebIngestionRelativeKeyTestdata:
    def test_every_location_of_the_issue_has_both_forms(self):
        cases = _cases()
        locations = {case["location"] for case in cases}
        assert locations == {"iasset-1/", "team1/iasset-1/", "db-1/iasset-1/"}
        for location in locations:
            forms = {case["relativeKey"] for case in cases if case["location"] == location}
            assert forms == {"/model.glb", "iasset-1/model.glb"}

    @pytest.mark.parametrize("case", _cases(), ids=lambda c: f"{c['location']}+{c['relativeKey']}")
    def test_the_upload_route_stores_the_file_at_the_recorded_key(self, case):
        assert object_key_for_request(case["location"], case["relativeKey"]) == case["key"]
