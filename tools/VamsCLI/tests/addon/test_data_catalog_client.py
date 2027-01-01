# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""APIClient methods for the Asset Data Catalog add-on routes: calls, error mapping, refusal texts."""

import ast
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from vamscli import addon_constants
from vamscli.addon_constants import (
    DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE,
    DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE,
    EDH_QUOTA_REACHED_API_MESSAGE,
)
from vamscli.utils import api_client as api_client_module
from vamscli.utils.addon.data_catalog_exceptions import (
    DATA_CATALOG_ERROR_CLASSES,
    DataCatalogBytesBudgetExceededError,
    DataCatalogConcurrencyLimitError,
    DataCatalogConflictError,
    DataCatalogNotEnabledError,
    DataCatalogTablesNotRegisteredError,
    DataCatalogQueryError,
    DataCatalogQueryNotFoundError,
    DataCatalogScopeTooLargeError,
)
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import (
    APIError,
    BusinessLogicError,
    RateLimitExceededError,
    RequestBlockedError,
    RetryExhaustedError,
    error_type_name,
)

MODELS = Path(__file__).resolve().parents[4] / "backend/backend/models/addon/assetDataCatalog.py"
QUERY = {"table": "imu", "select": [{"kind": "column", "ref": {"column": "t"}}]}
A = "/addon/data-catalog/database/db1/assets/a1"
JOB = {"jobId": "01KDA1B2C3D4E5F6G7H8J9K0MN", "kind": "addon.assetDataCatalog.query", "state": "SUCCEEDED",
       "databaseId": "db1", "assetId": "a1", "createdAt": "2027-01-01T00:00:00Z", "endedAt": "2027-01-01T00:00:05Z",
       "params": {"databaseId": "db1", "assetId": "a1", "query": {"table": "imu", "mode": "rows"}},
       "progress": {"mode": "rows", "assetCount": 1, "dataScannedInBytes": 42, "warnings": ["w"]}}
KIND = "addon.assetDataCatalog.query"
QUERY_JOB_CALLS = [  # A catalog query is a core job: start, status and cancel are the job routes.
    # A query starts on the add-on's own create routes (the body is the query), not on POST /jobs.
    ("query_asset_data_catalog", ("db1", "a1", QUERY), "post", f"{A}/queries", {"json": QUERY}),
    ("query_database_data_catalog", ("db1", QUERY), "post", "/addon/data-catalog/database/db1/queries",
     {"json": QUERY}),
    ("get_data_catalog_query", (JOB["jobId"],), "get", f"/jobs/{JOB['jobId']}", {}),
    ("cancel_data_catalog_query", (JOB["jobId"],), "post", f"/jobs/{JOB['jobId']}/cancel", {}),
]
CALLS = [  # (method, args, verb, path, extra kwargs)
    ("get_asset_data_catalog_status", ("db1", "a1"), "get", f"{A}/status", {}),
    ("get_asset_data_catalog_schema", ("db1", "a1"), "get", f"{A}/schema", {}),
    ("reprocess_asset_data_catalog", ("db1", "a1"), "post", f"{A}/reprocess", {"json": {}}),
    ("reprocess_asset_data_catalog", ("db1", "a1", "/runs/a.csv"), "post", f"{A}/reprocess",
     {"json": {"relativeFileKey": "/runs/a.csv"}}),
    ("get_database_data_catalog_schema", ("db1",), "get", "/addon/data-catalog/database/db1/schema", {}),
    ("get_data_catalog_query_results", ("q1",), "get", "/addon/data-catalog/queries/q1/results", {"params": {}}),
    ("get_data_catalog_query_results", ("q1", "tok", 50), "get", "/addon/data-catalog/queries/q1/results",
     {"params": {"startingToken": "tok", "pageSize": 50}}),
    ("resolve_data_catalog_query_files", ("q1",), "post", "/addon/data-catalog/queries/q1/resolve", {"json": {}}),
    ("resolve_data_catalog_query_files", ("q1", "tok", 50), "post", "/addon/data-catalog/queries/q1/resolve",
     {"json": {"startingToken": "tok", "pageSize": 50}}),
]


def _response(status, body, headers=None):
    r = requests.Response()
    r.status_code, r._content, r.url = status, json.dumps(body).encode("utf-8"), "https://api.example.com/x"
    r.headers.update({"Content-Type": "application/json", **(headers or {})})
    return r


@pytest.fixture
def offline_client():
    with patch.object(APIClient, "_validate_token_before_request"), \
         patch.object(APIClient, "_get_headers", return_value={}):
        yield APIClient("https://api.example.com", profile_manager=Mock())


