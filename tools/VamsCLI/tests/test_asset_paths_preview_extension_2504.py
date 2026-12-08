"""A preview whose extension holds ``.previewFile.`` gets the path the backend lists it under (#2504).

``path_in_asset`` repeats the backend's ``relative_path_in`` (backend/backend/common/assetLocations.py): the
key is the preview of the chain key its name extends, whichever ``.previewFile.`` marker that is, so no two
keys of a single-file asset share a path.
"""

import pytest

from vamscli.utils.asset_paths import path_in_asset


@pytest.mark.parametrize("location,key,expected", [
    ("p/m.glb", "p/m.glb.previewFile.png.previewFile.webp", "/m.glb.previewFile.png.previewFile.webp"),
    ("p/m.glb", "p/m.glb.previewFile.previewFile.z", "/m.glb.previewFile.previewFile.z"),
    ("p/m.glb", "p/m.glb/m.glb.previewFile.png.previewFile.webp", "/m.glb/m.glb.previewFile.png.previewFile.webp"),
    ("p/m.glb", "p/m.glb/.previewFile.png.previewFile.webp", "/.previewFile.png.previewFile.webp"),
    ("p/m.glb", "p/m.glb/m.glb.previewFile.png/m.glb.previewFile.webp",
     "/m.glb.previewFile.png/m.glb.previewFile.webp"),
    ("m.glb", "m.glb.previewFile.png.previewFile.webp", "/m.glb.previewFile.png.previewFile.webp"),
    ("p/a.previewFile.png/m.glb", "p/a.previewFile.png/m.glb.previewFile.png.previewFile.webp",
     "/m.glb.previewFile.png.previewFile.webp"),
    ("p/x.previewFile.png", "p/x.previewFile.png.previewFile.webp", "/x.previewFile.png.previewFile.webp"),
    ("p/.previewFile.x", "p/.previewFile.x.previewFile.png", "/.previewFile.x.previewFile.png"),
    ("p/f/", "p/f/m.glb.previewFile.png.previewFile.webp", "/m.glb.previewFile.png.previewFile.webp"),
])
def test_path_in_asset(location, key, expected):
    assert path_in_asset(key, location) == expected
    assert path_in_asset("/" + key, location) == expected


@pytest.mark.parametrize("key", ["p/m.glb.PreviewFile.png", "p/m.glb.previewFile.png/x", "p/m.glb.previewFile."])
def test_a_key_that_is_no_preview_is_not_held(key):
    assert path_in_asset(key, "p/m.glb") is None


def test_no_two_keys_share_a_path():
    keys = ["p/m.glb", "p/m.glb.previewFile.png", "p/m.glb.previewFile.png.previewFile.webp",
            "p/m.glb/m.glb", "p/m.glb/m.glb.previewFile.png", "p/m.glb/m.glb.previewFile.png.previewFile.webp",
            "p/m.glb/.previewFile.png.previewFile.webp", "p/m.glb/m.glb.previewFile.png/m.glb.previewFile.webp"]
    paths = [path_in_asset(key, "p/m.glb") for key in keys]
    assert len(set(paths)) == len(keys)
