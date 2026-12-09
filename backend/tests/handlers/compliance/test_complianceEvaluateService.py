# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""complianceEvaluateService: dispatch of its five method+path pairs, both authorization tiers,
input validation, the evaluate / sweep flows over a patched store (a sweep evaluates only the bound
assets whose database the caller may evaluate, pending rows first, under an asset cap and a time
budget), and the two paged listings (evaluation history behind a LastEvaluatedKey token; the
database overview behind an offset token over the full set)."""

import re
from unittest.mock import MagicMock, patch

import pytest
from boto3.dynamodb.conditions import ConditionExpressionBuilder

from backend.tests.handlers.compliance._harness import (
    ASSET, DB, SCHEMA, USER, body_of, claims_for, encode_token, enforcer, rest_event,
    schema_row, stored_id_checks, token_cursor, with_starting_token,
)
from handlers.compliance import complianceEvaluateService as svc
from handlers.compliance import complianceEvaluationStore as store

MOD = "handlers.compliance.complianceEvaluateService"
STORE = "handlers.compliance.complianceEvaluationStore"
TRIGGER = "handlers.compliance.complianceTrigger"

EVALUATE_PATH = f"/compliance/evaluate/{DB}/{ASSET}"
SWEEP_PATH = f"/compliance/sweep/{SCHEMA}"
EVALUATIONS_PATH = f"/compliance/evaluations/{DB}/{ASSET}"
STATE_ASSET_PATH = f"/compliance/state/{DB}/{ASSET}"
STATE_DB_PATH = f"/compliance/state/{DB}"
ASSET_PARAMS = {"databaseId": DB, "assetId": ASSET}
DB_PARAMS = {"databaseId": DB}
SCHEMA_PARAMS = {"schemaName": SCHEMA}

ALL_PATHS = [
    ("POST", EVALUATE_PATH, ASSET_PARAMS, {}),
    ("POST", SWEEP_PATH, SCHEMA_PARAMS, {}),
    ("GET", EVALUATIONS_PATH, ASSET_PARAMS, None),
    ("GET", STATE_ASSET_PATH, ASSET_PARAMS, None),
    ("GET", STATE_DB_PATH, DB_PARAMS, None),
]

EVALUATION_RESULT = {"evaluationId": "eval-1", "verdict": "compliant",
                     "complianceState": "compliant", "ruleResults": [], "pipelineRulesPending": 0}


@pytest.fixture(autouse=True)
def database_binding():
    """The store's database-binding reads, stubbed for every test here: no database row, no
    database bound to the swept schema. A test of the binding fallback configures the mocks."""
    with patch(f"{STORE}.get_database_item", return_value=None) as get_database_item, \
            patch(f"{STORE}.databases_bound_to_schema", return_value=[]) as bound, \
            patch(f"{STORE}.register_unrecorded_assets_page", return_value=(0, None)) as register_unrecorded, \
            patch(f"{STORE}.register_under_database_binding") as register:
        yield {"get_database_item": get_database_item, "databases_bound_to_schema": bound,
               "register_unrecorded_assets": register_unrecorded, "register": register}


def _superseded_result(evaluation_id):
    """What the store returns for a run that found a newer evaluation of the asset already started
    (the store's own builder, so the shape cannot drift from it)."""
    return store._superseded_result(evaluation_id, {"complianceState": "compliant"})

OTHER_DB = "db2"
PENDING = "pending_evaluation"


def _key_equalities(key_condition):
    """The `attribute == value` pairs a boto3 key condition expresses, by attribute name."""
    built = ConditionExpressionBuilder().build_expression(key_condition, is_key_condition=True)
    return {built.attribute_name_placeholders[name]: built.attribute_value_placeholders[value]
            for name, value in re.findall(r"(#n\d+) = (:v\d+)", built.condition_expression)}


def _serve_state_rows(rows):
    """A one-page `query` over `rows`: a key condition naming `complianceState` is answered with the
    rows in that state, any other key condition with every row."""
    rows = list(rows or [])

    def query(**kwargs):
        equalities = _key_equalities(kwargs["KeyConditionExpression"])
        if "complianceState" in equalities:
            return {"Items": [r for r in rows
                              if r.get("complianceState") == equalities["complianceState"]]}
        return {"Items": list(rows)}
    return query


def _clock(*readings):
    """A monotonic clock that returns `readings` in turn and then repeats the last one."""
    remaining = list(readings)

    def read():
        if len(remaining) > 1:
            return remaining.pop(0)
        return remaining[0]
    return read


def _run(event, tokens=(USER,), api=True, obj=True, asset_exists=True, compliance_record=None,
         evaluation_result=None, schema_item=None, state_rows=None, evaluation_rows=None,
         evaluation_last_key=None, casbin=None, evaluation_side_effect=None):
    state_table = MagicMock(name="asset_state_table")
    state_table.query.side_effect = _serve_state_rows(state_rows)
    evaluation_table = MagicMock(name="evaluation_table")
    page = {"Items": list(evaluation_rows or [])}
    if evaluation_last_key is not None:
        page["LastEvaluatedKey"] = evaluation_last_key
    evaluation_table.query.return_value = page
    asset_table = MagicMock(name="asset_table")
    # A live asset only: its archived key `<databaseId>#deleted` holds no row.
    asset_table.get_item.side_effect = lambda Key, **_kwargs: (
        {} if Key["databaseId"].endswith("#deleted") else {"Item": {"assetName": "Turbine"}})
    asset_table.query.return_value = {"Items": []}
    casbin = casbin if casbin is not None else enforcer(api=api, obj=obj)
    with patch(f"{MOD}.request_to_claims", claims_for(*tokens)), \
            patch(f"{MOD}.CasbinEnforcer", return_value=casbin), \
            patch(f"{MOD}.asset_state_table", state_table), \
            patch(f"{MOD}.evaluation_table", evaluation_table), \
            patch(f"{MOD}.asset_table", asset_table), \
            patch(f"{STORE}.get_asset_item",
                  return_value={"assetId": ASSET} if asset_exists else None), \
            patch(f"{TRIGGER}.asset_row_exists", return_value=asset_exists), \
            patch(f"{STORE}.get_compliance_record", return_value=compliance_record), \
            patch(f"{STORE}.load_schema_item", return_value=schema_item), \
            patch(f"{STORE}.run_evaluation",
                  return_value=evaluation_result or EVALUATION_RESULT,
                  side_effect=evaluation_side_effect) as run_evaluation, \
            patch(f"{MOD}.check_and_trigger_cascade") as cascade, \
            patch(f"{MOD}.logger") as logger:
        response = svc.lambda_handler(event, MagicMock())
    return response, {"state": state_table, "evaluation": evaluation_table, "asset": asset_table,
                      "run_evaluation": run_evaluation, "cascade": cascade, "casbin": casbin,
                      "logger": logger}


def _enforcer_denying_database(denied_database_id):
    """Tier-1 passes; Tier-2 grants every object except evaluation objects of one database."""
    instance = enforcer()
    instance.enforce.side_effect = (
        lambda obj, action: not (obj.get("object__type") == "complianceEvaluation"
                                 and obj.get("databaseId") == denied_database_id))
    return instance


@pytest.mark.unit
class TestRouteDispatch:

    def test_post_evaluate_runs_an_evaluation_and_the_cascade_check(self):
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                               compliance_record={"schemaName": SCHEMA})
        assert response["statusCode"] == 200, response
        body = body_of(response)
        assert body["verdict"] == "compliant"
        assert body["schemaName"] == SCHEMA
        assert body["evaluationId"] == "eval-1"
        mocks["run_evaluation"].assert_called_once_with(DB, ASSET, SCHEMA, USER)
        mocks["cascade"].assert_called_once_with(DB, ASSET)

    def test_post_evaluate_with_no_body_uses_the_bound_schema(self):
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS),
                               compliance_record={"schemaName": "bound-schema"})
        assert response["statusCode"] == 200
        mocks["run_evaluation"].assert_called_once_with(DB, ASSET, "bound-schema", USER)

    def test_post_evaluate_of_a_named_schema_other_than_the_bound_one_is_a_dry_run(self):
        """Its results are returned and nothing is recorded: no evaluation, no cascade."""
        dry_run = {"dryRun": True, "verdict": "non_compliant", "complianceState": "compliant",
                   "ruleResults": [], "schemaVersion": 2, "hasRuleErrors": False,
                   "errorRules": [], "pipelineRulesNotRun": 1}
        with patch(f"{STORE}.dry_run_evaluation", return_value=dry_run) as dry:
            response, mocks = _run(
                rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={"schemaName": "requested"}),
                compliance_record={"schemaName": "bound-schema"},
                schema_item=schema_row("requested"))
        assert response["statusCode"] == 200, response
        body = body_of(response)
        assert body["dryRun"] is True
        assert body["message"] == svc.DRY_RUN_MESSAGE
        assert (body["schemaName"], body["verdict"], body["complianceState"],
                body["pipelineRulesNotRun"]) == ("requested", "non_compliant", "compliant", 1)
        assert "evaluationId" not in body
        dry.assert_called_once_with(DB, ASSET, "requested")
        mocks["run_evaluation"].assert_not_called()
        mocks["cascade"].assert_not_called()

    def test_post_evaluate_naming_the_bound_schema_evaluates_it(self):
        response, mocks = _run(
            rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={"schemaName": "bound-schema"}),
            compliance_record={"schemaName": "bound-schema"},
            schema_item=schema_row("bound-schema"))
        assert response["statusCode"] == 200, response
        assert body_of(response)["dryRun"] is False
        mocks["run_evaluation"].assert_called_once_with(DB, ASSET, "bound-schema", USER)

    def test_a_named_schema_the_caller_may_not_read_is_refused_before_the_asset_is_read(self):
        casbin = enforcer()
        casbin.enforce.side_effect = lambda obj, action: obj.get("object__type") != "complianceSchema"
        with patch(f"{STORE}.dry_run_evaluation") as dry:
            response, mocks = _run(
                rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={"schemaName": "requested"}),
                compliance_record={"schemaName": "bound-schema"},
                schema_item=schema_row("requested"), casbin=casbin)
        assert response["statusCode"] == 403
        dry.assert_not_called()
        mocks["run_evaluation"].assert_not_called()

    def test_an_absent_named_schema_is_checked_in_the_global_scope(self):
        casbin = enforcer()
        response, _ = _run(
            rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={"schemaName": "missing"}),
            compliance_record={"schemaName": "bound-schema"}, casbin=casbin)
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Evaluation could not run: Schema not found"
        schema_checks = [call.args[0] for call in casbin.enforce.call_args_list
                         if call.args[0].get("object__type") == "complianceSchema"]
        assert schema_checks == [{"object__type": "complianceSchema",
                                  "complianceSchemaName": "missing", "databaseId": "GLOBAL"}]

    def test_a_named_schema_of_another_database_is_refused(self):
        with patch(f"{STORE}.dry_run_evaluation") as dry:
            response, mocks = _run(
                rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={"schemaName": "theirs"}),
                compliance_record={"schemaName": "bound-schema"},
                schema_item=schema_row("theirs", database_id=OTHER_DB))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == svc.SCHEMA_NOT_AVAILABLE_MESSAGE
        dry.assert_not_called()
        mocks["run_evaluation"].assert_not_called()

    def test_a_named_schema_on_an_asset_without_a_binding_is_a_dry_run(self):
        """No schema is bound (no record binding, no database binding): naming one changes no
        state."""
        with patch(f"{STORE}.dry_run_evaluation", return_value={"dryRun": True, "verdict": "compliant",
                                                               "complianceState": "unknown"}) as dry, \
                patch(f"{STORE}.get_database_item", return_value={"databaseId": DB}), \
                patch(f"{STORE}.register_under_database_binding") as register:
            response, mocks = _run(
                rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={"schemaName": "requested"}),
                compliance_record=None, schema_item=schema_row("requested"))
        assert response["statusCode"] == 200, response
        assert body_of(response)["dryRun"] is True
        dry.assert_called_once()
        register.assert_not_called()
        mocks["run_evaluation"].assert_not_called()

    def test_post_sweep_evaluates_every_bound_asset(self):
        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            state_rows=[{"databaseId": DB, "assetId": "a"}, {"databaseId": OTHER_DB, "assetId": "b"}])
        assert response["statusCode"] == 200, response
        body = body_of(response)
        assert [(t["databaseId"], t["assetId"]) for t in body["assetsTriggered"]] == [
            (DB, "a"), (OTHER_DB, "b")]
        assert body["assetsRemaining"] == 0
        assert body["skipped"] == 0
        assert body["superseded"] == 0
        assert all("superseded" not in t for t in body["assetsTriggered"])
        assert mocks["run_evaluation"].call_count == 2
        assert mocks["cascade"].call_count == 2

    def test_get_evaluations_lists_history_newest_first(self):
        response, mocks = _run(rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS),
                               evaluation_rows=[{"evaluationId": "e2"}, {"evaluationId": "e1"}])
        assert response["statusCode"] == 200
        assert [e["evaluationId"] for e in body_of(response)["evaluations"]] == ["e2", "e1"]
        query = mocks["evaluation"].query.call_args.kwargs
        assert query["IndexName"] == "AssetIndex"
        assert query["ScanIndexForward"] is False
        assert 1 <= query["Limit"] <= svc.DEFAULT_EVALUATIONS_PAGE_SIZE
        assert "NextToken" not in body_of(response)

    def test_get_state_for_an_asset(self):
        response, _ = _run(rest_event("GET", STATE_ASSET_PATH, ASSET_PARAMS),
                           compliance_record={"complianceState": "quarantined", "schemaName": SCHEMA})
        assert response["statusCode"] == 200
        assert body_of(response)["complianceState"] == "quarantined"

    def test_get_state_for_an_untracked_asset_is_unknown(self):
        response, _ = _run(rest_event("GET", STATE_ASSET_PATH, ASSET_PARAMS))
        assert response["statusCode"] == 200
        assert body_of(response) == {"databaseId": DB, "assetId": ASSET, "complianceState": "unknown",
                                     "schemaName": None, "schemaSource": None}

    @pytest.mark.parametrize("method,path", [
        ("GET", EVALUATE_PATH), ("GET", SWEEP_PATH), ("POST", EVALUATIONS_PATH),
        ("POST", STATE_DB_PATH), ("PUT", STATE_ASSET_PATH), ("DELETE", EVALUATE_PATH),
        ("GET", "/compliance/state"), ("GET", f"/compliance/evaluate/{DB}"),
        ("POST", f"/compliance/evaluate/{DB}/{ASSET}/extra"),
    ])
    def test_an_unknown_method_or_path_is_refused(self, method, path):
        response, mocks = _run(rest_event(method, path, body={}))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Method not allowed"
        mocks["run_evaluation"].assert_not_called()