def _retry_config(should_retry):
    config = Mock()
    config.should_retry.return_value = should_retry
    config.calculate_delay.return_value = 0
    config.sleep_with_progress = Mock()
    config.max_retry_attempts = 5
    return config


class TestDataCatalogClientCalls:
    @pytest.mark.parametrize("method,args,verb,path,extra", CALLS)
    def test_each_method_calls_its_route(self, offline_client, method, args, verb, path, extra):
        with patch.object(APIClient, verb) as sent:
            sent.return_value.json.return_value = {"ok": True}
            assert getattr(offline_client, method)(*args) == {"ok": True}
        sent.assert_called_once_with(path, include_auth=True, raise_http_errors=True, **extra)

    @pytest.mark.parametrize("method,args,verb,path,extra", QUERY_JOB_CALLS)
    def test_the_query_start_status_and_cancel_are_core_job_calls(self, offline_client, method, args, verb, path,
                                                                  extra):
        with patch.object(APIClient, verb) as sent:
            sent.return_value.json.return_value = JOB
            answer = getattr(offline_client, method)(*args)
        sent.assert_called_once_with(path, include_auth=True, raise_http_errors=True, **extra)
        assert answer["queryId"] == answer["jobId"] == JOB["jobId"] and answer["status"] == "SUCCEEDED"
        assert answer["scope"] == {"databaseId": "db1", "assetId": "a1", "assetCount": 1}
        assert answer["mode"] == "rows" and answer["dataScannedInBytes"] == 42 and answer["warnings"] == ["w"]

    def test_a_failed_query_job_carries_its_code_and_a_missing_one_is_query_not_found(self, offline_client):
        failed = {**JOB, "state": "FAILED", "stateReason": "DATA_CATALOG_QUERY_FAILED"}
        with patch("requests.Session.request", return_value=_response(200, failed)):
            assert offline_client.get_data_catalog_query(JOB["jobId"])["code"] == "DATA_CATALOG_QUERY_FAILED"
        with patch("requests.Session.request", return_value=_response(404, {"message": "Job not found"})):
            with pytest.raises(DataCatalogQueryNotFoundError):
                offline_client.get_data_catalog_query(JOB["jobId"])

    def test_a_path_value_stays_one_segment(self, offline_client):
        with patch.object(APIClient, "get") as sent:
            sent.return_value.json.return_value = {}
            offline_client.get_asset_data_catalog_status("db/1", "a?1")
        assert sent.call_args.args[0] == "/addon/data-catalog/database/db%2F1/assets/a%3F1/status"

    def test_a_query_429_issues_one_request_and_never_sleeps(self, offline_client):
        body = {"message": DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE, "code": "DATA_CATALOG_CONCURRENCY_LIMIT",
                "retryAfterSeconds": 5}
        with patch("requests.Session.request", return_value=_response(429, body, {"Retry-After": "5"})) as sent, \
             patch("vamscli.utils.retry_config.time.sleep") as slept:
            with pytest.raises(DataCatalogConcurrencyLimitError) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert sent.call_count == 1
        slept.assert_not_called()
        assert excinfo.value.retry_after_seconds == 5
        assert excinfo.value.json_fields == {"code": "DATA_CATALOG_CONCURRENCY_LIMIT", "retryAfterSeconds": 5}

    def test_a_429_that_is_not_a_registered_refusal_keeps_the_throttle_loop(self, offline_client):
        config = Mock()
        config.should_retry.side_effect = [True, False]
        config.calculate_delay.return_value = 0.1
        config.sleep_with_progress = Mock()
        config.max_retry_attempts = 5
        with patch("vamscli.utils.api_client.get_retry_config", return_value=config), \
             patch("requests.Session.request",
                   side_effect=[_response(429, {}), _response(200, {"jobId": "q1", "state": "QUEUED"})]) as sent:
            assert offline_client.query_database_data_catalog("db1", QUERY)["status"] == "QUEUED"
        assert sent.call_count == 2

    def test_results_keep_every_digit(self, offline_client):
        body = {"columns": [], "rows": [["1730000000123456789", 9007199254740993, 0.1]], "NextToken": None}
        with patch("requests.Session.request", return_value=_response(200, body)):
            assert offline_client.get_data_catalog_query_results("q1") == body


