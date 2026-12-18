#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Shared moto world and real-payload generators for the extraction tests (Task 37)."""

import io
import json
import struct
from typing import Any, Dict, List, Optional, Tuple

import boto3
import pyarrow.parquet as pq

from sysdata_catalog_aws import create_versioned_bucket
from sysdata_catalog_harness import load_local

BUCKET = "vams-asset-bucket-test"
SH = "cd" * 32
ROOT = "a1/"
ROS2_DEF = "float64 x\nint32[] ids\nstring frame\nuint8[] image\n"
ROS1_DEF = "float64 x\nint32[] ids\nstring frame\n"
JSON_DEF = json.dumps({"type": "object", "properties": {"x": {"type": "number"}, "n": {"type": "integer"}}}).encode()


class SpyS3:
    """Wraps a client and records every call."""

    def __init__(self, client):
        self.client, self.calls = client, []

    def __getattr__(self, name):
        target = getattr(self.client, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self.calls.append((name, kwargs))
            return target(*args, **kwargs)
        return call

    def named(self, name):
        return [kwargs for called, kwargs in self.calls if called == name]


class ExtractWorld:
    def __init__(self, tmp_path):
        self.raw = create_versioned_bucket(BUCKET)
        self.s3 = SpyS3(self.raw)
        self.tmp = tmp_path
        self.extract = load_local("catalogExtract")
        self.keys = load_local("dataCatalogKeys")
        self.writes = load_local("catalogWrites")
        self.stamp = self.writes.catalog_stamp("db1", "a1", "u1", "exec-1")

    def put(self, relative_key: str, body: bytes, root: str = ROOT) -> str:
        return self.raw.put_object(Bucket=BUCKET, Key=self.keys.object_key(root, relative_key),
                                   Body=body)["VersionId"]

    def run(self, root: str = ROOT) -> Dict[str, Any]:
        return {"runId": "r1", "runKey": "k" * 12, "assetRoot": root, "bucketName": BUCKET, "executionId": "exec-1"}

    def item(self, relative_key: str, version_id: str, mode: str = "extract", tables=None, **extra):
        value = {"relativeFileKey": relative_key, "versionId": version_id, "mode": mode,
                 "tableNames": list(tables or []), "size": 0, "plannedRoute": "lambda",
                 "sourceKey": self.keys.source_key(relative_key)}
        value.update(extra)
        return value

    def extract_one(self, item, document, root: str = ROOT, limits=None):
        context = {"databaseId": "db1", "assetId": "a1", "schemaHash": SH}
        workdir = self.tmp / ("w" + str(len(self.s3.calls)))
        workdir.mkdir()
        return self.extract.extract_item(self.s3, item, self.run(root), self.stamp, str(workdir),
                                         limits or self.extract.LAMBDA_LIMITS, document=document, context=context)

    def part_keys(self, table: str, root: str = ROOT) -> List[str]:
        prefix = root + f"catalog/tables/{table}/" + "k" * 12 + "/"
        return sorted(o["Key"] for o in self.raw.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents") or [])

    def read_part(self, key: str):
        body = self.raw.get_object(Bucket=BUCKET, Key=key)["Body"].read()
        return pq.ParquetFile(io.BytesIO(body))


def table(name: str, fmt: str, columns: List[Tuple[str, str]], match: List[str], location: str = "data/",
          **extra) -> Dict[str, Any]:
    value = {"name": name, "source": "extract", "format": fmt, "location": location, "match": match,
             "columns": [{"name": n, "type": t} for n, t in columns]}
    value.update(extra)
    return value


def document(*tables) -> Dict[str, Any]:
    return {"schemaVersion": 1, "tables": list(tables)}


def cdr_message(x: float, ids: List[int], frame: str, image: bytes) -> bytes:
    body = bytearray(b"\x00\x01\x00\x00")

    def align(size):
        while (len(body) - 4) % size:
            body.append(0)
    align(8)
    body += struct.pack("<d", x)
    align(4)
    body += struct.pack("<I", len(ids)) + b"".join(struct.pack("<i", i) for i in ids)
    encoded = frame.encode() + b"\x00"
    align(4)
    body += struct.pack("<I", len(encoded)) + encoded
    align(4)
    body += struct.pack("<I", len(image)) + image
    return bytes(body)


def ros1_message(x: float, ids: List[int], frame: str) -> bytes:
    return (struct.pack("<d", x) + struct.pack("<I", len(ids)) + b"".join(struct.pack("<i", i) for i in ids)
            + struct.pack("<I", len(frame)) + frame.encode())


def protobuf_message(x: float) -> Tuple[bytes, bytes]:
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    from sysdata_catalog_fixtures import protobuf_schema
    data = protobuf_schema()
    pool = descriptor_pool.DescriptorPool()
    for item in descriptor_pb2.FileDescriptorSet.FromString(data).file:
        pool.Add(item)
    cls = message_factory.GetMessageClass(pool.FindMessageTypeByName("vams.test.Imu"))
    message = cls(x=x, ids=[1, 2], blob=b"\x01\x02\x03")
    message.inner.flag = True
    return data, message.SerializeToString()


def real_mcap(channels: List[Tuple[str, str, str, bytes, List[Tuple[int, bytes]]]], chunked: bool = True,
              compression: str = "zstd") -> bytes:
    """An MCAP file whose channels carry the given ``(log_time, payload)`` messages."""
    from mcap.writer import CompressionType, Writer
    sink = io.BytesIO()
    writer = Writer(sink, compression={"zstd": CompressionType.ZSTD, "lz4": CompressionType.LZ4,
                                       "": CompressionType.NONE}[compression], use_chunking=chunked)
    writer.start(profile="", library="vams-test")
    for topic, schema_name, encoding, data, messages in channels:
        schema_id = writer.register_schema(name=schema_name, encoding=encoding, data=data) if encoding else 0
        message_encoding = {"ros2msg": "cdr", "ros1msg": "ros1", "protobuf": "protobuf",
                            "jsonschema": "json"}.get(encoding, "opaque")
        channel = writer.register_channel(topic=topic, message_encoding=message_encoding, schema_id=schema_id)
        for sequence, (log_time, payload) in enumerate(messages):
            writer.add_message(channel_id=channel, log_time=log_time, data=payload, publish_time=log_time + 1,
                               sequence=sequence)
    writer.finish()
    return sink.getvalue()


def real_bag(topic: str = "/imu", messages: Optional[List[bytes]] = None) -> bytes:
    import os
    import tempfile
    from rosbags.rosbag1 import Writer
    messages = messages if messages is not None else [ros1_message(1.5, [1], "f")]
    handle, path = tempfile.mkstemp(suffix=".bag")
    os.close(handle)
    os.unlink(path)
    try:
        with Writer(path) as writer:
            connection = writer.add_connection(topic, "pkg/msg/Imu", msgdef=ROS1_DEF, md5sum="0" * 32)
            for index, payload in enumerate(messages):
                writer.write(connection, 1_000_000_000 * (index + 1), payload)
        with open(path, "rb") as stream:
            return stream.read()
    finally:
        if os.path.exists(path):
            os.unlink(path)
