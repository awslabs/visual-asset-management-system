# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The viewer tiles: the tile contract, precision at UTM coordinates, seeded sampling, limits, thinning,
the option, and the rule that a tile failure never fails the labeling run."""

import json
import struct

import numpy as np
import pytest
from conftest import pcl

TILE_DIR = "dbX/assets/asset1/survey/north/scan.laz/preview/PointCloudLabels/"
SIDECAR_KEY = "pipelines/p/out/files/survey/north/scan.laz.detections.json"
STATUS_KEY = "pipelines/p/out/results/execution.status.json"
NOTE_KEY = "pipelines/p/out/results/viewer-tiles-not-written.json"


class FakeS3:
    def __init__(self, fail_on=None):
        self.objects = {}
        self.order = []
        self.fail_on = fail_on

    def put_bytes(self, bucket, key, body):
        self._put(bucket, key, body)

    def put_json(self, bucket, key, body):
        self._put(bucket, key, body)

    def _put(self, bucket, key, body):
        if self.fail_on and self.fail_on in key:
            raise OSError("denied")
        self.objects[(bucket, key)] = body
        self.order.append(key)


class FakeReporter:
    def __init__(self):
        self.warnings = []

    def write_note_file(self, file_name, code, message):
        self.warnings.append((code, message))
        self.file_names = getattr(self, "file_names", []) + [file_name]
        return True


def cloud(n, base=(500000.0, 4100000.0, 10.0), extent=(200.0, 150.0, 30.0), rgb=False, intensity=False, seed=1):
    rng = np.random.default_rng(seed)
    xyz = np.asarray(base) + rng.random((n, 3)) * np.asarray(extent)
    colours = rng.integers(0, 256, (n, 3), dtype=np.uint8) if rgb else None
    values = (rng.random(n) * 60000).astype(np.float32) if intensity else None
    return xyz, colours, values


def chunked(xyz, colours, values, size):
    for start in range(0, len(xyz), size):
        stop = start + size
        yield (xyz[start:stop], None if colours is None else colours[start:stop],
               None if values is None else values[start:stop])


def write(up, chunks, s3=None, **kwargs):
    module = pcl("viewer_tiles")
    s3 = s3 or FakeS3()
    document = module.write_viewer_tiles(chunks, s3, "aux-bucket", TILE_DIR, "exec-1", "src-v1", **kwargs)
    return document, s3


def tile_array(s3, document, tile):
    data = s3.objects[("aux-bucket", TILE_DIR + tile["file"])]
    stride = {"xyz": 3, "xyzrgb": 6, "xyzrgbi": 7}[document["pointFormat"]]
    return np.frombuffer(data, dtype="<f4").reshape(-1, stride)


# -- contract shape -----------------------------------------------------------------------------

def test_the_index_and_tile_files_follow_the_contract(up):
    xyz, colours, values = cloud(2_500, rgb=True, intensity=True)
    module = pcl("viewer_tiles")
    original = (module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS)
    module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS = 1_000, 600
    try:
        document, s3 = write(up, chunked(xyz, colours, values, 700))
    finally:
        module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS = original

    assert set(document) == {"schemaVersion", "generator", "pipelineExecutionId", "sourceVersionId",
                             "totalPoints", "tiledPoints", "thinned", "pointFormat", "origin", "boundsMin",
                             "boundsMax", "tiles"}
    assert document["schemaVersion"] == 1
    assert document["generator"] == "vams-point-cloud-labeling"
    assert document["pipelineExecutionId"] == "exec-1" and document["sourceVersionId"] == "src-v1"
    assert document["pointFormat"] == "xyzrgbi"
    assert document["totalPoints"] == 2_500 and document["tiledPoints"] == 2_500 and document["thinned"] is False
    assert document["origin"] == [500000.0, 4100000.0, 10.0]
    assert document["boundsMin"] == [float(v) for v in xyz.min(axis=0)]
    assert document["boundsMax"] == [float(v) for v in xyz.max(axis=0)]

    tiles = document["tiles"]
    assert tiles[0]["tileId"] == "overview" and tiles[0]["level"] == 0 and tiles[0]["file"] == "overview.bin"
    assert tiles[0]["pointCount"] == 1_000
    details = tiles[1:]
    assert [t["tileId"] for t in details] == [f"detail_{i:04d}" for i in range(len(details))]
    assert all(t["level"] == 1 and t["file"] == t["tileId"] + ".bin" and t["pointCount"] <= 600 for t in details)
    assert sum(t["pointCount"] for t in tiles) == document["tiledPoints"]
    assert tiles[0]["pointCount"] + sum(t["pointCount"] for t in details) == 2_500
    for tile in tiles:
        assert "/" not in tile["file"]
        data = s3.objects[("aux-bucket", TILE_DIR + tile["file"])]
        assert len(data) == tile["pointCount"] * 7 * 4
        assert np.frombuffer(data, dtype="<f4").dtype.byteorder in ("=", "<", "|")
    # The index holds no bucket name and no key.
    text = json.dumps(document)
    assert "aux-bucket" not in text and "preview/" not in text


def test_the_index_is_written_last_and_to_the_given_folder(up):
    xyz, _, _ = cloud(2_000)
    module = pcl("viewer_tiles")
    original = module.MAX_OVERVIEW_POINTS
    module.MAX_OVERVIEW_POINTS = 500
    try:
        document, s3 = write(up, chunked(xyz, None, None, 500))
    finally:
        module.MAX_OVERVIEW_POINTS = original
    assert s3.order[-1] == TILE_DIR + "index.json"
    assert s3.order[0] == TILE_DIR + "overview.bin"
    assert all(key.startswith(TILE_DIR) for key in s3.order)
    assert len(s3.order) == len(document["tiles"]) + 1
    assert json.loads(s3.objects[("aux-bucket", TILE_DIR + "index.json")]) == document


def test_a_folder_without_a_trailing_slash_gets_one(up):
    xyz, _, _ = cloud(100)
    s3 = FakeS3()
    pcl("viewer_tiles").write_viewer_tiles(chunked(xyz, None, None, 100), s3, "b", "x/preview/PointCloudLabels")
    assert "x/preview/PointCloudLabels/index.json" in s3.order


# -- precision ----------------------------------------------------------------------------------

def test_local_float32_keeps_millimetres_at_utm_coordinates(up):
    xyz, _, _ = cloud(5_000, base=(500000.0, 4100000.0, 0.0))
    document, s3 = write(up, chunked(xyz, None, None, 5_000))
    local = tile_array(s3, document, document["tiles"][0])[:, :3].astype(np.float64)
    assert local.min() >= 0.0 and local.max() < 250.0
    world = local + np.asarray(document["origin"])
    # Each written point equals an input point to float32 resolution of the local value.
    nearest = np.abs(xyz[:, None, :] - world[None, :200, :]).max(axis=2).min(axis=0)
    assert nearest.max() < 1e-4
    # The same points cast to float32 in world coordinates lose centimetres, which the origin avoids.
    assert np.abs(xyz.astype(np.float32).astype(np.float64) - xyz).max() > 1e-2


def test_the_origin_is_the_floor_of_the_cloud_minimum_with_negative_coordinates(up):
    xyz = np.array([[-12.25, 3.5, -0.5], [4.0, 9.75, 2.0], [0.0, 0.0, 0.0]])
    document, _ = write(up, [(xyz, None, None)])
    assert document["origin"] == [-13.0, 0.0, -1.0]
    assert document["boundsMin"] == [-12.25, 0.0, -0.5]


# -- channels -----------------------------------------------------------------------------------

def test_colour_and_intensity_are_scaled_to_zero_one(up):
    xyz, colours, values = cloud(300, rgb=True, intensity=True)
    document, s3 = write(up, [(xyz, colours, values)])
    array = tile_array(s3, document, document["tiles"][0])
    assert document["pointFormat"] == "xyzrgbi" and array.shape[1] == 7
    assert array[:, 3:7].min() >= 0.0 and array[:, 3:7].max() <= 1.0
    assert array[:, 6].max() == pytest.approx(1.0)


def test_colour_alone_is_xyzrgb_and_a_bare_cloud_is_xyz(up):
    xyz, colours, _ = cloud(300, rgb=True)
    document, _ = write(up, [(xyz, colours, None)])
    assert document["pointFormat"] == "xyzrgb"
    document, _ = write(up, [(xyz, None, None)])
    assert document["pointFormat"] == "xyz"


def test_intensity_without_colour_is_not_written(up):
    xyz, _, values = cloud(300, intensity=True)
    document, s3 = write(up, [(xyz, None, values)])
    assert document["pointFormat"] == "xyz"
    assert tile_array(s3, document, document["tiles"][0]).shape[1] == 3


def test_points_that_are_not_finite_are_dropped_from_tiles_and_bounds(up):
    xyz = np.array([[1.0, 2.0, 3.0], [np.nan, 0.0, 0.0], [5.0, 6.0, 7.0], [np.inf, 1.0, 1.0]])
    document, s3 = write(up, [(xyz, None, None)])
    assert document["tiles"][0]["pointCount"] == 2
    assert document["totalPoints"] == 4 and document["thinned"] is True
    assert document["boundsMax"] == [5.0, 6.0, 7.0]


def test_a_file_with_no_points_is_an_error(up):
    with pytest.raises(pcl("viewer_tiles").ViewerTilesError):
        write(up, [(np.zeros((0, 3)), None, None)])


# -- sampling, limits ---------------------------------------------------------------------------

def test_two_runs_on_one_file_write_the_same_tiles(up):
    xyz, colours, values = cloud(30_000, rgb=True, intensity=True)
    module = pcl("viewer_tiles")
    saved = (module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS)
    module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = 2_000, 3_000, 12_000
    try:
        first, s3_first = write(up, chunked(xyz, colours, values, 7_000), total_hint=30_000)
        second, s3_second = write(up, chunked(xyz, colours, values, 7_000), total_hint=30_000)
    finally:
        module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = saved
    assert first == second
    assert s3_first.objects == s3_second.objects
    assert first["thinned"] is True


def test_limits_hold_for_a_cloud_over_every_cap(up):
    xyz, _, _ = cloud(40_000)
    module = pcl("viewer_tiles")
    saved = (module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS)
    module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = 1_000, 700, 6_000
    try:
        document, s3 = write(up, chunked(xyz, None, None, 9_000), total_hint=40_000)
    finally:
        module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = saved
    overview, details = document["tiles"][0], document["tiles"][1:]
    assert overview["pointCount"] == 1_000
    assert details and all(t["pointCount"] <= 700 for t in details)
    assert document["tiledPoints"] <= 6_000 and document["tiledPoints"] > 4_000
    assert document["tiledPoints"] == overview["pointCount"] + sum(t["pointCount"] for t in details)
    assert document["totalPoints"] == 40_000 and document["thinned"] is True
    # The overview and the detail tiles share no point.
    seen = {tuple(row) for row in tile_array(s3, document, overview)[:, :3].tolist()}
    assert len(seen) == overview["pointCount"]
    for tile in details:
        local = tile_array(s3, document, tile)[:, :3]
        keys = {tuple(row) for row in local.tolist()}
        assert not (keys & seen)
        seen |= keys
        world = local.astype(np.float64) + np.asarray(document["origin"])
        assert np.all(world >= np.asarray(tile["boundsMin"]) - 1e-3)
        assert np.all(world <= np.asarray(tile["boundsMax"]) + 1e-3)


def test_detail_tiles_split_on_the_longest_axis(up):
    rng = np.random.default_rng(3)
    xyz = rng.random((4_000, 3)) * np.array([1.0, 1000.0, 1.0])
    module = pcl("viewer_tiles")
    leaves = module.split_detail_tiles(xyz, np.arange(4_000), limit=1_000)
    assert len(leaves) == 4
    assert sorted(len(leaf) for leaf in leaves) == [1_000] * 4
    ranges = sorted((xyz[leaf, 1].min(), xyz[leaf, 1].max()) for leaf in leaves)
    assert all(ranges[i][1] <= ranges[i + 1][0] for i in range(3))


def test_a_cloud_within_the_overview_limit_writes_the_overview_only(up):
    xyz, colours, _ = cloud(900, rgb=True)
    document, s3 = write(up, [(xyz, colours, None)])
    assert [t["tileId"] for t in document["tiles"]] == ["overview"]
    assert document["tiledPoints"] == 900 and document["thinned"] is False
    assert s3.order == [TILE_DIR + "overview.bin", TILE_DIR + "index.json"]


def test_the_default_limits_are_the_contract_limits(up):
    module = pcl("viewer_tiles")
    assert module.MAX_OVERVIEW_POINTS == 1_000_000
    assert module.MAX_DETAIL_TILE_POINTS == 500_000
    assert module.MAX_TILED_POINTS == 5_000_000
    assert module.FOLDER_NAME == "PointCloudLabels"


# -- streaming thinning -------------------------------------------------------------------------

def test_a_stream_is_thinned_while_it_is_read_and_the_sample_stays_bounded(up):
    module = pcl("viewer_tiles")
    sampler = module.Sampler(total_hint=None, cap=2_000)
    rng = np.random.default_rng(5)
    peak = 0
    for _ in range(40):
        sampler.add(rng.random((5_000, 3)) * 100.0)
        peak = max(peak, sampler._kept)
    sample = sampler.result()
    assert sample.seen == 200_000
    assert sample.count == 2_000
    # Held points never pass the compaction limit plus one chunk, so memory does not follow the file size.
    assert peak <= 2_000 * 1.5 + 5_000


def test_a_header_count_keeps_the_sample_near_the_cap_without_compacting(up):
    module = pcl("viewer_tiles")
    sampler = module.Sampler(total_hint=200_000, cap=2_000)
    rng = np.random.default_rng(6)
    peak = 0
    for _ in range(40):
        sampler.add(rng.random((5_000, 3)))
        peak = max(peak, sampler._kept)
    assert peak <= 2_000 * 1.5
    assert 1_700 <= sampler.result().count <= 2_000


def test_the_thinned_sample_is_uniform_over_the_cloud(up):
    module = pcl("viewer_tiles")
    sampler = module.Sampler(total_hint=100_000, cap=5_000)
    xyz = np.random.default_rng(7).random((100_000, 3))
    for start in range(0, 100_000, 10_000):
        sampler.add(xyz[start:start + 10_000])
    sample = sampler.result()
    assert abs(float(sample.xyz[:, 0].mean()) - 0.5) < 0.03
    first_chunk = np.sum(sample.xyz[:, 0] < 0.1)
    assert 0.07 * sample.count < first_chunk < 0.13 * sample.count


def test_chunks_must_carry_the_same_channels(up):
    module = pcl("viewer_tiles")
    sampler = module.Sampler()
    xyz, colours, _ = cloud(10, rgb=True)
    sampler.add(xyz, colours)
    with pytest.raises(module.ViewerTilesError):
        sampler.add(xyz, None)


def test_read_chunks_streams_a_streamable_file_and_slices_a_whole_one(up, monkeypatch, tmp_path):
    module = pcl("viewer_tiles")
    streamed = []

    def iter_chunks(path, fmt, chunk):
        streamed.append((fmt, chunk))
        yield (np.zeros((3, 3)), None, None)

    monkeypatch.setattr(up.streaming if hasattr(up, "streaming") else __import__("sys").modules["pointcloud_detect.streaming"],
                        "iter_chunks", iter_chunks, raising=False)
    got = list(module.read_chunks(tmp_path / "a.laz"))
    assert streamed == [("laz", module.READ_CHUNK)] and len(got) == 1

    cloud_ = type("C", (), {"num_points": 5, "xyz": np.arange(15.0).reshape(5, 3), "rgb": None, "intensity": None})()
    readers = __import__("sys").modules["pointcloud_detect.io_readers"]
    monkeypatch.setattr(readers, "read_point_cloud", lambda path, max_points=None: cloud_, raising=False)
    got = list(module.read_chunks(tmp_path / "a.ply", chunk=2))
    assert [len(c[0]) for c in got] == [2, 2, 1]


# -- time budget --------------------------------------------------------------------------------

def test_the_time_budget_follows_the_job_limit(up):
    module = pcl("viewer_tiles")
    assert module.time_budget_seconds(None, 100.0) == module.TIME_BUDGET_SECONDS
    assert module.time_budget_seconds(7200.0, 6000.0) == 900.0
    assert module.time_budget_seconds(7200.0, 100.0) == module.TIME_BUDGET_SECONDS
    assert module.time_budget_seconds(7200.0, 7000.0) <= 0


def test_a_spent_budget_stops_the_step_before_the_index(up):
    module = pcl("viewer_tiles")
    xyz, _, _ = cloud(3_000)
    ticks = iter(range(0, 1000, 10))
    s3 = FakeS3()
    with pytest.raises(module.ViewerTilesError):
        module.write_viewer_tiles(chunked(xyz, None, None, 500), s3, "b", TILE_DIR, budget_seconds=25,
                                  clock=lambda: next(ticks))
    assert not any(key.endswith("index.json") for key in s3.order)


# -- best effort --------------------------------------------------------------------------------

def test_best_effort_returns_none_and_records_a_warning_on_a_read_failure(up):
    module = pcl("viewer_tiles")
    reporter = FakeReporter()

    def broken():
        raise ValueError("secret/path/in/message")

    assert module.write_viewer_tiles_best_effort(broken, FakeS3(), reporter, "b", TILE_DIR) is None
    assert reporter.warnings[0][0] == "ViewerTilesNotWritten"
    assert reporter.file_names == ["viewer-tiles-not-written.json"]
    assert "ValueError" in reporter.warnings[0][1] and "secret/path" not in reporter.warnings[0][1]


def test_best_effort_survives_a_failing_warning_report(up):
    module = pcl("viewer_tiles")

    class Broken:
        def write_note_file(self, file_name, code, message):
            raise RuntimeError("no")

    assert module.write_viewer_tiles_best_effort(lambda: iter(()), FakeS3(), Broken(), "b", TILE_DIR) is None


def test_best_effort_skips_when_the_job_has_no_time_left(up):
    module = pcl("viewer_tiles")
    reporter = FakeReporter()
    s3 = FakeS3()
    xyz, _, _ = cloud(100)
    result = module.write_viewer_tiles_best_effort(
        lambda: chunked(xyz, None, None, 100), s3, reporter, "b", TILE_DIR, limit_seconds=7200.0,
        elapsed_seconds=7100.0)
    assert result is None and s3.order == [] and "no time left" in reporter.warnings[0][1]


def test_folder_check_accepts_only_the_tile_folder(up):
    check = pcl("viewer_tiles").is_tile_folder
    assert check("db/a/b.laz/preview/PointCloudLabels/")
    assert not check("db/a/b.laz/preview/PotreeViewer/")
    assert not check("db/a/b.laz/preview/PointCloudLabels")
    assert not check("db/../x/preview/PointCloudLabels/")
    assert not check("/db/a/preview/PointCloudLabels/")
    assert not check("")
    assert not check(None)


# -- the labeling run ---------------------------------------------------------------------------

def tiles_job(job, up, monkeypatch, points=3_000, options=None):
    job.params["databaseId"] = "dbX"
    job.params["viewerTiles"] = {"bucketName": "aux-bucket", "objectDir": TILE_DIR}
    if options is not None:
        job.params["options"].update(options)
    xyz, colours, values = cloud(points, rgb=True)
    module = pcl("viewer_tiles")
    seen = {}

    def fake_read_chunks(path, max_points=None, chunk=None):
        seen["path"] = path
        seen["max_points"] = max_points
        seen["exists"] = __import__("os").path.exists(path)
        return chunked(xyz, colours, values, 1_000)

    monkeypatch.setattr(module, "read_chunks", fake_read_chunks)
    return seen


def test_a_run_writes_the_sidecar_then_the_tiles_then_the_index(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    assert job.run() == 0
    assert seen["exists"] is True and seen["max_points"] == 20_000_000
    index = json.loads(job.store[("aux-bucket", TILE_DIR + "index.json")])
    assert index["pipelineExecutionId"] == "exec-1" and index["pointFormat"] == "xyzrgb"
    assert ("aux-bucket", TILE_DIR + "overview.bin") in job.store
    assert ("out-bucket", SIDECAR_KEY) in job.store
    puts = [entry[2]["Key"] for entry in job.s3_log if entry[0] == "put"]
    assert puts.index(SIDECAR_KEY) < puts.index(TILE_DIR + "overview.bin") < puts.index(TILE_DIR + "index.json")
    assert puts[-1] == TILE_DIR + "index.json"
    assert job.sfn.successes and not job.sfn.failures


def test_the_option_off_writes_no_tiles(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch, options={"viewerTiles": False})
    assert job.run() == 0
    assert not seen
    assert not [key for (bucket, key) in job.store if bucket == "aux-bucket"]
    assert ("out-bucket", SIDECAR_KEY) in job.store


def test_a_launch_with_no_tile_location_writes_no_tiles(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    del job.params["viewerTiles"]
    assert job.run() == 0
    assert not seen


def test_a_tile_location_outside_the_tile_folder_is_not_written_to(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    job.params["viewerTiles"]["objectDir"] = "dbX/assets/asset1/survey/north/scan.laz/preview/PotreeViewer/"
    assert job.run() == 0
    assert not seen and not [key for (bucket, key) in job.store if bucket == "aux-bucket"]


def test_a_reader_failure_does_not_fail_the_run_or_lose_the_sidecar(job, up, monkeypatch):
    tiles_job(job, up, monkeypatch)

    def broken(path, max_points=None, chunk=None):
        raise RuntimeError("the reader broke")

    monkeypatch.setattr(pcl("viewer_tiles"), "read_chunks", broken)
    assert job.run() == 0
    assert ("out-bucket", SIDECAR_KEY) in job.store
    assert ("out-bucket", "pipelines/p/out/metadata/survey/north/scan.laz.attribute.json") in job.store
    assert job.sfn.successes and not job.sfn.failures
    note = job.output("out-bucket", NOTE_KEY)
    assert note["code"] == "ViewerTilesNotWritten" and "RuntimeError" in note["message"]
    # The status file marks a run FAILED in VAMS, so a tile failure must never write it.
    assert ("out-bucket", STATUS_KEY) not in job.store
    assert not [key for (bucket, key) in job.store if bucket == "aux-bucket"]


def test_an_upload_failure_does_not_fail_the_run_and_leaves_no_index(job, up, monkeypatch):
    tiles_job(job, up, monkeypatch)
    real = __import__("stubs").FakeS3Client.put_object

    def deny_aux(self, **kwargs):
        if kwargs["Bucket"] == "aux-bucket":
            raise OSError("AccessDenied")
        return real(self, **kwargs)

    monkeypatch.setattr(__import__("stubs").FakeS3Client, "put_object", deny_aux)
    assert job.run() == 0
    assert ("out-bucket", SIDECAR_KEY) in job.store
    assert job.sfn.successes and not job.sfn.failures
    assert job.output("out-bucket", NOTE_KEY)["code"] == "ViewerTilesNotWritten"
    assert ("out-bucket", STATUS_KEY) not in job.store


def test_a_failed_labeling_run_writes_no_tiles(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    up.run_error = ValueError("boom")
    assert job.run() != 0
    assert not seen and not [key for (bucket, key) in job.store if bucket == "aux-bucket"]


# -- definition ---------------------------------------------------------------------------------

def test_the_option_defaults_on_and_reads_true_and_false(up):
    definition = pcl("definition")
    assert definition.parse_options({}).viewer_tiles is True
    assert definition.parse_options({"viewerTiles": False}).viewer_tiles is False
    assert definition.parse_options({"viewerTiles": "false"}).viewer_tiles is False
    with pytest.raises(definition.DefinitionError):
        definition.parse_options({"viewerTiles": 3})


def test_the_definition_carries_the_tile_location(job, up):
    definition = pcl("definition")
    job.params["viewerTiles"] = {"bucketName": "aux", "objectDir": "a/preview/PointCloudLabels"}
    pipeline = definition.PipelineDefinition.from_params(job.params)
    launch = definition.build_definition(pipeline, pipeline.stages[0])
    assert launch.viewer_tiles_bucket == "aux" and launch.viewer_tiles_dir == "a/preview/PointCloudLabels/"
    del job.params["viewerTiles"]
    pipeline = definition.PipelineDefinition.from_params(job.params)
    launch = definition.build_definition(pipeline, pipeline.stages[0])
    assert launch.viewer_tiles_bucket == "" and launch.viewer_tiles_dir == ""


def test_the_input_stays_for_the_tile_step_and_is_gone_after_it(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    assert job.run() == 0
    assert seen["exists"] is True
    assert not list(job.tmp_path.glob("pcl-*"))


def test_overview_and_detail_tiles_are_disjoint_and_together_the_whole_sample(up):
    module = pcl("viewer_tiles")
    xyz, colours, values = cloud(9_000, rgb=True, intensity=True)
    saved = (module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS)
    module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = 2_000, 900, 9_000
    try:
        document, s3 = write(up, chunked(xyz, colours, values, 2_500), total_hint=9_000)
        sampler = module.Sampler(total_hint=9_000)
        for chunk in chunked(xyz, colours, values, 2_500):
            sampler.add(*chunk)
        sample = sampler.result()
    finally:
        module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = saved
    assert document["thinned"] is False and document["tiledPoints"] == 9_000
    rows = np.concatenate([tile_array(s3, document, tile)[:, :3] for tile in document["tiles"]])
    expected = (sample.xyz - np.asarray(document["origin"])).astype(np.float32)
    assert len(rows) == 9_000 and sample.count == 9_000
    order_rows = rows[np.lexsort(rows.T[::-1])]
    order_expected = expected[np.lexsort(expected.T[::-1])]
    assert np.array_equal(order_rows, order_expected)
    # No point is in two tiles: the sorted rows hold no repeated neighbour.
    assert np.all(np.diff(order_rows.astype(np.float64), axis=0).any(axis=1))
    assert [t["level"] for t in document["tiles"]] == [0] + [1] * (len(document["tiles"]) - 1)


def test_tiled_points_counts_the_overview_and_stays_under_the_cap(up):
    module = pcl("viewer_tiles")
    xyz, _, _ = cloud(20_000)
    saved = (module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS)
    module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = 1_000, 800, 5_000
    try:
        document, _ = write(up, chunked(xyz, None, None, 4_000), total_hint=20_000)
    finally:
        module.MAX_OVERVIEW_POINTS, module.MAX_DETAIL_TILE_POINTS, module.MAX_TILED_POINTS = saved
    assert document["tiledPoints"] <= 5_000
    assert document["tiledPoints"] == sum(t["pointCount"] for t in document["tiles"])
    assert document["thinned"] is True


@pytest.mark.parametrize("folder", [
    "dbOther/assets/asset1/survey/north/scan.laz/preview/PointCloudLabels/",
    "dbX/assets/asset1/survey/north/other.laz/preview/PointCloudLabels/",
    "dbX/assets/asset1/survey/north/scan.laz.bak/preview/PointCloudLabels/",
    "dbX/assets/asset1/survey/north/scan.laz/sub/scan.laz/preview/PointCloudLabels/",
    "dbX/x/assets/asset1/survey/north/scan.laz/preview/PointCloudLabels/",
    "dbX/assets/asset1/survey/north/scan.laz/preview/a.glb/preview/PointCloudLabels/",
    "dbX/assets/asset1/survey/north/scan.laz/",
])
def test_a_folder_that_is_not_the_inputs_own_gets_no_tiles(job, up, monkeypatch, folder):
    seen = tiles_job(job, up, monkeypatch)
    job.params["viewerTiles"]["objectDir"] = folder
    assert job.run() == 0
    assert not seen and not [key for (bucket, key) in job.store if bucket == "aux-bucket"]
    assert ("out-bucket", SIDECAR_KEY) in job.store


def test_the_inputs_own_folder_is_accepted(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    assert job.run() == 0 and seen
    assert ("aux-bucket", TILE_DIR + "index.json") in job.store


def test_a_launch_without_a_database_id_gets_no_tiles(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    del job.params["databaseId"]
    assert job.run() == 0 and not seen


def test_an_input_that_is_not_in_its_assets_own_bucket_gets_no_tiles(job, up, monkeypatch):
    seen = tiles_job(job, up, monkeypatch)
    job.params["inputAsset"]["assetRootBucket"] = "other-bucket"
    assert job.run() != 0 or not seen
    assert not [key for (bucket, key) in job.store if bucket == "aux-bucket"]


def test_the_input_folder_helper(up):
    helper = pcl("viewer_tiles").input_tile_folder
    assert helper("db", "a/b.laz") == "db/a/b.laz/preview/PointCloudLabels/"
    assert helper("/db/", "/a/b.laz") == "db/a/b.laz/preview/PointCloudLabels/"
    assert helper("", "a/b.laz") is None and helper("db", "") is None and helper("db", "a/") is None
