#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""constructPipeline turns the sub-state-machine input into the pipeline state: it classifies the file,
applies the Lambda limits, describes the object as ``sys_file`` and pre-writes the analysis manifest
so every later state — including a render task that crashes — finds one at the manifest location."""

import hashlib
import json
import struct
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

import sysgenai_harness as h

AUX_URI = "s3://aux/pipelines/system-genai-metadata/E1/"
MANIFEST_KEY = "pipelines/system-genai-metadata/E1/analysis.json"
CONFIG_KEY = "pipelines/workflowExecutionInputs/E1/pipeline1/config.json"
DEFAULT_CONFIG = {"seedWithExistingMetadata": True, "resolveDependencies": True, "renderViews": 8,
                  "maxTextChars": 12000, "writeAssetKeywords": False, "embeddingIncludeTextExcerpt": True,
                  "writeExtractedMetadata": True, "extractGeoLocation": True, "videoSegmentSeconds": 0,
                  "contentChunking": True,
                  "classificationVocabulary": {"categories": {}, "styles": [], "materials": [], "colors": [],
                                               "allowUnlisted": True}}


def _state(**over):
    state = {
        "jobName": "PipelineJob_20260908_101010_123_abcdef01",
        "externalSfnTaskToken": h.TASK_TOKEN,
        "inputS3AssetFilePath": "s3://abkt/xidM/models/pump.glb",
        "outputS3AssetFilesPath": "s3://abkt/pipelines/sgm/sgm/output/E1/files/",
        "outputS3AssetPreviewPath": "s3://abkt/pipelines/sgm/sgm/output/E1/previews/",
        "outputS3AssetMetadataPath": "s3://abkt/pipelines/sgm/sgm/output/E1/metadata/",
        "outputS3AssetResultsPath": "s3://abkt/pipelines/sgm/sgm/output/E1/results/",
        "inputOutputS3AssetAuxiliaryFilesPath": AUX_URI,
        "inputMetadataS3Location": "s3://abkt/pipelines/workflowExecutionInputs/E1/metadata.json",
        "inputConfigurationS3Location": f"s3://abkt/{CONFIG_KEY}",
        "assetId": "xidM",
        "databaseId": "dbM",
        "bucketId": "bkt-01",
        "relativePath": "/models/pump.glb",
        "versionId": "v1",
        "workflowExecutionId": "E1",
        "orchestrationEventPrefix": "vams.prod.execution.E1.pipeline.P1",
    }
    state.update(over)
    return state


def _ply(*lines):
    return ("ply\nformat binary_little_endian 1.0\n" + "\n".join(lines) + "\nend_header\n").encode("ascii")


def _las(point_count, minor=2):
    header = bytearray(375)
    header[0:4] = b"LASF"
    header[24] = 1
    header[25] = minor
    struct.pack_into("<I", header, 107, point_count)
    return bytes(header)


def _run(state, s3, env=None):
    mod = h.load_handler("constructPipeline", env)
    mod.s3_client = s3
    return mod, mod.lambda_handler(state, MagicMock())


def _s3_with(key, content, content_type="application/octet-stream", config=None, **head_over):
    """An input object with a scripted HeadObject and, unless ``config=False``, the rendered template
    configuration at the state's ``inputConfigurationS3Location``."""
    s3 = h.FakeS3({("abkt", key): content})
    head = {"ContentLength": len(content), "ETag": '"abc123"', "ContentType": content_type, "VersionId": "v1"}
    head.update(head_over)
    s3.heads[("abkt", key)] = head
    if config is not False:
        s3.put_json("abkt", CONFIG_KEY, DEFAULT_CONFIG if config is None else config)
    return s3


def _input_gets(s3, key):
    """The GetObject calls made against the INPUT object (the configuration read is a different key)."""
    return [(bucket, k, kwargs) for bucket, k, kwargs in s3.gets if (bucket, k) == ("abkt", key)]


