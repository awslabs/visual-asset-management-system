# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `job` constraint object type of the core Jobs framework (issue #3341).

Pinned here: the type and its five fields are core constants served to the constraint editor; the
four templates that hold Download as Zip carry the `/jobs` route constraint and the shared-view
`job` constraint; no other shipped template grants the type; and the admin seed grants GET only.
"""

import json
import pathlib

import pytest

from backend.backend.common import constants

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
TEMPLATES_DIR = REPO_ROOT / "documentation" / "permissionsTemplates"
WITH_JOBS = ("database-admin.json", "database-readonly.json", "database-user.json",
             "global-readonly.json")


def _constraints(name):
    return json.loads((TEMPLATES_DIR / name).read_text())["constraints"]


def test_the_job_type_is_a_core_type_with_its_fields():
    assert "job" in constants.CORE_ALLOWED_CONSTRAINT_OBJECT_TYPES
    fields = [f["value"] for f in constants.CORE_CONSTRAINT_OBJECT_TYPE_FIELDS["job"]["fields"]]
    assert fields == ["databaseId", "jobId", "jobKind", "jobAssetId", "jobOwnerUserId"]
    for field in fields:
        assert field in constants.CORE_PERMISSION_CONSTRAINT_FIELDS


@pytest.mark.parametrize("name", WITH_JOBS)
def test_zip_holding_templates_grant_the_jobs_routes_and_the_shared_view(name):
    items = _constraints(name)
    api = [c for c in items if c["objectType"] == "api" and
           any(x["value"] == "/jobs" for x in c["criteriaOr"])]
    assert len(api) == 1
    assert {g["action"] for g in api[0]["groupPermissions"]} == {"GET", "POST"}
    jobs = [c for c in items if c["objectType"] == "job"]
    assert len(jobs) == 1
    assert [(g["action"], g["type"]) for g in jobs[0]["groupPermissions"]] == [("GET", "allow")]


def test_no_other_template_grants_the_job_type():
    for path in TEMPLATES_DIR.glob("*.json"):
        if path.name in WITH_JOBS:
            continue
        assert not [c for c in _constraints(path.name) if c["objectType"] == "job"], path.name


def test_the_admin_seed_is_get_only_and_admin_only():
    source = (REPO_ROOT / "infra/lib/nestedStacks/auth/constructs/"
              "dynamodb-authdefaults-admin-construct.ts").read_text()
    start = source.index('S: "initial_admin_allow_all_jobs"')
    segment = source[start:source.index('S: "job"', start)]
    assert segment.count("groupId: {") == 1 and "roleNameAdmin" in segment
    assert 'S: "GET"' in segment and 'S: "PUT"' not in segment and 'S: "DELETE"' not in segment
