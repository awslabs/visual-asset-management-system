# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for pipeline systemConfig validation on the create/update models — the
inputFileArity enum (none/one/multi) must be enforced at authoring time."""

import pytest
from aws_lambda_powertools.utilities.parser import ValidationError

from backend.backend.models.pipelines import (
    CreatePipelineRequestModel,
    UpdatePipelineRequestModel,
    INPUT_FILE_ARITIES,
    CreateTemplateRequestModel,
    TEMPLATE_OVERRIDE_KEYS,
    TemplateTagFieldModel,
    _ASSET_SCOPE_KEYS,
    _EXECUTION_CONFIG_KEYS,
    _INPUT_FILE_FILTER_KEYS,
    _METADATA_INPUT_KEYS,
    _SYSTEM_CONFIG_KEYS,
)


def _create(system_config):
    return CreatePipelineRequestModel(
        databaseId="db1",
        pipelineName="P",
        executionConfig={"executionType": "Lambda", "lambda": {"resourceId": "fn"}},
        systemConfig=system_config,
    )


@pytest.mark.unit
class TestPipelineInputFileArity:
    def test_arities_constant(self):
        assert INPUT_FILE_ARITIES == ("none", "one", "multi")

    @pytest.mark.parametrize("arity", ["none", "one", "multi"])
    def test_valid_arity_accepted(self, arity):
        m = _create({"inputFileArity": arity})
        assert m.systemConfig["inputFileArity"] == arity

    def test_absent_system_config_ok(self):
        m = _create({})
        assert m.pipelineName == "P"

    def test_invalid_arity_rejected(self):
        with pytest.raises(ValidationError):
            _create({"inputFileArity": "seventeen"})

    def test_update_model_rejects_invalid_arity(self):
        with pytest.raises(ValidationError):
            UpdatePipelineRequestModel(systemConfig={"inputFileArity": "lots"})

    def test_update_model_accepts_valid_arity(self):
        m = UpdatePipelineRequestModel(systemConfig={"inputFileArity": "multi"})
        assert m.systemConfig["inputFileArity"] == "multi"


@pytest.mark.unit
class TestPipelineAssetScope:
    """assetScope accepts both the CDK registration shorthand ({wholeAsset}) and the canonical
    four *Allowed keys; unknown keys and non-boolean values are rejected."""

    def test_wholeasset_shorthand_accepted(self):
        # The vamsSchema/pipeline.json registration payloads use this exact shape.
        m = _create({"inputFileArity": "one", "assetScope": {"wholeAsset": True}})
        assert m.systemConfig["assetScope"]["wholeAsset"] is True

    def test_canonical_allowed_keys_accepted(self):
        m = _create({"assetScope": {
            "crossAssetAllowed": False, "singleAssetOnly": True,
            "wholeAssetAllowed": False, "folderAllowed": False}})
        assert m.systemConfig["assetScope"]["singleAssetOnly"] is True

    def test_unknown_asset_scope_key_rejected(self):
        with pytest.raises(ValidationError):
            _create({"assetScope": {"bogusKey": True}})

    def test_non_boolean_asset_scope_value_rejected(self):
        with pytest.raises(ValidationError):
            _create({"assetScope": {"wholeAsset": "yes"}})


@pytest.mark.unit
class TestPipelineInputFileFilters:
    """inputFileFilters keys are restricted to allow/exclude — an absent `allow` list means
    allow-all at execute time, so a typo would silently widen the filter."""

    def test_allow_exclude_accepted(self):
        m = _create({"inputFileFilters": {"allow": ["*.glb"], "exclude": ["*.tmp"]}})
        assert m.systemConfig["inputFileFilters"]["allow"] == ["*.glb"]

    def test_unknown_filter_key_rejected(self):
        with pytest.raises(ValidationError):
            _create({"inputFileFilters": {"allowed": ["*.glb"]}})

    def test_update_model_rejects_unknown_filter_key(self):
        with pytest.raises(ValidationError):
            UpdatePipelineRequestModel(systemConfig={"inputFileFilters": {"deny": ["*.glb"]}})

    @pytest.mark.parametrize("pattern", ["*", "**", "*.*", "/*", "/**", " * "])
    def test_match_everything_exclude_rejected(self, pattern):
        # Exclude is applied AFTER allow, so a match-everything exclude removes every file and makes
        # the pipeline permanently unrunnable — always a mistake rather than an intent. An empty
        # exclude list is how "exclude nothing" is expressed.
        with pytest.raises(ValidationError):
            _create({"inputFileFilters": {"allow": ["*.glb"], "exclude": [pattern]}})

    def test_match_everything_allow_is_accepted(self):
        # The same pattern in `allow` is fine: it means allow-all, which is also what an absent allow
        # list means, and the chain reads it as "defer to the next level down".
        m = _create({"inputFileFilters": {"allow": ["*"], "exclude": []}})
        assert m.systemConfig["inputFileFilters"]["allow"] == ["*"]

    def test_empty_exclude_accepted(self):
        m = _create({"inputFileFilters": {"exclude": []}})
        assert m.systemConfig["inputFileFilters"]["exclude"] == []

    def test_update_model_rejects_match_everything_exclude(self):
        with pytest.raises(ValidationError):
            UpdatePipelineRequestModel(systemConfig={"inputFileFilters": {"exclude": ["*"]}})

    def test_template_override_exclude_is_validated_too(self):
        # A template's `overrides` can carry inputFileFilters, so the same rule must apply there —
        # otherwise the restriction could be reintroduced one level down the chain.
        from backend.backend.models.pipelines import CreateTemplateRequestModel
        with pytest.raises(ValidationError):
            CreateTemplateRequestModel(
                databaseId="db1", pipelineId="p1", templateName="T", configFormat="json",
                configBody="{}", overrides={"inputFileFilters": {"exclude": ["*"]}})


@pytest.mark.unit
class TestSqsResourceValidation:
    """SQS pipelines must name a queue: the URL becomes the sendMessage task's QueueUrl, so an
    absent value would deploy a state machine with an empty target."""

    def _create(self, execution_config):
        return CreatePipelineRequestModel(
            databaseId="db1", pipelineName="P", executionConfig=execution_config, systemConfig={})

    def test_queue_url_required(self):
        with pytest.raises(ValidationError):
            self._create({"executionType": "SQS"})

    def test_empty_sqs_block_rejected(self):
        with pytest.raises(ValidationError):
            self._create({"executionType": "SQS", "sqs": {}})

    def test_valid_queue_url_accepted(self):
        url = "https://sqs.us-west-2.amazonaws.com/123456789012/my-queue"
        m = self._create({"executionType": "SQS", "sqs": {"queueUrl": url}})
        assert m.executionConfig["sqs"]["queueUrl"] == url

    def test_update_model_rejects_sqs_without_queue(self):
        with pytest.raises(ValidationError):
            UpdatePipelineRequestModel(executionConfig={"executionType": "SQS", "sqs": {}})


# The Deadline Cloud CreateJob range of each DeadlineCloud job setting, and the 400 message the API
# gives for a value outside it.
_DEADLINE_MAX = {"priority": 100, "maxRetriesPerTask": 2 ** 31 - 1, "maxFailedTasksCount": 2 ** 31 - 1}
_DEADLINE_SETTINGS = list(_DEADLINE_MAX)


def _range_message(field):
    return rf"deadlineCloud\.{field} must be an integer from 0 to {_DEADLINE_MAX[field]}"


@pytest.mark.unit
class TestDeadlineCloudResourceValidation:
    """DeadlineCloud createJob only queues the job — completion arrives via the task-token callback,
    so waitForCallback Enabled plus the target farm + queue are required at authoring time."""

    def _create(self, execution_config):
        return CreatePipelineRequestModel(
            databaseId="db1", pipelineName="P", executionConfig=execution_config, systemConfig={})

    def _config(self, **overrides):
        config = {"executionType": "DeadlineCloud", "waitForCallback": "Enabled",
                  "deadlineCloud": {"farmId": "farm-1", "queueId": "queue-1"}}
        config.update(overrides)
        return config

    def _with(self, field, value):
        config = self._config()
        config["deadlineCloud"][field] = value
        return config

    def test_complete_config_accepted(self):
        m = self._create(self._config())
        assert m.executionConfig["deadlineCloud"]["farmId"] == "farm-1"

    def test_callback_disabled_rejected(self):
        with pytest.raises(ValidationError):
            self._create(self._config(waitForCallback="Disabled"))

    def test_callback_omitted_rejected(self):
        config = self._config()
        del config["waitForCallback"]
        with pytest.raises(ValidationError):
            self._create(config)

    @pytest.mark.parametrize("missing", ["farmId", "queueId"])
    def test_missing_target_rejected(self, missing):
        config = self._config()
        del config["deadlineCloud"][missing]
        with pytest.raises(ValidationError):
            self._create(config)

    def test_update_model_rejects_callback_disabled(self):
        with pytest.raises(ValidationError):
            UpdatePipelineRequestModel(
                executionConfig=self._config(waitForCallback="Disabled"))

    @pytest.mark.parametrize("field", _DEADLINE_SETTINGS)
    @pytest.mark.parametrize("value", [2.5, 2.0, True, False, "2.5", "abc", " ", [1], {"n": 1},
                                       float("inf"), float("-inf"), float("nan")])
    def test_non_integer_setting_rejected_with_its_range(self, field, value):
        # #1582: 2.5 passed int() and then failed the DynamoDB write, a 500. Any float is refused
        # (DynamoDB cannot store one, and the form never sends one), as are a bool and text that is
        # not a whole number. JSON Infinity parses to a float that int() raised OverflowError on (500).
        with pytest.raises(ValidationError, match=_range_message(field)):
            self._create(self._with(field, value))

    @pytest.mark.parametrize("field,value", [
        ("priority", -1), ("priority", 101), ("priority", "101"),
        ("maxRetriesPerTask", -1), ("maxRetriesPerTask", 2 ** 31), ("maxRetriesPerTask", "-1"),
        ("maxFailedTasksCount", -1), ("maxFailedTasksCount", 2 ** 31),
    ])
    def test_out_of_range_setting_rejected_with_its_range(self, field, value):
        # #1581: Deadline Cloud createJob refuses these, so a saved pipeline would fail every run.
        with pytest.raises(ValidationError, match=_range_message(field)):
            self._create(self._with(field, value))

    @pytest.mark.parametrize("field,value", [
        ("priority", 0), ("priority", 100),
        ("maxRetriesPerTask", 0), ("maxRetriesPerTask", 2 ** 31 - 1),
        ("maxFailedTasksCount", 0), ("maxFailedTasksCount", 2 ** 31 - 1),
        # Accepted before the range check and kept: a whole-number string is stored as given, and
        # a blank value means the setting is unset.
        ("priority", "50"), ("maxRetriesPerTask", None), ("maxFailedTasksCount", ""),
    ])
    def test_setting_in_range_accepted(self, field, value):
        # 0 is the lowest valid Deadline priority, not an absent value.
        model = self._create(self._with(field, value))
        assert model.executionConfig["deadlineCloud"][field] == value

    def test_update_model_rejects_fractional_and_out_of_range_settings(self):
        for field, value in (("priority", 2.5), ("priority", 101), ("maxFailedTasksCount", 2 ** 31)):
            with pytest.raises(ValidationError, match=_range_message(field)):
                UpdatePipelineRequestModel(executionConfig=self._with(field, value))


@pytest.mark.unit
class TestLambdaResourceIdValidation:
    def _create(self, execution_config):
        return CreatePipelineRequestModel(
            databaseId="db1", pipelineName="P", executionConfig=execution_config, systemConfig={})

    @pytest.mark.parametrize("resource_id", [
        "vams-smoke-mock-sync",
        "my_fn",
        "fn:PROD",
        "fn:$LATEST",
        "arn:aws:lambda:us-west-2:123456789012:function:x",
    ])
    def test_valid_lambda_resource_ids_accepted(self, resource_id):
        m = self._create({"executionType": "Lambda", "lambda": {"resourceId": resource_id}})
        assert m.executionConfig["lambda"]["resourceId"] == resource_id

    @pytest.mark.parametrize("resource_id", [
        "bad name with spaces",
        "fn/slash",
        "arn:not-a-valid-arn",  # starts with arn: but is not a well-formed ARN
    ])
    def test_invalid_lambda_resource_ids_rejected(self, resource_id):
        with pytest.raises(ValidationError):
            self._create({"executionType": "Lambda", "lambda": {"resourceId": resource_id}})


@pytest.mark.unit
class TestUnknownKeyMessagesListKeysAsPlainText:
    """An unknown-key rejection names the allowed keys as a plain comma-separated list (issue #1147),
    the same form as the 'must be one of: a, b, c' messages, not as a Python tuple."""

    def test_input_file_filters_message_matches_issue(self):
        with pytest.raises(ValidationError) as excinfo:
            _create({"inputFileFilters": {"allows": ["*.glb"]}})
        assert (
            "systemConfig.inputFileFilters has unknown key 'allows'; allowed: allow, exclude"
            in str(excinfo.value)
        )

    @pytest.mark.parametrize("build, expected", [
        (lambda: _create({"assetScope": {"bogusKey": True}}),
         "systemConfig.assetScope has unknown key 'bogusKey'; allowed: " + ", ".join(_ASSET_SCOPE_KEYS)),
        (lambda: _create({"metadataInputs": {"bogusKey": True}}),
         "systemConfig.metadataInputs has unknown key 'bogusKey'; allowed: " + ", ".join(_METADATA_INPUT_KEYS)),
        (lambda: _create({"inputFileFilters": {"bogusKey": []}}),
         "systemConfig.inputFileFilters has unknown key 'bogusKey'; allowed: " + ", ".join(_INPUT_FILE_FILTER_KEYS)),
        (lambda: _create({"bogusKey": True}),
         "systemConfig has unknown key 'bogusKey'; allowed: " + ", ".join(_SYSTEM_CONFIG_KEYS)),
        (lambda: CreatePipelineRequestModel(
            databaseId="db1",
            pipelineName="P",
            executionConfig={"executionType": "Lambda", "lambda": {"resourceId": "fn"}, "bogusKey": 1},
        ),
         "executionConfig has unknown key 'bogusKey'; allowed: " + ", ".join(_EXECUTION_CONFIG_KEYS)),
        (lambda: CreateTemplateRequestModel(templateName="t", overrides={"bogusKey": 1}),
         "overrides may only contain " + ", ".join(TEMPLATE_OVERRIDE_KEYS) + "; got unknown key 'bogusKey'"),
        (lambda: CreateTemplateRequestModel(
            templateName="t",
            tagSchema=[{"tagKey": "PROMPT", "type": "string", "requried": True}],
        ),
         "tagSchema[0] has unknown key 'requried'; allowed: " + ", ".join(TemplateTagFieldModel.__fields__)),
    ], ids=["assetScope", "metadataInputs", "inputFileFilters", "systemConfig", "executionConfig",
            "overrides", "tagSchema"])
    def test_message_lists_keys_without_tuple_syntax(self, build, expected):
        with pytest.raises(ValidationError) as excinfo:
            build()
        message = str(excinfo.value)
        assert expected in message
        assert "('" not in message
