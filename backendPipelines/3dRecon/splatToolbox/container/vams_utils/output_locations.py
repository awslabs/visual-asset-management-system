# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where the workflow's output step lands one of this run's output files in the output asset, and where
that file's viewer data goes in the auxiliary bucket.

The output step (``backend/backend/handlers/workflows/sfn/processWorkflowExecutionOutput.py``) lists the
run's output files folder and lands each file at its path below that folder, with the run's output path
extension (``outputTarget.fileBaseExecutionPathExtension``) inserted before the file name, read as a path in
the output asset's location (``outputTarget.assetRootS3Key``). A file's viewer data lives under
``{databaseId}/{file key}/preview`` in the auxiliary bucket, plus the pipeline's viewer subfolder
(``auxPreviewPipelineSuffix``): the folder the auxiliary preview stream reads, and the one the file
operations delete, move and copy with the file.

The container cannot import ``backend/``, so the functions above ``output_file_key`` repeat the core rules
verbatim: ``normalize_output_path_extension`` and ``apply_output_path_extension``
(``common/workflows/outputPathExtension.py``), ``normalize_location``, ``_file_name``, ``_is_preview_of``,
``_preview_splits`` and ``object_key_for_path`` (``common/assetLocations.py``) and
``aux_preview_file_prefix`` (``common/workflows/executionRecords.py``).
``backendPipelines/tests/test_splat_output_location_rule_matches_core.py`` compares each copy with the core
function, so a change to a core rule that is not made here fails there.
"""

import itertools
from typing import Iterator, Optional, Tuple

# common/s3PathPatterns.py
PREVIEW_FILE_PATTERN = ".previewFile."
# common/workflows/outputPathExtension.py
NO_EXTENSION = "/"
# common/workflows/executionRecords.py
_AUXILIARY_PREVIEW_PREFIX = "preview/"


def normalize_output_path_extension(raw):
    """``common.workflows.outputPathExtension.normalize_output_path_extension``."""
    if raw is None:
        return NO_EXTENSION
    text = str(raw).strip()
    if text in ("", "/"):
        return NO_EXTENSION
    is_folder = text.endswith("/")
    segments = [segment for segment in text.split("/") if segment]
    if not segments:
        return NO_EXTENSION
    body = "/".join(segments)
    return f"/{body}/" if is_folder else f"/{body}"


def apply_output_path_extension(relative_path, extension):
    """``common.workflows.outputPathExtension.apply_output_path_extension``: ``extension`` inserted into
    ``relative_path`` immediately before its file name."""
    relative = (relative_path or "").lstrip("/")
    normalized = normalize_output_path_extension(extension)
    if not relative or normalized == NO_EXTENSION:
        return relative
    insert = normalized.lstrip("/")
    head, separator, filename = relative.rpartition("/")
    return f"{head}{separator}{insert}{filename}"


def normalize_location(key: Optional[str]) -> str:
    """``common.assetLocations.normalize_location``."""
    return (key or "").lstrip("/")


def _file_name(location: str) -> str:
    return location.rsplit("/", 1)[-1]


def _is_preview_of(base_key: str, object_key: str) -> bool:
    """``common.assetLocations._is_preview_of``."""
    stem = base_key + PREVIEW_FILE_PATTERN
    if not object_key.startswith(stem):
        return False
    extension = object_key[len(stem):]
    return bool(extension) and "/" not in extension


def _preview_splits(key: str) -> Iterator[Tuple[str, str]]:
    """``common.assetLocations._preview_splits``."""
    index = key.find(PREVIEW_FILE_PATTERN, 1)
    while index > 0:
        if _is_preview_of(key[:index], key):
            yield key[:index], key[index:]
        index = key.find(PREVIEW_FILE_PATTERN, index + 1)


def object_key_for_path(location: Optional[str], relative_path: Optional[str]) -> Optional[str]:
    """``common.assetLocations.object_key_for_path``: the S3 key a path in the asset names in a location.

    A folder location joins the path under the folder; a single-file location holds it in its companion
    folder ``{file key}/``, except a path made only of the file's name, which names a key up its name chain.
    Exactly one leading ``/`` is dropped. None for no location, and for ``/`` in a single-file location."""
    loc = normalize_location(location)
    if not loc:
        return None
    relative = relative_path or ""
    if relative.startswith("/"):
        relative = relative[1:]
    if loc.endswith("/"):
        return loc + relative
    if not relative:
        return None
    name = _file_name(loc)
    for body, preview in itertools.chain(((relative, ""),), _preview_splits(relative)):
        segments = body.split("/")
        if all(segment == name for segment in segments):
            return loc + "/".join([""] + [name] * (len(segments) - 1)) + preview
    return loc + "/" + relative


def aux_preview_file_prefix(database_id: str, asset_file_key: str) -> str:
    """``common.workflows.executionRecords.aux_preview_file_prefix``: ``{databaseId}/{file key}/preview``."""
    fk = (asset_file_key or "").strip("/")
    base = database_id or ""
    preview_segment = _AUXILIARY_PREVIEW_PREFIX.rstrip("/")
    if fk:
        return f"{base}/{fk}/{preview_segment}"
    return f"{base}/{preview_segment}"


def output_file_key(location, extension, relative_path):
    """The S3 key the output step lands the output staged at ``relative_path`` (below the run's output files
    folder, without a leading ``/``) at, in the output asset at ``location``.

    The output step sends the upload handler the path with ``extension`` inserted before its file name, with
    a leading ``/`` (``_output_file_path``, ``_completion_request_key``), and the handler reads that as a path
    in the asset (``common.assetLocations.object_key_for_request``); ``_destination_key`` reads it the same
    way. None when it names no file there: no location, a ``..`` segment (which the handler refuses), ``/``
    in a single-file location, or the file of a single-file asset, which the output step refuses to replace
    (``OWN_FILE_OUTPUT_REFUSAL``)."""
    path = "/" + apply_output_path_extension(relative_path, extension)
    if ".." in path.split("/"):
        return None
    key = object_key_for_path(location, path)
    if not key or key == normalize_location(location):
        return None
    return key


def viewer_data_key(database_id, file_key, pipeline_suffix, data_path):
    """The auxiliary-bucket key of ``data_path`` in a file's viewer data: ``aux_preview_file_prefix`` plus the
    pipeline's viewer subfolder when it has one, joined as ``manifestHelper`` joins them for an input file
    (``auxPreviewS3Path``)."""
    prefix = aux_preview_file_prefix(database_id, file_key)
    suffix = (pipeline_suffix or "").strip("/")
    if suffix:
        prefix = f"{prefix}/{suffix}"
    return f"{prefix}/{data_path}"
