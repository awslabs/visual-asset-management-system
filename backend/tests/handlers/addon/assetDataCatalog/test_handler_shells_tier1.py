# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Each of the ten Asset Data Catalog route-methods runs Tier 1 in its shell with the real policy engine.

A role that holds the route (``asset-data-catalog-user.json``) reaches the shell's 404. A role without it
(``edh-user.json``) gets the generic 403, and the denial is audited by the enforcer.
"""

import json
from unittest.mock import patch

import pytest

import backend.backend.handlers.authz as authz_module
from backend.backend.common import addonApiRoutes as routes
from backend.tests.handlers.addon.assetDataCatalog.test_handler_shells import _MODULES
from backend.tests.handlers.auth.test_permission_templates_addon_routes import (  # noqa: F401
    _concrete_path,
    _stored_constraints,
    template_enforcer,
)

pytestmark = [pytest.mark.unit,
              pytest.mark.temporary]  # pins the shells until the handlers replace them

SERVICE = {routes.API_ADDON_DATA_CATALOG_ASSET_STATUS, routes.API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
           routes.API_ADDON_DATA_CATALOG_ASSET_REPROCESS, routes.API_ADDON_DATA_CATALOG_DATABASE_SCHEMA}
# The query handler (the query start, status, results and resolve routes) replaced its shell: the asset and database query start routes answer 400 to an event with no path
# parameters; the query status, results and resolve routes answer their own 404 for an id that is not a query id.
QUERY_START = {routes.API_ADDON_DATA_CATALOG_ASSET_QUERIES, routes.API_ADDON_DATA_CATALOG_DATABASE_QUERIES}
QUERY_STATUS = {routes.API_ADDON_DATA_CATALOG_QUERY, routes.API_ADDON_DATA_CATALOG_QUERY_RESULTS,
                routes.API_ADDON_DATA_CATALOG_QUERY_RESOLVE}
PAIRS = [(route, method) for route in routes.ADDON_ASSET_DATA_CATALOG_ROUTES for method in route.methods]


def _module(route):
    name = "assetDataCatalogService" if route in SERVICE else "dataCatalogQueryService"
    return _MODULES[name]


def _call(route, method, constraints, template_enforcer):  # noqa: F811
    module = _module(route)
    path = _concrete_path(route.path)
    event = {"version": "2.0", "rawPath": path,
             "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}
    enforcer = template_enforcer(constraints)
    with patch.object(module, "CasbinEnforcer", return_value=enforcer), \
            patch.object(module, "request_to_claims", return_value={"tokens": ["template-user"]}), \
            patch.object(authz_module, "log_authorization_api") as audit:
        response = module.lambda_handler(event, None)
    return response, audit


def test_there_are_ten_route_methods():
    assert len(PAIRS) == 10


@pytest.mark.parametrize("route,method", PAIRS, ids=lambda x: getattr(x, "path", x))
def test_a_role_holding_the_route_reaches_the_shell_or_handler(route, method, template_enforcer):  # noqa: F811
    response, audit = _call(route, method, _stored_constraints("asset-data-catalog-user.json"), template_enforcer)
    if route in SERVICE or route in QUERY_START:
        # The handler replaced the shell: a role holding the route passes Tier 1 and reaches the handler, which
        # answers 400 to this event (it carries no path parameters), never the generic 403.
        assert response["statusCode"] == 400
    elif route in QUERY_STATUS:
        assert response["statusCode"] == 404
        assert json.loads(response["body"]) == {"message": "Query not found",
                                                "code": "DATA_CATALOG_QUERY_NOT_FOUND"}
    else:  # a queue or sweep shell has no route here
        assert response["statusCode"] == 404
        assert json.loads(response["body"]) == {"message": "Not Found"}
    assert audit.call_args[0][1] is True


@pytest.mark.parametrize("route,method", PAIRS, ids=lambda x: getattr(x, "path", x))
def test_a_role_without_the_route_gets_403_and_the_denial_is_audited(route, method, template_enforcer):  # noqa: F811
    response, audit = _call(route, method, _stored_constraints("edh-user.json"), template_enforcer)
    assert response["statusCode"] == 403
    assert audit.call_count == 1
    assert audit.call_args[0][1] is False
