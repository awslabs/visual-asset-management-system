# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Step 1's manifest says whether pipeline 1's configuration is a caller-supplied override body
(`customTemplateOverrideUsed`), from the pipeline's template resolution, so a pipeline can take a setting
from its saved template only. The envelope builder writes the key only when it is given. Runs the handler
through the launch harness of `test_envelope_combination_matrix`.
"""

from unittest.mock import patch

import pytest

from backend.tests import envelopeMatrixFixtures as fx
from backend.tests.handlers.workflows import test_envelope_combination_matrix as matrix

ew = fx.ew
er = matrix.er
MOD = fx.MOD
DROP = object()


class _OverrideLaunch(matrix._Launch):
    """The harness launch, with pipeline 1's resolution reporting ``override_used`` (None leaves the real
    resolution's answer, ``DROP`` removes it)."""

    def __init__(self, *args, override_used=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.override_used = override_used

    def _resolve(self, real):
        inner = super()._resolve(real)

        def _call(pipeline_records, params, bucket):
            errors, resolved = inner(pipeline_records, params, bucket)
            for value in resolved.values():
                if self.override_used is DROP:
                    value.pop("customTemplateOverrideUsed", None)
                elif self.override_used is not None:
                    value["customTemplateOverrideUsed"] = self.override_used
            return errors, resolved
        return _call


def _first_manifest(override_used=None):
    pipelines = [matrix._pipeline("p1", {}, "multi", "lambda-sync")]
    launch = _OverrideLaunch(matrix._workflow({}, pipelines), pipelines, fx.LAUNCH_SELECTIONS["wholeAsset"],
                             override_used=override_used)
    with patch(f"{MOD}.manifest_asset_nested_locations", return_value=[]):
        launch.run()
    assert launch.status == 200, launch.body
    return launch.first_manifest()


@pytest.mark.unit
def test_a_run_on_the_saved_template_says_so():
    assert _first_manifest()["customTemplateOverrideUsed"] is False


@pytest.mark.unit
@pytest.mark.parametrize("override_used", [True, False])
def test_the_first_manifest_carries_the_resolution_answer(override_used):
    assert _first_manifest(override_used)["customTemplateOverrideUsed"] is override_used


@pytest.mark.unit
def test_a_resolution_that_does_not_say_leaves_the_field_out():
    # Left out, the pipeline reads the source as not known and refuses a setting it takes from the saved
    # template only, as for a later step with no configuration record.
    assert "customTemplateOverrideUsed" not in _first_manifest(DROP)


@pytest.mark.unit
def test_the_envelope_writes_the_key_only_when_given():
    base = dict(input_files=[], input_metadata_s3_location="", outputs={}, aux_bucket="", aux_temp_prefix="")
    assert "customTemplateOverrideUsed" not in er.build_manifest_envelope(**base)
    envelope = er.build_manifest_envelope(**base, custom_template_override_used=False)
    assert envelope["customTemplateOverrideUsed"] is False
    assert er.build_manifest_envelope(**base, custom_template_override_used=1)["customTemplateOverrideUsed"] is True
