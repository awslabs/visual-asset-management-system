"""Wire-size measures for a handler that bounds its response.

`wire_bytes` measures a value JSON-encoded and then embedded as a JSON string, as a Lambda proxy
body carries it. Standard library only.
"""
import json
from typing import Any, Optional

# The 6 MB Lambda synchronous payload limit, read as decimal megabytes. A caller subtracts its own headroom.
LAMBDA_SYNC_RESPONSE_LIMIT_BYTES = 6_000_000


def wire_bytes(value: Any) -> int:
    """UTF-8 size `value` occupies in the response as it is actually SENT.

    The response carries its body as a JSON *string* (models.common.success serializes the body, and the
    integration returns that object verbatim), so every quote and backslash inside a row is escaped a
    SECOND time on the way out. Measuring the plain serialization therefore under-counts: 1.4x on
    escape-heavy values and close to 2x on quote-dense ones, enough for a payload assembled inside a
    5 MiB budget to breach the 6 MB Lambda synchronous-response limit — which fails the request with a
    502 carrying no body, losing the rows and the truncation flags together. Every byte budget in the
    detail and paged-metadata views is counted in these units.

    An unserializable value measures as 0 rather than raising — the response serializer is where that
    failure belongs."""
    try:
        return len(json.dumps(json.dumps(value, default=str)).encode("utf-8"))
    except Exception:
        return 0


# What an empty string occupies on the wire: its two quotes, escaped once more by the body's own
# serialization. Subtracted so a text's measure is the bytes its characters add inside a string value.
_EMPTY_STRING_WIRE_BYTES = len(json.dumps(json.dumps("")).encode("utf-8"))


def text_wire_bytes(text: Optional[str]) -> int:
    """Bytes `text` adds to the response as it is SENT, in wire_bytes units, when it is (part of) a
    string value: a CJK character costs 7 (`\\\\uXXXX`), a quote or backslash 4, plain ASCII 1."""
    return max(0, wire_bytes(text or "") - _EMPTY_STRING_WIRE_BYTES)


def fits(value: Any, ceiling: int) -> bool:
    """True when `value` measures at most `ceiling` wire bytes."""
    return wire_bytes(value) <= ceiling
