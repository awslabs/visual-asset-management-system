# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""complianceSchemaService: route dispatch, both authorization tiers, input validation, and the
schema registry's write semantics (new version per write; DELETE refuses a schema a live database
or asset is bound to and removes every version of an unbound one). A deleted database's row and
records (`<databaseId>#deleted`) do not keep a schema bound (#2216)."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.compliance import _cdkTables
from backend.tests.handlers.compliance._harness import (
    RULES_SCHEMA_BODY, SCHEMA, USER, body_of, claims_for, enforcer, put_items, rest_event,
    schema_row,
)
from common.compliance import databaseRetirement as retirement
from common.compliance.auditRecord import build_audit_item
from handlers.compliance import complianceSchemaService as svc

MOD = "handlers.compliance.complianceSchemaService"


def _tables(schema_rows=None, bound=False, database_exists=True):
    """Mock tables: the schema table serves `schema_rows` to both the version query and the GSI /
    scan listings; the asset-state GSI and the database scan answer the DELETE binding check."""
    schema_table = MagicMock(name="schema_table")
    schema_table.query.return_value = {"Items": list(schema_rows or [])}
    schema_table.scan.return_value = {"Items": list(schema_rows or [])}
    state_table = MagicMock(name="asset_state_table")
    state_table.query.return_value = {"Items": [{"assetId": "a"}] if bound else []}
    database_table = MagicMock(name="database_table")
    database_table.scan.return_value = {"Items": []}
    database_table.get_item.return_value = {"Item": {"databaseId": "db1"}} if database_exists else {}
    audit_table = MagicMock(name="audit_table")
    return schema_table, state_table, database_table, audit_table


def _run(event, tokens=(USER,), api=True, obj=True, **table_kwargs):
    schema_table, state_table, database_table, audit_table = _tables(**table_kwargs)
    with patch(f"{MOD}.request_to_claims", claims_for(*tokens)), \
            patch(f"{MOD}.CasbinEnforcer", return_value=enforcer(api=api, obj=obj)), \
            patch(f"{MOD}.may_run_workflow", return_value=True), \
            patch(f"{MOD}._rule_uses_system_record", return_value=False), \
            patch(f"{MOD}.schema_table", schema_table), \
            patch(f"{MOD}.asset_state_table", state_table), \
            patch(f"{MOD}.database_table", database_table), \
            patch(f"{MOD}.audit_table", audit_table):
        response = svc.lambda_handler(event, MagicMock())
    return response, {"schema": schema_table, "state": state_table,
                      "database": database_table, "audit": audit_table}


@pytest.mark.unit
class TestRouteDispatch:
    """Each of the five method+path pairs reaches its operation; anything else is refused."""

    def test_get_collection_lists_schemas_with_null_rest_params(self):
        """The listing reads the latest-version index, never the table's earlier versions; a
        second marked row of a name (a backfill racing a save) gives way to the higher version."""
        response, tables = _run(rest_event("GET", "/compliance/schemas"),
                                schema_rows=[schema_row(version=1), schema_row(version=2)])
        assert response["statusCode"] == 200
        schemas = body_of(response)["schemas"]
        assert [s["schemaName"] for s in schemas] == [SCHEMA]
        assert schemas[0]["version"] == 2
        assert {c.kwargs["IndexName"] for c in tables["schema"].query.call_args_list} == {
            "LatestVersionIndex"}
        tables["schema"].scan.assert_not_called()

    def test_get_collection_with_database_filter_lists_global_and_that_databases_schemas(self):
        response, tables = _run(
            rest_event("GET", "/compliance/schemas", query_params={"databaseId": "db1"}),
            schema_rows=[schema_row("global-one"), schema_row("db1-one", database_id="db1"),
                         schema_row("db2-one", database_id="db2")])
        assert response["statusCode"] == 200
        assert [s["schemaName"] for s in body_of(response)["schemas"]] == ["global-one", "db1-one"]
        assert {c.kwargs["IndexName"] for c in tables["schema"].query.call_args_list} == {
            "LatestVersionIndex"}

    def test_post_collection_registers_a_schema(self):
        response, tables = _run(
            rest_event("POST", "/compliance/schemas",
                       body={"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY}))
        assert response["statusCode"] == 200, response
        assert body_of(response)["internalVersion"] == 1
        written = put_items(tables["schema"])[0]
        assert written["schemaName"] == SCHEMA
        assert written["databaseId"] == "GLOBAL"
        assert written["registeredBy"] == USER
        assert json.loads(written["schemaBody"]) == RULES_SCHEMA_BODY

    def test_get_by_name_returns_the_latest_version(self):
        response, _ = _run(
            rest_event("GET", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
            schema_rows=[schema_row(version=3)])
        assert response["statusCode"] == 200
        assert body_of(response)["version"] == 3
        assert body_of(response)["schemaBody"] == RULES_SCHEMA_BODY
        assert body_of(response)["schemaFormat"] == "vams-rules-v1"

    def test_a_legacy_row_is_listed_and_fetched_with_its_format(self):
        """A stored JSON-Schema body is reported as `legacy` at the top level of the record (its
        body is returned as stored), so an operator can find and delete it."""
        legacy = schema_row(schema_name="old-json", body={"type": "object", "properties": {}})
        response, _ = _run(rest_event("GET", "/compliance/schemas"),
                           schema_rows=[schema_row(), legacy])
        formats = {s["schemaName"]: s["schemaFormat"] for s in body_of(response)["schemas"]}
        assert formats == {SCHEMA: "vams-rules-v1", "old-json": "legacy"}
        response, _ = _run(
            rest_event("GET", "/compliance/schemas/old-json", {"schemaName": "old-json"}),
            schema_rows=[legacy])
        body = body_of(response)
        assert body["schemaFormat"] == "legacy"
        assert body["schemaBody"] == {"type": "object", "properties": {}}

    def test_a_row_whose_body_is_not_json_is_legacy_and_returned_as_stored(self):
        row = dict(schema_row(), schemaBody="not json")
        normalized = svc.normalize_schema_item(row)
        assert normalized["schemaFormat"] == "legacy"
        assert normalized["schemaBody"] == "not json"
        assert svc.engine.SCHEMA_FORMAT_LEGACY == "legacy"

    def test_put_by_name_writes_the_next_version(self):
        response, tables = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"description": "updated"}),
            schema_rows=[schema_row(version=2)])
        assert response["statusCode"] == 200, response
        assert body_of(response)["internalVersion"] == 3
        assert put_items(tables["schema"])[0]["description"] == "updated"

    def test_delete_by_name_reaches_delete(self):
        response, _ = _run(
            rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
            schema_rows=[schema_row()])
        assert response["statusCode"] == 200
        assert body_of(response)["versionsDeleted"] == 1

    @pytest.mark.parametrize("method,path", [
        ("PATCH", "/compliance/schemas"),
        ("GET", "/compliance/schemas/x/versions"),
        ("POST", f"/compliance/schemas/{SCHEMA}"),
        ("DELETE", "/compliance/schemas"),
        ("PUT", "/compliance/schemas"),
    ])
    def test_an_unknown_method_or_path_is_refused(self, method, path):
        response, _ = _run(rest_event(method, path))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Method not allowed"


@pytest.mark.unit
class TestAuthorization:

    @pytest.mark.parametrize("tokens", [(), (USER,)], ids=["empty-tokens", "api-denied"])
    def test_tier_one_denies_before_any_read(self, tokens):
        response, tables = _run(rest_event("GET", "/compliance/schemas"), tokens=tokens,
                                api=False, schema_rows=[schema_row()])
        assert response["statusCode"] == 403
        tables["schema"].scan.assert_not_called()
        tables["schema"].query.assert_not_called()

    def test_tier_one_with_empty_tokens_denies_even_when_the_api_check_would_pass(self):
        response, tables = _run(rest_event("GET", "/compliance/schemas"), tokens=(), api=True)
        assert response["statusCode"] == 403
        tables["schema"].scan.assert_not_called()

    @pytest.mark.parametrize("method,body", [
        ("GET", None), ("PUT", {"description": "x"}), ("DELETE", None),
    ])
    def test_tier_two_denial_on_a_single_schema(self, method, body):
        response, tables = _run(
            rest_event(method, f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}, body=body),
            obj=False, schema_rows=[schema_row()])
        assert response["statusCode"] == 403
        tables["schema"].put_item.assert_not_called()
        tables["schema"].batch_writer.assert_not_called()

    def test_tier_two_object_carries_the_schema_name_and_action(self):
        instance = enforcer()
        schema_table, state_table, database_table, audit_table = _tables([schema_row()])
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=instance), \
                patch(f"{MOD}.may_run_workflow", return_value=True), \
                patch(f"{MOD}._rule_uses_system_record", return_value=False), \
                patch(f"{MOD}.schema_table", schema_table), \
                patch(f"{MOD}.asset_state_table", state_table), \
                patch(f"{MOD}.database_table", database_table), \
                patch(f"{MOD}.audit_table", audit_table):
            svc.lambda_handler(
                rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
                MagicMock())
        instance.enforce.assert_called_once_with(
            {"object__type": "complianceSchema", "complianceSchemaName": SCHEMA,
             "databaseId": "GLOBAL"}, "DELETE")

    def test_post_denied_at_tier_two_writes_nothing(self):
        response, tables = _run(
            rest_event("POST", "/compliance/schemas",
                       body={"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY}),
            obj=False)
        assert response["statusCode"] == 403
        tables["schema"].put_item.assert_not_called()

    def test_listing_filters_to_the_schemas_the_caller_may_get(self):
        response, _ = _run(rest_event("GET", "/compliance/schemas"), obj=False,
                           schema_rows=[schema_row()])
        assert response["statusCode"] == 200
        assert body_of(response)["schemas"] == []


@pytest.mark.unit
class TestValidation:

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_a_bad_schema_name_is_rejected(self, method):
        bad = "bad<schema-name>"
        response, tables = _run(
            rest_event(method, f"/compliance/schemas/{bad}", {"schemaName": bad}, body={}),
            schema_rows=[schema_row()])
        assert response["statusCode"] == 400
        assert bad not in response["body"]
        tables["schema"].query.assert_not_called()

    def test_a_bad_database_filter_is_rejected(self):
        bad = "bad<database-id>!"
        response, _ = _run(rest_event("GET", "/compliance/schemas",
                                      query_params={"databaseId": bad}))
        assert response["statusCode"] == 400
        assert bad not in response["body"]

    def test_a_body_that_is_not_json_is_rejected(self):
        response, _ = _run(rest_event("POST", "/compliance/schemas", body="{not json"))
        assert response["statusCode"] == 400
        assert "Invalid JSON" in body_of(response)["message"]

    @pytest.mark.parametrize("body,bad", [
        ({"schemaBody": RULES_SCHEMA_BODY}, None),
        ({"schemaName": "zq", "schemaBody": RULES_SCHEMA_BODY}, "zq"),
        ({"schemaName": SCHEMA, "schemaBody": "not-an-object"}, "not-an-object"),
        ({"schemaName": SCHEMA, "schemaBody": {}}, None),
        ({"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY, "databaseId": "zq"}, "zq"),
    ], ids=["missing-name", "short-name", "string-body", "empty-body", "short-database"])
    def test_a_bad_register_body_is_rejected_by_the_model(self, body, bad):
        response, tables = _run(rest_event("POST", "/compliance/schemas", body=body))
        assert response["statusCode"] == 400
        if bad is not None:
            assert bad not in response["body"]
        tables["schema"].put_item.assert_not_called()

    def test_a_rules_body_with_an_unknown_rule_type_is_rejected(self):
        body = {"schemaFormat": "vams-rules-v1",
                "rules": {"secret-rule-name": {"ruleType": "not<a-rule-type>", "enforcement": "warn"}}}
        response, tables = _run(rest_event("POST", "/compliance/schemas",
                                           body={"schemaName": SCHEMA, "schemaBody": body}))
        assert response["statusCode"] == 400
        assert "Invalid schema" in body_of(response)["message"]
        assert "secret-rule-name" not in response["body"]
        assert "not<a-rule-type>" not in response["body"]
        tables["schema"].put_item.assert_not_called()

    def test_a_rules_body_whose_rule_is_not_an_object_is_rejected(self):
        body = {"schemaFormat": "vams-rules-v1", "rules": {"secret-rule-name": "secret<value>"}}
        response, tables = _run(rest_event("POST", "/compliance/schemas",
                                           body={"schemaName": SCHEMA, "schemaBody": body}))
        assert response["statusCode"] == 400
        assert "secret-rule-name" not in response["body"]
        assert "secret<value>" not in response["body"]
        tables["schema"].put_item.assert_not_called()

    def test_a_rules_body_whose_rule_fails_its_model_is_rejected(self):
        body = {"schemaFormat": "vams-rules-v1", "rules": {
            "fine-rule": RULES_SCHEMA_BODY["rules"]["has-parent"],
            "secret-rule-name": {"ruleType": "pipeline", "enforcement": "warn",
                                 "pipelineRef": {"databaseId": "GLOBAL", "workflowId": "wf-1"},
                                 "checks": [{"name": "c", "outputField": "x",
                                             "tolerance": {"operator": "lte", "value": 1}}]}}}
        response, tables = _run(rest_event("POST", "/compliance/schemas",
                                           body={"schemaName": SCHEMA, "schemaBody": body}))
        assert response["statusCode"] == 400
        message = body_of(response)["message"]
        assert "secret-rule-name" not in response["body"]
        assert "PipelineRule" not in message
        assert "validation error" not in message
        assert "rules[1]" in message
        assert "pipelineDatabaseId" in message
        tables["schema"].put_item.assert_not_called()

    def test_a_rules_body_error_does_not_name_the_model_class(self):
        body = {"schemaFormat": "vams-rules-v1", "rules": "not<an-object>"}
        response, _ = _run(rest_event("POST", "/compliance/schemas",
                                      body={"schemaName": SCHEMA, "schemaBody": body}))
        assert response["statusCode"] == 400
        assert "VamsRulesV1Schema" not in response["body"]
        assert "validation error" not in response["body"]
        assert "not<an-object>" not in response["body"]

    @pytest.mark.parametrize("body,bad", [
        ({"type": "not<a-type>"}, "not<a-type>"),
        ({"type": "object", "properties": {"secret<property>": {"type": "string"}},
          "required": ["secret<property>"]}, "secret<property>"),
        ({"type": "array", "items": {"type": "string"}}, None),
        ({"rules": {"secret-rule-name": RULES_SCHEMA_BODY["rules"]["has-parent"]}}, "secret-rule-name"),
        ({"schemaFormat": "json-schema", "rules": RULES_SCHEMA_BODY["rules"]}, "json-schema"),
        ({"metadata": {"name": "secret<name>"}, "schemaName": "secret-schema",
          "schemaBody": RULES_SCHEMA_BODY}, "secret<name>"),
    ], ids=["json-schema-bad-type", "json-schema-valid", "json-schema-array", "rules-without-format",
            "other-format", "template-envelope"])
    def test_a_body_that_is_not_a_vams_rules_document_is_rejected_with_the_generic_message(
            self, body, bad):
        """Only `vams-rules-v1` is accepted: a legacy JSON-Schema body (valid or not), a rules map
        without the format marker, and the raw template envelope are all refused with one fixed
        message that echoes nothing."""
        response, tables = _run(rest_event("POST", "/compliance/schemas",
                                           body={"schemaName": SCHEMA, "schemaBody": body}))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "schemaBody must be a vams-rules-v1 document"
        if bad is not None:
            assert bad not in response["body"]
        tables["schema"].put_item.assert_not_called()

    def test_an_update_with_a_body_that_is_not_a_vams_rules_document_is_rejected(self):
        response, tables = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"schemaBody": {"type": "object", "properties": {"secret<p>": {}}}}),
            schema_rows=[schema_row()])
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "schemaBody must be a vams-rules-v1 document"
        assert "secret<p>" not in response["body"]
        tables["schema"].put_item.assert_not_called()

    def test_the_validator_accepts_only_vams_rules_v1(self):
        assert svc.validate_schema_body(RULES_SCHEMA_BODY) == (True, None)
        assert svc.validate_schema_body({"type": "object"}) == (False, svc.NOT_VAMS_RULES_MESSAGE)
        assert svc.validate_schema_body("not-an-object") == (False, svc.NOT_VAMS_RULES_MESSAGE)
        valid, message = svc.validate_schema_body({"schemaFormat": "vams-rules-v1", "rules": {}})
        assert valid is False
        assert "At least one rule is required" in message

    @pytest.mark.temporary  # pins the removal of the legacy JSON-Schema acceptance path
    def test_the_legacy_json_schema_validator_is_gone(self):
        assert not hasattr(svc, "_validate_json_schema")
        assert not hasattr(svc, "VALID_JSON_SCHEMA_TYPES")

    def test_registering_under_a_missing_database_is_refused(self):
        response, tables = _run(
            rest_event("POST", "/compliance/schemas",
                       body={"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY,
                             "databaseId": "db1"}),
            database_exists=False)
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Database not found"
        tables["schema"].put_item.assert_not_called()


@pytest.mark.unit
class TestRegisterAndUpdate:

    def test_registering_an_existing_name_writes_the_next_version(self):
        response, tables = _run(
            rest_event("POST", "/compliance/schemas",
                       body={"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY}),
            schema_rows=[schema_row(version=2)])
        assert body_of(response)["internalVersion"] == 3
        assert put_items(tables["schema"])[0]["internalVersion"] == 3

    def test_only_the_system_user_may_register_a_system_schema(self):
        request = {"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY, "isSystem": True}
        _, tables = _run(rest_event("POST", "/compliance/schemas", body=request))
        assert put_items(tables["schema"])[0]["isSystem"] is False
        _, tables = _run(rest_event("POST", "/compliance/schemas", body=request),
                         tokens=("SYSTEM_USER",))
        assert put_items(tables["schema"])[0]["isSystem"] is True

    def test_registering_a_new_version_of_a_system_schema_as_a_user_is_refused(self):
        request = {"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY}
        response, tables = _run(rest_event("POST", "/compliance/schemas", body=request),
                                schema_rows=[schema_row(is_system=True)])
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "System schemas cannot be modified"
        tables["schema"].put_item.assert_not_called()

    def test_the_system_user_may_register_a_new_version_of_a_system_schema(self):
        request = {"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY, "isSystem": True}
        response, tables = _run(rest_event("POST", "/compliance/schemas", body=request),
                                tokens=("SYSTEM_USER",), schema_rows=[schema_row(is_system=True)])
        assert response["statusCode"] == 200
        assert put_items(tables["schema"])[0]["isSystem"] is True

    @pytest.mark.parametrize("method", ["POST", "PUT"])
    def test_a_save_that_loses_the_version_to_a_concurrent_save_is_refused(self, method):
        # The concurrent save wrote v2 after this save read v1 as the latest version.
        with mock_aws():
            table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
                TableName="schemas", BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": "schemaName", "KeyType": "HASH"},
                           {"AttributeName": "internalVersion", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "schemaName", "AttributeType": "S"},
                                      {"AttributeName": "internalVersion", "AttributeType": "N"}])
            concurrent = dict(schema_row(version=2), description="the concurrent save")
            table.put_item(Item=concurrent)
            path = "/compliance/schemas" + (f"/{SCHEMA}" if method == "PUT" else "")
            event = rest_event(method, path, {"schemaName": SCHEMA} if method == "PUT" else None,
                               body={"schemaName": SCHEMA, "schemaBody": RULES_SCHEMA_BODY,
                                     "description": "this save"})
            with patch(f"{MOD}._latest_schema_item", return_value=schema_row(version=1)), \
                    patch(f"{MOD}.schema_table", table), \
                    patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                    patch(f"{MOD}.CasbinEnforcer", return_value=enforcer()), \
                    patch(f"{MOD}.database_table", _tables()[2]):
                response = svc.lambda_handler(event, MagicMock())
            stored = table.get_item(Key={"schemaName": SCHEMA, "internalVersion": 2})["Item"]
        assert response["statusCode"] == 409
        assert body_of(response)["message"] == svc.SCHEMA_VERSION_CONFLICT_MESSAGE
        assert stored["description"] == "the concurrent save"

    def test_updating_a_system_schema_as_a_user_is_refused(self):
        response, tables = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"description": "x"}),
            schema_rows=[schema_row(is_system=True)])
        assert response["statusCode"] == 400
        assert "System schemas" in body_of(response)["message"]
        tables["schema"].put_item.assert_not_called()

    def test_updating_a_missing_schema_is_not_found(self):
        response, _ = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"description": "x"}))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Schema not found"

    def test_updating_keeps_the_stored_body_when_none_is_sent(self):
        _, tables = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"description": "x"}),
            schema_rows=[schema_row(version=1)])
        assert json.loads(put_items(tables["schema"])[0]["schemaBody"]) == RULES_SCHEMA_BODY

    def test_updating_with_an_invalid_body_is_rejected(self):
        response, tables = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"schemaBody": {"schemaFormat": "vams-rules-v1", "rules": {}}}),
            schema_rows=[schema_row()])
        assert response["statusCode"] == 400
        tables["schema"].put_item.assert_not_called()

    def test_getting_a_missing_schema_is_not_found(self):
        response, _ = _run(
            rest_event("GET", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Schema not found"


def _pipeline_rule(workflow_id="wf-1", database_id="GLOBAL"):
    return dict(RULES_SCHEMA_BODY["rules"]["residual-bound"],
                pipelineRef={"databaseId": database_id, "workflowId": workflow_id,
                             "pipelineDatabaseId": "GLOBAL", "pipelineId": "pipe-1"})


def _body_with(**pipeline_rules):
    rules = {name: rule for name, rule in RULES_SCHEMA_BODY["rules"].items()
             if rule["ruleType"] != "pipeline"}
    rules.update(pipeline_rules)
    return {"schemaFormat": "vams-rules-v1", "rules": rules}


SHARED = _body_with(**{"residual-bound": _pipeline_rule(), "residual-tight": _pipeline_rule()})


@pytest.mark.unit
class TestTheSharedWorkflowWarning:
    """A schema with two or more pipeline rules naming the same workflow saves, and its answer warns
    that they run one after another when the workflow restricts concurrency (D113). The warning
    comes from the schema body alone: the workflow is never read."""

    def test_creating_a_schema_with_two_rules_on_one_workflow_saves_and_warns(self):
        response, tables = _run(rest_event("POST", "/compliance/schemas",
                                           body={"schemaName": SCHEMA, "schemaBody": SHARED}))
        assert response["statusCode"] == 200, response
        assert json.loads(put_items(tables["schema"])[0]["schemaBody"]) == SHARED
        (warning,) = body_of(response)["warnings"]
        assert warning == {
            "code": svc.SHARED_WORKFLOW_WARNING_CODE,
            "message": svc.SHARED_WORKFLOW_WARNING_MESSAGE.format(
                rules="residual-bound, residual-tight"),
            "workflowDatabaseId": "GLOBAL",
            "workflowId": "wf-1",
            "ruleNames": ["residual-bound", "residual-tight"],
        }
        assert "one after another" in warning["message"]

    def test_updating_to_such_a_body_warns_and_so_does_an_update_that_keeps_it(self):
        response, _ = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"schemaBody": SHARED}),
            schema_rows=[schema_row(version=1)])
        assert [w["ruleNames"] for w in body_of(response)["warnings"]] == [
            ["residual-bound", "residual-tight"]]
        response, _ = _run(
            rest_event("PUT", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA},
                       body={"description": "x"}),
            schema_rows=[schema_row(version=2, body=SHARED)])
        assert len(body_of(response)["warnings"]) == 1

    @pytest.mark.parametrize("body", [
        RULES_SCHEMA_BODY,
        _body_with(**{"a": _pipeline_rule("wf-1"), "b": _pipeline_rule("wf-2")}),
        _body_with(**{"a": _pipeline_rule("wf-1", "GLOBAL"), "b": _pipeline_rule("wf-1", "db1")}),
    ], ids=["one-pipeline-rule", "two-workflows", "same-id-other-database"])
    def test_no_warning_without_two_rules_on_one_workflow(self, body):
        response, _ = _run(rest_event("POST", "/compliance/schemas",
                                      body={"schemaName": SCHEMA, "schemaBody": body,
                                            "databaseId": "db1"}))
        assert response["statusCode"] == 200, response
        assert body_of(response)["warnings"] == []

    def test_three_rules_and_two_shared_workflows_each_warn_once(self):
        body = _body_with(**{"a": _pipeline_rule("wf-1"), "b": _pipeline_rule("wf-2"),
                             "c": _pipeline_rule("wf-1"), "d": _pipeline_rule("wf-2"),
                             "e": _pipeline_rule("wf-3")})
        assert [(w["workflowId"], w["ruleNames"]) for w in svc.shared_workflow_warnings(body)] == [
            ("wf-1", ["a", "c"]), ("wf-2", ["b", "d"])]

    def test_the_warning_reads_no_workflow(self):
        """The warning is computed from the body alone: no workflow row is read for it (the
        workflow is read only to decide whether the caller may run it, `may_run_workflow`, stubbed
        here), and the save touches the schema and database tables only."""
        with patch.object(svc.dynamodb, "Table", side_effect=AssertionError("table opened")):
            response, tables = _run(rest_event("POST", "/compliance/schemas",
                                               body={"schemaName": SCHEMA, "schemaBody": SHARED}))
        assert response["statusCode"] == 200
        tables["state"].query.assert_not_called()
        tables["state"].get_item.assert_not_called()


