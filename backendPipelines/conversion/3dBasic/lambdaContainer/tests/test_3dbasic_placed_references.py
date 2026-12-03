#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A glTF or OBJ output keeps its companions after the write-back puts a file-name prefix on them (#1722).

The workflow inserts the execution's output path extension immediately before each output file's own name
(``backend/backend/common/workflows/outputPathExtension.py``). With ``/E_`` the exporter's
``gltf_buffer_0.bin`` is stored as ``E_gltf_buffer_0.bin`` while the model still named the old file. Each
case exports a real model with trimesh, lets ``place_companion_references`` rewrite the text files, places
every file the way the write-back does, and checks that every companion the model names is a placed file."""

import json
import os
import posixpath
import sys
from unittest.mock import MagicMock, patch
import importlib.util

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA_DIR = os.path.dirname(_HERE)
sys.path.insert(0, _LAMBDA_DIR)

trimesh = pytest.importorskip("trimesh")
np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

import placed_references  # noqa: E402
from usd_io import apply_output_path_extension  # noqa: E402

pytestmark = pytest.mark.unit
EXTENSIONS = ["/E_", "/o/E_", "/o/x/", "/YOLO/", "YOLO"]


def _textured_box():
    box = trimesh.creation.box()
    rng = np.random.default_rng(3)
    image = Image.fromarray((rng.random((8, 8, 3)) * 255).astype(np.uint8))
    box.visual = trimesh.visual.TextureVisuals(uv=rng.random((len(box.vertices), 2)), image=image)
    return box


def _write(directory, files):
    for name, data in files.items():
        path = os.path.join(directory, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return sorted(files)


def _gltf_export():
    """What the pipeline's export writes: ``loaded.export(path, file_type="gltf")`` (model_formats.export_model)."""
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        _textured_box().export(os.path.join(directory, "model.gltf"), file_type="gltf")
        return {name: open(os.path.join(directory, name), "rb").read() for name in sorted(os.listdir(directory))}


def _obj_export():
    text, files = trimesh.exchange.obj.export_obj(_textured_box(), include_texture=True, return_texture=True,
                                                  mtl_name="material.mtl")
    return {"model.obj": text, **files}


def _placed_files(names, extension):
    return {apply_output_path_extension(name, extension) for name in names}


def _gltf_references(directory, name, extension):
    document = json.load(open(os.path.join(directory, name)))
    uris = [entry["uri"] for section in ("buffers", "images") for entry in document.get(section, [])
            if "uri" in entry]
    base = posixpath.dirname(apply_output_path_extension(name, extension))
    return [posixpath.normpath(posixpath.join(base, uri)) for uri in uris]


def _obj_references(directory, name, extension):
    base = posixpath.dirname(apply_output_path_extension(name, extension))
    found = []
    for line in open(os.path.join(directory, name), encoding="utf-8"):
        words = line.split()
        if words and words[0] in ("mtllib", "map_Kd"):
            found.append(posixpath.normpath(posixpath.join(base, words[1])))
    return found


@pytest.mark.parametrize("extension", EXTENSIONS)
class TestPlacedReferencesResolve:
    def test_a_gltf_names_its_prefixed_buffers(self, tmp_path, extension):
        names = _write(tmp_path, _gltf_export())
        assert len([name for name in names if name.endswith(".bin")]) >= 2
        changed = placed_references.place_companion_references(str(tmp_path), names, extension)
        # a folder-style extension keeps every companion beside the model: nothing to rewrite
        assert changed == ([] if extension.endswith("/") else ["model.gltf"])
        references = _gltf_references(tmp_path, "model.gltf", extension)
        assert len(references) >= 2 and all(r.endswith(".bin") for r in references)
        assert set(references) <= _placed_files(names, extension)

    def test_an_obj_and_its_mtl_name_their_prefixed_companions(self, tmp_path, extension):
        names = _write(tmp_path, _obj_export())
        assert "material.mtl" in names
        placed_references.place_companion_references(str(tmp_path), names, extension)
        placed = _placed_files(names, extension)
        assert set(_obj_references(tmp_path, "model.obj", extension)) <= placed
        mtl_references = _obj_references(tmp_path, "material.mtl", extension)
        assert mtl_references and set(mtl_references) <= placed


class TestNothingChangesWithoutAPrefixOrAReference:
    @pytest.mark.parametrize("extension", [None, "", "/"])
    def test_without_an_extension_no_file_is_read_or_written(self, tmp_path, extension):
        names = _write(tmp_path, _gltf_export())
        before = {name: open(os.path.join(tmp_path, name), "rb").read() for name in names}
        assert placed_references.place_companion_references(str(tmp_path), names, extension) == []
        assert {name: open(os.path.join(tmp_path, name), "rb").read() for name in names} == before

    def test_a_glb_and_the_other_embedded_formats_are_not_read(self, tmp_path):
        files = {"model.glb": b"glTF\x02\x00\x00\x00 gltf_buffer_0.bin", "model.ply": b"ply\n gltf_buffer_0.bin",
                 "model.stl": b"solid x", "gltf_buffer_0.bin": b"\x00"}
        names = _write(tmp_path, files)
        assert placed_references.place_companion_references(str(tmp_path), names, "/E_") == []
        assert open(os.path.join(tmp_path, "model.glb"), "rb").read() == files["model.glb"]

    def test_a_data_uri_a_url_and_an_unknown_file_are_left_alone(self, tmp_path):
        document = {"buffers": [{"uri": "data:application/octet-stream;base64,AAAA", "byteLength": 3},
                                {"uri": "https://example.com/a.bin", "byteLength": 3},
                                {"uri": "missing.bin", "byteLength": 3}],
                    "images": [{"uri": "/abs/tex.png"}]}
        names = _write(tmp_path, {"model.gltf": json.dumps(document)})
        assert placed_references.place_companion_references(str(tmp_path), names, "/E_") == []

    def test_a_model_without_companions_is_untouched(self, tmp_path):
        names = _write(tmp_path, {"model.obj": "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"})
        assert placed_references.place_companion_references(str(tmp_path), names, "/E_") == []


