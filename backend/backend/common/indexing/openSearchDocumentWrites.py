# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Single-document writes to an OpenSearch index that keep the document id out of the request path.

The document index and delete APIs put the id in the URL (``PUT /<index>/_doc/<id>``). The client
percent-encodes it, but OpenSearch Serverless decodes the path before it decides which API a request
calls, and refuses with HTTP 403 a write whose decoded path holds a reserved name such as ``_stats``.
A file document's id holds the file path (``build_file_document_id``), so a file such as
``/meta/episodes_stats.jsonl`` was never indexed, and a database or asset id holding such a name
would take every document of that database or asset with it.

These helpers send the same single operation through the bulk API (``POST /<index>/_bulk``), whose
path holds only the index name; the id travels in the request body. The id value does not change, so
every document already in an index is still addressed by the same id, on OpenSearch Serverless and on
a provisioned domain alike (both grant bulk writes with the permission that grants document writes).

A bulk request answers 200 and reports each operation's outcome in its item. A failed item is raised
as the exception the single-document API raises for the same failure: the same class for the status
code, the error type as ``error`` and the error body under ``info["error"]`` with its ``root_cause``,
so a caller's 429 retry and its checks on the error text behave as before.

The opensearchpy import is function-scoped, so importing this module has no OpenSearch side effect.
"""

from typing import Any, Dict, Iterable

_INDEX_ACTION = "index"
_DELETE_ACTION = "delete"


def _item_exception(status: int, error: Any) -> Exception:
    """The exception ``opensearchpy`` raises for a single-document request that failed with ``status``
    and the error body ``error``."""
    from opensearchpy.exceptions import HTTP_EXCEPTIONS, TransportError

    if isinstance(error, dict):
        error_type = error.get("type") or "bulk_item_error"
        error_body = dict(error)
        # A bulk item's error has no root_cause list; the single-document API's error body leads with
        # one, and TransportError.__str__ reads the reason from it.
        error_body.setdefault("root_cause", [{"type": error_type, "reason": error.get("reason")}])
    else:
        error_type = str(error) if error else "bulk_item_error"
        error_body = {"type": error_type, "reason": error_type, "root_cause": [{"type": error_type, "reason": error_type}]}
    return HTTP_EXCEPTIONS.get(status, TransportError)(status, error_type, {"error": error_body, "status": status})


def _single_item_result(response: Any, action: str, ok_statuses: Iterable[int] = ()) -> Dict[str, Any]:
    """The one item of a one-operation bulk ``response``, or the exception its failure maps to."""
    from opensearchpy.exceptions import TransportError

    items = response.get("items") if isinstance(response, dict) else None
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise TransportError(500, "bulk_response_invalid", {"error": "the bulk response holds no single item"})
    result = items[0].get(action)
    if not isinstance(result, dict):
        raise TransportError(500, "bulk_response_invalid", {"error": f"the bulk item holds no {action} result"})
    status = result.get("status")
    if not isinstance(status, int):
        raise TransportError(500, "bulk_response_invalid", {"error": "the bulk item holds no status"})
    if status in ok_statuses:
        return result
    if status >= 300 or result.get("error"):
        raise _item_exception(status, result.get("error"))
    return result


def index_document(client: Any, index: str, doc_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Create or replace document ``doc_id`` in ``index`` with ``body``. Returns the operation's
    result (``result`` is ``created`` or ``updated``); raises as ``client.index`` would on a failure."""
    response = client.bulk(body=[{_INDEX_ACTION: {"_id": doc_id}}, body], index=index)
    return _single_item_result(response, _INDEX_ACTION)


def delete_document(client: Any, index: str, doc_id: str) -> Dict[str, Any]:
    """Delete document ``doc_id`` from ``index``. A document that does not exist counts as deleted
    (``result`` ``not_found``, status 404); any other failure raises as ``client.delete`` would."""
    response = client.bulk(body=[{_DELETE_ACTION: {"_id": doc_id}}], index=index)
    return _single_item_result(response, _DELETE_ACTION, ok_statuses=(404,))