@pytest.mark.unit
class TestDeleteSchema:

    def test_deleting_a_system_schema_as_a_user_is_refused(self):
        response, tables = _run(
            rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
            schema_rows=[schema_row(is_system=True)])
        assert response["statusCode"] == 400
        assert "System schemas" in body_of(response)["message"]
        tables["schema"].batch_writer.assert_not_called()
        tables["audit"].put_item.assert_not_called()

    def test_a_bound_schema_is_refused_and_nothing_is_deleted(self):
        response, tables = _run(
            rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
            schema_rows=[schema_row()], bound=True)
        assert response["statusCode"] == 400
        assert "bound" in body_of(response)["message"]
        tables["schema"].batch_writer.assert_not_called()
        tables["audit"].put_item.assert_not_called()

    def test_a_database_binding_found_on_a_later_scan_page_refuses_the_delete(self):
        """The database scan is filtered, so an empty first page with a LastEvaluatedKey means
        "keep paging", not "unbound"."""
        schema_table, state_table, database_table, audit_table = _tables([schema_row()])
        database_table.scan.side_effect = [
            {"Items": [], "LastEvaluatedKey": {"databaseId": "k"}},
            {"Items": [{"databaseId": "db2"}]},
        ]
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=enforcer()), \
                patch(f"{MOD}.may_run_workflow", return_value=True), \
                patch(f"{MOD}._rule_uses_system_record", return_value=False), \
                patch(f"{MOD}.schema_table", schema_table), \
                patch(f"{MOD}.asset_state_table", state_table), \
                patch(f"{MOD}.database_table", database_table), \
                patch(f"{MOD}.audit_table", audit_table):
            response = svc.lambda_handler(
                rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
                MagicMock())
        assert response["statusCode"] == 400
        assert database_table.scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {"databaseId": "k"}
        schema_table.batch_writer.assert_not_called()

    def test_an_unbound_schema_loses_every_version_and_is_audited(self):
        rows = [schema_row(version=1), schema_row(version=2), schema_row(version=3)]
        response, tables = _run(
            rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}),
            schema_rows=rows)
        assert response["statusCode"] == 200
        assert body_of(response)["versionsDeleted"] == 3
        batch = tables["schema"].batch_writer.return_value.__enter__.return_value
        deleted = [c.kwargs["Key"] for c in batch.delete_item.call_args_list]
        assert deleted == [{"schemaName": SCHEMA, "internalVersion": v} for v in (1, 2, 3)]
        audit = put_items(tables["audit"])[0]
        assert audit["eventType"] == "schema_deleted"
        assert audit["schemaName"] == SCHEMA
        assert audit["actor"] == USER
        assert json.loads(audit["details"]) == {"versionsDeleted": 3}

    def test_a_missing_schema_is_not_found(self):
        response, tables = _run(
            rest_event("DELETE", f"/compliance/schemas/{SCHEMA}", {"schemaName": SCHEMA}))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Schema not found"
        tables["state"].query.assert_not_called()


