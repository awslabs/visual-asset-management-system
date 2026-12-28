# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bounded readers of the two ROS 2 camera messages, ``sensor_msgs/msg/Image`` and ``CompressedImage``, from their
CDR bytes. They read the header fields and locate the pixel (or compressed) bytes inside the message; they copy
nothing and never allocate from a length the message states: every length is checked against the bytes that are
there before it is used. A message that does not parse raises ``CameraMessageError`` with a reason code, never
carrying a byte of the message.

Layout (CDR, XCDR1, little or big endian by the encapsulation header, alignment counted from the byte after it)::

    Image:           header{stamp{sec int32, nanosec uint32}, frame_id string}, height uint32, width uint32,
                     encoding string, is_bigendian uint8, step uint32, data sequence<uint8>
    CompressedImage: header, format string, data sequence<uint8>
"""

import struct
from dataclasses import dataclass

REASON_MESSAGE_UNREADABLE = "messageUnreadable"
REASON_MESSAGE_TRUNCATED = "messageTruncated"

TYPE_IMAGE = "sensor_msgs/msg/Image"
TYPE_COMPRESSED_IMAGE = "sensor_msgs/msg/CompressedImage"
# The ROS 1 style spelling some MCAP writers keep for ROS 2 topics.
_TYPE_ALIASES = {"sensor_msgs/Image": TYPE_IMAGE, "sensor_msgs/CompressedImage": TYPE_COMPRESSED_IMAGE}

FRAME_ID_LIMIT = 1024
ENCODING_LIMIT = 128


class CameraMessageError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ImageMessage:
    """A raw image: its geometry and where its ``data`` lies in the message buffer."""
    height: int
    width: int
    encoding: str
    big_endian: bool
    step: int
    data_offset: int
    data_length: int


@dataclass(frozen=True)
class CompressedImageMessage:
    format: str
    data_offset: int
    data_length: int


def camera_type(type_name: str) -> str:
    """The canonical camera message type for a topic's type name, or ``""`` when it is not a camera type."""
    canonical = _TYPE_ALIASES.get(type_name, type_name)
    return canonical if canonical in (TYPE_IMAGE, TYPE_COMPRESSED_IMAGE) else ""


class _Cursor:
    def __init__(self, buffer):
        if len(buffer) < 4:
            raise CameraMessageError(REASON_MESSAGE_TRUNCATED)
        representation = bytes(buffer[0:2])
        if representation == b"\x00\x01":
            self.endian = "<"
        elif representation == b"\x00\x00":
            self.endian = ">"
        else:
            raise CameraMessageError(REASON_MESSAGE_UNREADABLE)
        self.buffer = buffer
        self.position = 4
        self.origin = 4

    def align(self, boundary: int) -> None:
        self.position += (-(self.position - self.origin)) % boundary

    def take(self, count: int) -> int:
        start = self.position
        if count < 0 or start + count > len(self.buffer):
            raise CameraMessageError(REASON_MESSAGE_TRUNCATED)
        self.position = start + count
        return start

    def uint32(self) -> int:
        self.align(4)
        start = self.take(4)
        return struct.unpack_from(self.endian + "I", self.buffer, start)[0]

    def uint8(self) -> int:
        return self.buffer[self.take(1)]

    def string(self, limit: int) -> str:
        length = self.uint32()
        if length == 0 or length > limit + 1:
            raise CameraMessageError(REASON_MESSAGE_UNREADABLE)
        start = self.take(length)
        raw = bytes(self.buffer[start:start + length - 1])
        return raw.decode("utf-8", "replace")

    def header(self) -> None:
        self.uint32()  # stamp.sec (int32; only its width matters here)
        self.uint32()  # stamp.nanosec
        self.string(FRAME_ID_LIMIT)

    def sequence(self):
        length = self.uint32()
        start = self.take(length)
        return start, length


def parse_image(buffer) -> ImageMessage:
    cursor = _Cursor(buffer)
    cursor.header()
    height = cursor.uint32()
    width = cursor.uint32()
    encoding = cursor.string(ENCODING_LIMIT)
    big_endian = cursor.uint8() != 0
    step = cursor.uint32()
    offset, length = cursor.sequence()
    return ImageMessage(height, width, encoding, big_endian, step, offset, length)


def parse_compressed_image(buffer) -> CompressedImageMessage:
    cursor = _Cursor(buffer)
    cursor.header()
    image_format = cursor.string(ENCODING_LIMIT)
    offset, length = cursor.sequence()
    return CompressedImageMessage(image_format, offset, length)
