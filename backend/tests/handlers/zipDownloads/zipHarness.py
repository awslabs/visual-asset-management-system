# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Test harness for the Download as Zip handlers.

Loads the REAL handler modules by path (the root conftest shadows the handlers package with mocks)
with boto3 patched, the real shared modules they need installed in sys.modules, and the auth modules
replaced by switchable stubs. Every AWS dependency is an in-memory double defined here, so the tests
exercise the real conditional-write, paging and cleanup logic rather than asserting on mock calls.
"""

import base64
import importlib.util
import io
import json
import os
import re
import sys
import threading
import time
import types
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

# Env read at handler import time (module-level seeding is fine per tests/CLAUDE.md).
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE_NAME", "zipDownloadRequestsTable")
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "workflowExecutionsV2Table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "assetStorageTable")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "s3AssetBucketsStorageTable")
os.environ.setdefault("S3_ASSET_AUXILIARY_BUCKET", "test-asset-auxiliary-bucket")

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend"))
AUX = "test-asset-auxiliary-bucket"
ASSET_BUCKET = "asset-bucket"


def _client_error(code, op="Op", headers=None):
    response = {"Error": {"Code": code, "Message": code}}
    if headers:
        response["ResponseMetadata"] = {"HTTPHeaders": dict(headers)}
    return ClientError(response, op)


def _load(name, rel_path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(BACKEND, rel_path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# DynamoDB double
# ---------------------------------------------------------------------------

def _key_value(condition):
    """The value of a boto3 Key(...).eq(...) condition (the partition part of an And)."""
    expression = condition.get_expression()
    if expression["operator"] == "AND":
        return _key_value(expression["values"][0])
    return expression["values"][1]


def _sort_value(condition):
    """The sort-key value of a ``Key(pk).eq(..) & Key(sk).eq(..)`` condition, or None."""
    expression = condition.get_expression()
    if expression["operator"] == "AND":
        return expression["values"][1].get_expression()["values"][1]
    return None


class FakeTable:
    """A dict-backed table that evaluates the expressions the zip handlers write."""

    def __init__(self, hash_key, range_key=None, indexes=None):
        self.hash_key, self.range_key = hash_key, range_key
        self.indexes = indexes or {}
        self.items = {}
        self.writes = []

    def _k(self, key):
        return (key[self.hash_key], key.get(self.range_key) if self.range_key else None)

    def get_item(self, Key, ConsistentRead=False, **_):
        item = self.items.get(self._k(Key))
        return {"Item": json.loads(json.dumps(item))} if item else {}

    def put_item(self, Item, ConditionExpression=None, **_):
        if ConditionExpression and "attribute_not_exists" in ConditionExpression \
                and self._k(Item) in self.items:
            raise _client_error("ConditionalCheckFailedException", "PutItem")
        self.items[self._k(Item)] = json.loads(json.dumps(Item))
        self.writes.append(("put", Item))

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeNames=None,
                    ExpressionAttributeValues=None, **_):
        cond = ConditionExpression or ""
        row = self.items.get(self._k(Key))
        names, values = ExpressionAttributeNames or {}, ExpressionAttributeValues or {}
        ok = not ("attribute_exists" in cond and row is None)
        m = re.search(r"(#?\w+) = (:\w+)", cond)
        if ok and row is not None and m:
            ok = row.get(names.get(m.group(1), m.group(1))) == values[m.group(2)]
        if ok and row is not None and "attribute_not_exists(workflowExecutionId)" in cond:
            ok = not row.get("workflowExecutionId")
        if not ok:
            raise _client_error("ConditionalCheckFailedException", "DeleteItem")
        self.items.pop(self._k(Key), None)
        self.writes.append(("delete", Key))

    def update_item(self, Key, UpdateExpression, ConditionExpression=None,
                    ExpressionAttributeNames=None, ExpressionAttributeValues=None, **_):
        names = ExpressionAttributeNames or {}
        values = ExpressionAttributeValues or {}
        row = self.items.get(self._k(Key))
        cond = ConditionExpression or ""

        def attr(token):
            return names.get(token, token)

        ok = True
        if "attribute_exists(requestId)" in cond and row is None:
            ok = False
        if ok and row is not None:
            m = re.search(r"(#?\w+) IN \(([^)]*)\)", cond)
            if m:
                allowed = [values[v.strip()] for v in m.group(2).split(",")]
                ok = row.get(attr(m.group(1))) in allowed
            m = re.search(r"workflowExecutionId = (:\w+)", cond)
            if ok and m and "attribute_not_exists(workflowExecutionId)" not in cond:
                ok = row.get("workflowExecutionId") == values[m.group(1)]
            m = re.search(r"runCheckedAt < (:\w+)", cond)
            if ok and m and row.get("runCheckedAt") is not None:
                ok = row["runCheckedAt"] < values[m.group(1)]
            if ok and "attribute_not_exists(cancelRequestedAt)" in cond:
                ok = not row.get("cancelRequestedAt")
        if row is None and cond:
            ok = False
        if not ok:
            raise _client_error("ConditionalCheckFailedException", "UpdateItem")
        row = row or dict(Key)
        assignments = UpdateExpression.replace("SET ", "", 1).split(",")
        for assignment in assignments:
            left, right = [p.strip() for p in assignment.split("=")]
            row[attr(left)] = json.loads(json.dumps(values[right]))
        self.items[self._k(Key)] = row
        self.writes.append(("update", Key, UpdateExpression))
        return {}

    def query(self, KeyConditionExpression, IndexName=None, Limit=None, ScanIndexForward=True,
              ExclusiveStartKey=None, FilterExpression=None, **_):
        pk_name = self.indexes.get(IndexName, self.hash_key) if IndexName else self.hash_key
        pk_value = _key_value(KeyConditionExpression)
        sk_value = _sort_value(KeyConditionExpression)
        rows = [r for r in self.items.values() if r.get(pk_name) == pk_value
                and (sk_value is None or r.get(self.range_key) == sk_value)]
        rows.sort(key=lambda r: r.get(self.range_key) or "", reverse=not ScanIndexForward)
        if ExclusiveStartKey:
            start = ExclusiveStartKey[self.range_key]
            rows = [r for r in rows if (r[self.range_key] < start if not ScanIndexForward
                                        else r[self.range_key] > start)]
        page, more = (rows[:Limit], len(rows) > Limit) if Limit else (rows, False)
        if FilterExpression is not None:
            expr = FilterExpression.get_expression()
            name, value = expr["values"][0].name, expr["values"][1]
            if expr["operator"] == "=":
                page_out = [r for r in page if r.get(name) == value]
            else:
                page_out = [r for r in page if r.get(name) in value]
        else:
            page_out = page
        response = {"Items": json.loads(json.dumps(page_out))}
        if more:
            last = page[-1]
            lek = {self.hash_key: last[self.hash_key], self.range_key: last[self.range_key]}
            if IndexName:
                lek[pk_name] = last[pk_name]
            response["LastEvaluatedKey"] = lek
        return response


class FakeJobsTable:
    """The jobs table as common.jobs.store.JobStore writes it: a conditional create, an update that sets
    fields while the stored state is one of the expected ones (and the version matches, when given),
    and the open-jobs index query."""

    def __init__(self):
        self.items = {}

    def get_item(self, Key, **_):
        item = self.items.get(Key["jobId"])
        return {"Item": json.loads(json.dumps(item))} if item else {}

    def put_item(self, Item, ConditionExpression=None, **_):
        if ConditionExpression and Item["jobId"] in self.items:
            raise _client_error("ConditionalCheckFailedException", "PutItem")
        self.items[Item["jobId"]] = json.loads(json.dumps(Item))

    def update_item(self, Key, UpdateExpression, ConditionExpression, ExpressionAttributeNames,
                    ExpressionAttributeValues, **_):
        row = self.items.get(Key["jobId"])
        names, values = ExpressionAttributeNames, ExpressionAttributeValues
        allowed = [values[t.strip()] for t in
                   re.search(r"#s IN \(([^)]*)\)", ConditionExpression).group(1).split(",")]
        ok = row is not None and row.get("state") in allowed
        if ok and "version = :ver" in ConditionExpression:
            ok = int(row.get("version", 0)) == values[":ver"]
        if ok and "#s IN (:q, :r)" in ConditionExpression and ":q" in values:
            ok = row.get("state") in (values[":q"], values[":r"])
        if ok and "#k = :kind" in ConditionExpression:
            ok = row.get("kind") == values[":kind"] and row.get("ownerUserId") == values[":owner"]
        if not ok:
            error = _client_error("ConditionalCheckFailedException", "UpdateItem")
            if row is not None and _.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD":
                error.response["Item"] = json.loads(json.dumps(row))
            raise error
        self.writes = getattr(self, "writes", []) + [("update", Key["jobId"])]
        expression = UpdateExpression
        removes = []
        if " REMOVE " in expression:
            expression, removed = expression.split(" REMOVE ", 1)
            removes = [r.strip() for r in removed.split(",")]
        version_clause = "version = if_not_exists(version, :zero) + :one"
        if version_clause in expression:
            row["version"] = int(row.get("version", 0)) + 1
            expression = expression.replace(version_clause + ", ", "").replace(version_clause, "")
        for assignment in expression.replace("SET ", "", 1).split(","):
            if not assignment.strip():
                continue
            left, right = [p.strip() for p in assignment.split("=", 1)]
            row[names.get(left, left)] = json.loads(json.dumps(values[right]))
        for name in removes:
            row.pop(name, None)
        return {"Attributes": json.loads(json.dumps(row))}

    def query(self, IndexName, KeyConditionExpression, Limit=None, ScanIndexForward=True, **_):
        expression = KeyConditionExpression.get_expression()
        while expression["operator"] == "AND":
            expression = expression["values"][0].get_expression()
        name, value = expression["values"][0].name, expression["values"][1]
        rows = sorted((r for r in self.items.values() if r.get(name) == value),
                      key=lambda r: r["jobId"], reverse=not ScanIndexForward)
        return {"Items": json.loads(json.dumps(rows[:Limit] if Limit else rows))}


# ---------------------------------------------------------------------------
# S3 and Lambda doubles
# ---------------------------------------------------------------------------

class FakeS3:
    def __init__(self):
        # (bucket, key) -> list of versions, newest first:
        #   {"VersionId", "Size", "ContentType", "StorageClass", "Metadata", "DeleteMarker"}
        self.objects = {}
        self.uploads = []  # {"Bucket", "Key", "UploadId"}
        self.aborted = []
        self.puts = {}
        self.presigned = []
        # Every listing call, as (operation, Prefix, Delimiter). Each one costs page_seconds on the
        # calling thread's clock, so a test that reads time from it (use_clock) gives a listing page the
        # cost it has against Amazon S3 without waiting for it, and calls made in parallel on a pool
        # cost what they would: a thread sees `clock` (the time its request started, which the calling
        # thread's own calls advance) plus its own calls. max_clock() is the request's elapsed time.
        self.list_calls = []
        self.page_seconds = 0.0
        self.page_hold = 0.0
        self.clock = 0.0
        self._main = threading.get_ident()
        self._thread_cost = {}
        self._clock_lock = threading.Lock()

    def _listed(self, operation, prefix, delimiter=None):
        self.list_calls.append((operation, prefix, delimiter))
        with self._clock_lock:
            me = threading.get_ident()
            if me == self._main:
                self.clock += self.page_seconds
            else:
                self._thread_cost[me] = self._thread_cost.get(me, 0.0) + self.page_seconds
        if self.page_hold:
            # Held for real, briefly, so the calls a pool submits together run on separate threads as
            # they would against Amazon S3, instead of one fast thread taking them all in turn.
            time.sleep(self.page_hold)

    def monotonic(self):
        me = threading.get_ident()
        return self.clock + (0.0 if me == self._main else self._thread_cost.get(me, 0.0))

    def max_clock(self):
        return self.clock + max(self._thread_cost.values(), default=0.0)

    def new_request(self):
        """A request starts at the latest time any thread reached; pool threads start fresh."""
        with self._clock_lock:
            self.clock = self.max_clock()
            self._thread_cost = {}
            self.list_calls.clear()

    def add(self, key, size=10, version="v1", bucket=ASSET_BUCKET, content_type="model/gltf-binary",
            storage_class="STANDARD", metadata=None, delete_marker=False):
        self.objects.setdefault((bucket, key), []).insert(0, {
            "VersionId": version, "Size": size, "ContentType": content_type,
            "StorageClass": storage_class, "Metadata": metadata or {}, "DeleteMarker": delete_marker})

    def head_object(self, Bucket, Key, VersionId=None):
        versions = self.objects.get((Bucket, Key))
        if not versions:
            raise _client_error("404", "HeadObject")
        chosen = versions[0] if not VersionId else next(
            (v for v in versions if v["VersionId"] == VersionId), None)
        if chosen is None:
            raise _client_error("404", "HeadObject")
        if chosen["DeleteMarker"]:
            # Amazon S3 marks both answers with x-amz-delete-marker: true.
            raise _client_error("405" if VersionId else "404", "HeadObject",
                                {"x-amz-delete-marker": "true"})
        head = {"ContentLength": chosen["Size"], "ContentType": chosen["ContentType"],
                "Metadata": chosen["Metadata"], "VersionId": chosen["VersionId"]}
        if chosen["StorageClass"] != "STANDARD":
            head["StorageClass"] = chosen["StorageClass"]
        return head

    def list_object_versions(self, Bucket, Prefix, MaxKeys=1000, KeyMarker="", VersionIdMarker="", **_):
        """Every version and delete marker under Prefix, MaxKeys entries a page (key order, newest
        version first), continued from KeyMarker and VersionIdMarker as Amazon S3 does."""
        self._listed("list_object_versions", Prefix)
        entries = [(key, v, i == 0) for (bucket, key), versions in sorted(self.objects.items())
                   if bucket == Bucket and key.startswith(Prefix) for i, v in enumerate(versions)]
        start = 0
        if KeyMarker:
            after = [n for n, (key, v, _) in enumerate(entries) if key == KeyMarker
                     and (not VersionIdMarker or v["VersionId"] == VersionIdMarker)]
            start = after[-1] + 1 if after else next(
                (n for n, (key, _, _) in enumerate(entries) if key > KeyMarker), len(entries))
        page = entries[start:start + MaxKeys]
        versions, markers = [], []
        for key, v, latest in page:
            item = {"Key": key, "VersionId": v["VersionId"], "IsLatest": latest,
                    "Size": v["Size"], "StorageClass": v["StorageClass"]}
            (markers if v["DeleteMarker"] else versions).append(item)
        result = {"Versions": versions, "DeleteMarkers": markers,
                  "IsTruncated": start + MaxKeys < len(entries)}
        if result["IsTruncated"]:
            result["NextKeyMarker"], result["NextVersionIdMarker"] = page[-1][0], page[-1][1]["VersionId"]
        return result

    def list_objects_v2(self, Bucket, Prefix="", Delimiter=None, MaxKeys=1000, ContinuationToken=None,
                        StartAfter=None, **_):
        """The current objects under Prefix (a key whose newest version is a delete marker is not
        listed), MaxKeys entries a page in key order, after StartAfter when given. With a Delimiter, a
        deeper key is rolled up into its CommonPrefixes entry, as Amazon S3 does."""
        self._listed("list_objects_v2", Prefix, Delimiter)
        rows, rolled_up = [], set()
        for (bucket, key), versions in sorted(self.objects.items()):
            if bucket != Bucket or not key.startswith(Prefix) or versions[0]["DeleteMarker"]:
                continue
            rest = key[len(Prefix):]
            if Delimiter and Delimiter in rest:
                common = Prefix + rest.split(Delimiter, 1)[0] + Delimiter
                if common not in rolled_up:
                    rolled_up.add(common)
                    rows.append((common, None))
                continue
            v = versions[0]
            rows.append((key, {"Key": key, "Size": v["Size"], "StorageClass": v["StorageClass"]}))
        rows.sort(key=lambda row: row[0])
        start = 0
        after = ContinuationToken or StartAfter
        if after:
            start = next((n for n, (name, _) in enumerate(rows) if name > after), len(rows))
        page = rows[start:start + MaxKeys]
        result = {"Contents": [obj for _, obj in page if obj],
                  "CommonPrefixes": [{"Prefix": name} for name, obj in page if not obj],
                  "KeyCount": len(page), "IsTruncated": start + MaxKeys < len(rows)}
        if result["IsTruncated"]:
            result["NextContinuationToken"] = page[-1][0]
        return result

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.puts[(Bucket, Key)] = Body
        self.add(Key, size=len(Body), version=f"p{len(self.puts)}", bucket=Bucket,
                 content_type=kwargs.get("ContentType", ""))

    def get_object(self, Bucket, Key, **_):
        if (Bucket, Key) not in self.puts or (Bucket, Key) not in self.objects:
            raise _client_error("NoSuchKey", "GetObject")
        body = self.puts[(Bucket, Key)]
        return {"Body": io.BytesIO(body if isinstance(body, bytes) else body.encode("utf-8"))}

    def delete_object(self, Bucket, Key, **_):
        self.objects.pop((Bucket, Key), None)

    def delete_objects(self, Bucket, Delete):
        for obj in Delete["Objects"]:
            self.objects.pop((Bucket, obj["Key"]), None)
        return {}

    def list_multipart_uploads(self, Bucket, Prefix, **_):
        return {"Uploads": [u for u in self.uploads if u["Bucket"] == Bucket
                            and u["Key"].startswith(Prefix)], "IsTruncated": False}

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.aborted.append((Bucket, Key, UploadId))
        self.uploads = [u for u in self.uploads if u["UploadId"] != UploadId]

    def list_parts(self, Bucket, Key, UploadId, **_):
        # The abort sweep's check (common/zipDownloads.abort_until_gone, #1125 D16).
        if not any(u["UploadId"] == UploadId and u["Key"] == Key for u in self.uploads):
            raise _client_error("NoSuchUpload", "ListParts")
        return {"Parts": []}

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.presigned.append((op, Params, ExpiresIn))
        return f"https://signed.example/{Params['Key']}?X-Amz-Signature=secret"


class FakeLambda:
    def __init__(self):
        self.calls = []
        self.responses = {}
        # FunctionName -> callable(event) run before answering (a side effect of the invoked function).
        self.effects = {}

    def invoke(self, FunctionName, InvocationType, Payload):
        event = json.loads(Payload.decode("utf-8"))
        self.calls.append((FunctionName, InvocationType, event))
        if FunctionName in self.effects:
            self.effects[FunctionName](event)
        # The execute handler's success envelope ({"message": ExecuteWorkflowResponseModel}); the
        # execution service's abort and details routes are read for their status code only.
        answer = self.responses.get(FunctionName, (200, {"message": {"executionId": "exec-1"}}))
        # A list answers its entries in turn, repeating the last one.
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        status, body = answer
        return {"Payload": io.BytesIO(json.dumps({"statusCode": status,
                                                  "body": json.dumps(body)}).encode("utf-8"))}


# ---------------------------------------------------------------------------
# Auth stubs and module loading
# ---------------------------------------------------------------------------

class AuthState:
    """Switchable identity and decisions for the stubbed Casbin enforcer."""

    def __init__(self):
        self.user = "alice"
        self.api_allowed = True
        self.denied_assets = set()
        # (method, path regex) pairs the Tier-1 decision of a concrete path other than the called
        # one refuses (the file download route, a row's URL or DELETE route).
        self.denied_routes = set()

    def route_allowed(self, method, path):
        return self.api_allowed and not any(
            m == method and re.fullmatch(pattern, path) for m, pattern in self.denied_routes)

    def claims(self, event):
        if self.user is None:
            return {"tokens": [], "roles": []}
        return {"tokens": [self.user], "roles": ["role"], "mfaEnabled": False}


AUTH = AuthState()


class StubService:
    """The enforcer's service object: the handler's advisory Tier-1 checks of other paths."""

    def enforce(self, obj, act):
        assert obj.get("object__type") == "api"
        return AUTH.route_allowed(act, obj["route__path"])


class StubEnforcer:
    def __init__(self, claims_and_roles):
        self.claims = claims_and_roles
        self.service_object = StubService()

    def enforceAPI(self, event, *_):
        return AUTH.api_allowed

    def enforce(self, obj, act):
        assert obj.get("object__type") == "asset"
        assert act == "GET"
        return obj.get("assetId") not in AUTH.denied_assets


def _register_jobs_modules():
    """The Jobs framework modules the service imports (the root harness stubs ``common`` as a module
    that is not a package, so they are registered by path, as tests/handlers/jobs/conftest.py does)."""
    for name, rel in (("common.jobs", "common/jobs/__init__.py"), ("common.jobs.states", "common/jobs/states.py"),
                      ("common.jobs.kinds", "common/jobs/kinds.py"), ("common.jobs.store", "common/jobs/store.py"),
                      ("common.boundedCall", "common/boundedCall.py"),
                      ("common.jobs.service", "common/jobs/service.py")):
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, "__file__", None):
            continue
        if name == "common.jobs":
            spec = importlib.util.spec_from_file_location(
                name, os.path.join(BACKEND, rel),
                submodule_search_locations=[os.path.join(BACKEND, "common", "jobs")])
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        else:
            _load(name, rel)
    setattr(sys.modules["common"], "jobs", sys.modules["common.jobs"])
    existing = sys.modules.get("common.zipJobKind")
    if existing is None or not getattr(existing, "__file__", None):
        _load("common.zipJobKind", "common/zipJobKind.py")
    setattr(sys.modules["common"], "zipJobKind", sys.modules["common.zipJobKind"])


@contextmanager
def _module_overrides():
    names = ("handlers", "handlers.auth", "handlers.authz", "common.zipDownloads",
             "common.workflows", "common.workflows.systemPipelines", "common.zipJobKind")
    saved = {n: sys.modules.get(n) for n in names}
    common_saved = getattr(sys.modules.get("common"), "zipDownloads", None)
    try:
        auth = types.ModuleType("handlers.auth")
        auth.request_to_claims = AUTH.claims
        authz = types.ModuleType("handlers.authz")
        authz.CasbinEnforcer = StubEnforcer
        sys.modules["handlers.auth"] = auth
        sys.modules["handlers.authz"] = authz
        zd = _load("common.zipDownloads", "common/zipDownloads.py")
        setattr(sys.modules["common"], "zipDownloads", zd)
        # The service also imports the real execution locks module from the package stubbed below:
        # import it first, so a file run on its own (no earlier import) loads too (#1125 D25).
        execution_locks = importlib.import_module("common.workflows.executionLocks")
        workflows_pkg = types.ModuleType("common.workflows")
        workflows_pkg.executionLocks = execution_locks
        sys.modules["common.workflows"] = workflows_pkg
        sp = _load("common.workflows.systemPipelines", "common/workflows/systemPipelines.py")
        workflows_pkg.systemPipelines = sp
        # Imported once and kept: pydantic v1 refuses to register a model's validators twice.
        importlib.import_module("models.assetsV3")
        _register_jobs_modules()
        yield
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m
        if common_saved is not None:
            setattr(sys.modules["common"], "zipDownloads", common_saved)


def load_handlers(enabled=True, env=None):
    """Load a fresh copy of the zip download service (API routes and delayed sweep in one handler)
    wired to new doubles."""
    environ = {"ZIPDOWNLOADS_ENABLED": "true" if enabled else "false",
               "EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME": "executeFn",
               "EXECUTION_SERVICE_FUNCTION_NAME": "executionServiceFn",
               "EXECUTION_DETAILS_FUNCTION_NAME": "executionDetailsFn",
               "PRESIGNED_URL_TIMEOUT_SECONDS": "900",
               "ZIP_DOWNLOAD_MAX_ACTIVE_PER_USER": "5"}
    environ.update(env or {})
    with patch.dict(os.environ, environ), _module_overrides(), \
            patch("boto3.client", return_value=MagicMock()), \
            patch("boto3.resource", return_value=MagicMock()):
        svc = _load("zipDownloadService_under_test", "handlers/assets/zipDownloadService.py")
    env_obj = types.SimpleNamespace(
        svc=svc, s3=FakeS3(), lam=FakeLambda(),
        zip=FakeTable("userId", "requestId", {"UserAssetIndex": "userAssetKey",
                                              "AssetIndex": "assetKey"}),
        assets=FakeTable("databaseId", "assetId"),
        buckets=FakeTable("bucketId", None),
        executions=FakeTable("workflowExecutionId", "workflowDatabaseId:workflowId"),
        jobs=FakeJobsTable(),
        audit=MagicMock())
    env_obj.buckets.query = lambda **kw: {"Items": [{"bucketId": "b1", "bucketName": ASSET_BUCKET}]}
    svc.s3 = env_obj.s3
    svc.zip_table = env_obj.zip
    svc.lambda_client = env_obj.lam
    svc.asset_table = env_obj.assets
    svc.buckets_table = env_obj.buckets
    svc.executions_table = env_obj.executions
    svc.jobs_store = svc.JobStore(env_obj.jobs)
    svc.log_action = env_obj.audit
    svc.validateUnallowedFileExtensionAndContentType = blocklist
    env_obj.zd = svc.zd
    # The abort sweep (abort_until_gone, #1125 D16) waits between repeats while a double keeps an
    # upload listed (a 204 answer); the doubles do not need the wait.
    env_obj.zd._sleep = lambda seconds: None
    return env_obj


MAIN_SORT_KEY = "GLOBAL:utility-zip-archive"


def set_run_status(env, execution_id, status, error=""):
    """The zipArchive run's main execution row, as the workflow core's terminal writers (or the
    status change event) record it. The run sends the job nothing; the job reads this row."""
    env.executions.items[(execution_id, MAIN_SORT_KEY)] = {
        "workflowExecutionId": execution_id, "workflowDatabaseId:workflowId": MAIN_SORT_KEY,
        "executionStatus": status, "executionError": error}


def end_run_and_reconcile(env, user_id, request_id, status, error=""):
    """The job's run ended with ``status``; the next read of the job reconciles it (the service's
    _reconcile on the stored row, as a GET, list or cap check does). Returns the row as the read
    answers it ({} when the job no longer exists)."""
    row = env.zip.items.get((user_id, request_id))
    if not row:
        return {}
    set_run_status(env, row.get("workflowExecutionId") or "exec-1", status, error)
    return env.svc._reconcile(dict(row))


UPLOAD_TOKEN = "tok-this-job"


def record_upload_token(row):
    """What the container's RUNNING write records before it creates the archive upload."""
    row["archiveUploadToken"] = UPLOAD_TOKEN


