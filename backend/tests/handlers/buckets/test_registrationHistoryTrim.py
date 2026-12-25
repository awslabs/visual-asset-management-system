# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which changes a registration's history keeps when it passes its 10 entries (`transitions`,
`common.bucketRegistrations.trimmed_transitions`), and the first registration time a revive keeps
(`createdAt`) (#1735). On moto tables built from the CDK storage stack's definitions, with the registration
routes and the table populator on one buckets table, and on the rule itself.

What each case pins:
- a run-time row registered, enabled, disabled and enabled again four times, deleted and registered again
  keeps its registration, its first enable, its deletion and its revive: the disables and re-enables,
  which the history line does not name, go first, oldest first;
- a row whose named steps alone pass the cap keeps its first step (the registration) to the end and loses
  the oldest named step after it; the newest entry always stays;
- a drop never changes the step another kept entry names (an enable is a step only as the first after a
  registration or a revive);
- the deploy-time populator (adoption, removal) and the rollback of an adoption trim by the same rule;
- a revive keeps the first registration time (`createdAt`, which the answer carries), while `registeredAt`
  is the revive's.
The time format of the entries is pinned in `test_registrationTransitionTime.py`.
"""

from datetime import datetime, timezone
from typing import Dict, List

import boto3
import pytest

from backend.backend.common import bucketRegistrations as registrations
from backend.backend.common.bucketRegistrations import validation_settings_hash
from backend.tests.handlers.buckets._world import bucket_row, event
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_adoption import (
    BUCKET, REGION, REGISTER, RUNTIME_ID, _items, routes_and_deployment)
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_rollback import Deployments
from backend.tests.handlers.buckets.test_registrationHistory import DEFAULT_ENTRY, _default_row, _projects_entry

SORT = f"{BUCKET}:projects/"
WHOLE_SECOND = "%Y-%m-%dT%H:%M:%SZ"


def _entry(day: int, source: str, target: str, by: str = "bucket-admin") -> Dict[str, str]:
    return {"at": f"2026-12-{day:02d}T00:00:00Z", "from": source, "to": target, "by": by}


def _newest_first(oldest_first: List[Dict[str, str]]) -> List[Dict[str, str]]:
    return list(reversed(oldest_first))


REGISTERED = ("none", "runtime:pending")
ENABLED = ("runtime:pending", "runtime:active")
DISABLED = ("runtime:active", "runtime:disabled")
RE_ENABLED = ("runtime:disabled", "runtime:active")
DELETED = ("runtime:disabled", "runtime:disconnected")
REVIVED = ("runtime:disconnected", "runtime:pending")


def _steps(transitions) -> List[tuple]:
    """(from, to) of each entry, oldest first."""
    return [(entry["from"], entry["to"]) for entry in reversed(transitions)]


def _churned_history() -> List[Dict[str, str]]:
    """12 entries, newest first: registered, enabled, four disables and four re-enables, adopted by the
    deployment, removed from the configuration (the shape of a location moved into the configuration and
    out again after much churn)."""
    oldest_first = [_entry(1, *REGISTERED), _entry(2, *ENABLED)]
    for day in range(3, 11, 2):
        oldest_first += [_entry(day, *DISABLED), _entry(day + 1, *RE_ENABLED)]
    oldest_first += [_entry(11, "runtime:active", "static:active", "deployment"),
                     _entry(12, "static:active", "static:disconnected", "deployment")]
    return _newest_first(oldest_first)


def _named(transitions) -> List[tuple]:
    steps = registrations.transition_steps(transitions)
    return [(entry["from"], entry["to"]) for entry, step in zip(reversed(transitions), reversed(steps)) if step]


def _set_passed_validation(table, bucket_id: str) -> None:
    row = table.get_item(Key={"bucketId": bucket_id, "bucketName:baseAssetsPrefix": SORT})["Item"]
    validation = {"runId": "run-1", "state": "passed", "settingsHash": validation_settings_hash(row),
                  "startedAt": datetime.now(timezone.utc).isoformat(),
                  "finishedAt": datetime.now(timezone.utc).isoformat(), "checks": []}
    table.update_item(Key={"bucketId": bucket_id, "bucketName:baseAssetsPrefix": SORT},
                      UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": validation})


def _status(call, bucket_id: str, status: str) -> int:
    return call(event("PUT", f"/buckets/{bucket_id}", bucket_id, body={"status": status}))[0]


@pytest.mark.unit
class TestTheRule:
    def test_a_row_with_12_entries_of_which_8_are_disables_and_re_enables_keeps_every_named_step(self):
        history = _churned_history()
        revive = _entry(13, "static:disconnected", "runtime:pending")
        kept = registrations.with_transition(history, revive)
        assert len(kept) == registrations.MAX_TRANSITIONS
        assert kept[0] == revive
        # Every step the line names is kept, in order: the registration, the first enable, the adoption, the
        # removal and the revive; the three oldest re-enable and disable entries went.
        assert _named(kept) == [REGISTERED, ENABLED, ("runtime:active", "static:active"),
                                ("static:active", "static:disconnected"), ("static:disconnected", "runtime:pending")]
        assert _steps(kept)[:2] == [REGISTERED, ENABLED]
        assert _steps(kept)[2:7] == [RE_ENABLED, DISABLED, RE_ENABLED, DISABLED, RE_ENABLED]
        # The 12 stored entries are themselves cut the same way.
        trimmed = registrations.trimmed_transitions(history)
        assert len(trimmed) == registrations.MAX_TRANSITIONS
        assert _steps(trimmed)[:2] == [REGISTERED, ENABLED] and trimmed[0] == history[0]

    def test_a_row_whose_named_steps_alone_pass_the_cap_trims_the_oldest_named_step_last(self):
        # Registered, enabled, disabled, deleted, then brought back and deleted again five times: every
        # entry but the disable names a step.
        oldest_first = [_entry(1, *REGISTERED), _entry(2, *ENABLED), _entry(3, *DISABLED), _entry(4, *DELETED)]
        for day in range(5, 15, 2):
            oldest_first += [_entry(day, *REVIVED), _entry(day + 1, "runtime:pending", "runtime:disconnected")]
        history: List[Dict[str, str]] = []
        for entry in oldest_first:
            history = registrations.with_transition(history, entry)
        assert len(oldest_first) == 14 and len(history) == registrations.MAX_TRANSITIONS
        # The disable went first, then the oldest named steps after the registration (the first enable, the
        # first delete, the first revive); the registration, the oldest step, stays.
        assert history[-1] == oldest_first[0]
        assert history[:-1] == _newest_first(oldest_first[5:])
        assert all(registrations.transition_steps(history))
        # However many more named steps follow, the registration is the last to go.
        for day in range(15, 40):
            history = registrations.with_transition(history, _entry(day % 28 + 1, *REVIVED if day % 2 else
                                                                    ("runtime:pending", "runtime:disconnected")))
            assert history[-1] == oldest_first[0] and len(history) == registrations.MAX_TRANSITIONS

    def test_the_newest_entry_always_stays(self):
        oldest_first = [_entry(1, *REGISTERED), _entry(2, *ENABLED)]
        for day in range(3, 11, 2):
            oldest_first += [_entry(day, "runtime:active", "static:active", "deployment"),
                             _entry(day + 1, "static:active", "runtime:active", "deployment")]
        history = _newest_first(oldest_first)
        assert len(history) == 10 and all(registrations.transition_steps(history))
        disable = _entry(20, *DISABLED)
        kept = registrations.with_transition(history, disable)
        assert kept[0] == disable and len(kept) == registrations.MAX_TRANSITIONS
        assert kept[-1] == oldest_first[0]

    def test_a_drop_never_changes_the_step_another_kept_entry_names(self):
        # Registered and enabled, the key changed (pending again), then adopted and rolled back four times
        # (neither ends a wait for the first enable), then enabled after the key change: that enable is not
        # a step, and dropping the first enable would make it one. The rule drops the oldest adoption instead.
        oldest_first = [_entry(1, *REGISTERED), _entry(2, *ENABLED), _entry(3, "runtime:active", "runtime:pending")]
        for day in range(4, 12, 2):
            oldest_first += [_entry(day, "runtime:pending", "static:active", "deployment"),
                             _entry(day + 1, "static:active", "runtime:pending", "deployment")]
        oldest_first.append(_entry(12, *ENABLED))
        history = _newest_first(oldest_first)
        assert registrations.transition_steps(history)[0] is None
        kept = registrations.trimmed_transitions(history)
        assert len(kept) == registrations.MAX_TRANSITIONS
        assert _steps(kept)[:2] == [REGISTERED, ENABLED]
        assert kept[0] == history[0] and registrations.transition_steps(kept)[0] is None
        # The kept entries name the steps they named before the cut.
        before = dict(zip(map(id, history), registrations.transition_steps(history)))
        assert [before[id(entry)] for entry in kept] == registrations.transition_steps(kept)

    def test_a_short_history_is_kept_whole(self):
        history = _newest_first([_entry(1, *REGISTERED), _entry(2, *ENABLED), _entry(3, *DISABLED)])
        assert registrations.trimmed_transitions(history) == history
        assert registrations.with_transition(history[1:], history[0]) == history
        assert registrations.trimmed_transitions(None) == []


@pytest.mark.unit
class TestThroughTheRoutes:
    def test_a_history_under_the_cap_keeps_every_change_in_order(self):
        """Control: below 10 entries nothing is dropped, newest first."""
        with routes_and_deployment([_default_row()]) as (call, _deploy, table):
            _status_code, body = call(event("POST", "/buckets/register", body=REGISTER))
            bucket_id = body["bucket"]["bucketId"]
            _set_passed_validation(table, bucket_id)
            statuses = [_status(call, bucket_id, "active"), _status(call, bucket_id, "disabled"),
                        _status(call, bucket_id, "active")]
            answer_status, answer = call(event("GET", f"/buckets/{bucket_id}", bucket_id))
        assert statuses == [200, 200, 200] and answer_status == 200, answer
        assert _steps(answer["transitions"]) == [REGISTERED, ENABLED, DISABLED, RE_ENABLED]
        assert answer["status"] == "active"

    def test_a_churned_run_time_row_deleted_and_registered_again_keeps_its_registration(self):
        with routes_and_deployment([_default_row()]) as (call, _deploy, table):
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            bucket_id = body["bucket"]["bucketId"]
            registered = _items(table)[bucket_id]
            _set_passed_validation(table, bucket_id)
            statuses = [_status(call, bucket_id, "active")]
            for _ in range(4):
                statuses += [_status(call, bucket_id, "disabled"), _status(call, bucket_id, "active")]
            statuses.append(_status(call, bucket_id, "disabled"))
            delete_status, deleted = call(event("DELETE", f"/buckets/{bucket_id}", bucket_id))
            revive_status, _revived = call(event("POST", "/buckets/register", body=REGISTER))
            answer_status, answer = call(event("GET", f"/buckets/{bucket_id}", bucket_id))
        assert status == 201 and set(statuses) == {200}, statuses
        assert delete_status == 200 and deleted["action"] == "disconnected", deleted
        assert revive_status == 200 and answer_status == 200, answer
        transitions = answer["transitions"]
        # 13 changes; the 10 kept start with the registration and the first enable.
        assert len(transitions) == registrations.MAX_TRANSITIONS
        assert _steps(transitions)[:2] == [REGISTERED, ENABLED]
        assert _named(transitions) == [REGISTERED, ENABLED, ("runtime:disabled", "runtime:disconnected"), REVIVED]
        assert transitions[-1]["at"] == registered["registeredAt"]
        # The revive keeps the first registration time; registeredAt is the revive's.
        assert answer["createdAt"] == registered["createdAt"] == registered["registeredAt"]
        assert answer["registeredAt"] == transitions[0]["at"]

    def test_a_revive_keeps_the_first_registration_time(self):
        first = "2026-12-01T09:30:00Z"
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="disabled", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, createdAt=first, registeredAt=first,
                             activatedAt="2026-12-02T00:00:00Z",
                             transitions=_newest_first([_entry(3, *DISABLED)]))
        with routes_and_deployment([_default_row(), runtime]) as (call, _deploy, table):
            assert call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))[0] == 200
            status, body = call(event("POST", "/buckets/register", body=REGISTER))
            stored = _items(table)[RUNTIME_ID]
            answer_status, answer = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert status == 200 and body["revived"] is True
        assert stored["createdAt"] == first and stored["registeredAt"] != first
        assert answer_status == 200 and answer["createdAt"] == first
        assert body["bucket"]["createdAt"] == first
        assert answer["registeredAt"] == stored["registeredAt"]


@pytest.mark.unit
class TestThroughTheDeployment:
    def test_an_adoption_of_a_short_history_adds_its_entry_in_front(self):
        """Control: an adoption of a history under the cap keeps every entry after its own."""
        history = _churned_history()[8:]
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="active", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, registeredAt="2026-12-01T00:00:00Z",
                             activatedAt="2026-12-02T00:00:00Z", transitions=history)
        with routes_and_deployment([_default_row(), runtime]) as (_call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            adopting = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            adopted = _items(table)[RUNTIME_ID]
        assert adopting["ok"], adopting
        assert adopted["transitions"][1:] == history
        assert _steps(adopted["transitions"])[-1] == ("runtime:active", "static:active")

    def test_an_adoption_and_a_removal_of_a_full_history_keep_the_registration(self):
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="active", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, createdAt="2026-12-01T00:00:00Z",
                             registeredAt="2026-12-01T00:00:00Z", activatedAt="2026-12-02T00:00:00Z",
                             transitions=_churned_history()[2:])
        assert len(runtime["transitions"]) == registrations.MAX_TRANSITIONS
        with routes_and_deployment([_default_row(), runtime]) as (call, deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            adopting = deploy.run([DEFAULT_ENTRY, _projects_entry()])
            adopted = _items(table)[RUNTIME_ID]
            removing = deploy.run([DEFAULT_ENTRY])
            removed = _items(table)[RUNTIME_ID]
            status, _body = call(event("POST", "/buckets/register", body=REGISTER))
            answer_status, answer = call(event("GET", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert adopting["ok"] and removing["ok"], (adopting, removing)
        assert _steps(adopted["transitions"])[:2] == [REGISTERED, ENABLED]
        assert adopted["transitions"][0]["at"] == adopted["adoptedAt"]
        assert _steps(removed["transitions"])[:2] == [REGISTERED, ENABLED]
        assert removed["transitions"][0]["at"] == removed["retiredAt"]
        assert status == 200 and answer_status == 200, answer
        assert _named(answer["transitions"]) == [REGISTERED, ENABLED, ("runtime:active", "static:active"),
                                                 ("static:active", "static:disconnected"),
                                                 ("static:disconnected", "runtime:pending")]
        assert answer["createdAt"] == "2026-12-01T00:00:00Z"
        for entry in answer["transitions"]:
            assert datetime.strptime(entry["at"], WHOLE_SECOND), entry

    def test_the_rollback_of_an_adoption_keeps_the_registration(self):
        runtime = bucket_row(RUNTIME_ID, BUCKET, "projects/", source="runtime", status="active", bucketRegion=REGION,
                             assetLayout="{assetId}", isDefault=False, registeredAt="2026-12-01T00:00:00Z",
                             activatedAt="2026-12-02T00:00:00Z", transitions=_churned_history()[2:])
        with routes_and_deployment([_default_row(), runtime]) as (_call, _deploy, table):
            boto3.client("s3", region_name=REGION).create_bucket(Bucket="vams-default")
            deploys = Deployments(table.name)
            assert deploys.forward([DEFAULT_ENTRY], "2026-12-20T00:00:00Z")["ok"]
            assert deploys.forward([DEFAULT_ENTRY, _projects_entry()], "2026-12-21T00:00:00Z")["ok"]
            rolled_back = deploys.roll_back()
            reverted = _items(table)[RUNTIME_ID]
        assert rolled_back["ok"], rolled_back
        assert reverted["source"] == "runtime"
        assert len(reverted["transitions"]) == registrations.MAX_TRANSITIONS
        assert _steps(reverted["transitions"])[:2] == [REGISTERED, ENABLED]
        assert _steps(reverted["transitions"])[-2:] == [("runtime:active", "static:active"),
                                                        ("static:active", "runtime:active")]
        assert datetime.strptime(reverted["transitions"][0]["at"], WHOLE_SECOND)
