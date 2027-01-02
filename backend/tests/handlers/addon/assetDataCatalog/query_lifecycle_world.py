# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The world the query lifecycle tests share: moto tables, a fake Athena, Glue and S3, a patched clock, and a
patched enforcer (the real one is used by ``test_dataCatalogQueryService_real_casbin.py``).

A query starts, is read and is cancelled as a core job (kind ``addon.assetDataCatalog.query``): ``a4``, ``a6``,
``a7_get`` and ``a7_delete`` build the call the core jobs service sends (``{"jobKindCall": ...}``, the job's scope
and the caller's claims), and ``World.run`` answers it in the shape of the start, status and cancel routes those
calls replaced (``{"ok": body}`` is a 200 with that body; a refusal keeps its status, message, code and retry hint),
so the lifecycle assertions read as before. The framework's own checks (Tier 1 on ``POST /jobs``, the owner binding,
asset or database GET) are not run here; ``tests/common/jobs`` and ``test_dataCatalogQueryJobKind.py`` cover them.

This is not a test module."""

import json
import os
from contextlib import contextmanager
from unittest.mock import MagicMock

import boto3
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.common.jobs.store import new_job_id
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as compiler
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as st

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
D, A, BUCKET = "db1", "a1", "vams-assets"
CAP = "dataCatalogued"
USER, OTHER = "u1", "u2"
CLAIMS = {"tokens": [USER], "roles": ["r"], "username": USER}
OTHER_CLAIMS = {"tokens": [OTHER], "roles": ["r"], "username": OTHER}
NOW = 1_800_000_000
GLUE_DB = os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]
WORKGROUP = os.environ["ASSET_DATA_CATALOG_WORKGROUP"]
# A job id (26 Crockford base32 characters): a query id is its job id.
Q1 = "1" * 26

FILE_INDEX_COLUMNS = [("database_id", "string"), ("asset_id", "string"), ("relative_key", "string"),
                      ("version_id", "string"), ("file_name", "string"), ("extension", "string"),
                      ("size_bytes", "bigint"), ("last_modified", "timestamp"), ("table_names", "array<string>"),
                      ("record_count", "bigint")]
SENSOR_COLUMNS = [("i", "bigint"), ("s", "string"), ("m", "map<string,string>")]

ROWS_BODY = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}], "limit": 10}
AGG_BODY = {"table": "file_index", "mode": "aggregate",
            "select": [{"kind": "aggregate", "fn": "count", "as": "n"}]}


def client_error(code, operation="Op", message="raw text naming vams-assets and s3://secret-bucket-7/x"):
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


def glue_table(name, columns):
    return {"Name": name, "VersionId": "1",
            "StorageDescriptor": {"Columns": [{"Name": n, "Type": t} for n, t in columns]},
            "PartitionKeys": [{"Name": "db_key", "Type": "string"}, {"Name": "asset_key", "Type": "string"}]}


class FakeEnforcer:
    def __init__(self, tier1=True, tier2=True, classes=None, denied=()):
        self.tier1, self.tier2, self.classes = tier1, tier2, classes or {}
        self.denied = set(denied)
        self.enforce_calls = []

    def enforceAPI(self, event):
        return self.tier1

    def enforce(self, obj, act):
        self.enforce_calls.append((obj, act))
        return self.tier2 and obj.get("assetId") not in self.denied

    def classify(self, object_type, act, database_ids):
        return {d: self.classes.get(d, "FULL") for d in database_ids}

    def policy_unavailable(self):
        return False

    def effective_object_policies(self, object_type, action):
        return None


class FakeBody:
    def __init__(self, data):
        self._data = data

    def read(self, amount=None):
        return self._data if amount is None else self._data[:amount]


class FakeS3:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.calls = []

    def get_object(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["Key"] not in self.objects:
            raise client_error("NoSuchKey", "GetObject")
        data = self.objects[kwargs["Key"]]
        if isinstance(data, str):
            raise client_error(data, "GetObject")
        return {"Body": FakeBody(data[: int(kwargs["Range"].rsplit("-", 1)[1]) + 1])}


class FakeGlue:
    def __init__(self):
        self.tables = {}
        self.calls = []
        self.error = None

    def get_table(self, DatabaseName, Name):
        self.calls.append((DatabaseName, Name))
        if self.error:
            raise client_error(self.error, "GetTable")
        if Name not in self.tables:
            raise client_error("EntityNotFoundException", "GetTable")
        return {"Table": self.tables[Name]}


class FakeAthena:
    """Athena for both clients, behaving as the real service does where it matters here: ``DataScannedInBytes`` is
    reported only once a query is terminal (a running query reports none), a stopped query reports what it scanned
    (``will_scan``) only after ``stop_lag`` further reads, and runtime statistics can lag (``stats_missing``).
    ``inject`` maps a method name to a list of exceptions raised by the next calls (``None`` lets a call through);
    ``start_errors`` maps a start index to an error code; every call is recorded."""

    TERMINAL = ("SUCCEEDED", "FAILED", "CANCELLED")

    def __init__(self):
        self.executions = {}
        self.started, self.stopped, self.reads, self.stats_reads = [], [], 0, 0
        self.start_calls = 0
        self.start_errors = {}
        self.inject = {}
        self.fail_reads = None
        self.fail_stop = None
        self.fail_stats = False
        self.stats_missing = 0
        self.stop_lag = 0
        self.output_rows = 7
        self.results = {}
        self.results_calls = []

    def _maybe_raise(self, name):
        pending = self.inject.get(name)
        if pending:
            error = pending.pop(0)
            if error is not None:
                raise error

    def start_query_execution(self, **kwargs):
        self.start_calls += 1
        self._maybe_raise("start")
        index = len(self.started)
        if index in self.start_errors:
            raise client_error(self.start_errors[index], "StartQueryExecution")
        token = kwargs["ClientRequestToken"]
        for execution_id, item in self.executions.items():  # the same token answers the same execution
            if item.get("token") == token:
                return {"QueryExecutionId": execution_id}
        self.started.append(kwargs)
        execution_id = f"ex-{index}-{token[len('vams-dc-'):][:8]}"  # the job id part of the token
        self.executions[execution_id] = {"state": "RUNNING", "reason": "", "scanned": 0, "will_scan": 0, "token": token}
        return {"QueryExecutionId": execution_id}

    def accept_without_answering(self, error):
        """The next start is accepted by Athena but its answer is lost: ``error`` is raised to the caller."""
        real = self.start_query_execution

        def lost(**kwargs):
            self.start_query_execution = real
            real(**kwargs)
            raise error

        self.start_query_execution = lost

    def set_state(self, execution_id, state, reason="", scanned=0):
        self.executions[execution_id].update(state=state, reason=reason, scanned=scanned)

    def set_all(self, state, reason="", scanned=0):
        for execution_id in self.executions:
            self.set_state(execution_id, state, reason, scanned)

    def will_scan(self, execution_id, scanned):
        """What a still running chunk has scanned so far: it is not reported until the query ends."""
        self.executions[execution_id]["will_scan"] = scanned

    def get_query_execution(self, QueryExecutionId):
        self.reads += 1
        self._maybe_raise("get")
        if self.fail_reads:
            raise client_error(self.fail_reads, "GetQueryExecution")
        if QueryExecutionId not in self.executions:
            raise client_error("InvalidRequestException", "GetQueryExecution")
        item = self.executions[QueryExecutionId]
        if item.get("lag"):
            item["lag"] -= 1
            if not item["lag"]:
                item.update(state="CANCELLED", scanned=item["will_scan"])
        state = item["state"]
        statistics = {"DataScannedInBytes": item["scanned"]} if state in self.TERMINAL else {}
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": item["reason"]},
                                   "Statistics": statistics}}

    def stop_query_execution(self, QueryExecutionId):
        self._maybe_raise("stop")
        if self.fail_stop:
            raise client_error(self.fail_stop, "StopQueryExecution")
        item = self.executions.get(QueryExecutionId)
        if item is None or item["state"] in self.TERMINAL:
            raise client_error("InvalidRequestException", "StopQueryExecution")
        self.stopped.append(QueryExecutionId)
        item["reason"] = "Query was cancelled by the user"
        if self.stop_lag:
            item["lag"] = self.stop_lag  # still reported RUNNING for this many reads
        else:
            item.update(state="CANCELLED", scanned=item["will_scan"])

    def set_results(self, execution_id, aliases, rows, types, page_cap=1000):
        """The result set of one finished execution: ``rows`` are lists of cell texts (``None`` is a NULL cell,
        returned as ``{}`` as Athena does), ``types`` the Athena column types, ``page_cap`` the most rows one
        response holds."""
        self.results[execution_id] = {"aliases": list(aliases), "rows": [list(row) for row in rows],
                                      "types": list(types), "cap": page_cap}

    def get_query_results(self, QueryExecutionId, NextToken=None, MaxResults=1000):
        self.results_calls.append({"QueryExecutionId": QueryExecutionId, "NextToken": NextToken,
                                   "MaxResults": MaxResults})
        self._maybe_raise("results")
        if not 1 <= MaxResults <= 1000:
            raise client_error("InvalidRequestException", "GetQueryResults", "MaxResults out of range")
        item = self.results.get(QueryExecutionId)
        if item is None:
            raise client_error("InvalidRequestException", "GetQueryResults", "Query has expired")
        offset = 0
        if NextToken is not None:
            execution, _, position = NextToken.partition(":")
            if execution != QueryExecutionId or not position.isdigit():
                raise client_error("InvalidRequestException", "GetQueryResults", "Invalid NextToken")
            offset = int(position)
        header = [item["aliases"]] if NextToken is None else []
        room = min(MaxResults, item["cap"]) - len(header)
        data = item["rows"][offset:offset + max(room, 0)]
        rows = [{"Data": [{} if text is None else {"VarCharValue": text} for text in cells]}
                for cells in header + data]
        response = {"UpdateCount": 0, "ResultSet": {"Rows": rows, "ResultSetMetadata": {"ColumnInfo": [
            {"Name": alias, "Label": alias, "Type": kind} for alias, kind in zip(item["aliases"], item["types"])]}}}
        if offset + len(data) < len(item["rows"]):
            response["NextToken"] = f"{QueryExecutionId}:{offset + len(data)}"
        return response

    def get_query_runtime_statistics(self, QueryExecutionId):
        self.stats_reads += 1
        self._maybe_raise("stats")
        if self.fail_stats:
            raise client_error("InvalidRequestException", "GetQueryRuntimeStatistics")
        if self.stats_missing > 0:
            self.stats_missing -= 1
            return {"QueryRuntimeStatistics": {}}
        return {"QueryRuntimeStatistics": {"Rows": {"OutputRows": self.output_rows}}}


def event(method, path, path_parameters, body=None, query=None):
    return {"version": "2.0", "rawPath": path, "pathParameters": path_parameters, "queryStringParameters": query,
            "body": None if body is None else json.dumps(body),
            "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}


def rest_event(method, path, path_parameters, body=None):
    return {"httpMethod": method, "path": path, "pathParameters": path_parameters, "queryStringParameters": None,
            "body": None if body is None else json.dumps(body),
            "requestContext": {"requestId": "r1", "identity": {"sourceIp": "1.2.3.4"}}}


def job_call(op, *, job_id=None, database=D, asset=None, body=None):
    """A call of the core jobs service (``dataCatalogQueryJobKind.py``); ``World.run`` fills the owner and claims."""
    return {"_jobCall": {"op": op, "jobId": job_id, "databaseId": database, "assetId": asset, "query": body}}


def a4(body=ROWS_BODY, database=D, asset=A, job_id=None):
    """The asset query start (the job's launch, asset scope)."""
    return job_call("launch", job_id=job_id, database=database, asset=asset, body=body)


def a6(body=ROWS_BODY, database=D, job_id=None):
    """The database query start (the job's launch, database scope)."""
    return job_call("launch", job_id=job_id, database=database, body=body)


def a7_get(query_id):
    """The query status (the job's reconcile)."""
    return job_call("status", job_id=query_id)


def a7_delete(query_id):
    """The query cancel (the job's cancel)."""
    return job_call("cancel", job_id=query_id)


def a8(query_id, token=None, page_size=None):
    query = {key: str(value) for key, value in (("startingToken", token), ("pageSize", page_size))
             if value is not None}
    return event("GET", f"/addon/data-catalog/queries/{query_id}/results", {"queryId": query_id},
                 query=query or None)


def a9(query_id, token=None, page_size=None):
    body = {key: value for key, value in (("startingToken", token), ("pageSize", page_size)) if value is not None}
    return event("POST", f"/addon/data-catalog/queries/{query_id}/resolve", {"queryId": query_id}, body or None)


def body_of(response):
    return json.loads(response["body"])


class World:
    def __init__(self):
        ddb = boto3.resource("dynamodb", region_name=REGION)
        self.ddb = ddb
        self.now = NOW
        self.assets = ddb.create_table(
            TableName="t-assets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}])
        self.buckets = ddb.create_table(
            TableName="t-buckets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                       {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "bucketId", "AttributeType": "S"},
                                  {"AttributeName": "bucketName:baseAssetsPrefix", "AttributeType": "S"}])
        self.catalog = ddb.create_table(
            TableName="t-catalog", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                       {"AttributeName": "recordKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId:assetId", "AttributeType": "S"},
                                  {"AttributeName": "recordKey", "AttributeType": "S"},
                                  {"AttributeName": "catalogedDatabaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}],
            GlobalSecondaryIndexes=[{"IndexName": "CatalogedAssetsByDatabaseGSI",
                                     "KeySchema": [{"AttributeName": "catalogedDatabaseId", "KeyType": "HASH"},
                                                   {"AttributeName": "assetId", "KeyType": "RANGE"}],
                                     "Projection": {"ProjectionType": "ALL"}}])
        self.queries = ddb.create_table(
            TableName="t-query", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "queryKey", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "queryKey", "AttributeType": "S"}])
        self.compliance = ddb.create_table(
            TableName="t-compliance", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}])
        self.jobs = ddb.create_table(
            TableName="t-jobs", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}])
        self.user_roles = ddb.create_table(
            TableName="t-userroles", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"},
                       {"AttributeName": "roleName", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"},
                                  {"AttributeName": "roleName", "AttributeType": "S"}])
        self.enforcer = FakeEnforcer()
        self.s3 = FakeS3()
        self.glue = FakeGlue()
        self.glue.tables["file_index"] = glue_table("file_index", FILE_INDEX_COLUMNS)
        self.athena = FakeAthena()
        self.claims = CLAIMS
        self.register()

    def gate(self, target):
        """What the handler holds in production: every call checks the request's deadline first."""
        return svc.gated(target)

    def register(self, bucket_id="b1", **extra):
        self.buckets.put_item(Item={"bucketId": bucket_id, "bucketName:baseAssetsPrefix": f"{BUCKET}:/",
                                    "bucketName": BUCKET, "baseAssetsPrefix": "/", **extra})

    def asset(self, asset_id=A, database_id=D, caps=(CAP,), status=None, catalogued=True, table_row=True, **fields):
        row = {"databaseId": database_id, "assetId": asset_id, "assetCapabilities": list(caps), "isDistributable": True, "bucketId": "b1",
               "assetLocation": {"Key": f"{asset_id}/"}, **fields}
        if status:
            row["status"] = status
        self.assets.put_item(Item=row)
        if catalogued:
            self.catalog.put_item(Item={**st.catalog_state_key(database_id, asset_id, "ASSET"),
                                        "databaseId": database_id, "assetId": asset_id, "state": "enabled",
                                        "generation": 3, "catalogedDatabaseId": database_id})
        if table_row:
            self.table(asset_id, "file_index", database_id=database_id)
        return row

    def record(self, asset_id=A, database_id=D, **fields):
        self.catalog.put_item(Item={**st.catalog_state_key(database_id, asset_id, "ASSET"), "databaseId": database_id,
                                    "assetId": asset_id, "state": "enabled", "generation": 3,
                                    "catalogedDatabaseId": database_id, **fields})

    def table(self, asset_id, name, source="extract", database_id=D, columns=None):
        glue_name = name if name == "file_index" else f"a_{dataCatalogKeys.asset_key(database_id, asset_id)}_{name}"
        self.catalog.put_item(Item={**st.catalog_state_key(database_id, asset_id, f"TABLE#{name}"),
                                    "glueTableName": glue_name, "source": source})
        if name != "file_index":
            self.glue.tables[glue_name] = glue_table(glue_name, columns or SENSOR_COLUMNS)

    def quarantine(self, asset_id=A, database_id=D, state="quarantined", exception=False):
        item = {"databaseId": database_id, "assetId": asset_id, "complianceState": state}
        if exception:
            item["exceptionGranted"] = True
        self.compliance.put_item(Item=item)

    def finished_query(self, query_id=Q1, *, rows=None, aliases=("c0",), types=("varchar",), columns=None,
                       chunks=1, mode="rows", asset_id=A, user=USER, hidden=None, limit=1000, page_cap=1000,
                       output_rows="auto", extra=None):
        """A SUCCEEDED query record with its result set(s) in the fake Athena. ``rows`` is a list of rows of cell
        texts, or a list per chunk when ``chunks`` > 1 (a list of lists of rows)."""
        ids = [f"ex-{query_id[:6]}-{index}" for index in range(chunks)]
        per_chunk = rows if chunks > 1 else [rows or []]
        for execution_id, chunk_rows in zip(ids, per_chunk):
            self.athena.set_results(execution_id, aliases, chunk_rows, types, page_cap)
        names = columns if columns is not None else [{"name": f"col{i}", "type": t} for i, t in enumerate(types)]
        record = {"queryKey": f"QUERY#{query_id}", "queryId": query_id, "createdBy": user, "databaseId": D,
                  "mode": mode, "status": "SUCCEEDED", "scopeClass": "asset" if asset_id else "FULL",
                  "chunkCount": chunks, "athenaQueryExecutionIds": ids, "columns": names,
                  "hidden": hidden or {}, "aliases": list(aliases), "limit": limit, "warnings": [],
                  "assetCount": 1, "createdAt": "2026-01-01T00:00:00Z", "createdAtEpoch": NOW,
                  "completedAt": "2026-01-01T00:00:01Z", "completedAtEpoch": NOW, "dataScannedInBytes": 0,
                  "expiresAt": NOW + 7 * 86400, "sqlSha256": "0" * 64, "scopeDigest": "0" * 64}
        if asset_id:
            record["assetId"] = asset_id
        if output_rows == "auto":
            record["chunkOutputRows"] = [len(chunk) for chunk in per_chunk]
        elif output_rows is not None:
            record["chunkOutputRows"] = output_rows
        record.update(extra or {})
        self.queries.put_item(Item=record)
        return query_id

    def query_row(self, query_id=Q1):
        return self.queries.get_item(Key={"queryKey": f"QUERY#{query_id}"}).get("Item")

    def rows(self, prefix):
        return [item for item in self.queries.scan()["Items"] if item["queryKey"].startswith(prefix)]

    def query_ids(self):
        return [item["queryId"] for item in self.rows("QUERY#")]

    def job_row(self, job_id, owner, database=D, asset=None, kind=None, **extra):
        """The jobs table row the core jobs service wrote before it invoked the function (the function reads the
        owner and the scope from it). Not written again when a test already wrote one."""
        if self.jobs.get_item(Key={"jobId": job_id}).get("Item"):
            return
        item = {"jobId": job_id, "kind": kind or svc.QUERY_JOB_KIND, "ownerUserId": owner, "databaseId": database,
                "state": "QUEUED", "expiresAt": 4_000_000_000, **extra}
        if asset:
            item["assetId"] = asset
        self.jobs.put_item(Item=item)

    def assign_roles(self, user, *names):
        for name in names:
            self.user_roles.put_item(Item={"userId": user, "roleName": name})

    def run(self, request):
        if "_jobCall" not in request:
            return svc.lambda_handler(request, None)
        call = dict(request["_jobCall"])
        call["ownerUserId"] = self.claims["tokens"][0] if self.claims.get("tokens") else None
        if call["op"] == "launch":
            call["jobId"] = call["jobId"] or new_job_id()
            call["claims"] = self.claims
            if call["query"] is None:
                call.pop("query")
            if call["ownerUserId"]:
                self.job_row(call["jobId"], call["ownerUserId"], call["databaseId"], call["assetId"])
                self.assign_roles(call["ownerUserId"], *self.claims.get("roles", []))
        else:
            # The framework sends the job's own scope; a test names only the id, so the scope comes from the record.
            # A fresh table handle: a test may have patched the world's own handle to fail the function's reads.
            record = (self.ddb.Table(self.queries.name).get_item(Key={"queryKey": f"QUERY#{call['jobId']}"})
                      .get("Item") if isinstance(call["jobId"], str) else None)
            call["databaseId"] = (record or {}).get("databaseId", D)
            call["assetId"] = (record or {}).get("assetId")
            call.pop("query", None)
            if call["ownerUserId"] and isinstance(call["jobId"], str):
                self.job_row(call["jobId"], call["ownerUserId"], call["databaseId"], call["assetId"])
            call.pop("query", None)
        return self.answer_as_route(svc.lambda_handler({"jobKindCall": call}, None))

    @staticmethod
    def answer_as_route(answer):
        """A job kind call's answer in the shape of the route it replaced."""
        if "ok" in answer:
            return {"statusCode": 200, "headers": {}, "body": json.dumps(answer["ok"])}
        refusal = answer["refusal"]
        body = {key: refusal[key] for key in ("message", "code", "retryAfterSeconds", "reason", "maxAssetsPerSummary",
                                              "assetsInScope") if key in refusal}
        headers = {"Retry-After": str(refusal["retryAfterSeconds"])} if "retryAfterSeconds" in refusal else {}
        return {"statusCode": refusal["statusCode"], "headers": headers, "body": json.dumps(body)}

    def start(self, request=None):
        """Start a query and return ``(response, queryId)``."""
        response = self.run(request or a4())
        assert response["statusCode"] == 200, response["body"]
        return response, body_of(response)["queryId"]


