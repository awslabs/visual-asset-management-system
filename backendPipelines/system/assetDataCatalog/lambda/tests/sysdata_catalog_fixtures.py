#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""In-test generators of real files for the catalog inference tests: Parquet (pyarrow), CSV and JSON Lines text,
MCAP (the ``mcap`` writers with ``ros2msg``, ``ros1msg``, ``protobuf``, ``jsonschema`` and an unknown encoding) and
a ROS 1 bag (the ``rosbags`` writer). Nothing is read from disk: each generator returns bytes, and ``FakeAsset``
serves them through the two readers ``infer_schema`` takes while counting every call."""

import io
import json
import os
import tempfile
from typing import Dict, List, Optional, Tuple

from sysdata_catalog_harness import load_local


class FakeAsset:
    """Objects keyed by canonical relative key. ``files`` is the listing ``infer_schema`` takes; ``read_range`` and
    ``read_object`` read the bytes and record every call."""

    def __init__(self, inference_module=None):
        self.objects: Dict[str, bytes] = {}
        self.range_calls: List[Tuple[str, int, int]] = []
        self.object_calls: List[Tuple[str, int]] = []
        self._inference = inference_module or load_local("catalogInference")

    def put(self, relative_key: str, data: bytes, size: Optional[int] = None):
        self.objects[relative_key] = data
        return self

    @property
    def files(self):
        listed = self._inference.ListedFile
        return [listed(key, "v1", len(data), None) for key, data in sorted(self.objects.items())]

    def read_range(self, listed, start, end):
        self.range_calls.append((listed.relative_key, start, end))
        return self.objects[listed.relative_key][max(0, start):max(0, end)]

    def read_object(self, listed, max_bytes):
        self.object_calls.append((listed.relative_key, max_bytes))
        return self.objects[listed.relative_key][:max_bytes]

    def infer(self):
        return self._inference.infer_schema(self.files, self.read_range, self.read_object)

    def keys_read(self):
        return {key for key, _, _ in self.range_calls} | {key for key, _ in self.object_calls}


def parquet_bytes(columns: Dict[str, "object"], rows: int = 3) -> bytes:
    """A Parquet file. ``columns`` maps a name to a pyarrow type or to a ``(type, values)`` pair."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    arrays, names = [], []
    for name, spec in columns.items():
        arrow_type, values = spec if isinstance(spec, tuple) else (spec, None)
        if values is None:
            values = [None] * rows
        arrays.append(pa.array(values, type=arrow_type))
        names.append(name)
    sink = io.BytesIO()
    pq.write_table(pa.Table.from_arrays(arrays, names=names), sink)
    return sink.getvalue()


def csv_bytes(header: List[str], rows: List[List[str]], newline: str = "\n", bom: bool = False) -> bytes:
    import csv
    sink = io.StringIO(newline="")
    writer = csv.writer(sink, lineterminator=newline)
    writer.writerow(header)
    writer.writerows(rows)
    return (("\ufeff" if bom else "") + sink.getvalue()).encode("utf-8")


def jsonl_bytes(objects: List[object]) -> bytes:
    return ("\n".join(json.dumps(item) for item in objects) + "\n").encode("utf-8")


ROS2_IMU = "std_msgs/Header header\nfloat64 x\nfloat64[9] covariance\nuint8[] image\nstring frame\n" \
           "================================================================================\n" \
           "MSG: std_msgs/Header\nint32 sec\nuint32 nanosec\nstring frame_id\n"


def mcap_bytes(topics: List[Tuple[str, str, str, bytes]], chunked: bool = True, summary: bool = True,
               compression: str = "zstd") -> bytes:
    """An MCAP file with one channel per ``(topic, schema name, schema encoding, schema data)``; each channel
    gets two opaque messages (the inference never decodes message bytes)."""
    from mcap.writer import CompressionType, IndexType, Writer
    sink = io.BytesIO()
    writer = Writer(sink, compression={"zstd": CompressionType.ZSTD, "lz4": CompressionType.LZ4,
                                       "": CompressionType.NONE}[compression], use_chunking=chunked,
                    use_summary_offsets=summary, index_types=IndexType.ALL if summary else IndexType.NONE,
                    use_statistics=summary, repeat_channels=summary, repeat_schemas=summary)
    writer.start(profile="", library="vams-test")
    channels = []
    for topic, schema_name, encoding, data in topics:
        schema_id = writer.register_schema(name=schema_name, encoding=encoding, data=data) if encoding else 0
        message_encoding = {"ros2msg": "cdr", "ros1msg": "ros1", "protobuf": "protobuf",
                            "jsonschema": "json"}.get(encoding, "opaque")
        channels.append(writer.register_channel(topic=topic, message_encoding=message_encoding,
                                                schema_id=schema_id))
    for channel in channels:
        for index in range(2):
            writer.add_message(channel_id=channel, log_time=1000 + index, data=b"\x00" * 16,
                               publish_time=1000 + index)
    writer.finish()
    return sink.getvalue()


def protobuf_schema(full_name: str = "vams.test.Imu") -> bytes:
    """A serialized ``FileDescriptorSet`` for ``vams.test.Imu`` with a double ``x``, a repeated int32, a bytes
    field and a nested message."""
    from google.protobuf import descriptor_pb2
    package, _, name = full_name.rpartition(".")
    descriptor_set = descriptor_pb2.FileDescriptorSet()
    item = descriptor_set.file.add()
    item.name = "imu.proto"
    item.package = package
    item.syntax = "proto3"
    inner = item.message_type.add()
    inner.name = "Inner"
    inner.field.add(name="flag", number=1, type=8, label=1)
    message = item.message_type.add()
    message.name = name
    message.field.add(name="x", number=1, type=1, label=1)
    message.field.add(name="ids", number=2, type=5, label=3)
    message.field.add(name="blob", number=3, type=12, label=1)
    message.field.add(name="inner", number=4, type=11, label=1, type_name=f".{package}.Inner")
    return descriptor_set.SerializeToString()


JSON_SCHEMA = json.dumps({"type": "object", "properties": {"x": {"type": "number"}, "n": {"type": "integer"},
                                                           "tags": {"type": "array", "items": {"type": "string"}}}}
                         ).encode("utf-8")


def all_encodings_mcap() -> bytes:
    return mcap_bytes([
        ("/ros2", "pkg/msg/Imu", "ros2msg", ROS2_IMU.encode("utf-8")),
        ("/ros1", "pkg/Imu", "ros1msg", b"float64 x\nint32[] ids\n"),
        ("/proto", "vams.test.Imu", "protobuf", protobuf_schema()),
        ("/json", "Imu", "jsonschema", JSON_SCHEMA),
        ("/opaque", "Blob", "flatbuffer", b"\x00\x01"),
    ])


def bag_bytes(topics: Optional[List[Tuple[str, str, str]]] = None) -> bytes:
    """A ROS 1 bag written by ``rosbags``: ``(topic, msgtype, msgdef)`` connections, one message each."""
    from rosbags.rosbag1 import Writer
    topics = topics or [("/imu", "pkg/msg/Imu", "float64 x\nint32 n\n")]
    handle, path = tempfile.mkstemp(suffix=".bag")
    os.close(handle)
    os.unlink(path)
    try:
        with Writer(path) as writer:
            for topic, msgtype, msgdef in topics:
                connection = writer.add_connection(topic, msgtype, msgdef=msgdef, md5sum="0" * 32)
                writer.write(connection, 1000, b"\x00" * 12)
        with open(path, "rb") as stream:
            return stream.read()
    finally:
        if os.path.exists(path):
            os.unlink(path)
