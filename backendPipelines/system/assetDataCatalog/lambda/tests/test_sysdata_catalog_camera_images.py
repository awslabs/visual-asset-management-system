#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Pixels of every supported encoding, and the hostile frames: sizes, steps, truncation, bombs."""

import io

import numpy as np
import pytest
from PIL import Image

import catalogCameraCdr as cdr
import catalogCameraImages as images
from sysdata_catalog_camera_fixtures import (compressed_message, gradient_rgb, image_message, jpeg_bytes,
                                             png_bytes, png_with_declared_size)

pytestmark = pytest.mark.unit

CAP = 1_000_000


def raw(width, height, encoding, data, step=None, big_endian=False, cap=CAP):
    message = image_message(width, height, encoding, data, step=step, big_endian=big_endian)
    return images.decode_raw(message, cdr.parse_image(message), cap)


def compressed(image_format, data, cap=CAP):
    message = compressed_message(image_format, data)
    return images.decode_compressed(message, cdr.parse_compressed_image(message), cap)


def pixels(frame):
    return np.asarray(Image.open(io.BytesIO(images.encode(frame))))


def test_rgb8_and_bgr8_give_the_same_picture():
    scene = gradient_rgb(7, 5)
    assert np.array_equal(pixels(raw(7, 5, "rgb8", scene.tobytes())), scene)
    assert np.array_equal(pixels(raw(7, 5, "bgr8", scene[:, :, ::-1].tobytes())), scene)


def test_mono8_and_a_padded_step_keep_their_pixels():
    scene = np.arange(35, dtype=np.uint8).reshape(5, 7)
    padded = np.zeros((5, 10), dtype=np.uint8)
    padded[:, :7] = scene
    assert np.array_equal(pixels(raw(7, 5, "mono8", scene.tobytes())), scene)
    assert np.array_equal(pixels(raw(7, 5, "mono8", padded.tobytes(), step=10)), scene)
    # the last row may end without its padding
    assert np.array_equal(pixels(raw(7, 5, "mono8", padded.tobytes()[:-3], step=10)), scene)


@pytest.mark.parametrize("encoding", ["mono16", "16UC1", "16uc1"])
@pytest.mark.parametrize("big_endian", [False, True])
def test_16_bit_images_keep_every_value_in_a_16_bit_png(encoding, big_endian):
    scene = (np.arange(24, dtype=np.uint16) * 2731).reshape(4, 6)
    data = scene.astype(">u2" if big_endian else "<u2").tobytes()
    frame = raw(6, 4, encoding, data, big_endian=big_endian)
    decoded = Image.open(io.BytesIO(images.encode(frame)))
    assert decoded.mode in ("I;16", "I")
    assert np.array_equal(np.asarray(decoded).astype(np.uint16), scene)


@pytest.mark.parametrize("pattern", ["bayer_rggb8", "bayer_bggr8", "bayer_gbrg8", "bayer_grbg8"])
def test_a_uniform_colour_demosaics_back_to_itself_for_every_pattern(pattern):
    colour = np.array([200, 100, 50], dtype=np.uint8)
    h, w = 8, 10
    positions = images._BAYER_POSITIONS[pattern]
    channel = np.ones((h, w), dtype=int)  # green everywhere, then red and blue at their sites
    channel[positions[0][0]::2, positions[0][1]::2] = 0
    channel[positions[1][0]::2, positions[1][1]::2] = 2
    mosaic = colour[channel].astype(np.uint8)
    assert np.array_equal(pixels(raw(w, h, pattern, mosaic.tobytes())), np.broadcast_to(colour, (h, w, 3)))


def test_a_one_pixel_wide_bayer_image_does_not_fail():
    assert pixels(raw(1, 4, "bayer_rggb8", bytes(4))).shape == (4, 1, 3)
    assert pixels(raw(1, 1, "bayer_rggb8", bytes(1))).shape == (1, 1, 3)


@pytest.mark.parametrize("width,height,encoding,data,step,reason", [
    (0, 4, "mono8", b"", 0, images.REASON_BAD_DIMENSIONS),
    (4, 0, "mono8", b"", 4, images.REASON_BAD_DIMENSIONS),
    (2 ** 32 - 1, 2 ** 32 - 1, "rgb8", b"\x00" * 12, 12, images.REASON_PIXEL_LIMIT),
    (2 ** 31, 3, "mono8", b"\x00" * 12, 12, images.REASON_PIXEL_LIMIT),
    (4, 4, "mono8", bytes(16), 3, images.REASON_BAD_STEP),
    (4, 4, "rgb8", bytes(48), 11, images.REASON_BAD_STEP),
    (4, 4, "mono8", bytes(15), 4, images.REASON_TRUNCATED_DATA),
    (4, 4, "mono8", bytes(16), 2 ** 32 - 1, images.REASON_TRUNCATED_DATA),
    (4, 4, "rgb8", bytes(10), 12, images.REASON_TRUNCATED_DATA),
    (4, 4, "yuv422", bytes(32), 8, images.REASON_UNSUPPORTED_ENCODING),
    (4, 4, "bayer_rggb16", bytes(32), 8, images.REASON_UNSUPPORTED_ENCODING),
    (4, 4, "", bytes(16), 4, images.REASON_UNSUPPORTED_ENCODING),
])
def test_a_hostile_raw_frame_is_refused_with_its_reason_before_any_array_exists(width, height, encoding, data, step,
                                                                                reason):
    message = image_message(width, height, encoding, data, step=step)
    with pytest.raises(images.FrameSkipped) as raised:
        images.decode_raw(message, cdr.parse_image(message), CAP)
    assert raised.value.reason == reason


