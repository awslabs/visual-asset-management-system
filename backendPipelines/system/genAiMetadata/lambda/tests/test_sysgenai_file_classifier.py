#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The classifier's allow list is the viewer catalog, and every listed extension has a class and a
render branch.

The allow list is stored as an explicit literal (a Lambda cannot read the web catalog), so the rule
that derives it — every ``supportedExtensions`` entry of every ``enabled: true`` viewer, the preview
viewer's ``"*"`` excluded, minus ``EXCLUDED_EXTENSIONS`` — is re-derived here from
``web/src/visualizerPlugin/config/viewerConfig.json``. A viewer added without a classifier entry, or
an extension the pipeline lists that neither a viewer serves nor ``ADDITIONAL_EXTENSIONS`` names (the
office formats admitted for their text), fails here rather than at upload time.

The file-type phrases — the words a user types when asking for a kind of file — are embedded in every
file's source text and matched on the query side by the backend's ``fileClassIntent`` module; the two
dicts are pinned equal by reading the backend module by path, the way ``analysisCommon`` pins the
status file name to the backend constant."""

import ast
import importlib.util
import json
import os
import struct

import pytest

import sysgenai_harness as h

fc = h.load_local("fileClassifier")

_FILE_CLASS_INTENT = os.path.join(h.REPO_ROOT, "backend", "backend", "common", "vectorsearch", "fileClassIntent.py")

# The phrase per class, mirrored by the query-side intent vocabulary.
EXPECTED_PHRASES = {
    "mesh": "3D model (mesh)", "usd": "3D model (USD scene)", "cad": "CAD model", "splat": "3D Gaussian splat",
    "pointcloud": "point cloud (LiDAR scan)", "ifc": "BIM building model (IFC)", "tiles3d": "3D Tiles tileset",
    "raster": "georeferenced raster (GeoTIFF)",
    "image": "image (photo or picture)", "video": "video (footage)", "audio": "audio recording",
    "document": "document (PDF or office)", "text": "text file", "data": "data table (spreadsheet)", "other": "file",
}


def _backend_file_class_intent():
    spec = importlib.util.spec_from_file_location("sysgenai_backend_fileClassIntent", _FILE_CLASS_INTENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def catalog_extensions():
    """The allow-list rule (only extensions a viewer serves enter the pipeline) applied to the viewer catalog."""
    extensions = set()
    for viewer in h.catalog_viewers():
        if viewer.get("enabled") is not True:
            continue
        for extension in viewer.get("supportedExtensions", []):
            if extension == "*":
                continue
            extensions.add(extension.lower())
    return extensions


def _ply_header(*lines):
    return ("ply\nformat binary_little_endian 1.0\n" + "\n".join(lines) + "\nend_header\n").encode("ascii")


def _las_header(minor, legacy_count, count_1_4=0):
    header = bytearray(375)
    header[0:4] = b"LASF"
    header[24] = 1
    header[25] = minor
    struct.pack_into("<H", header, 94, 375)
    struct.pack_into("<I", header, 107, legacy_count)
    struct.pack_into("<Q", header, 247, count_1_4)
    return bytes(header)


def _no_sniff(_nbytes):
    raise AssertionError("classify() must not sniff an extension the table decides")


# A GeoJSON FeatureCollection of one Polygon feature, the shape a GIS export writes to a .geojson file.
_FEATURE_COLLECTION = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"name": "plant boundary"},
     "geometry": {"type": "Polygon", "coordinates": [[[-122.34, 47.60], [-122.33, 47.60], [-122.33, 47.61],
                                                      [-122.34, 47.61], [-122.34, 47.60]]]}}]}


@pytest.mark.unit
class TestAllowList:
    def test_the_catalog_rule_is_live(self):
        # Control: a catalog read that returned nothing would make every set comparison below vacuous.
        catalog = catalog_extensions()
        assert len(catalog) >= 80, sorted(catalog)
        assert ".glb" in catalog and ".pdf" in catalog and ".las" in catalog

    def test_allow_list_equals_the_catalog_minus_the_exclusions(self):
        # The viewer catalog, minus the exclusions, plus the formats admitted for their extracted content
        # (the office formats for their text; the ffmpeg-decodable video containers no viewer plays) and
        # the point-cloud formats the 3D render image reads.
        assert set(fc.ALLOW_LIST) == ((catalog_extensions() - fc.EXCLUDED_EXTENSIONS) | set(fc.ADDITIONAL_EXTENSIONS)
                                      | set(fc.ADDITIONAL_POINTCLOUD_EXTENSIONS))
        assert {".avi", ".flv", ".wmv"} <= set(fc.ADDITIONAL_EXTENSIONS)

    def test_exclusions_are_the_robotics_logs_the_extensionless_token_and_parquet(self):
        # The Robotics Data Viewer's formats have no extractor; each one classifies `other`. The catalog's
        # "(none)" token is a file without an extension, which classifies `other` from its empty extension.
        # `.parquet` (the Parquet Table Viewer, an add-on viewer) is a columnar table with no extractor.
        assert fc.NO_EXTENSION_TOKEN == "(none)"
        assert fc.EXCLUDED_EXTENSIONS == {".mcap", ".bag", ".db3", ".ulg", ".ulog", fc.NO_EXTENSION_TOKEN, ".parquet"}
        assert fc.EXCLUDED_EXTENSIONS <= catalog_extensions()
        for extension in fc.EXCLUDED_EXTENSIONS:
            assert extension not in fc.ALLOW_LIST and extension not in fc.EXTENSION_CLASSES
            assert fc.classify(extension, lambda n: b"") == (fc.CLASS_OTHER, fc.OTHER_BRANCH)
        assert fc.classify("", lambda n: b"") == (fc.CLASS_OTHER, fc.OTHER_BRANCH)

    def test_additional_extensions_are_the_formats_no_viewer_serves(self):
        """The office formats join the allow list for their text, the ffmpeg-decodable video containers for
        their stream facts, the GIS containers (GeoPackage, ArcGIS Pro layer file) for their layers and
        extents, and the GeoJSON extension for its features, although no viewer renders them. The tuple is the
        registry literal, none of its members is a viewer extension (the TIFF extensions are served by the
        TIFF/TGA viewer and are not in it), every member is allow-listed, and their classes are document, data,
        document, video three times, then data three times (the `.geojson` one sniffed from a GeoJSON root),
        all on the MEDIA branch."""
        assert fc.ADDITIONAL_EXTENSIONS == (".docx", ".xlsx", ".pptx", ".avi", ".flv", ".wmv", ".gpkg", ".lyrx",
                                            ".geojson")
        assert not set(fc.ADDITIONAL_EXTENSIONS) & catalog_extensions()
        assert set(fc.ADDITIONAL_EXTENSIONS) <= set(fc.ALLOW_LIST)
        head = json.dumps(_FEATURE_COLLECTION).encode()
        assert [fc.classify(extension, lambda n: head) for extension in fc.ADDITIONAL_EXTENSIONS] == [
            (fc.CLASS_DOCUMENT, fc.BRANCH_MEDIA), (fc.CLASS_DATA, fc.BRANCH_MEDIA),
            (fc.CLASS_DOCUMENT, fc.BRANCH_MEDIA), (fc.CLASS_VIDEO, fc.BRANCH_MEDIA),
            (fc.CLASS_VIDEO, fc.BRANCH_MEDIA), (fc.CLASS_VIDEO, fc.BRANCH_MEDIA),
            (fc.CLASS_DATA, fc.BRANCH_MEDIA), (fc.CLASS_DATA, fc.BRANCH_MEDIA), (fc.CLASS_DATA, fc.BRANCH_MEDIA)]
        # Every member but the sniffed one is decided by the table alone.
        assert [extension for extension in fc.ADDITIONAL_EXTENSIONS if extension not in fc.EXTENSION_CLASSES] == [
            ".geojson"]

    def test_tiff_extensions_are_served_by_the_viewer_and_stay_image(self):
        """`.tif`, `.tiff` and `.tga` are served by the TIFF/TGA viewer, so they are on the allow list through the
        viewer catalog, not ADDITIONAL_EXTENSIONS, and classify `image` on the MEDIA branch (any case), with no sniff
        of the bytes. The MEDIA branch promotes a georeferenced TIFF to `raster` after reading its header; the
        class exists and has its phrase."""
        for extension in (".tif", ".tiff", ".tga", ".TIF", ".Tiff"):
            assert fc.classify(extension, lambda n: pytest.fail("a TIFF is not sniffed")) == (
                fc.CLASS_IMAGE, fc.BRANCH_MEDIA)
        assert {".tif", ".tiff", ".tga"} <= set(fc.ALLOW_LIST) and {".tif", ".tiff", ".tga"} <= catalog_extensions()
        assert not {".tif", ".tiff"} & set(fc.ADDITIONAL_EXTENSIONS)
        assert fc.CLASS_RASTER in fc.FILE_CLASSES and fc.FILE_CLASS_PHRASES[fc.CLASS_RASTER]

    def test_geojson_is_allow_listed_although_no_viewer_lists_it(self):
        # Control: no viewer catalog names .geojson, so only ADDITIONAL_EXTENSIONS can admit it.
        assert ".geojson" not in catalog_extensions()
        assert ".geojson" in fc.ALLOW_LIST and ".geojson" in fc.ADDITIONAL_EXTENSIONS
        assert ".geojson" in fc.SNIFFED_EXTENSIONS and ".geojson" not in fc.EXTENSION_CLASSES
        assert fc.JSON_SNIFFED_EXTENSIONS == (".json", ".geojson")
        assert fc.SNIFFED_EXTENSIONS == (".ply", ".json", ".geojson")

    def test_additional_point_cloud_extensions_render_on_the_3d_render_branch(self):
        """PCD, PTX and XYZ are point clouds no viewer serves; the 3D render image reads all three without
        Open3D, so they take RENDER3D like LAS/LAZ/E57 instead of falling to the MEDIA generic probe."""
        assert fc.ADDITIONAL_POINTCLOUD_EXTENSIONS == (".pcd", ".ptx", ".xyz")
        assert not set(fc.ADDITIONAL_POINTCLOUD_EXTENSIONS) & catalog_extensions()
        assert not set(fc.ADDITIONAL_POINTCLOUD_EXTENSIONS) & set(fc.ADDITIONAL_EXTENSIONS)
        for extension in fc.ADDITIONAL_POINTCLOUD_EXTENSIONS:
            assert extension in fc.ALLOW_LIST
            assert fc.classify(extension, lambda n: b"") == (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)

    def test_the_3d_render_image_reads_every_point_cloud_extension_routed_to_it(self):
        """Every point-cloud extension the classifier sends to RENDER3D is one the image's analysis loads."""
        analysis = os.path.join(h.REPO_ROOT, "backendPipelines", "preview", "3dThumbnail", "container",
                                "preview_pipeline", "analysis", "analysis.py")
        with open(analysis, encoding="utf-8") as handle:
            source = handle.read()
        declared = source.split("POINTCLOUD_EXTENSIONS = {", 1)[1].split("}", 1)[0]
        image_extensions = {part.strip().strip('"') for part in declared.split(",") if part.strip()}
        routed = {ext for ext, (cls, branch) in fc.EXTENSION_CLASSES.items()
                  if cls == fc.CLASS_POINTCLOUD and branch == fc.BRANCH_RENDER3D}
        assert routed <= image_extensions, sorted(routed - image_extensions)

    def test_allow_list_is_sorted_finite_and_dotted(self):
        assert fc.ALLOW_LIST == sorted(fc.ALLOW_LIST)
        assert len(fc.ALLOW_LIST) == len(set(fc.ALLOW_LIST))
        for extension in fc.ALLOW_LIST:
            assert extension.startswith("."), extension
            assert extension == extension.lower(), extension
            assert "*" not in extension and "/" not in extension, extension

    def test_every_allow_listed_extension_has_a_class_and_branch(self):
        for extension in fc.ALLOW_LIST:
            if extension in fc.SNIFFED_EXTENSIONS:
                continue
            file_class, branch = fc.EXTENSION_CLASSES[extension]
            assert file_class in fc.FILE_CLASSES and file_class != fc.CLASS_OTHER, extension
            assert branch in fc.RENDER_BRANCHES and branch != fc.BRANCH_FARGATE, extension

    def test_the_table_and_the_sniffed_set_cover_exactly_the_allow_list(self):
        assert set(fc.EXTENSION_CLASSES) | set(fc.SNIFFED_EXTENSIONS) == set(fc.ALLOW_LIST)
        assert not (set(fc.EXTENSION_CLASSES) & set(fc.SNIFFED_EXTENSIONS))

    def test_only_proprietary_cad_routes_to_none_by_extension(self):
        """Every class whose attributes need a format library routes to a branch image; NONE is
        reserved for formats no open library reads (A7). The ``other`` fallback takes MEDIA."""
        none_extensions = {ext for ext, (_cls, branch) in fc.EXTENSION_CLASSES.items()
                           if branch == fc.BRANCH_NONE}
        assert none_extensions == set(fc.PROPRIETARY_CAD_EXTENSIONS)
        for extension in fc.PROPRIETARY_CAD_EXTENSIONS:
            assert fc.EXTENSION_CLASSES[extension] == (fc.CLASS_CAD, fc.BRANCH_NONE)


