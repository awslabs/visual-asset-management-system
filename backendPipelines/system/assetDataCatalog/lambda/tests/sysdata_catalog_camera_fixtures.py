#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Generators of camera messages (hand-written CDR, independent of the parser under test, and the ``rosbags``
serialiser as a second producer), images, and bags that hold them. Every byte is our own generated output."""

import io
import struct
import zlib
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

from sysdata_catalog_db3_fixtures import db3_bytes, mcap_of

SECOND = 1_000_000_000
IMAGE = "sensor_msgs/msg/Image"
COMPRESSED = "sensor_msgs/msg/CompressedImage"


def _align(buffer: bytearray, boundary: int, origin: int = 4) -> None:
    buffer.extend(b"\x00" * ((-(len(buffer) - origin)) % boundary))


def _string(buffer: bytearray, text: str, endian: str = "<") -> None:
    _align(buffer, 4)
    raw = text.encode("utf-8") + b"\x00"
    buffer.extend(struct.pack(endian + "I", len(raw)) + raw)


def _header(buffer: bytearray, frame_id: str, endian: str) -> None:
    _align(buffer, 4)
    buffer.extend(struct.pack(endian + "iI", 1, 2))
    _string(buffer, frame_id, endian)


def image_message(width: int, height: int, encoding: str, data: bytes, step: Optional[int] = None,
                  big_endian: bool = False, frame_id: str = "cam", declared_length: Optional[int] = None) -> bytes:
    """A ``sensor_msgs/msg/Image`` as CDR. ``declared_length`` overrides the length the sequence states."""
    endian = ">" if big_endian else "<"
    buffer = bytearray(b"\x00\x00\x00\x00" if big_endian else b"\x00\x01\x00\x00")
    _header(buffer, frame_id, endian)
    _align(buffer, 4)
    buffer.extend(struct.pack(endian + "II", height, width))
    _string(buffer, encoding, endian)
    buffer.extend(struct.pack("B", 1 if big_endian else 0))
    _align(buffer, 4)
    row_step = (len(data) // height if height else 0) if step is None else step
    buffer.extend(struct.pack(endian + "I", row_step))
    _align(buffer, 4)
    buffer.extend(struct.pack(endian + "I", len(data) if declared_length is None else declared_length))
    buffer.extend(data)
    return bytes(buffer)


def compressed_message(image_format: str, data: bytes, frame_id: str = "cam") -> bytes:
    buffer = bytearray(b"\x00\x01\x00\x00")
    _header(buffer, frame_id, "<")
    _string(buffer, image_format)
    _align(buffer, 4)
    buffer.extend(struct.pack("<I", len(data)))
    buffer.extend(data)
    return bytes(buffer)


def rosbags_image(width: int, height: int, encoding: str, data: bytes, step: int) -> bytes:
    """The same message from the rosbags serialiser (a second producer of the layout)."""
    from sysdata_catalog_db3_fixtures import typestore
    types = typestore().types
    header = types["std_msgs/msg/Header"](stamp=types["builtin_interfaces/msg/Time"](sec=1, nanosec=2),
                                          frame_id="cam")
    message = types[IMAGE](header=header, height=height, width=width, encoding=encoding, is_bigendian=0, step=step,
                           data=np.frombuffer(data, dtype=np.uint8))
    return bytes(typestore().serialize_cdr(message, IMAGE))


def png_bytes(array: np.ndarray, mode: Optional[str] = None) -> bytes:
    sink = io.BytesIO()
    Image.fromarray(array, mode).save(sink, "PNG")
    return sink.getvalue()


def jpeg_bytes(array: np.ndarray) -> bytes:
    sink = io.BytesIO()
    Image.fromarray(array).save(sink, "JPEG", quality=90)
    return sink.getvalue()


def png_with_declared_size(width: int, height: int) -> bytes:
    """A tiny valid-looking PNG that declares ``width`` x ``height`` 1-bit pixels: the pixel data is a short zlib
    stream of zeros (a decompression bomb the size of a few hundred bytes)."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    rows = zlib.compress(b"\x00" * 4096, 9)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0))
            + chunk(b"IDAT", rows) + chunk(b"IEND", b""))


def gradient_rgb(width: int, height: int) -> np.ndarray:
    x = np.arange(width, dtype=np.uint16)[None, :].repeat(height, 0)
    y = np.arange(height, dtype=np.uint16)[:, None].repeat(width, 1)
    return np.stack([(x * 7 + 1) % 256, (y * 5 + 2) % 256, (x + y + 3) % 256], axis=-1).astype(np.uint8)


def recording(topics: List[Tuple[str, str, List[Tuple[int, bytes]]]]):
    return topics


def db3_of(topics) -> bytes:
    return db3_bytes(topics)


def mcap_bag(topics) -> bytes:
    return mcap_of(topics)
