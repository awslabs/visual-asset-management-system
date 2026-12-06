#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""How many vertices a .ply input declares, read from its header (#2230).

PotreeConverter makes its bounding box cubic from the largest extent of the points and exits with
code 123 when that extent is 0. A .ply with no vertices or with one vertex has no extent, so a run
on it ends in that failure after two Batch jobs. openPipeline therefore refuses a .ply whose header
declares fewer than two vertices before the state machine starts, with a message that says why.

Faces play no part: a mesh .ply with two or more vertices previews as the cloud of its vertices.
Two or more vertices at one position have no extent either, and a header cannot show that; the
Potree stage reports that case when PotreeConverter exits with code 123.

The header is ASCII text that ends with an ``end_header`` line, whatever the body's encoding, so one
ranged GET of the file's first bytes is enough and the vertex and face data are never read. The read
is advisory: a header that cannot be read, is not a PLY header, declares no ``vertex`` element or
does not end inside the bytes read leaves the answer unknown, and the run starts as it did before
the check."""

from typing import Optional
from customLogging.logger import safeLogger
import lasHeader

PLY_INPUT_EXTENSIONS = (".ply",)

# The bytes read from the start of the file. A PLY header is a few hundred bytes; one with many
# comment or property lines still fits. A header that ends past this is left unknown.
HEADER_READ_BYTES = 64 * 1024

PLY_MAGIC = b"ply"
END_HEADER = b"end_header"
VERTEX_ELEMENT = b"vertex"

# PotreeConverter needs two points to have an extent at all.
MIN_PREVIEW_VERTICES = 2

NO_POINTS_MESSAGE = (
    "The .ply file has no points to preview (its header declares 0 vertices). "
    "The Potree preview needs at least two points.")
ONE_POINT_MESSAGE = (
    "The .ply file has only one point (its header declares 1 vertex). "
    "The Potree preview needs at least two points.")

logger = safeLogger(service="PlyHeader")


def vertex_count_from_header(prefix: bytes) -> Optional[int]:
    """The number of vertices a PLY header declares. None when ``prefix`` does not hold a whole PLY
    header (no ``ply`` first line, no ``end_header`` line inside it), when the header has no
    ``vertex`` element, or when a ``vertex`` element line cannot be read."""
    if not prefix:
        return None
    lines = prefix.split(b"\n")
    if lines[0].strip() != PLY_MAGIC:
        return None
    vertices = None
    # The last piece of the split is not a whole line unless the header ended before it.
    for line in lines[1:-1]:
        words = line.split()
        if not words:
            continue
        if words[0] == END_HEADER:
            return vertices
        if words[0] == b"element" and len(words) >= 2 and words[1] == VERTEX_ELEMENT:
            if len(words) != 3 or not words[2].isdigit():
                return None
            vertices = (vertices or 0) + int(words[2])
    return None


def too_few_points_message(vertices: Optional[int]) -> Optional[str]:
    """The refusal message for a header that declares ``vertices`` vertices, or None when the count
    is unknown or the file has enough points for a preview."""
    if vertices is None or vertices >= MIN_PREVIEW_VERTICES:
        return None
    return NO_POINTS_MESSAGE if vertices == 0 else ONE_POINT_MESSAGE


def read_vertex_count(s3_client, bucket_name: str, object_key: str, version_id: str = "") -> Optional[int]:
    """``vertex_count_from_header`` for the object, from one ranged GET of its first bytes.

    ``version_id`` reads the run's launch version (empty reads the current object). Any failure is
    logged and returns None, so the caller starts the run instead of failing it here."""
    location = f"s3://{bucket_name}/{object_key}"
    try:
        prefix = lasHeader.ranged_read(
            s3_client, bucket_name, object_key, version_id, 0, HEADER_READ_BYTES - 1)
    except Exception as e:  # nosec B110 - the header read is advisory; the run starts as before
        logger.warning(f"Could not read the PLY header of {location}: {e}")
        return None
    vertices = vertex_count_from_header(prefix)
    if vertices is None:
        logger.warning(
            f"{location} has no readable PLY vertex count in its first {HEADER_READ_BYTES} bytes")
    return vertices