@pytest.mark.unit
class TestClassifyMatrix:
    @pytest.mark.parametrize("extension,expected", [
        (".png", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)), (".svg", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)),
        # The rasters and the MDL text the viewers gained with #1551; before it they fell to `other`.
        (".webp", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)), (".bmp", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)),
        (".tga", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)), (".tif", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)),
        (".tiff", (fc.CLASS_IMAGE, fc.BRANCH_MEDIA)), (".mdl", (fc.CLASS_TEXT, fc.BRANCH_MEDIA)),
        (".mp4", (fc.CLASS_VIDEO, fc.BRANCH_MEDIA)), (".wav", (fc.CLASS_AUDIO, fc.BRANCH_MEDIA)),
        (".pdf", (fc.CLASS_DOCUMENT, fc.BRANCH_MEDIA)), (".md", (fc.CLASS_TEXT, fc.BRANCH_MEDIA)),
        (".docx", (fc.CLASS_DOCUMENT, fc.BRANCH_MEDIA)), (".pptx", (fc.CLASS_DOCUMENT, fc.BRANCH_MEDIA)),
        (".xlsx", (fc.CLASS_DATA, fc.BRANCH_MEDIA)),
        (".html", (fc.CLASS_TEXT, fc.BRANCH_MEDIA)), (".csv", (fc.CLASS_DATA, fc.BRANCH_MEDIA)),
        (".fcs", (fc.CLASS_DATA, fc.BRANCH_MEDIA)),
        (".glb", (fc.CLASS_MESH, fc.BRANCH_BLENDER)), (".gltf", (fc.CLASS_MESH, fc.BRANCH_BLENDER)),
        (".fbx", (fc.CLASS_MESH, fc.BRANCH_BLENDER)), (".obj", (fc.CLASS_MESH, fc.BRANCH_BLENDER)),
        (".dae", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)), (".stl", (fc.CLASS_MESH, fc.BRANCH_BLENDER)),
        (".3ds", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)), (".3mf", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)),
        (".wrl", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)), (".off", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)),
        (".amf", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)), (".3dm", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)),
        (".bim", (fc.CLASS_MESH, fc.BRANCH_RENDER3D)),
        (".usd", (fc.CLASS_USD, fc.BRANCH_BLENDER)), (".usdz", (fc.CLASS_USD, fc.BRANCH_BLENDER)),
        (".stp", (fc.CLASS_CAD, fc.BRANCH_RENDER3D)), (".step", (fc.CLASS_CAD, fc.BRANCH_RENDER3D)),
        (".iges", (fc.CLASS_CAD, fc.BRANCH_RENDER3D)), (".brep", (fc.CLASS_CAD, fc.BRANCH_RENDER3D)),
        (".sldprt", (fc.CLASS_CAD, fc.BRANCH_NONE)), (".x_t", (fc.CLASS_CAD, fc.BRANCH_NONE)),
        (".las", (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)), (".laz", (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)),
        (".e57", (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)),
        (".pcd", (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)), (".ptx", (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)),
        (".xyz", (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)),
        (".spz", (fc.CLASS_SPLAT, fc.BRANCH_RENDER3D)), (".sog", (fc.CLASS_SPLAT, fc.BRANCH_RENDER3D)),
        (".splat", (fc.CLASS_SPLAT, fc.BRANCH_RENDER3D)), (".lcc", (fc.CLASS_SPLAT, fc.BRANCH_RENDER3D)),
        (".ksplat", (fc.CLASS_SPLAT, fc.BRANCH_RENDER3D)),
        (".ifc", (fc.CLASS_IFC, fc.BRANCH_RENDER3D)), (".ifczip", (fc.CLASS_IFC, fc.BRANCH_RENDER3D)),
    ])
    def test_table_decided_extensions(self, extension, expected):
        assert fc.classify(extension, _no_sniff) == expected

    def test_classification_is_case_insensitive(self):
        assert fc.classify(".GLB", _no_sniff) == (fc.CLASS_MESH, fc.BRANCH_BLENDER)

    def test_collada_renders_in_the_3d_render_image(self):
        # Blender 5.0 removed its COLLADA importer; the 3D render image reads .dae with its hardened loader.
        assert fc.classify(".dae", _no_sniff) == (fc.CLASS_MESH, fc.BRANCH_RENDER3D)
        assert fc.classify(".DAE", _no_sniff) == (fc.CLASS_MESH, fc.BRANCH_RENDER3D)

    def test_every_extension_routed_to_blender_has_a_blender_importer(self):
        """A Blender upgrade that drops an importer must move the extension to another branch: an
        extension routed to BLENDER without an entry in renderScene.py's IMPORT_DISPATCH ends every run of
        that format in "Blender import failed"."""
        source = os.path.join(h.REPO_ROOT, "backendPipelines", "system", "genAiMetadata", "containers",
                              "blender", "renderScene.py")
        tree = ast.parse(open(source, encoding="utf-8").read())
        dispatch = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                        and any(getattr(target, "id", None) == "IMPORT_DISPATCH" for target in node.targets))
        importable = {key.value for key in dispatch.keys}
        assert {".glb", ".usd"} <= importable, "control: the dispatch keys were parsed"
        routed = {ext for ext, (_cls, branch) in fc.EXTENSION_CLASSES.items() if branch == fc.BRANCH_BLENDER}
        routed |= {".ply"}  # a mesh PLY is routed to BLENDER by its header
        assert routed - importable == set()

    def test_unknown_or_missing_extension_is_other_on_the_media_branch(self):
        # Any file gets its stored attributes: `other` takes the MEDIA image's generic probe, never NONE.
        assert fc.OTHER_BRANCH == fc.BRANCH_MEDIA
        assert fc.classify(".zzz", _no_sniff) == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)
        assert fc.classify("", _no_sniff) == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)
        assert fc.classify(None, _no_sniff) == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)