@pytest.mark.unit
class TestMeshFile:
    def test_state_and_manifest_for_a_blender_mesh(self):
        content = b"glTF" + bytes(range(256)) * 4
        s3 = _s3_with("xidM/models/pump.glb", content, "model/gltf-binary")
        mod, state = _run(_state(), s3)

        assert state["fileClass"] == "mesh"
        assert state["renderBranch"] == "BLENDER"
        assert state["renderSkipped"] is None
        assert state["fileExt"] == ".glb"
        assert state["etag"] == "abc123"
        assert state["fileSize"] == len(content)
        assert state["contentType"] == "model/gltf-binary"
        assert state["versionId"] == "v1"
        assert state["pipelineExecutionId"] == "P1"
        assert state["vectorSearchEnabled"] is True
        assert state["status"] == "STARTING"
        assert state["analysisManifestS3Location"] == f"s3://aux/{MANIFEST_KEY}"
        # The split locations and the template values the branch handlers read from their event.
        assert (state["inputBucket"], state["inputKey"]) == ("abkt", "xidM/models/pump.glb")
        assert (state["auxBucket"], state["auxTempPrefix"]) == ("aux", "pipelines/system-genai-metadata/E1/")
        assert (state["renderViews"], state["maxTextChars"], state["resolveDependencies"]) == (8, 12000, True)
        assert state["extractGeoLocation"] is True
        assert state["maxPointCloudPoints"] == 20_000_000 and state["renderImages"] is True
        assert state["genAiAnalysisEnabled"] is True
        # Every input field survives.
        for key, value in _state().items():
            assert state[key] == value, key

        assert s3.puts == [("aux", MANIFEST_KEY)]
        manifest = s3.json_at("aux", MANIFEST_KEY)
        assert manifest["schemaVersion"] == 1
        assert manifest["fileClass"] == "mesh" and manifest["renderBranch"] == "BLENDER"
        assert manifest["renderImages"] == [] and manifest["textExcerpt"] == ""
        assert manifest["facts"] == {} and manifest["warnings"] == []
        assert manifest["renderSkipped"] is None
        assert list(manifest["attributes"]) == ["sys_file"]
        assert manifest["attributes"]["sys_file"] == {
            "name": "pump.glb", "ext": ".glb", "sizeBytes": len(content),
            "contentType": "model/gltf-binary", "etag": "abc123", "versionId": "v1",
            "detectedFormat": "glb", "sha256": hashlib.sha256(content).hexdigest(),
        }

    def test_head_object_pins_the_manifest_version(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        recorded = MagicMock(side_effect=s3.head_object)
        s3.head_object = recorded
        _run(_state(versionId="v1"), s3)
        assert recorded.call_args.kwargs == {"Bucket": "abkt", "Key": "xidM/models/pump.glb", "VersionId": "v1"}

    def test_an_unversioned_manifest_takes_the_current_version(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", VersionId="current-9")
        recorded = MagicMock(side_effect=s3.head_object)
        s3.head_object = recorded
        _mod, state = _run(_state(versionId=""), s3)
        assert "VersionId" not in recorded.call_args.kwargs
        assert state["versionId"] == "current-9"
        assert s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]["versionId"] == "current-9"

    def test_a_null_version_is_read_at_that_version(self):
        # "null" is the version S3 reports for an object written while versioning was off, and the
        # workflow records it as the version the run reads (#994). It is a real version id: the header,
        # format sniff and digest read it, as the containers do, never the current object.
        content = b"glTF" + bytes(range(64))
        s3 = _s3_with("xidM/models/pump.glb", content, "model/gltf-binary", VersionId="null")
        recorded = MagicMock(side_effect=s3.head_object)
        s3.head_object = recorded
        _mod, state = _run(_state(versionId="null"), s3)
        assert recorded.call_args.kwargs == {"Bucket": "abkt", "Key": "xidM/models/pump.glb", "VersionId": "null"}
        reads = _input_gets(s3, "xidM/models/pump.glb")
        assert reads and all(kwargs.get("VersionId") == "null" for _b, _k, kwargs in reads)
        assert state["versionId"] == "null"
        assert s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]["versionId"] == "null"

    def test_table_decided_extensions_are_read_once_by_range_for_the_format_sniff(self):
        # The classifier does not sniff a table-decided extension; the one ranged read is the header every
        # file's sys_file.detectedFormat comes from, and it is the sniff window, memoised.
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        mod, _state_out = _run(_state(), s3)
        ranges = [kwargs.get("Range") for _b, _k, kwargs in _input_gets(s3, "xidM/models/pump.glb") if kwargs.get("Range")]
        assert ranges == [f"bytes=0-{mod.fileClassifier.SNIFF_BYTES - 1}"]
        assert s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]["detectedFormat"] == "glb"


