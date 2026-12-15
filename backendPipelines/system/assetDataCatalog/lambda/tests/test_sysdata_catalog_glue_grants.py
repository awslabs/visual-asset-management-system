#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Every Glue call in this pipeline has a grant on the commit role (P10b live smoke D2). The calls are read from the
code (a Glue method called on any receiver: ``glue.``, ``self.glue.``, ``client.``), each mapped to its IAM action plus the actions Glue also authorises for it, and compared
with the action lists the CDK grants. A new Glue call without its grant fails here, before a deploy does."""

import os
import re

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT

pytestmark = pytest.mark.unit

FUNCTIONS = os.path.join(REPO_ROOT, "infra", "lib", "nestedStacks", "addon", "assetDataCatalog", "lambdaBuilder",
                         "catalogPipelineFunctions.ts")
# Glue authorises these besides the action a call is named for; equal to CATALOG_GLUE_DEPENDENT_ACTIONS in the CDK.
DEPENDENT = {"BatchUpdatePartition": ["UpdatePartition"], "BatchDeletePartition": ["DeletePartition"]}
# Any receiver, so a client held as ``self.glue`` or ``client`` is found too (review L5); a helper such as
# ``glueRegistration.delete_table(`` names the call it makes and is matched by the same rule.
CALL = re.compile(r"\.((?:get|create|update|delete|batch_create|batch_update|batch_delete|batch_get)"
                  r"_(?:table|partition)s?)\(")


def iam_action(method: str) -> str:
    return "".join(part.capitalize() for part in method.split("_"))


PRUNE_MODULE = "prune_handler.py"
FUNCTION_BUILDER = os.path.join(REPO_ROOT, "infra", "lib", "nestedStacks", "addon", "assetDataCatalog",
                                "lambdaBuilder", "assetDataCatalogFunctions.ts")


def calls_in_code(skip=(PRUNE_MODULE,)):
    found = {}
    for name in sorted(os.listdir(LAMBDA_DIR)):
        if name.endswith(".py") and name not in skip:
            with open(os.path.join(LAMBDA_DIR, name), encoding="utf-8") as handle:
                for method in CALL.findall(handle.read()):
                    found.setdefault(iam_action(method), set()).add(name)
    return found


def granted_actions():
    text = open(FUNCTIONS, encoding="utf-8").read()
    granted = set()
    for constant in ("CATALOG_COMMIT_GLUE_TABLE_ACTIONS", "CATALOG_COMMIT_GLUE_PARTITION_ACTIONS"):
        body = re.search(constant + r" = \[(.*?)\];", text, re.S).group(1)
        granted |= set(re.findall(r'"([A-Za-z]+)"', body))
    dependents = re.search(r"CATALOG_GLUE_DEPENDENT_ACTIONS: Record<string, string\[\]> = \{(.*?)\};", text, re.S)
    mapping = {key: re.findall(r'"([A-Za-z]+)"', value)
               for key, value in re.findall(r"(\w+): \[([^\]]*)\]", dependents.group(1))}
    return granted, mapping


def test_every_glue_call_and_its_dependents_are_granted():
    calls = calls_in_code()
    assert {"CreateTable", "UpdateTable", "BatchCreatePartition", "BatchUpdatePartition"} <= set(calls)  # control
    granted, _ = granted_actions()
    needed = set(calls) | {d for c in calls for d in DEPENDENT.get(c, [])}
    assert needed - granted == set(), {action: sorted(calls.get(action, ())) for action in needed - granted}


def prune_granted():
    text = open(FUNCTION_BUILDER, encoding="utf-8").read()
    granted = set()
    for constant in ("CATALOG_PRUNE_GLUE_TABLE_ACTIONS", "CATALOG_PRUNE_GLUE_PARTITION_ACTIONS"):
        body = re.search(constant + r" = \[(.*?)\];", text, re.S).group(1)
        granted |= set(re.findall(r'"([A-Za-z]+)"', body))
    return granted


def test_every_glue_call_of_prune_is_granted_and_no_other_action_is():
    """The prune role holds the actions its own calls and the ``glueRegistration`` helpers it uses need, no more."""
    own = {iam_action(m) for m in CALL.findall(open(os.path.join(LAMBDA_DIR, PRUNE_MODULE), encoding="utf-8").read())}
    assert {"GetTable", "GetPartition"} <= own  # control
    # The helpers prune calls: swap_table_location, swap_file_index_partition, delete_table, delete_partition.
    helpers = {"GetTable", "UpdateTable", "BatchCreatePartition", "BatchUpdatePartition", "DeleteTable",
               "BatchDeletePartition"}
    needed = own | helpers
    needed |= {d for c in needed for d in DEPENDENT.get(c, [])}
    assert prune_granted() == needed, (sorted(prune_granted() - needed), sorted(needed - prune_granted()))


def test_the_dependent_map_equals_the_cdk_one():
    _, mapping = granted_actions()
    assert mapping == DEPENDENT


def test_a_call_on_any_receiver_is_found():
    """Review L5: only ``glue.<method>(`` was found before."""
    sample = "self.glue.get_table(x)\nclient.batch_update_partition(y)\nglue.create_table(z)\nstate.update_item(q)"
    assert CALL.findall(sample) == ["get_table", "batch_update_partition", "create_table"]


def test_a_call_without_a_grant_would_fail():
    granted, _ = granted_actions()
    assert iam_action("batch_get_partition") not in granted  # control: the rule above would refuse a new call


# ---------------------------------------------------------------------------------------------------------------
# The Glue rules the unit-test fake enforces (live smoke D1) and the log of a denied call (D2)
# ---------------------------------------------------------------------------------------------------------------

from unittest import mock  # noqa: E402

from moto import mock_aws  # noqa: E402

from sysdata_catalog_aws import aws_environment  # noqa: E402
from sysdata_catalog_commit_run_world import RunWorld, client_error  # noqa: E402


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def test_a_partition_on_a_table_without_a_location_is_refused(make):
    world = make()
    world.glue.file_index_location = None  # the add-on stack before the D1 fix
    world.item("/imu/a.csv")
    assert world.commit()["outcome"]["error"] == "DataCatalogCommitFailed"


def test_control_the_table_location_lets_the_partition_in(make):
    world = make()
    world.item("/imu/a.csv")
    assert world.commit()["commit"]["outcome"] == "committed"


def test_the_add_on_stack_gives_file_index_a_location():
    text = open(os.path.join(REPO_ROOT, "infra", "lib", "nestedStacks", "addon", "assetDataCatalog",
                             "assetDataCatalogBuilder-nestedStack.ts"), encoding="utf-8").read()
    table = text[text.index('"AssetDataCatalogFileIndexTable"'):]
    table = table[:table.index("addDependency")]
    assert "location:" in table and "FILE_INDEX_TABLE_LOCATION_PREFIX" in table


def test_a_denied_glue_call_logs_its_code_and_operation(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    world.item("/imu/a.csv")  # an append, then the partition update is denied
    world.glue.fail["batch_update_partition"] = [client_error("AccessDeniedException", "BatchUpdatePartition")]
    world.module.logger = mock.MagicMock()
    result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    denied = [c for c in world.module.logger.error.call_args_list if c.args[0] == "A Glue call was denied"]
    assert denied and denied[0].kwargs["errorCode"] == "AccessDeniedException"
    assert denied[0].kwargs["operation"] == "BatchUpdatePartition"
    assert world.asset_key not in str(denied[0])