@pytest.mark.unit
class TestPlySniff:
    def test_faces_make_a_mesh(self):
        header = _ply_header("element vertex 8", "property float x", "element face 12",
                             "property list uchar int vertex_indices")
        assert fc.classify(".ply", lambda n: header) == (fc.CLASS_MESH, fc.BRANCH_BLENDER)

    def test_spherical_harmonics_make_a_splat(self):
        header = _ply_header("element vertex 5000", "property float x", "property float f_dc_0",
                             "property float opacity")
        assert fc.classify(".ply", lambda n: header) == (fc.CLASS_SPLAT, fc.BRANCH_RENDER3D)

    def test_vertices_alone_make_a_point_cloud(self):
        header = _ply_header("element vertex 5000", "property float x", "property uchar red")
        assert fc.classify(".ply", lambda n: header) == (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)

    def test_zero_faces_is_not_a_mesh(self):
        header = _ply_header("element vertex 5000", "property float x", "element face 0")
        assert fc.classify(".ply", lambda n: header) == (fc.CLASS_POINTCLOUD, fc.BRANCH_RENDER3D)

    def test_an_unparsable_header_is_other(self):
        assert fc.classify(".ply", lambda n: b"\x00\x01not a ply") == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)
        assert fc.classify(".ply", lambda n: b"") == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)

    def test_the_sniff_is_asked_for_the_window_size(self):
        seen = []

        def sniff(nbytes):
            seen.append(nbytes)
            return _ply_header("element vertex 1", "element face 1")

        fc.classify(".ply", sniff)
        assert seen == [fc.SNIFF_BYTES]

    def test_vertex_count_is_read_for_the_point_cap(self):
        header = _ply_header("element vertex 123456", "property float x")
        assert fc.point_count_from_header(".ply", header) == 123456


