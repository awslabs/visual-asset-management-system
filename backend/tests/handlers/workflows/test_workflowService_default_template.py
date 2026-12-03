# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow save checks each step's `defaultTemplateId` against the pipeline's templates (#1411).

Create refuses an unknown template with a 400. An update refuses a reference that is new or changed,
and only warns about an unchanged reference that has since gone stale (the template was deleted), so
a rename still saves. A step with no `defaultTemplateId` reads no template row at all.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.workflows.workflowService import lambda_handler

MOD = "backend.backend.handlers.workflows.workflowService"
PIPELINE_REC = {"databaseId": "db1", "pipelineId": "pipe1", "pipelineName": "P",
                "enabled": True, "archived": False, "systemConfig": {}}
PATH = {"databaseId": "db1", "workflowId": "wflow1"}


def _event(method, path, path_params, body):
    return {"requestContext": {"http": {"method": method, "path": path}}, "pathParameters": path_params,
            "queryStringParameters": None, "headers": {"authorization": "Bearer t"}, "body": json.dumps(body)}


def _enforcer():
    inst = MagicMock()
    inst.enforceAPI.return_value = True
    inst.enforce.return_value = True
    return inst


def _real_to_update_expr(record, op="SET"):
    keys = record.keys()
    names = ["#u{n}".format(n=x) for x in range(len(keys))]
    values = [":u{n}".format(n=x) for x in range(len(keys))]
    return ({k: key for k, key in zip(names, keys)}, {v1: record[v] for v, v1 in zip(keys, values)},
            "{op} ".format(op=op) + ", ".join("{f} = {v}".format(f=f, v=v) for f, v in zip(names, values)))


@pytest.fixture(autouse=True)
def _env():
    triggers = MagicMock()
    triggers.query.return_value = {"Items": []}
    with patch(f"{MOD}.to_update_expr", _real_to_update_expr), \
            patch(f"{MOD}._triggers_table", return_value=triggers), \
            patch(f"{MOD}.request_to_claims", return_value={"tokens": ["user1"]}), \
            patch(f"{MOD}.CasbinEnforcer", return_value=_enforcer()), \
            patch(f"{MOD}._get_pipeline_record", return_value=PIPELINE_REC), \
            patch(f"{MOD}.workflowAsl") as asl:
        asl.ASL_SCHEMA_VERSION = 6
        asl.deploy_state_machine.return_value = ("", [], "")
        yield


def _templates(existing):
    """A templates table whose get_item answers a row for the template ids in `existing`."""
    table = MagicMock()
    table.get_item.side_effect = lambda Key: (
        {"Item": {"templateId": Key["templateId"]}} if Key["templateId"] in existing else {})
    return table


def _create(template_id, existing):
    wf = MagicMock()
    wf.get_item.return_value = {}
    body = {"databaseId": "db1", "workflowName": "WF", "category": "c",
            "specifiedPipelines": [{"pipelineId": "pipe1", "defaultTemplateId": template_id}]}
    with patch(f"{MOD}._workflow_table", return_value=wf), \
            patch(f"{MOD}._templates_table", return_value=_templates(existing)) as templates:
        response = lambda_handler(_event("POST", "/database/db1/workflows", {"databaseId": "db1"}, body),
                                  MagicMock())
    return response, wf, templates


def _update(stored_template_id, new_template_id, existing):
    wf = MagicMock()
    wf.get_item.return_value = {"Item": {
        "databaseId": "db1", "workflowId": "wflow1", "enabled": True, "systemConfig": {},
        "specifiedPipelines": [{"pipelineDatabaseId": "db1", "pipelineId": "pipe1",
                                "pipelineDatabaseId:pipelineId": "db1:pipe1", "jobName": "j",
                                "defaultTemplateId": stored_template_id}]}}
    body = {"specifiedPipelines": [{"pipelineId": "pipe1", "defaultTemplateId": new_template_id}]}
    with patch(f"{MOD}._workflow_table", return_value=wf), \
            patch(f"{MOD}._templates_table", return_value=_templates(existing)):
        response = lambda_handler(_event("PUT", "/database/db1/workflows/wflow1", PATH, body), MagicMock())
    return response, wf


@pytest.mark.unit
class TestCreate:
    def test_an_unknown_default_template_is_refused_and_nothing_is_written(self):
        response, wf, _ = _create("nope", existing={"real"})
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["message"] == (
            "The default template 'nope' was not found for pipeline 'db1:pipe1'.")
        wf.put_item.assert_not_called()

    def test_a_known_default_template_saves_with_no_warning(self):
        response, wf, _ = _create("real", existing={"real"})
        assert response["statusCode"] == 200
        assert not json.loads(response["body"])["message"].get("warnings")
        assert wf.put_item.call_args.kwargs["Item"]["specifiedPipelines"][0]["defaultTemplateId"] == "real"

    def test_a_step_without_a_default_template_reads_no_template_row(self):
        response, _wf, templates = _create("", existing=set())
        assert response["statusCode"] == 200
        assert templates.return_value.get_item.call_count == 0


@pytest.mark.unit
class TestUpdate:
    def test_changing_to_an_unknown_template_is_refused(self):
        response, wf = _update("real", "nope", existing={"real"})
        assert response["statusCode"] == 400
        assert "template 'nope' was not found for pipeline 'db1:pipe1'" in json.loads(response["body"])["message"]
        wf.update_item.assert_not_called()

    def test_an_unchanged_stale_template_saves_with_a_warning(self):
        # The template was deleted after the workflow named it; resaving the same reference must work.
        response, wf = _update("gone", "gone", existing=set())
        assert response["statusCode"] == 200
        warnings = json.loads(response["body"])["message"]["warnings"]
        assert any("template 'gone' was not found for pipeline 'db1:pipe1'" in w for w in warnings)
        wf.update_item.assert_called_once()

    def test_an_unchanged_existing_template_has_no_warning(self):
        response, _wf = _update("real", "real", existing={"real"})
        assert response["statusCode"] == 200
        assert not json.loads(response["body"])["message"].get("warnings")

    def test_clearing_the_default_template_is_allowed(self):
        response, _wf = _update("gone", "", existing=set())
        assert response["statusCode"] == 200
