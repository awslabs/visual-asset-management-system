# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A walk continued across a binding change evaluates every record under the new binding (#2567).

**Evaluate All** (`POST /compliance/evaluate/{databaseId}`) and a schema sweep
(`POST /compliance/sweep/{schemaName}`) are walks over consecutive calls, continued with
`NextToken`. A binding change between two calls marks the records it reaches `pending_evaluation`
(a quarantined record stays quarantined, awaiting re-evaluation), including those of the pages the
walk already read. With `complianceAutoEval` off nothing queues their evaluations, so the walk used
to report that it finished while those records were never evaluated under the new binding.

Now a continued walk whose database's binding began to change after it last looked goes back to its
first page once, and evaluates a record again only when its last evaluation began before its
binding changed. The binding service and its background apply run for real against moto tables
built from the CDK definitions; the evaluation is a stand-in that records its start on the row
(`lastEvaluatedAt`), as the evaluation's claim does.
"""

from collections import Counter
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.compliance import _bindingApply, _cdkTables
from backend.tests.handlers.compliance._harness import (
    REAL_TO_UPDATE_EXPR, USER, body_of, claims_for, enforcer, rest_event, schema_row,
)
from backend.tests.handlers.compliance.test_complianceUnknownDatabase import _stand_in
from handlers.compliance import complianceBindingApply as binding_apply
from handlers.compliance import complianceEvaluateService as evaluate_svc
from handlers.compliance import complianceEvaluationStore as store
from handlers.compliance import complianceSchemaBindingService as binding_svc
from handlers.compliance import complianceTrigger as trigger

# The apply record of a database binding change lives in the moto tables (conftest).
USES_BINDING_APPLY_RECORD = True

OLD, NEW = "walk-old-schema", "walk-new-schema"
DB_A, DB_B = "walk-a", "walk-b"
LONG_AGO = "2026-10-01T00:00:00+00:00"
QUEUE = "https://sqs.example/compliance-trigger"


class Evaluations:
    """A `store.run_evaluation` stand-in: records each call with its schema and marks the row the
    way the evaluation's claim does, `lastEvaluatedAt` = the evaluation's start."""

    def __init__(self, tables):
        self.table = tables["complianceAssetStateStorage"]
        self.calls = []

    def __call__(self, database_id, asset_id, schema_name, actor=None):
        self.calls.append((database_id, asset_id, schema_name))
        self.table.update_item(
            Key={"databaseId": database_id, "assetId": asset_id},
            UpdateExpression="SET lastEvaluatedAt = :at, complianceState = :state "
                             "REMOVE awaitingReevaluationSince",
            ExpressionAttributeValues={":at": datetime.now(timezone.utc).isoformat(),
                                       ":state": "compliant"})
        return {"evaluationId": f"eval-{asset_id}", "verdict": "compliant",
                "complianceState": "compliant"}


@pytest.fixture
def world():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        patches, tables = _cdkTables.table_doubles(resource,
                                                   (store, evaluate_svc, binding_svc, trigger))
        sqs = MagicMock(name="sqs")
        sqs.send_message_batch.side_effect = lambda **kwargs: {"Failed": []}
        patches += [
            patch.object(binding_svc, "CasbinEnforcer", return_value=_stand_in({"*"})),
            patch.object(binding_svc, "request_to_claims", claims_for(USER)),
            patch.object(binding_svc, "sqs_client", sqs, create=True),
            patch.object(binding_svc, "trigger_queue_url", QUEUE, create=True),
            patch.object(store, "to_update_expr", REAL_TO_UPDATE_EXPR),
        ]
        for active in patches:
            active.start()
        try:
            for name in (OLD, NEW):
                tables["complianceSchemaStorage"].put_item(Item=schema_row(name))
            yield tables, sqs
        finally:
            for active in reversed(patches):
                active.stop()


def _seed(tables, database_id, schema, count, quarantined=0, prefix="x", state="compliant"):
    """A database bound to `schema` with automatic evaluation off, and `count` records of it, all
    evaluated long ago and in `state`, the first `quarantined` of them quarantined; each asset
    exists."""
    tables["databaseStorage"].put_item(Item={"databaseId": database_id,
                                             "complianceSchemaName": schema,
                                             "complianceAutoEval": False})
    with tables["complianceAssetStateStorage"].batch_writer() as batch:
        for index in range(count):
            asset_id = f"{prefix}{index:04d}"
            row = {"databaseId": database_id, "assetId": asset_id, "schemaName": schema,
                   "schemaSource": "database", "assetName": asset_id,
                   "complianceState": "quarantined" if index < quarantined else state,
                   "lastEvaluationId": f"ev-{asset_id}", "lastEvaluatedAt": LONG_AGO,
                   "lastEvaluationStatus": "completed"}
            if index < quarantined:
                row["quarantineReason"] = "units missing"
            batch.put_item(Item=row)
    with tables["assetStorage"].batch_writer() as batch:
        for index in range(count):
            asset_id = f"{prefix}{index:04d}"
            batch.put_item(Item={"databaseId": database_id, "assetId": asset_id,
                                 "assetName": asset_id})


def _bind(sqs, database_id, schema):
    """Bind `schema` to the database (automatic evaluation off) and run its apply to the end."""
    response = binding_svc.lambda_handler(
        rest_event("PUT", f"/compliance/bind/{database_id}", {"databaseId": database_id},
                   body={"schemaName": schema, "complianceAutoEval": False}), MagicMock())
    assert response["statusCode"] in (200, 202), body_of(response)
    record = _bindingApply.drain(database_id, sqs, QUEUE)
    assert record and record["applyStatus"] == "applied", record


def _call(evaluations, event):
    with patch.object(evaluate_svc, "request_to_claims", claims_for(USER)), \
            patch.object(evaluate_svc, "CasbinEnforcer", return_value=enforcer()), \
            patch.object(evaluate_svc, "check_and_trigger_cascade", MagicMock()), \
            patch.object(store, "run_evaluation", evaluations):
        response = evaluate_svc.lambda_handler(event, MagicMock())
    assert response["statusCode"] == 200, body_of(response)
    return body_of(response)


def _evaluate_all(token=None):
    body = {"startingToken": token} if token else {}
    return rest_event("POST", f"/compliance/evaluate/{DB_A}", {"databaseId": DB_A}, body=body)


def _sweep(token=None):
    body = {"startingToken": token} if token else {}
    return rest_event("POST", f"/compliance/sweep/{NEW}", {"schemaName": NEW}, body=body)


def _finish(evaluations, make_event, token, limit=10):
    """Follow `token` until a response carries none; the responses."""
    responses = []
    for _ in range(limit):
        body = _call(evaluations, make_event(token))
        responses.append(body)
        token = body.get("NextToken")
        if not token:
            return responses
    raise AssertionError(f"the walk did not finish in {limit} calls")


def _rows(tables, database_id):
    return tables["complianceAssetStateStorage"].query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("databaseId").eq(database_id)
    )["Items"]


def _evaluated_after_its_binding_change(row):
    # A binding change can clear the record's evaluation fields, so a record no evaluation
    # reached after it has no `lastEvaluatedAt`.
    return row.get("lastEvaluatedAt", "") > row["bindingChangedAt"]


def _begin_bind(database_id, schema, auto_eval=False):
    """Begin binding `schema` to the database in the background; its apply is left to run."""
    response = binding_svc.lambda_handler(
        rest_event("PUT", f"/compliance/bind/{database_id}", {"databaseId": database_id},
                   body={"schemaName": schema, "complianceAutoEval": auto_eval}), MagicMock())
    assert response["statusCode"] in (200, 202), body_of(response)
    return binding_apply.get_record(database_id)


def _run_once(sqs, database_id, page_size=100):
    """One run of the database's apply: one page of its running phase."""
    record = binding_apply.get_record(database_id)
    binding_apply.run(database_id, record["applyId"], record["runId"], 0.0, clock=lambda: 1.0,
                      sqs=sqs, queue_url=QUEUE, page_size=page_size)
    return binding_apply.get_record(database_id)


