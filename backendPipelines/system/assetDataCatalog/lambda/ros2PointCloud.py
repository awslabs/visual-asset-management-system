# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""PointCloud2 topics of a ROS 2 bag to LAS point-cloud files: the ``pointCloud`` kind of ``ros2Job``.

The handler reads an MCAP or ROS 2 ``.db3`` bag with the catalog's bounded readers, decodes each
``sensor_msgs/msg/PointCloud2`` message (CDR) and writes a LAS 1.2 file per message, or per interval of
``params.intervalSeconds`` of one run, under ``.vams-catalog/ros2/<run>/`` of the asset. The existing point-cloud pipeline
(``*.las``) and the Potree viewer take those files. LAS is written uncompressed, in pure Python, so the image gains no
library and no native decoder reaches untrusted bytes.

Request ``params`` (all optional): ``topics`` (up to 64 topic names; default every PointCloud2 topic) and
``intervalSeconds`` (0 to 3600, default 0: one file per message).

What is bounded, and by what (the job refuses before it allocates; no length a message states sizes an allocation):

* ``maxPointsPerCloud``: a message whose ``width * height`` is above it is skipped and counted; an interval file is
  closed before it would pass it.
* ``maxCloudsPerRun``: the run ends ``capped`` when the next file would be the one after it.
* ``maxBytesPerRun``: the message bytes read (the deadline's decoded-bytes budget) and the bytes written.
* ``maxSecondsPerRun``: wall clock, checked per message and per block of points.
* The layout is checked before a point is read: field count, name length, datatype, ``count``, each field inside
  ``point_step``, the used fields not overlapping, ``row_step`` and the data length against ``height`` and ``width``.
  A message that fails is skipped and counted under a reason code; the run goes on.
* A point with a NaN or infinite coordinate is dropped and counted. A cloud with no point left writes no file.

Memory (the task has 16 GiB): a cloud being built holds 8 + 8 + 8 bytes of coordinates and 4 of intensity per point,
plus 6 of colour when the cloud has colour, in ``array`` objects that grow by about an eighth: at most 38 bytes a
point. The writer streams the file in 1 MiB blocks and finds the bounds block by block, so it copies nothing of the
cloud. The open clouds of all topics together never hold more than ``maxPointsPerCloud`` points (checked on every
message), so the worst case is ``maxPointsPerCloud * 38`` bytes, plus one message (64 MiB at most) and the
interpreter: 3.8 GB at the largest value the configuration accepts (100,000,000) and 0.8 GB at the default
(20,000,000).

Values that cannot be stored never fail the run: a point with a NaN or infinite coordinate is dropped and counted; an
intensity that is not finite is stored as 0 and one beyond float32 is clamped to the float32 range (both counted as
``intensityAdjusted``); a cloud whose coordinate span is not finite is skipped with ``coordinateRangeInvalid``. A run
that ends early (a cap, a refusal, a fault) writes ``index.json`` for the files it already stored, with
``"complete": false`` and the reason, so a partial run is described and never silent. The job role cannot delete, so
the files stay; the index tells a later step which run they belong to and that it did not finish.

Files: ``t<index>-<topic slug>/<ordinal>-<log time ns>.las`` and ``index.json``. A topic name is never a path: the
slug keeps letters, digits, ``_`` and ``-`` (40 characters) and the index makes it unique.
"""

import json
import math
import os
import re
import struct
from array import array
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple

import catalogExtract
import ros2Job

TYPE_POINT_CLOUD2 = "sensor_msgs/msg/PointCloud2"
_TYPE_ALIASES = {"sensor_msgs/PointCloud2": TYPE_POINT_CLOUD2}

# Reason codes of a skipped message.
REASON_TRUNCATED = "messageTruncated"
REASON_UNREADABLE = "messageUnreadable"
REASON_LAYOUT = "layoutInvalid"
REASON_NO_XYZ = "missingXyz"
REASON_DATA_LENGTH = "dataLengthMismatch"
REASON_POINTS_ABOVE_CAP = "pointsAboveCap"
REASON_EMPTY = "noFinitePoints"
REASON_COORDINATE_RANGE = "coordinateRangeInvalid"
FLOAT32_MAX = 3.4028234663852886e38

MAX_FIELDS = 64
FIELD_NAME_LIMIT = 64
FRAME_ID_LIMIT = 1024
MAX_POINT_STEP = 4096
MAX_TOPICS = 64
MAX_INTERVAL_SECONDS = 3600
BLOCK_POINTS = 65_536

# sensor_msgs/PointField datatypes: code -> (struct character, size).
DATATYPES = {1: ("b", 1), 2: ("B", 1), 3: ("h", 2), 4: ("H", 2), 5: ("i", 4), 6: ("I", 4), 7: ("f", 4), 8: ("d", 8)}
FLOAT_TYPES = (7, 8)

LAS_HEADER_SIZE = 227
LAS_DEFAULT_SCALE = 0.001
LAS_MAX_COORDINATE = 2 ** 31 - 1


class MessageSkipped(Exception):
    """One message is not decodable. ``reason`` is a reason code; no byte of the message is in it."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------------------------------------ the message


@dataclass(frozen=True)
class Field:
    name: str
    offset: int
    datatype: int
    count: int


@dataclass(frozen=True)
class CloudMessage:
    """A parsed PointCloud2: its geometry and where ``data`` lies in the message buffer. Nothing is copied."""

    height: int
    width: int
    fields: Tuple[Field, ...]
    big_endian: bool
    point_step: int
    row_step: int
    data_offset: int
    data_length: int


class _Cursor:
    """A CDR (XCDR1) reader: little or big endian by the encapsulation header, alignment counted from the byte after
    it. Every read is checked against the bytes that are there."""

    def __init__(self, buffer: Any):
        if len(buffer) < 4:
            raise MessageSkipped(REASON_TRUNCATED)
        representation = bytes(buffer[0:2])
        if representation == b"\x00\x01":
            self.endian = "<"
        elif representation == b"\x00\x00":
            self.endian = ">"
        else:
            raise MessageSkipped(REASON_UNREADABLE)
        self.buffer = buffer
        self.position = 4
        self.origin = 4

    def remaining(self) -> int:
        return len(self.buffer) - self.position

    def align(self, boundary: int) -> None:
        self.position += (-(self.position - self.origin)) % boundary

    def take(self, count: int) -> int:
        start = self.position
        if count < 0 or start + count > len(self.buffer):
            raise MessageSkipped(REASON_TRUNCATED)
        self.position = start + count
        return start

    def uint32(self) -> int:
        self.align(4)
        return struct.unpack_from(self.endian + "I", self.buffer, self.take(4))[0]

    def uint8(self) -> int:
        return self.buffer[self.take(1)]

    def string(self, limit: int) -> str:
        length = self.uint32()
        if length == 0 or length > limit + 1:
            raise MessageSkipped(REASON_UNREADABLE)
        start = self.take(length)
        return bytes(self.buffer[start:start + length - 1]).decode("utf-8", "replace")


def parse_message(buffer: Any) -> CloudMessage:
    """Reads the structure of one PointCloud2 from its CDR bytes. Raises ``MessageSkipped``."""
    cursor = _Cursor(buffer)
    cursor.uint32()                      # header.stamp.sec
    cursor.uint32()                      # header.stamp.nanosec
    cursor.string(FRAME_ID_LIMIT)        # header.frame_id
    height = cursor.uint32()
    width = cursor.uint32()
    count = cursor.uint32()
    # Each field is at least 4 + 1 + 4 (name) + 4 + 1 + 4 bytes; a count the bytes cannot hold is refused before a loop.
    if count > MAX_FIELDS or count * 13 > cursor.remaining():
        raise MessageSkipped(REASON_LAYOUT)
    fields: List[Field] = []
    for _ in range(count):
        name = cursor.string(FIELD_NAME_LIMIT)
        offset = cursor.uint32()
        datatype = cursor.uint8()
        field_count = cursor.uint32()
        fields.append(Field(name, offset, datatype, field_count))
    big_endian = cursor.uint8() != 0
    point_step = cursor.uint32()
    row_step = cursor.uint32()
    length = cursor.uint32()
    start = cursor.take(length)
    return CloudMessage(height, width, tuple(fields), big_endian, point_step, row_step, start, length)


def check_layout(message: CloudMessage, max_points: int) -> int:
    """The number of points the message declares, after every check the decoder relies on. Raises
    ``MessageSkipped``. No arithmetic here can overflow (Python integers), and nothing is allocated."""
    step = message.point_step
    if step < 1 or step > MAX_POINT_STEP:
        raise MessageSkipped(REASON_LAYOUT)
    points = message.height * message.width
    if message.height < 1 or message.width < 1:
        raise MessageSkipped(REASON_EMPTY)
    if points > max_points:
        raise MessageSkipped(REASON_POINTS_ABOVE_CAP)
    names = set()
    for item in message.fields:
        spec = DATATYPES.get(item.datatype)
        if spec is None or item.count < 1 or item.count > step or item.name in names:
            raise MessageSkipped(REASON_LAYOUT)
        names.add(item.name)
        if item.offset + spec[1] * item.count > step:
            raise MessageSkipped(REASON_LAYOUT)
    row_bytes = message.width * step
    if message.height > 1 and message.row_step < row_bytes:
        raise MessageSkipped(REASON_LAYOUT)
    last_row_start = (message.height - 1) * (message.row_step if message.height > 1 else 0)
    if last_row_start + row_bytes > message.data_length:
        raise MessageSkipped(REASON_DATA_LENGTH)
    return points


# ------------------------------------------------------------------------------------------------ decoding


@dataclass(frozen=True)
class Layout:
    """How to read the wanted fields of one point: a ``struct`` format that covers ``point_step`` bytes, and the slot of
    each wanted value in the unpacked tuple."""

    format: str
    x: int
    y: int
    z: int
    intensity: Optional[int]
    intensity_float: bool
    color: Optional[Tuple[str, int, int, int]]   # ("packed", slot, kind, 0) or ("split", r, g, b)
    size: int


def _field_map(message: CloudMessage) -> Dict[str, Field]:
    return {item.name: item for item in message.fields}


def build_layout(message: CloudMessage) -> Layout:
    """The wanted fields (x, y, z; ``intensity``; ``rgb``/``rgba`` packed or ``r``/``g``/``b``) as one struct format.
    Raises ``MessageSkipped``: ``missingXyz`` without three float coordinates, ``layoutInvalid`` for fields that
    overlap each other."""
    fields = _field_map(message)
    wanted: List[Tuple[str, Field]] = []
    for axis in ("x", "y", "z"):
        item = fields.get(axis)
        if item is None or item.datatype not in FLOAT_TYPES or item.count != 1:
            raise MessageSkipped(REASON_NO_XYZ)
        wanted.append((axis, item))
    intensity = fields.get("intensity")
    if intensity is not None and intensity.count == 1:
        wanted.append(("intensity", intensity))
    color_mode = None
    packed = fields.get("rgb") or fields.get("rgba")
    if packed is not None and packed.count == 1 and packed.datatype in (6, 7):
        wanted.append(("packed", packed))
        color_mode = "packed"
    elif all(name in fields and fields[name].datatype == 2 and fields[name].count == 1 for name in ("r", "g", "b")):
        for name in ("r", "g", "b"):
            wanted.append((name, fields[name]))
        color_mode = "split"
    wanted_sorted = sorted(wanted, key=lambda pair: pair[1].offset)
    parts = [">" if message.big_endian else "<"]
    position = 0
    slots: Dict[str, int] = {}
    for slot, (name, item) in enumerate(wanted_sorted):
        if item.offset < position:
            raise MessageSkipped(REASON_LAYOUT)
        if item.offset > position:
            parts.append(f"{item.offset - position}x")
        # A packed colour is read as raw bits whatever its declared type: a float32 holding 0x00RRGGBB is not a number.
        parts.append("I" if name == "packed" else DATATYPES[item.datatype][0])
        position = item.offset + DATATYPES[item.datatype][1]
        slots[name] = slot
    if position < message.point_step:
        parts.append(f"{message.point_step - position}x")
    fmt = "".join(parts)
    size = struct.calcsize(fmt)
    if size != message.point_step:
        raise MessageSkipped(REASON_LAYOUT)
    color = None
    if color_mode == "packed":
        color = ("packed", slots["packed"], packed.datatype, 0)
    elif color_mode == "split":
        color = ("split", slots["r"], slots["g"], slots["b"])
    return Layout(fmt, slots["x"], slots["y"], slots["z"], slots.get("intensity"),
                  intensity is not None and intensity.datatype in FLOAT_TYPES, color, size)


class Cloud:
    """The finite points of one output file: doubles for coordinates, floats for intensity, 16-bit colour."""

    def __init__(self) -> None:
        self.xyz = array("d")
        self.intensity = array("f")
        self.rgb = array("H")
        self.has_color = False
        self.dropped = 0
        self.adjusted = 0
        self.first_time: Optional[int] = None
        self.messages = 0

    def __len__(self) -> int:
        return len(self.intensity)


def _rgb16(layout: Layout, values: Tuple[Any, ...]) -> Tuple[int, int, int]:
    mode, a, b, c = layout.color  # type: ignore[misc]
    if mode == "split":
        return values[a] * 257, values[b] * 257, values[c] * 257
    raw = int(values[a]) & 0xFFFFFFFF
    return ((raw >> 16) & 255) * 257, ((raw >> 8) & 255) * 257, (raw & 255) * 257


def decode_into(cloud: Cloud, buffer: Any, message: CloudMessage, layout: Layout, deadline: Any) -> None:
    """Appends the finite points of one message to ``cloud``. The caller has run ``check_layout``."""
    step = message.point_step
    row_bytes = message.width * step
    view = memoryview(buffer)
    unpack = struct.Struct(layout.format).iter_unpack
    for row in range(message.height):
        deadline.check()
        start = message.data_offset + row * (message.row_step if message.height > 1 else 0)
        row_view = view[start:start + row_bytes]
        for block in range(0, row_bytes, BLOCK_POINTS * step):
            deadline.check()
            for values in unpack(row_view[block:block + BLOCK_POINTS * step]):
                x, y, z = values[layout.x], values[layout.y], values[layout.z]
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    cloud.dropped += 1
                    continue
                cloud.xyz.extend((x, y, z))
                value = float(values[layout.intensity]) if layout.intensity is not None else 0.0
                if not math.isfinite(value):
                    value = 0.0
                    cloud.adjusted += 1
                elif value > FLOAT32_MAX or value < -FLOAT32_MAX:
                    value = FLOAT32_MAX if value > 0 else -FLOAT32_MAX
                    cloud.adjusted += 1
                cloud.intensity.append(value)
                if layout.color is not None:
                    if not cloud.has_color:
                        # Colour first appears here: the points before it are black.
                        cloud.rgb.extend([0] * (3 * (len(cloud.intensity) - 1)))
                        cloud.has_color = True
                    cloud.rgb.extend(_rgb16(layout, values))
                elif cloud.has_color:
                    cloud.rgb.extend((0, 0, 0))
    cloud.messages += 1


# ------------------------------------------------------------------------------------------------ LAS


def _quantize(low: float, high: float) -> Tuple[float, float]:
    """``(scale, offset)`` so every coordinate in ``[low, high]`` fits a signed 32-bit integer."""
    scale = LAS_DEFAULT_SCALE
    span = high - low
    if span / scale > LAS_MAX_COORDINATE * 0.9:
        scale = span / (LAS_MAX_COORDINATE * 0.9)
    return scale, low


class CloudRejected(Exception):
    """A cloud that cannot be stored; ``reason`` is a reason code. The run skips it and goes on."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


BOUNDS_BLOCK = 1 << 20


def _bounds(cloud: Cloud, check: Optional[Any]) -> Tuple[Tuple[float, ...], Tuple[float, ...]]:
    """Lowest and highest coordinate per axis, a block of points at a time (no copy of the cloud)."""
    low = [math.inf] * 3
    high = [-math.inf] * 3
    count = len(cloud)
    for start in range(0, count, BOUNDS_BLOCK):
        if check is not None:
            check()
        block = cloud.xyz[start * 3:min(count, start + BOUNDS_BLOCK) * 3]
        for axis in range(3):
            part = block[axis::3]
            low[axis] = min(low[axis], min(part))
            high[axis] = max(high[axis], max(part))
    return tuple(low), tuple(high)


def write_las(path: str, cloud: Cloud, deadline: Optional[Any] = None) -> Dict[str, Any]:
    """Writes ``cloud`` as an uncompressed LAS 1.2 file (point format 0, or 2 with colour) and returns its facts.
    Deterministic: no date, so a rerun on the same bag writes the same bytes. ``deadline.check()`` runs per block of
    points. A cloud whose span is not finite raises ``CloudRejected``."""
    count = len(cloud)
    check = deadline.check if deadline is not None else None
    low, high = _bounds(cloud, check)
    if not all(math.isfinite(high[axis] - low[axis]) for axis in range(3)):
        raise CloudRejected(REASON_COORDINATE_RANGE)
    scales, offsets = zip(*(_quantize(low[i], high[i]) for i in range(3)))
    peak = max(cloud.intensity) if count else 0.0
    intensity_scale = 65535.0 if 0.0 < peak <= 1.0 else 1.0
    colour = cloud.has_color
    point_format = 2 if colour else 0
    record_length = 26 if colour else 20
    header = struct.pack(
        "<4sHHIHH8sBB32s32sHHHIIBHI5I3d3d6d",
        b"LASF", 0, 0, 0, 0, 0, b"\x00" * 8, 1, 2,
        b"VAMS ROS 2 PointCloud2".ljust(32, b"\x00"), b"VAMS Asset Data Catalog".ljust(32, b"\x00"),
        0, 0, LAS_HEADER_SIZE, LAS_HEADER_SIZE, 0, point_format, record_length, count,
        count, 0, 0, 0, 0,
        scales[0], scales[1], scales[2], offsets[0], offsets[1], offsets[2],
        high[0], low[0], high[1], low[1], high[2], low[2])
    assert len(header) == LAS_HEADER_SIZE
    record = struct.Struct("<iiiHBBbBH" + ("HHH" if colour else ""))
    with open(path, "wb") as handle:
        handle.write(header)
        buffer = bytearray()
        for index in range(count):
            if check is not None and index % 65_536 == 0:
                check()
            at = index * 3
            fields: List[int] = [round((cloud.xyz[at + axis] - offsets[axis]) / scales[axis]) for axis in range(3)]
            fields.append(min(65535, max(0, round(cloud.intensity[index] * intensity_scale))))
            fields.extend((0b00001001, 0, 0, 0, 0))
            if colour:
                fields.extend(cloud.rgb[index * 3:index * 3 + 3])
            buffer += record.pack(*fields)
            if len(buffer) >= 1 << 20:
                handle.write(buffer)
                buffer.clear()
        handle.write(buffer)
    return {"points": count, "pointFormat": point_format, "min": list(low), "max": list(high),
            "scale": list(scales), "dropped": cloud.dropped}


# ------------------------------------------------------------------------------------------------ the handler


def point_cloud_type(type_name: str) -> str:
    canonical = _TYPE_ALIASES.get(type_name, type_name)
    return canonical if canonical == TYPE_POINT_CLOUD2 else ""


def source_kind(key: str) -> str:
    lowered = key.lower()
    if lowered.endswith(".mcap"):
        return "mcap"
    if lowered.endswith(".db3"):
        return "db3"
    return ""


def topic_slug(topic: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", topic).strip("-")[:40]
    return slug or "topic"


def iter_messages(path: str, size: int, kind: str, deadline: Any) -> Iterator[Tuple[str, int, bytes]]:
    """``(topic, log time ns, message bytes)`` of each PointCloud2 message of the bag, in file order, with the
    catalog's record, chunk, channel, schema and topic bounds."""
    try:
        if kind == "mcap":
            yield from _mcap_messages(path, size, deadline)
        else:
            yield from _db3_messages(path, size, deadline)
    except catalogExtract._Skip as skip:
        raise ros2Job.JobRefused(skip.reason) from skip
    except (struct.error, ValueError, MemoryError, OverflowError) as error:
        raise ros2Job.JobRefused(catalogExtract.REASON_UNREADABLE) from error


def _mcap_messages(path: str, size: int, deadline: Any) -> Iterator[Tuple[str, int, bytes]]:
    skip = catalogExtract._Skip
    if size < 2 * len(catalogExtract.MCAP_MAGIC):
        raise skip(catalogExtract.REASON_TRUNCATED)
    schemas: Dict[int, str] = {}
    channels: Dict[int, Tuple[str, bool]] = {}
    schema_bytes = 0
    for count, (opcode, body) in enumerate(catalogExtract._McapFile(path, size).records(deadline)):
        if count % 256 == 0:
            deadline.check()
        if opcode == catalogExtract._MCAP_SCHEMA:
            if len(body) < 2:
                raise skip(catalogExtract.REASON_TRUNCATED)
            (schema_id,) = struct.unpack_from("<H", body, 0)
            name, position = catalogExtract._mcap_string(body, 2)
            _encoding, position = catalogExtract._mcap_string(body, position)
            if position + 4 > len(body):
                raise skip(catalogExtract.REASON_TRUNCATED)
            (data_length,) = struct.unpack_from("<I", body, position)
            if schema_id in schemas:
                continue
            schema_bytes += data_length
            if len(schemas) >= catalogExtract.MCAP_SCHEMA_COUNT_LIMIT \
                    or schema_bytes > catalogExtract.MCAP_SCHEMA_TOTAL_BYTES_LIMIT:
                raise skip(catalogExtract.REASON_UNREADABLE)
            schemas[schema_id] = name
        elif opcode == catalogExtract._MCAP_CHANNEL:
            if len(body) < 4:
                raise skip(catalogExtract.REASON_TRUNCATED)
            channel_id, schema_id = struct.unpack_from("<HH", body, 0)
            topic, _ = catalogExtract._mcap_string(body, 4)
            if channel_id not in channels:
                if len(channels) >= catalogExtract.MCAP_CHANNEL_LIMIT:
                    raise skip(catalogExtract.REASON_UNREADABLE)
                channels[channel_id] = (topic, bool(point_cloud_type(schemas.get(schema_id, ""))))
        elif opcode == catalogExtract._MCAP_MESSAGE:
            if len(body) < 22:
                raise skip(catalogExtract.REASON_TRUNCATED)
            channel_id, _sequence, log_time, _publish = struct.unpack_from("<HIQQ", body, 0)
            channel = channels.get(channel_id)
            if channel is None:
                raise skip(catalogExtract.REASON_UNREADABLE)
            if channel[1]:
                data = body[22:]
                deadline.charge(len(data))
                yield channel[0], log_time, data


def _db3_messages(path: str, size: int, deadline: Any) -> Iterator[Tuple[str, int, bytes]]:
    import catalogRosDb3
    import catalogSqlite
    try:
        with catalogSqlite.FilePageSource(path) as source:
            bag = catalogRosDb3.Db3Bag(source, size, deadline.check)
            wanted = {topic.id: topic.name for topic in bag.topics
                      if point_cloud_type(topic.type) and topic.serialization_format == "cdr"}
            if not wanted:
                return
            for count, (topic_id, timestamp, data) in enumerate(bag.messages(catalogRosDb3.MESSAGE_BYTES_LIMIT)):
                if count % 256 == 0:
                    deadline.check()
                name = wanted.get(topic_id)
                if name is not None:
                    deadline.charge(len(data))
                    yield name, timestamp, data
    except catalogSqlite.SqliteError as error:
        raise catalogExtract._db3_skip(error) from error


class _Guard:
    """The catalog's deadline object over the job's caps: wall clock from the job's deadline, message bytes from
    ``maxBytesPerRun``. Its cap errors are the job's, so the run ends ``capped`` with the cap's name."""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.left = int(ctx.caps["maxBytesPerRun"])

    def check(self) -> None:
        self.ctx.deadline.check()

    def charge(self, size: int) -> None:
        self.left -= size
        if self.left < 0:
            raise ros2Job.CapExceeded("maxBytesPerRun")


def _parameters(params: Any) -> Tuple[Optional[set], int]:
    if params is None:
        return None, 0
    if not isinstance(params, dict) or set(params) - {"topics", "intervalSeconds"}:
        raise ros2Job.JobRefused("paramsInvalid")
    topics = params.get("topics")
    if topics is not None:
        if (not isinstance(topics, list) or len(topics) > MAX_TOPICS
                or not all(isinstance(t, str) and 0 < len(t) <= 1024 for t in topics)):
            raise ros2Job.JobRefused("paramsInvalid")
        topics = set(topics)
    interval = params.get("intervalSeconds", 0)
    if isinstance(interval, bool) or not isinstance(interval, int) or not 0 <= interval <= MAX_INTERVAL_SECONDS:
        raise ros2Job.JobRefused("paramsInvalid")
    return topics, interval


class _Writer:
    """Turns clouds into output files, in order, with the clouds-per-run cap."""

    def __init__(self, ctx: Any, directory: str):
        self.ctx = ctx
        self.directory = directory
        self.topic_index: Dict[str, int] = {}
        self.ordinal: Dict[str, int] = {}
        self.files: List[Dict[str, Any]] = []
        self.points = 0
        self.dropped = 0
        self.adjusted = 0
        self.rejected: Dict[str, int] = {}

    def topic_dir(self, topic: str) -> str:
        if topic not in self.topic_index:
            self.topic_index[topic] = len(self.topic_index) + 1
        return f"t{self.topic_index[topic]:03d}-{topic_slug(topic)}"

    def write(self, topic: str, cloud: Cloud) -> None:
        self.dropped += cloud.dropped
        self.adjusted += cloud.adjusted
        if len(cloud) == 0:
            return
        if len(self.files) >= int(self.ctx.caps["maxCloudsPerRun"]):
            raise ros2Job.CapExceeded("maxCloudsPerRun")
        self.ordinal[topic] = self.ordinal.get(topic, 0) + 1
        name = f"{self.topic_dir(topic)}/{self.ordinal[topic]:06d}-{cloud.first_time}.las"
        path = os.path.join(self.directory, "cloud.las")
        try:
            facts = write_las(path, cloud, self.ctx.deadline)
        except CloudRejected as rejected:
            self.ordinal[topic] -= 1
            self.rejected[rejected.reason] = self.rejected.get(rejected.reason, 0) + 1
            if os.path.exists(path):
                os.remove(path)
            return
        try:
            self.ctx.put_output_file(name, path)
        finally:
            os.remove(path)
        self.points += facts["points"]
        self.files.append({"name": name, "topic": topic, "timeNs": cloud.first_time, "messages": cloud.messages,
                           **facts})


def _write_index(ctx: Any, directory: str, interval: int, writer: "_Writer", skipped: Dict[str, int],
                 complete: bool, reason: str) -> None:
    """``index.json`` of the files the run stored. ``complete`` is false for a run that ended early."""
    index = {"kind": "pointCloud", "run": ctx.request.run, "source": ctx.request.source_key,
             "intervalSeconds": interval, "complete": complete, "reason": reason, "files": writer.files,
             "skipped": skipped}
    index_path = os.path.join(directory, "index.json")
    with open(index_path, "w", encoding="utf-8") as handle:
        json.dump(index, handle, separators=(",", ":"))
    ctx.put_output_file("index.json", index_path)


def _write_partial_index(ctx: Any, directory: str, interval: int, writer_ref: List["_Writer"],
                         skipped: Dict[str, int], reason: str) -> None:
    """A run that ends early still describes the files it stored. The job role cannot delete, so they stay; the
    index says they belong to an unfinished run. A failure to write the index never hides the original error."""
    if not writer_ref or not writer_ref[0].files:
        return
    try:
        _write_index(ctx, directory, interval, writer_ref[0], {**skipped, **writer_ref[0].rejected}, False, reason)
    except Exception:  # noqa: BLE001 - the run's own error is the one that is reported
        pass


@ros2Job.register("pointCloud")
def handle(ctx: Any) -> Dict[str, Any]:
    """Runs one ``pointCloud`` job. Returns the stats the result records."""
    topics, interval = _parameters(ctx.request.params)
    kind = source_kind(ctx.request.source_key)
    if not kind:
        raise ros2Job.JobRefused("unsupportedSource")
    max_points = int(ctx.caps["maxPointsPerCloud"])
    directory = ros2Job.scratch_directory()
    skipped: Dict[str, int] = {}
    seen = 0
    writer_ref: List[_Writer] = []
    try:
        bag_path, size = ctx.download_source(directory)
        guard = _Guard(ctx)
        writer = _Writer(ctx, directory)
        writer_ref.append(writer)
        open_clouds: Dict[str, Cloud] = {}
        window_end: Dict[str, int] = {}

        def flush(only: Optional[str] = None) -> None:
            for topic in [only] if only is not None else list(open_clouds):
                cloud = open_clouds.pop(topic, None)
                window_end.pop(topic, None)
                if cloud is not None:
                    writer.write(topic, cloud)

        try:
            for topic, log_time, data in iter_messages(bag_path, size, kind, guard):
                if topics is not None and topic not in topics:
                    continue
                seen += 1
                try:
                    message = parse_message(data)
                    points = check_layout(message, max_points)
                    layout = build_layout(message)
                    if interval and open_clouds and (
                            (topic in open_clouds and log_time >= window_end[topic])
                            or sum(len(c) for c in open_clouds.values()) + points > max_points):
                        # The open clouds of every topic together stay within one cloud's cap, on every message.
                        flush()
                    cloud = Cloud() if not interval or topic not in open_clouds else open_clouds[topic]
                    if cloud.first_time is None:
                        cloud.first_time = log_time
                    decode_into(cloud, data, message, layout, guard)
                except MessageSkipped as skip:
                    skipped[skip.reason] = skipped.get(skip.reason, 0) + 1
                    continue
                if interval:
                    if topic not in open_clouds:
                        open_clouds[topic] = cloud
                        window_end[topic] = log_time + interval * 1_000_000_000
                else:
                    writer.write(topic, cloud)
            flush()
        finally:
            open_clouds.clear()
        skipped.update(writer.rejected)
        _write_index(ctx, directory, interval, writer, skipped, True, "")
        return {"messages": seen, "clouds": len(writer.files), "points": writer.points,
                "droppedNonFinite": writer.dropped, "intensityAdjusted": writer.adjusted, "skipped": skipped}
    except (ros2Job.CapExceeded, ros2Job.JobRefused) as ended:
        _write_partial_index(ctx, directory, interval, writer_ref, skipped, ended.code)
        raise
    except Exception:
        _write_partial_index(ctx, directory, interval, writer_ref, skipped, "handlerError")
        raise
    finally:
        ros2Job.remove_directory(directory)
