#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The launch lambda's copy of what a GR00T N1.7 run may name equals the image's copy.

The lambda refuses an unknown embodiment tag or modality configuration before an AWS Batch job is queued; the
image checks its own copy against the pinned Isaac-GR00T clone at build time (``n1_7_profile.check_against_clone``).
The lambda cannot import the image's file, so the two copies are compared here, read as source (no import).
"""

import ast
import os

import pytest

_GR00T = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "genAi", "nvidia", "gr00t"))


def _literals(path):
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return values


LAMBDA = _literals(os.path.join(_GR00T, "lambda", "vamsExecuteGr00tFinetunePipeline.py"))
IMAGE = _literals(os.path.join(_GR00T, "containerN1.7", "n1_7_profile.py"))


@pytest.mark.unit
def test_embodiment_tags_match():
    assert LAMBDA["N1_7_EMBODIMENT_TAGS"] == IMAGE["N1_7_EMBODIMENT_TAGS"]
    assert len(IMAGE["N1_7_EMBODIMENT_TAGS"]) >= 10


@pytest.mark.unit
def test_modality_config_names_match():
    assert tuple(sorted(IMAGE["N1_7_MODALITY_CONFIGS"])) == LAMBDA["N1_7_MODALITY_CONFIG_NAMES"]
    assert "so100" in LAMBDA["N1_7_MODALITY_CONFIG_NAMES"]


@pytest.mark.unit
def test_every_built_in_config_is_a_file_of_the_clone_not_of_the_asset():
    for relative in IMAGE["N1_7_MODALITY_CONFIGS"].values():
        assert relative.startswith("examples/") and relative.endswith(".py") and ".." not in relative
