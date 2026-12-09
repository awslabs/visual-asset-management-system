#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0
"""The locations of other assets stored inside an asset's location, whose files are not the asset's.

A key belongs to the deepest stored location that contains it (the backend's
`common/assetLocations.py`), so the upload leaves out every key a nested location holds: the gate's
fingerprint and the container's listing, download and root choice. `normalize_location`,
`_is_preview_of` and `contains` repeat the backend's rule, because a pipeline function cannot
import `backend/`; `tests/test_miris_upload_location_rule_matches_core.py` holds them to it.

VAMS lists the locations in the step's manifest (`assetNestedLocations`, written when the step starts
from the asset table's location index); the pipeline reads no VAMS table. The locations are written to
an object under the pipeline's own prefix of the auxiliary bucket, keyed by the workflow execution, and
only its URI travels on the state machine input and in the job's command, which AWS Batch and Amazon
ECS limit to a few kilobytes.
"""

import json
from typing import Optional

# The preview file marker, `{file}.previewFile.{ext}` (the backend's `s3PathPatterns`).
PREVIEW_FILE_PATTERN = ".previewFile."
# The auxiliary-bucket prefix of the nested-locations objects, one per workflow execution. A fixed
# prefix rather than the run's auxiliary path, which carries a workflow's job name when one is set.
NESTED_LOCATIONS_PREFIX = "pipelines/miris-upload/nested-locations"


def normalize_location(key: Optional[str]) -> str:
    """The location key in its stored S3 form: no leading ``/``; empty for no location."""
    return (key or "").lstrip("/")


def _is_preview_of(base_key: str, object_key: str) -> bool:
    """Whether ``object_key`` is ``{base_key}.previewFile.{ext}``, a preview directly beside the base key."""
    stem = base_key + PREVIEW_FILE_PATTERN
    if not object_key.startswith(stem):
        return False
    extension = object_key[len(stem):]
    return bool(extension) and "/" not in extension


def contains(location: Optional[str], object_key: Optional[str]) -> bool:
    """Whether an S3 object key belongs to an asset location.

    A folder location contains every key that starts with it, the folder marker
    itself included. A single-file location contains its own key, every key under
    ``{file key}/`` and its own previews. An empty location contains nothing.
    """
    loc = normalize_location(location)
    if not loc or not object_key:
        return False
    if loc.endswith("/"):
        return object_key.startswith(loc)
    return object_key == loc or object_key.startswith(loc + "/") or _is_preview_of(loc, object_key)


def held_by_nested(nested_locations, object_key) -> bool:
    """Whether a location nested in the asset's own holds `object_key`."""
    return any(contains(location, object_key) for location in nested_locations or ())


def nested_locations_of_root(manifest, bucket, root):
    """The stored locations of other assets, live or archived, inside the run asset's location (`root`
    in `bucket`, the first input's `assetRootBucket` and `assetRootS3Key`), from the manifest's
    `assetNestedLocations`: `[]` when the root has no record, since VAMS writes one only for a root with
    assets inside it.

    Raises when the manifest does not list them (no such field, or a record whose `locations` VAMS could
    not complete: the location index is not ready or cannot be read, or too many are stored there), so
    the run fails before anything is claimed rather than upload another asset's files.
    """
    # Within the 256-character cause the task failure carries.
    unknown = Exception(
        "VAMS could not list the assets stored inside this asset, so their files cannot be left out and "
        "nothing is sent to Miris. Run the assetLocationIndex migration step if it has not run, or run "
        "the upload again.")
    records = manifest.get("assetNestedLocations") if isinstance(manifest, dict) else None
    root = normalize_location(root)
    if not isinstance(records, list) or not bucket or not root:
        raise unknown
    for record in records:
        if (isinstance(record, dict) and record.get("bucket") == bucket
                and normalize_location(record.get("assetRootS3Key")) == root):
            locations = record.get("locations")
            if not isinstance(locations, list) or not all(isinstance(loc, str) for loc in locations):
                raise unknown
            return sorted({normalize_location(loc) for loc in locations if normalize_location(loc)})
    return []


def _object_location(s3_uri):
    """(bucket, key) of an s3:// URI naming an object."""
    bucket, _, key = (s3_uri or "").replace("s3://", "", 1).partition("/")
    if not (s3_uri or "").startswith("s3://") or not bucket or not key:
        raise ValueError(f"Not an s3:// object URI: {s3_uri!r}")
    return bucket, key


def write_nested_locations(s3_client, aux_uri, locations):
    """Write `locations` to `{NESTED_LOCATIONS_PREFIX}/<executionId>.json` in the auxiliary bucket of
    the run's auxiliary path `aux_uri` (`s3://<bucket>/pipelines/<job name>/<executionId>/`) and
    return its s3:// URI, or '' without writing when there are none."""
    if not locations:
        return ""
    bucket, aux_key = _object_location(aux_uri)
    execution_id = aux_key.rstrip("/").rsplit("/", 1)[-1]
    if not aux_key.startswith("pipelines/") or not execution_id or execution_id in (".", ".."):
        raise ValueError(f"The auxiliary path names no workflow execution: {aux_uri!r}")
    key = f"{NESTED_LOCATIONS_PREFIX}/{execution_id}.json"
    uri = f"s3://{bucket}/{key}"
    s3_client.put_object(
        Bucket=bucket, Key=key, ContentType="application/json",
        Body=json.dumps({"nestedLocations": list(locations)}).encode("utf-8"))
    return uri


def read_nested_locations(s3_client, uri):
    """The nested locations in the object at `uri`, or [] when `uri` is ''. A read error or an
    object that is not a list of locations is raised: the run fails rather than upload another
    asset's files."""
    if not uri:
        return []
    bucket, key = _object_location(uri)
    body = json.loads(s3_client.get_object(Bucket=bucket, Key=key)["Body"].read())
    locations = body.get("nestedLocations") if isinstance(body, dict) else None
    if not isinstance(locations, list) or not all(isinstance(loc, str) for loc in locations):
        raise ValueError(f"{uri} does not hold a list of nested locations")
    return locations