#######################
# A deleted database does not keep a schema bound (#2216)
#######################

BOUND_MESSAGE = "Schema is bound to a database or asset and cannot be deleted"
DB = "retired-2216"
DELETED = f"{DB}#deleted"
LIVE_DB = "live-2216"
OTHER_SCHEMA = "other-2216"

# The retirement reads as the module defines them. The directory's conftest answers them as for a
# world with no deleted database; these tests' tables hold the move's record, so they read it.
_RETIREMENT_READS = {name: getattr(retirement, name) for name in (
    "move_in_progress", "moves_in_progress", "retirement_states", "last_deleted_at", "has_history")}


@pytest.fixture
def world():
    """Moto tables built from the CDK definitions: the schema service's tables, and the cascade
    table the deleted database's compliance move also reads (`databaseRetirement.Tables`)."""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        patches, tables = _cdkTables.table_doubles(resource, (svc,))
        cascade_name = "t-2216-compliance-cascade"
        resource.create_table(**_cdkTables.storage_tables()[
            "dynamoTables/complianceCascadeStorage"].create_table_kwargs(cascade_name))
        moves = retirement.Tables(
            schema=tables["complianceSchemaStorage"],
            asset_state=tables["complianceAssetStateStorage"],
            evaluation=tables["complianceEvaluationStorage"],
            cascade=resource.Table(cascade_name), audit=tables["complianceAuditStorage"])
        patches += [patch.object(retirement, name, read) for name, read in _RETIREMENT_READS.items()]
        for active in patches:
            active.start()
        try:
            yield SimpleNamespace(t=tables, moves=moves)
        finally:
            for active in reversed(patches):
                active.stop()


