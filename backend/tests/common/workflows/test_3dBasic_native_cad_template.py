# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Native CAD to USD template of the 3D Basic Conversion bundle (the AutoCAD and Revit template is in
`test_3dBasic_autocad_revit_template.py`), held to the backend's own rules.

The bundle's pipeline has one pipeline-level input allow list (the mesh and STEP formats). A template's
`overrides.inputFileFilters` REPLACES that list for a run that chooses the template
(`resolve_effective_pipeline_config`), it is not merged with it. The CAD formats are therefore reachable
only through a template that carries them:

- the pipeline allow list holds no CAD extension, so the seven mesh templates refuse every CAD file;
- `convert-native-cad-to-usd` allows exactly the native CAD set (plus STEP, which the mesh templates
  accept too) and refuses a mesh format.

These tests run the backend validators (the tag schema, the tag values, the rendering of the body, the
template-overrides shape, the execution filters) over the shipped files, so a template the importer or the
execute path would refuse fails here.
"""

import json
import os

import pytest

from backend.backend.common.workflows import executionValidation as ev
from backend.backend.common.workflows import templateResolution
from backend.backend.common.workflows import templateTagSchema as tts
from backend.backend.common.workflows import vamsSchemaImport as vsi
from backend.backend.models import pipelines as pipeline_models

_REPO_ROOT = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", ".."))
_SCHEMA = os.path.join(_REPO_ROOT, "backendPipelines", "conversion", "3dBasic", "vamsSchema")
_CONTAINER = os.path.join(_REPO_ROOT, "backendPipelines", "conversion", "3dBasic", "lambdaContainer")

CAD_TEMPLATE_ID = "convert-native-cad-to-usd"
STEP_EXTENSIONS = {".step", ".stp"}


def _read(*parts):
    with open(os.path.join(_SCHEMA, *parts), encoding="utf-8") as handle:
        return json.load(handle)


def _templates():
    names = sorted(name for name in os.listdir(os.path.join(_SCHEMA, "templates")) if name.endswith(".json"))
    return {name[:-5]: _read("templates", name) for name in names}


def _native_cad_extensions():
    """The native CAD set of the container, read from its source without importing it."""
    import ast
    with open(os.path.join(_CONTAINER, "cad_formats.py"), encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "NATIVE_CAD_EXTENSIONS":
            return set(ast.literal_eval(node.value.args[0]))
    raise AssertionError("cad_formats.py declares no NATIVE_CAD_EXTENSIONS")


def _pipeline_config(template):
    pipeline = _read("pipeline.json")
    return {
        "pipelineId": "conversion-3d-basic", "pipelineDatabaseId": "GLOBAL", "enabled": True, "archived": False,
        "systemConfig": ev.resolve_effective_pipeline_config(
            pipeline["systemConfig"], template.get("overrides")),
    }


def _errors(template, file_key):
    errors, _filtered = ev.validate_execution(
        {}, [_pipeline_config(template)],
        [{"databaseId": "db", "assetId": "a1", "relativeFileKey": file_key, "versionId": ""}])
    return errors


def _file_names(extension):
    return [f"/model{extension}", f"/sub/Model{extension.upper()}"]


AUTOCAD_REVIT_TEMPLATE_ID = "convert-autocad-revit-to-usd"
MESH_TEMPLATES = sorted(set(_templates()) - {CAD_TEMPLATE_ID, AUTOCAD_REVIT_TEMPLATE_ID})


@pytest.mark.unit
class TestTheNativeCadTemplateFile:
    def test_the_template_is_in_the_bundle_with_the_planned_id(self):
        assert CAD_TEMPLATE_ID in _templates()
        assert len(MESH_TEMPLATES) == 7

    def test_the_importer_builds_requests_for_the_whole_bundle(self):
        bundle = {"pipeline": _read("pipeline.json"), "workflow": _read("workflow.json"),
                  "templates": list(_templates().values())}
        requests = vsi.build_import_requests(
            bundle, {"lambdaName": "fn"},
            {"pipelineId": "conversion-3d-basic", "workflowId": "conversion-3d-basic"})
        ids = {request["id"] for request in requests if request["kind"] == "template"}
        assert CAD_TEMPLATE_ID in ids

    def test_the_tag_schema_passes_the_backend_validator(self):
        assert tts.validate_tag_schema(_templates()[CAD_TEMPLATE_ID]["tagSchema"]) == []

    def test_the_overrides_pass_the_save_time_validator(self):
        pipeline_models._validate_template_overrides(_templates()[CAD_TEMPLATE_ID]["overrides"])

    def test_the_body_and_the_tags_agree(self):
        template = _templates()[CAD_TEMPLATE_ID]
        import re
        placeholders = set(re.findall(r"\{\{([A-Z0-9_]+)\}\}", template["configBody"]))
        assert placeholders == {tag["tagKey"] for tag in template["tagSchema"]}
        pipeline_models._validate_json_config_body(template["configBody"], template["tagSchema"])

    def test_every_option_is_optional(self):
        for tag in _templates()[CAD_TEMPLATE_ID]["tagSchema"]:
            assert tag["required"] is False, tag["tagKey"]
            assert tag.get("label") and tag.get("description"), tag["tagKey"]


def _render(template, tags):
    errors, result = templateResolution.resolve_pipeline_config(
        _read("pipeline.json")["systemConfig"],
        {"templateId": template["templateId"], "configBody": template["configBody"],
         "configFormat": template["configFormat"], "allowCustomEdit": template["allowCustomEdit"]},
        template["tagSchema"],
        {"templateId": template["templateId"], "templateTags": [{"key": k, "value": v} for k, v in tags.items()]})
    assert errors == [], errors
    return json.loads(result["renderedConfig"])


@pytest.mark.unit
class TestEveryOptionValueRenders:
    @pytest.mark.parametrize("tag", _templates()[CAD_TEMPLATE_ID]["tagSchema"], ids=lambda tag: tag["tagKey"])
    def test_every_allowed_value_is_accepted_and_reaches_the_body(self, tag):
        template = _templates()[CAD_TEMPLATE_ID]
        values = tag.get("enumValues") or ["a view layer"]
        config_key = {
            "OUTPUT_FORMAT": "outputType", "CAD_UP_AXIS": "cadUpAxis", "CAD_TESSELLATION": "cadTessellation",
            "CAD_MATERIALS": "cadMaterials", "CAD_METADATA": "cadMetadata", "CAD_INSTANCING": "cadInstancing",
            "CAD_COMPOSITION": "cadComposition", "CAD_CONSTRAINTS": "cadConstraints",
            "CAD_VIEW_LAYER": "cadViewLayer",
        }[tag["tagKey"]]
        for value in values:
            assert tts.validate_tags(template["tagSchema"], {tag["tagKey"]: value})[0] == [], value
            assert _render(template, {tag["tagKey"]: value})[config_key] == value

    def test_a_value_outside_the_list_is_refused(self):
        template = _templates()[CAD_TEMPLATE_ID]
        for key, value in (("CAD_TESSELLATION", "5"), ("OUTPUT_FORMAT", ".stl"), ("CAD_COMPOSITION", "flatten")):
            errors, _ = tts.validate_tags(template["tagSchema"], {key: value})
            assert errors, (key, value)

    def test_with_nothing_chosen_the_body_leaves_every_converter_option_empty_but_the_output_and_up_axis(self):
        rendered = _render(_templates()[CAD_TEMPLATE_ID], {})
        assert rendered["outputType"] == ".usdc"
        assert rendered["cadUpAxis"] == "file"
        for key in ("cadTessellation", "cadMaterials", "cadMetadata", "cadInstancing", "cadComposition",
                    "cadConstraints", "cadViewLayer"):
            assert rendered[key] == "", key

    def test_a_view_layer_with_a_quote_stays_one_json_string(self):
        rendered = _render(_templates()[CAD_TEMPLATE_ID], {"CAD_VIEW_LAYER": 'Layer "A"\\x'})
        assert rendered["cadViewLayer"] == 'Layer "A"\\x'


@pytest.mark.unit
class TestHowTheTemplateFilterCombinesWithThePipelineList:
    def test_a_template_filter_replaces_the_pipeline_list_it_is_not_merged_with_it(self):
        pipeline = _read("pipeline.json")["systemConfig"]
        effective = ev.resolve_effective_pipeline_config(pipeline, _templates()[CAD_TEMPLATE_ID]["overrides"])
        assert effective["inputFileFilters"] == _templates()[CAD_TEMPLATE_ID]["overrides"]["inputFileFilters"]
        pipeline_allow = set(pipeline["inputFileFilters"]["allow"])
        assert pipeline_allow - set(effective["inputFileFilters"]["allow"]) >= {"*.stl", "*.glb", "*.usdc"}

    def test_the_pipeline_list_holds_no_cad_extension(self):
        allow = {pattern.lower() for pattern in _read("pipeline.json")["systemConfig"]["inputFileFilters"]["allow"]}
        for extension in _native_cad_extensions():
            assert f"*{extension}" not in allow, extension
        assert {"*.step", "*.stp"} <= allow

    def test_the_template_allows_exactly_the_native_cad_set_and_step(self):
        allow = _templates()[CAD_TEMPLATE_ID]["overrides"]["inputFileFilters"]["allow"]
        extensions = {pattern[1:] for pattern in allow if pattern.count(".") == 1}
        assert extensions == _native_cad_extensions() | STEP_EXTENSIONS
        versioned = sorted(pattern for pattern in allow if pattern.count(".") == 2)
        assert versioned == sorted(
            f"*.{ext}." + "[0-9]" * digits for ext in ("prt", "asm") for digits in range(1, 7))
        assert _templates()[CAD_TEMPLATE_ID]["overrides"]["inputFileFilters"]["exclude"] == []


@pytest.mark.unit
class TestACadFileIsRefusedByEveryOtherTemplate:
    @pytest.mark.parametrize("template_id", MESH_TEMPLATES)
    @pytest.mark.parametrize("extension", sorted(_native_cad_extensions()))
    def test_a_mesh_template_refuses_a_cad_file(self, template_id, extension):
        for key in _file_names(extension):
            errors = _errors(_templates()[template_id], key)
            assert errors, (template_id, key)
            assert "input-file filters exclude all selected inputs" in errors[0]

    @pytest.mark.parametrize("template_id", MESH_TEMPLATES)
    def test_a_mesh_template_refuses_a_versioned_creo_file(self, template_id):
        assert _errors(_templates()[template_id], "/part.prt.16")
        assert _errors(_templates()[template_id], "/assembly.asm.3")

    @pytest.mark.parametrize("template_id", MESH_TEMPLATES)
    def test_a_mesh_template_still_accepts_step(self, template_id):
        for extension in STEP_EXTENSIONS:
            assert _errors(_templates()[template_id], f"/part{extension}") == []


@pytest.mark.unit
class TestTheCadTemplateAcceptsOnlyCadAndStep:
    @pytest.mark.parametrize("extension", sorted(_native_cad_extensions() | STEP_EXTENSIONS))
    def test_it_accepts_each_cad_file(self, extension):
        for key in _file_names(extension):
            assert _errors(_templates()[CAD_TEMPLATE_ID], key) == [], key

    @pytest.mark.parametrize("key", ["/part.prt.16", "/assembly.asm.3", "/Part.PRT.7"])
    def test_it_accepts_a_versioned_creo_file(self, key):
        assert _errors(_templates()[CAD_TEMPLATE_ID], key) == []

    @pytest.mark.parametrize("extension", [".stl", ".obj", ".glb", ".gltf", ".usdc", ".fbx", ".dwg", ".dxf", ".rvt", ".rfa"])
    def test_it_refuses_a_mesh_and_an_autocad_or_revit_file(self, extension):
        assert _errors(_templates()[CAD_TEMPLATE_ID], f"/model{extension}")

    @pytest.mark.parametrize("key", ["/part.prt.0012", "/a.b.prt.9999", "/Assembly.ASM.1", "/part.prt.12345", "/part.prt.999999"])
    def test_it_accepts_creo_version_suffixes_of_one_to_six_digits(self, key):
        assert _errors(_templates()[CAD_TEMPLATE_ID], key) == []

    @pytest.mark.parametrize("key", [
        "/a.prt.glb", "/part.prt.stl", "/x.prt.1.stl", "/part.prt.12.bak", "/part.prt.1234567", "/part.prt.",
        "/part.prt.1a", "/dir.prt.12/model.stl", "/part.asm.foo", "/part.asm.12.stl"])
    def test_a_name_that_only_looks_versioned_is_refused(self, key):
        # The version suffix is digits only, so a mesh file that has a CAD name inside it is not
        # admitted by the CAD template (and a mesh template admits it as the mesh it is).
        assert _errors(_templates()[CAD_TEMPLATE_ID], key)


@pytest.mark.unit
class TestTheUpAxisOptionSaysItDoesNotRotate:
    def test_the_label_and_help_say_the_geometry_is_not_rotated_and_what_a_wrong_choice_does(self):
        tag = [t for t in _templates()[CAD_TEMPLATE_ID]["tagSchema"] if t["tagKey"] == "CAD_UP_AXIS"][0]
        assert "no rotation" in tag["label"].lower()
        assert "never rotated" in tag["description"] and "on its side" in tag["description"]
        assert tag["default"] == "file" and tag["enumValues"] == ["file", "y", "z"]