class SlowRegistration:
    """Each page of a registration pass spends a whole call's time budget, so a pass over a
    database of more than one page takes more than one call. Counts the passes over `database_id`
    that start at its first page."""

    def __init__(self, database_id):
        self.database_id = database_id
        self.now = 0.0
        self.first_pages = 0
        self.register = store.register_unrecorded_assets_page

    def monotonic(self):
        return self.now

    def page(self, database_id, schema_name, cursor=None, *args, **kwargs):
        if database_id == self.database_id and cursor is None:
            self.first_pages += 1
        self.now += evaluate_svc.SWEEP_TIME_BUDGET_SECONDS + 1
        return self.register(database_id, schema_name, cursor, *args, **kwargs)

    def patches(self):
        return (patch.object(evaluate_svc, "monotonic", self.monotonic),
                patch.object(store, "register_unrecorded_assets_page", self.page))

@pytest.mark.unit
class TestAWalkContinuedAcrossABindingChange:

    def test_evaluate_all_evaluates_every_record_under_the_new_binding(self, world):
        tables, sqs = world
        _seed(tables, DB_A, OLD, 300, quarantined=5)
        evaluations = Evaluations(tables)
        first = _call(evaluations, _evaluate_all())
        assert len(first["assetsTriggered"]) == 200 and first["NextToken"]

        _bind(sqs, DB_A, NEW)
        before_change = len(evaluations.calls)
        _finish(evaluations, _evaluate_all, first["NextToken"])

        rows = _rows(tables, DB_A)
        assert len(rows) == 300
        assert all(row["schemaName"] == NEW for row in rows)
        # Every record, the 200 the first call evaluated included, was evaluated after the change.
        assert all(_evaluated_after_its_binding_change(row) for row in rows)
        assert not [row for row in rows if row["complianceState"] != "compliant"]
        # Under the new schema, and each record once since the change.
        after = evaluations.calls[before_change:]
        assert {schema for _, _, schema in after} == {NEW}
        counts = Counter((database_id, asset_id) for database_id, asset_id, _ in after)
        assert len(counts) == 300 and set(counts.values()) == {1}

    def test_the_change_sends_the_walk_back_once(self, world):
        """After going back to its first page the walk has seen the change: its later calls go
        on from their cursor, and a record evaluated since the change is not evaluated again."""
        tables, sqs = world
        _seed(tables, DB_A, OLD, 450)
        evaluations = Evaluations(tables)
        first = _call(evaluations, _evaluate_all())
        _bind(sqs, DB_A, NEW)
        responses = _finish(evaluations, _evaluate_all, first["NextToken"])
        assert [len(r["assetsTriggered"]) for r in responses] == [200, 200, 50]
        counts = Counter(evaluations.calls[200:])
        assert len(counts) == 450 and set(counts.values()) == {1}

    def test_a_record_evaluated_after_the_change_is_not_evaluated_again(self, world):
        tables, sqs = world
        _seed(tables, DB_A, OLD, 250)
        evaluations = Evaluations(tables)
        first = _call(evaluations, _evaluate_all())
        _bind(sqs, DB_A, NEW)
        # A trigger evaluation of one of the first call's records runs after the change.
        reached = evaluations.calls[0][1]
        tables["complianceAssetStateStorage"].update_item(
            Key={"databaseId": DB_A, "assetId": reached},
            UpdateExpression="SET lastEvaluatedAt = :at",
            ExpressionAttributeValues={":at": datetime.now(timezone.utc).isoformat()})
        responses = _finish(evaluations, _evaluate_all, first["NextToken"])
        evaluated = [entry["assetId"] for r in responses for entry in r["assetsTriggered"]]
        assert len(evaluated) == 249 and reached not in evaluated

    def test_a_walk_without_a_change_goes_on_from_its_cursor(self, world):
        tables, _ = world
        _seed(tables, DB_A, OLD, 300)
        evaluations = Evaluations(tables)
        first = _call(evaluations, _evaluate_all())
        second = _call(evaluations, _evaluate_all(first["NextToken"]))
        assert len(second["assetsTriggered"]) == 100 and "NextToken" not in second
        counts = Counter(evaluations.calls)
        assert len(counts) == 300 and set(counts.values()) == {1}

    def test_a_sweep_evaluates_again_the_records_of_a_database_whose_binding_changed(self, world):
        """The schema's index orders records by state, so the sweep's first page holds DB_B's
        `compliant` records and the first of DB_A's `pending_evaluation` ones, and its cursor
        stops among the pending ones. DB_A's binding then moves to another schema and back: the
        DB_A records the first call evaluated are pending again, at index positions before the
        cursor, and are evaluated again. DB_B's binding did not change, so none of its records is
        evaluated twice."""
        tables, sqs = world
        _seed(tables, DB_A, NEW, 300, state="pending_evaluation")
        _seed(tables, DB_B, NEW, 150, prefix="y")
        evaluations = Evaluations(tables)
        first = _call(evaluations, _sweep())
        assert first["NextToken"]
        assert DB_A in {database_id for database_id, _, _ in evaluations.calls}

        _bind(sqs, DB_A, OLD)
        _bind(sqs, DB_A, NEW)
        _finish(evaluations, _sweep, first["NextToken"])

        a_rows = _rows(tables, DB_A)
        assert len(a_rows) == 300 and all(row["schemaName"] == NEW for row in a_rows)
        assert all(_evaluated_after_its_binding_change(row) for row in a_rows)
        assert not [row for row in a_rows if row["complianceState"] != "compliant"]
        b_rows = _rows(tables, DB_B)
        assert all(row.get("lastEvaluatedAt", LONG_AGO) != LONG_AGO for row in b_rows)
        b_counts = Counter(asset_id for database_id, asset_id, _ in evaluations.calls
                           if database_id == DB_B)
        assert len(b_counts) == 150 and set(b_counts.values()) == {1}

    def test_a_sweep_continued_while_a_binding_change_runs_goes_back_once_it_ends(self, world):
        """A schema sweep is not refused while a binding change is applied, as Evaluate All is. A
        sweep continued between the apply's records phase and its end goes back to its first page,
        but the records the apply reaches after that are marked pending at index positions the walk
        has passed (DB_A's, before the cursor among DB_B's). The running change is not counted as
        seen, so the first call after it ends goes back once more, and every DB_A record is
        evaluated under the new binding."""
        tables, sqs = world
        _seed(tables, DB_A, NEW, 300, state="pending_evaluation")
        _seed(tables, DB_B, NEW, 450, prefix="y", state="pending_evaluation")
        evaluations = Evaluations(tables)
        first = _call(evaluations, _sweep())
        assert first["NextToken"]

        _bind(sqs, DB_A, OLD)
        response = binding_svc.lambda_handler(
            rest_event("PUT", f"/compliance/bind/{DB_A}", {"databaseId": DB_A},
                       body={"schemaName": NEW, "complianceAutoEval": False}), MagicMock())
        assert response["statusCode"] in (200, 202), body_of(response)
        # One page of the apply's records phase: the rest of DB_A's records still carry OLD.
        record = binding_apply.get_record(DB_A)
        binding_apply.run(DB_A, record["applyId"], record["runId"], 0.0, clock=lambda: 1.0,
                          sqs=sqs, queue_url=QUEUE, page_size=100)
        assert binding_apply.active_phase(binding_apply.get_record(DB_A)) is not None
        assert any(row["schemaName"] == OLD for row in _rows(tables, DB_A))

        # The schema's index orders records by state, then database: this call's cursor stops among
        # DB_B's pending records, past the place of DB_A's records the apply marks pending next.
        second = _call(evaluations, _sweep(first["NextToken"]))
        assert second["NextToken"]
        assert {database_id for database_id, _, _ in evaluations.calls[-100:]} == {DB_B}
        _bindingApply.drain(DB_A, sqs, QUEUE)
        _finish(evaluations, _sweep, second["NextToken"])

        a_rows = _rows(tables, DB_A)
        assert len(a_rows) == 300 and all(row["schemaName"] == NEW for row in a_rows)
        assert all(_evaluated_after_its_binding_change(row) for row in a_rows)
        assert not [row for row in a_rows if row["complianceState"] != "compliant"]

    def test_a_sweep_started_while_a_binding_change_runs_evaluates_every_record(self, world):
        """A sweep that starts while a binding change is applied, after it began: the walk's start
        is later than the change's, yet the change still marks pending the DB_A records it reaches
        after the walk has passed their place. Each call while it runs goes back to the first
        page, and the first call after it ends goes back once more, so every DB_A record is
        evaluated under the new binding."""
        tables, sqs = world
        _seed(tables, DB_A, NEW, 300, state="pending_evaluation")
        _seed(tables, DB_B, NEW, 450, prefix="y", state="pending_evaluation")
        evaluations = Evaluations(tables)

        _bind(sqs, DB_A, OLD)
        response = binding_svc.lambda_handler(
            rest_event("PUT", f"/compliance/bind/{DB_A}", {"databaseId": DB_A},
                       body={"schemaName": NEW, "complianceAutoEval": False}), MagicMock())
        assert response["statusCode"] in (200, 202), body_of(response)
        # One page of the apply's records phase before the sweep's first call.
        record = binding_apply.get_record(DB_A)
        binding_apply.run(DB_A, record["applyId"], record["runId"], 0.0, clock=lambda: 1.0,
                          sqs=sqs, queue_url=QUEUE, page_size=100)
        assert binding_apply.active_phase(binding_apply.get_record(DB_A)) is not None
        assert any(row["schemaName"] == OLD for row in _rows(tables, DB_A))

        first = _call(evaluations, _sweep())
        assert first["NextToken"]
        second = _call(evaluations, _sweep(first["NextToken"]))
        assert second["NextToken"]
        _bindingApply.drain(DB_A, sqs, QUEUE)
        _finish(evaluations, _sweep, second["NextToken"])

        a_rows = _rows(tables, DB_A)
        assert len(a_rows) == 300 and all(row["schemaName"] == NEW for row in a_rows)
        assert all(_evaluated_after_its_binding_change(row) for row in a_rows)
        assert not [row for row in a_rows if row["complianceState"] != "compliant"]

    def test_a_sweep_does_not_finish_while_a_change_writes_records(self, world):
        """A sweep continued while a binding change has written 100 of DB_A's 300 records goes
        back to its first page, and the rest of the walk fits that call: it evaluates those 100
        and DB_B's last 50. It does not finish: while the change's records phase runs, the call
        that reaches the end answers with the first page, and the first call after the change ends
        goes back once more and finishes. No DB_A record is left pending."""
        tables, sqs = world
        _seed(tables, DB_A, OLD, 300)
        _seed(tables, DB_B, NEW, 250, prefix="y")
        evaluations = Evaluations(tables)
        first = _call(evaluations, _sweep())
        assert len(first["assetsTriggered"]) == 200 and first["NextToken"]

        _begin_bind(DB_A, NEW)
        record = _run_once(sqs, DB_A)
        assert binding_apply.active_phase(record) == binding_apply.PHASE_RECORDS
        assert sum(row["schemaName"] == NEW for row in _rows(tables, DB_A)) == 100

        second = _call(evaluations, _sweep(first["NextToken"]))
        assert len(second["assetsTriggered"]) == 150 and second["assetsRemaining"] == 0
        assert second["NextToken"]
        # Still running: the next call reads the walk again and still does not finish.
        third = _call(evaluations, _sweep(second["NextToken"]))
        assert third["assetsTriggered"] == [] and third["NextToken"]

        _bindingApply.drain(DB_A, sqs, QUEUE)
        responses = _finish(evaluations, _sweep, third["NextToken"])
        assert len(responses) == 1 and len(responses[0]["assetsTriggered"]) == 200

        a_rows = _rows(tables, DB_A)
        assert len(a_rows) == 300 and all(row["schemaName"] == NEW for row in a_rows)
        assert all(_evaluated_after_its_binding_change(row) for row in a_rows)
        assert not [row for row in a_rows if row["complianceState"] != "compliant"]

    def test_a_stopped_records_phase_sends_the_walk_back_once(self, world):
        """A change whose records phase stopped (at its run limit) after the walk started is
        counted up to its last write (`lastProgressAt`): the walk goes back to its first page once
        and then ends, though its registration pass takes more than one call."""
        tables, sqs = world
        _seed(tables, DB_A, OLD, 300)
        evaluations = Evaluations(tables)
        slow = SlowRegistration(DB_A)
        monotonic, register = slow.patches()
        with monotonic, register:
            _begin_bind(DB_A, NEW)
            first = _call(evaluations, _sweep())
            assert first["NextToken"]
            record = _run_once(sqs, DB_A)
            assert binding_apply.stop_at_run_limit(record)
            assert binding_apply.is_stalled(binding_apply.get_record(DB_A))
            _finish(evaluations, _sweep, first["NextToken"])
        assert slow.first_pages == 2
        a_rows = [row for row in _rows(tables, DB_A) if row["schemaName"] == NEW]
        assert len(a_rows) == 100
        assert all(_evaluated_after_its_binding_change(row) for row in a_rows)

    @pytest.mark.parametrize("walk", [_evaluate_all, _sweep], ids=["evaluate-all", "sweep"])
    @pytest.mark.parametrize("stopped", [False, True], ids=["running", "stopped"])
    def test_an_evaluations_phase_does_not_send_the_walk_back(self, world, walk, stopped):
        """The evaluations phase of a change writes no binding. A walk started after the records
        phase ended is not sent back while the evaluations phase runs or after it stopped, so it
        ends though its registration pass takes more than one call."""
        tables, sqs = world
        _seed(tables, DB_A, OLD, 300)
        evaluations = Evaluations(tables)
        _begin_bind(DB_A, NEW, auto_eval=True)
        record = binding_apply.get_record(DB_A)
        while binding_apply.active_phase(record) == binding_apply.PHASE_RECORDS:
            record = _run_once(sqs, DB_A)
        assert binding_apply.active_phase(record) == binding_apply.PHASE_EVALUATIONS
        slow = SlowRegistration(DB_A)
        monotonic, register = slow.patches()
        with monotonic, register:
            first = _call(evaluations, walk())
            assert first["NextToken"]
            if stopped:
                assert binding_apply.stop_at_run_limit(binding_apply.get_record(DB_A))
                assert binding_apply.is_stalled(binding_apply.get_record(DB_A))
            else:
                record = _run_once(sqs, DB_A)
                assert binding_apply.active_phase(record) == binding_apply.PHASE_EVALUATIONS
                assert not binding_apply.is_stalled(record)
            _finish(evaluations, walk, first["NextToken"])
        assert slow.first_pages == 1
        a_rows = _rows(tables, DB_A)
        assert len(a_rows) == 300 and all(row["schemaName"] == NEW for row in a_rows)
        assert all(_evaluated_after_its_binding_change(row) for row in a_rows)