@pytest.mark.unit
class TestInputConfiguration:
    def test_the_template_values_are_copied_into_the_state(self):
        """The Blender image reads renderViews/maxPointCloudPoints and the media image reads maxTextChars from their EVENT,
        and an ASL cannot read S3, so the operator's template values reach a render task only through
        the state constructPipeline returns."""
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....",
                      config=dict(DEFAULT_CONFIG, renderViews=4, maxTextChars=500, resolveDependencies=False))
        _mod, state = _run(_state(), s3, {"MAX_POINT_CLOUD_POINTS": "5000000"})
        assert (state["renderViews"], state["maxTextChars"], state["resolveDependencies"]) == (4, 500, False)
        assert state["maxPointCloudPoints"] == 5_000_000
        assert state["renderImages"] is True

    def test_a_missing_configuration_yields_the_template_defaults(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", config=False)
        _mod, state = _run(_state(), s3)
        assert (state["renderViews"], state["maxTextChars"], state["resolveDependencies"]) == (8, 12000, True)
        assert state["extractGeoLocation"] is True
        assert state["videoSegmentSeconds"] == 0 and state["contentChunking"] is True

    def test_segment_and_chunking_values_are_copied_for_the_media_branch(self):
        """The media branch decides the video window plan and the full-text capture from its EVENT, so
        VIDEO_SEGMENT_SECONDS and CONTENT_CHUNKING reach it only through these copies; a string rendering of
        either tag is read the same way as the typed literal."""
        s3 = _s3_with("xidM/clips/tour.mp4", b"\x00" * 64, "video/mp4",
                      config=dict(DEFAULT_CONFIG, videoSegmentSeconds=10, contentChunking=False))
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/clips/tour.mp4",
                                  relativePath="/clips/tour.mp4"), s3)
        assert state["videoSegmentSeconds"] == 10 and state["contentChunking"] is False
        assert (state["fileClass"], state["renderBranch"]) == ("video", "MEDIA")
        s3 = _s3_with("xidM/clips/tour.mp4", b"\x00" * 64, "video/mp4",
                      config=dict(DEFAULT_CONFIG, videoSegmentSeconds="10", contentChunking="false"))
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/clips/tour.mp4",
                                  relativePath="/clips/tour.mp4"), s3)
        assert state["videoSegmentSeconds"] == 10 and state["contentChunking"] is False

    def test_extract_geo_location_is_copied_for_the_media_branch(self):
        """The media image's image extractor reads extractGeoLocation from its EVENT to decide whether
        sys_image.exif.gps is written, so the template's EXTRACT_GEO_LOCATION reaches
        it only through this copy."""
        s3 = _s3_with("xidM/photos/site.jpg", b"\xff\xd8\xff\xe1" + b"\x00" * 64, "image/jpeg",
                      config=dict(DEFAULT_CONFIG, extractGeoLocation=False))
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/photos/site.jpg",
                                  relativePath="/photos/site.jpg"), s3)
        assert state["extractGeoLocation"] is False
        assert (state["fileClass"], state["renderBranch"]) == ("image", "MEDIA")
        s3 = _s3_with("xidM/photos/site.jpg", b"\xff\xd8\xff\xe1" + b"\x00" * 64, "image/jpeg",
                      config=dict(DEFAULT_CONFIG, extractGeoLocation="false"))
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/photos/site.jpg"), s3)
        assert state["extractGeoLocation"] is False  # a string rendering of the tag is read the same way


@pytest.mark.unit
class TestResolveDependencies:
    """The Blender and RENDER3D branches let the state's resolveDependencies decide the referenced-file walk,
    so the template value reaches them only through this copy. A configuration rendered from a template
    written before RESOLVE_DEPENDENCIES existed carries includeSiblingFiles, which still decides."""

    def _config(self, **over):
        config = {k: v for k, v in DEFAULT_CONFIG.items() if k != "resolveDependencies"}
        config.update(over)
        return config

    def _resolve(self, config):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", config=config)
        _mod, state = _run(_state(), s3)
        return state

    def test_the_template_value_is_copied(self):
        assert self._resolve(self._config(resolveDependencies=False))["resolveDependencies"] is False
        assert self._resolve(self._config(resolveDependencies=True))["resolveDependencies"] is True

    def test_an_older_customised_template_that_turned_the_walk_off_keeps_it_off(self):
        state = self._resolve(self._config(includeSiblingFiles=False))
        assert state["resolveDependencies"] is False
        state = self._resolve(self._config(includeSiblingFiles="false"))
        assert state["resolveDependencies"] is False

    def test_the_new_key_decides_when_both_are_present(self):
        state = self._resolve(self._config(resolveDependencies=True, includeSiblingFiles=False))
        assert state["resolveDependencies"] is True
        state = self._resolve(self._config(resolveDependencies="false", includeSiblingFiles=True))
        assert state["resolveDependencies"] is False

    def test_neither_key_resolves_dependencies(self):
        assert self._resolve(self._config())["resolveDependencies"] is True

    def test_the_state_carries_only_the_new_key(self):
        state = self._resolve(self._config(includeSiblingFiles=False))
        assert "includeSiblingFiles" not in state