@pytest.mark.unit
class TestAuthorization:

    @pytest.mark.parametrize("tokens", [(), (USER,)], ids=["empty-tokens", "api-denied"])
    def test_tier_one_denies(self, tokens):
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                               tokens=tokens, api=False, compliance_record={"schemaName": SCHEMA})
        assert response["statusCode"] == 403
        mocks["run_evaluation"].assert_not_called()

    @pytest.mark.parametrize("method,path,params,body", ALL_PATHS)
    def test_tier_one_with_empty_tokens_denies_even_when_the_api_check_would_pass(
            self, method, path, params, body):
        response, mocks = _run(rest_event(method, path, params, body=body), tokens=(), api=True,
                               compliance_record={"schemaName": SCHEMA}, schema_item=schema_row(),
                               state_rows=[{"databaseId": DB, "assetId": "a"}])
        assert response["statusCode"] == 403
        mocks["casbin"].enforce.assert_not_called()
        mocks["run_evaluation"].assert_not_called()
        mocks["evaluation"].query.assert_not_called()
        mocks["state"].query.assert_not_called()

    @pytest.mark.parametrize("method,path,params,body", ALL_PATHS)
    def test_tier_two_denial_reads_and_writes_nothing(self, method, path, params, body):
        response, mocks = _run(rest_event(method, path, params, body=body), obj=False,
                               compliance_record={"schemaName": SCHEMA}, schema_item=schema_row(),
                               state_rows=[{"databaseId": DB, "assetId": "a"}])
        assert response["statusCode"] == 403
        mocks["run_evaluation"].assert_not_called()
        mocks["evaluation"].query.assert_not_called()
        mocks["state"].query.assert_not_called()

    def test_evaluate_checks_a_compliance_evaluation_object_for_the_database(self):
        instance = enforcer()
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=instance), \
                patch(f"{STORE}.get_asset_item", return_value={"assetId": ASSET}), \
                patch(f"{STORE}.get_compliance_record", return_value={"schemaName": SCHEMA}), \
                patch(f"{STORE}.run_evaluation", return_value=EVALUATION_RESULT), \
                patch(f"{MOD}.check_and_trigger_cascade"):
            svc.lambda_handler(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}), MagicMock())
        # The live object, then the asset's stored id: both pass, so the archive is not read.
        live_check, stored_check = stored_id_checks(
            {"object__type": "complianceEvaluation", "databaseId": DB, "complianceState": ""}, "POST")
        assert [c.args for c in instance.enforce.call_args_list] == [live_check, stored_check]

    def test_sweep_checks_read_access_to_the_schema_in_its_scope(self):
        instance = enforcer()
        state_table = MagicMock()
        state_table.query.return_value = {"Items": []}
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=instance), \
                patch(f"{MOD}.asset_state_table", state_table), \
                patch(f"{STORE}.load_schema_item", return_value=schema_row()):
            svc.lambda_handler(rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), MagicMock())
        # A sweep evaluates only where the caller may evaluate, so the schema needs only GET in
        # its scope: a database's compliance administrator may sweep a GLOBAL schema.
        instance.enforce.assert_called_once_with(
            {"object__type": "complianceSchema", "complianceSchemaName": SCHEMA,
             "databaseId": "GLOBAL"}, "GET")

    def test_sweep_checks_a_database_scoped_schema_in_its_database(self):
        instance = enforcer()
        state_table = MagicMock()
        state_table.query.return_value = {"Items": []}
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=instance), \
                patch(f"{MOD}.asset_state_table", state_table), \
                patch(f"{STORE}.load_schema_item", return_value=dict(schema_row(), databaseId=DB)):
            svc.lambda_handler(rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), MagicMock())
        instance.enforce.assert_called_once_with(
            {"object__type": "complianceSchema", "complianceSchemaName": SCHEMA,
             "databaseId": DB}, "GET")

    def test_sweep_checks_the_evaluation_object_of_each_bound_database_once(self):
        _, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            state_rows=[{"databaseId": DB, "assetId": "a"}, {"databaseId": DB, "assetId": "b"},
                        {"databaseId": OTHER_DB, "assetId": "c"}])
        calls = [c.args for c in mocks["casbin"].enforce.call_args_list]
        # Each bound database is checked once for the evaluation (POST) and once for whether the
        # caller may see its archive (GET on its stored id), which decides whether its archived
        # assets are counted.
        assert calls == [
            ({"object__type": "complianceSchema", "complianceSchemaName": SCHEMA,
              "databaseId": "GLOBAL"}, "GET"),
            ({"object__type": "complianceEvaluation", "databaseId": DB, "complianceState": ""}, "POST"),
            ({"object__type": "complianceEvaluation", "databaseId": f"{DB}#deleted",
              "complianceState": ""}, "GET"),
            ({"object__type": "complianceEvaluation", "databaseId": OTHER_DB, "complianceState": ""},
             "POST"),
            ({"object__type": "complianceEvaluation", "databaseId": f"{OTHER_DB}#deleted",
              "complianceState": ""}, "GET"),
        ]

    def test_asset_state_check_carries_the_current_state(self):
        instance = enforcer()
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=instance), \
                patch(f"{STORE}.get_compliance_record",
                      return_value={"complianceState": "quarantined"}):
            svc.lambda_handler(rest_event("GET", STATE_ASSET_PATH, ASSET_PARAMS), MagicMock())
        live_check, stored_check = stored_id_checks(
            {"object__type": "complianceEvaluation", "databaseId": DB,
             "complianceState": "quarantined"}, "GET")
        assert [c.args for c in instance.enforce.call_args_list] == [live_check, stored_check]


