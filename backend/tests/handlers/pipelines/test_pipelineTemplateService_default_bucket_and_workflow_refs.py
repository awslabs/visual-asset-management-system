# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""pipelineTemplateService: an unresolvable default bucket answers 400 (#1926), and a template delete warns
about workflow steps that name the template as their default (N1 of #1411)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.pipelines import pipelineTemplateService as pts
from backend.backend.handlers.pipelines.pipelineTemplateService import lambda_handler
from backend.tests.handlers.pipelines.test_pipelineTemplateService import (
    BASE_PARAMS, BASE_PATH, MOD, PIPELINE_ITEM, _enforcer, _event)

DEFAULT_BUCKET_NOT_FOUND = pts.DefaultBucketNotFoundError
UNRESOLVED = pts.DEFAULT_BUCKET_UNRESOLVED_MESSAGE
TEMPLATE_PATH = BASE_PATH + "/tmpl1"
TEMPLATE_PARAMS = dict(BASE_PARAMS, templateId="tmpl1")


@pytest.mark.unit
class TestUnresolvableDefaultBucket:
    @pytest.mark.parametrize("error_name", ["DefaultBucketNotFoundError", "DefaultBucketAmbiguousError"])
    @patch(f"{MOD}._enforce_parent_pipeline")
    @patch(f"{MOD}.request_to_claims")
    @patch(f"{MOD}.CasbinEnforcer")
    def test_template_create_answers_400_with_the_reason(self, mock_enforcer, mock_claims, mock_parent,
                                                         error_name):
        mock_claims.return_value = {"tokens": ["u"]}
        mock_enforcer.return_value = _enforcer()
        mock_parent.return_value = (True, PIPELINE_ITEM)
        error = getattr(pts, "DefaultBucketNotFoundError") if error_name == "DefaultBucketNotFoundError" \
            else pts.resolve_default_bucket.__globals__["DefaultBucketAmbiguousError"]
        body = {"templateId": "tmpl1", "templateName": "T", "configBody": "{}", "configFormat": "json"}
        with patch(f"{MOD}.create_template", side_effect=error("no default")):
            resp = lambda_handler(_event("POST", BASE_PATH, BASE_PARAMS, body), MagicMock())
        assert resp["statusCode"] == 400
        assert json.loads(resp["body"])["message"] == UNRESOLVED


@pytest.mark.unit
class TestDeleteWarnsAboutWorkflowSteps:
    ROW = {"pipelineDatabaseId:pipelineId": "db1:pipe1", "templateId": "tmpl1"}

    @staticmethod
    def _workflows(*specified_pipeline_lists):
        table = MagicMock()
        table.scan.return_value = {"Items": [
            {"databaseId": "wfdb", "workflowId": f"wf{i}", "specifiedPipelines": refs}
            for i, refs in enumerate(specified_pipeline_lists)]}
        return table

    def _delete(self, workflows_table):
        templates = MagicMock()
        with patch(f"{MOD}._get_template_row", return_value=dict(self.ROW)), \
                patch(f"{MOD}._templates_table", return_value=templates), \
                patch(f"{MOD}._workflow_table", return_value=workflows_table), \
                patch(f"{MOD}._triggers_table",
                      return_value=MagicMock(query=MagicMock(return_value={"Items": []}))), \
                patch(f"{MOD}._tag_schema_table",
                      return_value=MagicMock(query=MagicMock(return_value={"Items": []}))):
            resp = lambda_handler(_event("DELETE", TEMPLATE_PATH, TEMPLATE_PARAMS), MagicMock())
        return resp, templates

    @patch(f"{MOD}._enforce_parent_pipeline")
    @patch(f"{MOD}.request_to_claims")
    @patch(f"{MOD}.CasbinEnforcer")
    def test_a_workflow_step_that_names_the_template_is_reported_and_the_delete_goes_on(
            self, mock_enforcer, mock_claims, mock_parent):
        mock_claims.return_value = {"tokens": ["u"]}
        mock_enforcer.return_value = _enforcer()
        mock_parent.return_value = (True, PIPELINE_ITEM)
        uses = [{"pipelineDatabaseId:pipelineId": "db1:pipe1", "defaultTemplateId": "tmpl1"}]
        other_template = [{"pipelineDatabaseId:pipelineId": "db1:pipe1", "defaultTemplateId": "other"}]
        other_pipeline = [{"pipelineDatabaseId:pipelineId": "db1:pipeX", "defaultTemplateId": "tmpl1"}]
        resp, templates = self._delete(self._workflows(uses, other_template, other_pipeline))
        assert resp["statusCode"] == 200
        templates.delete_item.assert_called_once()
        body = json.loads(resp["body"])
        assert len(body["warnings"]) == 1
        assert "'wfdb:wf0'" in body["warnings"][0]
        assert "wf1" not in body["warnings"][0] and "wf2" not in body["warnings"][0]

    @patch(f"{MOD}._enforce_parent_pipeline")
    @patch(f"{MOD}.request_to_claims")
    @patch(f"{MOD}.CasbinEnforcer")
    def test_no_workflow_reference_leaves_the_response_unchanged(self, mock_enforcer, mock_claims, mock_parent):
        mock_claims.return_value = {"tokens": ["u"]}
        mock_enforcer.return_value = _enforcer()
        mock_parent.return_value = (True, PIPELINE_ITEM)
        resp, _templates = self._delete(self._workflows([{"pipelineDatabaseId:pipelineId": "db1:pipe1",
                                                          "defaultTemplateId": ""}]))
        assert resp["statusCode"] == 200
        assert "warnings" not in json.loads(resp["body"])

    def test_a_walk_that_fails_reports_nothing_and_never_blocks_the_delete(self):
        table = MagicMock()
        table.scan.side_effect = RuntimeError("throttled")
        refs, complete = pts.workflows_referencing_template(table, "db1", "pipe1", "tmpl1")
        assert refs == [] and complete is False
