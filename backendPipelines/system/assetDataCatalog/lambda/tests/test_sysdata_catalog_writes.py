#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""catalogWrites: every write into an asset is stamped, carries the ACL, and every delete names a version."""

import io
import os
import re

import pytest

from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit

K = "a1/.vams-catalog/tables/t/kkkkkkkkkkkk/part-0123456789ab-00000.parquet"
DST = "a1/.vams-catalog/tables/t/kkkkkkkkkkkk/part-0123456789ab-00001.parquet"


class Spy:
    def __init__(self):
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs))
        return {"VersionId": "v-put"}

    def copy_object(self, **kwargs):
        self.calls.append(("copy_object", kwargs))
        return {"VersionId": "v-copy", "CopyObjectResult": {}}

    def delete_object(self, **kwargs):
        self.calls.append(("delete_object", kwargs))
        return {}


def writes():
    return load_local("catalogWrites")


def stamp():
    return writes().catalog_stamp("db1", "a1", "user-1", "exec-1")


def _backend_key(name):
    text = open(os.path.join(REPO_ROOT, "backend", "backend", "common", "s3MetadataKeys.py"), encoding="utf-8").read()
    match = re.search(rf'^{name}\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, name
    return match.group(1)


def test_the_stamp_is_exactly_the_six_keys():
    value = stamp()
    assert value == {
        "databaseid": "db1", "assetid": "a1", "vams-changesource": "workflowExecution",
        "vams-changeuserid": "user-1", "vams-changeworkflowid": "system-asset-data-catalog",
        "vams-changeworkflowexecutionid": "exec-1"}


def test_the_stamp_names_equal_the_backend_constants():
    names = set(stamp())
    expected = {_backend_key(n) for n in ("DATABASE_ID_METADATA_KEY", "ASSET_ID_METADATA_KEY",
                                          "VAMS_CHANGE_SOURCE_METADATA_KEY", "VAMS_CHANGE_USER_ID_METADATA_KEY",
                                          "VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY",
                                          "VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY")}
    assert names == expected


def test_a_system_run_is_stamped_with_the_system_user():
    assert writes().catalog_stamp("db1", "a1", None, "exec-1")["vams-changeuserid"] == "SYSTEM_USER"


def test_put_carries_the_acl_and_the_stamp_and_reports_the_response_version():
    spy, module = Spy(), writes()
    record = module.put_stamped_object(spy, "b", "a1/.vams-catalog/schema.json", b"abc", stamp(), root="a1/")
    name, call = spy.calls[0]
    assert name == "put_object" and call["ACL"] == "bucket-owner-full-control" and call["Metadata"] == stamp()
    assert record == {"key": "a1/.vams-catalog/schema.json", "versionId": "v-put", "bytes": 3, "unchangedCopy": False}


def test_put_of_a_file_body_needs_its_size():
    spy, module = Spy(), writes()
    with pytest.raises(ValueError):
        module.put_stamped_object(spy, "b", K, io.BytesIO(b"x"), stamp(), root="a1/")
    assert spy.calls == []
    record = module.put_stamped_object(spy, "b", K, io.BytesIO(b"xyz"), stamp(), size=3, root="a1/")
    assert record["bytes"] == 3


def test_copy_replaces_metadata_and_tags_and_pins_the_source_version():
    spy, module = Spy(), writes()
    record = module.copy_stamped_object(spy, "b", "src", "v1", DST, stamp(), source_size=42, unchanged_copy=True, root="a1/")
    _, call = spy.calls[0]
    assert call["CopySource"] == {"Bucket": "b", "Key": "src", "VersionId": "v1"}
    assert call["MetadataDirective"] == "REPLACE" and call["TaggingDirective"] == "REPLACE"
    assert call["ACL"] == "bucket-owner-full-control" and call["Metadata"] == stamp()
    assert "IfNoneMatch" not in call
    assert record == {"key": DST, "versionId": "v-copy", "bytes": 42, "unchangedCopy": True}


def test_if_none_match_is_star():
    spy, module = Spy(), writes()
    module.copy_stamped_object(spy, "b", "src", "v1", DST, stamp(), if_none_match=True, root="a1/")
    assert spy.calls[0][1]["IfNoneMatch"] == "*"


@pytest.mark.parametrize("version", ["", None])
def test_delete_without_a_version_raises_and_calls_nothing(version):
    spy, module = Spy(), writes()
    with pytest.raises(ValueError):
        module.delete_version(spy, "b", "k", version, root="a1/")
    assert spy.calls == []


def test_delete_names_the_version():
    spy, module = Spy(), writes()
    module.delete_version(spy, "b", K, "v9", root="a1/")
    assert spy.calls == [("delete_object", {"Bucket": "b", "Key": K, "VersionId": "v9"})]


@pytest.mark.parametrize("key", ["a1/data/x.csv", "a1/catalog", "a1/.vams-catalog/../x", "a1//catalog/x", ".vams-catalog/",
                                 "a1/.vams-catalog/./x", "a1/Catalog/x", "a1/sub/catalog/x.parquet", "a2/catalog/x.parquet",
                                 "a1/.vams-catalog/"])
def test_writes_and_deletes_outside_catalog_are_refused(key):
    spy, module = Spy(), writes()
    for call in (lambda: module.put_stamped_object(spy, "b", key, b"x", stamp(), root="a1/"),
                 lambda: module.copy_stamped_object(spy, "b", "src", "v", key, stamp(), root="a1/"),
                 lambda: module.delete_version(spy, "b", key, "v1", root="a1/")):
        with pytest.raises(module.NotACatalogKey):
            call()
    assert spy.calls == []


@pytest.mark.parametrize("root", ["", "a1", "a1/../", "a1//", "./", "a1/./"])
def test_a_root_that_is_not_a_clean_folder_refuses_every_write_and_delete(root):
    spy, module = Spy(), writes()
    for call in (lambda: module.put_stamped_object(spy, "b", K, b"x", stamp(), root=root),
                 lambda: module.copy_stamped_object(spy, "b", "src", "v", K, stamp(), root=root),
                 lambda: module.delete_version(spy, "b", K, "v1", root=root)):
        with pytest.raises(module.NotACatalogKey):
            call()
    assert spy.calls == []


def test_a_key_under_the_nested_asset_catalog_is_refused_and_one_under_the_run_root_is_allowed():
    spy, module = Spy(), writes()
    nested = "a1/sub/.vams-catalog/tables/t/kkkkkkkkkkkk/part-0123456789ab-00000.parquet"
    with pytest.raises(module.NotACatalogKey):
        module.put_stamped_object(spy, "b", nested, b"x", stamp(), root="a1/")
    module.put_stamped_object(spy, "b", nested, b"x", stamp(), root="a1/sub/")
    module.put_stamped_object(spy, "b", K, b"x", stamp(), root="a1/")
    assert [call[1]["Key"] for call in spy.calls] == [nested, K]


def test_conditional_puts_and_their_412():
    from botocore.exceptions import ClientError
    module = writes()

    class Refusing(Spy):
        def put_object(self, **kwargs):
            self.calls.append(("put_object", kwargs))
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "x"}}, "PutObject")

    spy = Spy()
    module.put_stamped_object(spy, "b", K, b"x", stamp(), if_none_match=True, root="a1/")
    module.put_stamped_object(spy, "b", K, b"x", stamp(), if_match='"etag"', root="a1/")
    assert spy.calls[0][1]["IfNoneMatch"] == "*" and "IfMatch" not in spy.calls[0][1]
    assert spy.calls[1][1]["IfMatch"] == '"etag"' and "IfNoneMatch" not in spy.calls[1][1]
    with pytest.raises(module.ObjectExists):
        module.put_stamped_object(Refusing(), "b", K, b"x", stamp(), if_none_match=True, root="a1/")
