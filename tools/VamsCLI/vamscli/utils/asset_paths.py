"""Path in an asset for a stored bucket key (#2353).

A workflow execution stores each input file as ``inputAssetFileKey``, the file's full bucket key. Its form
depends on where the asset's folder is registered (``/{assetId}/x``, ``/team1/{assetId}/x``,
``/{databaseId}/{assetId}/x``, or a folder on an existing bucket). The text output shows the path in the
asset instead, read against the asset's stored location (``assetLocation.Key``) the way the web app and the
backend (``relative_path_in`` in backend/backend/common/assetLocations.py) read it.
"""

from typing import Any, Callable, Dict, Optional, Tuple

PREVIEW_FILE_PATTERN = ".previewFile."


def _file_name(location: str) -> str:
    return location.rsplit("/", 1)[-1]


def _split_preview(key: str) -> Tuple[str, str]:
    """``(base, '.previewFile.{ext}')`` for a preview key, else ``(key, '')``."""
    index = key.rfind(PREVIEW_FILE_PATTERN)
    if index > 0:
        extension = key[index + len(PREVIEW_FILE_PATTERN):]
        if extension and "/" not in extension:
            return key[:index], key[index:]
    return key, ""


def _chain_depth(location: str, key: str) -> Optional[int]:
    """``n`` when ``key`` is the location followed by ``n`` segments named like its file, else None."""
    if key == location:
        return 0
    if not key.startswith(location + "/"):
        return None
    name = _file_name(location)
    segments = key[len(location) + 1:].split("/")
    return len(segments) if all(segment == name for segment in segments) else None


def _contains(location: str, key: str) -> bool:
    if location.endswith("/"):
        return key.startswith(location)
    if key == location or key.startswith(location + "/"):
        return True
    stem = location + PREVIEW_FILE_PATTERN
    extension = key[len(stem):]
    return key.startswith(stem) and bool(extension) and "/" not in extension


def path_in_asset(stored_key: Optional[str], asset_location_key: Optional[str]) -> Optional[str]:
    """The path in the asset (leading ``/``, ``/`` for the asset's folder) of a stored bucket key.

    Returns None when the location is unknown or does not hold the key; callers then show the key as
    stored and never a path guessed from the asset id.
    """
    location = (asset_location_key or "").lstrip("/")
    key = (stored_key or "").lstrip("/")
    if not location or not key:
        return None
    if not _contains(location, key):
        # A folder location also holds its own marker written without the trailing slash.
        if location.endswith("/") and key == location[:-1]:
            return "/"
        return None
    if location.endswith("/"):
        return "/" + key[len(location):]
    name = _file_name(location)
    depth = _chain_depth(location, key)
    if depth is not None:
        return "/" + "/".join([name] * (depth + 1))
    body, preview = _split_preview(key)
    depth = _chain_depth(location, body)
    if depth is not None:
        return "/" + "/".join([name] * (depth + 1)) + preview
    rest = key[len(location):]
    return rest if rest != "/" else "/"


class AssetPathResolver:
    """Resolves stored keys to paths in their asset, with one asset lookup per asset per command."""

    def __init__(self, fetch_asset: Callable[[str, str, bool], Dict[str, Any]]):
        self._fetch_asset = fetch_asset
        self._locations: Dict[Tuple[str, str], Optional[str]] = {}

    def location_key(self, database_id: Optional[str], asset_id: Optional[str]) -> Optional[str]:
        if not database_id or not asset_id:
            return None
        ref = (database_id, asset_id)
        if ref not in self._locations:
            try:
                asset = self._fetch_asset(database_id, asset_id, True) or {}
                asset = asset.get("message", asset) if isinstance(asset.get("message"), dict) else asset
                location = asset.get("assetLocation") or {}
                self._locations[ref] = location.get("Key") if isinstance(location, dict) else None
            except Exception:
                # The asset cannot be read (denied, deleted): the key is shown as stored.
                self._locations[ref] = None
        return self._locations[ref]

    def path(self, database_id: Optional[str], asset_id: Optional[str],
             stored_key: Optional[str]) -> Optional[str]:
        return path_in_asset(stored_key, self.location_key(database_id, asset_id))

    def describe(self, database_id: Optional[str], asset_id: Optional[str],
                 stored_key: Optional[str]) -> str:
        """The path in the asset, or ``(stored key: ...)`` when it cannot be resolved."""
        if not stored_key:
            return ""
        path = self.path(database_id, asset_id, stored_key)
        return path if path is not None else f"  (stored key: {stored_key})"