@pytest.mark.unit
class TestJsonSniff:
    def test_a_tileset_root_is_tiles3d(self):
        head = json.dumps({"asset": {"version": "1.1"}, "geometricError": 500, "root": {}}).encode()
        assert fc.classify(".json", lambda n: head) == (fc.CLASS_TILES3D, fc.BRANCH_MEDIA)

    def test_a_truncated_tileset_is_still_tiles3d(self):
        head = (json.dumps({"asset": {"version": "1.1"}, "geometricError": 500, "root": {"children": []}})
                .encode()[:-12])
        assert fc.classify(".json", lambda n: head) == (fc.CLASS_TILES3D, fc.BRANCH_MEDIA)

    def test_ordinary_json_is_text(self):
        head = json.dumps({"name": "config", "values": [1, 2, 3]}).encode()
        assert fc.classify(".json", lambda n: head) == (fc.CLASS_TEXT, fc.BRANCH_MEDIA)

    def test_undecodable_bytes_are_other(self):
        assert fc.classify(".json", lambda n: b"\xff\xfe\x00\x00\x80") == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)

    def test_an_array_root_is_text(self):
        assert fc.classify(".json", lambda n: b"[1, 2, 3]") == (fc.CLASS_TEXT, fc.BRANCH_MEDIA)

    def test_a_geojson_feature_collection_is_data(self):
        head = json.dumps({"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [8.5, 47.4]}, "properties": {}}]}).encode()
        assert fc.classify(".json", lambda n: head) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)

    def test_a_bare_geojson_geometry_or_feature_is_data(self):
        polygon = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
        assert fc.classify(".json", lambda n: json.dumps(polygon).encode()) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)
        feature = {"type": "Feature", "geometry": polygon, "properties": {"name": "plot"}}
        assert fc.classify(".json", lambda n: json.dumps(feature).encode()) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)

    def test_a_truncated_feature_collection_is_still_data(self):
        head = json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": None}] * 40}).encode()[:-30]
        assert fc.classify(".json", lambda n: head) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)

    def test_a_type_key_that_is_not_geojson_is_text(self):
        # "type" alone is not a GeoJSON marker; the value must be one of the closed set the media image consults too.
        head = json.dumps({"type": "config", "values": [1]}).encode()
        assert fc.classify(".json", lambda n: head) == (fc.CLASS_TEXT, fc.BRANCH_MEDIA)
        assert fc.GEOJSON_ROOT_TYPES == frozenset({"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon",
                                                   "MultiPolygon", "GeometryCollection", "Feature", "FeatureCollection"})

    def test_a_geojson_type_without_its_member_key_is_text(self):
        # The media branch's geo.is_geojson applies the same member-key rule to the whole root.
        for root in ({"type": "Point"}, {"type": "Feature", "properties": {}}, {"type": "FeatureCollection"},
                     {"type": "GeometryCollection"}):
            assert fc.classify(".json", lambda n, r=root: json.dumps(r).encode()) == (fc.CLASS_TEXT, fc.BRANCH_MEDIA)

    def test_json_outcomes_are_exactly_the_media_branch_hand_off_set(self):
        """The media image's handler reclassifies a text .json to tiles3d, data or other; this sniff
        decides the same four outcomes so state and manifest never disagree before the branch runs."""
        heads = [
            json.dumps({"asset": {"version": "1.1"}, "geometricError": 1, "root": {}}).encode(),
            json.dumps({"type": "FeatureCollection", "features": []}).encode(),
            json.dumps({"type": "MultiPolygon", "coordinates": []}).encode(),
            json.dumps({"type": "Point"}).encode(),  # a type word without its member key is text
            json.dumps({"hello": "world"}).encode(), b"[1]", b"not json at all", b"\xff\xfe",
        ]
        outcomes = {fc.classify(".json", lambda n, h=head: h) for head in heads}
        assert outcomes == {(fc.CLASS_TILES3D, fc.BRANCH_MEDIA), (fc.CLASS_DATA, fc.BRANCH_MEDIA),
                            (fc.CLASS_TEXT, fc.BRANCH_MEDIA), (fc.CLASS_OTHER, fc.BRANCH_MEDIA)}


