# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#1528: the failure message of a file refused for a reserved folder name names the folder, not the key."""

import pytest

from backend.backend.common import uploadSessionMoves as moves


@pytest.mark.unit
def test_reserved_path_message_names_the_folder_only():
    message = moves.failure_message("reservedPath", {"relativeKey": "/3dRecon/src/pipeline/pipeline.py"})
    assert message == "The folder name 'pipeline' is reserved for system data. Rename the folder or upload without it."
    assert "3dRecon" not in message and ".py" not in message


@pytest.mark.unit
def test_other_codes_and_a_missing_segment_keep_the_generic_message():
    assert moves.failure_message("invalidPath", {"relativeKey": "/a/pipeline/b"}) == "The file path is not allowed."
    assert moves.failure_message("reservedPath", None) == "The file path is not allowed."
    assert moves.failure_message("unknownCode") == moves.MOVE_FAILURE_MESSAGES["moveFailed"]
