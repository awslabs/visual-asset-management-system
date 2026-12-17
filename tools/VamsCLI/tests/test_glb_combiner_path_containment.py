"""find_downloaded_glb only returns files inside the download folder."""

import os
import sys

import pytest

from vamscli.utils.glb_combiner import GLBCombineError, find_downloaded_glb


@pytest.fixture
def dirs(tmp_path):
    temp_dir = tmp_path / "download"
    temp_dir.mkdir()
    outside = tmp_path / "secret.glb"
    outside.write_bytes(b"outside")
    return temp_dir, outside


def _info(**kw):
    base = {"assetid": "asset1", "relativePath": "", "key": "", "fileName": ""}
    base.update(kw)
    return base


def test_normal_nested_path_is_found(dirs):
    temp_dir, _ = dirs
    target = temp_dir / "asset1" / "sub" / "part.glb"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    assert find_downloaded_glb(str(temp_dir), _info(relativePath="/sub/part.glb")) == str(target)


def test_bare_file_name_fallback_still_works(dirs):
    temp_dir, _ = dirs
    (temp_dir / "part.glb").write_bytes(b"x")
    assert find_downloaded_glb(str(temp_dir), _info(fileName="part.glb")) == str(temp_dir / "part.glb")


def test_dotdot_relative_path_is_refused(dirs):
    temp_dir, outside = dirs
    (temp_dir / "asset1").mkdir()
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(relativePath="../../secret.glb"))


@pytest.mark.parametrize("field", ["key", "fileName"])
def test_dotdot_key_or_file_name_is_refused(dirs, field):
    temp_dir, outside = dirs
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(**{field: "../secret.glb"}))


def test_dotdot_asset_id_is_refused(dirs):
    temp_dir, outside = dirs
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(assetid="..", relativePath="secret.glb"))


def test_absolute_key_does_not_reach_outside_file(dirs):
    temp_dir, outside = dirs
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(key=str(outside)))


def test_backslash_dotdot_is_refused(dirs):
    temp_dir, _ = dirs
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(relativePath="..\\..\\secret.glb"))


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlink_leading_outside_is_refused(dirs):
    temp_dir, outside = dirs
    os.symlink(outside, temp_dir / "link.glb")
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(key="link.glb"))


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinked_directory_leading_outside_is_refused(dirs):
    temp_dir, outside = dirs
    os.symlink(outside.parent, temp_dir / "asset1", target_is_directory=True)
    with pytest.raises(GLBCombineError):
        find_downloaded_glb(str(temp_dir), _info(relativePath="secret.glb"))