@pytest.mark.unit
class TestGeojsonSniff:
    """A `.geojson` is decided by the `.json` rule: a GeoJSON root is data on the MEDIA branch (whose text
    extractor writes sys_geo, promoted to `location`), a tileset root tiles3d, any other JSON text, bytes that
    are not UTF-8 other."""

    def test_a_feature_collection_is_data_from_one_window_read(self):
        asked = []

        def sniff(nbytes):
            asked.append(nbytes)
            return json.dumps(_FEATURE_COLLECTION).encode()

        assert fc.classify(".geojson", sniff) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)
        assert asked == [fc.SNIFF_BYTES]

    def test_a_point_feature_and_a_bare_geometry_are_data(self):
        point = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [151.2, -33.9]},
                 "properties": {"name": "Sydney"}}
        assert fc.classify(".geojson", lambda n: json.dumps(point).encode()) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)
        bare = {"type": "MultiPolygon", "coordinates": []}
        assert fc.classify(".geojson", lambda n: json.dumps(bare).encode()) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)

    def test_a_truncated_feature_collection_is_still_data(self):
        head = json.dumps({"type": "FeatureCollection", "features": [_FEATURE_COLLECTION["features"][0]] * 400}
                          ).encode()[:fc.SNIFF_BYTES]
        assert len(head) == fc.SNIFF_BYTES
        assert fc.classify(".geojson", lambda n: head) == (fc.CLASS_DATA, fc.BRANCH_MEDIA)

    def test_a_tileset_shaped_root_is_tiles3d(self):
        head = json.dumps({"asset": {"version": "1.1"}, "geometricError": 500, "root": {}}).encode()
        assert fc.classify(".geojson", lambda n: head) == (fc.CLASS_TILES3D, fc.BRANCH_MEDIA)

    def test_plain_json_is_text(self):
        for head in (json.dumps({"name": "config"}).encode(), b"[1, 2, 3]", json.dumps({"type": "Point"}).encode(),
                     b"not json at all"):
            assert fc.classify(".geojson", lambda n, h=head: h) == (fc.CLASS_TEXT, fc.BRANCH_MEDIA), head

    def test_bytes_that_are_not_utf8_are_other(self):
        assert fc.classify(".geojson", lambda n: b"\xff\xfe\x00\x00\x80") == (fc.CLASS_OTHER, fc.BRANCH_MEDIA)

    def test_every_head_classifies_as_it_does_for_json(self):
        """One rule for both extensions, whatever the case of the extension, so the state the classifier writes
        for a `.geojson` is the one the media image re-derives."""
        heads = [
            json.dumps(_FEATURE_COLLECTION).encode(),
            json.dumps({"asset": {"version": "1.1"}, "geometricError": 1, "root": {}}).encode(),
            json.dumps({"type": "Point"}).encode(), json.dumps({"hello": "world"}).encode(), b"[1]",
            b"not json at all", b"\xff\xfe",
        ]
        for head in heads:
            expected = fc.classify(".json", lambda n, h=head: h)
            for extension in (".geojson", ".GeoJSON", ".GEOJSON"):
                assert fc.classify(extension, lambda n, h=head: h) == expected, (extension, head)
        outcomes = {fc.classify(".geojson", lambda n, h=head: h) for head in heads}
        assert outcomes == {(fc.CLASS_TILES3D, fc.BRANCH_MEDIA), (fc.CLASS_DATA, fc.BRANCH_MEDIA),
                            (fc.CLASS_TEXT, fc.BRANCH_MEDIA), (fc.CLASS_OTHER, fc.BRANCH_MEDIA)}


