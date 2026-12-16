# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The file subscriber reads the stamp of a pinned version whose asset ID is not ASCII (in-dev D20, #2578 scheme).

Amazon S3 user metadata is ASCII only, so a writer stores a non-ASCII asset ID as one RFC 2047 encoded word and
Amazon S3 returns it in its own form (one ``Q`` word). The subscriber decodes the stamp before attribution, so the
stamp still names the asset the key belongs to.
"""

import base64

import pytest

from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h
from backend.tests.handlers.addon.assetDataCatalog.test_assetDataCatalogFileSync_routing import route, s3_event
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    put_object, seed_data_catalog_asset, set_index_ready)

pytestmark = pytest.mark.unit

ASSET = "st280-\u8d44\u4ea7-1"


def b_word(text):
    return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


def q_word(text):
    out = "".join(chr(b) if (33 <= b <= 126 and chr(b) not in "=?_") else f"={b:02X}" for b in text.encode())
    return "=?UTF-8?Q?" + out + "?="


@pytest.mark.parametrize("encode", [b_word, q_word], ids=["B", "Q"])
def test_a_stamp_naming_a_non_ascii_asset_attributes_the_key(data_catalog_env, encode):
    seed_data_catalog_asset(asset=ASSET, root_key="n9/", indexed=False)
    set_index_ready(False)           # before readiness the stamp binds; the first folder (n9) names no asset
    v = put_object("n9/x.csv", b"a", {"databaseid": "db1", "assetid": encode(ASSET), "vams-changesource": "upload"})
    d = route(s3_event("ObjectCreated:Put", "n9/x.csv", v))
    assert (d.asset_id, d.actions[0].relative_file_key, d.actions[0].version_id) == (ASSET, "/x.csv", v)


def test_a_catalog_self_write_stamped_for_a_non_ascii_user_is_still_recognised(data_catalog_env):
    from backend.backend.common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID as workflow
    v = put_object("a1/data/x.csv", b"a", {
        "databaseid": "db1", "assetid": "a1", "vams-changesource": "workflowExecution",
        "vams-changeworkflowid": workflow, "vams-changeuserid": q_word("\u7528\u6237-1")})
    assert [type(a).__name__ for a in route(s3_event("ObjectCreated:Put", "a1/data/x.csv", v)).actions] == ["Ignore"]