@pytest.mark.unit
class TestValidation:

    BAD_DB = "bad<database-id>"
    BAD_ASSET = "bad<asset-id>"
    BAD_SCHEMA = "bad<schema-name>"

    @pytest.mark.parametrize("method,path,params,body,bad", [
        ("POST", f"/compliance/evaluate/{BAD_DB}/{ASSET}", {"databaseId": BAD_DB, "assetId": ASSET},
         {}, BAD_DB),
        ("POST", f"/compliance/evaluate/{DB}/{BAD_ASSET}", {"databaseId": DB, "assetId": BAD_ASSET},
         {}, BAD_ASSET),
        ("POST", f"/compliance/sweep/{BAD_SCHEMA}", {"schemaName": BAD_SCHEMA}, {}, BAD_SCHEMA),
        ("GET", f"/compliance/evaluations/{BAD_DB}/{ASSET}", {"databaseId": BAD_DB, "assetId": ASSET},
         None, BAD_DB),
        ("GET", f"/compliance/state/{BAD_DB}/{ASSET}", {"databaseId": BAD_DB, "assetId": ASSET},
         None, BAD_DB),
        ("GET", f"/compliance/state/{BAD_DB}", {"databaseId": BAD_DB}, None, BAD_DB),
    ])
    def test_a_bad_path_parameter_is_rejected(self, method, path, params, body, bad):
        response, mocks = _run(rest_event(method, path, params, body=body))
        assert response["statusCode"] == 400
        assert bad not in response["body"]
        mocks["run_evaluation"].assert_not_called()
        mocks["state"].query.assert_not_called()
        mocks["evaluation"].query.assert_not_called()

    @pytest.mark.parametrize("body,bad", [
        ({"schemaName": "zq"}, "zq"), ({"schemaName": "no spaces!"}, "no spaces!"),
        ({"schemaName": 7}, None),
    ], ids=["short", "invalid-chars", "not-a-string"])
    def test_a_bad_evaluate_body_is_rejected(self, body, bad):
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body=body))
        assert response["statusCode"] == 400
        if bad is not None:
            assert bad not in response["body"]
        mocks["run_evaluation"].assert_not_called()

    def test_a_body_that_is_not_json_is_rejected(self):
        response, _ = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body="nope"))
        assert response["statusCode"] == 400
        assert "Invalid JSON" in body_of(response)["message"]

    @pytest.mark.parametrize("path,params", [(EVALUATIONS_PATH, ASSET_PARAMS), (STATE_DB_PATH, DB_PARAMS)])
    def test_a_non_integer_page_size_is_rejected(self, path, params):
        response, mocks = _run(rest_event("GET", path, params, query_params={"maxItems": "ten"}))
        assert response["statusCode"] == 400
        assert "ten" not in response["body"]
        mocks["evaluation"].query.assert_not_called()
        mocks["state"].query.assert_not_called()

    @pytest.mark.parametrize("path,params,token", [
        (EVALUATIONS_PATH, ASSET_PARAMS, "!!not-base64!!"),
        (EVALUATIONS_PATH, ASSET_PARAMS, encode_token({
            "evaluationId": "e2", "databaseId:assetId": f"{DB}:{ASSET}", "evaluatedAt": "t"})),
        (STATE_DB_PATH, DB_PARAMS, "!!not-base64!!"),
        (STATE_DB_PATH, DB_PARAMS, encode_token({"databaseId": DB, "assetId": "a"})),
    ], ids=["evaluations-not-base64", "evaluations-earlier-plain-form", "overview-not-base64",
            "overview-earlier-plain-form"])
    def test_a_token_that_is_not_one_the_listing_issued_is_rejected(self, path, params, token):
        response, mocks = _run(rest_event("GET", path, params, query_params={"startingToken": token}),
                               state_rows=[{"assetId": "a", "complianceState": "compliant"}])
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Invalid pagination token"
        mocks["evaluation"].query.assert_not_called()
        mocks["state"].query.assert_not_called()

    @pytest.mark.parametrize("cursor", [[1], "k", {}], ids=["list", "string", "empty-object"])
    def test_a_malformed_evaluations_pagination_token_is_rejected(self, cursor):
        response, mocks = _run(with_starting_token(
            rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS), cursor))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Invalid pagination token"
        mocks["evaluation"].query.assert_not_called()

    @pytest.mark.parametrize("cursor", [
        [1], "offset", {}, {"offset": -1}, {"offset": "3"}, {"offset": True}, {"offset": 1.5},
    ], ids=["list", "string", "no-offset", "negative", "string-offset", "bool", "float"])
    def test_a_malformed_overview_pagination_token_is_rejected(self, cursor):
        response, mocks = _run(with_starting_token(rest_event("GET", STATE_DB_PATH, DB_PARAMS), cursor),
                               state_rows=[{"assetId": "a", "complianceState": "compliant"}])
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Invalid pagination token"
        mocks["state"].query.assert_not_called()


