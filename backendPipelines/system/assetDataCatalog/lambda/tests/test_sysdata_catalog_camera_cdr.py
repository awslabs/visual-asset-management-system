#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The bounded CDR readers of the camera messages: agreement with a second serialiser, and hostile messages."""

import struct

import numpy as np
import pytest

import catalogCameraCdr as cdr
from sysdata_catalog_camera_fixtures import compressed_message, image_message, rosbags_image

pytestmark = pytest.mark.unit


def test_a_message_reads_the_same_from_the_hand_written_and_the_rosbags_layout():
    data = bytes(range(12))
    for frame_id in ("cam", "a_longer_frame_id_x"):
        mine = image_message(4, 1, "rgb8", data, step=12, frame_id=frame_id)
        parsed = cdr.parse_image(mine)
        assert (parsed.height, parsed.width, parsed.encoding, parsed.step, parsed.big_endian) == (1, 4, "rgb8", 12, False)
        assert mine[parsed.data_offset:parsed.data_offset + parsed.data_length] == data
    theirs = rosbags_image(4, 1, "rgb8", data, 12)
    parsed = cdr.parse_image(theirs)
    assert (parsed.width, parsed.height, parsed.encoding, parsed.step) == (4, 1, "rgb8", 12)
    assert theirs[parsed.data_offset:parsed.data_offset + parsed.data_length] == data


def test_a_big_endian_message_reads_its_fields():
    data = bytes(6)
    parsed = cdr.parse_image(image_message(3, 1, "mono16", data, step=6, big_endian=True))
    assert (parsed.width, parsed.height, parsed.step, parsed.big_endian) == (3, 1, 6, True)


def test_a_compressed_message_reads_its_format_and_data():
    body = b"\xff\xd8\xffxyz"
    message = compressed_message("rgb8; jpeg compressed bgr8", body)
    parsed = cdr.parse_compressed_image(message)
    assert parsed.format == "rgb8; jpeg compressed bgr8"
    assert message[parsed.data_offset:parsed.data_offset + parsed.data_length] == body


def test_every_truncation_of_a_message_is_refused_with_a_reason_and_never_reads_past_its_end():
    message = image_message(4, 2, "mono8", bytes(8), step=4)
    parsed = cdr.parse_image(message)
    for cut in range(len(message)):
        try:
            result = cdr.parse_image(message[:cut])
        except cdr.CameraMessageError as error:
            assert error.reason in (cdr.REASON_MESSAGE_TRUNCATED, cdr.REASON_MESSAGE_UNREADABLE)
        else:  # a cut inside the data bytes cannot parse: the sequence states more than is there
            pytest.fail("a truncated message parsed at %d: %r" % (cut, result))
    assert cdr.parse_image(message) == parsed
    compressed = compressed_message("png", b"1234567890")
    for cut in range(len(compressed)):
        with pytest.raises(cdr.CameraMessageError):
            cdr.parse_compressed_image(compressed[:cut])


@pytest.mark.parametrize("length", [2 ** 32 - 1, 2 ** 31, 1 << 20])
def test_a_sequence_that_states_more_than_the_message_holds_is_refused(length):
    with pytest.raises(cdr.CameraMessageError) as raised:
        cdr.parse_image(image_message(2, 1, "mono8", b"ab", step=2, declared_length=length))
    assert raised.value.reason == cdr.REASON_MESSAGE_TRUNCATED


def test_a_string_with_a_hostile_length_is_refused_without_allocating():
    base = bytearray(image_message(2, 1, "mono8", b"ab", step=2))
    # the frame_id length sits at offset 4 + 8 (stamp) = 12
    struct.pack_into("<I", base, 12, 2 ** 32 - 1)
    with pytest.raises(cdr.CameraMessageError):
        cdr.parse_image(bytes(base))
    struct.pack_into("<I", base, 12, 0)
    with pytest.raises(cdr.CameraMessageError) as raised:
        cdr.parse_image(bytes(base))
    assert raised.value.reason == cdr.REASON_MESSAGE_UNREADABLE


def test_a_message_with_an_unknown_encapsulation_or_no_bytes_is_refused():
    for bad in (b"", b"\x00", b"\x00\x09\x00\x00" + bytes(40), b"\xff" * 64):
        with pytest.raises(cdr.CameraMessageError):
            cdr.parse_image(bad)


def test_random_bytes_never_raise_anything_but_the_reason_error():
    rng = np.random.default_rng(7)
    for _ in range(500):
        noise = b"\x00\x01\x00\x00" + rng.integers(0, 256, int(rng.integers(0, 80)), dtype=np.uint8).tobytes()
        for parse in (cdr.parse_image, cdr.parse_compressed_image):
            try:
                parse(noise)
            except cdr.CameraMessageError:
                pass


def test_camera_types_are_recognised_with_the_ros1_spelling_too():
    assert cdr.camera_type("sensor_msgs/msg/Image") == cdr.TYPE_IMAGE
    assert cdr.camera_type("sensor_msgs/CompressedImage") == cdr.TYPE_COMPRESSED_IMAGE
    assert cdr.camera_type("sensor_msgs/msg/Imu") == ""
    assert cdr.camera_type("") == ""