@contextmanager
def make_world(monkeypatch):
    with mock_aws():
        w = World()
        compiler._TABLE_CACHE.clear()
        monkeypatch.setattr(scope.DatabaseAccessManager, "get_accessible_database",
                            staticmethod(lambda database_id, claims: database_id))
        monkeypatch.setattr(scope, "classify_database_asset_access",
                            lambda enforcer, ids, act="GET": {i: w.enforcer.classes.get(i, "FULL") for i in ids})
        monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "false")
        monkeypatch.setattr(scope.quarantineGuard, "compliance_asset_state_table_name", "t-compliance")
        monkeypatch.setattr(scope.quarantineGuard, "dynamodb", w.ddb)
        monkeypatch.setattr(scope, "asset_authorization_object", _real_authorization_object())
        # Every patch goes through monkeypatch, which undoes them in reverse order at teardown. With patch.object
        # here, a test or fixture that monkeypatched the same attribute on top (the timing harness, the connect-phase
        # blackhole tests) was undone AFTER this context exited and put the world's fakes back into the module for
        # every later test in the process.
        audit = MagicMock()
        for target, name, value in (
                (svc, "asset_table", w.gate(w.assets)), (svc, "buckets_table", w.gate(w.buckets)),
                (svc, "catalog_state_table", w.gate(w.catalog)), (svc, "query_table", w.gate(w.queries)),
                (svc, "jobs_table", w.gate(w.jobs)), (svc, "user_roles_table", w.gate(w.user_roles)),
                (svc, "dynamodb", w.gate(w.ddb)), (svc, "_ASSET_TABLE_NAME", w.assets.name),
                (svc, "glue_client", w.gate(w.glue)), (svc, "athena", w.gate(w.athena)),
                (svc, "athena_start", w.gate(w.athena)), (svc, "s3_client_for_bucket", lambda details: w.s3),
                (svc, "request_to_claims", MagicMock(side_effect=lambda event: w.claims)),
                (svc, "CasbinEnforcer", MagicMock(side_effect=lambda claims: w.enforcer)),
                (scope, "CasbinEnforcer", MagicMock(side_effect=lambda claims: w.enforcer)),
                (svc, "_now_epoch", MagicMock(side_effect=lambda: w.now)), (svc, "log_action", audit)):
            monkeypatch.setattr(target, name, value)
        w.audit = audit
        yield w


def _real_authorization_object():
    import importlib.util

    path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend", "common", "dynamodb.py")
    spec = importlib.util.spec_from_file_location("p7c_real_common_dynamodb", os.path.abspath(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.asset_authorization_object


__all__ = [name for name in dir() if not name.startswith("_")] + ["_real_authorization_object", "MagicMock"]
