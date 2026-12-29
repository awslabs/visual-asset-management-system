#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A fake S3 client that serves ``Range`` and ``VersionId`` reads from a sparse object generated lazily (a
multi-GiB object that is never held in memory), with scripted faults, and a sparse MCAP file built from it."""

import bisect
import re
import struct
from typing import Any, Callable, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

MAGIC = b"\x89MCAP0\r\n"
MIB = 1024 * 1024
GIB = 1024 * MIB


class SparseObject:
    """Segments of ``(length, payload or None)``; ``None`` reads as zeros. ``read`` builds only the bytes asked for."""

    def __init__(self, segments: List[Tuple[int, Optional[bytes]]]):
        self.segments = segments
        self.starts, total = [], 0
        for length, payload in segments:
            assert payload is None or len(payload) == length
            self.starts.append(total)
            total += length
        self.size = total
        self.generated = 0

    def read(self, offset: int, length: int) -> bytes:
        end = min(offset + length, self.size)
        pieces, position = [], offset
        index = bisect.bisect_right(self.starts, position) - 1
        while position < end:
            seg_len, payload = self.segments[index]
            seg_start = self.starts[index]
            take = min(end, seg_start + seg_len) - position
            pieces.append(payload[position - seg_start:position - seg_start + take] if payload is not None
                          else bytes(take))
            self.generated += take
            position += take
            index += 1
        return b"".join(pieces)


class BytesObject(SparseObject):
    def __init__(self, data: bytes):
        super().__init__([(len(data), data)])


class Body:
    def __init__(self, data: bytes, fail: bool = False):
        self.data, self.fail, self.closed = data, fail, False

    def read(self, count: int = -1) -> bytes:
        if self.fail:
            raise ConnectionResetError("reset")
        return self.data if count is None or count < 0 else self.data[:count]

    def close(self):
        self.closed = True


def client_error(code: str, status: int = 400, operation: str = "GetObject") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}, "ResponseMetadata": {"HTTPStatusCode": status}},
                       operation)


class FakeRangeS3:
    """``head_object`` and ``get_object`` of one pinned object. ``script`` maps a get call number (from 1) to a fault:
    ``("error", code, status)``, ``("short", bytes_returned)``, ``("reset",)``, ``("version", id)``, ``("etag", value)``,
    ``("total", n)``, ``("span", first)``. A call with an argument other than Bucket, Key, VersionId and Range fails."""

    def __init__(self, obj: SparseObject, version: str = "v1", etag: str = '"e1"',
                 script: Optional[Dict[int, Tuple[Any, ...]]] = None, always: Optional[Tuple[Any, ...]] = None,
                 on_call: Optional[Callable[[int], None]] = None, track_bodies: bool = True):
        self.obj, self.version, self.etag = obj, version, etag
        self.script, self.always, self.on_call = script or {}, always, on_call
        self.gets: List[Dict[str, Any]] = []
        self.heads: List[Dict[str, Any]] = []
        self.bodies: List[Body] = []
        self.track_bodies = track_bodies

    def head_object(self, **kwargs):
        self.heads.append(kwargs)
        return {"ContentLength": self.obj.size, "ETag": self.etag, "VersionId": self.version}

    def put_object(self, **kwargs):
        body = kwargs["Body"]
        if not isinstance(body, (bytes, bytearray)):
            body.read()
        return {"VersionId": "pv"}

    def get_object(self, **kwargs):
        assert set(kwargs) <= {"Bucket", "Key", "VersionId", "Range"}, kwargs
        self.gets.append(kwargs)
        number = len(self.gets)
        if self.on_call:
            self.on_call(number)
        fault = self.script.get(number) or self.always
        if fault and fault[0] == "error":
            raise client_error(fault[1], fault[2] if len(fault) > 2 else 400)
        match = re.fullmatch(r"bytes=([0-9]+)-([0-9]+)", kwargs["Range"])
        assert match, kwargs["Range"]
        first, last = int(match.group(1)), int(match.group(2))
        if first >= self.obj.size:
            raise client_error("InvalidRange", 416)
        last = min(last, self.obj.size - 1)
        data = self.obj.read(first, last - first + 1)
        response = {"Body": Body(data), "ETag": self.etag, "VersionId": self.version,
                    "ContentRange": f"bytes {first}-{last}/{self.obj.size}", "ContentLength": len(data)}
        if fault:
            kind = fault[0]
            if kind == "short":
                response["Body"] = Body(data[:fault[1]])
            elif kind == "reset":
                response["Body"] = Body(data, fail=True)
            elif kind == "version":
                response["VersionId"] = fault[1]
            elif kind == "no_version":
                response.pop("VersionId")
            elif kind == "no_range":
                response.pop("ContentRange")
            elif kind == "etag":
                response["ETag"] = fault[1]
            elif kind == "total":
                response["ContentRange"] = f"bytes {first}-{last}/{fault[1]}"
            elif kind == "span":
                response["ContentRange"] = f"bytes {fault[1]}-{last}/{self.obj.size}"
        if self.track_bodies:
            self.bodies.append(response["Body"])
        return response


# ---------------------------------------------------------------------------------------------------------------
# A sparse MCAP file: real records around filler records of an unknown opcode (the reader skips them).
# ---------------------------------------------------------------------------------------------------------------

def _string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<I", len(raw)) + raw


def record(opcode: int, body: bytes) -> bytes:
    return struct.pack("<BQ", opcode, len(body)) + body


def cdr_int(value: int) -> bytes:
    return b"\x00\x01\x00\x00" + struct.pack("<i", value)


def mcap_head(definition: bytes = b"int32 n\n", topic: str = "/t", schema_name: str = "pkg/Msg") -> bytes:
    schema = struct.pack("<H", 1) + _string(schema_name) + _string("ros2msg") + struct.pack("<I", len(definition)) \
        + definition
    channel = struct.pack("<HH", 1, 1) + _string(topic) + _string("cdr") + struct.pack("<I", 0)
    return MAGIC + record(0x01, _string("") + _string("vams-test")) + record(0x03, schema) + record(0x04, channel)


def mcap_message(sequence: int, log_time: int, data: bytes) -> bytes:
    return record(0x05, struct.pack("<HIQQ", 1, sequence, log_time, log_time) + data)


def mcap_tail() -> bytes:
    return record(0x02, struct.pack("<QQI", 0, 0, 0)) + MAGIC


def mcap_summary_tail(summary_start: int, definition: bytes = b"int32 n\n", topic: str = "/t",
                      schema_name: str = "pkg/Msg") -> bytes:
    """DataEnd, a summary section with the schema and the channel, and a footer whose ``summary_start`` is the
    absolute offset of that section, as every MCAP writer produces it. ``summary_start`` is where this byte string
    begins in the object plus the DataEnd record."""
    schema = struct.pack("<H", 1) + _string(schema_name) + _string("ros2msg") + struct.pack("<I", len(definition)) \
        + definition
    channel = struct.pack("<HH", 1, 1) + _string(topic) + _string("cdr") + struct.pack("<I", 0)
    data_end = record(0x0F, struct.pack("<I", 0))
    summary = record(0x03, schema) + record(0x04, channel)
    return data_end + summary + record(0x02, struct.pack("<QQI", summary_start + len(data_end), 0, 0)) + MAGIC


def sparse_mcap(messages_before: int, messages_after: int, filler_bytes: int, filler_record_bytes: int = 32 * MIB,
                opcode: int = 0x90, summary: bool = False) -> SparseObject:
    """``messages_before`` messages, filler records of ``filler_record_bytes`` summing to about ``filler_bytes``, then
    ``messages_after`` messages and the footer."""
    segments: List[Tuple[int, Optional[bytes]]] = []
    head = mcap_head() + b"".join(mcap_message(i, 1000 + i, cdr_int(i)) for i in range(messages_before))
    segments.append((len(head), head))
    remaining = filler_bytes
    while remaining > 0:
        body = min(filler_record_bytes, remaining)
        header = struct.pack("<BQ", opcode, body)
        segments.append((len(header), header))
        segments.append((body, None))
        remaining -= body + len(header)
    messages = b"".join(mcap_message(messages_before + i, 5000 + i, cdr_int(messages_before + i))
                        for i in range(messages_after))
    if summary:
        start = sum(length for length, _ in segments) + len(messages)
        tail = messages + mcap_summary_tail(start)
    else:
        tail = messages + mcap_tail()
    segments.append((len(tail), tail))
    return SparseObject(segments)
