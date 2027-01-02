#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A zstd chunk whose frame header declares more than the chunk limit is refused before any allocation."""

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


def test_a_frame_declaring_more_than_the_limit_is_refused_without_decompressing(monkeypatch):
    import zstandard
    extract = load_local("catalogExtract")
    monkeypatch.setattr(zstandard, "frame_content_size", lambda data: extract.BAG_CHUNK_BYTES_LIMIT + 1)

    calls = []

    class Recorder:
        def decompress(self, *args, **kwargs):
            calls.append(1)
            return b""

    monkeypatch.setattr(zstandard, "ZstdDecompressor", Recorder)
    with pytest.raises(extract._Skip):
        extract._decompress("zstd", b"junk", 10)
    assert calls == []


def test_a_small_frame_still_decompresses():
    import zstandard
    extract = load_local("catalogExtract")
    frame = zstandard.ZstdCompressor().compress(b"abc" * 100)
    assert extract._decompress("zstd", frame, 300) == b"abc" * 100
