# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Round 5 of the P7c review.

R4-H1: the request deadline was a module variable saved and restored by ``_deadline_scope``, so two threads in the
handler at once (a concurrency test) could restore each other's deadline and leave a stale one set for every later
test in the process. It is now a context variable (one per thread, copied into the call-cap worker), and the
directory's conftest fails any test that leaves one set.

R4-I1: the DynamoDB ``Table`` resources are shared by the call-cap workers. boto3 resources are not documented as
thread safe because of their loaded data and helpers (``load``, ``reload``, ``batch_writer``); the actions the
handler calls build their parameters from the immutable ``Name`` identifier and run on the thread-safe client.
These tests keep it that way.
"""

import ast
import pathlib
import threading

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

pytestmark = pytest.mark.unit

MODULES = ("dataCatalogQueryService.py", "dataCatalogQuerySlots.py")


# --------------------------------------------------------------------------------------------------------------
# R4-H1: the deadline
# --------------------------------------------------------------------------------------------------------------

def test_two_threads_in_deadline_scopes_leave_no_deadline_behind():
    """The interleaving that leaked on 8b33d7f28a: A enters, B enters, A leaves, B leaves. With a module variable
    B restored A's deadline; with a context variable each thread only ever sees its own."""
    a_entered, b_entered, a_left = threading.Event(), threading.Event(), threading.Event()
    seen = {}

    def a():
        with svc._deadline_scope(svc._Deadline(60)):
            a_entered.set()
            b_entered.wait(5)
        a_left.set()
        seen["a_after"] = svc.current_deadline()

    def b():
        a_entered.wait(5)
        with svc._deadline_scope(svc._Deadline(60)):
            b_entered.set()
            a_left.wait(5)
        seen["b_after"] = svc.current_deadline()

    threads = [threading.Thread(target=a), threading.Thread(target=b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert seen == {"a_after": None, "b_after": None}
    assert svc.current_deadline() is None


def test_nested_scopes_restore_the_outer_deadline():
    outer, inner = svc._Deadline(60), svc._Deadline(30)
    with svc._deadline_scope(outer):
        with svc._deadline_scope(inner):
            assert svc.current_deadline() is inner
        assert svc.current_deadline() is outer
    assert svc.current_deadline() is None


def test_the_call_cap_worker_sees_the_callers_deadline():
    deadline = svc._Deadline(60)
    with svc._deadline_scope(deadline):
        assert svc._capped_call(svc.current_deadline) is deadline
    assert svc._capped_call(svc.current_deadline) is None


def test_an_expired_deadline_refuses_the_call_before_it_reaches_a_worker():
    calls = []
    expired = svc._Deadline(-1)
    with svc._deadline_scope(expired):
        with pytest.raises(svc.UpstreamUnavailable):
            svc.gated(type("Target", (), {"call": lambda self: calls.append(1)})()).call()
    assert calls == []


# --------------------------------------------------------------------------------------------------------------
# R4-I1: the shared Table resources
# --------------------------------------------------------------------------------------------------------------

USED_TABLE_ACTIONS = ("get_item", "put_item", "update_item", "delete_item")
USED_SERVICE_ACTIONS = ("batch_get_item",)


def _source(name):
    return (pathlib.Path(svc.__file__).parent / name).read_text()


STATEFUL_HELPERS = {"load", "reload", "batch_writer", "item_count", "key_schema", "table_status",
                    "attribute_definitions", "get_paginator"}


def test_the_handler_uses_no_stateful_resource_helper():
    for name in MODULES:
        tree = ast.parse(_source(name))
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                and not (isinstance(node.value, ast.Name) and node.value.id == "json")}
        bad = sorted(used & STATEFUL_HELPERS) + sorted(attr for attr in used if attr.startswith("wait_until_"))
        assert bad == [], f"{name} uses {bad}: not safe on a shared resource"


def test_the_table_actions_take_only_the_immutable_identifier():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table = resource.Table("t")
        actions = {action.name: action for action in table.meta.resource_model.actions}
        for name in USED_TABLE_ACTIONS:
            model = actions[name]
            sources = {param.source for param in model.request.params}
            assert sources == {"identifier"}, (name, sources)  # never "data", which would call load()
            assert model.resource is None  # the answer is a dict, no resource is built from it
        service_actions = {action.name: action for action in resource.meta.resource_model.actions}
        for name in USED_SERVICE_ACTIONS:
            model = service_actions[name]
            assert list(model.request.params) == [] and model.resource is None


def test_one_shared_table_serves_many_workers_at_once():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                              KeySchema=[{"AttributeName": "k", "KeyType": "HASH"}],
                              AttributeDefinitions=[{"AttributeName": "k", "AttributeType": "S"}])
        table = svc.gated(resource.Table("t"))
        errors = []
        barrier = threading.Barrier(svc.CALL_POOL_WORKERS)

        def work(index):
            try:
                barrier.wait(10)
                for round_ in range(10):
                    key = f"{index}-{round_}"
                    table.put_item(Item={"k": key, "v": index})
                    assert table.get_item(Key={"k": key})["Item"]["v"] == index
            except Exception as error:  # collected and asserted below
                errors.append(repr(error))

        threads = [threading.Thread(target=work, args=(index,)) for index in range(svc.CALL_POOL_WORKERS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert errors == []
        assert resource.Table("t").scan(Select="COUNT")["Count"] == svc.CALL_POOL_WORKERS * 10