@pytest.mark.unit
class TestNoneBranch:
    def test_proprietary_cad_is_attributes_only(self):
        s3 = _s3_with("xidM/models/bracket.sldprt", b"\x00" * 64)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/bracket.sldprt",
                                  relativePath="/models/bracket.sldprt"), s3)
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("cad", "NONE", "unsupported")
        manifest = s3.json_at("aux", MANIFEST_KEY)
        assert manifest["renderSkipped"] == "unsupported"
        assert list(manifest["attributes"]) == ["sys_file"]

    def test_an_unknown_extension_is_other_on_the_media_branch(self):
        # Any file: the generic probe of the MEDIA image runs, so the branch is MEDIA and nothing is skipped yet.
        s3 = _s3_with("xidM/models/thing.zzz", b"\x00" * 64)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/thing.zzz"), s3)
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("other", "MEDIA", None)
        assert state["fileExt"] == ".zzz"
        manifest = s3.json_at("aux", MANIFEST_KEY)
        assert manifest["renderSkipped"] is None
        assert "detectedFormat" not in manifest["attributes"]["sys_file"]  # 64 zero bytes name no format

    def test_an_unknown_extension_over_the_size_limit_is_never_sent_to_fargate(self):
        # D110: the Lambda render bound is not the MEDIA branch's; the generic probe applies its own bounds.
        s3 = _s3_with("xidM/models/thing.zzz", b"\x00" * 64, ContentLength=5 * 1024 * 1024)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/thing.zzz"), s3,
                           {"MAX_INPUT_FILE_SIZE_MB": "2", "USE_FARGATE_RENDERER": "true"})
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("other", "MEDIA", None)

    def test_a_file_without_extension_reports_none(self):
        s3 = _s3_with("xidM/models/README", b"hello")
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/README"), s3)
        assert state["fileExt"] == "none"
        assert state["fileClass"] == "other"


@pytest.mark.unit
class TestSniffedExtensions:
    def test_a_ply_is_classified_from_one_header_read(self):
        content = _ply("element vertex 8", "property float x", "element face 12")
        s3 = _s3_with("xidM/models/scan.ply", content)
        mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/scan.ply"), s3)
        assert (state["fileClass"], state["renderBranch"]) == ("mesh", "BLENDER")
        ranges = [kwargs["Range"] for _b, _k, kwargs in s3.gets if kwargs.get("Range")]
        assert ranges == [f"bytes=0-{mod.fileClassifier.SNIFF_BYTES - 1}"]

    def test_a_splat_ply_goes_to_render3d(self):
        content = _ply("element vertex 5000", "property float x", "property float f_dc_0")
        s3 = _s3_with("xidM/models/scene.ply", content)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/scene.ply"), s3)
        assert (state["fileClass"], state["renderBranch"]) == ("splat", "RENDER3D")

    def test_a_tileset_json_is_tiles3d(self):
        content = json.dumps({"asset": {"version": "1.1"}, "geometricError": 100, "root": {}}).encode()
        s3 = _s3_with("xidM/tiles/tileset.json", content, "application/json")
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/tiles/tileset.json"), s3)
        assert (state["fileClass"], state["renderBranch"]) == ("tiles3d", "MEDIA")

    @pytest.mark.parametrize("document", [
        {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"name": "plant boundary"},
             "geometry": {"type": "Polygon", "coordinates": [[[-122.34, 47.60], [-122.33, 47.60], [-122.33, 47.61],
                                                              [-122.34, 47.61], [-122.34, 47.60]]]}}]},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [151.2, -33.9]}, "properties": {}},
    ], ids=["feature-collection", "point-feature"])
    def test_a_geojson_file_is_data_for_the_media_branch(self, document):
        """The state and the pre-written manifest carry `data`/MEDIA, the class whose sys_geo footprint the
        catalog promotes to `location`, from one window read of the object."""
        key = "xidM/gis/site.geojson"
        s3 = _s3_with(key, json.dumps(document).encode(), "application/geo+json")
        mod, state = _run(_state(inputS3AssetFilePath=f"s3://abkt/{key}", relativePath="/gis/site.geojson"), s3)
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("data", "MEDIA", None)
        assert state["fileExt"] == ".geojson"
        manifest = s3.json_at("aux", MANIFEST_KEY)
        assert (manifest["fileClass"], manifest["renderBranch"]) == ("data", "MEDIA")
        assert manifest["attributes"]["sys_file"]["ext"] == ".geojson"
        ranges = [kwargs["Range"] for _b, _k, kwargs in _input_gets(s3, key) if kwargs.get("Range")]
        assert ranges == [f"bytes=0-{mod.fileClassifier.SNIFF_BYTES - 1}"]

    def test_an_unreadable_header_classifies_as_other(self):
        s3 = h.FakeS3()
        s3.heads[("abkt", "xidM/models/scan.ply")] = {"ContentLength": 10, "ETag": '"e"',
                                                       "ContentType": "application/octet-stream", "VersionId": "v1"}
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/scan.ply"), s3)
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("other", "MEDIA", None)


