#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Whether a .ply input is a mesh, read from its header (#2230).

A PLY file holds a point cloud (a ``vertex`` element only) or a mesh (a ``face`` element with at
least one face). 3D Basic Conversion writes a mesh as ``.ply``, and the Potree preview is for point
clouds: a run on such a file ends in "PotreeConverter exited with code 123" after two Batch jobs.
openPipeline therefore refuses a mesh before the state machine starts, with a message that says why.

The header is ASCII text that ends with an ``end_header`` line, whatever the body's encoding, so one
ranged GET of the file's first bytes is enough and the vertex and face data are never read. The read
is advisory: a header that cannot be read, is not a PLY header or does not end inside the bytes read
leaves the answer unknown, and the run starts as it did before the check."""

from typing import Optional
from customLogging.logger import safeLogger
import lasHeader

PLY_INPUT_EXTENSIONS = (".ply",)

# The bytes read from the start of the file. A PLY header is a few hundred bytes; one with many
# comment or property lines still fits. A header that ends past this is left unknown.
HEADER_READ_BYTES = 64 * 1024

PLY_MAGIC = b"ply"
END_HEADER = b"end_header"
FACE_ELEMENT = b"face"

MESH_REFUSAL_MESSAGE = (
    "The .ply file is a mesh (its header declares faces), not a point cloud. "
    "The Potree preview is made from point clouds only.")

logger = safeLogger(service="PlyHeader")


def face_count_from_header(prefix: bytes) -> Optional[int]:
    """The number of faces a PLY header declares: 0 when it has no ``face`` element, None when
    ``prefix`` does not hold a whole PLY header (no ``ply`` first line, no ``end_header`` line inside
    it, or a ``face`` element line that cannot be read)."""
    if not prefix:
        return None
    lines = prefix.split(b"\n")
    if lines[0].strip() != PLY_MAGIC:
        return None
    faces = 0
    # The last piece of the split is not a whole line unless the header ended before it.
    for line in lines[1:-1]:
        words = line.split()
        if not words:
            continue
        if words[0] == END_HEADER:
            return faces
        if words[0] == b"element" and len(words) >= 2 and words[1] == FACE_ELEMENT:
            if len(words) != 3 or not words[2].isdigit():
                return None
            faces += int(words[2])
    return None


def is_mesh(prefix: bytes) -> Optional[bool]:
    """True when the header declares at least one face, False when it declares none, None when the
    header could not be read from ``prefix``."""
    faces = face_count_from_header(prefix)
    if faces is None:
        return None
    return faces > 0


def read_is_mesh(s3_client, bucket_name: str, object_key: str, version_id: str = "") -> Optional[bool]:
    """``is_mesh`` for the object, from one ranged GET of its first bytes.

    ``version_id`` reads the run's launch version (empty reads the current object). Any failure is
    logged and returns None, so the caller starts the run instead of failing it here."""
    location = f"s3://{bucket_name}/{object_key}"
    try:
        prefix = lasHeader._ranged_read(
            s3_client, bucket_name, object_key, version_id, 0, HEADER_READ_BYTES - 1)
    except Exception as e:  # nosec B110 - the header read is advisory; the run starts as before
        logger.warning(f"Could not read the PLY header of {location}: {e}")
        return None
    mesh = is_mesh(prefix)
    if mesh is None:
        logger.warning(f"{location} has no readable PLY header in its first {HEADER_READ_BYTES} bytes")
    return mesh
