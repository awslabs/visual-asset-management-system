# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A COG and its link attributes keep every empty segment of their input's path.

The workflow's output step writes a file staged at ``files/<p>`` to the asset path ``/<p>``. ``//x.tif`` is
its own file (an empty segment after the asset's folder), so its COG is staged at ``files//x.tif.cog.tif``
and the source's link attribute at ``metadata//x.tif.attribute.json``; staging them at ``files/x.tif...``
would write them onto the other file ``/x.tif``. An internal empty segment (``/a//b.tif``) is kept the same
way. Paths without one are staged as before."""

import json

import pytest

from cog_convert_pipeline import convert, core
from cog_convert_pipeline.utils.pipeline import objects
from conftest import fixture_path, requires_gdal
from test_core_flow import BUCKET, _attrs, _definition, world  # noqa: F401

ROOT = "projects/site-a/"

# (manifest relativePath, folder prefix, the COG's key below the files folder, the asset path of the source)
CASES = [
    ("/x.tif", "", "x.tif.cog.tif", "/x.tif"),
    ("//x.tif", "/", "/x.tif.cog.tif", "//x.tif"),
    ("///x.tif", "//", "//x.tif.cog.tif", "///x.tif"),
    ("/a//b.tif", "a//", "a//b.tif.cog.tif", "/a//b.tif"),
    ("/sub/y.tif", "sub/", "sub/y.tif.cog.tif", "/sub/y.tif"),
]


def _location(relative_path):
    return {"relativePath": relative_path, "assetRootS3Key": ROOT, "assetRootBucket": BUCKET}


@pytest.mark.unit
@pytest.mark.parametrize("relative_path, subdir, staged, source", CASES)
def test_the_folder_and_keys_keep_every_empty_segment(relative_path, subdir, staged, source):
    key = ROOT + relative_path[1:]
    name = relative_path.rsplit("/", 1)[1]
    assert convert.relative_subdir(key, "xA1", relative_path) == subdir
    assert convert.key_under("pipelines/p/files/", subdir, convert.derived_output_name(name)) == \
        "pipelines/p/files/" + staged
    assert convert.asset_relative_path(subdir, name) == source


@pytest.mark.unit
def test_a_double_slash_file_beside_its_single_slash_neighbour_keeps_apart():
    names = [convert.key_under("files/", convert.relative_subdir(ROOT + p[1:], "xA1", p), "x.tif.cog.tif")
             for p in ("//x.tif", "/x.tif")]
    assert names == ["files//x.tif.cog.tif", "files/x.tif.cog.tif"]


@pytest.mark.unit
@pytest.mark.parametrize("key, subdir", [("xA1//x.tif", "/"), ("xA1/a//b.tif", "a//"), ("xA1/x.tif", "")])
def test_without_the_location_the_key_keeps_its_empty_segments(key, subdir):
    assert convert.relative_subdir(key, "xA1") == subdir


@pytest.mark.unit
def test_a_skipped_double_slash_file_is_named_at_its_own_path(world):
    # epsg3857.tif is already a COG in EPSG:3857, so the run writes only its skip note, without GDAL.
    fake, tokens = world
    key = ROOT + "/epsg3857.tif"
    fake.put_source(key, fixture_path("epsg3857.tif"))
    out = core.run(_definition(key), input_asset=_location("//epsg3857.tif"))
    assert out.status is objects.PipelineStatus.COMPLETE and tokens.failure == []
    note = json.loads(fake.objects[(BUCKET, "pipelines/p/results/cog-convert-skipped.json")])
    assert note["file"] == "//epsg3857.tif"


@requires_gdal
@pytest.mark.unit
def test_a_double_slash_files_cog_and_links_stay_on_it(world):
    fake, tokens = world
    key = ROOT + "/utm33.tif"
    fake.put_source(key, fixture_path("utm33.tif"))
    out = core.run(_definition(key, version="v-1"), input_asset=_location("//utm33.tif"))
    assert out.status is objects.PipelineStatus.COMPLETE and tokens.failure == []
    assert fake.uploaded == ["pipelines/p/files//utm33.tif.cog.tif"]
    assert _attrs(fake, "pipelines/p/metadata//utm33.tif.cog.tif.attribute.json")["cog_link_cogOf"] == \
        "//utm33.tif"
    assert _attrs(fake, "pipelines/p/metadata//utm33.tif.attribute.json") == {
        "cog_link_cogFile": "//utm33.tif.cog.tif"}