@pytest.mark.unit
class TestSizeGate:
    def test_an_oversized_file_skips_the_render(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", ContentLength=3 * 1024 * 1024)
        _mod, state = _run(_state(), s3, {"MAX_INPUT_FILE_SIZE_MB": "2"})
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("mesh", "NONE", "size")
        manifest = s3.json_at("aux", MANIFEST_KEY)
        assert manifest["renderSkipped"] == "size"
        assert manifest["renderBranch"] == "NONE"
        assert any("size" in warning for warning in manifest["warnings"])

    def test_the_fargate_renderer_takes_the_oversized_file(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", ContentLength=3 * 1024 * 1024)
        _mod, state = _run(_state(), s3, {"MAX_INPUT_FILE_SIZE_MB": "2", "USE_FARGATE_RENDERER": "true"})
        assert (state["renderBranch"], state["renderSkipped"]) == ("FARGATE", None)
        assert s3.json_at("aux", MANIFEST_KEY)["renderBranch"] == "FARGATE"

    def test_a_file_at_the_limit_renders(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", ContentLength=2 * 1024 * 1024)
        _mod, state = _run(_state(), s3, {"MAX_INPUT_FILE_SIZE_MB": "2"})
        assert (state["renderBranch"], state["renderSkipped"]) == ("BLENDER", None)

    def test_the_point_cap_reads_the_las_header(self):
        s3 = _s3_with("xidM/scans/site.las", _las(30_000_000))
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/scans/site.las"), s3,
                           {"MAX_POINT_CLOUD_POINTS": "20000000"})
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("pointcloud", "NONE", "size")

    def test_a_point_cloud_under_the_cap_renders(self):
        s3 = _s3_with("xidM/scans/site.las", _las(1_000_000))
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/scans/site.las"), s3)
        assert (state["renderBranch"], state["renderSkipped"]) == ("RENDER3D", None)

    def test_a_point_cloud_without_a_header_count_renders(self):
        s3 = _s3_with("xidM/scans/site.e57", b"ASTM-E57 3D Imaging Data File" + b"\x00" * 64)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/scans/site.e57"), s3)
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("pointcloud", "RENDER3D", None)

    def test_the_point_cap_does_not_apply_to_a_mesh_ply(self):
        content = _ply("element vertex 99000000", "element face 3")
        s3 = _s3_with("xidM/models/big.ply", content)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/big.ply"), s3,
                           {"MAX_POINT_CLOUD_POINTS": "20000000"})
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == ("mesh", "BLENDER", None)

    def test_a_none_branch_is_never_relabelled_size(self):
        s3 = _s3_with("xidM/models/bracket.sldprt", b"\x00" * 64, ContentLength=5 * 1024 * 1024)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/bracket.sldprt"), s3,
                           {"MAX_INPUT_FILE_SIZE_MB": "2", "USE_FARGATE_RENDERER": "true"})
        assert (state["renderBranch"], state["renderSkipped"]) == ("NONE", "unsupported")