def land_archive(env, row, size=10, token=UPLOAD_TOKEN, version="v1"):
    """The archive object this job's upload created: it carries the row's upload token."""
    record_upload_token(row)
    env.s3.add(row["archiveKey"], size=size, bucket=AUX, version=version,
               metadata={env.zd.ARCHIVE_UPLOAD_TOKEN_METADATA: token})


def use_clock(env, monkeypatch, page_seconds):
    """The service reads time.monotonic from the fake bucket's clock, which each listing page
    advances by page_seconds (on the calling thread's clock); time.sleep is unchanged."""
    env.s3.page_seconds = page_seconds
    env.s3.page_hold = 0.05
    monkeypatch.setattr(env.svc, "time", types.SimpleNamespace(monotonic=env.s3.monotonic,
                                                               sleep=time.sleep))


def write_resolved_manifest(env, row, members=("/a.glb",)):
    """The resolved manifest the container writes before it starts the archive (one JSON line per
    member). The download URL route rechecks these members before it signs the archive."""
    key = env.zd.resolved_manifest_key(row["databaseId"], row["assetId"], row["userId"],
                                       row["requestId"])
    row["resolvedManifestKey"] = key
    body = "".join(json.dumps({"relativePath": m, "versionId": "va1", "size": 100}) + "\n"
                   for m in members)
    env.s3.put_object(Bucket=AUX, Key=key, Body=body.encode("utf-8"))


def blocklist(key, content_type):
    """Stand-in for common.s3.validateUnallowedFileExtensionAndContentType: blocks .exe."""
    return not key.lower().endswith(".exe") and content_type != "application/x-msdownload"


def put_asset(env, asset_id="asset1", database_id="db1", distributable=True):
    env.assets.items[(database_id, asset_id)] = {
        "databaseId": database_id, "assetId": asset_id, "assetName": "Engine",
        "isDistributable": distributable, "bucketId": "b1",
        "assetLocation": {"Key": f"x{asset_id}/"}}


def api_event(method, path, path_params=None, body=None, query=None):
    return {"requestContext": {"http": {"method": method, "path": path}},
            "pathParameters": path_params or {},
            "queryStringParameters": query,
            "body": json.dumps(body) if body is not None else None}


def asset_path(database_id="db1", asset_id="asset1", suffix=""):
    return f"/database/{database_id}/assets/{asset_id}/download/zip{suffix}"


def body_of(response):
    return json.loads(response["body"])


def encode_token(key):
    return base64.b64encode(json.dumps(key).encode("utf-8")).decode("utf-8")
