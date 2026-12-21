# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A trigger save checks each default template it names against the pipeline's templates (#1411, trigger half).

A new or changed entry naming a template the pipeline does not have is refused with a 400. An entry the
stored trigger already holds, whose template was deleted since, saves with a warning. The check runs after
the scope check, so a caller who may not read the pipeline gets the scope answer whether or not the
template exists.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.tests.handlers.workflows.test_workflowTriggerService import (
    BASE, MOD, TPARAMS, WF_ITEM, _enforcer, _event, _stub_lookup_tables, lambda_handler)  # noqa: F401

BODY = {"inputFileFilters": {"allow": ["*.glb"], "exclude": []},
        "defaultTemplateIds": {"db1:pipe1": "tmpl1"}}


def _put(existing_templates, stored_trigger=None, body=BODY, scope_error=None):
    triggers = MagicMock()
    triggers.get_item.return_value = {"Item": stored_trigger} if stored_trigger else {}
    templates = MagicMock()
    templates.get_item.side_effect = lambda Key: (
        {"Item": dict(Key)} if Key["templateId"] in existing_templates else {})
    with patch(f"{MOD}._templates_table", return_value=templates), \
            patch(f"{MOD}._load_template_tag_schema_fields", return_value=None), \
            patch(f"{MOD}._triggers_table", return_value=triggers), \
            patch(f"{MOD}._enforce_parent_workflow", return_value=(True, WF_ITEM)), \
            patch(f"{MOD}._authorize_referenced_templates", return_value=scope_error), \
            patch(f"{MOD}.request_to_claims", return_value={"tokens": ["u"]}), \
            patch(f"{MOD}.CasbinEnforcer", return_value=_enforcer()):
        response = lambda_handler(_event("PUT", BASE + "/fileUpload", TPARAMS, body), MagicMock())
    return response, triggers, templates


def _stored(template_id):
    return {"workflowDatabaseId:workflowId": "db1:wflow1", "triggerType": "fileUpload", "enabled": True,
            "dateCreated": "2026-01-01T00:00:00Z",
            "triggerConfig": {"defaultTemplateIds": {"db1:pipe1": template_id}}}


@pytest.mark.unit
class TestUnknownDefaultTemplate:
    def test_a_new_unknown_template_is_refused_and_nothing_is_written(self):
        response, triggers, _ = _put(existing_templates={"other"})
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["message"] == (
            "The default template 'tmpl1' was not found for pipeline 'db1:pipe1'.")
        triggers.put_item.assert_not_called()

    def test_a_changed_entry_naming_an_unknown_template_is_refused(self):
        response, triggers, _ = _put(existing_templates={"old"}, stored_trigger=_stored("old"))
        assert response["statusCode"] == 400
        triggers.put_item.assert_not_called()

    def test_an_unchanged_stale_entry_saves_with_a_warning(self):
        response, triggers, _ = _put(existing_templates=set(), stored_trigger=_stored("tmpl1"))
        assert response["statusCode"] == 200
        warnings = json.loads(response["body"])["message"]["warnings"]
        assert len(warnings) == 1 and "template 'tmpl1' was not found for pipeline 'db1:pipe1'" in warnings[0]
        triggers.put_item.assert_called_once()

    def test_a_known_template_saves_with_no_warnings(self):
        response, triggers, templates = _put(existing_templates={"tmpl1"})
        assert response["statusCode"] == 200
        assert "warnings" not in json.loads(response["body"])["message"]
        templates.get_item.assert_called_once()

    def test_no_default_templates_reads_no_template_row(self):
        response, _triggers, templates = _put(existing_templates=set(), body={"inputFileFilters": BODY["inputFileFilters"]})
        assert response["statusCode"] == 200
        templates.get_item.assert_not_called()

    def test_a_caller_the_scope_check_refuses_never_reaches_the_template_read(self):
        # The same answer whether or not the template exists: the scope refusal comes first.
        refusal = {"statusCode": 403, "body": json.dumps({"message": "Not Authorized"})}
        for existing in (set(), {"tmpl1"}):
            response, triggers, templates = _put(existing_templates=existing, scope_error=refusal)
            assert response["statusCode"] == 403
            templates.get_item.assert_not_called()
            triggers.put_item.assert_not_called()
