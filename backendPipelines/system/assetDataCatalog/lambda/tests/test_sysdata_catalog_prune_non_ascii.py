#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The prune function's stamp check with a non-ASCII asset id (in-dev D20, #2578 scheme).

A catalog write stores the asset id as an encoded word and Amazon S3 returns it as one ``Q`` word (or several ``B``
words). The check decodes it before it compares, so the prune still deletes the catalog's own versions and still
refuses a foreign one: another workflow, another asset, another CJK asset, or no stamp.
"""

import base64
from types import SimpleNamespace

import pytest

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

ASSETS = ["st280-p4b-\u8d44\u4ea7-1", "caf\u00e9-\u00fc", "\U0001F600-asset", "mix-\u30e6\u30fc\u30b6\u30fc_ASCII-7"]
WORKFLOW = "system-asset-data-catalog"
ENV = {"ASSET_DATA_CATALOG_GLUE_DATABASE": "vams_data_catalog", "DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS": "600",
       "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table", "ASSET_STORAGE_TABLE_NAME": "asset-table",
       "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME": "buckets-table", "ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL": "unset"}


def b_word(text):
    return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


def q_word(text):
    out = "".join(chr(b) if (33 <= b <= 126 and chr(b) not in "=?_") else f"={b:02X}" for b in text.encode())
    return "=?UTF-8?Q?" + out + "?="


@pytest.fixture()
def check(monkeypatch):
    aws_environment(monkeypatch)
    prune = load_handler("prune_handler", ENV)
    return lambda metadata, asset: prune._is_catalog_stamp(metadata, SimpleNamespace(db="db1", asset=asset))


@pytest.mark.parametrize("asset", ASSETS)
@pytest.mark.parametrize("encode", [b_word, q_word], ids=["B", "Q"])
def test_the_catalog_s_own_encoded_stamp_is_recognised(check, asset, encode):
    stamp = {"Vams-ChangeWorkflowId": WORKFLOW, "DatabaseId": "db1", "AssetId": encode(asset)}
    assert check(stamp, asset)


@pytest.mark.parametrize("asset", ASSETS)
def test_a_foreign_version_is_refused(check, asset):
    own = {"vams-changeworkflowid": WORKFLOW, "databaseid": "db1", "assetid": b_word(asset)}
    assert check(own, asset)
    assert not check(dict(own, assetid=b_word(asset + "-2")), asset)          # another CJK asset
    assert not check(dict(own, assetid=b_word("\u5176\u4ed6")), asset)        # another asset entirely
    assert not check(dict(own, **{"vams-changeworkflowid": "someone-else"}), asset)
    assert not check(dict(own, databaseid="db2"), asset)
    assert not check({}, asset) and not check(None, asset)
    assert not check(dict(own, assetid="=?UTF-8?B?not base64?="), asset)      # an undecodable value is not a match


def test_a_stamp_an_earlier_build_wrote_raw_for_an_ascii_id_still_matches(check):
    assert check({"vams-changeworkflowid": WORKFLOW, "databaseid": "db1", "assetid": "a1"}, "a1")
