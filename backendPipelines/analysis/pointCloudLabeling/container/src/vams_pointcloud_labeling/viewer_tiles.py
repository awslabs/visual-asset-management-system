# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Viewer tiles: a thinned copy of the input point cloud that the web viewer draws under the boxes.

The tile folder, the file layout and ``index.json`` follow the tile contract the Point Cloud Labels viewer
reads (the web package declares the same folder name as ``POINT_CLOUD_LABELS_FOLDER``):

    {databaseId}/{file key}/preview/PointCloudLabels/index.json
    {databaseId}/{file key}/preview/PointCloudLabels/overview.bin
    {databaseId}/{file key}/preview/PointCloudLabels/detail_0000.bin ...

A tile file holds little-endian Float32 values, interleaved, with no header: stride 3 (x y z), 6 (x y z r g b)
or 7 (x y z r g b i). Colour and intensity are 0..1. The x y z of a tile are LOCAL, the world coordinate minus
the index's ``origin`` (the floor of the cloud's minimum, in 64-bit floats), because a 32-bit float resolves
only a few centimetres at the size of a UTM coordinate. Sidecar boxes stay in world coordinates.

Why this is not the upstream ``tiles.generator``: that code casts world coordinates to 32-bit floats with no
origin, writes a snake_case index with full object keys and needs the whole cloud in memory.

How a cloud is thinned: one pass over the file in chunks of ``READ_CHUNK`` points. Every point gets a random
key from a generator seeded with ``SAMPLING_SEED``, and the sample keeps the points with the smallest keys,
at most ``MAX_TILED_POINTS``. Two runs on one file read the same chunks and draw the same keys, so they write
the same tiles. The overview is the points of the sample with the smallest keys (at most
``MAX_OVERVIEW_POINTS``, so it is itself a uniform sample); the detail tiles split the rest of the sample (the
sample less the overview) in two on the longest axis until each holds at most ``MAX_DETAIL_TILE_POINTS``, so
no point is in two tiles. The memory the pass holds is the sample plus
one chunk, whatever the size of the file, so the same code serves the in-memory route and the tiled route of
the labeling run.