def _schema(world, name=SCHEMA, versions=(1,), database_id="GLOBAL"):
    """A schema's versions, the latest one marked as a save marks it."""
    for version in versions:
        item = schema_row(name, version=version, database_id=database_id)
        if version == versions[-1]:
            item[svc.LATEST_VERSION_ATTRIBUTE] = svc.LATEST_VERSION_MARKER
        world.t["complianceSchemaStorage"].put_item(Item=item)


def _database(world, database_id, schema_name=None):
    item = {"databaseId": database_id, "description": "", "defaultBucketId": "bucket-2216"}
    if schema_name:
        item["complianceSchemaName"] = schema_name
    world.t["databaseStorage"].put_item(Item=item)


def _record(world, database_id, asset_id, source, schema_name=SCHEMA, state="compliant"):
    """An asset-state record naming a schema: inherited from the database binding (`database`) or
    an asset override (`asset`)."""
    world.t["complianceAssetStateStorage"].put_item(Item={
        "databaseId": database_id, "assetId": asset_id, "schemaName": schema_name,
        "schemaSource": source, "complianceState": state})


def _evaluation_and_audit(world, database_id, asset_id):
    """An evaluation row and an audit entry of an asset, the history readers show."""
    world.t["complianceEvaluationStorage"].put_item(Item={
        "evaluationId": f"ev-{asset_id}", "databaseId": database_id, "assetId": asset_id,
        "databaseId:assetId": ":".join((database_id, asset_id)),
        "schemaName": SCHEMA, "schemaVersion": 1, "verdict": "pass",
        "evaluatedAt": "2026-12-01T00:00:00+00:00"})
    world.t["complianceAuditStorage"].put_item(Item=build_audit_item(
        database_id, asset_id, "compliance_check", USER, {"verdict": "pass"},
        schema_name=SCHEMA))