class TestDetails:
    def test_an_obj_keeps_its_line_endings_and_other_lines_byte_for_byte(self, tmp_path):
        obj = b"# Name \xe9\r\nmtllib material.mtl\r\nv 0 0 0\r\nusemtl material_0\r\n"
        names = _write(tmp_path, {"m.obj": obj, "material.mtl": b"newmtl material_0\r\nmap_Kd t.png\r\n",
                                  "t.png": b"\x89PNG"})
        placed_references.place_companion_references(str(tmp_path), names, "/E_")
        assert open(os.path.join(tmp_path, "m.obj"), "rb").read() == obj.replace(b"material.mtl", b"E_material.mtl")
        assert open(os.path.join(tmp_path, "material.mtl"), "rb").read() == \
            b"newmtl material_0\r\nmap_Kd E_t.png\r\n"

    def test_mtl_options_before_the_file_and_other_statements(self, tmp_path):
        mtl = "newmtl a\nKd 1 1 1\nmap_Kd -s 2 2 2 t.png\nbump -bm 1.0 n.png\nmap_Kd missing.png\n"
        names = _write(tmp_path, {"a.mtl": mtl, "t.png": b"1", "n.png": b"2"})
        placed_references.place_companion_references(str(tmp_path), names, "/E_")
        assert open(os.path.join(tmp_path, "a.mtl")).read() == (
            "newmtl a\nKd 1 1 1\nmap_Kd -s 2 2 2 E_t.png\nbump -bm 1.0 E_n.png\nmap_Kd missing.png\n")

    def test_a_texture_in_a_subfolder_and_a_reference_up_a_folder(self, tmp_path):
        document = {"images": [{"uri": "tex/a%20b.png"}], "buffers": [{"uri": "../shared/b.bin"}]}
        names = _write(tmp_path, {"m/model.gltf": json.dumps(document), "m/tex/a b.png": b"1",
                                  "shared/b.bin": b"2"})
        placed_references.place_companion_references(str(tmp_path), names, "/E_")
        rewritten = json.load(open(os.path.join(tmp_path, "m", "model.gltf")))
        assert rewritten["images"][0]["uri"] == "tex/E_a%20b.png"
        assert rewritten["buffers"][0]["uri"] == "../shared/E_b.bin"

    def test_a_folder_prefix_keeps_references_that_already_read_the_same(self, tmp_path):
        names = _write(tmp_path, _gltf_export())
        assert placed_references.place_companion_references(str(tmp_path), names, "/o/x/") == []

    def test_a_gltf_that_is_not_json_fails_the_conversion_rather_than_shipping_a_broken_model(self, tmp_path):
        names = _write(tmp_path, {"model.gltf": "not json"})
        with pytest.raises(ValueError):
            placed_references.place_companion_references(str(tmp_path), names, "/E_")

    def test_several_libraries_on_one_mtllib_line(self, tmp_path):
        names = _write(tmp_path, {"m.obj": "mtllib a.mtl b.mtl\n", "a.mtl": "", "b.mtl": ""})
        placed_references.place_companion_references(str(tmp_path), names, "/E_")
        assert open(os.path.join(tmp_path, "m.obj")).read() == "mtllib E_a.mtl E_b.mtl\n"


class TestTheConversionHandlerUsesIt:
    def test_the_handler_places_references_before_the_upload(self):
        source = open(os.path.join(_LAMBDA_DIR, "lambda.py"), encoding="utf-8").read()
        placed = source.index("placed_references.place_companion_references(export_dir, exported, _output_path_extension)")
        assert placed < source.index("uploadV2(output_bucket, f\"{output_key}{relative_name}\"")
        assert source.index("exported = exported_files(export_dir)") < placed

    def test_the_platforms_placement_is_the_one_the_tests_use(self):
        backend = os.path.normpath(os.path.join(
            _HERE, *[".."] * 5, "backend", "backend", "common", "workflows", "outputPathExtension.py"))
        if not os.path.isfile(backend):
            pytest.skip("the repository's backend is not beside this suite")
        spec = importlib.util.spec_from_file_location("backend_output_path_extension", backend)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for extension in EXTENSIONS + [None, "/"]:
            for name in ("a.bin", "m/tex/a.png"):
                assert apply_output_path_extension(name, extension) == module.apply_output_path_extension(
                    name, extension)