Writing tiles is best effort. ``write_viewer_tiles_best_effort`` never raises an exception: a failure is
logged, reported as a warning, and the labeling run still succeeds. ``index.json`` is written last, and the
viewer reads only files the index names.
"""

import json
import logging
import time

logger = logging.getLogger("vams_pointcloud_labeling")

# The folder under the file's auxiliary preview prefix. The web package declares the same name in
# web/src/visualizerPlugin/viewers/PointCloudLabelsViewerPlugin/labelsContract.ts.
FOLDER_NAME = "PointCloudLabels"
GENERATOR = "vams-point-cloud-labeling"
SCHEMA_VERSION = 1
INDEX_NAME = "index.json"
OVERVIEW_NAME = "overview.bin"
# The note written under the run's results folder when the tiles could not be written. It is not the
# status file: a run whose tiles failed still succeeds.
NOTE_FILE_NAME = "viewer-tiles-not-written.json"
NOTE_CODE = "ViewerTilesNotWritten"

MAX_OVERVIEW_POINTS = 1_000_000
MAX_DETAIL_TILE_POINTS = 500_000
# Cap on the points the tiles hold in total, the overview included (``tiledPoints``). 5,000,000 points are
# 140 MB of tile files at the widest format (28 bytes a point), so a scan of any size writes at most about
# 140 MB, in the overview and at most 8 detail tiles, and the sample the pass holds stays under about 400 MB.
# The 8 follows from the limits: the rest after the overview is at most 4,000,000 points, and halving it until
# each piece holds at most 500,000 gives at most 8 pieces. Other limits give the count the halving gives.
# The web package's POINT_BUDGET in web/src/visualizerPlugin/viewers/PointCloudLabelsViewerPlugin/tileParsing.ts
# is the same number, so a set written here always loads whole.
MAX_TILED_POINTS = 5_000_000
# Points read per chunk. A LAS point is about 31 bytes once decoded as 64-bit floats and colour.
READ_CHUNK = 2_000_000
SAMPLING_SEED = 0

# The longest the tile step may run, and the time kept for the callback after it, in seconds.
TIME_BUDGET_SECONDS = 1800.0
RESERVE_SECONDS = 300.0

# The sample is compacted back to ``MAX_TILED_POINTS`` when it passes this multiple of it.
_COMPACT_FACTOR = 1.5
# The share of the cap the first keep threshold aims at, so the first sample is rarely over the cap.
_THRESHOLD_MARGIN = 0.98

FORMAT_STRIDE = {"xyz": 3, "xyzrgb": 6, "xyzrgbi": 7}


class ViewerTilesError(Exception):
    """Tiles could not be written. The message is safe to log and to record: it names no key or bucket."""


def time_budget_seconds(limit_seconds, elapsed_seconds):
    """Seconds the tile step may use, or ``None`` for no limit beyond ``TIME_BUDGET_SECONDS``.

    With the job's attempt duration known, the step may use what is left of it less ``RESERVE_SECONDS``, and
    never more than ``TIME_BUDGET_SECONDS``. A result of zero or less means there is no time for tiles.
    """
    if limit_seconds is None:
        return TIME_BUDGET_SECONDS
    return min(TIME_BUDGET_SECONDS, limit_seconds - elapsed_seconds - RESERVE_SECONDS)


class Sample:
    """The points a pass kept, in world coordinates, with the facts about every point it saw."""

    def __init__(self, xyz, rgb, intensity, keys, seen, bounds_min, bounds_max, intensity_max):
        self.xyz = xyz
        self.rgb = rgb
        self.intensity = intensity
        self.keys = keys
        self.seen = seen
        self.bounds_min = bounds_min
        self.bounds_max = bounds_max
        self.intensity_max = intensity_max

    @property
    def count(self):
        return len(self.xyz)


class Sampler:
    """A seeded uniform sample of at most ``cap`` points from a stream of chunks.

    ``total_hint`` is the point count from the file header when it is known. It sets the first keep
    threshold so a large file rarely needs compaction; a wrong or missing hint only costs compaction.
    """

    def __init__(self, total_hint=None, cap=None, seed=SAMPLING_SEED, check=None):
        import numpy

        self._np = numpy
        self._cap = int(MAX_TILED_POINTS if cap is None else cap)
        self._rng = numpy.random.default_rng(seed)
        self._check = check
        if total_hint and total_hint > self._cap:
            self._threshold = _THRESHOLD_MARGIN * self._cap / float(total_hint)
        else:
            self._threshold = 1.0
        self._xyz, self._rgb, self._intensity, self._keys = [], [], [], []
        self._kept = 0
        self._channels = None
        self.seen = 0
        self._bounds_min = None
        self._bounds_max = None
        self._intensity_max = 0.0

    def add(self, xyz, rgb=None, intensity=None):
        """Take one chunk: update the facts about every point and keep the points under the threshold."""
        np = self._np
        if self._check is not None:
            self._check()
        xyz = np.asarray(xyz, dtype=np.float64)
        if xyz.ndim != 2 or xyz.shape[1] != 3:
            raise ViewerTilesError("A point chunk is not an N by 3 array.")
        n = len(xyz)
        self.seen += n
        if n == 0:
            return
        channels = (rgb is not None, intensity is not None)
        if self._channels is None:
            self._channels = channels
        elif channels != self._channels:
            raise ViewerTilesError("The point chunks do not all carry the same channels.")

        finite = np.isfinite(xyz).all(axis=1)
        if not finite.all():
            xyz = xyz[finite]
            rgb = rgb[finite] if rgb is not None else None
            intensity = intensity[finite] if intensity is not None else None
        if len(xyz) == 0:
            return

        low, high = xyz.min(axis=0), xyz.max(axis=0)
        self._bounds_min = low if self._bounds_min is None else np.minimum(self._bounds_min, low)
        self._bounds_max = high if self._bounds_max is None else np.maximum(self._bounds_max, high)
        if intensity is not None:
            self._intensity_max = max(self._intensity_max, float(np.max(intensity)))

        keys = self._rng.random(len(xyz))
        keep = keys < self._threshold if self._threshold < 1.0 else slice(None)
        self._xyz.append(xyz[keep])
        self._keys.append(keys[keep])
        if rgb is not None:
            self._rgb.append(np.asarray(rgb, dtype=np.uint8)[keep])
        if intensity is not None:
            self._intensity.append(np.asarray(intensity, dtype=np.float32)[keep])
        self._kept += len(self._keys[-1])
        if self._kept > self._cap * _COMPACT_FACTOR:
            self._compact()

    def _joined(self):
        np = self._np
        xyz = np.concatenate(self._xyz) if self._xyz else np.zeros((0, 3))
        keys = np.concatenate(self._keys) if self._keys else np.zeros(0)
        rgb = np.concatenate(self._rgb) if self._rgb else None
        intensity = np.concatenate(self._intensity) if self._intensity else None
        return xyz, rgb, intensity, keys

    def _compact(self):
        """Keep the ``cap`` smallest keys and lower the threshold to the largest of them."""
        np = self._np
        xyz, rgb, intensity, keys = self._joined()
        chosen = np.sort(np.argpartition(keys, self._cap - 1)[:self._cap])
        self._xyz, self._keys = [xyz[chosen]], [keys[chosen]]
        self._rgb = [rgb[chosen]] if rgb is not None else []
        self._intensity = [intensity[chosen]] if intensity is not None else []
        self._kept = len(chosen)
        self._threshold = min(self._threshold, float(self._keys[0].max()))

    def result(self):
        """The finished ``Sample``, trimmed to the cap. Raises when no finite point was seen."""
        if self._bounds_min is None:
            raise ViewerTilesError("The file holds no readable points.")
        if self._kept > self._cap:
            self._compact()
        xyz, rgb, intensity, keys = self._joined()
        return Sample(xyz, rgb, intensity, keys, self.seen, self._bounds_min, self._bounds_max,
                      self._intensity_max)


def point_format(sample):
    """``xyzrgbi`` with colour and intensity, ``xyzrgb`` with colour only, else ``xyz``. Intensity without
    colour is not written, as in the upstream tile format."""
    if sample.rgb is not None and sample.intensity is not None:
        return "xyzrgbi"
    if sample.rgb is not None:
        return "xyzrgb"
    return "xyz"


def origin_of(bounds_min):
    """The floor of the cloud's minimum in 64-bit floats, whole metres."""
    import numpy

    return numpy.floor(numpy.asarray(bounds_min, dtype=numpy.float64))


