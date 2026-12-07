"""The path in its asset of a key the API returns as the file's full bucket key (#2353).

A workflow execution's ``inputAssetFileKey`` is the input file's full key in the asset bucket, so its
form depends on where the registration puts the asset's folder: ``/{assetId}/x`` at the root of an
``{assetId}`` registration, ``/team1/{assetId}/x`` under a base prefix, ``/{databaseId}/{assetId}/x`` on
the database layout, or a path under an existing bucket folder. Read against the asset's stored
location (``assetLocation.Key``) it becomes the path the file has in the asset.

This is the rule of ``storedKeyPathInAsset`` in ``web/src/common/assetPaths.ts``, of
``relative_path_in`` in ``backend/backend/common/assetLocations.py`` and of VamsCLI's
``vamscli/utils/asset_paths.py``, which this connector does not import; keep them in step.
"""

from typing import Optional, Tuple

_PREVIEW_FILE_PATTERN = ".previewFile."


def _file_name(key: str) -> str:
    return key.split("/")[-1] or key


def _split_preview(key: str) -> Tuple[str, str]:
    """``(base, ".previewFile.{ext}")`` for a preview key, else ``(key, "")``."""
    index = key.rfind(_PREVIEW_FILE_PATTERN)
    if index > 0:
        extension = key[index + len(_PREVIEW_FILE_PATTERN):]
        if extension and "/" not in extension:
            return key[:index], key[index:]
    return key, ""


def _chain_depth(location: str, key: str) -> int:
    """How many ``{file name}`` segments follow the file key when every segment is the file name, else -1."""
    if key == location:
        return 0
    if not key.startswith(f"{location}/"):
        return -1
    name = _file_name(location)
    segments = key[len(location) + 1:].split("/")
    return len(segments) if all(segment == name for segment in segments) else -1


def _held_by_single_file(key: str, location: str) -> bool:
    return key == location or key.startswith(f"{location}/") or _split_preview(key)[0] == location


def _single_file_path(key: str, location: str) -> str:
    name = _file_name(location)
    # The whole key first: a file named like a preview (``x.previewFile.png``) is a chain key itself.
    depth = _chain_depth(location, key)
    if depth >= 0:
        return "/".join([name] * (depth + 1))
    body, preview = _split_preview(key)
    depth = _chain_depth(location, body)
    if depth >= 0:
        return "/".join([name] * (depth + 1)) + preview
    # Every other key under the file key keeps the path after it; the companion folder marker
    # ``{key}/`` is the asset's folder itself.
    return key[len(location) + 1:] or "/"


def stored_key_path_in_asset(stored_key: Optional[str], asset_location_key: Optional[str]) -> Optional[str]:
    """The path in the asset (``/models/a.obj``, ``/`` for the asset's folder itself) of a full bucket
    key, with or without a leading ``/``. None when the location is unknown or does not hold the key:
    the caller then shows the key as stored, never a path guessed from the asset id."""
    location = (asset_location_key or "").lstrip("/")
    if not location:
        return None
    body = (stored_key or "").lstrip("/")
    if location.endswith("/"):
        if body in (location, location[:-1]):
            return "/"
        return f"/{body[len(location):]}" if body.startswith(location) else None
    if not _held_by_single_file(body, location):
        return None
    path = _single_file_path(body, location)
    return path if path == "/" else f"/{path}"