def _delete_database(world, database_id, move=True):
    """Delete a database as `databaseService.delete_database` does: the compliance move begins (its
    record `moving`), then the row moves to `<databaseId>#deleted` with every attribute. With `move`
    the move then runs to its end, as the compliance job Lambda runs it."""
    retirement.begin(world.moves, database_id, USER)
    table = world.t["databaseStorage"]
    row = table.get_item(Key={"databaseId": database_id})["Item"]
    row["databaseId"] = retirement.deleted_id(database_id)
    table.put_item(Item=row)
    table.delete_item(Key={"databaseId": database_id})
    if move:
        _finish_move(world, database_id)


def _finish_move(world, database_id):
    assert retirement.run(world.moves, database_id, deadline=float("inf"))
    record = retirement.get_record(world.moves.evaluation, database_id)
    assert record["state"] == retirement.STATE_DONE


def _recreate_database(world, database_id, schema_name=None):
    """Re-create the id as `createDatabase` does: the `<databaseId>#deleted` row is removed and a
    live row written; the moved compliance records stay under `<databaseId>#deleted`."""
    world.t["databaseStorage"].delete_item(Key={"databaseId": retirement.deleted_id(database_id)})
    _database(world, database_id, schema_name)


def _items(table):
    """Every item of a table, in a stable order."""
    items, kwargs = [], {}
    while True:
        response = table.scan(**kwargs)
        items += response.get("Items", [])
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    return sorted(items, key=lambda item: json.dumps(item, sort_keys=True, default=str))