def pack_points(sample, indices, origin, fmt):
    """The bytes of the points at ``indices``: local float32 xyz, then colour and intensity 0..1."""
    import numpy as np

    stride = FORMAT_STRIDE[fmt]
    count = len(indices)
    buffer = np.zeros((count, stride), dtype=np.float32)
    buffer[:, 0:3] = (sample.xyz[indices] - origin).astype(np.float32)
    if stride >= 6:
        buffer[:, 3:6] = sample.rgb[indices].astype(np.float32) / 255.0
    if stride == 7:
        values = sample.intensity[indices].astype(np.float32)
        if sample.intensity_max > 0:
            values = values / np.float32(sample.intensity_max)
        buffer[:, 6] = np.clip(values, 0.0, 1.0)
    if buffer.dtype.byteorder == ">":
        buffer = buffer.astype("<f4")
    return buffer.tobytes()


def split_detail_tiles(xyz, indices, limit=None):
    """The index arrays of the detail tiles: split at the median of the longest axis until each holds at
    most ``limit`` points. The order is the low half before the high half, so it is repeatable."""
    import numpy as np

    limit = MAX_DETAIL_TILE_POINTS if limit is None else limit
    leaves = []

    def split(chosen):
        if len(chosen) <= limit:
            leaves.append(chosen)
            return
        points = xyz[chosen]
        axis = int(np.argmax(points.max(axis=0) - points.min(axis=0)))
        middle = len(chosen) // 2
        order = np.argpartition(points[:, axis], middle)
        split(chosen[np.sort(order[:middle])])
        split(chosen[np.sort(order[middle:])])

    split(indices)
    return leaves


