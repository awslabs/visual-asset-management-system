"""The database-user template's description agrees with what its constraints grant (#2200).

The description said the role could "create and execute workflows in the scoped database", while
the scoped workflow constraint grants GET only, so a user with the imported template got 403 on
`vamscli workflow create`. The developer guide (docs/developer/permissions.md, Database User)
lists workflow creation among what the role cannot do, so the description is what changed.
"""

import json
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[4] / "documentation" / "permissionsTemplates" / "database-user.json"


def _template():
    return json.loads(TEMPLATE.read_text(encoding="utf-8"))


def _workflow_actions(template):
    actions = set()
    for constraint in template["constraints"]:
        if constraint["objectType"] == "workflow":
            actions |= {p["action"] for p in constraint["groupPermissions"] if p["type"] == "allow"}
    return actions


@pytest.mark.unit
def test_the_workflow_constraints_grant_no_post():
    assert "POST" not in _workflow_actions(_template())


@pytest.mark.unit
def test_the_description_does_not_promise_workflow_creation():
    description = _template()["metadata"]["description"]
    assert "create and execute workflows" not in description
    assert "POST action covers both" not in description
    assert "create or delete workflows" in description.split("Cannot", 1)[1]