def _versions(world, name=SCHEMA):
    return sorted(int(row["internalVersion"]) for row in _items(world.t["complianceSchemaStorage"])
                  if row.get("schemaName") == name)


def _schema_deleted_entries(world, name=SCHEMA):
    return [item for item in _items(world.t["complianceAuditStorage"])
            if item.get("eventType") == "schema_deleted" and item.get("schemaName") == name]


def _delete(name=SCHEMA):
    """DELETE the schema through the handler. Returns (status, body, the CasbinEnforcer stand-in,
    the `log_action` spy)."""
    casbin = enforcer()
    with patch.object(svc, "request_to_claims", claims_for(USER)), \
            patch.object(svc, "CasbinEnforcer", return_value=casbin), \
            patch.object(svc, "log_action") as log_action:
        response = svc.lambda_handler(
            rest_event("DELETE", f"/compliance/schemas/{name}", {"schemaName": name}), MagicMock())
    return response["statusCode"], body_of(response), casbin, log_action


@pytest.mark.unit
class TestADeletedDatabaseDoesNotKeepASchemaBound:
    """A deleted database's row and records are history: no route can remove that binding, so they
    do not refuse the delete of a GLOBAL schema, and the delete changes none of them."""

    def test_a_schema_only_a_deleted_database_row_binds_is_deleted(self, world):
        # T1. The row keeps `complianceSchemaName` under `<databaseId>#deleted`.
        _schema(world, versions=(1, 2))
        _database(world, DB, SCHEMA)
        _delete_database(world, DB)
        row = world.t["databaseStorage"].get_item(Key={"databaseId": DELETED})["Item"]
        assert row["complianceSchemaName"] == SCHEMA

        status, body, casbin, log_action = _delete()

        assert status == 200, body
        assert (body["message"], body["versionsDeleted"]) == ("Schema deleted", 2)
        assert _versions(world) == []
        [entry] = _schema_deleted_entries(world)
        assert (entry["actor"], json.loads(entry["details"])) == (USER, {"versionsDeleted": 2})
        # Both authorization tiers ran as for any delete, and the action record is written.
        assert casbin.enforceAPI.called
        checks = {(call.args[0]["object__type"], call.args[0]["complianceSchemaName"],
                   call.args[0]["databaseId"], call.args[1])
                  for call in casbin.enforce.call_args_list}
        assert (svc.COMPLIANCE_SCHEMA_OBJECT_TYPE, SCHEMA, "GLOBAL", "DELETE") in checks
        records = {(call.args[1], call.kwargs.get("outcome")) for call in log_action.call_args_list}
        assert ("complianceSchemaDelete", svc.audit_outcome({"statusCode": 200})["outcome"]) in \
            records
        assert world.t["databaseStorage"].get_item(Key={"databaseId": DELETED})["Item"] == row

    def test_a_schema_only_a_deleted_databases_records_name_is_deleted(self, world):
        # T2. The move copies each record under `<databaseId>#deleted` unchanged: one inherited
        # from the database binding, one an asset override. The database row is left out, so only
        # the records name the schema.
        _schema(world)
        _database(world, DB, OTHER_SCHEMA)
        _record(world, DB, "inherits", "database")
        _record(world, DB, "overrides", "asset", state="quarantined")
        _delete_database(world, DB)
        moved = _items(world.t["complianceAssetStateStorage"])
        assert {(item["databaseId"], item["schemaSource"]) for item in moved} == {
            (DELETED, "database"), (DELETED, "asset")}

        status, body, _, _ = _delete()

        assert status == 200, body
        assert _versions(world) == []
        assert _items(world.t["complianceAssetStateStorage"]) == moved

    def test_the_deleted_databases_history_reads_the_same_after_the_delete(self, world):
        # R4 on the whole history: the row, the records, the evaluations and the audit entries
        # under `<databaseId>#deleted` gain only the `schema_deleted` entry.
        _schema(world)
        _database(world, DB, SCHEMA)
        for asset_id, source in (("inherits", "database"), ("overrides", "asset")):
            _record(world, DB, asset_id, source)
            _evaluation_and_audit(world, DB, asset_id)
        _delete_database(world, DB)
        before = {name: _items(world.t[name]) for name in (
            "databaseStorage", "complianceAssetStateStorage", "complianceEvaluationStorage",
            "complianceAuditStorage")}
        assert all(item["databaseId"] == DELETED
                   for item in before["complianceAssetStateStorage"])

        status, body, _, _ = _delete()

        assert status == 200, body
        for name in ("databaseStorage", "complianceAssetStateStorage",
                     "complianceEvaluationStorage"):
            assert _items(world.t[name]) == before[name], name
        audit = _items(world.t["complianceAuditStorage"])
        assert [item for item in audit if item not in before["complianceAuditStorage"]] == \
            _schema_deleted_entries(world)


