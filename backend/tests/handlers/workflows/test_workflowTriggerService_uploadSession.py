# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Saving an uploadSession trigger (#2933): its config, its validation and the overlap warning.

An uploadSession trigger fires once when a resumable upload session ends. It shares the trigger routes, the
default-template rules and the by-type index with the fileUpload trigger, and adds session-level filters
to its config. A workflow that also carries an enabled fileUpload trigger would run on a session's files
twice, so a save of either kind warns about the other."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.workflows.workflowTriggerService import (
    OVERLAPPING_FILE_UPLOAD_TRIGGER_WARNING,
    OVERLAPPING_UPLOAD_SESSION_TRIGGER_WARNING,
    lambda_handler,
)
from backend.backend.models import workflows as wf_models

MOD = "backend.backend.handlers.workflows.workflowTriggerService"
SESSION_PATH = {"databaseId": "db1", "workflowId": "wflow1", "triggerType": "uploadSession"}
FILE_PATH = {"databaseId": "db1", "workflowId": "wflow1", "triggerType": "fileUpload"}


def _event(method, path_params, body=None):
    return {
        "requestContext": {"http": {"method": method, "path": "/database/db1/workflows/wflow1/triggers/x"}},
        "pathParameters": path_params,
        "queryStringParameters": None,
        "headers": {"authorization": "Bearer test-token"},
        "body": json.dumps(body) if body is not None else None,
    }


def _enforcer():
    inst = MagicMock()
    inst.enforceAPI.return_value = True
    inst.enforce.return_value = True
    return inst


def _row(trigger_type, enabled=True):
    return {"triggerType": trigger_type, "triggerBaseType": trigger_type, "enabled": enabled,
            "triggerConfig": {"defaultTemplateIds": {}}}


def _put(params, body, others=(), existing=None):
    """PUT a trigger; `others` are the rows `_same_type_triggers` returns for the OTHER kind of trigger."""
    with patch(f"{MOD}._enforce_parent_workflow") as parent, patch(f"{MOD}.request_to_claims") as claims, \
         patch(f"{MOD}.CasbinEnforcer") as enforcer:
        claims.return_value = {"tokens": ["u"]}
        enforcer.return_value = _enforcer()
        parent.return_value = (True, {"databaseId": "db1", "workflowId": "wflow1", "systemConfig": {},
                                      "specifiedPipelines": []})
        table = MagicMock()
        with patch(f"{MOD}._same_type_triggers",
                   side_effect=lambda database, workflow, base: list(others) if base != params["triggerType"]
                   else []), \
             patch(f"{MOD}.get_trigger", return_value=existing), \
             patch(f"{MOD}._triggers_table", return_value=table), \
             patch(f"{MOD}.validate_trigger_default_templates", return_value=[]), \
             patch(f"{MOD}.log_actions"):
            response = lambda_handler(_event("PUT", params, body), MagicMock())
        return response, table.put_item.call_args


def _stored(call):
    return call.kwargs["Item"] if call.kwargs else call.args[0]


@pytest.fixture(autouse=True)
def _sessions_on(monkeypatch):
    """The trigger can be saved only on a deployment with upload sessions (the function's UPLOAD_SESSIONS_ENABLED)."""
    monkeypatch.setenv("UPLOAD_SESSIONS_ENABLED", "true")


@pytest.mark.unit
class TestRefusedWhileSessionsAreOff:
    @pytest.fixture(autouse=True)
    def _sessions_off(self, monkeypatch):
        monkeypatch.delenv("UPLOAD_SESSIONS_ENABLED", raising=False)

    def test_an_upload_session_trigger_is_not_saved(self):
        response, call = _put(SESSION_PATH, {})
        assert response["statusCode"] == 400
        assert "app.uploadSessions.enabled" in response["body"]
        assert call is None

    def test_a_file_upload_trigger_is_still_saved(self):
        response, call = _put(FILE_PATH, {})
        assert response["statusCode"] == 200, response["body"]
        assert call is not None


