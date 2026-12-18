#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Round-2 regressions: no key can end a run (H1), what inference leaves out is reported (M3), the bundle declares no
metadata input (M2) and the start failure cause is fixed text (L3). Several cases are the reviewer's probes."""

import json
import random

import pytest

from sysdata_catalog_harness import load_handler, load_local
from test_sysdata_catalog_plan import CONTEXT, HASH, Lookup, document, pf, table
from test_sysdata_catalog_resolve_schema_task import CSV, PLAN, world  # noqa: F401 - the world fixture

pytestmark = pytest.mark.unit

ODD_KEYS = [
    "/data/../x.csv", "/./x.csv", "/data/./y.csv", "/../x.csv", "/data/..", "/data/.", "/a//b.csv", "//x.csv",
    "/data/", "/data//", "/", "///", "/data/%2e%2e/x.csv", "/data/%2E/x.csv", "/a\\b.csv", "/a\\..\\b.csv",
    "/" + "x" * 1200 + ".csv", "/" + "/".join(["d"] * 400) + "/f.csv", "/caf\u00e9/\u30c7\u30fc\u30bf.csv",
    "/ctl\x00\x01\x1f.csv", "/new\nline.csv", "/\u202e/x.csv", "/a b/c,d'e.csv", "/lone\ud800.csv", "/.hidden/x.csv",
    "/_tmp/y.csv", "/data/ok.csv", "", "x.csv", "/x\x7f.csv", "/ \u00a0 /z.csv",
]


@pytest.fixture(scope="module")
def plan():
    return load_local("catalogPlan")


@pytest.fixture(scope="module")
def keys():
    return load_local("dataCatalogKeys")


def test_dot_segments_are_uncatalogable(plan):
    for path in ("/data/../x.csv", "/./x.csv", "/a/./b/../c", "/x/.."):
        assert plan.is_uncatalogable_path(path) and plan.has_dot_segment(path)
    for path in ("/data/x.csv", "/.hidden/x.csv", "/a..b/c.csv", "/data/%2e%2e/x.csv", "/a\\..\\b.csv"):
        assert not plan.has_dot_segment(path)


def test_listing_leaves_dot_segment_keys_out_and_records_them(plan):
    listed = plan.listed_relative_keys("a1/", ["a1/data/ok.csv", "a1/data/../x.csv", "a1/./y.csv", "a1/a//b.csv"], [])
    assert listed.relative_keys == ["/data/ok.csv"]
    assert listed.empty_segment == ["/data/../x.csv", "/./y.csv", "/a//b.csv"]
    assert plan.candidate_keys(["/data/ok.csv", "/data/../x.csv", "/./y.csv"]) == ["/data/ok.csv"]


def test_no_key_raises_out_of_the_candidate_filter_or_the_plan(plan):
    doc = document(table("imu"), table("data", source="extract", fmt="csv", location="data/",
                                       match=["data/*.csv"]))
    candidates = plan.candidate_keys(ODD_KEYS)
    assert "/data/ok.csv" in candidates
    for key in candidates:
        assert plan.is_uncatalogable_path(key) is False
    files = [pf(plan, key) for key in ODD_KEYS]  # the plan is also given keys the filter would have dropped
    for reason in ("upload", "reprocess", "catalogEdit"):
        result = plan.build_plan(files, doc, HASH, {}, reason, "/data/ok.csv", Lookup(), context=CONTEXT)
        planned = {item["relativeFileKey"] for item in result.items}
        reported = {entry["relativeFileKey"] for entry in result.skipped}
        assert planned.isdisjoint(reported)
        assert len(result.items) + len(result.skipped) + result.counts["skippedAlreadyCatalogued"] == len(files)
        json.dumps({"items": result.items, "skipped": result.skipped})  # everything serialises


def test_a_file_the_plan_cannot_key_is_reported_not_raised(plan):
    result = plan.build_plan([pf(plan, "/data/../x.csv"), pf(plan, "/data/ok.csv")], document(), HASH, {}, "upload",
                             None, Lookup(), context=CONTEXT)
    assert [i["relativeFileKey"] for i in result.items] == ["/data/ok.csv"]
    assert result.skipped == [{"relativeFileKey": "/data/../x.csv", "reason": "unreadableFile"}]


