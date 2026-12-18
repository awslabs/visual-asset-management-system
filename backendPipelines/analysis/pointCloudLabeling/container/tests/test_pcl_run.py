# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The run end to end against stand-ins: factory, flags, route, outputs, input reads, reporting."""

import ast
import json
import os
import signal
import sys

import pytest
import stubs
from conftest import TOKEN, pcl

SIDECAR_KEY = "pipelines/p/out/files/survey/north/scan.laz.detections.json"
ATTRIBUTE_KEY = "pipelines/p/out/metadata/survey/north/scan.laz.attribute.json"


# -- no stub --------------------------------------------------------------------------------------

def test_the_factory_attribute_is_replaced_for_the_run_and_restored_after(job, up):
    assert job.run() == 0
    assert up.factory_seen is not up.original_factory
    assert up.factory_seen.__name__ == "vams_create_backend"
    assert up.pipeline.create_detection_backend is up.original_factory
    assert not up.stub_backend_used
    assert isinstance(up.backend, pcl("backend").VamsDetectionBackend)


def test_a_missing_native_library_exits_12_and_never_runs_a_stub(job, up, monkeypatch):
    monkeypatch.setitem(sys.modules, "MinkowskiEngine", None)
    assert job.run() == 12
    assert not up.stub_backend_used and not up.calls
    assert "MinkowskiEngine" in job.sfn.failures[0]["cause"]


def test_an_import_error_while_loading_the_model_exits_12_not_a_stub(job, up, monkeypatch):
    def broken(*args, **kwargs):
        raise ImportError("libcudart.so.12: cannot open shared object file")

    monkeypatch.setattr(sys.modules["mmdet3d.apis"], "init_model", broken)
    assert job.run() == 12
    assert not up.stub_backend_used


def test_no_cuda_exits_12(job, up):
    up.torch.cuda.is_available = lambda: False
    assert job.run() == 12
    assert "no CUDA device" in job.sfn.failures[0]["cause"]


def test_missing_configs_dir_exits_12(job, up, monkeypatch):
    def missing():
        raise FileNotFoundError("no configs")

    monkeypatch.setattr(sys.modules["pointcloud_detect.backends.mmdet3d"], "_find_mmdet3d_configs_dir", missing)
    assert job.run() == 12


def test_a_factory_missing_upstream_is_a_named_failure(job, up):
    del up.pipeline.create_detection_backend
    assert job.run() == 1
    assert "UpstreamContractError" in job.sfn.failures[0]["cause"]


def test_the_attribute_exists_in_the_pinned_upstream_tree_when_present(container_dir):
    source_root = os.environ.get("PCL_UPSTREAM_SRC") or os.path.join(container_dir, "src")
    pipeline = os.path.join(source_root, "pointcloud_detect", "pipeline.py")
    if not os.path.exists(pipeline):
        pytest.skip("the upstream tree is not synced here")
    tree = ast.parse(open(pipeline, encoding="utf-8").read())
    imported = {a.name for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module == "pointcloud_detect.inference" for a in n.names}
    functions = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "create_detection_backend" in imported
    assert {"_plan_ingest", "run_pipeline"} <= functions


# -- flags that never change --------------------------------------------------------------------

@pytest.mark.parametrize("opts", [{}, {"useColor": False, "useIntensity": True},
                                  {"downsampleVoxelM": 0, "coordFrame": "ros"}, {"confidence": 0.9}])