@pytest.mark.unit
class TestLasHeader:
    def test_legacy_count_for_las_1_2(self):
        assert fc.las_point_count(_las_header(2, 4_000_000)) == 4_000_000

    def test_1_4_count_wins_when_present(self):
        assert fc.las_point_count(_las_header(4, 0, 25_000_000)) == 25_000_000

    def test_1_4_falls_back_to_legacy_when_the_extended_count_is_zero(self):
        assert fc.las_point_count(_las_header(4, 900, 0)) == 900

    def test_not_a_las_file_yields_none(self):
        assert fc.las_point_count(b"ply\nformat ascii 1.0\n") is None
        assert fc.las_point_count(b"LASF") is None

    def test_point_count_from_header_routes_by_extension(self):
        header = _las_header(2, 42)
        assert fc.point_count_from_header(".laz", header) == 42
        assert fc.point_count_from_header(".e57", header) is None
        assert fc.point_count_from_header(".glb", header) is None


@pytest.mark.unit
class TestFileClassPhrases:
    def test_every_class_has_a_phrase(self):
        """One phrase per class, ``other`` included, and the vocabulary is exactly this set — the embedding
        step indexes the dict by the manifest's class, so a class without a phrase would fail at run time."""
        assert set(fc.FILE_CLASS_PHRASES) == set(fc.FILE_CLASSES)
        assert fc.FILE_CLASS_PHRASES == EXPECTED_PHRASES

    def test_phrases_match_the_query_side_vocabulary(self):
        """Restated, not imported (pipeline code cannot import the backend package): the backend's
        fileClassIntent module carries the same dict for the search API's type-word matching, so a phrase
        changed on one side only would embed words the query side no longer recognises."""
        assert os.path.isfile(_FILE_CLASS_INTENT), (
            f"{_FILE_CLASS_INTENT} is missing: the query-side file-type intent module has not landed; "
            "the phrases this pipeline embeds must match the ones the search API recognises")
        backend = _backend_file_class_intent()
        assert hasattr(backend, "FILE_CLASS_PHRASES"), "fileClassIntent.py has no FILE_CLASS_PHRASES"
        assert fc.FILE_CLASS_PHRASES == backend.FILE_CLASS_PHRASES