@pytest.mark.unit
class TestSaveConfig:
    def test_the_session_fields_are_stored_in_the_trigger_config(self):
        response, call = _put(SESSION_PATH, {
            "inputFileFilters": {"allow": ["*.glb"], "exclude": []}, "fileMatchMode": "all",
            "outcome": "completedWithSkips", "assetNamePattern": "Chair*", "minFiles": 2, "maxFiles": 50,
            "minTotalBytes": 1, "maxTotalBytes": 1000000})
        assert response["statusCode"] == 200, response["body"]
        item = _stored(call)
        assert item["triggerBaseType"] == "uploadSession" and item["triggerType"] == "uploadSession"
        config = item["triggerConfig"]
        assert config["fileMatchMode"] == "all" and config["outcome"] == "completedWithSkips"
        assert config["assetNamePattern"] == "Chair*"
        assert (config["minFiles"], config["maxFiles"], config["minTotalBytes"], config["maxTotalBytes"]) == (
            2, 50, 1, 1000000)
        assert config["inputFileFilters"] == {"allow": ["*.glb"], "exclude": []}

    def test_a_save_that_names_none_of_them_stores_the_defaults(self):
        response, call = _put(SESSION_PATH, {})
        assert response["statusCode"] == 200, response["body"]
        config = _stored(call)["triggerConfig"]
        assert config["fileMatchMode"] == "any" and config["outcome"] == "any"
        assert not {"assetNamePattern", "minFiles", "maxFiles", "minTotalBytes", "maxTotalBytes"} & set(config)

    def test_a_save_replaces_the_session_fields_as_a_whole(self):
        existing = {"triggerType": "uploadSession", "dateCreated": "2026-01-01T00:00:00Z",
                    "triggerConfig": {"maxFiles": 5, "outcome": "completed", "excludeAssetCapabilities": ["noRun"]}}
        response, call = _put(SESSION_PATH, {}, existing=existing)
        config = _stored(call)["triggerConfig"]
        assert "maxFiles" not in config and config["outcome"] == "any"
        # The exclusion list keeps the fileUpload rule: absent keeps the stored list.
        assert config["excludeAssetCapabilities"] == ["noRun"]

    def test_a_fileupload_save_ignores_the_session_fields(self):
        response, call = _put(FILE_PATH, {"outcome": "completed", "maxFiles": 3})
        assert response["statusCode"] == 200, response["body"]
        assert set(_stored(call)["triggerConfig"]) == {"inputFileFilters", "defaultTemplateIds"}

    @pytest.mark.parametrize("body", [
        {"fileMatchMode": "some"}, {"outcome": "failed"}, {"assetNamePattern": "a/b"},
        {"assetNamePattern": "(chair|table)"}, {"minFiles": -1}, {"minFiles": 5, "maxFiles": 4},
        {"minTotalBytes": 10, "maxTotalBytes": 9}, {"maxTotalBytes": 2 ** 60}])
    def test_a_bad_session_field_is_refused(self, body):
        response, call = _put(SESSION_PATH, body)
        assert response["statusCode"] == 400
        assert call is None

    def test_the_trigger_type_is_listed_as_supported(self):
        response, _ = _put({**SESSION_PATH, "triggerType": "somethingElse"}, {})
        assert response["statusCode"] == 400
        assert "uploadSession" in response["body"]

    def test_the_request_model_validates_without_a_handler(self):
        with pytest.raises(ValueError):
            wf_models.SetTriggerRequestModel(minFiles=3, maxFiles=2)
        assert wf_models.SetTriggerRequestModel(outcome="completed", fileMatchMode="any").outcome == "completed"


@pytest.mark.unit
class TestOverlapWarning:
    def test_a_session_trigger_warns_when_an_enabled_fileupload_trigger_exists(self):
        response, _ = _put(SESSION_PATH, {}, others=[_row("fileUpload")])
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["message"]["warnings"] == [OVERLAPPING_FILE_UPLOAD_TRIGGER_WARNING]

    def test_a_fileupload_trigger_warns_when_an_enabled_session_trigger_exists(self):
        response, _ = _put(FILE_PATH, {}, others=[_row("uploadSession")])
        assert json.loads(response["body"])["message"]["warnings"] == [OVERLAPPING_UPLOAD_SESSION_TRIGGER_WARNING]

    def test_a_disabled_other_trigger_does_not_warn(self):
        response, _ = _put(SESSION_PATH, {}, others=[_row("fileUpload", enabled=False)])
        assert "warnings" not in json.loads(response["body"])["message"]

    def test_a_disabled_trigger_being_saved_does_not_warn(self):
        response, _ = _put(SESSION_PATH, {"enabled": False}, others=[_row("fileUpload")])
        assert "warnings" not in json.loads(response["body"])["message"]

    def test_no_other_trigger_means_no_warning(self):
        response, _ = _put(SESSION_PATH, {})
        assert "warnings" not in json.loads(response["body"])["message"]

    def test_an_unreadable_trigger_list_never_fails_the_save(self):
        with patch(f"{MOD}._same_type_triggers", side_effect=RuntimeError("throttled")):
            from backend.backend.handlers.workflows import workflowTriggerService as service
            assert service._overlapping_trigger_warning("db1", "wflow1", "uploadSession", {"enabled": True}) == ""
