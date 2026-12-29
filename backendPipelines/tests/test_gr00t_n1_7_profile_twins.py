#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The launch lambda's copies of the GR00T N1.7 run rules are the image's files, byte for byte.

The lambda refuses, before an AWS Batch job is queued, an embodiment tag or modality configuration N1.7 does not
accept (n1_7_profile) and a value without the form the image accepts (n1_7_config.check_values). The image build
checks its n1_7_profile.py against the pinned Isaac-GR00T clone (``check_against_clone``) and the container applies
n1_7_config.normalize to the merged configuration. The two are separate deployables and the lambda cannot import the
image's files, so each carries them: ``lambda/n1_7_profile.py`` and ``lambda/n1_7_config.py`` are byte-identical to
``containerN1.7/n1_7_profile.py`` and ``containerN1.7/n1_7_config.py``, and an edit to one is copied to the other.
"""

import ast
import os

import pytest

_GR00T = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "genAi", "nvidia", "gr00t"))
TWINS = ("n1_7_profile.py", "n1_7_config.py")


def _read(*parts):
    with open(os.path.join(_GR00T, *parts), "rb") as handle:
        return handle.read()


def _literals(path):
    tree = ast.parse(_read(*path).decode("utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return values


@pytest.mark.unit
@pytest.mark.parametrize("name", TWINS)
def test_the_lambda_copy_is_byte_identical(name):
    assert _read("lambda", name) == _read("containerN1.7", name), (
        f"lambda/{name} and containerN1.7/{name} differ: copy the edited file over the other")


@pytest.mark.unit
def test_the_image_copies_the_files_the_lambda_mirrors():
    dockerfile = _read("containerN1.7", "Dockerfile").decode("utf-8")
    copied = [line.split() for line in dockerfile.splitlines() if line.startswith("COPY ")]
    for name in TWINS:
        assert any(name in parts for parts in copied), f"the image no longer copies {name}"


@pytest.mark.unit
def test_the_lambda_reads_the_rules_from_its_copies():
    source = _read("lambda", "vamsExecuteGr00tFinetunePipeline.py").decode("utf-8")
    assert "import n1_7_config\n" in source and "import n1_7_profile\n" in source
    assert "n1_7_config.check_values(" in source and "n1_7_profile.resolve_embodiment_tag(" in source


@pytest.mark.unit
def test_the_profile_lists_tags_and_built_in_configurations():
    profile = _literals(("containerN1.7", "n1_7_profile.py"))
    assert len(profile["N1_7_EMBODIMENT_TAGS"]) >= 10
    assert "so100" in profile["N1_7_MODALITY_CONFIGS"]


@pytest.mark.unit
def test_every_built_in_config_is_a_file_of_the_clone_not_of_the_asset():
    for relative in _literals(("containerN1.7", "n1_7_profile.py"))["N1_7_MODALITY_CONFIGS"].values():
        assert relative.startswith("examples/") and relative.endswith(".py") and ".." not in relative
