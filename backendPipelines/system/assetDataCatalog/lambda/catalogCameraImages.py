# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pixels of ROS 2 camera messages to PNG or JPEG bytes, and thumbnails, under hard bounds.

The bytes come from a file a user uploaded, so each step is checked before it allocates: the geometry the message
states is validated against the pixel cap and against the bytes that are present before any array is made, a
compressed image's size is read from its header before it is decoded, and nothing here logs or returns a pixel.
A frame that fails a check raises ``FrameSkipped`` with a reason code; the caller counts it and goes on.

Raw encodings: ``rgb8``, ``bgr8``, ``mono8``, ``mono16``, ``16UC1`` (kept as 16-bit grayscale PNG, so depth values
survive) and the 8-bit Bayer patterns ``bayer_rggb8``, ``bayer_bggr8``, ``bayer_gbrg8``, ``bayer_grbg8`` (bilinear
demosaic to RGB). Compressed: ``jpeg`` and ``png``, checked by magic bytes against the declared format.
"""

import io
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
from PIL import Image, ImageFile, PngImagePlugin

import catalogCameraCdr as cdr

REASON_UNSUPPORTED_ENCODING = "unsupportedEncoding"
REASON_BAD_DIMENSIONS = "badDimensions"
REASON_BAD_STEP = "badStep"
REASON_TRUNCATED_DATA = "truncatedData"
REASON_PIXEL_LIMIT = "pixelLimitExceeded"
REASON_FORMAT_MISMATCH = "formatMismatch"
REASON_DECODE_FAILED = "decodeFailed"
REASON_UNSUPPORTED_MODE = "unsupportedImageMode"
REASON_OUT_OF_MEMORY = "outOfMemory"

# Pillow's own bomb guards, set at import: a PNG text chunk, and every pixel count above the caller's cap is refused
# by an explicit check before ``load`` (the library's default only warns).
PngImagePlugin.MAX_TEXT_CHUNK = 256 * 1024
PngImagePlugin.MAX_TEXT_MEMORY = 1024 * 1024
ImageFile.LOAD_TRUNCATED_IMAGES = False

THUMBNAIL_SIDE = 256
JPEG_QUALITY = 95
PNG_COMPRESS_LEVEL = 3

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_RAW_BYTES_PER_PIXEL = {"rgb8": 3, "bgr8": 3, "mono8": 1, "mono16": 2, "16uc1": 2, "bayer_rggb8": 1,
                        "bayer_bggr8": 1, "bayer_gbrg8": 1, "bayer_grbg8": 1}
# (row parity, column parity) of the red and the blue sample of each Bayer pattern.
_BAYER_POSITIONS = {"bayer_rggb8": ((0, 0), (1, 1)), "bayer_bggr8": ((1, 1), (0, 0)),
                    "bayer_gbrg8": ((1, 0), (0, 1)), "bayer_grbg8": ((0, 1), (1, 0))}


class FrameSkipped(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Frame:
    """A decoded frame: the image, the bytes it encodes to, and the decoded size charged to the run's byte budget."""
    image: Image.Image
    extension: str
    charged_bytes: int


def encoding_of(raw: str) -> str:
    return raw.strip().lower()


def raw_geometry(message: cdr.ImageMessage, max_pixels: int) -> Tuple[str, int, int]:
    """``(encoding, bytes per pixel, charged bytes)`` of a raw image after every check, before any array exists."""
    encoding = encoding_of(message.encoding)
    bpp = _RAW_BYTES_PER_PIXEL.get(encoding)
    if bpp is None:
        raise FrameSkipped(REASON_UNSUPPORTED_ENCODING)
    if message.width <= 0 or message.height <= 0:
        raise FrameSkipped(REASON_BAD_DIMENSIONS)
    if message.width * message.height > max_pixels:
        raise FrameSkipped(REASON_PIXEL_LIMIT)
    row = message.width * bpp
    if message.step < row:
        raise FrameSkipped(REASON_BAD_STEP)
    if message.step * (message.height - 1) + row > message.data_length:
        raise FrameSkipped(REASON_TRUNCATED_DATA)
    out_channels = 3 if encoding.startswith("bayer") else (3 if bpp == 3 else 1)
    charged = message.width * message.height * max(bpp, out_channels) * (2 if encoding.startswith("bayer") else 1)
    return encoding, bpp, charged


def decode_raw(buffer, message: cdr.ImageMessage, max_pixels: int) -> Frame:
    encoding, bpp, charged = raw_geometry(message, max_pixels)
    h, w, step, offset = message.height, message.width, message.step, message.data_offset
    try:
        if encoding in ("rgb8", "bgr8"):
            array = np.ndarray((h, w, 3), dtype=np.uint8, buffer=buffer, offset=offset, strides=(step, 3, 1))
            if encoding == "bgr8":
                array = array[:, :, ::-1]
            image = Image.fromarray(np.ascontiguousarray(array), "RGB")
        elif encoding == "mono8":
            array = np.ndarray((h, w), dtype=np.uint8, buffer=buffer, offset=offset, strides=(step, 1))
            image = Image.fromarray(np.ascontiguousarray(array), "L")
        elif encoding in ("mono16", "16uc1"):
            source = np.dtype(">u2" if message.big_endian else "<u2")
            array = np.ndarray((h, w), dtype=source, buffer=buffer, offset=offset, strides=(step, 2))
            image = Image.fromarray(np.ascontiguousarray(array.astype("<u2")))
        else:
            array = np.ndarray((h, w), dtype=np.uint8, buffer=buffer, offset=offset, strides=(step, 1))
            image = Image.fromarray(_demosaic(array, encoding), "RGB")
    except MemoryError as exc:
        raise FrameSkipped(REASON_OUT_OF_MEMORY) from exc
    except (ValueError, TypeError) as exc:
        raise FrameSkipped(REASON_TRUNCATED_DATA) from exc
    return Frame(image, "png", charged)


