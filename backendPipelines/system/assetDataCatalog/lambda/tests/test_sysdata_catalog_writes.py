#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""catalogWrites: every write into an asset is stamped, carries the ACL, and every delete names a version."""

import io
import os
import re

import pytest

from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit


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
    record = module.put_stamped_object(spy, "b", "a1/catalog/schema.json", b"abc", stamp())
    name, call = spy.calls[0]
    assert name == "put_object" and call["ACL"] == "bucket-owner-full-control" and call["Metadata"] == stamp()
    assert record == {"key": "a1/catalog/schema.json", "versionId": "v-put", "bytes": 3, "unchangedCopy": False}


def test_put_of_a_file_body_needs_its_size():
    spy, module = Spy(), writes()
    with pytest.raises(ValueError):
        module.put_stamped_object(spy, "b", "k", io.BytesIO(b"x"), stamp())
    assert spy.calls == []
    record = module.put_stamped_object(spy, "b", "k", io.BytesIO(b"xyz"), stamp(), size=3)
    assert record["bytes"] == 3


def test_copy_replaces_metadata_and_tags_and_pins_the_source_version():
    spy, module = Spy(), writes()
    record = module.copy_stamped_object(spy, "b", "src", "v1", "dst", stamp(), source_size=42, unchanged_copy=True)
    _, call = spy.calls[0]
    assert call["CopySource"] == {"Bucket": "b", "Key": "src", "VersionId": "v1"}
    assert call["MetadataDirective"] == "REPLACE" and call["TaggingDirective"] == "REPLACE"
    assert call["ACL"] == "bucket-owner-full-control" and call["Metadata"] == stamp()
    assert "IfNoneMatch" not in call
    assert record == {"key": "dst", "versionId": "v-copy", "bytes": 42, "unchangedCopy": True}


def test_if_none_match_is_star():
    spy, module = Spy(), writes()
    module.copy_stamped_object(spy, "b", "src", "v1", "dst", stamp(), if_none_match=True)
    assert spy.calls[0][1]["IfNoneMatch"] == "*"


@pytest.mark.parametrize("version", ["", None])
def test_delete_without_a_version_raises_and_calls_nothing(version):
    spy, module = Spy(), writes()
    with pytest.raises(ValueError):
        module.delete_version(spy, "b", "k", version)
    assert spy.calls == []


def test_delete_names_the_version():
    spy, module = Spy(), writes()
    module.delete_version(spy, "b", "k", "v9")
    assert spy.calls == [("delete_object", {"Bucket": "b", "Key": "k", "VersionId": "v9"})]
