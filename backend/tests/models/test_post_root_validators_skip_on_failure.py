# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every post `@root_validator` skips when a field already failed, so a 400 names the real error once.

Pydantic v1 drops a field that fails its own validation (a length bound, an enum, a nested item)
from the values a post root validator receives. Without `skip_on_failure=True` that validator still
runs, finds the field absent and adds a second, misleading error: "<field> is a required field.",
"metadata must contain at least 1 item", "At least one pipeline is required in specifiedPipelines".
With it, the request is refused with the field's own error and nothing else. A request whose fields
all pass still runs every root check.

The guard reads the source with `ast` rather than importing the models, so a handler module that
declares a model and needs AWS resources at import is covered too.
"""

import ast
import pathlib

import pytest
from aws_lambda_powertools.utilities.parser import ValidationError

from models.assetLinks import CreateAssetLinkRequestModel
from models.metadata import CreateAssetMetadataRequestModel, CreateDatabaseMetadataRequestModel
from models.user import CreateCognitoUserRequestModel
from models.workflows import CreateWorkflowRequestModel

BACKEND_SOURCE = pathlib.Path(__file__).resolve().parents[2] / "backend"


def _keyword(decorator, name):
    for keyword in decorator.keywords:
        if keyword.arg == name and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return None


def _scan_root_validators():
    """(post root validators checked, `file:line function` for each one that runs after a failure)."""
    checked = 0
    found = []
    for path in sorted(BACKEND_SOURCE.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "root_validator" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if not (isinstance(target, ast.Name) and target.id == "root_validator"):
                    continue
                if isinstance(decorator, ast.Call) and _keyword(decorator, "pre") is True:
                    continue
                checked += 1
                if isinstance(decorator, ast.Call) and _keyword(decorator, "skip_on_failure") is True:
                    continue
                found.append(f"{path.relative_to(BACKEND_SOURCE)}:{decorator.lineno} {node.name}")
    return checked, found


def _errors(model, body):
    with pytest.raises(ValidationError) as exc:
        model(**body)
    return exc.value.errors()


@pytest.mark.unit
class TestEveryPostRootValidatorSkipsOnFailure:
    def test_no_post_root_validator_runs_after_a_field_failed(self):
        _, offenders = _scan_root_validators()
        assert offenders == [], (
            "Declare these post root validators as @root_validator(skip_on_failure=True) so a field "
            "that failed is not reported a second time as missing:\n" + "\n".join(offenders)
        )

    def test_the_guard_sees_the_models(self):
        # Positive control: an empty offender list above means every post root validator was
        # checked, not that the scan found no source. The backend declares well over 100.
        checked, _ = _scan_root_validators()
        assert checked > 100


@pytest.mark.unit
class TestFieldErrorsAreReportedOnce:
    @pytest.mark.parametrize(
        "model",
        [CreateDatabaseMetadataRequestModel, CreateAssetMetadataRequestModel],
        ids=["database-metadata", "asset-metadata"],
    )
    def test_an_invalid_metadata_item_is_not_also_reported_as_an_empty_list(self, model):
        errors = _errors(
            model, {"metadata": [{"metadataKey": "k1", "metadataValue": "v", "metadataValueType": "bogus"}]}
        )

        assert [error["loc"] for error in errors] == [("metadata", 0, "metadataValueType")]
        assert not any("at least 1 item" in error["msg"] for error in errors)

    def test_a_too_short_user_id_is_one_error_on_the_user_id(self):
        errors = _errors(CreateCognitoUserRequestModel, {"userId": "ab", "email": "user@example.com"})

        assert [error["loc"] for error in errors] == [("userId",)]

    def test_a_too_long_asset_id_is_one_error_on_the_asset_id(self):
        errors = _errors(
            CreateAssetLinkRequestModel,
            {
                "fromAssetId": "a" * 300,
                "fromAssetDatabaseId": "db-one",
                "toAssetId": "x-two",
                "toAssetDatabaseId": "db-one",
                "relationshipType": "related",
            },
        )

        assert [error["loc"] for error in errors] == [("fromAssetId",)]
        assert "required" not in errors[0]["msg"]

    def test_an_invalid_pipeline_entry_is_not_also_reported_as_no_pipelines(self):
        errors = _errors(
            CreateWorkflowRequestModel,
            {
                "databaseId": "GLOBAL",
                "workflowName": "A workflow",
                "specifiedPipelines": [{"pipelineId": "p1", "pipelineDatabaseId": "GLOBAL"}],
            },
        )

        assert [error["loc"] for error in errors] == [("specifiedPipelines", 0, "__root__")]
        assert not any("At least one pipeline" in error["msg"] for error in errors)


@pytest.mark.unit
class TestRootChecksStillRun:
    def test_a_valid_user_passes(self):
        assert CreateCognitoUserRequestModel(userId="user-one", email="user@example.com").userId == "user-one"

    def test_an_empty_metadata_list_is_still_refused_by_the_root_check(self):
        errors = _errors(CreateDatabaseMetadataRequestModel, {"metadata": []})

        assert any("at least 1 item" in error["msg"] for error in errors)

    def test_a_root_level_rule_still_refuses_a_valid_shaped_user_id(self):
        # Every field passes its declared bounds; the root validator's own identity rule decides.
        errors = _errors(CreateCognitoUserRequestModel, {"userId": "bad user id!", "email": "user@example.com"})

        assert [error["loc"] for error in errors] == [("__root__",)]