@pytest.mark.unit
class TestEvaluateFlow:

    def test_a_missing_asset_is_refused(self):
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                               asset_exists=False)
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Asset not found"
        mocks["run_evaluation"].assert_not_called()

    def test_no_schema_anywhere_is_refused(self):
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}))
        assert response["statusCode"] == 400
        assert "no bound schema" in body_of(response)["message"]
        mocks["run_evaluation"].assert_not_called()

    def test_an_evaluation_error_is_reported_and_skips_the_cascade(self):
        response, mocks = _run(
            rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
            compliance_record={"schemaName": SCHEMA},
            evaluation_result={"evaluationId": "e", "verdict": "error", "complianceState": "unknown",
                               "ruleResults": [], "pipelineRulesPending": 0,
                               "error": "Schema not found"})
        assert response["statusCode"] == 400
        assert "Schema not found" in body_of(response)["message"]
        mocks["cascade"].assert_not_called()

    def test_a_pending_pipeline_result_is_returned_as_such(self):
        pending = dict(EVALUATION_RESULT, verdict="pending_pipeline",
                       complianceState="pending_evaluation", pipelineRulesPending=1)
        response, _ = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                           compliance_record={"schemaName": SCHEMA}, evaluation_result=pending)
        body = body_of(response)
        assert body["verdict"] == "pending_pipeline"
        assert body["pipelineRulesPending"] == 1
        assert body["pipelineRulesWaiting"] == 0

    def test_a_rule_waiting_for_a_running_execution_is_counted(self):
        """A pipeline rule whose workflow's lock another run holds is pending and waiting (D113):
        the answer says so, and names no holder."""
        pending = dict(EVALUATION_RESULT, verdict="pending_pipeline",
                       complianceState="pending_evaluation", pipelineRulesPending=1,
                       pipelineRulesWaiting=1)
        response, _ = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                           compliance_record={"schemaName": SCHEMA}, evaluation_result=pending)
        body = body_of(response)
        assert (body["verdict"], body["pipelineRulesPending"], body["pipelineRulesWaiting"]) == (
            "pending_pipeline", 1, 1)

    def test_the_response_carries_the_schema_version_the_exception_flag_and_the_error_flag(self):
        result = dict(EVALUATION_RESULT, schemaVersion=3, exceptionApplied=True, hasRuleErrors=True,
                      errorRules=["residual-bound"], verdict="quarantined", complianceState="exception")
        response, _ = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                           compliance_record={"schemaName": SCHEMA}, evaluation_result=result)
        assert response["statusCode"] == 200
        body = body_of(response)
        assert body["schemaVersion"] == 3
        assert body["exceptionApplied"] is True
        assert body["hasRuleErrors"] is True
        assert body["verdict"] == "quarantined"
        assert body["complianceState"] == "exception"
        assert set(body) == {"message", "dryRun", "evaluationId", "schemaName", "schemaVersion", "verdict",
                             "complianceState", "exceptionApplied", "hasRuleErrors", "ruleResults",
                             "pipelineRulesPending", "pipelineRulesWaiting"}

    def test_the_flags_default_to_false_and_the_version_to_null(self):
        response, _ = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                           compliance_record={"schemaName": SCHEMA})
        body = body_of(response)
        assert body["schemaVersion"] is None
        assert body["exceptionApplied"] is False
        assert body["hasRuleErrors"] is False

    def test_an_evaluation_whose_every_rule_errored_is_reported_and_opens_no_cascade(self):
        """The evaluation ran (200) but reached no verdict: the caller sees the errored rules and the
        unchanged state, and the downstream cascade is not opened."""
        result = {"evaluationId": "e", "verdict": "error", "complianceState": "compliant",
                  "ruleResults": [{"ruleName": "r", "ruleType": "pipeline", "enforcement": "quarantine",
                                   "passed": False, "status": "error",
                                   "message": "Pipeline execution could not be started"}],
                  "pipelineRulesPending": 0, "schemaVersion": 1, "exceptionApplied": False,
                  "hasRuleErrors": True, "errorRules": ["r"]}
        response, mocks = _run(rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
                               compliance_record={"schemaName": SCHEMA}, evaluation_result=result)
        assert response["statusCode"] == 200
        body = body_of(response)
        assert body["verdict"] == "error"
        assert body["complianceState"] == "compliant"
        assert body["hasRuleErrors"] is True
        assert body["ruleResults"][0]["status"] == "error"
        mocks["cascade"].assert_not_called()

    def test_a_sweep_opens_no_cascade_for_an_errored_evaluation(self):
        result = dict(EVALUATION_RESULT, verdict="error", hasRuleErrors=True)
        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            state_rows=[{"databaseId": DB, "assetId": "a"}], evaluation_result=result)
        assert response["statusCode"] == 200
        assert body_of(response)["assetsTriggered"][0]["verdict"] == "error"
        mocks["cascade"].assert_not_called()

    def test_a_superseded_evaluation_is_refused_with_the_newer_evaluation_message(self):
        response, mocks = _run(
            rest_event("POST", EVALUATE_PATH, ASSET_PARAMS, body={}),
            compliance_record={"schemaName": SCHEMA},
            evaluation_result=_superseded_result("eval-lost"))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == (
            "Evaluation could not run: A newer evaluation of the asset has started")
        mocks["cascade"].assert_not_called()

    def test_the_asset_state_row_is_returned_whole_including_its_evaluation_status(self):
        row = {"databaseId": DB, "assetId": ASSET, "complianceState": "compliant",
               "schemaName": SCHEMA, "lastEvaluationId": "e1",
               "lastEvaluatedAt": "2026-01-01T00:00:00+00:00", "lastEvaluationStatus": "error"}
        response, _ = _run(rest_event("GET", STATE_ASSET_PATH, ASSET_PARAMS), compliance_record=row)
        assert body_of(response) == row