@pytest.mark.parametrize("optin", [False, True])
def test_non_reversible_flags(job, up, opts, optin):
    job.params["options"] = opts
    if optin:
        job.params["weights"] = None
        job.params["allowNonCommercial"] = True
    captured = {}
    original = up.pipeline.run_pipeline

    def spy(path, config):
        captured["raw"] = config.raw
        return original(path, config)

    up.pipeline.run_pipeline = spy
    assert job.run() == 0
    raw = captured["raw"]
    assert raw["model"]["segmentation"]["enabled"] is False
    assert raw["output"]["include_segmentation"] is False
    assert raw["output"]["normalize_coordinates"] is False
    assert raw["inference"]["device"] == "cuda:0"
    assert "mode" not in raw["model"]
    assert raw["output"]["directory"].startswith(str(job.tmp_path))
    assert ("ALLOW_NONCOMMERCIAL_WEIGHTS" in job.environ) is optin
    weights = raw["model"]["detection"]["weights"]
    if optin:
        assert weights == "pretrained"
    else:
        assert "://" not in weights
    sidecar = job.output("out-bucket", SIDECAR_KEY)
    assert sidecar["options"]["segmentation"] is False and sidecar["frame"]["normalized"] is False


def test_a_segmentation_file_from_upstream_fails_the_run(job, up):
    original = up.pipeline.run_pipeline

    def writes_segmentation(path, config):
        result = original(path, config)
        with open(os.path.join(config.output.directory, "x_segmentation.json"), "w") as handle:
            handle.write("{}")
        return result

    up.pipeline.run_pipeline = writes_segmentation
    assert job.run() == 1
    assert "SegmentationProduced" in job.sfn.failures[0]["cause"]


def test_nothing_in_the_package_imports_the_worker_or_segmentation_backend(package_dir):
    for name in os.listdir(package_dir):
        if name.endswith(".py"):
            text = open(os.path.join(package_dir, name), encoding="utf-8").read()
            assert "create_segmentation_backend" not in text and "pointcloud_detect.worker" not in text


# -- ingest route -------------------------------------------------------------------------------

def test_the_whole_route_passes_the_cap(job, up):
    up.plan = (False, [0] * 3, [0] * 3)
    job.params["options"] = {"maxPoints": 3_000_000}
    assert job.run() == 0
    assert ("plan", None) in up.calls and ("run", 3_000_000) in up.calls
    sampling = job.output("out-bucket", SIDECAR_KEY)["sampling"]
    assert sampling["ingestMode"] == "whole"
    assert sampling["pointCap"]["applied"] is True and sampling["pointCap"]["requested"] == 3_000_000
    assert sampling["pointCap"]["pointsAfter"] == 1000
    assert sampling["voxel"]["pointsAfter"] == 500


def test_the_streaming_route_does_not_pass_the_cap_and_records_why(job, up):
    up.plan = (True, [0] * 3, [0] * 3)
    job.params["options"] = {"maxPoints": 3_000_000}
    assert job.run() == 0
    assert ("run", None) in up.calls
    sampling = job.output("out-bucket", SIDECAR_KEY)["sampling"]
    assert sampling["ingestMode"] == "streaming"
    assert sampling["pointCap"]["applied"] is False and "tiles" in sampling["pointCap"]["reason"]
    assert sampling["pointCap"]["pointsBefore"] == 1000


def test_a_ply_over_budget_exits_14(job, up):
    up.plan_error = ValueError("scan.ply is 99 bytes, more than tiling.memory_budget_gb allows")
    assert job.run() == 14


def test_a_format_mismatch_exits_13(job, up):
    up.plan_error = up.io_readers.FormatMismatchError("extension .laz but content is e57")
    assert job.run() == 13
    assert "FormatMismatchError" in job.sfn.failures[0]["cause"]


def test_an_unsupported_extension_exits_13_before_any_read(job):
    job.params["stages"][0]["inputFile"]["objectKey"] = "assets/asset1/a.xyz"
    assert job.run() == 13
    assert not [e for e in job.s3_log if e[0] in ("get", "head")]


def test_out_of_memory_exits_15(job, up):
    up.run_error = RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
    assert job.run() == 15


def test_any_other_failure_is_exit_1_naming_the_exception(job, up):
    up.run_error = KeyError("boom")
    assert job.run() == 1
    assert "KeyError" in job.sfn.failures[0]["cause"]


# -- sizes ----------------------------------------------------------------------------------------