def _demosaic(raw: np.ndarray, pattern: str) -> np.ndarray:
    """Bilinear demosaic of an 8-bit Bayer mosaic to RGB (uint8)."""
    # Reflecting about the edge row or column keeps the Bayer parity (index -1 mirrors index 1), so a border pixel
    # averages samples of the right colour; a one-pixel axis can only repeat itself.
    mode = "reflect" if min(raw.shape) > 1 else "edge"
    wide = np.pad(raw.astype(np.uint16), 1, mode=mode)
    centre = wide[1:-1, 1:-1]
    up, down, left, right = wide[:-2, 1:-1], wide[2:, 1:-1], wide[1:-1, :-2], wide[1:-1, 2:]
    cross = (up + down + left + right) // 4
    diagonal = (wide[:-2, :-2] + wide[:-2, 2:] + wide[2:, :-2] + wide[2:, 2:]) // 4
    horizontal = (left + right) // 2
    vertical = (up + down) // 2
    out = np.zeros(raw.shape + (3,), dtype=np.uint8)
    (rr, rc), (br, bc) = _BAYER_POSITIONS[pattern]

    def put(row: int, column: int, red, green, blue) -> None:
        for channel, plane in enumerate((red, green, blue)):
            out[row::2, column::2, channel] = plane[row::2, column::2]

    put(rr, rc, centre, cross, diagonal)                 # a red sample
    put(br, bc, diagonal, cross, centre)                 # a blue sample
    put(rr, 1 - rc, horizontal, centre, vertical)        # green on a red row: red left and right, blue above and below
    put(br, 1 - bc, vertical, centre, horizontal)        # green on a blue row
    return out


def _declared_format(declared: str) -> str:
    text = declared.strip().lower()
    if "compresseddepth" in text:
        raise FrameSkipped(REASON_UNSUPPORTED_ENCODING)
    if "jpeg" in text or "jpg" in text:
        return "jpeg"
    if "png" in text:
        return "png"
    raise FrameSkipped(REASON_UNSUPPORTED_ENCODING)


def decode_compressed(buffer, message: cdr.CompressedImageMessage, max_pixels: int) -> Frame:
    declared = _declared_format(message.format)
    data = bytes(memoryview(buffer)[message.data_offset:message.data_offset + message.data_length])
    magic_ok = data.startswith(_JPEG_MAGIC) if declared == "jpeg" else data.startswith(_PNG_MAGIC)
    if not magic_ok:
        raise FrameSkipped(REASON_FORMAT_MISMATCH)
    try:
        image = Image.open(io.BytesIO(data), formats=["JPEG" if declared == "jpeg" else "PNG"])
        width, height = image.size
        if width <= 0 or height <= 0:
            raise FrameSkipped(REASON_BAD_DIMENSIONS)
        if width * height > max_pixels:
            raise FrameSkipped(REASON_PIXEL_LIMIT)
        image.load()
    except FrameSkipped:
        raise
    except Image.DecompressionBombError as exc:
        raise FrameSkipped(REASON_PIXEL_LIMIT) from exc
    except MemoryError as exc:
        raise FrameSkipped(REASON_OUT_OF_MEMORY) from exc
    except (OSError, ValueError, SyntaxError, EOFError, UserWarning) as exc:
        raise FrameSkipped(REASON_DECODE_FAILED) from exc
    mode = image.mode
    if mode in ("L", "RGB") or (mode in ("I;16", "I;16L", "I;16B") and declared == "png"):
        converted = image if mode in ("L", "RGB") else image.convert("I;16")
    elif mode in ("RGBA", "LA", "P", "PA", "CMYK", "1", "YCbCr"):
        converted = image.convert("RGB")
    else:
        raise FrameSkipped(REASON_UNSUPPORTED_MODE)
    charged = width * height * (3 if converted.mode == "RGB" else (2 if converted.mode == "I;16" else 1))
    return Frame(converted, "jpg" if declared == "jpeg" and converted.mode in ("L", "RGB") else "png", charged)


def encode(frame: Frame) -> bytes:
    sink = io.BytesIO()
    if frame.extension == "jpg":
        frame.image.save(sink, "JPEG", quality=JPEG_QUALITY)
    else:
        frame.image.save(sink, "PNG", compress_level=PNG_COMPRESS_LEVEL)
    return sink.getvalue()


def thumbnail_png(image: Image.Image, side: int = THUMBNAIL_SIDE) -> bytes:
    """An 8-bit PNG thumbnail no larger than ``side`` pixels. A 16-bit image is scaled by its largest value."""
    if image.mode == "I;16":
        array = np.asarray(image)
        top = int(array.max()) if array.size else 0
        scaled = (array.astype(np.float32) * (255.0 / top)).astype(np.uint8) if top else array.astype(np.uint8)
        image = Image.fromarray(scaled, "L")
    width, height = image.size
    scale = min(1.0, side / max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    small = image if size == image.size else image.resize(size, Image.BILINEAR, reducing_gap=2.0)
    sink = io.BytesIO()
    small.save(sink, "PNG", compress_level=PNG_COMPRESS_LEVEL)
    return sink.getvalue()


def declared_pixels(message) -> Optional[int]:
    return message.width * message.height if isinstance(message, cdr.ImageMessage) else None
