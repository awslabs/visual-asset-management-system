"""A `.previewFile.` name is checked on the extension after each marker, the last one included.

The API reads a companion's extensions this way (`preview_file_has_allowed_extension` in
backend/backend/common/s3PathPatterns.py), so the CLI refuses the same names before it uploads.
`m.glb.previewFile.png.previewFile.webp` carries `.png` and `.webp`; reading only the text after
the first marker took `x.glb.previewFile.png.previewFile.txt` for a `.png` preview.
"""

import pytest

from vamscli.utils.exceptions import PreviewFileError
from vamscli.utils.file_processor import validate_file_for_upload

NEWLY_REFUSED = [
    ("x.glb.previewFile.png.previewFile.exe", ".exe"),
    ("x.glb.previewFile.png.previewFile.html", ".html"),
    ("x.glb.previewFile.png.previewFile.EXE", ".exe"),
    ("x.glb.previewFile.PNG.previewFile.Html", ".html"),
    ("x.glb.previewFile.png.previewFile.webp.", ".webp."),
    ("x.glb.previewFile.png.previewFile.", "."),
    ("m.glb.previewFile.png.previewFile.webp.previewFile.txt", ".txt"),
]
STILL_REFUSED = [
    "x.previewFile.exe",
    "x.glb.previewFile.",
    "x.glb.previewFile.png.",
    "x.glb.previewFile.exe.previewFile.png",
    "x.previewFile.previewFile.png",
]
ACCEPTED = [
    "a.glb.previewFile.png",
    "a.glb.previewFile.PNG",
    "sub/scan.e57.previewFile.gif",
    "m.glb.previewFile.png.previewFile.webp",
    "m.glb.previewFile.JPG.previewFile.Gif",
]


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "preview.png"
    path.write_bytes(b"test")
    return path


@pytest.mark.parametrize("relative_key,extension", NEWLY_REFUSED)
def test_a_non_image_extension_after_the_last_marker_is_refused(image, relative_key, extension):
    with pytest.raises(PreviewFileError, match=f"unsupported extension '{extension}'"):
        validate_file_for_upload(image, "assetFile", relative_key)


@pytest.mark.parametrize("relative_key", STILL_REFUSED)
def test_a_non_image_extension_after_any_marker_is_still_refused(image, relative_key):
    with pytest.raises(PreviewFileError, match="unsupported extension"):
        validate_file_for_upload(image, "assetFile", relative_key)


@pytest.mark.parametrize("relative_key", ACCEPTED)
def test_an_image_extension_after_every_marker_is_accepted(image, relative_key):
    validate_file_for_upload(image, "assetFile", relative_key)
