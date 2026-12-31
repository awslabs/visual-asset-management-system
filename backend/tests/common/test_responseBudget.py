from datetime import datetime

import pytest

from backend.backend.common import responseBudget as rb


@pytest.mark.unit
def test_counts_the_doubly_encoded_utf8_body():
    assert rb.wire_bytes("abc") == 9


@pytest.mark.unit
def test_text_wire_bytes_excludes_the_empty_string_overhead():
    assert rb.text_wire_bytes("") == 0
    assert rb.text_wire_bytes(None) == 0
    assert rb.text_wire_bytes("abc") == 3
    assert rb.text_wire_bytes("é") == 7  # é, escaped again


@pytest.mark.unit
def test_an_unserialisable_value_counts_zero():
    loop = []
    loop.append(loop)
    assert rb.wire_bytes(loop) == 0


@pytest.mark.unit
def test_other_objects_serialise_through_str():
    assert rb.wire_bytes(datetime(2026, 1, 1)) == rb.wire_bytes("2026-01-01 00:00:00")


@pytest.mark.unit
def test_fits_at_the_boundary():
    assert rb.fits("abc", 9) is True
    assert rb.fits("abc", 8) is False


@pytest.mark.unit
def test_the_lambda_sync_response_limit():
    assert rb.LAMBDA_SYNC_RESPONSE_LIMIT_BYTES == 6_000_000