def test_a_random_fuzz_of_keys_never_raises(plan):
    rng = random.Random(2530)
    alphabet = ["a", "b", ".", "..", "/", "//", "%2e", "\\", "\u00e9", "\x00", "\n", " ", "x" * 300, "_", "catalog",
                "previews", "temp-uploads", ".previewFile.", "init"]
    keys = ["/" + "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 8))) for _ in range(3000)]
    doc = document(table("imu"))
    plan.candidate_keys(keys)
    result = plan.build_plan([pf(plan, key) for key in keys], doc, HASH, {}, "upload", None, Lookup(),
                             context=CONTEXT)
    reported = sum(entry.get("moreSkipped", 1) for entry in result.skipped)
    assert len(result.items) + reported + result.counts["skippedAlreadyCatalogued"] == len(keys)
    assert len(result.skipped) <= 1001


def test_the_skip_list_is_bounded(plan):
    entries = [{"relativeFileKey": f"/{n}", "reason": "unreadableFile"} for n in range(1005)]
    bounded = plan.bounded_skips(entries)
    assert len(bounded) == 1001 and bounded[-1] == {"moreSkipped": 5, "reason": "unreadableFile"}


# ---- whole-asset and single-file runs with the reviewer's keys (moto)

@pytest.mark.parametrize("bad", ["a1/data/../x.csv", "a1/./x.csv", "a1/data/./y.csv"])
def test_a_whole_asset_run_survives_a_dot_segment_key(world, bad):
    world.put("a1/data/ok.csv", CSV)
    world.put(bad, CSV)
    seen = []
    real = world.module.infer_schema

    def spy(files, *args, **kwargs):
        seen.append([f.relative_key for f in files])
        return real(files, *args, **kwargs)

    from unittest import mock
    with mock.patch.object(world.module, "infer_schema", side_effect=spy):
        result = world.run()
    assert "outcome" not in result and result["itemCount"] == 1
    assert [i["relativeFileKey"] for i in world.items()] == ["/data/ok.csv"]
    assert result["counts"]["emptySegment"] == 1
    skips = world.read_json(PLAN + "listing-skips.json")
    assert skips == [{"relativeFileKey": "/" + bad[len("a1/"):], "reason": "emptySegment"}]
    assert seen == [["/data/ok.csv"]]


def test_a_single_file_run_for_a_dot_segment_path_plans_nothing(world):
    world.put("a1/data/../x.csv", CSV)
    result = world.run(world.state("/data/../x.csv"))
    assert "outcome" not in result and result["itemCount"] == 0
    assert not [c for c in world.events if c[1] == "head_object"]
    assert world.read_json(PLAN + "listing-skips.json") == [
        {"relativeFileKey": "/data/../x.csv", "reason": "emptySegment"}]


def test_a_mixed_asset_of_odd_keys_completes(world):
    for key in ("a1/", "a1/x/", "a1//x.csv", "a1/a b/c,d'\u00e9.csv", "a1/.hidden/x.csv", "a1/_tmp/y.csv",
                "a1/data/x.csv/", "a1/data/%2e%2e/x.csv", "a1/data/z.csv", "a1/\u202e/x.csv", "a1/x\ny.csv",
                "a1/preview/p.csv", "a1/data/p.previewFile.csv", "a1/pipelines/q.csv", "a1///", "a1/data//",
                "a1/data/ x.csv", "a1/d/../e.csv", "a1/./f.csv", "a1/g\\h.csv"):
        world.put(key, CSV)
    result = world.run()
    assert "outcome" not in result and result["itemCount"] > 0
    json.dumps(result)


def test_a_data_error_in_the_plan_is_a_recorded_failure(world):
    from unittest import mock
    world.put("a1/data/ok.csv", CSV)
    with mock.patch.object(world.module.catalogPlan, "build_plan", side_effect=ValueError("boom")):
        result = world.run()
    assert result["outcome"] == {"status": "failed", "error": "AssetDataCatalogPipelineError",
                                 "cause": "The catalog plan could not be built."}
    assert "itemCount" not in result


# ---- M3: what inference leaves out is reported

def test_inference_skips_and_unmatched_files_are_reported(world):
    world.put("a1/data/ok.csv", CSV)
    world.put("a1/data/empty.csv", b"")
    world.put("a1/model/scene.glb", b"glb")
    result = world.run()
    report = world.read_json(PLAN + "inference-skips.json")
    assert {"relativeFileKey": "/data/empty.csv", "reason": "emptyFile"} in report["skipped"]
    assert report["skippedTotal"] >= 1
    assert "/model/scene.glb" in report["unmatched"] and report["unmatchedTotal"] == len(report["unmatched"])
    assert result["inferenceSkipsS3Key"].endswith("catalog-plan/inference-skips.json")
    assert result["counts"]["inferenceSkipped"] == report["skippedTotal"]
    assert result["counts"]["unmatched"] == report["unmatchedTotal"]


def test_resolution_keeps_the_inference_skips(world):
    resolve = load_local("catalogResolve")
    inference = load_local("catalogInference")

    class Result:
        document = {"schemaVersion": 1, "tables": []}
        skipped = [{"relativeFileKey": "/a.csv", "reason": "unreadableFile"}, {"moreSkipped": 4, "reason": "tableLimit"}]
        skipped_total = 5

    resolution = resolve.resolve_schema(None, {}, "upload", lambda: Result())
    assert resolution.skipped == Result.skipped and resolution.skipped_total == 5
    assert inference.MAX_SKIPPED_ENTRIES == 1000
    user = resolve.Resolution("use", {}, "h", "user", "v", False)
    assert user.skipped == [] and user.skipped_total == 0


# ---- L3: the start failure cause

def test_a_start_failure_sends_fixed_text(monkeypatch):
    from unittest.mock import MagicMock
    module = load_handler("vamsExecuteAssetDataCatalogPipeline", {"OPEN_PIPELINE_FUNCTION_NAME": "open-fn"})
    module.sfn_client = MagicMock()
    module.s3_client = MagicMock()
    module.s3_client.get_object.side_effect = RuntimeError(
        "AccessDenied arn:aws:iam::123456789012:role/x is not authorized on key arn:aws:kms:us-east-1:1:key/k")
    body = json.dumps({"TaskToken": "tok", "inputManifestS3Location": "s3://b/k.json"})
    assert module.lambda_handler({"body": body}, None)["statusCode"] == 500
    kwargs = module.sfn_client.send_task_failure.call_args.kwargs
    assert kwargs["cause"] == "The catalog pipeline could not be started."
    assert "arn:" not in kwargs["cause"] and kwargs["error"] == "AssetDataCatalogPipelineError"