@pytest.mark.unit
class TestALiveBindingStillRefusesTheDelete:

    def test_a_live_database_row_binding_the_schema_refuses_it(self, world):
        # T3. A deleted database bound to the schema as well changes nothing.
        _schema(world)
        _database(world, LIVE_DB, SCHEMA)
        _database(world, DB, SCHEMA)
        _delete_database(world, DB)

        status, body, _, _ = _delete()

        assert (status, body["message"]) == (400, BOUND_MESSAGE)
        assert _versions(world) == [1]
        assert _schema_deleted_entries(world) == []

    def test_an_archived_assets_override_in_a_live_database_refuses_it(self, world):
        # T4. Archiving moves the asset's row to the asset archive (`<databaseId>#deleted` in the
        # asset table) and keeps its compliance record under the live id, override included, so
        # unarchiving brings it back under the schema. The bound check reads only that record.
        _schema(world)
        _database(world, LIVE_DB, OTHER_SCHEMA)
        _record(world, LIVE_DB, "archived-asset", "asset")

        status, body, _, _ = _delete()

        assert (status, body["message"]) == (400, BOUND_MESSAGE)
        assert _versions(world) == [1]

    def test_records_still_under_the_live_id_while_the_move_runs_refuse_it(self, world):
        # T6. The window: the row has moved, the records have not, so the schema is still bound;
        # once the move ends the delete goes through.
        _schema(world)
        _database(world, DB, SCHEMA)
        _record(world, DB, "inherits", "database")
        _delete_database(world, DB, move=False)
        record = retirement.get_record(world.moves.evaluation, DB)
        assert record["state"] == retirement.STATE_MOVING

        status, body, _, _ = _delete()

        assert (status, body["message"]) == (400, BOUND_MESSAGE)
        assert _versions(world) == [1]
        _finish_move(world, DB)
        status, body, _, _ = _delete()
        assert status == 200, body

    def test_a_schema_of_a_deleted_database_is_still_refused_as_history(self, world):
        # T7. The move re-scopes the deleted database's own schemas to `<databaseId>#deleted`.
        _schema(world, database_id=DB)
        _database(world, DB, SCHEMA)
        _record(world, DB, "inherits", "database")
        _delete_database(world, DB)
        [row] = _items(world.t["complianceSchemaStorage"])
        assert row["databaseId"] == DELETED

        status, body, _, _ = _delete()

        assert (status, body["message"]) == (400, svc.DELETED_DATABASE_SCHEMA_MESSAGE)
        assert _versions(world) == [1]


@pytest.mark.unit
class TestARecreatedDatabaseId:
    """T5. Re-creating the id removes the `<databaseId>#deleted` database row and keeps the moved
    records, which then belong to no database row at all. Only the re-created database's own
    binding counts."""

    def _deleted_and_recreated(self, world, schema_name):
        _schema(world)
        _database(world, DB, SCHEMA)
        _record(world, DB, "inherits", "database")
        _record(world, DB, "overrides", "asset")
        _delete_database(world, DB)
        _recreate_database(world, DB, schema_name)
        assert world.t["databaseStorage"].get_item(Key={"databaseId": DELETED}).get("Item") is None
        assert {item["databaseId"] for item in _items(world.t["complianceAssetStateStorage"])} == {
            DELETED}

    def test_unbound_the_schema_is_deleted(self, world):
        self._deleted_and_recreated(world, None)

        status, body, _, _ = _delete()

        assert status == 200, body
        assert _versions(world) == []

    def test_bound_to_the_schema_again_it_is_refused(self, world):
        self._deleted_and_recreated(world, SCHEMA)

        status, body, _, _ = _delete()

        assert (status, body["message"]) == (400, BOUND_MESSAGE)
        assert _versions(world) == [1]


