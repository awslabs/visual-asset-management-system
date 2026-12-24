# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AutoCAD and Revit to USD template of the 3D Basic Conversion bundle, held to the backend's own rules.

The template's `overrides.inputFileFilters` replaces the pipeline's list for a run that chooses it, so:

- `convert-autocad-revit-to-usd` allows exactly `.dwg`, `.dxf`, `.rvt` and `.rfa` and refuses a mesh format,
  a STEP file and every native CAD format (the Native CAD to USD template takes those);
- the Native CAD to USD template refuses the four AutoCAD and Revit formats;
- the seven mesh templates refuse them.

The tag schema, the rendering and the importer are checked with the backend validators, as for the native template.
"""

import json
import os
import re

import pytest

from backend.backend.common.workflows import executionValidation as ev
from backend.backend.common.workflows import templateResolution
from backend.backend.common.workflows import templateTagSchema as tts
from backend.backend.common.workflows import vamsSchemaImport as vsi
from backend.backend.models import pipelines as pipeline_models

_REPO_ROOT = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", ".."))
_SCHEMA = os.path.join(_REPO_ROOT, "backendPipelines", "conversion", "3dBasic", "vamsSchema")

TEMPLATE_ID = "convert-autocad-revit-to-usd"
NATIVE_ID = "convert-native-cad-to-usd"
AUTOCAD_REVIT = [".dwg", ".dxf", ".rvt", ".rfa"]
CONFIG_KEYS = {
    "OUTPUT_FORMAT": "outputType", "CAD_UP_AXIS": "cadUpAxis", "CAD_TESSELLATION": "cadTessellation",
    "CAD_MATERIALS": "cadMaterials", "CAD_METADATA": "cadMetadata", "CAD_CURVES": "cadCurves",
    "CAD_REVIT_DETAIL": "cadRevitDetail", "CAD_INSTANCING": "cadInstancing",
    "CAD_COMPOSITION": "cadComposition", "CAD_CONSTRAINTS": "cadConstraints", "CAD_VIEW_LAYER": "cadViewLayer",
}


def _read(*parts):
    with open(os.path.join(_SCHEMA, *parts), encoding="utf-8") as handle:
        return json.load(handle)


def _templates():
    names = sorted(name for name in os.listdir(os.path.join(_SCHEMA, "templates")) if name.endswith(".json"))
    return {name[:-5]: _read("templates", name) for name in names}


MESH_TEMPLATES = sorted(set(_templates()) - {TEMPLATE_ID, NATIVE_ID})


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


def _render(tags):
    template = _templates()[TEMPLATE_ID]
    errors, result = templateResolution.resolve_pipeline_config(
        _read("pipeline.json")["systemConfig"],
        {"templateId": TEMPLATE_ID, "configBody": template["configBody"],
         "configFormat": template["configFormat"], "allowCustomEdit": template["allowCustomEdit"]},
        template["tagSchema"],
        {"templateId": TEMPLATE_ID, "templateTags": [{"key": k, "value": v} for k, v in tags.items()]})
    assert errors == [], errors
    return json.loads(result["renderedConfig"])


@pytest.mark.unit
class TestTheTemplateFile:
    def test_the_template_is_in_the_bundle_beside_seven_mesh_templates_and_the_native_one(self):
        assert TEMPLATE_ID in _templates() and NATIVE_ID in _templates()
        assert len(MESH_TEMPLATES) == 7

    def test_the_importer_builds_requests_for_the_whole_bundle(self):
        bundle = {"pipeline": _read("pipeline.json"), "workflow": _read("workflow.json"),
                  "templates": list(_templates().values())}
        requests = vsi.build_import_requests(
            bundle, {"lambdaName": "fn"},
            {"pipelineId": "conversion-3d-basic", "workflowId": "conversion-3d-basic"})
        assert TEMPLATE_ID in {request["id"] for request in requests if request["kind"] == "template"}

    def test_the_tag_schema_and_the_overrides_pass_the_backend_validators(self):
        assert tts.validate_tag_schema(_templates()[TEMPLATE_ID]["tagSchema"]) == []
        pipeline_models._validate_template_overrides(_templates()[TEMPLATE_ID]["overrides"])

    def test_the_body_and_the_tags_agree(self):
        template = _templates()[TEMPLATE_ID]
        placeholders = set(re.findall(r"\{\{([A-Z0-9_]+)\}\}", template["configBody"]))
        assert placeholders == {tag["tagKey"] for tag in template["tagSchema"]} == set(CONFIG_KEYS)
        pipeline_models._validate_json_config_body(template["configBody"], template["tagSchema"])

    def test_every_option_is_optional_and_described(self):
        for tag in _templates()[TEMPLATE_ID]["tagSchema"]:
            assert tag["required"] is False, tag["tagKey"]
            assert tag.get("label") and tag.get("description"), tag["tagKey"]


@pytest.mark.unit
class TestEveryOptionValueRenders:
    @pytest.mark.parametrize("tag", _templates()[TEMPLATE_ID]["tagSchema"], ids=lambda tag: tag["tagKey"])
    def test_every_allowed_value_is_accepted_and_reaches_the_body(self, tag):
        schema = _templates()[TEMPLATE_ID]["tagSchema"]
        for value in tag.get("enumValues") or ["a view layer"]:
            assert tts.validate_tags(schema, {tag["tagKey"]: value})[0] == [], value
            assert _render({tag["tagKey"]: value})[CONFIG_KEYS[tag["tagKey"]]] == value

    def test_a_value_outside_the_list_is_refused(self):
        schema = _templates()[TEMPLATE_ID]["tagSchema"]
        for key, value in (("CAD_REVIT_DETAIL", "4"), ("CAD_CURVES", "yes"), ("OUTPUT_FORMAT", ".stl")):
            assert tts.validate_tags(schema, {key: value})[0], (key, value)

    def test_with_nothing_chosen_the_body_carries_the_template_defaults(self):
        rendered = _render({})
        assert rendered["cadTemplate"] == "autocad-revit"
        assert (rendered["outputType"], rendered["cadUpAxis"]) == (".usdc", "file")
        assert (rendered["cadMetadata"], rendered["cadCurves"]) == ("on", "off")
        for key in ("cadTessellation", "cadMaterials", "cadRevitDetail", "cadInstancing", "cadComposition",
                    "cadConstraints", "cadViewLayer"):
            assert rendered[key] == "", key


@pytest.mark.unit
class TestTheFilters:
    def test_the_template_allows_exactly_the_four_formats(self):
        filters = _templates()[TEMPLATE_ID]["overrides"]["inputFileFilters"]
        assert sorted(pattern[1:] for pattern in filters["allow"]) == sorted(AUTOCAD_REVIT)
        assert filters["exclude"] == []

    @pytest.mark.parametrize("extension", AUTOCAD_REVIT)
    def test_it_accepts_each_format_in_any_case_and_folder(self, extension):
        for key in (f"/model{extension}", f"/sub/Model{extension.upper()}"):
            assert _errors(_templates()[TEMPLATE_ID], key) == [], key

    @pytest.mark.parametrize("extension", [".stl", ".obj", ".glb", ".usdc", ".step", ".stp", ".prt", ".jt",
                                           ".sldprt", ".ifc", ".igs"])
    def test_it_refuses_a_mesh_a_step_and_a_native_cad_file(self, extension):
        assert _errors(_templates()[TEMPLATE_ID], f"/model{extension}")

    @pytest.mark.parametrize("key", ["/a.dwg.stl", "/model.dxf.bak", "/x.rvt.1", "/dir.dwg/model.stl"])
    def test_a_name_that_only_looks_like_one_is_refused(self, key):
        assert _errors(_templates()[TEMPLATE_ID], key)

    @pytest.mark.parametrize("template_id", MESH_TEMPLATES + [NATIVE_ID])
    @pytest.mark.parametrize("extension", AUTOCAD_REVIT)
    def test_every_other_template_refuses_them(self, template_id, extension):
        errors = _errors(_templates()[template_id], f"/model{extension}")
        assert errors and "input-file filters exclude all selected inputs" in errors[0]

    def test_the_pipeline_list_holds_none_of_them(self):
        allow = {p.lower() for p in _read("pipeline.json")["systemConfig"]["inputFileFilters"]["allow"]}
        assert not allow & {f"*{extension}" for extension in AUTOCAD_REVIT}


@pytest.mark.unit
class TestTheUpAxisOptionSaysItDoesNotRotate:
    def test_the_label_and_help_say_the_geometry_is_not_rotated_and_what_a_wrong_choice_does(self):
        tag = [t for t in _templates()[TEMPLATE_ID]["tagSchema"] if t["tagKey"] == "CAD_UP_AXIS"][0]
        assert "no rotation" in tag["label"].lower()
        assert "never rotated" in tag["description"] and "on its side" in tag["description"]
        assert tag["default"] == "file" and tag["enumValues"] == ["file", "y", "z"]