def test_an_oversize_input_is_refused_before_download(job):
    job.params["maxInputFileBytes"] = 100
    assert job.run() == 14
    assert [e for e in job.s3_log if e[0] == "head"]
    assert not [e for e in job.s3_log if e[0] == "get"]


def test_not_enough_disk_is_refused(up):
    check = pcl("ingest").check_size_and_disk
    with pytest.raises(pcl("errors").InputTooLargeError):
        check(10 ** 9, 10 ** 12, "/tmp", disk_usage=lambda p: type("U", (), {"free": 10})())


# -- input version and confinement ---------------------------------------------------------------

def test_every_read_sends_the_version(job):
    assert job.run() == 0
    reads = [e for e in job.s3_log if e[0] in ("head", "get") and e[2]["Bucket"] == "asset-bucket"]
    assert reads and all(e[2]["VersionId"] == "in-v1" for e in reads)
    assert job.output("out-bucket", SIDECAR_KEY)["source"]["versionId"] == "in-v1"


def test_without_a_launch_version_the_current_version_is_read_once_and_pinned(job):
    del job.params["stages"][0]["inputFile"]["versionId"]
    assert job.run() == 0
    gets = [e for e in job.s3_log if e[0] == "get" and e[2]["Bucket"] == "asset-bucket"]
    assert gets[0][2]["VersionId"] == "v-head"


@pytest.mark.parametrize("key", ["assets/asset2/survey/scan.laz", "other/scan.laz",
                                 "assets/asset1/../asset2/x.laz", "assets/asset1/s3://x/scan.laz"])
def test_a_key_outside_the_asset_root_is_refused(job, key):
    job.params["stages"][0]["inputFile"]["objectKey"] = key
    job.store[("asset-bucket", key)] = b"x"
    assert job.run() == 1
    assert "InputConfinementError" in job.sfn.failures[0]["cause"]
    assert not [e for e in job.s3_log if e[0] in ("get", "head")]


def test_a_launch_without_an_asset_root_is_refused(job):
    job.params["inputAsset"] = {"relativePath": "/survey/north/scan.laz"}
    assert job.run() == 1


def test_single_file_asset_root(up):
    confine = pcl("ingest").confine_input_key
    confine("b", "assets/a1", "b", "assets/a1")
    confine("b", "assets/a1/x.laz", "b", "assets/a1")
    with pytest.raises(pcl("errors").InputConfinementError):
        confine("b", "assets/a10/x.laz", "b", "assets/a1")


def test_another_bucket_is_refused(up):
    with pytest.raises(pcl("errors").InputConfinementError):
        pcl("ingest").confine_input_key("evil", "assets/a1/x.laz", "b", "assets/a1/")


# -- Region routing -----------------------------------------------------------------------------

def test_each_bucket_uses_the_client_of_its_region(job):
    assert job.run() == 0
    regions = {e[2]["Bucket"]: e[1] for e in job.s3_log}
    assert regions["asset-bucket"] == "eu-west-1" and regions["out-bucket"] == "eu-west-1"
    assert regions["weights-bucket"] == "us-east-1"


def test_clients_sign_with_s3v4_and_adaptive_retries(up):
    config = pcl("s3io")._CLIENT_CONFIG
    assert config.signature_version == "s3v4"
    assert config.retries == {"max_attempts": 5, "mode": "adaptive"}
    assert pcl("report").retry_config.retries == {"max_attempts": 5, "mode": "adaptive"}


# -- outputs --------------------------------------------------------------------------------------

def test_outputs_land_in_the_files_and_metadata_folders_only(job):
    assert job.run() == 0
    puts = [e for e in job.s3_log if e[0] == "put"]
    assert {(e[2]["Bucket"], e[2]["Key"]) for e in puts} == {("out-bucket", SIDECAR_KEY),
                                                              ("out-bucket", ATTRIBUTE_KEY)}
    assert all(e[2]["ContentType"] == "application/json" for e in puts)
    assert not [e for e in puts if "preview" in e[2]["Key"].lower() or "auxiliary" in e[2]["Key"].lower()]


