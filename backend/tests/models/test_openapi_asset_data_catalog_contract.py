# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Contract of the Asset Data Catalog asset and database routes (status, schema, reprocess, database schema) in documentation/VAMS_API.yaml
with the route lane and the models: every route is documented, the error code enum equals the constants, the
list bounds equal the model bounds, and the 409 of a disconnected bucket is on the asset schema and reprocess routes only. The query start and
query status routes are documented too; the results and resolve routes are documented with their handler."""

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from common.addonApiRoutes import (  # noqa: E402
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS,
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
    API_ADDON_DATA_CATALOG_ASSET_STATUS,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA,
    API_ADDON_DATA_CATALOG_QUERY,
)
from models.addon import assetDataCatalog as models  # noqa: E402

pytestmark = pytest.mark.unit

SPEC_PATH = Path(__file__).resolve().parents[3] / "documentation" / "VAMS_API.yaml"
ROUTES = (API_ADDON_DATA_CATALOG_ASSET_STATUS, API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
          API_ADDON_DATA_CATALOG_ASSET_REPROCESS, API_ADDON_DATA_CATALOG_DATABASE_SCHEMA,
          API_ADDON_DATA_CATALOG_ASSET_QUERIES, API_ADDON_DATA_CATALOG_DATABASE_QUERIES, API_ADDON_DATA_CATALOG_QUERY)


@pytest.fixture(scope="module")
def spec():
    return yaml.safe_load(SPEC_PATH.read_text())


def test_every_asset_and_database_route_is_documented(spec):
    for route in ROUTES:
        for method in route.methods:
            assert method.lower() in spec["paths"][route.path], (route.path, method)


def test_control_every_mapped_path_exists(spec):
    assert all(route.path in spec["paths"] for route in ROUTES)
    assert len([p for p in spec["paths"] if "/addon/data-catalog/" in p]) >= len(ROUTES)


def test_error_code_enum_matches_the_constants(spec):
    schema = spec["components"]["schemas"]["DataCatalogErrorResponse"]
    constants = {value for name, value in vars(models).items() if name.startswith("ERROR_CODE_DATA_CATALOG_")}
    assert set(schema["properties"]["code"]["enum"]) == constants
    assert all(re.fullmatch(r"[A-Z_]+", value) for value in constants)
    assert "errorCode" not in schema["properties"]


def test_list_bounds_match_models(spec):
    schemas = spec["components"]["schemas"]
    assert schemas["DataCatalogAssetStatusResponse"]["properties"]["tables"]["maxItems"] == 65
    assert schemas["DataCatalogAssetSchemaResponse"]["properties"]["tables"]["maxItems"] == 65
    assert schemas["DataCatalogDatabaseSchemaResponse"]["properties"]["tables"]["maxItems"] == 65
    for name in ("DataCatalogAssetSchemaTable", "DataCatalogDatabaseSchemaTable"):
        assert schemas[name]["properties"]["columns"]["maxItems"] == 517


def test_reprocess_status_enum(spec):
    enum = spec["components"]["schemas"]["DataCatalogReprocessResponse"]["properties"]["status"]["enum"]
    assert enum == ["queued", "alreadyQueued"]
    assert models.DataCatalogReprocessResponseModel.__fields__["status"].type_.__args__ == tuple(enum)


def test_status_enum_matches_the_model(spec):
    enum = spec["components"]["schemas"]["DataCatalogAssetStatusResponse"]["properties"]["catalogStatus"]["enum"]
    assert set(enum) == set(models.DataCatalogAssetStatusResponseModel.__fields__["catalogStatus"].type_.__args__)


def test_bucket_not_connected_409_on_a2_and_a3_only(spec):
    ref = {"$ref": "#/components/responses/BucketNotConnected"}
    paths = spec["paths"]
    assert paths[API_ADDON_DATA_CATALOG_ASSET_SCHEMA.path]["get"]["responses"]["409"] == ref
    assert paths[API_ADDON_DATA_CATALOG_ASSET_REPROCESS.path]["post"]["responses"]["409"] == ref
    assert "409" not in paths[API_ADDON_DATA_CATALOG_ASSET_STATUS.path]["get"]["responses"]
    assert "409" not in paths[API_ADDON_DATA_CATALOG_DATABASE_SCHEMA.path]["get"]["responses"]
    assert "BucketNotConnected" in spec["components"]["responses"]  # control


def test_every_operation_has_the_authorizer_and_id_patterns(spec):
    for route in ROUTES:
        item = spec["paths"][route.path]
        for method in route.methods:
            assert item[method.lower()]["security"] == [{"DefaultCognitoAuthorizer": []}]
        by_name = {parameter["name"]: parameter["schema"] for parameter in item["parameters"]}
        if "{databaseId}" not in route.path:
            assert list(by_name) == ["queryId"]
            continue
        assert by_name["databaseId"] == {"$ref": "#/components/schemas/id_regex"}
        if "{assetId}" in route.path:
            assert by_name["assetId"] == {"$ref": "#/components/schemas/asset_id_regex"}
        else:
            assert "assetId" not in by_name


def test_every_reference_in_the_spec_resolves(spec):
    references = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref":
                    references.add(value)
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec)
    assert references  # control: the walk found some
    for reference in references:
        target = spec
        for part in reference[2:].split("/"):
            target = target[part]


def test_query_lifecycle_responses_match_the_models(spec):
    schemas = spec["components"]["schemas"]
    status = schemas["DataCatalogQueryStatusResponse"]
    assert set(status["properties"]) == set(models.DataCatalogQueryStatusResponseModel.__fields__)
    assert set(status["properties"]["status"]["enum"]) == set(
        models.DataCatalogQueryStatusResponseModel.__fields__["status"].type_.__args__)
    assert set(schemas["DataCatalogQueryStartResponse"]["properties"]) == set(
        models.DataCatalogQueryStartResponseModel.__fields__)
    assert set(schemas["DataCatalogQueryCancelResponse"]["properties"]) == set(
        models.DataCatalogQueryCancelResponseModel.__fields__)
    assert schemas["DataCatalogQueryStartResponse"]["properties"]["warnings"]["maxItems"] == models.MAX_WARNINGS
    request = schemas["DataCatalogQueryRequest"]["properties"]
    assert request["limit"]["maximum"] == models.MAX_QUERY_LIMIT and request["select"]["maxItems"] == 64


def test_429_on_both_start_routes_and_409_on_the_asset_start_only(spec):
    paths = spec["paths"]
    for route in (API_ADDON_DATA_CATALOG_ASSET_QUERIES, API_ADDON_DATA_CATALOG_DATABASE_QUERIES):
        assert "Retry-After" in paths[route.path]["post"]["responses"]["429"]["headers"]
    assert "409" in paths[API_ADDON_DATA_CATALOG_ASSET_QUERIES.path]["post"]["responses"]
    assert "409" not in paths[API_ADDON_DATA_CATALOG_DATABASE_QUERIES.path]["post"]["responses"]
    assert "409" not in paths[API_ADDON_DATA_CATALOG_QUERY.path]["get"]["responses"]
    assert "409" not in paths[API_ADDON_DATA_CATALOG_QUERY.path]["delete"]["responses"]
