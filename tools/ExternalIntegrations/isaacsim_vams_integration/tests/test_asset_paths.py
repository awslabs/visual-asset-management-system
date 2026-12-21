"""An execution's stored input key read against the asset's stored location (mirrors the web helper's cases)."""
import pytest

from vams.connector.isaacsim.asset_paths import stored_key_path_in_asset as path


@pytest.mark.parametrize("key,location,expected", [
    ("/a1/models/x.stl", "a1/", "/models/x.stl"),
    ("a1/models/x.stl", "/a1/", "/models/x.stl"),
    ("/team1/a1/x.stl", "team1/a1/", "/x.stl"),
    ("/db/a1/x.stl", "db/a1/", "/x.stl"),
    ("/a1/", "a1/", "/"),
    # As the backend's relative_path_in: the folder name without its trailing slash is not held by the location
    ("/a1", "a1/", None),
    ("team1/a1", "team1/a1/", None),
    ("/other/x.stl", "a1/", None),
    ("/a10/x.stl", "a1/", None),
    ("/a1/x.stl", "", None),
    ("/a1/x.stl", None, None),
    ("/in/x.glb", "in/x.glb", "/x.glb"),
    ("/in/x.glb.previewFile.png", "in/x.glb", "/x.glb.previewFile.png"),
    ("/in/x.glb/tex/a.png", "in/x.glb", "/tex/a.png"),
    ("/in/x.glb/x.glb", "in/x.glb", "/x.glb/x.glb"),
    ("/in/x.glb/", "in/x.glb", "/"),
    ("/in/y.glb", "in/x.glb", None),
    # A preview whose extension holds .previewFile.: the marker that extends a chain key decides (#2504)
    ("p/m.glb.previewFile.png.previewFile.webp", "p/m.glb", "/m.glb.previewFile.png.previewFile.webp"),
    ("p/m.glb.previewFile.previewFile.z", "p/m.glb", "/m.glb.previewFile.previewFile.z"),
    ("p/m.glb/m.glb.previewFile.png.previewFile.webp", "p/m.glb", "/m.glb/m.glb.previewFile.png.previewFile.webp"),
    ("p/m.glb/.previewFile.png.previewFile.webp", "p/m.glb", "/.previewFile.png.previewFile.webp"),
    ("m.glb.previewFile.png.previewFile.webp", "m.glb", "/m.glb.previewFile.png.previewFile.webp"),
    ("p/a.previewFile.png/m.glb.previewFile.png.previewFile.webp", "p/a.previewFile.png/m.glb",
     "/m.glb.previewFile.png.previewFile.webp"),
    ("p/x.previewFile.png.previewFile.webp", "p/x.previewFile.png", "/x.previewFile.png.previewFile.webp"),
    ("p/.previewFile.x.previewFile.png", "p/.previewFile.x", "/.previewFile.x.previewFile.png"),
    ("p/m.glb.PreviewFile.png", "p/m.glb", None),
    ("p/m.glb.previewFile.png/x", "p/m.glb", None),
])
def test_path_in_asset(key, location, expected):
    assert path(key, location) == expected
