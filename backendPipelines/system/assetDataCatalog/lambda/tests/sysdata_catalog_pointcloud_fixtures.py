#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""PointCloud2 messages for the point-cloud tests, serialised by the ``rosbags`` typestore (an independent CDR writer)
and by a small hand-written writer for the cases the typestore will not produce (a lying count or length).

Every value is generated in the test; no recording, no downloaded sample."""

import struct
from typing import List, Optional, Sequence, Tuple

import numpy as np

from sysdata_catalog_db3_fixtures import typestore

INT8, UINT8, INT16, UINT16, INT32, UINT32, FLOAT32, FLOAT64 = 1, 2, 3, 4, 5, 6, 7, 8
TYPE = "sensor_msgs/msg/PointCloud2"

# (name, offset, datatype, count)
XYZ_F32 = [("x", 0, FLOAT32, 1), ("y", 4, FLOAT32, 1), ("z", 8, FLOAT32, 1)]


def cloud_cdr(fields: Sequence[Tuple[str, int, int, int]], data: bytes, height: int = 1, width: Optional[int] = None,
              point_step: int = 12, row_step: Optional[int] = None, big_endian_data: bool = False,
              little_endian_cdr: bool = True) -> bytes:
    types = typestore().types
    width = width if width is not None else len(data) // point_step // height
    header = types["std_msgs/msg/Header"](stamp=types["builtin_interfaces/msg/Time"](sec=3, nanosec=4), frame_id="lidar")
    point_field = types["sensor_msgs/msg/PointField"]
    message = types[TYPE](
        header=header, height=height, width=width,
        fields=[point_field(name=n, offset=o, datatype=d, count=c) for n, o, d, c in fields],
        is_bigendian=big_endian_data, point_step=point_step,
        row_step=row_step if row_step is not None else width * point_step,
        data=np.frombuffer(data, dtype=np.uint8), is_dense=False)
    return bytes(typestore().serialize_cdr(message, TYPE, little_endian=little_endian_cdr))


def xyz_f32(points: Sequence[Tuple[float, float, float]], endian: str = "<") -> bytes:
    return b"".join(struct.pack(endian + "fff", *p) for p in points)


def handwritten_cdr(height: int, width: int, fields: Sequence[Tuple[str, int, int, int]], point_step: int,
                    row_step: int, data_length_claim: int, data: bytes = b"", field_count_claim: Optional[int] = None,
                    big_endian_data: bool = False) -> bytes:
    """A little-endian PointCloud2 whose numbers are exactly as given, however inconsistent."""
    out = bytearray(b"\x00\x01\x00\x00")

    def align(n):
        out.extend(b"\x00" * ((-(len(out) - 4)) % n))

    def u32(v):
        align(4)
        out.extend(struct.pack("<I", v & 0xFFFFFFFF))

    def string(s):
        raw = s.encode() + b"\x00"
        u32(len(raw))
        out.extend(raw)

    u32(1)
    u32(2)
    string("f")
    u32(height)
    u32(width)
    u32(len(fields) if field_count_claim is None else field_count_claim)
    for name, offset, datatype, count in fields:
        string(name)
        u32(offset)
        out.append(datatype)
        u32(count)
    out.append(1 if big_endian_data else 0)
    u32(point_step)
    u32(row_step)
    u32(data_length_claim)
    out.extend(data)
    out.append(0)
    return bytes(out)


def las_read(blob: bytes) -> dict:
    """An independent minimal LAS 1.x reader for the tests: the header facts and every point record."""
    signature = blob[0:4]
    assert signature == b"LASF"
    major, minor = blob[24], blob[25]
    header_size, offset_to_points = struct.unpack_from("<HI", blob, 94)
    point_format, record_length = blob[104], struct.unpack_from("<H", blob, 105)[0]
    count = struct.unpack_from("<I", blob, 107)[0]
    scale = struct.unpack_from("<3d", blob, 131)
    offset = struct.unpack_from("<3d", blob, 155)
    maxx, minx, maxy, miny, maxz, minz = struct.unpack_from("<6d", blob, 179)
    points: List[tuple] = []
    for i in range(count):
        base = offset_to_points + i * record_length
        x, y, z, intensity = struct.unpack_from("<iiiH", blob, base)
        rgb = struct.unpack_from("<3H", blob, base + 20) if point_format == 2 else None
        points.append((x * scale[0] + offset[0], y * scale[1] + offset[1], z * scale[2] + offset[2], intensity, rgb))
    return {"version": (major, minor), "header_size": header_size, "format": point_format, "count": count,
            "record_length": record_length, "scale": scale, "offset": offset,
            "bounds": ((minx, maxx), (miny, maxy), (minz, maxz)), "points": points, "size": len(blob),
            "expected_size": offset_to_points + count * record_length}