# Over the Lambda render bound (MAX_INPUT_FILE_SIZE_MB 2 here, 3 MiB files): each MEDIA-branch class keeps
# the MEDIA branch, whose own bounds apply there; a 3D class goes to Fargate when the renderer is on.
_OVER_LIMIT = 3 * 1024 * 1024
_MEDIA_CLASS_FILES = [
    ("clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, "video"),
    ("track.mp3", b"ID3\x03\x00" + b"\x00" * 64, "audio"),
    ("manual.pdf", b"%PDF-1.7\n" + b"\x00" * 64, "document"),
    ("table.csv", b"a,b,c\n1,2,3\n", "data"),
    ("photo.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "image"),
    ("notes.txt", b"plain text\n", "text"),
    ("bundle.zip", b"PK\x03\x04" + b"\x00" * 64, "other"),
]


@pytest.mark.unit
class TestSizeGateByFileClass:
    """D110: the Lambda render bound (maxInputFileSizeMb) applied to every branch, and with the Fargate
    renderer on any class but `other` went to the Fargate render job, which runs the 3D render image: a
    3 GB video, PDF, CSV or image paid for a Batch job and ended with no extraction, and with the renderer
    off it got sys_file only. The bound is the 3D renders' only; the MEDIA branch keeps every MEDIA class
    and applies its own bounds; only a 3D render branch's file may go to Fargate."""

    @pytest.mark.parametrize("renderer", ["false", "true"])
    @pytest.mark.parametrize("name, head, file_class", _MEDIA_CLASS_FILES,
                             ids=[entry[2] for entry in _MEDIA_CLASS_FILES])
    def test_an_over_limit_media_class_keeps_the_media_branch(self, name, head, file_class, renderer):
        key = f"xidM/files/{name}"
        s3 = _s3_with(key, head, ContentLength=_OVER_LIMIT)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/" + key), s3,
                           {"MAX_INPUT_FILE_SIZE_MB": "2", "USE_FARGATE_RENDERER": renderer})
        assert (state["fileClass"], state["renderBranch"], state["renderSkipped"]) == (file_class, "MEDIA", None)
        manifest = s3.json_at("aux", MANIFEST_KEY)
        assert manifest["renderBranch"] == "MEDIA" and manifest["renderSkipped"] is None
        assert not any("exceeds the Lambda limits" in warning for warning in manifest["warnings"])

    @pytest.mark.parametrize("renderer, expected", [("true", ("FARGATE", None)), ("false", ("NONE", "size"))])
    @pytest.mark.parametrize("name, file_class", [("pump.glb", "mesh"), ("part.step", "cad"),
                                                  ("site.e57", "pointcloud"), ("scene.usdz", "usd")])
    def test_an_over_limit_3d_file_still_goes_to_fargate(self, name, file_class, renderer, expected):
        key = f"xidM/models/{name}"
        s3 = _s3_with(key, b"\x00" * 64, ContentLength=_OVER_LIMIT)
        _mod, state = _run(_state(inputS3AssetFilePath="s3://abkt/" + key), s3,
                           {"MAX_INPUT_FILE_SIZE_MB": "2", "USE_FARGATE_RENDERER": renderer})
        assert state["fileClass"] == file_class
        assert (state["renderBranch"], state["renderSkipped"]) == expected

    def test_only_the_3d_render_branches_may_take_fargate(self):
        mod = h.load_handler("constructPipeline", {"MAX_INPUT_FILE_SIZE_MB": "2", "USE_FARGATE_RENDERER": "true"})
        fc = mod.fileClassifier
        for file_class, branch in set(fc.EXTENSION_CLASSES.values()):
            gated = mod.apply_size_gate(file_class, branch, _OVER_LIMIT, None)
            if branch in (fc.BRANCH_BLENDER, fc.BRANCH_RENDER3D):
                assert gated == (fc.BRANCH_FARGATE, None), (file_class, branch)
            elif branch == fc.BRANCH_MEDIA:
                assert gated == (fc.BRANCH_MEDIA, None), (file_class, branch)
            else:
                assert gated == (fc.BRANCH_NONE, "unsupported"), (file_class, branch)


@pytest.mark.unit
class TestSysFile:
    def test_sha256_is_omitted_above_the_streaming_limit(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....", ContentLength=600 * 1024 * 1024)
        _mod, state = _run(_state(), s3)
        sys_file = s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]
        assert "sha256" not in sys_file
        assert sys_file["sizeBytes"] == 600 * 1024 * 1024
        # The digest was skipped, so the only read of the input object is the ranged header the format
        # sniff takes; no whole-object read. (The list is asserted, not ``all([])``.)
        assert [kwargs.get("Range") for _b, _k, kwargs in _input_gets(s3, "xidM/models/pump.glb")] == [
            f"bytes=0-{_mod.fileClassifier.SNIFF_BYTES - 1}"]

    def test_a_sniffed_file_above_the_limit_is_read_once_by_range(self):
        content = _ply("element vertex 8", "property float x", "element face 12")
        s3 = _s3_with("xidM/models/scan.ply", content, ContentLength=600 * 1024 * 1024)
        mod, _state_out = _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/scan.ply"), s3)
        assert "sha256" not in s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]
        # Exactly one ranged header read and no unranged (whole-object) read.
        assert [kwargs.get("Range") for _b, _k, kwargs in _input_gets(s3, "xidM/models/scan.ply")] == [
            f"bytes=0-{mod.fileClassifier.SNIFF_BYTES - 1}"]

    def test_sha256_is_streamed_for_a_file_within_the_limit(self):
        content = bytes(range(256)) * 1000
        s3 = _s3_with("xidM/models/pump.glb", content)
        _run(_state(), s3)
        sys_file = s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]
        assert sys_file["sha256"] == hashlib.sha256(content).hexdigest()

    def test_vector_search_flag_follows_the_environment(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        _mod, state = _run(_state(), s3, {"VECTOR_SEARCH_ENABLED": "false"})
        assert state["vectorSearchEnabled"] is False


@pytest.mark.unit
class TestSysFileStoredFacts:
    """Every file, whatever its class, records the facts the object itself carries."""

    def test_last_modified_s3_metadata_and_detected_format_are_recorded(self):
        import datetime
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....",
                      LastModified=datetime.datetime(2026, 3, 4, 5, 6, 7, tzinfo=datetime.timezone.utc),
                      Metadata={"recorded-by": "scanner-7", "site": "plant A", "blank": "  "})
        _run(_state(), s3)
        sys_file = s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]
        assert sys_file["lastModified"] == "2026-03-04T05:06:07Z"
        assert sys_file["s3Metadata"] == {"recorded-by": "scanner-7", "site": "plant A"}
        assert sys_file["detectedFormat"] == "glb"

    def test_absent_facts_produce_no_keys(self):
        s3 = _s3_with("xidM/models/thing.zzz", b"\x00\x01\x02\x03" * 16)
        _run(_state(inputS3AssetFilePath="s3://abkt/xidM/models/thing.zzz"), s3)
        sys_file = s3.json_at("aux", MANIFEST_KEY)["attributes"]["sys_file"]
        assert "lastModified" not in sys_file and "s3Metadata" not in sys_file and "detectedFormat" not in sys_file

    def test_s3_metadata_is_bounded(self):
        mod = h.load_handler("constructPipeline")
        head = {"Metadata": {f"k{index:03d}": "v" * 1000 for index in range(80)}}
        recorded = mod.s3_user_metadata(head)
        assert len(recorded) == mod.S3_METADATA_MAX_KEYS
        assert all(len(value) == mod.S3_METADATA_VALUE_MAX_CHARS for value in recorded.values())
        assert sorted(recorded) == sorted(head["Metadata"])[:mod.S3_METADATA_MAX_KEYS]


