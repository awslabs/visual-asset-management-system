# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ignored-templateTags warning helper of executeWorkflow (#1151): one message per pipeline, none when
a custom override used the tags. The launch-level behaviour is in test_executeWorkflow_bucket_tags_folders.py."""

import pytest

from backend.tests.handlers.workflows import test_executeWorkflow as t

ewv2 = t.ewv2


@pytest.mark.unit
class TestIgnoredTemplateTagsHelper:
    def test_one_warning_per_pipeline_however_many_steps_use_it(self):
        records = [{"databaseId": "db1", "pipelineId": "pipe1"}, {"databaseId": "db1", "pipelineId": "pipe1"}]
        warnings = ewv2._ignored_template_tag_warnings(
            records, {"pipe1": {"templateTags": [{"key": "T", "value": "v"}]}},
            {"db1:pipe1": {"templateId": "", "customTemplateOverrideUsed": False}})
        assert len(warnings) == 1

    def test_a_custom_override_uses_the_tags(self):
        records = [{"databaseId": "db1", "pipelineId": "pipe1"}]
        assert ewv2._ignored_template_tag_warnings(
            records, {"pipe1": {"templateTags": [{"key": "T", "value": "v"}]}},
            {"db1:pipe1": {"templateId": "", "customTemplateOverrideUsed": True}}) == []