def _tile_bounds(sample, indices):
    points = sample.xyz[indices]
    return [float(v) for v in points.min(axis=0)], [float(v) for v in points.max(axis=0)]


def plan_tiles(sample):
    """The tile plan: ``[(tile_id, level, file_name, indices)]``, the overview first.

    A sample of at most ``MAX_OVERVIEW_POINTS`` is the overview alone. A larger one gets an overview of its
    smallest-key points and detail tiles that hold the rest of it. The levels are disjoint: no point is in two
    tiles, and the overview plus the detail tiles are the whole sample.
    """
    import numpy as np

    count = sample.count
    everything = np.arange(count)
    if count <= MAX_OVERVIEW_POINTS:
        return [("overview", 0, OVERVIEW_NAME, everything)]
    overview = np.sort(np.argpartition(sample.keys, MAX_OVERVIEW_POINTS - 1)[:MAX_OVERVIEW_POINTS])
    plan = [("overview", 0, OVERVIEW_NAME, overview)]
    rest = np.setdiff1d(everything, overview, assume_unique=True)
    for number, indices in enumerate(split_detail_tiles(sample.xyz, rest)):
        plan.append((f"detail_{number:04d}", 1, f"detail_{number:04d}.bin", indices))
    return plan


def build_index(sample, plan, origin, fmt, execution_id, source_version_id):
    """The ``index.json`` document for a plan. Bounds are world coordinates; ``file`` is a bare name."""
    tiles = []
    for tile_id, level, name, indices in plan:
        low, high = _tile_bounds(sample, indices)
        tiles.append({"tileId": tile_id, "level": level, "file": name, "pointCount": int(len(indices)),
                      "boundsMin": low, "boundsMax": high})
    tiled = sum(tile["pointCount"] for tile in tiles)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generator": GENERATOR,
        "pipelineExecutionId": execution_id or "",
        "sourceVersionId": source_version_id or None,
        "totalPoints": int(sample.seen),
        "tiledPoints": int(tiled),
        "thinned": bool(tiled < sample.seen),
        "pointFormat": fmt,
        "origin": [float(v) for v in origin],
        "boundsMin": [float(v) for v in sample.bounds_min],
        "boundsMax": [float(v) for v in sample.bounds_max],
        "tiles": tiles,
    }


def index_bytes(document):
    return json.dumps(document, separators=(",", ":"), allow_nan=False).encode("utf-8")


def is_tile_folder(object_dir):
    """True for a plain key ending in ``preview/PointCloudLabels/``, the only place the job role may write."""
    if not isinstance(object_dir, str) or not object_dir.endswith(f"/preview/{FOLDER_NAME}/"):
        return False
    return ".." not in object_dir.split("/") and "//" not in object_dir and not object_dir.startswith("/") \
        and "\x00" not in object_dir


def input_tile_folder(database_id, input_key):
    """``{databaseId}/{input key}/preview/PointCloudLabels/``, the one folder an input file's tiles go to.

    The key is the input object's full key in its asset bucket, as the manifest's ``auxPreviewPrefix`` has it
    (``{databaseId}/{file key}/preview``) plus the tile folder. ``None`` when either part is empty."""
    database = (database_id or "").strip("/")
    key = (input_key or "").lstrip("/")
    if not database or not key or key.endswith("/"):
        return None
    return f"{database}/{key}/preview/{FOLDER_NAME}/"


def _object_dir(object_dir):
    return object_dir if object_dir.endswith("/") else object_dir + "/"