@pytest.mark.parametrize("relative,key,subdir", [
    ("/x.laz", "assets/asset1/x.laz", ""),
    ("//x.laz", "assets/asset1//x.laz", "/"),
    ("///x.laz", "assets/asset1///x.laz", "//"),
    ("/a//b.laz", "assets/asset1/a//b.laz", "a//"),
    ("/sub/y.laz", "assets/asset1/sub/y.laz", "sub/")])
def test_empty_path_segments_are_kept(job, relative, key, subdir):
    job.params["stages"][0]["inputFile"]["objectKey"] = key
    job.params["inputAsset"]["relativePath"] = relative
    job.store[("asset-bucket", key)] = b"LASF" + b"\0" * 100
    assert job.run() == 0
    name = relative.rsplit("/", 1)[-1]
    assert ("out-bucket", job.OUTPUT_DIR + subdir + name + ".detections.json") in job.store
    assert ("out-bucket", job.METADATA_DIR + subdir + name + ".attribute.json") in job.store


def test_the_folder_falls_back_to_the_asset_id_and_refuses_a_key_with_neither_shape(up):
    ingest = pcl("ingest")
    assert ingest.relative_subdir("", "assets/asset1/a/b/x.laz", "asset1") == "a/b/"
    assert ingest.relative_subdir("", "pipelines/p/j/output/e1/files/a/x.laz", "") == "a/"
    with pytest.raises(pcl("errors").OutputPathError):
        ingest.relative_subdir("", "somewhere/x.laz", "asset1")


def test_a_preview_marker_in_the_source_name_is_refused(up):
    with pytest.raises(pcl("errors").OutputPathError):
        pcl("sidecar").sidecar_name("scan.previewFile.laz")


def test_attribute_write_failure_reports_through_the_status_file_not_the_sidecar(job, up, monkeypatch):
    original = stubs.FakeS3Client.put_object

    def failing(self, **kwargs):
        if kwargs["Key"].endswith(".attribute.json"):
            raise RuntimeError("denied")
        return original(self, **kwargs)

    monkeypatch.setattr(stubs.FakeS3Client, "put_object", failing)
    assert job.run() == 0
    status = job.output("out-bucket", job.RESULTS_DIR + "execution.status.json")
    assert status["status"] == "FAILED" and status["error"] == "AttributeWriteFailed"
    assert ("out-bucket", SIDECAR_KEY) in job.store
    assert job.sfn.successes


# -- task token ---------------------------------------------------------------------------------

def test_success_reports_once_and_the_token_is_never_logged(job, caplog):
    caplog.set_level("DEBUG")
    assert job.run() == 0
    assert len(job.sfn.successes) == 1 and job.sfn.successes[0]["taskToken"] == TOKEN
    assert TOKEN not in caplog.text and TOKEN not in json.dumps(job.output("out-bucket", SIDECAR_KEY))


def test_failure_reports_once_with_the_exit_code_and_a_scrubbed_cause(job, up, caplog):
    caplog.set_level("DEBUG")
    up.run_error = RuntimeError(f"leaked {TOKEN}")
    assert job.run() == 1
    assert len(job.sfn.failures) == 1 and not job.sfn.successes
    failure = job.sfn.failures[0]
    assert failure["error"] == "Pipeline Failure" and TOKEN not in failure["cause"]
    assert TOKEN not in caplog.text


def test_sigterm_reports_a_failure_and_exits_143(up):
    sfn = stubs.FakeSfn()
    reporter = pcl("report").Reporter(TOKEN, None, sfn_factory=lambda: sfn)
    handler = reporter.install_sigterm_handler()
    try:
        with pytest.raises(SystemExit) as exited:
            handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
    assert exited.value.code == 143
    assert "Terminated" in sfn.failures[-1]["cause"]


def test_a_definition_problem_is_reported_through_the_token(job):
    job.params["stages"][0]["outputFiles"] = {}
    assert job.run() == 1
    assert job.sfn.failures and "DefinitionError" in job.sfn.failures[0]["cause"]


