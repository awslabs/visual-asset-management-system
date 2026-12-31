#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Non-ASCII asset ids, file paths and user ids in S3 user metadata (the #2578 scheme).

Amazon S3 user metadata is US-ASCII only: botocore refuses the request before it is sent. The catalog writes the
asset id into every object it stamps, so every write encodes the stamp and every stamp read decodes it. Each test
below that touches a write fails on the code before the fix with ``ParamValidationError``.
"""

import ast
import base64
import os

import pytest
from botocore.exceptions import ParamValidationError
from botocore.handlers import validate_ascii_metadata

from sysdata_catalog_harness import REPO_ROOT, load_handler, load_local

pytestmark = pytest.mark.unit

IDS = ["st280-p4b-\u8d44\u4ea7-1", "caf\u00e9-\u00fc", "\U0001F600-asset", "mix-\u30e6\u30fc\u30b6\u30fc_ASCII-7"]
BACKEND_KEYS = os.path.join(REPO_ROOT, "backend", "backend", "common", "s3MetadataKeys.py")
FUNCTIONS = ("decode_metadata_value", "encode_metadata_value", "encode_metadata", "decode_metadata")


def b_word(text):
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def q_word(text):
    """What Amazon S3 returns for a short value: one Q word."""
    out = "".join(chr(b) if (33 <= b <= 126 and chr(b) not in "=?_") else f"={b:02X}" for b in text.encode("utf-8"))
    return "=?UTF-8?Q?" + out + "?="


class ValidatingS3:
    """A client that refuses user metadata the way botocore does before a request is sent."""

    def __init__(self, heads=None):
        self.calls, self.heads = [], heads or {}

    def _check(self, kwargs):
        validate_ascii_metadata({"Metadata": kwargs.get("Metadata") or {}})

    def put_object(self, **kwargs):
        self._check(kwargs)
        self.calls.append(("put_object", kwargs))
        return {"VersionId": "v-put"}

    def copy_object(self, **kwargs):
        self._check(kwargs)
        self.calls.append(("copy_object", kwargs))
        return {"VersionId": "v-copy"}

    def head_object(self, **kwargs):
        return {"Metadata": self.heads[(kwargs["Key"], kwargs.get("VersionId"))]}

    def delete_object(self, **kwargs):
        self.calls.append(("delete_object", kwargs))
        return {}


def _stamp(asset_id, user="user-1", execution="exec-1"):
    return load_local("catalogWrites").catalog_stamp("db1", asset_id, user, execution)


@pytest.mark.parametrize("asset_id", IDS)
def test_the_stamp_keeps_the_logical_asset_id(asset_id):
    assert _stamp(asset_id)["assetid"] == asset_id


@pytest.mark.parametrize("asset_id", IDS)
def test_a_put_sends_an_ascii_encoded_stamp(asset_id):
    writes, s3 = load_local("catalogWrites"), ValidatingS3()
    writes.put_stamped_object(s3, "b", "a/.vams-catalog/schema.json", b"x", _stamp(asset_id, user="\u7528\u6237"),
                              root="a/")
    sent = s3.calls[0][1]["Metadata"]
    assert sent["assetid"] == b_word(asset_id) and sent["vams-changeuserid"] == b_word("\u7528\u6237")
    assert sent["databaseid"] == "db1"
    assert all(value.isascii() for value in sent.values())


@pytest.mark.parametrize("asset_id", IDS)
def test_a_copy_sends_an_ascii_encoded_stamp(asset_id):
    writes, s3 = load_local("catalogWrites"), ValidatingS3()
    writes.copy_stamped_object(s3, "b", "a/k", "v1", "a/.vams-catalog/k2", _stamp(asset_id), root="a/")
    assert s3.calls[0][1]["Metadata"]["assetid"] == b_word(asset_id)


def test_the_unencoded_stamp_is_refused_by_the_client_check():
    # The check the test client applies is the one botocore applies: an unencoded id fails.
    with pytest.raises(ParamValidationError):
        validate_ascii_metadata({"Metadata": {"assetid": IDS[0]}})


@pytest.mark.parametrize("returned", [b_word, q_word])
def test_the_execution_stamp_of_a_part_reads_back_decoded(returned):
    extract = load_local("catalogExtract")
    execution = "\u6267\u884c-1"  # an execution id is ASCII in practice; the read decodes any value
    s3 = ValidatingS3({("k", None): {"Vams-ChangeWorkflowExecutionId": returned(execution)}})
    assert extract._stamp_execution(s3, "b", "k") == execution


@pytest.mark.parametrize("returned", [b_word, q_word])
def test_an_own_part_is_recognised_when_s3_returns_the_encoded_form(returned):
    append = load_local("appendTables")
    head = {"Metadata": {"vams-changeworkflowexecutionid": returned("\u6267\u884c-1")}}
    assert append._own(head, "\u6267\u884c-1")
    assert not append._own(head, "other")


def test_a_stamp_written_raw_by_an_earlier_build_still_matches():
    append = load_local("appendTables")
    assert append._own({"Metadata": {"vams-changeworkflowexecutionid": "exec-1"}}, "exec-1")
    compaction = load_local("compaction")
    s3 = ValidatingS3({("k", "v1"): {"vams-changeworkflowexecutionid": "exec-1",
                                     "vams-changeworkflowid": "system-asset-data-catalog", "assetid": "a1"}})
    assert compaction._own_version(s3, "b", "k", "v1", "exec-1")


def test_the_purge_deletes_its_own_encoded_versions_and_refuses_a_foreign_one(monkeypatch):
    compaction = load_local("compaction")
    folder = "a/.vams-catalog/tables/t/kkkkkkkkkkkk/"
    own, foreign = folder + "part-0123456789ab-00000.parquet", folder + "part-0123456789ab-00001.parquet"
    monkeypatch.setattr(compaction, "list_versions", lambda s3, bucket, prefix: [
        {"Key": own, "VersionId": "v1", "IsDeleteMarker": False},
        {"Key": foreign, "VersionId": "v2", "IsDeleteMarker": False}])
    workflow = "system-asset-data-catalog"
    s3 = ValidatingS3({
        (own, "v1"): {"vams-changeworkflowexecutionid": q_word("\u6267\u884c-1"), "vams-changeworkflowid": workflow},
        (foreign, "v2"): {"vams-changeworkflowexecutionid": q_word("\u522b\u4eba-9"),
                          "vams-changeworkflowid": workflow}})
    result = compaction.purge_unwritten_versions(s3, "b", folder, [], "\u6267\u884c-1", root="a/")
    assert result.deleted == 1 and result.foreign == [foreign]
    assert [call[1]["VersionId"] for call in s3.calls if call[0] == "delete_object"] == ["v1"]


def test_the_schema_file_metadata_reads_back_decoded():
    resolve = load_local("catalogResolve")

    class Body:
        def read(self):
            return b"{}"

    class Client:
        def get_object(self, **kwargs):
            return {"Body": Body(), "VersionId": "v", "ETag": "e",
                    "Metadata": {"Vams-ChangeUserId": q_word("\u7528\u6237"), "assetid": b_word("a-\u8d44")}}

    schema = resolve.read_schema_file(Client(), "b", "a/")
    assert schema.metadata["vams-changeuserid"] == "\u7528\u6237" and schema.metadata["assetid"] == "a-\u8d44"


def test_the_copy_source_stamp_reads_back_decoded():
    resolve_schema = load_handler("resolveSchema", {"ASSET_AUXILIARY_BUCKET_NAME": "aux",
                                                    "ASSET_STORAGE_TABLE_NAME": "asset-table",
                                                    "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"})
    lookup = resolve_schema.S3ReuseLookup.__new__(resolve_schema.S3ReuseLookup)
    path = "/\u8bbe\u8ba1/\u6a21\u578b.usd"
    head = {"Metadata": {"vams-changedatabaseidfrom": "db1", "vams-changeassetidfrom": q_word("\u8d44\u4ea7-1"),
                         "vams-changeassetfilepathfrom": b_word(path), "vams-changeassetfileversionfrom": "3"}}
    lookup._head = lambda relative_key, version_id, checksum: head
    assert lookup.source_stamp("x", "v") == {"databaseId": "db1", "assetId": "\u8d44\u4ea7-1",
                                             "relativeFileKey": path, "versionId": "3"}


# --- the pipeline's copy of the scheme is core's scheme ---------------------------------------------------------

def _function_sources(path):
    text = open(path, encoding="utf-8").read()
    tree = ast.parse(text)
    sources = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS:
            sources[node.name] = ast.get_source_segment(text, node)
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in (
                "_ENCODED_WORD", "_ENCODED_WORDS", "_Q_STRAY_EQUALS"):
            sources[node.targets[0].id] = ast.get_source_segment(text, node)
    return sources


def _helper_function_sources(path):
    text = open(path, encoding="utf-8").read()
    tree = ast.parse(text)
    return {node.name: ast.get_source_segment(text, node) for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_encoded_word_bytes"}


def test_the_pipeline_copy_matches_the_backend_scheme_source():
    copy = os.path.join(os.path.dirname(load_local("s3MetadataEncoding").__file__), "s3MetadataEncoding.py")
    backend = _function_sources(BACKEND_KEYS)
    assert set(backend) == set(FUNCTIONS) | {"_ENCODED_WORD", "_ENCODED_WORDS", "_Q_STRAY_EQUALS"}
    assert _function_sources(copy) == backend
    assert _helper_function_sources(copy) == _helper_function_sources(BACKEND_KEYS) != {}


# Vectors copied from core's #2578 tests (backend/tests/common/test_s3MetadataKeys_encoding.py).
TEXTS = ["\u8d44\u4ea7-1", "\u30e6\u30fc\u30b6\u30fc", "/\u8bbe\u8ba1/\u0645\u0644\u0641.txt", "caf\u00e9",
         "a\u00a0b", "\U0001F600"]
UNCHANGED = [
    "asset-1", "", "=?UTF-8?B?not base64?=", "=?UTF-8?B?5Lit=?=",
    "=?UTF-8?B?" + base64.b64encode(b"\xff\xfe").decode() + "?=",
    "=?UTF-8?B?" + base64.b64encode(b"abc").decode() + "?=",
    "x=?UTF-8?B?" + base64.b64encode("\u4e2d".encode()).decode() + "?=",
    "=?UTF-8?B??=", "=?UTF-8?Q?a=ZZ?=", "=?UTF-8?Q?=E4=B8?=", "=?x-not-a-charset?Q?=C3=A9?=",
    "=?UTF-8?Q?=E4=B8=AD?= x", "=?UTF-8?B?5Lit?= =?UTF-8?B?not base64?=",
]
RETURNED = [
    ("=?UTF-8?Q?=E8=B5=84=E4=BA=A7-fx1?=", "\u8d44\u4ea7-fx1"),
    ("=?UTF-8?Q?/=E8=AE=BE=E8=AE=A1.txt?=", "/\u8bbe\u8ba1.txt"),
    ("=?utf-8?q?a_b=C3=A9?=", "a b\u00e9"),
    ("=?UTF-8?B?5Lit5paH?= =?UTF-8?B?5Lit?=", "\u4e2d\u6587\u4e2d"),
]
LONG = ("=?UTF-8?B?L+mVv+WQjV/mlofku7Yg6ZW/5ZCNXw==?= =?UTF-8?B?5paH5Lu2IOmVv+WQjV/mlofku7Yg6ZW/?= "
        "=?UTF-8?B?5ZCNX+aWh+S7tiDplb/lkI1f5paH5Lu2?= =?UTF-8?B?IMOpIMO8LnR4dA==?=")


@pytest.mark.parametrize("module", ["s3MetadataEncoding"])
class TestCoreVectors:

    @pytest.mark.parametrize("text", TEXTS)
    def test_encode_decode_round_trip(self, module, text):
        m = load_local(module)
        assert m.encode_metadata_value(text) == b_word(text) and m.encode_metadata_value(text).isascii()
        assert m.decode_metadata_value(m.encode_metadata_value(text)) == text
        assert m.encode_metadata_value(m.encode_metadata_value(text)) == m.encode_metadata_value(text)

    @pytest.mark.parametrize("value", ["asset-1", "", "/a b/c.txt", "=?UTF-8?B?5Lit?="])
    def test_ascii_is_stored_as_it_is(self, module, value):
        assert load_local(module).encode_metadata_value(value) == value

    def test_a_value_that_is_not_a_string_is_left_alone(self, module):
        assert load_local(module).encode_metadata_value(None) is None

    @pytest.mark.parametrize("value", UNCHANGED)
    def test_any_other_value_decodes_unchanged(self, module, value):
        assert load_local(module).decode_metadata_value(value) == value

    @pytest.mark.parametrize("returned, text", RETURNED)
    def test_the_forms_s3_returns_decode_and_re_encode_as_one_b_word(self, module, returned, text):
        m = load_local(module)
        assert m.decode_metadata_value(returned) == text
        assert m.encode_metadata_value(returned) == b_word(text)

    def test_a_long_value_returned_as_several_words_decodes(self, module):
        assert load_local(module).decode_metadata_value(LONG) == (
            "/\u957f\u540d_\u6587\u4ef6 \u957f\u540d_\u6587\u4ef6 \u957f\u540d_\u6587\u4ef6 \u957f\u540d_"
            "\u6587\u4ef6 \u957f\u540d_\u6587\u4ef6 \u00e9 \u00fc.txt")

    def test_a_character_split_across_two_words_reads_back_whole(self, module):
        raw = "\u4e2d\u6587".encode()
        returned = " ".join("=?UTF-8?B?" + base64.b64encode(part).decode() + "?=" for part in (raw[:2], raw[2:]))
        assert load_local(module).decode_metadata_value(returned) == "\u4e2d\u6587"

    def test_a_metadata_dict_is_decoded_value_by_value(self, module):
        m = load_local(module)
        assert m.decode_metadata({"assetid": b_word("\u8d44\u4ea7-1"), "databaseid": "db1"}) == {
            "assetid": "\u8d44\u4ea7-1", "databaseid": "db1"}
        assert m.encode_metadata({"assetid": "\u8d44\u4ea7-1"}) == {"assetid": b_word("\u8d44\u4ea7-1")}
