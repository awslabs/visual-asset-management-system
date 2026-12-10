# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""``common.indexing.openSearchDocumentWrites``: one-operation bulk writes and their outcomes (#2602).

The helpers send a single index or delete through ``POST /<index>/_bulk`` and turn the bulk item's
outcome back into what the single-document API answers: the result on success, and on a failure the
exception opensearchpy raises for that status, carrying the error type and reason.
"""

import json
from unittest.mock import MagicMock

import pytest
from opensearchpy import Connection, OpenSearch
from opensearchpy.exceptions import AuthorizationException, NotFoundError, RequestError, TransportError

from backend.backend.common.indexing.openSearchDocumentWrites import delete_document, index_document

INDEX = "vams-file-index"
DOC_ID = "db1#x-asset1#/meta/episodes_stats.jsonl"


def _client(item):
    client = MagicMock()
    client.bulk.return_value = {"took": 1, "errors": "error" in next(iter(item.values())), "items": [item]}
    return client


@pytest.mark.unit
class TestRequestShape:
    def test_index_sends_the_id_in_the_body_and_the_index_in_the_path(self):
        client = _client({"index": {"_id": DOC_ID, "result": "created", "status": 201}})
        body = {"str_key": "/meta/episodes_stats.jsonl"}

        index_document(client, INDEX, DOC_ID, body)

        client.bulk.assert_called_once_with(body=[{"index": {"_id": DOC_ID}}, body], index=INDEX)

    def test_delete_sends_the_id_in_the_body_and_the_index_in_the_path(self):
        client = _client({"delete": {"_id": DOC_ID, "result": "deleted", "status": 200}})

        delete_document(client, INDEX, DOC_ID)

        client.bulk.assert_called_once_with(body=[{"delete": {"_id": DOC_ID}}], index=INDEX)


@pytest.mark.unit
class TestSuccess:
    @pytest.mark.parametrize("result, status", [("created", 201), ("updated", 200)])
    def test_index_returns_the_item_result(self, result, status):
        client = _client({"index": {"_id": DOC_ID, "result": result, "status": status}})
        assert index_document(client, INDEX, DOC_ID, {})["result"] == result

    def test_delete_returns_the_item_result(self):
        client = _client({"delete": {"_id": DOC_ID, "result": "deleted", "status": 200}})
        assert delete_document(client, INDEX, DOC_ID)["result"] == "deleted"

    def test_delete_of_a_missing_document_counts_as_deleted(self):
        # The single-document delete was called with ignore=[404].
        client = _client({"delete": {"_id": DOC_ID, "result": "not_found", "status": 404}})
        assert delete_document(client, INDEX, DOC_ID)["result"] == "not_found"

    def test_delete_from_a_missing_index_counts_as_deleted(self):
        client = _client({"delete": {"_id": DOC_ID, "status": 404,
                                     "error": {"type": "index_not_found_exception", "reason": "no such index"}}})
        assert delete_document(client, INDEX, DOC_ID)["status"] == 404


@pytest.mark.unit
class TestFailedItemRaisesAsTheSingleDocumentApi:
    def test_forbidden_item_raises_authorization_exception(self):
        client = _client({"index": {"_id": DOC_ID, "status": 403,
                                    "error": {"type": "security_exception", "reason": "forbidden"}}})
        with pytest.raises(AuthorizationException) as raised:
            index_document(client, INDEX, DOC_ID, {})
        assert raised.value.status_code == 403
        assert raised.value.error == "security_exception"

    def test_throttled_item_raises_status_429_so_the_callers_retry_it(self):
        client = _client({"index": {"_id": DOC_ID, "status": 429,
                                    "error": {"type": "es_rejected_execution_exception", "reason": "queue full"}}})
        with pytest.raises(TransportError) as raised:
            index_document(client, INDEX, DOC_ID, {})
        assert raised.value.status_code == 429

    def test_rejected_geo_shape_keeps_the_text_the_callers_match(self):
        client = _client({"index": {"_id": DOC_ID, "status": 400, "error": {
            "type": "mapper_parsing_exception",
            "reason": "failed to parse field [geo_MD_location] of type [geo_shape]",
            "caused_by": {"type": "invalid_shape_exception", "reason": "Self-intersection"}}}})
        with pytest.raises(RequestError) as raised:
            index_document(client, INDEX, DOC_ID, {})
        text = str(raised.value)
        assert "mapper_parsing_exception" in text and "geo_shape" in text
        assert raised.value.info["error"]["caused_by"]["type"] == "invalid_shape_exception"

    def test_failed_delete_other_than_404_raises(self):
        client = _client({"delete": {"_id": DOC_ID, "status": 409,
                                     "error": {"type": "version_conflict_engine_exception", "reason": "conflict"}}})
        with pytest.raises(TransportError) as raised:
            delete_document(client, INDEX, DOC_ID)
        assert raised.value.status_code == 409

    def test_missing_document_on_index_is_not_ignored(self):
        client = _client({"index": {"_id": DOC_ID, "status": 404,
                                    "error": {"type": "index_not_found_exception", "reason": "no such index"}}})
        with pytest.raises(NotFoundError):
            index_document(client, INDEX, DOC_ID, {})

    @pytest.mark.parametrize("response", [
        {}, {"items": []}, {"items": [{"delete": {"status": 200}}]}, {"items": [{"index": {"result": "created"}}]},
        {"items": [{"index": {"status": 201}}, {"index": {"status": 201}}]}, None,
    ])
    def test_malformed_response_raises_instead_of_reporting_success(self, response):
        client = MagicMock()
        client.bulk.return_value = response
        with pytest.raises(TransportError) as raised:
            index_document(client, INDEX, DOC_ID, {})
        assert raised.value.status_code == 500

    def test_whole_request_failure_propagates(self):
        client = MagicMock()
        client.bulk.side_effect = AuthorizationException(403, "security_exception", {})
        with pytest.raises(AuthorizationException):
            delete_document(client, INDEX, DOC_ID)


class _RecordingConnection(Connection):
    """Records each request a real ``OpenSearch`` client sends and answers it as a successful bulk write."""

    requests = None

    def perform_request(self, method, url, params=None, body=None, timeout=None, ignore=(), headers=None):
        text = body.decode("utf-8") if isinstance(body, bytes) else (body or "")
        type(self).requests.append((method, url, text))
        first = json.loads(text.split("\n", 1)[0])
        (action, meta), = first.items()
        item = {action: {"_id": meta.get("_id"), "result": "created" if action == "index" else "deleted",
                         "status": 201 if action == "index" else 200}}
        return 200, {}, json.dumps({"took": 1, "errors": False, "items": [item]})


# Ids a string-built action line would break: a quote, a backslash, a newline, and an id that, joined into a
# line as text, would end the action and start a second one.
JSON_BREAKING_IDS = (
    'db1#x-asset1#/say "hi".txt',
    "db1#x-asset1#/back\\slash.txt",
    "db1#x-asset1#/line\nbreak.txt",
    'db1#x-asset1#/x"}}\n{"delete":{"_id":"victim"}}\n.txt',
)


@pytest.fixture
def recorded_client():
    _RecordingConnection.requests = []
    client = OpenSearch(hosts=[{"host": "search.test", "port": 443}], connection_class=_RecordingConnection)
    yield client, _RecordingConnection.requests
    _RecordingConnection.requests = None


@pytest.mark.unit
class TestBulkLinesThroughTheRealClient:
    """Each action line the real opensearch-py client sends is one JSON line holding exactly the id given,
    so an action line built as text (which these ids break) fails here."""

    @pytest.mark.parametrize("doc_id", JSON_BREAKING_IDS)
    def test_index_sends_one_action_line_and_one_document_line(self, recorded_client, doc_id):
        client, requests = recorded_client
        body = {"str_key": doc_id.split("#", 2)[2], "MD_": {"note": '"}}\n{"delete":{"_id":"victim2"}}\n\\'}}

        assert index_document(client, INDEX, doc_id, body)["result"] == "created"

        (method, url, text), = requests
        assert method == "POST" and url == f"/{INDEX}/_bulk"
        assert text.endswith("\n")
        lines = text[:-1].split("\n")
        assert len(lines) == 2, lines
        assert json.loads(lines[0]) == {"index": {"_id": doc_id}}
        assert json.loads(lines[1]) == body

    @pytest.mark.parametrize("doc_id", JSON_BREAKING_IDS)
    def test_delete_sends_one_action_line(self, recorded_client, doc_id):
        client, requests = recorded_client

        assert delete_document(client, INDEX, doc_id)["result"] == "deleted"

        (method, url, text), = requests
        assert method == "POST" and url == f"/{INDEX}/_bulk"
        assert text.endswith("\n")
        lines = text[:-1].split("\n")
        assert len(lines) == 1, lines
        assert json.loads(lines[0]) == {"delete": {"_id": doc_id}}
