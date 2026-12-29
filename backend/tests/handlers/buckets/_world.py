# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A moto world for the bucket registration routes: the S3 asset buckets and database tables built from
the CDK storage stack's definitions (`tests/handlers/compliance/_cdkTables.py`), an enforcer whose
decisions a test states per object type and action, and an event builder.

The enforcer stands in for `CasbinEnforcer`: Tier 1 (`enforceAPI`) and Tier 2 (`enforce`) each answer
from the test's rules and record every call, so a test can show which check refused a request. The
production enforcer writes the authorization audit record inside those two calls. Its `service_object`
decides by the same rules without that record, as the production one does; the probe-marked batch of the
advisory `permissions` (`common/denialAuditBatch.DenialAuditBatch`) decides through it, and those decisions
are recorded apart, in `unaudited`.
"""

import contextlib
import json
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from backend.tests.handlers.compliance import _cdkTables

USER_ID = "bucket-admin"
DEPLOYMENT_ACCOUNT = "123456789012"  # public-text: fixture
DEPLOYMENT_REGION = "us-east-1"


class RuleEnforcer:
    """Allows what `rules` allow: {(object_type, action): predicate(object) -> bool}; Tier 1 is `api`."""

    def __init__(self, rules: Optional[Dict[Tuple[str, str], Callable[[Dict[str, Any]], bool]]] = None,
                 api: bool = True):
        self.rules = rules if rules is not None else {}
        self.api = api
        self.calls: List[Tuple[str, str, Dict[str, Any], bool]] = []
        self.unaudited: List[Tuple[str, str, Dict[str, Any], bool]] = []
        self.service_object = _UnauditedDecisions(self)

    def decide(self, obj, action) -> bool:
        rule = self.rules.get((obj.get("object__type"), action))
        if rule is None and obj.get("object__type") == "api":
            # A Tier 1 probe of a route (the advisory permissions' route decisions): `api` unless a test
            # states a rule for it.
            return self.api
        return bool(rule and rule(obj))

    def enforceAPI(self, event):
        self.calls.append(("api", "route", {}, self.api))
        return self.api

    def enforce(self, obj, action):
        allowed = self.decide(obj, action)
        self.calls.append((obj.get("object__type"), action, dict(obj), allowed))
        return allowed

    def denials(self):
        """The refusals the production enforcer writes as ordinary authorization denials."""
        return [call for call in self.calls if not call[3]]


class _UnauditedDecisions:
    """`CasbinEnforcer.service_object`: the same decisions, with no audit record of their own."""

    def __init__(self, owner: RuleEnforcer):
        self._owner = owner

    def enforce(self, obj, action):
        allowed = self._owner.decide(obj, action)
        self._owner.unaudited.append((obj.get("object__type"), action, dict(obj), allowed))
        return allowed


@contextlib.contextmanager
def probe_denial_writes():
    """Records what the probe-marked denial batch (common/denialAuditBatch.py `DenialAuditBatch`) writes:
    yields a list that gains one list of records per write. The batch's log group resolves to a test name
    and its CloudWatch writer is replaced; the records are formatted as the batch formats them."""
    from common.denialAuditBatch import DenialAuditBatch
    writes: List[List[str]] = []
    batch_globals = DenialAuditBatch.flush.__globals__

    def write(log_group_name, messages, audit_event):
        writes.append(list(messages))

    with patch.dict(batch_globals, {"get_log_group_name": lambda key: "test-auditAuthorization"}), \
            patch.object(batch_globals["auditLogging"], "_write_batch_to_cloudwatch", write, create=True):
        yield writes


def probe_record(record: str) -> Tuple[str, str, Dict[str, Any]]:
    """(probe endpoint, action, object) of one probe-marked record."""
    endpoint = record.split("[probe: ", 1)[1].split("]", 1)[0]
    payload = json.loads(record.split("[probe: ", 1)[1].split("] ", 1)[1])
    return endpoint, payload["action"], payload["obj"]


def probe_summary(writes: List[List[str]]) -> Tuple[str, Dict[str, Any]]:
    """(probe endpoint, summary object) of the one advisory summary record an answer writes: asserts the
    answer wrote exactly one record, in one write, and that it is the summary."""
    assert len(writes) == 1 and len(writes[0]) == 1, writes
    endpoint, action, obj = probe_record(writes[0][0])
    assert action == "advisorySummary" and obj["object__type"] == "bucketAnswer", (action, obj)
    return endpoint, obj


def allow_all() -> Dict[Tuple[str, str], Callable[[Dict[str, Any]], bool]]:
    rules = {}
    for object_type in ("bucket", "database", "asset"):
        for action in ("GET", "PUT", "POST", "DELETE"):
            rules[(object_type, action)] = lambda obj: True
    return rules


def event(method: str, path: str, bucket_id: Optional[str] = None, body: Optional[Dict[str, Any]] = None,
          query: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "requestContext": {"http": {"method": method, "path": path}, "requestId": "req-1",
                           "authorizer": {"jwt": {"claims": {"sub": USER_ID}}}},
        "pathParameters": {"bucketId": bucket_id} if bucket_id else None,
        "queryStringParameters": query,
        "body": json.dumps(body) if body is not None else None,
        "headers": {},
    }


@contextlib.contextmanager
def world(service, enforcer: RuleEnforcer, regions: Tuple[str, ...] = (), max_count: int = 25):
    """Yields (call, doubles, audit): `call(event)` runs the handler; `doubles` are the table doubles by
    key (`s3AssetBucketsStorage`, `databaseStorage`); `audit` is the `log_action` stand-in."""
    audit = MagicMock(name="log_action")
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=DEPLOYMENT_REGION)
        patches, doubles = _cdkTables.table_doubles(resource, [service])
        patches += [
            patch.object(service, "CasbinEnforcer", return_value=enforcer),
            patch.object(service, "request_to_claims", lambda _event: {"tokens": [USER_ID], "roles": ["r"]}),
            patch.object(service, "log_action", audit),
            patch.object(service, "DEPLOYMENT_REGION", DEPLOYMENT_REGION),
            patch.object(service, "DEPLOYMENT_ACCOUNT_ID", DEPLOYMENT_ACCOUNT),
            patch.object(service, "DEPLOYMENT_PARTITION", "aws"),
            patch.object(service, "RUNTIME_BUCKET_REGIONS", tuple(regions)),
            patch.object(service, "RUNTIME_BUCKET_MAX_COUNT", max_count),
            patch.object(service, "_reserved_bucket_names", lambda: ["vams-auxiliary-bucket"]),
            # A requested validation run starts (the invoke of the validation function is accepted);
            # tests of the start itself patch it back. create=True: the routes before the invoke had none.
            patch.object(service, "request_validation", MagicMock(name="request_validation", return_value=True),
                         create=True),
        ]
        for active in patches:
            active.start()
        try:
            def call(request_event, allow_5xx=False):
                """(status, body) of the handler's answer; a 5xx fails the test unless it asks for one."""
                response = service.lambda_handler(request_event, MagicMock())
                if not allow_5xx:
                    assert response["statusCode"] < 500, response
                return response["statusCode"], json.loads(response["body"])

            yield call, doubles, audit
        finally:
            for active in reversed(patches):
                active.stop()


def bucket_row(bucket_id: str, bucket_name: str, prefix: str, **attributes) -> Dict[str, Any]:
    row = {"bucketId": bucket_id, "bucketName:baseAssetsPrefix": f"{bucket_name}:{prefix}",
           "bucketName": bucket_name, "baseAssetsPrefix": prefix}
    row.update(attributes)
    return row