class TestDataCatalogErrorMapping:
    @pytest.mark.parametrize("status,code,error_class", [
        (400, "DATA_CATALOG_NOT_ENABLED_FOR_ASSET", DataCatalogNotEnabledError),
        (400, "DATA_CATALOG_CATALOG_FOLDER_CONFLICT", DataCatalogConflictError),
        (400, "DATA_CATALOG_TABLES_NOT_REGISTERED", DataCatalogTablesNotRegisteredError),
        (400, "DATA_CATALOG_QUERY_INVALID", DataCatalogQueryError),
        (400, "DATA_CATALOG_SCOPE_TOO_LARGE", DataCatalogScopeTooLargeError),
        (404, "DATA_CATALOG_QUERY_NOT_FOUND", DataCatalogQueryNotFoundError),
        (429, "DATA_CATALOG_CONCURRENCY_LIMIT", DataCatalogConcurrencyLimitError),
        (429, "DATA_CATALOG_BYTES_BUDGET_EXCEEDED", DataCatalogBytesBudgetExceededError),
    ])
    def test_error_code_maps_to_its_class(self, offline_client, status, code, error_class):
        message = {
            "DATA_CATALOG_CONCURRENCY_LIMIT": DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE,
            "DATA_CATALOG_BYTES_BUDGET_EXCEEDED": DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE,
        }.get(code, "m")
        with patch("requests.Session.request", return_value=_response(status, {"message": message, "code": code})):
            with pytest.raises(error_class) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert isinstance(excinfo.value, BusinessLogicError)
        assert str(excinfo.value) == message
        assert excinfo.value.json_fields["code"] == code
        assert error_type_name(excinfo.value) == error_class.__name__

    def test_the_mapping_names_exactly_the_ten_codes(self):
        assert set(DATA_CATALOG_ERROR_CLASSES) == {
            "DATA_CATALOG_NOT_ENABLED_FOR_ASSET", "DATA_CATALOG_CATALOG_FOLDER_CONFLICT",
            "DATA_CATALOG_TABLES_NOT_REGISTERED",
            "DATA_CATALOG_QUERY_INVALID", "DATA_CATALOG_SCOPE_TOO_LARGE", "DATA_CATALOG_QUERY_NOT_FOUND",
            "DATA_CATALOG_CONCURRENCY_LIMIT", "DATA_CATALOG_BYTES_BUDGET_EXCEEDED",
            "ROS2_KIND_NOT_ENABLED", "ROS2_ACTIVE_JOB_LIMIT"}

    def test_a_table_read_in_place_keeps_its_reason_and_message(self, offline_client):
        # Deploy smoke L1: the API says why instead of "Unknown table"; --json-output and MCP keep the reason.
        message = "This table reads files in place and cannot be queried across assets. Query it from its asset."
        body = {"message": message, "code": "DATA_CATALOG_QUERY_INVALID", "reason": "tableNotJoinable"}
        with patch("requests.Session.request", return_value=_response(400, body)):
            with pytest.raises(DataCatalogQueryError) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert str(excinfo.value) == message
        assert excinfo.value.json_fields == {"code": "DATA_CATALOG_QUERY_INVALID", "reason": "tableNotJoinable"}

    def test_an_answer_without_a_reason_adds_none(self, offline_client):
        body = {"message": "Unknown table", "code": "DATA_CATALOG_QUERY_INVALID", "reason": ["not", "text"]}
        with patch("requests.Session.request", return_value=_response(400, body)):
            with pytest.raises(DataCatalogQueryError) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert excinfo.value.json_fields == {"code": "DATA_CATALOG_QUERY_INVALID"}

    def test_a_message_under_another_key_is_read(self, offline_client):
        body = {"Message": "m2", "code": "DATA_CATALOG_QUERY_INVALID"}
        with patch("requests.Session.request", return_value=_response(400, body)):
            with pytest.raises(DataCatalogQueryError) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert str(excinfo.value) == "m2"

    def test_bytes_budget_reads_retry_after_from_the_header_when_the_body_has_none(self, offline_client):
        body = {"message": DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE, "code": "DATA_CATALOG_BYTES_BUDGET_EXCEEDED"}
        with patch("requests.Session.request",
                   return_value=_response(429, body, {"Retry-After": "1234"})) as sent:
            with pytest.raises(DataCatalogBytesBudgetExceededError) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert sent.call_count == 1
        assert excinfo.value.retry_after_seconds == 1234
        assert excinfo.value.json_fields == {"code": "DATA_CATALOG_BYTES_BUDGET_EXCEEDED", "retryAfterSeconds": 1234}

    def test_a_429_without_a_data_catalog_message_is_the_ordinary_throttle(self, offline_client):
        with patch("vamscli.utils.api_client.get_retry_config", return_value=_retry_config(False)), \
             patch("requests.Session.request", return_value=_response(429, {"message": "Too Many Requests"})) as sent:
            with pytest.raises(RetryExhaustedError):
                offline_client.query_database_data_catalog("db1", QUERY)
        assert sent.call_count == 1

    def test_a_registered_message_without_its_code_is_a_rate_limit_error(self, offline_client):
        body = {"message": DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE}
        with patch("requests.Session.request", return_value=_response(429, body)) as sent:
            with pytest.raises(RateLimitExceededError) as excinfo:
                offline_client.query_database_data_catalog("db1", QUERY)
        assert sent.call_count == 1
        assert str(excinfo.value) == DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE

    def test_a_400_without_a_data_catalog_code_is_an_api_error(self, offline_client):
        with patch("requests.Session.request", return_value=_response(400, {"message": "Invalid request"})):
            with pytest.raises(APIError, match="Invalid request"):
                offline_client.query_database_data_catalog("db1", QUERY)

    def test_a_waf_block_keeps_the_client_classification(self, offline_client):
        body = {"message": "Request blocked by the deployment's AWS WAF web ACL", "blockedBy": "waf",
                "requestId": "r-1"}
        with patch("requests.Session.request", return_value=_response(403, body)):
            with pytest.raises(RequestBlockedError) as excinfo:
                offline_client.get_data_catalog_query("q1")
        assert excinfo.value.json_fields["blockedBy"] == "waf"