def _one_item_pages(table, operation):
    """`patch.object` of a moto table's `query` or `scan` that reads one item per page (`Limit=1`),
    so the filter empties every page a deleted database's row or record sits on. Returns the patch
    and the pages served, in order."""
    read = getattr(table, operation)
    pages = []

    def one_item_page(**kwargs):
        page = read(Limit=1, **kwargs)
        pages.append(page)
        return page
    return patch.object(table, operation, side_effect=one_item_page), pages


def _paged_past_emptied_pages(pages):
    """Whether the read paged on from at least one page the filter emptied: every page before the
    last one is empty and carries a `LastEvaluatedKey`."""
    return len(pages) > 1 and all(
        not page["Items"] and "LastEvaluatedKey" in page for page in pages[:-1])


@pytest.mark.unit
class TestTheBoundCheckPagesToTheEnd:
    """T8. A filtered read is not decided from one page (backend/CLAUDE.md Rule 14): pages the
    filter emptied of deleted databases' rows and records page on to a live one, or to the end. The
    moto tables read one item per page, so DynamoDB's own filter empties those pages."""

    def test_deleted_records_on_earlier_pages_do_not_hide_a_live_one(self, world):
        _schema(world)
        for index in range(3):
            _record(world, f"gone-{index}#deleted", "a", "database")
        # SchemaNameIndex sorts on complianceState, so the live record is read last.
        _record(world, LIVE_DB, "b", "asset", state="quarantined")
        paged, pages = _one_item_pages(world.t["complianceAssetStateStorage"], "query")
        with paged:
            status, body, _, _ = _delete()
        assert (status, body["message"]) == (400, BOUND_MESSAGE)
        assert _paged_past_emptied_pages(pages)
        assert {item["databaseId"] for item in pages[-1]["Items"]} == {LIVE_DB}

    def test_deleted_rows_on_earlier_scan_pages_do_not_hide_a_live_one(self, world):
        _schema(world)
        for index in range(3):
            _database(world, f"gone-{index}#deleted", SCHEMA)
        _database(world, LIVE_DB, SCHEMA)
        paged, pages = _one_item_pages(world.t["databaseStorage"], "scan")
        with paged:
            status, body, _, _ = _delete()
        assert (status, body["message"]) == (400, BOUND_MESSAGE)
        assert _paged_past_emptied_pages(pages)
        assert {item["databaseId"] for item in pages[-1]["Items"]} == {LIVE_DB}

    def test_only_deleted_rows_and_records_across_pages_do_not_refuse_it(self, world):
        _schema(world)
        for index in range(3):
            _database(world, f"gone-{index}#deleted", SCHEMA)
            _record(world, f"gone-{index}#deleted", "a", "asset")
        paged_index, index_pages = _one_item_pages(world.t["complianceAssetStateStorage"], "query")
        paged_scan, scan_pages = _one_item_pages(world.t["databaseStorage"], "scan")
        with paged_index, paged_scan:
            status, body, _, _ = _delete()
        assert status == 200, body
        assert _versions(world) == []
        for pages in (index_pages, scan_pages):
            assert _paged_past_emptied_pages(pages)
            assert not pages[-1]["Items"] and "LastEvaluatedKey" not in pages[-1]


# The worlds of the binding checks: (rows and records, `_bound_outside(SCHEMA, LIVE_DB)`,
# `_schema_is_bound(SCHEMA)`). `_bound_outside` answers each as it did before #2216.
OTHER_DB = "elsewhere-2216"
BINDING_WORLDS = {
    "no binding": ((), False, False),
    "a database row in another database": ((("row", OTHER_DB),), True, True),
    "a database row in the scope": ((("row", LIVE_DB),), False, True),
    "a deleted database's row": ((("row", f"{OTHER_DB}#deleted"),), False, False),
    "the scope id's deleted row": ((("row", f"{LIVE_DB}#deleted"),), False, False),
    "an inherited record in another database": ((("database", OTHER_DB),), True, True),
    "an override in another database": ((("asset", OTHER_DB),), True, True),
    "a record in the scope": ((("asset", LIVE_DB),), False, True),
    "a deleted database's records": (
        (("database", f"{OTHER_DB}#deleted"), ("asset", f"{OTHER_DB}#deleted")), False, False),
    "the scope id's deleted records": ((("asset", f"{LIVE_DB}#deleted"),), False, False),
    "a deleted and a live database": (
        (("row", f"{OTHER_DB}#deleted"), ("database", f"{OTHER_DB}#deleted"),
         ("row", OTHER_DB)), True, True),
}


def _bindings(world, entries):
    for index, (kind, database_id) in enumerate(entries):
        if kind == "row":
            _database(world, database_id, SCHEMA)
        else:
            _record(world, database_id, f"asset-{index}", kind)


@pytest.mark.unit
class TestTheTwoBindingChecksAreOneRule:
    """T9. The schema delete (`_schema_is_bound`) and a move to a database scope (`_bound_outside`)
    read one rule: a live database binds the schema. The move leaves out the scope it moves to."""

    @pytest.mark.parametrize("name", sorted(BINDING_WORLDS))
    def test_a_move_to_a_database_scope_answers_as_before(self, world, name):
        entries, outside, _ = BINDING_WORLDS[name]
        _bindings(world, entries)
        assert svc._bound_outside(SCHEMA, LIVE_DB) is outside

    @pytest.mark.parametrize("name", sorted(BINDING_WORLDS))
    def test_the_delete_counts_every_live_database_and_no_deleted_one(self, world, name):
        entries, _, bound = BINDING_WORLDS[name]
        _bindings(world, entries)
        assert svc._schema_is_bound(SCHEMA) is bound

    @pytest.mark.parametrize("answer", [True, False])
    def test_both_checks_ask_the_shared_rule(self, answer):
        with patch.object(svc, "_bound_in_live_database", return_value=answer) as rule:
            assert svc._schema_is_bound(SCHEMA) is answer
            assert svc._bound_outside(SCHEMA, LIVE_DB) is answer
        asked = {(call.args, tuple(sorted(call.kwargs.items()))) for call in rule.call_args_list}
        assert {((SCHEMA,), ()), ((SCHEMA,), (("outside_scope", LIVE_DB),))} <= asked
