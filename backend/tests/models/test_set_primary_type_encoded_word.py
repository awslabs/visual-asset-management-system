# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A custom primary type is stored as the file's S3 user metadata, and Amazon S3 decodes an RFC 2047
encoded word in a metadata value on write. So `SetPrimaryFileRequestModel` refuses a `primaryTypeOther`
written in that form, or holding a control character, with a message that does not echo the value
(#2600); every other value is accepted and lowercased as before."""

import pytest
from aws_lambda_powertools.utilities.parser import ValidationError

from backend.backend.models.assetsV3 import SetPrimaryFileRequestModel


def _build(other):
    return SetPrimaryFileRequestModel(filePath="/model.glb", primaryType="other", primaryTypeOther=other)


def _messages(other):
    with pytest.raises(ValidationError) as exc:
        _build(other)
    return [error["msg"] for error in exc.value.errors()]


@pytest.mark.parametrize("other", [
    "=?utf-8?b?w6k=?=",
    "=?utf-8?q?=c3=a9=00x?=",
    "=?UTF-8?Q?=C3=A9=0Ax?=",
    "lod =?utf-8?b?w6k=?= high",
    "=?x?=",
])
def test_an_encoded_word_is_refused_without_echoing_it(other):
    messages = _messages(other)
    assert any("encoded-word" in m for m in messages), messages
    assert not any(other.lower() in m for m in messages)


@pytest.mark.parametrize("other", ["lod\x00x", "lod\nhigh", "lod\x7f", "lod\x85"])
def test_a_control_character_is_refused(other):
    messages = _messages(other)
    assert any("control characters" in m for m in messages), messages


@pytest.mark.parametrize("other, stored", [
    ("Collision", "collision"),
    ("é-mesh", "é-mesh"),
    ("体素", "体素"),
    ("a=b?c", "a=b?c"),
    ("why?=", "why?="),
    ("=?only-start", "=?only-start"),
])
def test_other_values_read_back_as_typed(other, stored):
    assert _build(other).primaryTypeOther == stored