@pytest.mark.unit
class TestDetectFormat:
    """The magic-byte sniff every file's sys_file.detectedFormat comes from: no dependency, header only."""

    @pytest.mark.parametrize("head,expected", [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 20, "png"),
        (b"\xff\xd8\xff\xe1" + b"\x00" * 20, "jpeg"),
        (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3", "pdf"),
        (b"PK\x03\x04" + b"\x00" * 26, "zip"),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", "wav"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "webp"),
        (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00", "mp4"),
        (b"\x00\x00\x00\x18ftypM4A \x00\x00\x02\x00", "m4a"),
        (b"\x00\x00\x00\x18ftypheic\x00\x00\x02\x00", "heif"),
        (b"\x1aE\xdf\xa3" + b"\x00" * 8, "matroska"),
        (b"glTF\x02\x00\x00\x00", "glb"),
        (b"Kaydara FBX Binary  \x00", "fbx"),
        (b"PXR-USDC" + b"\x00" * 8, "usdc"),
        (b"ply\nformat binary_little_endian 1.0\n", "ply"),
        (b"LASF" + b"\x00" * 200, "las"),
        (b"\x1f\x8b\x08\x00" + b"\x00" * 8, "gzip"),
        (b"#!/bin/sh\necho hi\n", "script"),
        (b"<?xml version=\"1.0\"?><a/>", "xml"),
        (b"\xef\xbb\xbfhello", "utf8-text"),
        (b"plain words and\nlines\n", "utf8-text"),
        (b"MZ\x90\x00\x03\x00\x00\x00\x04\x00", "pe"),
    ])
    def test_signatures(self, head, expected):
        assert fc.detect_format(head) == expected

    def test_a_tar_block_is_recognised_at_its_magic_offset(self):
        head = bytearray(b"\x00" * 512)
        head[0:4] = b"file"
        head[257:262] = b"ustar"
        assert fc.detect_format(bytes(head)) == "tar"

    def test_text_starting_with_a_two_byte_signature_stays_text(self):
        # "BM" and "MZ" are two bytes; a text file beginning with those letters is text.
        assert fc.detect_format(b"MZ is a text label\nline two\n") == "utf8-text"
        assert fc.detect_format(b"BMW manual\n") == "utf8-text"

    def test_bytes_no_entry_fits_are_none(self):
        assert fc.detect_format(b"") is None
        assert fc.detect_format(b"\x00\x01\x02\x03\xfe\xfd") is None

    def test_a_multibyte_character_cut_at_the_sample_end_is_still_text(self):
        sample = ("é" * 2047).encode("utf-8") + b"\xc3"  # a lone lead byte at the very end
        assert fc.detect_format(sample) == "utf8-text"
