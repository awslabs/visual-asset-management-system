# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog permission templates and their POST read routes.

``asset-data-catalog-readonly.json`` reads through three POST routes (an asset query, a database query and
a query resolve), each granted by one anchored ``equals`` criterion with ``[^/]+`` for each path parameter.
A prefix would also grant the reprocess route and a suffix such as ``/queries`` would match unrelated global
POST routes, so the guardrail checks both the allowed and the denied paths against the real policy
generation and Casbin evaluation. Both templates carry the core bucket read every role template carries,
which grants no route.
"""

import json

import pytest
from aws_lambda_powertools.utilities.parser import parse

from backend.backend.models.roleConstraints import ImportConstraintsTemplateRequestModel
from backend.backend.handlers.auth import authConstraintsTemplateService as svc
from backend.tests.handlers.auth.test_permission_templates_addon_routes import (  # noqa: F401
    ROLE_NAME,
    TEMPLATES_DIR,
    USER_ID,
    _api_request,
    _stored_constraints,
    template_enforcer,
)

pytestmark = pytest.mark.unit

READONLY = "asset-data-catalog-readonly.json"
USER = "asset-data-catalog-user.json"
EXPECTED_COUNTS = {READONLY: 4, USER: 3}
READONLY_POST_PAIRS = [
    ("equals", "/addon/data-catalog/database/[^/]+/assets/[^/]+/queries"),
    ("equals", "/addon/data-catalog/database/[^/]+/queries"),
    ("equals", "/addon/data-catalog/queries/[^/]+/resolve"),
]


def _document(name):
    return json.loads((TEMPLATES_DIR / name).read_text(encoding="utf-8"))


def _constraint(document, suffix):
    found = [c for c in document["constraints"] if c["name"].endswith(suffix)]
    assert len(found) == 1, suffix
    return found[0]


def test_the_glob_finds_exactly_the_two_templates():
    assert sorted(p.name for p in TEMPLATES_DIR.glob("asset-data-catalog-*.json")) == [READONLY, USER]


@pytest.mark.parametrize("name", [READONLY, USER])
def test_each_template_parses_through_the_import_model(name):
    document = _document(name)
    assert [v["name"] for v in document["variables"]] == ["ROLE_NAME"]
    model = parse({
        "template": document["metadata"],
        "variables": document["variables"],
        "variableValues": {"ROLE_NAME": "data-catalog-role"},
        "constraints": document["constraints"],
    }, model=ImportConstraintsTemplateRequestModel)
    assert len(model.constraints) == len(document["constraints"]) == EXPECTED_COUNTS[name]


@pytest.mark.parametrize("name", [READONLY, USER])
def test_every_constraint_is_api_except_the_one_bucket_constraint(
        name, template_enforcer):  # noqa: F811
    document = _document(name)
    types = [c["objectType"] for c in document["constraints"]]
    assert types[:-1] == ["api"] * (len(types) - 1)
    assert types[-1] == "bucket"
    assert types.count("bucket") == 1
    assert document["constraints"][-1] == _document("edh-user.json")["constraints"][-1]
    # The bucket constraint grants no route: GET /buckets stays an administrator route.
    enforcer = template_enforcer(_stored_constraints(name))
    assert enforcer.enforce(_api_request("/buckets"), "GET") is False


def test_the_readonly_post_criteria_are_the_three_anchored_equals_values_in_order():
    post = _constraint(_document(READONLY), "-data-catalog-api-routes-post")
    addon = [(c["operator"], c["value"]) for c in post["criteriaOr"]
             if c["value"].startswith("/addon/")]
    assert addon == READONLY_POST_PAIRS


def test_the_readonly_role_can_read_through_post_and_nothing_more(template_enforcer):  # noqa: F811
    enforcer = template_enforcer(_stored_constraints(READONLY))
    for path in ("/addon/data-catalog/database/d/assets/a/queries",
                 "/addon/data-catalog/database/d/queries",
                 "/addon/data-catalog/queries/q/resolve"):
        assert enforcer.enforce(_api_request(path), "POST") is True, path
    for path in ("/addon/data-catalog/database/d/assets/a/reprocess",
                 "/auth/constraints/queries",
                 "/database/d/assets/a/revertFileVersion/resolve",
                 "/addon/data-catalog/database/d/assets/a/queries/x"):
        assert enforcer.enforce(_api_request(path), "POST") is False, path
    # GET reads, the query's job included (GET /jobs/{jobId}, a job id only); no cancel.
    job = "/jobs/01KDZ3Q4R5S6T7V8W9XYZ0ABCD"
    for path in ("/addon/data-catalog/queries/q/results", "/addon/data-catalog/database/d/schema", job, "/jobs"):
        assert enforcer.enforce(_api_request(path), "GET") is True, path
    # Wave 2 S-7: the job grant names a job id, so the other /jobs/ routes stay out.
    for path in ("/jobs/kinds", "/jobs/all-users", "/jobs/j", job + "x", job.lower()):
        assert enforcer.enforce(_api_request(path), "GET") is False, path
    for path in ("/jobs", job + "/cancel"):
        assert enforcer.enforce(_api_request(path), "POST") is False, path
    assert enforcer.enforce(_api_request(job + "/outputs/o0/url"), "GET") is False


def test_a_prefix_grant_would_allow_reprocess_so_the_deny_half_is_not_vacuous(template_enforcer):  # noqa: F811
    """Control: the same constraints plus one prefix POST grant allow the reprocess route."""
    prefix = {
        "name": f"{ROLE_NAME}-prefix-post",
        "description": "control",
        "objectType": "api",
        "criteriaAnd": [],
        "criteriaOr": [{"field": "route__path", "operator": "starts_with", "value": "/addon/data-catalog"}],
        "groupPermissions": [{"action": "POST", "type": "allow"}],
    }
    substituted = svc.substitute_variables([prefix], {"ROLE_NAME": ROLE_NAME})
    extra = [svc.build_constraint_data(c, ROLE_NAME, {"tokens": [USER_ID]}) for c in substituted]
    enforcer = template_enforcer(_stored_constraints(READONLY) + extra)
    assert enforcer.enforce(
        _api_request("/addon/data-catalog/database/d/assets/a/reprocess"), "POST") is True


def test_the_user_role_starts_queries_reprocesses_and_has_no_delete(template_enforcer):  # noqa: F811
    """A query is cancelled as a core job (POST /jobs/{jobId}/cancel, granted by the core template)."""
    enforcer = template_enforcer(_stored_constraints(USER))
    for path in ("/addon/data-catalog/database/d/assets/a/reprocess", "/addon/data-catalog/database/d/queries",
                 "/addon/data-catalog/database/d/assets/a/queries"):
        assert enforcer.enforce(_api_request(path), "POST") is True, path
    assert enforcer.enforce(_api_request("/addon/data-catalog/queries/q"), "DELETE") is False