@pytest.mark.unit
class TestSweep:

    def test_a_missing_schema_is_refused(self):
        response, mocks = _run(rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Schema not found"
        mocks["state"].query.assert_not_called()

    def test_bound_assets_are_read_from_the_schema_name_index_a_page_at_a_time(self):
        """The schema's index partition is read a page at a time, following LastEvaluatedKey; within
        a page the pending row is evaluated first, then the rest."""
        pending_row = {"databaseId": DB, "assetId": "p", "complianceState": PENDING}
        state_table = MagicMock()
        state_table.query.side_effect = [
            {"Items": [{"databaseId": DB, "assetId": "a"}], "LastEvaluatedKey": {"k": 1}},
            {"Items": [{"databaseId": DB, "assetId": "b"}, pending_row]},
        ]
        with patch(f"{MOD}.request_to_claims", claims_for(USER)), \
                patch(f"{MOD}.CasbinEnforcer", return_value=enforcer()), \
                patch(f"{MOD}.asset_state_table", state_table), \
                patch(f"{STORE}.load_schema_item", return_value=schema_row()), \
                patch(f"{STORE}.run_evaluation", return_value=EVALUATION_RESULT) as run, \
                patch(f"{TRIGGER}.asset_row_exists", return_value=True), \
                patch(f"{MOD}.check_and_trigger_cascade"):
            response = svc.lambda_handler(
                rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), MagicMock())
        assert [t["assetId"] for t in body_of(response)["assetsTriggered"]] == ["a", "p", "b"]
        assert "NextToken" not in body_of(response)
        queries = state_table.query.call_args_list
        assert len(queries) == 2
        assert all(q.kwargs["IndexName"] == "SchemaNameIndex" for q in queries)
        assert queries[1].kwargs["ExclusiveStartKey"] == {"k": 1}
        assert run.call_count == 3

    def test_sweep_reads_the_whole_schema_partition(self):
        """Pending rows go first by an in-memory order, so the read is the schema's whole index
        partition: no state narrows the key condition."""
        _, mocks = _run(rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}),
                        schema_item=schema_row(),
                        state_rows=[{"databaseId": DB, "assetId": "a", "complianceState": "compliant"}])
        queries = mocks["state"].query.call_args_list
        assert queries
        assert all(_key_equalities(q.kwargs["KeyConditionExpression"]) == {"schemaName": SCHEMA}
                   for q in queries)
        assert all(q.kwargs["IndexName"] == "SchemaNameIndex" for q in queries)

    def test_sweep_evaluates_pending_assets_before_verdict_bearing_ones_under_the_cap(self, monkeypatch):
        """The index sorts `pending_evaluation` after the verdict-bearing states, so a sweep bounded
        below the binding count must reach the pending rows first or never reach them at all."""
        monkeypatch.setattr(svc, "MAX_SWEEP_ASSETS", 2)
        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            state_rows=[{"databaseId": DB, "assetId": "c1", "complianceState": "compliant"},
                        {"databaseId": DB, "assetId": "c2", "complianceState": "compliant"},
                        {"databaseId": DB, "assetId": "waiting", "complianceState": PENDING}])
        assert response["statusCode"] == 200, response
        body = body_of(response)
        evaluated = [t["assetId"] for t in body["assetsTriggered"]]
        assert "waiting" in evaluated
        assert evaluated[0] == "waiting"
        assert len(evaluated) <= 2
        assert body["assetsRemaining"] == 1
        assert body["skipped"] == 0
        assert mocks["run_evaluation"].call_args_list[0].args[:2] == (DB, "waiting")

    def test_sweep_stops_launching_after_the_time_budget_and_reports_the_rest(self, monkeypatch):
        assert svc.SWEEP_TIME_BUDGET_SECONDS < 29
        # The call's start, the check before its first page, the first evaluation; then past it.
        monkeypatch.setattr(svc, "monotonic", _clock(0, 0, 0, svc.SWEEP_TIME_BUDGET_SECONDS + 1))
        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            state_rows=[{"databaseId": DB, "assetId": f"a{i}"} for i in range(3)])
        assert response["statusCode"] == 200, response
        body = body_of(response)
        assert [t["assetId"] for t in body["assetsTriggered"]] == ["a0"]
        assert body["assetsRemaining"] == 2
        assert body["skipped"] == 0
        assert mocks["run_evaluation"].call_count == 1
        assert mocks["cascade"].call_count == 1

    def test_a_sweep_is_bounded_and_reports_the_remainder(self):
        rows = [{"databaseId": DB, "assetId": f"a{i}"} for i in range(svc.MAX_SWEEP_ASSETS + 3)]
        response, mocks = _run(rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}),
                               schema_item=schema_row(), state_rows=rows)
        body = body_of(response)
        assert len(body["assetsTriggered"]) == svc.MAX_SWEEP_ASSETS
        assert body["assetsRemaining"] == 3
        assert body["skipped"] == 0
        assert mocks["run_evaluation"].call_count == svc.MAX_SWEEP_ASSETS

    def test_assets_in_a_database_the_caller_may_not_evaluate_are_skipped_counted_and_not_listed(self):
        """A schema grant does not reach assets in another database: those are neither evaluated
        nor cascaded, are counted under `skipped`, and their ids are absent from the response."""
        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            casbin=_enforcer_denying_database(OTHER_DB),
            state_rows=[{"databaseId": DB, "assetId": "a"},
                        {"databaseId": OTHER_DB, "assetId": "hidden-1"},
                        {"databaseId": DB, "assetId": "b"},
                        {"databaseId": OTHER_DB, "assetId": "hidden-2"}])
        assert response["statusCode"] == 200, response
        body = body_of(response)
        assert [(t["databaseId"], t["assetId"]) for t in body["assetsTriggered"]] == [(DB, "a"), (DB, "b")]
        assert body["skipped"] == 2
        assert body["assetsRemaining"] == 0
        assert OTHER_DB not in response["body"]
        assert "hidden-1" not in response["body"]
        assert "hidden-2" not in response["body"]
        assert [c.args[:2] for c in mocks["run_evaluation"].call_args_list] == [(DB, "a"), (DB, "b")]
        assert [c.args for c in mocks["cascade"].call_args_list] == [(DB, "a"), (DB, "b")]

    def test_a_denied_database_is_not_reported_as_remaining(self):
        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            casbin=_enforcer_denying_database(OTHER_DB),
            state_rows=[{"databaseId": OTHER_DB, "assetId": f"h{i}"} for i in range(3)])
        body = body_of(response)
        assert body["assetsTriggered"] == []
        assert body["skipped"] == 3
        assert body["assetsRemaining"] == 0
        mocks["run_evaluation"].assert_not_called()

    def test_skipped_assets_do_not_consume_the_sweep_bound(self):
        rows = [{"databaseId": OTHER_DB, "assetId": "hidden"}]
        rows += [{"databaseId": DB, "assetId": f"a{i}"} for i in range(svc.MAX_SWEEP_ASSETS + 1)]
        response, mocks = _run(rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}),
                               schema_item=schema_row(), casbin=_enforcer_denying_database(OTHER_DB),
                               state_rows=rows)
        body = body_of(response)
        assert len(body["assetsTriggered"]) == svc.MAX_SWEEP_ASSETS
        assert body["skipped"] == 1
        assert body["assetsRemaining"] == 1

    def test_an_asset_a_newer_evaluation_superseded_is_listed_and_counted_as_superseded(self):
        """A sweep that collides with a trigger evaluation of one asset: that asset's run finds the
        row claimed and does not run. It is listed with verdict `superseded` and counted under
        `superseded` -- not as an error -- and opens no cascade; the other asset is unaffected."""
        def evaluation(database_id, asset_id, schema_name, actor):
            if asset_id == "busy":
                return _superseded_result("eval-lost")
            return dict(EVALUATION_RESULT, evaluationId=f"eval-{asset_id}")

        response, mocks = _run(
            rest_event("POST", SWEEP_PATH, SCHEMA_PARAMS, body={}), schema_item=schema_row(),
            state_rows=[{"databaseId": DB, "assetId": "busy"}, {"databaseId": DB, "assetId": "a"}],
            evaluation_side_effect=evaluation)
        assert response["statusCode"] == 200, response
        body = body_of(response)
        # Neither row was ever evaluated, so they go in key order.
        assert body["assetsTriggered"] == [
            {"databaseId": DB, "assetId": "a", "evaluationId": "eval-a", "verdict": "compliant"},
            {"databaseId": DB, "assetId": "busy", "evaluationId": "eval-lost",
             "verdict": "superseded", "superseded": True},
        ]
        assert body["superseded"] == 1
        assert body["skipped"] == 0
        assert body["assetsRemaining"] == 0
        assert body["message"] == "Sweep triggered for 2 assets"
        assert "error" not in response["body"]
        assert [c.args for c in mocks["cascade"].call_args_list] == [(DB, "a")]
        logged = " ".join(str(c.args[0]) for c in mocks["logger"].info.call_args_list)
        assert "2 triggered (1 superseded by a newer evaluation), 0 skipped as not authorized" in logged