# -- work folder ------------------------------------------------------------------------------------

def _leftovers(job):
    return [p for p in job.tmp_path.iterdir() if p.name.startswith("pcl-")]


def test_the_work_folder_is_removed_on_success_and_on_failure(job, up):
    assert job.run() == 0
    assert not _leftovers(job)
    up.run_error = RuntimeError("x")
    assert job.run() == 1
    assert not _leftovers(job)


def test_the_input_file_is_deleted_before_upload_when_no_tile_step_runs(job, monkeypatch):
    seen = {}
    original = stubs.FakeS3Client.put_object

    def watch(self, **kwargs):
        seen["left"] = list(job.tmp_path.glob("pcl-*/input*"))
        return original(self, **kwargs)

    monkeypatch.setattr(stubs.FakeS3Client, "put_object", watch)
    assert job.run() == 0
    assert seen["left"] == []


# -- plumbing -------------------------------------------------------------------------------------

@pytest.mark.plumbing
def test_pcl_plumbing_run(job):
    """A tiny synthetic cloud with a stand-in detector: a plumbing test, not a quality test."""
    assert job.run() == 0
    sidecar = job.output("out-bucket", SIDECAR_KEY)
    assert [d["label"] for d in sidecar["detections"]] == ["chair", "door"]
    assert [d["labelIndex"] for d in sidecar["detections"]] == [3, 0]
    attributes = job.output("out-bucket", ATTRIBUTE_KEY)
    values = {m["metadataKey"]: m["metadataValue"] for m in attributes["metadata"]}
    assert values["pcl_detectionCount"] == "2" and values["pcl_status"] == "ok"
    print("plumbing test, not a quality test")


# -- user-facing failure text: no container paths, buckets, keys or upstream text ------------------

LEAK = "/tmp/pcl-528onj02/input.ply"


def _cause(job):
    return job.sfn.failures[0]["cause"]


def test_a_format_mismatch_names_the_file_not_the_container_path(job, up):
    job.params["stages"][0]["inputFile"]["objectKey"] = "assets/asset1/folder/scan.ply"
    job.store[("asset-bucket", "assets/asset1/folder/scan.ply")] = b"garbage"
    up.plan_error = up.io_readers.FormatMismatchError(
        f"{LEAK} has the extension '.ply' but its content carries no ply signature. Refusing to parse it as either.")
    assert job.run() == 13
    cause = _cause(job)
    assert "scan.ply" in cause and "/tmp" not in cause and "pcl-" not in cause and "as either" not in cause
    assert "assets/asset1" not in cause and "asset-bucket" not in cause


def test_an_unsupported_format_from_the_reader_names_the_file_only(job, up):
    up.plan_error = up.io_readers.UnsupportedFormatError(f"cannot read {LEAK}")
    assert job.run() == 13
    cause = _cause(job)
    assert "/tmp" not in cause and "pcl-" not in cause and ".ply" in cause


def test_a_format_mismatch_raised_while_running_is_also_clean(job, up):
    up.run_error = up.io_readers.FormatMismatchError(f"{LEAK} is not what it says")
    assert job.run() == 13
    cause = _cause(job)
    assert "/tmp" not in cause and "scan.laz" in cause


def test_an_over_budget_input_names_the_file_not_upstream_text(job, up):
    up.plan_error = ValueError(f"{LEAK} is 99 bytes, more than tiling.memory_budget_gb allows")
    assert job.run() == 14
    cause = _cause(job)
    assert "/tmp" not in cause and "tiling.memory_budget_gb" not in cause and "too large" in cause


def test_an_unexpected_exception_text_is_not_copied_into_the_cause(job, up):
    up.run_error = FileNotFoundError(2, "No such file", f"{LEAK}")
    assert job.run() == 1
    cause = _cause(job)
    assert "FileNotFoundError" in cause and "/tmp" not in cause and "No such file" not in cause


