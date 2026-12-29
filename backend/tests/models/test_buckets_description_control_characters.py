# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A run-time registration's description holds no control character (models/buckets.py, #1735).

`vamscli bucket get` and `bucket list` print the description as it is, so a C0 or C1 control character (an
ANSI escape, a carriage return that rewrites the line) would reach the terminal. Register and update refuse
one with the fixed 400 message `MSG_DESCRIPTION_CONTROL_CHARACTERS`; other text, accents and symbols included,
is accepted, and surrounding whitespace is trimmed as before."""

import pytest
from pydantic import ValidationError

from backend.backend.models.buckets import (
    MSG_DESCRIPTION_CONTROL_CHARACTERS,
    RegisterBucketRequestModel,
    UpdateBucketRequestModel,
)

REGISTER = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
            "defaultSyncDatabaseId": "team-db"}
REFUSED = ["\x1b[31mred\x1b[0m", "line\rrewritten", "tab\there", "two\nlines", "nul\x00", "del\x7f",
           "c1\x85next", "csi\x9b31m"]
ACCEPTED = ["Team data", "Données d'équipe — scans", "über/ß ✓ 3D", "  trimmed  "]


def _register(description):
    return RegisterBucketRequestModel(**REGISTER, description=description)


def _update(description):
    # With another field, so the request has something to change when the description is left out.
    return UpdateBucketRequestModel(description=description, autoCreateAssets=True)


@pytest.mark.unit
@pytest.mark.parametrize("build", [_register, _update], ids=["register", "update"])
class TestTheDescription:
    @pytest.mark.parametrize("text", REFUSED)
    def test_a_control_character_is_refused_with_the_fixed_message(self, build, text):
        with pytest.raises(ValidationError) as refused:
            build(text)
        assert MSG_DESCRIPTION_CONTROL_CHARACTERS in str(refused.value)

    @pytest.mark.parametrize("text", ACCEPTED)
    def test_other_text_is_accepted(self, build, text):
        assert build(text).description == text.strip()

    def test_no_description_is_accepted(self, build):
        assert build(None).description is None
