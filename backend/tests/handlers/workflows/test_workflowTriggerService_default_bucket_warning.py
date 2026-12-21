# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A trigger save that cannot run the headless-template check because the default bucket cannot be
resolved still saves, and says which template was not checked (#1926)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.workflows import workflowTriggerService as wts
from backend.tests.handlers.workflows.test_workflowTriggerService import (
    BASE, MOD, TPARAMS, WF_ITEM, _enforcer, _event, _stub_lookup_tables, lambda_handler)  # noqa: F401

BODY = {"inputFileFilters": {"allow": ["*.glb"], "exclude": []},
        "defaultTemplateIds": {"db1:pipe1": "tmpl1"}}


def _put(load_side_effect=None, load_return=None):
    table = MagicMock()
    table.get_item.return_value = {}
    with patch(f"{MOD}._load_template_tag_schema_fields", side_effect=load_side_effect,
               return_value=load_return), \
            patch(f"{MOD}._triggers_table", return_value=table), \
            patch(f"{MOD}._enforce_parent_workflow", return_value=(True, WF_ITEM)), \
            patch(f"{MOD}.request_to_claims", return_value={"tokens": ["u"]}), \
            patch(f"{MOD}.CasbinEnforcer", return_value=_enforcer()):
        response = lambda_handler(_event("PUT", BASE + "/fileUpload", TPARAMS, BODY), MagicMock())
    return response, table


@pytest.mark.unit
class TestTriggerSaveWithAnUnresolvableDefaultBucket:
    def test_the_save_succeeds_and_names_the_template_it_did_not_check(self):
        response, table = _put(load_side_effect=wts.DefaultBucketNotFoundError("none"))
        assert response["statusCode"] == 200
        table.put_item.assert_called_once()
        message = json.loads(response["body"])["message"]
        assert len(message["warnings"]) == 1
        assert "'db1:pipe1:tmpl1'" in message["warnings"][0]
        assert "default bucket could not be resolved" in message["warnings"][0]

    def test_a_save_whose_check_ran_carries_no_warnings_key(self):
        response, _table = _put(load_return=None)
        assert response["statusCode"] == 200
        assert "warnings" not in json.loads(response["body"])["message"]

    def test_the_loader_raises_an_unresolvable_bucket_and_swallows_other_errors(self):
        row = {"bodyStorage": "s3", "fieldsS3Key": "k"}
        tag_table = MagicMock()
        tag_table.query.return_value = {"Items": [row]}
        with patch(f"{MOD}._tag_schema_table", return_value=tag_table), \
                patch(f"{MOD}.resolve_default_bucket", side_effect=wts.DefaultBucketNotFoundError("none")):
            with pytest.raises(wts.DefaultBucketNotFoundError):
                wts._load_template_tag_schema_fields("db1", "pipe1", "tmpl1")
        with patch(f"{MOD}._tag_schema_table", return_value=tag_table), \
                patch(f"{MOD}.resolve_default_bucket", side_effect=RuntimeError("boom")):
            assert wts._load_template_tag_schema_fields("db1", "pipe1", "tmpl1") is None