def test_a_runtime_failure_text_is_not_copied_into_the_cause(job, up):
    up.run_error = OSError(f"{LEAK}: libcudart.so.12: cannot open shared object file")
    assert job.run() == 12
    cause = _cause(job)
    assert "/tmp" not in cause and "libcudart" not in cause


def test_a_client_error_shows_its_code_but_not_the_bucket_or_key(job, up):
    class ClientError(Exception):
        response = {"Error": {"Code": "AccessDenied", "Message": "s3://weights-bucket/models/model.pth denied"}}

    up.run_error = ClientError("An error occurred (AccessDenied): s3://weights-bucket/models/model.pth")
    assert job.run() == 1
    cause = _cause(job)
    assert "AccessDenied" in cause and "weights-bucket" not in cause and "models/model.pth" not in cause


def test_a_truncated_download_does_not_name_the_bucket_or_key(job, up):
    class Body:
        def iter_chunks(self, size):
            yield b"abc"

    class Client:
        def get_object(self, **kwargs):
            return {"Body": Body(), "ContentLength": 10}

    s3 = pcl("s3io").S3Access()
    s3.client_for = lambda bucket: Client()
    with pytest.raises(IOError) as caught:
        s3.download("asset-bucket", "assets/asset1/scan.laz", str(job.weights_file.parent / "x.bin"))
    assert "asset-bucket" not in str(caught.value) and "assets/asset1" not in str(caught.value)


def test_an_upstream_mismatch_gives_the_administrator_message_without_module_names(job, up):
    del up.pipeline.create_detection_backend
    assert job.run() == 1
    cause = _cause(job)
    assert "rebuild the pipeline image" in cause and "create_detection_backend" not in cause
    assert "pointcloud_detect" not in cause


def test_a_hostile_file_name_is_stripped_of_control_characters(job, up):
    errors = pcl("errors")
    assert "\n" not in errors.format_mismatch_message("a/b/evil\nname.ply")
    assert len(errors.display_file_name("x" * 1000)) == 128


def test_an_unsupported_extension_message_shows_only_a_short_clean_extension():
    ingest = pcl("ingest")
    with pytest.raises(pcl("errors").InputFormatError) as caught:
        ingest.input_extension("a/b.x\nyz" + "q" * 100)
    assert "\n" not in caught.value.message and len(caught.value.message) < 150


# -- tiled route: progress and early refusal --------------------------------------------------------

def _tiled(job, up, tiles, seconds, limit="7200"):
    up.plan = (True, [0, 0, 0], [1, 1, 1])
    up.tiles = tiles
    up.tile_seconds = seconds
    if limit is not None:
        job.environ["PCL_ATTEMPT_TIMEOUT_SECONDS"] = limit


def test_a_small_tile_plan_logs_the_count_and_every_tile(job, up, caplog):
    caplog.set_level("INFO")
    _tiled(job, up, 4, 10)
    assert job.run() == 0
    assert "Tile plan: 4 tiles" in caplog.text
    for done in range(1, 5):
        assert f"Tile progress: {done} of 4 tiles done, {done * 10} s elapsed." in caplog.text


def test_a_large_tile_plan_logs_at_most_one_line_a_minute_and_the_last_tile(job, up, caplog):
    caplog.set_level("INFO")
    _tiled(job, up, 200, 5)
    assert job.run() == 0
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Tile progress")]
    assert 1 < len(lines) <= 200 * 5 // 60 + 2
    assert lines[-1].startswith("Tile progress: 200 of 200 tiles done")


def test_a_run_that_cannot_finish_is_refused_early_with_exit_18(job, up):
    # 1,204 tiles at 6 s each need 7,224 s; the job has 7,200 s. The run stops after the timed tiles.
    _tiled(job, up, 1204, 6)
    assert job.run() == 18
    cause = _cause(job)
    assert "scan.laz" in cause and "covers too much area for one run" in cause and "1204 tiles" in cause
    assert "Crop or split" in cause and "/tmp" not in cause and "assets/asset1" not in cause
    assert up.clock.now < 120  # refused after a few tiles, not after the whole plan
    assert not job.sfn.successes and job.sfn.failures[0]["error"] == "Pipeline Failure"