@pytest.mark.unit
class TestGenAiAnalysisFlag:
    """The GenAI layer switch reaches the state as genAiAnalysisEnabled, and the branches' render switch follows it."""

    def test_on_by_default(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        _mod, state = _run(_state(), s3)
        assert (state["genAiAnalysisEnabled"], state["renderImages"]) == (True, True)

    def test_off_turns_the_renders_off(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        _mod, state = _run(_state(), s3, {"GENAI_ANALYSIS_ENABLED": "false"})
        assert (state["genAiAnalysisEnabled"], state["renderImages"]) == (False, False)
        # The classification and the branch are unchanged: attributes are extracted either way.
        assert (state["fileClass"], state["renderBranch"]) == ("mesh", "BLENDER")


@pytest.mark.unit
class TestAnalysisModelImageInput:
    """ANALYSIS_MODEL_SUPPORTS_IMAGES (bedrockModels.analysisModelSupportsImages): a text-only analysis model
    gets no rendered views, so the branches render none; the analysis still runs on the attributes and text."""

    @pytest.mark.parametrize("file_key,branch", [
        ("xidM/models/pump.glb", "BLENDER"), ("xidM/photos/site.jpg", "MEDIA"), ("xidM/clips/tour.mp4", "MEDIA"),
    ])
    def test_a_text_only_model_turns_the_renders_off(self, file_key, branch):
        s3 = _s3_with(file_key, b"glTF...." if file_key.endswith(".glb") else b"\x00" * 64)
        _mod, state = _run(_state(inputS3AssetFilePath=f"s3://abkt/{file_key}"), s3,
                           {"ANALYSIS_MODEL_SUPPORTS_IMAGES": "false"})
        assert state["renderImages"] is False
        assert state["analysisModelSupportsImages"] is False
        # The analysis layer stays on and the file keeps its branch: attributes and text still reach the model.
        assert state["genAiAnalysisEnabled"] is True
        assert state["renderBranch"] == branch

    @pytest.mark.parametrize("value", [None, "", "true", "TRUE"])
    def test_image_input_is_the_default(self, value):
        env = {} if value is None else {"ANALYSIS_MODEL_SUPPORTS_IMAGES": value}
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        _mod, state = _run(_state(), s3, env)
        assert (state["renderImages"], state["analysisModelSupportsImages"]) == (True, True)

    def test_the_analysis_layer_off_keeps_the_renders_off_whatever_the_model_takes(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        _mod, state = _run(_state(), s3, {"GENAI_ANALYSIS_ENABLED": "false", "ANALYSIS_MODEL_SUPPORTS_IMAGES": "true"})
        assert state["renderImages"] is False


STATUS_KEY = "pipelines/sgm/sgm/output/E1/results/execution.status.json"


@pytest.mark.unit
class TestDeletedInput:
    """#3094: an input deleted before the run reaches this step ends the run with a plain reason instead of a
    raised ClientError whose Lambda error JSON, stack trace included, became the execution's error."""

    @pytest.mark.parametrize("code", ["404", "NoSuchKey", "NoSuchVersion", "NotFound", "405", "MethodNotAllowed"])
    def test_a_missing_input_records_a_plain_reason_and_marks_the_state(self, code):
        s3 = _s3_with("xidM/other/unrelated.txt", b"x")
        s3.head_object = MagicMock(side_effect=h.client_error(code, "Not Found", operation="HeadObject"))
        mod, state = _run(_state(), s3)
        assert state["inputFileMissing"] is True
        status = s3.json_at("abkt", STATUS_KEY)
        assert status == {"status": "FAILED", "error": "InputFileMissing",
                          "cause": "The input file, or the version the run reads, no longer exists; "
                                   "it was deleted or archived before the run started."}
        # Nothing after the head runs: no analysis manifest, no read of the input, no classification.
        assert ("aux", MANIFEST_KEY) not in s3.puts
        assert _input_gets(s3, "xidM/models/pump.glb") == []
        assert "fileClass" not in state and "analysisManifestS3Location" not in state
        # The state keeps what PipelineEndTask reads.
        assert state["externalSfnTaskToken"] == h.TASK_TOKEN and state["jobName"] == _state()["jobName"]
        # The trace goes to this function's log only.
        warning = mod.logger.warning.call_args
        assert warning.kwargs.get("exc_info") is True
        assert "Input file missing: s3://abkt/xidM/models/pump.glb (version v1)" in warning.args[0]

    def test_the_fake_s3s_own_404_for_an_absent_object_takes_the_same_path(self):
        s3 = h.FakeS3()
        s3.put_json("abkt", CONFIG_KEY, DEFAULT_CONFIG)
        _mod, state = _run(_state(versionId=""), s3)
        assert state["inputFileMissing"] is True
        assert s3.json_at("abkt", STATUS_KEY)["error"] == "InputFileMissing"

    @pytest.mark.parametrize("code", ["403", "AccessDenied", "400", "SlowDown"])
    def test_another_head_error_still_raises(self, code):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        s3.head_object = MagicMock(side_effect=h.client_error(code, "nope", operation="HeadObject"))
        mod = h.load_handler("constructPipeline")
        mod.s3_client = s3
        with pytest.raises(ClientError):
            mod.lambda_handler(_state(), MagicMock())
        assert ("abkt", STATUS_KEY) not in s3.puts

    def test_a_present_input_carries_no_marker(self):
        s3 = _s3_with("xidM/models/pump.glb", b"glTF....")
        _mod, state = _run(_state(), s3)
        assert "inputFileMissing" not in state
        assert ("abkt", STATUS_KEY) not in s3.puts
