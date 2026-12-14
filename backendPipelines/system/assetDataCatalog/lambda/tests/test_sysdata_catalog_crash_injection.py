#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Crash and error injection over CommitTask (the P10b reviewer's harness, made permanent). The handler is killed (a
BaseException no handler catches, the lease left behind) before each mutating call (S3 write, delete or copy, Glue
write, DynamoDB write including batch puts and deletes, SQS send); then what a reader sees is checked, the same
execution is retried (retryCount 1) and checked again. A second pass raises a ClientError at each point instead, so
the handler's own compensation runs.

Reader invariants: I1 every Glue table and the file_index partition points at a Location holding a live part; I2 every
current FILE# row has a part in each table it names; I3 every TABLE# row names a folder that holds parts. After the
retry: the run is committed (or noChange), appendPendingRunIds is empty and no claim is left."""

import json
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import BUCKET, ROOT, IMU, RunWorld
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

S3_MUT = {"put_object", "copy_object", "delete_object", "delete_objects", "upload_file", "put_object_tagging",
          "create_multipart_upload", "upload_part", "upload_part_copy", "complete_multipart_upload"}
GLUE_MUT = {"create_table", "update_table", "delete_table", "batch_create_partition", "batch_update_partition",
            "batch_delete_partition"}
DDB_MUT = {"update_item", "put_item", "delete_item"}
SQS_MUT = {"send_message"}


class Crash(BaseException):
    pass


class Counter:
    def __init__(self, crash_at=None):
        self.n, self.crash_at, self.log = 0, crash_at, []

    def tick(self, label):
        self.n += 1
        self.log.append(label)
        if self.crash_at == self.n:
            raise Crash(label)


class Proxy:
    def __init__(self, target, counter, prefix, mutating):
        self._t, self._c, self._p, self._m = target, counter, prefix, mutating

    def __getattr__(self, name):
        target = getattr(self._t, name)
        if name == "batch_writer":
            def bw(*a, **k):
                return BatchProxy(target(*a, **k), self._c)
            return bw
        if not callable(target) or name not in self._m:
            return target

        def call(*a, **k):
            self._c.tick(f"{self._p}.{name}")
            return target(*a, **k)
        return call


class BatchProxy:
    def __init__(self, cm, counter):
        self._cm, self._c = cm, counter

    def __enter__(self):
        self._b = self._cm.__enter__()
        return self

    def __exit__(self, *a):
        return self._cm.__exit__(*a)

    def put_item(self, **k):
        self._c.tick("ddb.batch.put")
        return self._b.put_item(**k)

    def delete_item(self, **k):
        self._c.tick("ddb.batch.delete")
        return self._b.delete_item(**k)


def instrument(world, counter):
    m = world.module
    m.s3 = Proxy(world.raw, counter, "s3", S3_MUT)
    m.glue = Proxy(world.glue, counter, "glue", GLUE_MUT)
    m.sqs = Proxy(world.sqs_client, counter, "sqs", SQS_MUT)
    m.state_table = Proxy(world.states, counter, "ddb", DDB_MUT)


def live_parts(world, uri):
    assert uri.startswith("s3://" + BUCKET + "/")
    prefix = uri[len("s3://" + BUCKET + "/"):]
    out = []
    for o in world.raw.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents") or []:
        if o["Key"].endswith(".parquet") and "/" not in o["Key"][len(prefix):]:
            out.append(o["Key"])
    return out


def reader_view(world):
    """Violations a reader (Athena over Glue) could observe."""
    bad = []
    keys = load_local("dataCatalogKeys")
    loc = {}
    for name, t in world.glue.tables.items():
        uri = t["StorageDescriptor"]["Location"]
        parts = live_parts(world, uri)
        loc[name] = parts
        if not parts:
            bad.append(f"I1 table {name} points at a location with no live part")
    for vals, p in world.glue.partitions.items():
        if not live_parts(world, p["StorageDescriptor"]["Location"]):
            bad.append("I1 file_index partition points at a location with no live part")
    # I2: a current FILE# row's parts must be visible in each of its tables
    for row in world.rows("FILE#"):
        if row.get("state") != "current":
            continue
        for t in row.get("tableNames") or []:
            gname = f"a_{world.asset_key}_{t}"
            if gname not in loc:
                bad.append(f"I2 row {row['relativeFileKey']} names table {t} but Glue has none")
                continue
            sk = row["sourceKey"] if "sourceKey" in row else keys.source_key(row["relativeFileKey"])
            if not any(f"part-{sk}-" in k for k in loc[gname]):
                bad.append(f"I2 current row {row['relativeFileKey']} but table {t} has no part for it")
    # I3: a TABLE# row's recorded location must still hold its parts
    for row in world.rows("TABLE#"):
        if row["recordKey"] == "TABLE#file_index":
            continue
        if not live_parts(world, f"s3://{BUCKET}/{ROOT}{row['location']}"):
            bad.append(f"I3 TABLE# row {row['recordKey']} names an empty folder")
    return bad


def scenario_first(env=None):
    w = RunWorld(env=env)
    w.item("/imu/a.csv")
    w.item("/imu/b.csv")
    return w


def scenario_update(env=None, tables=(IMU,)):
    w = RunWorld(tables=tables, env=env)
    w.committed_table(keys=("/imu/old.csv", "/imu/keep.csv"))
    w.committed_file_index()
    w.item("/imu/new.csv")
    return w


def scenario_replace(env=None):
    w = RunWorld(env=env)
    w.committed_table(keys=("/imu/old.csv", "/imu/keep.csv"))
    w.committed_file_index()
    # the changed file: a new version of an existing key
    w.current_row("/imu/old.csv", version="v-old")
    w.item("/imu/old.csv")
    return w


def scenario_nochange(env=None):
    w = RunWorld(env=env)
    w.committed_table(keys=("/imu/old.csv",))
    w.committed_file_index()
    from sysdata_catalog_commit_run_world import SH
    w.asset_record(schemaHash=SH, schemaVersionId="sv1")
    return w


SCENARIOS = {"nochange": scenario_nochange, "first": scenario_first, "update-append": scenario_update, "update-rebuild":
             lambda: scenario_update(env={"DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED": "false"}),
             "replace-append": scenario_replace,
             "replace-rebuild": lambda: scenario_replace(env={"DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED": "false"})}


def count_calls(name):
    with mock_aws():
        w = SCENARIOS[name]()
        c = Counter()
        instrument(w, c)
        state = w.state()
        w.commit(state)
        return c.n, c.log


@pytest.fixture(autouse=True)
def env(monkeypatch):
    aws_environment(monkeypatch)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_crash_everywhere(name, monkeypatch):
    n, log = count_calls(name)
    problems = []
    for k in range(1, n + 1):
        with mock_aws():
            w = SCENARIOS[name]()
            c = Counter(crash_at=k)
            instrument(w, c)
            state = w.state()
            # a killed Lambda never runs its finally: leave the lease behind
            monkeypatch.setattr(w.module.commitLease, "release_commit_lease", lambda *a, **kw: None)
            try:
                w.commit(state)
                crashed = False
            except Crash:
                crashed = True
            pre = reader_view(w)
            rec = w.record()
            pre_info = {"gen": rec.get("generation"), "openRuns": [r["executionId"] for r in rec.get("openRuns", [])],
                        "appendPending": sorted(rec.get("appendPendingRunIds") or [])}
            # retry (the machine's retrier): same execution id, retryCount 1
            c2 = Counter()
            instrument(w, c2)
            try:
                result = w.commit(state, retry=1)
                out = (result.get("outcome") or {}).get("error") or result["commit"]["outcome"]
            except BaseException as e:  # noqa
                out = "RAISED " + type(e).__name__ + ":" + str(e)[:80]
            post = reader_view(w)
            rec2 = w.record()
            post_info = {"gen": rec2.get("generation"), "openRuns": [r["executionId"] for r in rec2.get("openRuns", [])],
                         "appendPending": sorted(rec2.get("appendPendingRunIds") or []),
                         "claims": len(w.rows("CLAIM#"))}
            if pre or post or out not in ("committed", "noChange") or post_info["appendPending"] \
                    or post_info["claims"]:
                problems.append((k, log[k - 1], pre, pre_info, out, post, post_info))
    assert n >= 7
    assert problems == [], json.dumps(problems, default=str)[:4000]


from botocore.exceptions import ClientError as _CE


class Counter2(Counter):
    """Raises a ClientError (the handler's own error handling runs) at the crash_at-th mutating call."""
    def tick(self, label):
        self.n += 1
        self.log.append(label)
        if self.crash_at == self.n:
            code = "ConcurrentModificationException" if label.startswith("glue.update") else "InternalServiceException"
            raise _CE({"Error": {"Code": code, "Message": "x"}}, label)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_error_everywhere(name):
    n, log = count_calls(name)
    problems = []
    for k in range(1, n + 1):
        with mock_aws():
            w = SCENARIOS[name]()
            c = Counter2(crash_at=k)
            instrument(w, c)
            state = w.state()
            try:
                result = w.commit(state)
                first = (result.get("outcome") or {}).get("error") or result["commit"]["outcome"]
            except BaseException as e:  # noqa
                first = "RAISED " + type(e).__name__
            pre = reader_view(w)
            rec = w.record()
            info = {"gen": int(rec.get("generation", -1)), "openRuns": [r["executionId"] for r in rec.get("openRuns", [])],
                    "appendPending": sorted(rec.get("appendPendingRunIds") or []), "claims": len(w.rows("CLAIM#")),
                    "lease": rec.get("commitLeaseOwner"), "cov": rec.get("coverageCheckDue")}
            c2 = Counter2()
            instrument(w, c2)
            try:
                result = w.commit(state, retry=1)
                second = (result.get("outcome") or {}).get("error") or result["commit"]["outcome"]
            except BaseException as e:  # noqa
                second = "RAISED " + type(e).__name__ + str(e)[:60]
            post = reader_view(w)
            # A recorded failure ends the run (the machine does not retry it), so only what a reader sees is
            # asserted after it.
            codes = load_local("catalogConstants").CATALOG_ERROR_CODES
            # A raised error goes to the machine's retrier or error handler; a retry of the same execution must
            # then finish the commit.
            recorded = first in ("committed", "noChange", "superseded") + tuple(codes)
            retried = first.startswith("RAISED") and second in ("committed", "noChange")
            if pre or post or not (recorded or retried):
                problems.append((k, log[k - 1], first, pre, second, post))
    assert problems == [], json.dumps(problems, default=str)[:4000]