def _add_on_messages():
    for node in ast.walk(ast.parse(MODELS.read_text(encoding="utf-8"))):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "DATA_CATALOG_ERROR_MESSAGES":
            consts = {}
            for n in ast.walk(ast.parse(MODELS.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                    for t in n.targets:
                        consts[getattr(t, "id", None)] = n.value.value
            return {consts[k.id]: ast.literal_eval(v) for k, v in zip(node.value.keys, node.value.values)}
    raise AssertionError("DATA_CATALOG_ERROR_MESSAGES not found")


class TestDataCatalogRefusalMessages:
    def test_the_cli_matches_the_add_ons_429_texts(self):
        messages = _add_on_messages()
        assert messages["DATA_CATALOG_CONCURRENCY_LIMIT"] == DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE
        assert messages["DATA_CATALOG_BYTES_BUDGET_EXCEEDED"] == DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE

    def test_both_texts_are_registered_refusals(self):
        for text in (DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE, DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE,
                     EDH_QUOTA_REACHED_API_MESSAGE):
            assert text in addon_constants.ADDON_BUSINESS_REFUSAL_429_MESSAGES
            assert text in api_client_module._BUSINESS_REFUSAL_429_MESSAGES



def test_a_query_jobs_union_counts_reach_the_query_shape():
    """#3181 through the job: the job's progress counts become the status body the command prints."""
    from vamscli.utils.addon.data_catalog_api_client import query_from_job
    body = query_from_job({"jobId": "J", "state": "RUNNING", "databaseId": "db1", "assetId": None,
                           "progress": {"mode": "rows", "assetCount": 2, "assetsIncluded": 2, "assetsReadable": 3,
                                        "assetsExcluded": {"outOfTimeRange": 1}}})
    assert body["assetsIncluded"] == 2 and body["assetsReadable"] == 3
    assert body["assetsExcluded"] == {"outOfTimeRange": 1}
    plain = query_from_job({"jobId": "J", "state": "RUNNING", "progress": {"assetsIncluded": True}})
    assert "assetsIncluded" not in plain and "assetsExcluded" not in plain



def test_a_query_jobs_refusal_reason_is_read_from_its_details():
    """Core Jobs contract item 37: a job refusal carries the reason under `details`."""
    from unittest.mock import Mock
    from vamscli.utils.addon.data_catalog_api_client import _error_reason
    response = Mock(content=b"x")
    response.json.return_value = {"message": "m", "code": "DATA_CATALOG_QUERY_INVALID",
                                  "details": {"reason": "tableNotJoinable"}}
    assert _error_reason(response) == "tableNotJoinable"
    response.json.return_value = {"message": "m", "code": "DATA_CATALOG_QUERY_INVALID", "reason": "tableNotJoinable"}
    assert _error_reason(response) == "tableNotJoinable"
    response.json.return_value = {"message": "m", "details": {"reason": 3}}
    assert _error_reason(response) is None
