# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Answer the indexers' one-operation bulk writes through a fake client's ``index`` and ``delete``.

The indexers write a single document through ``POST /<index>/_bulk`` with the id in the body, so no
id reaches the request path (``common/indexing/openSearchDocumentWrites.py``, #2602). Tests written
against a fake client's ``index(index, id, body)`` and ``delete(index, id)`` keep asserting on those:
``bulk_via_single_document_calls`` applies each bulk operation by calling them, and reports the
outcome as the service's bulk item does. An exception the fake raises becomes the item's error, so the
indexer meets it the way it meets a failed item.

For a ``MagicMock`` client call ``route_bulk_to_single_document_calls(client)``; a fake class defines
``bulk(self, body=None, index=None, **_)`` that returns ``bulk_via_single_document_calls(self, body, index)``.
``tests/common/indexing/test_openSearchDocumentWrites.py`` and
``test_osIndexer_reserved_names_in_document_id.py`` test the bulk request itself.
"""

import json

_STATUS_BY_RESULT = {"created": 201, "updated": 200, "deleted": 200, "not_found": 404}


def _operations(body):
    lines = body if isinstance(body, list) else [json.loads(line) for line in body.splitlines() if line.strip()]
    position = 0
    while position < len(lines):
        (action, meta), = lines[position].items()
        if action in ("index", "create", "update"):
            yield action, meta, lines[position + 1]
            position += 2
        else:
            yield action, meta, None
            position += 1


def bulk_via_single_document_calls(client, body, index):
    from opensearchpy.exceptions import TransportError

    items = []
    for action, meta, document in _operations(body):
        target = meta.get("_index", index)
        try:
            if action == "delete":
                returned = client.delete(index=target, id=meta["_id"], ignore=[404])
            else:
                returned = client.index(index=target, id=meta["_id"], body=document)
            result = returned.get("result") if isinstance(returned, dict) else None
            result = result if isinstance(result, str) else ("deleted" if action == "delete" else "created")
            items.append({action: {"_index": target, "_id": meta["_id"], "result": result,
                                   "status": _STATUS_BY_RESULT.get(result, 200)}})
        except TransportError as error:
            status = error.status_code if isinstance(error.status_code, int) else 500
            info = error.info if isinstance(error.info, dict) else {}
            detail = info.get("error") if isinstance(info.get("error"), dict) else {}
            reason = detail.get("reason")
            if reason is None and detail.get("root_cause"):
                reason = detail["root_cause"][0].get("reason")
            items.append({action: {"_index": target, "_id": meta["_id"], "status": status,
                                   "error": {"type": error.error, "reason": reason}}})
    return {"took": 1, "errors": any("error" in next(iter(item.values())) for item in items), "items": items}


def route_bulk_to_single_document_calls(client):
    """Make ``client.bulk`` (a MagicMock) answer through ``client.index`` and ``client.delete``."""
    client.bulk.side_effect = lambda body=None, index=None, **_: bulk_via_single_document_calls(client, body, index)
    return client