def test_the_pixel_cap_is_per_frame_and_inclusive():
    assert raw(10, 10, "mono8", bytes(100), cap=100).image.size == (10, 10)
    with pytest.raises(images.FrameSkipped) as raised:
        raw(10, 10, "mono8", bytes(100), cap=99)
    assert raised.value.reason == images.REASON_PIXEL_LIMIT


def test_a_png_and_a_jpeg_round_trip():
    scene = gradient_rgb(16, 12)
    frame = compressed("png", png_bytes(scene))
    assert frame.extension == "png" and np.array_equal(pixels(frame), scene)
    frame = compressed("rgb8; jpeg compressed bgr8", jpeg_bytes(scene))
    assert frame.extension == "jpg"
    assert np.abs(pixels(frame).astype(int) - scene.astype(int)).mean() < 12
    gray = compressed("png", png_bytes(np.arange(64, dtype=np.uint8).reshape(8, 8)))
    assert gray.image.mode == "L"
    sixteen = compressed("png", png_bytes((np.arange(64, dtype=np.uint16) * 900).reshape(8, 8)))
    assert sixteen.image.mode == "I;16"
    rgba = compressed("png", png_bytes(np.zeros((4, 4, 4), dtype=np.uint8)))
    assert rgba.image.mode == "RGB"


@pytest.mark.parametrize("image_format,data,reason", [
    ("jpeg", png_bytes(gradient_rgb(4, 4)), images.REASON_FORMAT_MISMATCH),
    ("png", jpeg_bytes(gradient_rgb(8, 8)), images.REASON_FORMAT_MISMATCH),
    ("png", b"", images.REASON_FORMAT_MISMATCH),
    ("16UC1; compressedDepth png", png_bytes(gradient_rgb(4, 4)), images.REASON_UNSUPPORTED_ENCODING),
    ("webp", b"RIFF....WEBP", images.REASON_UNSUPPORTED_ENCODING),
    ("", b"x", images.REASON_UNSUPPORTED_ENCODING),
])
def test_a_compressed_frame_whose_format_is_unsupported_or_lies_is_refused(image_format, data, reason):
    with pytest.raises(images.FrameSkipped) as raised:
        compressed(image_format, data)
    assert raised.value.reason == reason


def test_a_png_that_declares_a_huge_size_is_refused_from_its_header_without_decoding():
    bomb = png_with_declared_size(60000, 60000)
    assert len(bomb) < 600
    with pytest.raises(images.FrameSkipped) as raised:
        compressed("png", bomb)
    assert raised.value.reason == images.REASON_PIXEL_LIMIT
    with pytest.raises(images.FrameSkipped) as raised:
        compressed("png", png_with_declared_size(0, 0))
    assert raised.value.reason in (images.REASON_BAD_DIMENSIONS, images.REASON_DECODE_FAILED)


def test_truncated_and_corrupt_compressed_data_is_refused_not_partly_decoded():
    good = png_bytes(gradient_rgb(32, 32))
    for cut in (len(good) // 2, len(good) - 60, 30):
        with pytest.raises(images.FrameSkipped) as raised:
            compressed("png", good[:cut])
        assert raised.value.reason == images.REASON_DECODE_FAILED
    jpg = jpeg_bytes(gradient_rgb(64, 64))
    with pytest.raises(images.FrameSkipped):
        compressed("jpeg", jpg[:len(jpg) // 2])
    corrupt = bytearray(good)
    corrupt[len(corrupt) // 2] ^= 0xFF
    corrupt[len(corrupt) // 2 + 1] ^= 0xFF
    try:
        compressed("png", bytes(corrupt))
    except images.FrameSkipped as skip:
        assert skip.reason == images.REASON_DECODE_FAILED


def test_a_compressed_frame_over_the_pixel_cap_is_refused_before_it_is_decoded():
    with pytest.raises(images.FrameSkipped) as raised:
        compressed("png", png_bytes(gradient_rgb(40, 40)), cap=1599)
    assert raised.value.reason == images.REASON_PIXEL_LIMIT


def test_thumbnails_are_small_8_bit_pngs_and_a_16_bit_image_is_scaled():
    big = raw(600, 400, "rgb8", gradient_rgb(600, 400).tobytes())
    thumb = Image.open(io.BytesIO(images.thumbnail_png(big.image)))
    assert max(thumb.size) == images.THUMBNAIL_SIDE and thumb.mode == "RGB"
    tiny = raw(10, 6, "rgb8", gradient_rgb(10, 6).tobytes())
    assert Image.open(io.BytesIO(images.thumbnail_png(tiny.image))).size == (10, 6)
    depth = raw(8, 8, "16UC1", (np.arange(64, dtype=np.uint16) * 1000).tobytes())
    scaled = np.asarray(Image.open(io.BytesIO(images.thumbnail_png(depth.image))))
    assert scaled.dtype == np.uint8 and scaled.max() == 255
    assert np.asarray(Image.open(io.BytesIO(images.thumbnail_png(raw(4, 4, "16UC1", bytes(32)).image)))).max() == 0