@pytest.mark.unit
class TestListings:

    def test_the_evaluation_history_token_round_trips(self):
        last_key = {"evaluationId": "e2", "databaseId:assetId": f"{DB}:{ASSET}",
                    "evaluatedAt": "2026-01-01T00:00:00+00:00"}
        event = rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS, query_params={"maxItems": "1"})
        response, _ = _run(event, evaluation_rows=[{"evaluationId": "e2"}],
                           evaluation_last_key=last_key)
        token = body_of(response)["NextToken"]
        assert token_cursor(token, event) == last_key

        response, mocks = _run(rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS,
                                          query_params={"maxItems": "1", "startingToken": token}),
                               evaluation_rows=[{"evaluationId": "e1"}])
        assert body_of(response)["evaluations"] == [{"evaluationId": "e1"}]
        query = mocks["evaluation"].query.call_args.kwargs
        assert query["ExclusiveStartKey"] == last_key
        assert query["Limit"] == 1

    @pytest.mark.parametrize("token", [
        {"databaseId": DB, "assetId": ASSET, "complianceState": "compliant"},
        {"offset": 5},
        {"evaluationId": "e2", "databaseId:assetId": f"{DB}:{ASSET}"},
        {"evaluationId": 7, "databaseId:assetId": f"{DB}:{ASSET}", "evaluatedAt": "t"},
        {"evaluationId": "e2", "databaseId:assetId": f"{DB}:another-asset", "evaluatedAt": "t"},
    ], ids=["quarantine-listing-key", "offset-token", "missing-sort-key", "non-string-key",
            "another-assets-key"])
    def test_a_history_token_from_another_listing_is_rejected_before_any_read(self, token):
        """A key that is not the AssetIndex's never reaches ExclusiveStartKey, where DynamoDB would
        fail it as an internal error."""
        response, mocks = _run(with_starting_token(
            rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS), token))
        assert response["statusCode"] == 400
        assert body_of(response)["message"] == "Invalid pagination token"
        mocks["evaluation"].query.assert_not_called()

    def test_the_page_size_is_clamped(self):
        _, mocks = _run(rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS,
                                   query_params={"maxItems": "100000"}))
        assert 1 <= mocks["evaluation"].query.call_args.kwargs["Limit"] <= svc.MAX_EVALUATIONS_PAGE_SIZE
        _, mocks = _run(rest_event("GET", EVALUATIONS_PATH, ASSET_PARAMS,
                                   query_params={"maxItems": "0"}))
        assert mocks["evaluation"].query.call_args.kwargs["Limit"] == 1