def test_a_dense_scan_with_few_tiles_is_not_refused(job, up):
    _tiled(job, up, 9, 120)
    assert job.run() == 0


def test_a_plan_that_cannot_fit_even_at_one_second_a_tile_is_refused_before_any_tile(job, up):
    _tiled(job, up, 8000, 1)
    assert job.run() == 18
    assert up.clock.now == 0
    assert "at least" in _cause(job)


def test_a_slowdown_part_way_through_is_refused(job, up):
    _tiled(job, up, 1000, 2)
    original = up.state_clock_advance = up.clock.advance
    count = {"n": 0}

    def slowing(seconds):
        count["n"] += 1
        original(seconds if count["n"] < 100 else 30)

    up.clock.advance = slowing
    assert job.run() == 18
    assert count["n"] < 200


def test_without_a_known_time_limit_progress_is_logged_and_nothing_is_refused(job, up, caplog):
    caplog.set_level("INFO")
    _tiled(job, up, 1204, 6, limit=None)
    assert job.run() == 0
    assert "time limit is unknown" in caplog.text


def test_a_bad_time_limit_is_treated_as_unknown(job, up):
    for bad in ("", "abc", "-5", "0", "nan"):
        _tiled(job, up, 1204, 6, limit=bad)
        up.clock.now = 0
        assert job.run() == 0, bad


def test_the_whole_route_does_not_use_the_tile_guard(job, up, caplog):
    caplog.set_level("INFO")
    job.environ["PCL_ATTEMPT_TIMEOUT_SECONDS"] = "10"
    assert job.run() == 0
    assert "Tile plan" not in caplog.text and "Tile progress" not in caplog.text


def test_the_plan_wrapper_is_removed_after_the_run(job, up):
    original = up.state_streaming = sys.modules["pointcloud_detect.streaming"].plan_tile_extents
    _tiled(job, up, 4, 1)
    assert job.run() == 0
    assert sys.modules["pointcloud_detect.streaming"].plan_tile_extents is original


def test_progress_lines_carry_no_path_and_no_token(job, up, caplog):
    caplog.set_level("DEBUG")
    _tiled(job, up, 4, 1)
    assert job.run() == 0
    lines = " ".join(r.getMessage() for r in caplog.records if r.getMessage().startswith("Tile "))
    assert "/tmp" not in lines and "/" not in lines and TOKEN not in lines


def test_the_time_limit_message_for_sigterm_names_the_limit(up):
    sfn = stubs.FakeSfn()
    reporter = pcl("report").Reporter(TOKEN, None, sfn_factory=lambda: sfn)
    handler = reporter.install_sigterm_handler()
    try:
        with pytest.raises(SystemExit):
            handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
    assert "time limit" in sfn.failures[-1]["cause"] and "crop or split" in sfn.failures[-1]["cause"]


def test_an_input_too_large_message_gives_advice_a_user_can_follow(job, up):
    up.plan_error = ValueError("x is 99 bytes, more than tiling.memory_budget_gb allows")
    assert job.run() == 14
    cause = _cause(job)
    assert "Convert it to LAS, LAZ or E57" in cause and "raise" not in cause.lower()


def test_the_tile_planner_exists_in_the_pinned_upstream_tree_when_present(container_dir):
    source_root = os.environ.get("PCL_UPSTREAM_SRC") or os.path.join(container_dir, "src")
    streaming = os.path.join(source_root, "pointcloud_detect", "streaming.py")
    if not os.path.exists(streaming):
        pytest.skip("the upstream tree is not synced here")
    tree = ast.parse(open(streaming, encoding="utf-8").read())
    functions = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert {"plan_tile_extents", "stream_tiles"} <= functions
