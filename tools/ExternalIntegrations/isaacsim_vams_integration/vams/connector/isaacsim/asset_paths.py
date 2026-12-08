"""A stored file key read against its asset's stored location.

The API stores a workflow execution's input as the file's full bucket key, and the key's shape depends on where
the asset lives: ``/<assetId>/x`` at a bucket root, ``/<prefix>/<assetId>/x`` under a base prefix,
``/<databaseId>/<assetId>/x`` on the database layout, or a path under an existing bucket folder. The key is
therefore never assumed to start with the asset id. It is read against the asset's ``assetLocation.Key`` (from
``assets get``), the same rule as ``storedKeyPathInAsset`` in the web app and ``relative_path_in`` in the
backend (``backend/common/assetLocations.py``). Display only: nothing is built from the result.
"""

_PREVIEW = ".previewFile."


def _file_name(key):
    return key.split("/")[-1] or key


def _split_preview(key):
    index = key.rfind(_PREVIEW)
    if index > 0:
        extension = key[index + len(_PREVIEW):]
        if extension and "/" not in extension:
            return key[:index], key[index:]
    return key, ""


def _chain_depth(location, key):
    """The number of ``<file name>`` segments after the file key when every segment is the file name; else -1."""
    if key == location:
        return 0
    if not key.startswith(location + "/"):
        return -1
    name = _file_name(location)
    segments = key[len(location) + 1:].split("/")
    return len(segments) if all(segment == name for segment in segments) else -1


def _held_by_single_file(key, location):
    return key == location or key.startswith(location + "/") or _split_preview(key)[0] == location


def _single_file_path(key, location):
    """The path, with its leading ``/``, of a key a single-file location holds, as the backend states it."""
    name = _file_name(location)
    depth = _chain_depth(location, key)
    if depth >= 0:
        return "/" + "/".join([name] * (depth + 1))
    body, preview = _split_preview(key)
    depth = _chain_depth(location, body)
    if depth >= 0:
        return "/" + "/".join([name] * (depth + 1)) + preview
    # A key under ``<file key>/``: the companion folder marker is ``/``, and an empty segment is kept (``//x``).
    return key[len(location):]


def stored_key_path_in_asset(stored_key, location_key):
    """The path in the asset (``/models/a.obj``, ``/`` for the asset's own folder) of a stored key, or None
    when the location is unknown or does not hold the key; the caller then shows the key as stored."""
    location = (location_key or "").lstrip("/")
    if not location:
        return None
    body = (stored_key or "").lstrip("/")
    if location.endswith("/"):
        # As the backend: the folder marker (the key with its trailing slash) is the asset's folder; the same
        # name without the slash is not held by the location.
        if body == location:
            return "/"
        return "/" + body[len(location):] if body.startswith(location) else None
    if not _held_by_single_file(body, location):
        return None
    return _single_file_path(body, location)
