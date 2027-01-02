#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Append (step 6): conditional stamped copies, 412 handling by stamp, repeats and staging deletes (an S3 stub that
answers 412 by key)."""

from unittest import mock

import pytest
from botocore.exceptions import ClientError

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

CURRENT = "a1/.vams-catalog/tables/t/aaaaaaaaaaaa/"
STAGING = "a1/.vams-catalog/tables/t/bbbbbbbbbbbb/"


class Stub:
    """Destinations by key: ``objects[key] = execution id of its stamp``. ``refuse`` holds keys whose copy
    answers 412 (as if the object appeared between the HEAD and the copy)."""

    def __init__(self, objects=None, refuse=()):
        self.objects = dict(objects or {})
        self.refuse = set(refuse)
        self.calls = []

    def _missing(self, op):
        return ClientError({"Error": {"Code": "404", "Message": "x"}}, op)

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        if kwargs["Key"] not in self.objects:
            raise self._missing("HeadObject")
        return {"VersionId": "dv-" + kwargs["Key"][-14:], "ContentLength": 10,
                "Metadata": {"vams-changeworkflowexecutionid": self.objects[kwargs["Key"]]}}

    def copy_object(self, **kwargs):
        self.calls.append(("copy_object", kwargs))
        key = kwargs["Key"]
        if key in self.refuse or (kwargs.get("IfNoneMatch") == "*" and key in self.objects):
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "x"}}, "CopyObject")
        self.objects[key] = kwargs["Metadata"]["vams-changeworkflowexecutionid"]
        return {"VersionId": "cv-" + key[-14:]}

    def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        raise AssertionError("a staging object is never read")

    def delete_object(self, **kwargs):
        self.calls.append(("delete_object", kwargs))
        return {}

    def named(self, name):
        return [c for n, c in self.calls if n == name]


def staged(n=2):
    return [{"key": STAGING + f"part-0123456789a{i}-00000.parquet", "versionId": f"sv{i}", "bytes": 5,
             "unchangedCopy": False} for i in range(n)]


def stamp(execution="exec-1"):
    return load_local("catalogWrites").catalog_stamp("db1", "a1", "u", execution)


def append(stub, parts, repeat=False):
    return load_local("appendTables").append_table(stub, "b", parts, CURRENT, stamp(), "exec-1", repeat, True,
                                                   max_workers=1, root="a1/")


def dest(part):
    return CURRENT + part["key"].rsplit("/", 1)[-1]


def test_pending_run_id_precedes_the_first_copy(monkeypatch):
    from sysdata_catalog_aws import aws_environment, create_state_table
    from moto import mock_aws
    aws_environment(monkeypatch)
    with mock_aws():
        states = create_state_table()
        states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})
        module = load_local("appendTables")
        order = []
        real_update = states.update_item
        stub = Stub()
        real_copy = stub.copy_object
        states_spy = mock.MagicMock(wraps=states)
        states_spy.update_item.side_effect = lambda **k: (order.append("pending"), real_update(**k))[1]
        stub.copy_object = lambda **k: (order.append("copy"), real_copy(**k))[1]
        module.add_append_pending(states_spy, "db1", "a1", "run-1")
        module.append_table(stub, "b", staged(), CURRENT, stamp(), "exec-1", False, True, max_workers=1, root="a1/")
        assert order[0] == "pending" and "copy" in order
        item = states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"]
        assert item["appendPendingRunIds"] == {"run-1"}
        module.add_append_pending(states, "db1", "a1", "run-1")
        assert states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"][
            "appendPendingRunIds"] == {"run-1"}


def test_copies_are_conditional_and_stamped():
    stub = Stub()
    result = append(stub, staged())
    for call in stub.named("copy_object"):
        assert call["IfNoneMatch"] == "*" and call["MetadataDirective"] == "REPLACE"
        assert call["ACL"] == "bucket-owner-full-control" and call["Metadata"] == stamp()
        assert call["CopySource"]["VersionId"].startswith("sv")
    assert [r["key"] for r in result.copied] == [dest(p) for p in staged()]
    assert result.switched_to_rebuild is False


def test_412_with_own_stamp_is_a_completed_retry():
    parts = staged()
    stub = Stub(objects={dest(parts[0]): "exec-1"})
    result = append(stub, parts)
    assert dest(parts[0]) in [r["key"] for r in result.copied] and len(result.copied) == 2
    assert [c["Key"] for c in stub.named("copy_object")].count(dest(parts[0])) == 1
    assert result.switched_to_rebuild is False


def test_412_with_a_foreign_stamp_switches_to_rebuild():
    parts = staged()
    stub = Stub(objects={dest(parts[1]): "exec-other"})
    result = append(stub, parts)
    assert result.switched_to_rebuild is True
    assert stub.named("delete_object") == []  # the staging folder becomes the rebuilt Location


def test_staging_deleted_by_version_after_the_table_appends():
    stub = Stub()
    append(stub, staged(3))
    names = [n for n, _ in stub.calls]
    deletes = stub.named("delete_object")
    assert len(deletes) == 3 and all(d["VersionId"].startswith("sv") for d in deletes)
    assert names.index("delete_object") > max(i for i, n in enumerate(names) if n == "copy_object")


def test_repeat_heads_first():
    parts = staged()
    stub = Stub(objects={dest(parts[0]): "exec-1"})
    result = append(stub, parts, repeat=True)
    assert [c["Key"] for c in stub.named("copy_object")] == [dest(parts[1])]
    assert stub.named("get_object") == [] and result.switched_to_rebuild is False
    foreign = Stub(objects={dest(parts[0]): "exec-other"})
    assert append(foreign, parts, repeat=True).switched_to_rebuild is True


def test_append_needs_conditional_copy():
    with pytest.raises(ValueError):
        load_local("appendTables").append_table(Stub(), "b", staged(), CURRENT, stamp(), "exec-1", False, False, root="a1/")


def test_a_copy_error_other_than_412_raises():
    stub = Stub()
    stub.copy_object = mock.MagicMock(side_effect=ClientError({"Error": {"Code": "SlowDown", "Message": "x"}},
                                                              "CopyObject"))
    with pytest.raises(ClientError):
        append(stub, staged())