def read_chunks(input_path, max_points=None, chunk=READ_CHUNK):
    """Chunks ``(xyz, rgb, intensity)`` of the input from the upstream readers.

    A LAS, LAZ or E57 file is read in chunks, so the memory held is one chunk whatever the file's size. A
    PLY file has no chunked reader: it is read whole, as the labeling run reads it, and cut into chunks.
    """
    from pathlib import Path

    from pointcloud_detect import io_readers, streaming  # pyright: ignore[reportMissingImports]

    path = Path(input_path)
    fmt = io_readers.detect_format(path)
    if streaming.is_streamable(fmt):
        yield from streaming.iter_chunks(path, fmt, chunk)
        return
    cloud = io_readers.read_point_cloud(path, max_points=max_points)
    for start in range(0, cloud.num_points, chunk):
        stop = start + chunk
        yield (cloud.xyz[start:stop],
               cloud.rgb[start:stop] if cloud.rgb is not None else None,
               cloud.intensity[start:stop] if cloud.intensity is not None else None)


def write_viewer_tiles(chunks, s3, bucket, object_dir, execution_id="", source_version_id="",
                       total_hint=None, budget_seconds=None, clock=time.monotonic):
    """Sample ``chunks``, write the tiles and then ``index.json`` to ``object_dir``. Returns the index document.

    ``chunks`` yields ``(xyz, rgb, intensity)``. ``budget_seconds`` bounds the whole step; the step stops
    with ``ViewerTilesError`` between chunks and between uploads once it is spent, and nothing names the
    index until every tile is written.
    """
    started = clock()

    def check():
        if budget_seconds is not None and clock() - started > budget_seconds:
            raise ViewerTilesError("The tile step ran past its time budget and was stopped.")

    sampler = Sampler(total_hint=total_hint, check=check)
    for xyz, rgb, intensity in chunks:
        sampler.add(xyz, rgb, intensity)
    sample = sampler.result()

    origin = origin_of(sample.bounds_min)
    fmt = point_format(sample)
    plan = plan_tiles(sample)
    document = build_index(sample, plan, origin, fmt, execution_id, source_version_id)

    base = _object_dir(object_dir)
    for _tile_id, _level, name, indices in plan:
        check()
        s3.put_bytes(bucket, base + name, pack_points(sample, indices, origin, fmt))
    check()
    s3.put_json(bucket, base + INDEX_NAME, index_bytes(document))
    return document


def write_viewer_tiles_best_effort(chunk_factory, s3, reporter, bucket, object_dir, execution_id="",
                                   source_version_id="", total_hint=None, limit_seconds=None,
                                   elapsed_seconds=0.0, clock=time.monotonic):
    """Write the tiles and swallow any failure. Returns the index document, or ``None`` when none was written.

    A failure is logged and recorded as a note in the results folder; it never changes the run's outcome.
    ``chunk_factory`` is called once and returns the chunk iterator, so a reader that fails to open is caught
    here as well.
    """
    try:
        budget = time_budget_seconds(limit_seconds, elapsed_seconds)
        if budget is not None and budget <= 0:
            raise ViewerTilesError("There was no time left in the job for viewer tiles.")
        document = write_viewer_tiles(
            chunk_factory(), s3, bucket, object_dir, execution_id, source_version_id, total_hint, budget, clock)
        logger.info("Viewer tiles written: %d of %d points in %d tile(s).", document["tiledPoints"],
                    document["totalPoints"], len(document["tiles"]))
        return document
    except Exception as error:
        detail = str(error) if isinstance(error, ViewerTilesError) else type(error).__name__
        cause = f"The detections sidecar was written, but the viewer tiles could not be ({detail})."
        logger.warning(cause)
        try:
            reporter.write_note_file(NOTE_FILE_NAME, NOTE_CODE, cause)
        except Exception as report_error:
            logger.warning("The viewer tiles warning could not be recorded (%s).", type(report_error).__name__)
        return None
