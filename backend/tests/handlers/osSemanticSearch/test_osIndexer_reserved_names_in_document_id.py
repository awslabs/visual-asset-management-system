# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""No document id reaches the request path of an indexer write (#2602).

A file document's id is ``{databaseId}#{assetId}#{filePath}`` and an asset document's is
``{databaseId}#{assetId}``. The single-document APIs put that id in the path
(``PUT /<index>/_doc/<id>``); the client percent-encodes it, but OpenSearch Serverless decodes the path
and refuses with HTTP 403 a write whose path then holds a reserved name such as ``_stats``, so a file
named ``episodes_stats.jsonl`` was never indexed. The indexers now write through
``POST /<index>/_bulk`` with the id in the body.

These tests drive the real indexer functions through a real ``opensearchpy.OpenSearch`` client whose
connection records each request instead of sending it, and check that the decoded request path holds
only the index name and ``_bulk``, and that the id in the body is the id value the indexers always used,
so documents already in an index are still found and replaced.
"""

import json
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest
from opensearchpy import Connection, OpenSearch

from tests.handlers.osSemanticSearch.test_osIndexer_batch_failure_reporting import _load_indexer

# Reserved names of the OpenSearch REST API. ``_stats`` is the one seen refused on OpenSearch
# Serverless; the others are listed so no reserved name can reach a write path either.
RESERVED_NAMES = (
    "_stats", "_search", "_bulk", "_doc", "_update", "_mapping", "_mappings", "_settings", "_cat",
    "_cluster", "_nodes", "_count", "_msearch", "_mget", "_refresh", "_flush", "_alias", "_aliases",
    "_analyze", "_source", "_create", "_explain", "_validate", "_delete_by_query", "_update_by_query",
    "_plugins", "_tasks", "_field_caps", "_search_shards", "_segments", "_recovery", "_cache",
    "_forcemerge", "_open", "_close", "_rollover", "_termvectors", "_pit",
)

# Where a reserved name can sit in a file path: inside a name, as a folder and as a whole file name.
PATH_SHAPES = ("/meta/episodes{name}.jsonl", "/{name}/part.txt", "/meta/{name}")

DATABASE_ID = "db-reserved"
ASSET_ID = "x-asset-reserved"


class _RecordingConnection(Connection):
    """Answers every request as the service would answer a successful write, and records it."""

    requests = None

    def perform_request(self, method, url, params=None, body=None, timeout=None, ignore=(), headers=None):
        text = body.decode("utf-8") if isinstance(body, bytes) else (body or "")
        type(self).requests.append((method, url, text))
        if url.endswith("/_bulk"):
            lines = [json.loads(line) for line in text.splitlines() if line.strip()]
            (action, meta), = lines[0].items()
            item = {action: {"_id": meta["_id"], "result": "created" if action == "index" else "deleted",
                             "status": 201 if action == "index" else 200}}
            return 200, {}, json.dumps({"took": 1, "errors": False, "items": [item]})
        # The single-document API the indexers used before #2602.
        return 200, {}, json.dumps({"result": "created" if method in ("PUT", "POST") else "deleted"})


@pytest.fixture
def recorded():
    _RecordingConnection.requests = []
    client = OpenSearch(hosts=[{"host": "search.test", "port": 443}], connection_class=_RecordingConnection)
    manager = MagicMock()
    manager.is_available.return_value = True
    manager.get_client.return_value = client
    yield manager, _RecordingConnection.requests
    _RecordingConnection.requests = None


def _write_paths(requests):
    """The decoded path of every request, without its query string."""
    return [unquote(url.split("?", 1)[0]) for _method, url, _body in requests]


def _ids_in_bodies(requests):
    ids = []
    for _method, url, body in requests:
        for line in body.splitlines():
            entry = json.loads(line) if line.strip() else {}
            for action in ("index", "delete"):
                if isinstance(entry.get(action), dict) and "_id" in entry[action]:
                    ids.append(entry[action]["_id"])
    return ids


@pytest.fixture
def fileIndexer():
    return _load_indexer("osFileIndexer")


@pytest.fixture
def assetIndexer():
    return _load_indexer("osAssetIndexer")


@pytest.mark.unit
class TestFileDocumentWrites:
    @pytest.mark.parametrize("shape", PATH_SHAPES)
    @pytest.mark.parametrize("name", RESERVED_NAMES)
    def test_index_keeps_the_id_out_of_the_path(self, fileIndexer, recorded, name, shape):
        manager, requests = recorded
        file_path = shape.format(name=name)
        document = fileIndexer.FileDocumentModel(str_key=file_path, str_databaseid=DATABASE_ID, str_assetid=ASSET_ID)
        fileIndexer.opensearch_manager = manager

        assert fileIndexer.index_file_document(document) is True

        index = fileIndexer.opensearch_file_index
        assert _write_paths(requests) == [f"/{index}/_bulk"], (
            f"the write for {file_path} put the document id in the request path: {_write_paths(requests)}")
        assert _ids_in_bodies(requests) == [f"{DATABASE_ID}#{ASSET_ID}#{file_path}"]

    @pytest.mark.parametrize("name", RESERVED_NAMES)
    def test_delete_keeps_the_id_out_of_the_path(self, fileIndexer, recorded, name):
        manager, requests = recorded
        file_path = f"/meta/episodes{name}.jsonl"
        fileIndexer.opensearch_manager = manager

        assert fileIndexer.delete_file_document(DATABASE_ID, ASSET_ID, file_path) is True

        assert _write_paths(requests) == [f"/{fileIndexer.opensearch_file_index}/_bulk"]
        assert _ids_in_bodies(requests) == [f"{DATABASE_ID}#{ASSET_ID}#{file_path}"]

    def test_orphan_cleanup_deletes_keep_the_id_out_of_the_path(self, fileIndexer, recorded):
        manager, requests = recorded
        orphan_id = f"{DATABASE_ID}#{ASSET_ID}#/meta/episodes_stats.jsonl"
        client = manager.get_client.return_value
        searches = iter([{"hits": {"hits": [{"_id": orphan_id}]}}, {"hits": {"hits": []}}])
        client.search = lambda **_: next(searches)
        fileIndexer.opensearch_manager = manager

        assert fileIndexer.delete_file_documents_by_asset_and_path(
            ASSET_ID, "/meta/episodes_stats.jsonl", "bucket", "prefix/") == 1

        assert _write_paths(requests) == [f"/{fileIndexer.opensearch_file_index}/_bulk"]
        assert _ids_in_bodies(requests) == [orphan_id]

    def test_long_path_keeps_its_shortened_id(self, fileIndexer, recorded):
        # The id value is the one build_file_document_id always produced, shortening included.
        manager, requests = recorded
        file_path = "/_stats/" + "a" * 600 + ".txt"
        document = fileIndexer.FileDocumentModel(str_key=file_path, str_databaseid=DATABASE_ID, str_assetid=ASSET_ID)
        fileIndexer.opensearch_manager = manager

        assert fileIndexer.index_file_document(document) is True

        assert _ids_in_bodies(requests) == [fileIndexer.build_file_document_id(DATABASE_ID, ASSET_ID, file_path)]
        assert _write_paths(requests) == [f"/{fileIndexer.opensearch_file_index}/_bulk"]


@pytest.mark.unit
class TestAssetDocumentWrites:
    @pytest.mark.parametrize("name", RESERVED_NAMES)
    def test_index_keeps_the_id_out_of_the_path(self, assetIndexer, recorded, name):
        # A database id may hold a reserved name (ids allow '_'), and every document id starts with it.
        manager, requests = recorded
        database_id = f"lab{name}"
        document = assetIndexer.AssetDocumentModel(str_databaseid=database_id, str_assetid=ASSET_ID)
        assetIndexer.opensearch_manager = manager

        assert assetIndexer.index_asset_document(document) is True

        assert _write_paths(requests) == [f"/{assetIndexer.opensearch_asset_index}/_bulk"]
        assert _ids_in_bodies(requests) == [f"{database_id}#{ASSET_ID}"]

    @pytest.mark.parametrize("name", RESERVED_NAMES)
    def test_delete_keeps_the_id_out_of_the_path(self, assetIndexer, recorded, name):
        manager, requests = recorded
        database_id = f"lab{name}"
        assetIndexer.opensearch_manager = manager

        assert assetIndexer.delete_asset_document(database_id, ASSET_ID) is True

        assert _write_paths(requests) == [f"/{assetIndexer.opensearch_asset_index}/_bulk"]
        assert _ids_in_bodies(requests) == [f"{database_id}#{ASSET_ID}"]
