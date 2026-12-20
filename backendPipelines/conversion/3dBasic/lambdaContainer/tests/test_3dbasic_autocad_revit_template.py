#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The AutoCAD and Revit to USD template is held to what the worker and the launcher accept.

Same checks as ``test_3dbasic_cad_templates.py`` makes of the native CAD template:

- every drop-down offers exactly the values ``cad_formats`` reads, and the template carries the 2D curve and the
  Revit level-of-detail options the native template does not;
- what the template writes with every option empty (and with its own defaults) is a configuration the worker
  accepts, and every value of every drop-down turns into the argument list the converter is given;
- the filter is exactly the four AutoCAD and Revit extensions, so the two CAD templates never share a format;
- the marker the template writes is the launcher's, and the CDK registers the template only with both switches on.
"""

import json
import os
import re
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONTAINER = os.path.dirname(_HERE)
_LAUNCHER = os.path.join(os.path.dirname(_CONTAINER), "lambda")
_SCHEMA = os.path.join(os.path.dirname(_CONTAINER), "vamsSchema")
_REPO = os.path.abspath(os.path.join(_CONTAINER, "..", "..", "..", ".."))
_CONSTRUCT = os.path.join(_REPO, "infra", "lib", "nestedStacks", "pipelines", "conversion", "3dBasic",
                          "constructs", "conversion3dBasic-construct.ts")

for _path in (_CONTAINER, _LAUNCHER):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import cad_formats  # noqa: E402
import cadFormats  # noqa: E402

TEMPLATE_ID = "convert-autocad-revit-to-usd"
NATIVE_TEMPLATE_ID = "convert-native-cad-to-usd"
# The defaults this template sets itself, where the worker's own default for the option is none: metadata is
# on (the brief of the template) and 2D curves are off (the converter's own default, spelled out).
TEMPLATE_DEFAULTS = {"CAD_METADATA": "on", "CAD_CURVES": "off"}


def _load(*parts):
    with open(os.path.join(_SCHEMA, *parts), encoding="utf-8") as handle:
        return json.load(handle)


def _template(template_id=TEMPLATE_ID):
    return _load("templates", template_id + ".json")


def _tags():
    return {tag["tagKey"]: tag for tag in _template()["tagSchema"]}


def _rendered(**choices):
    body = _template()["configBody"]
    for tag in _template()["tagSchema"]:
        body = body.replace("{{" + tag["tagKey"] + "}}", choices.get(tag["tagKey"], tag.get("default", "")))
    return json.loads(body)


def _argv(extension, **choices):
    config = _rendered(**choices)
    options = cad_formats.CadOptions.from_config(config, config["outputType"])
    return cad_formats.build_argv("conv", "/in/m" + extension, "/out/m.usdc", options, extension)


@pytest.mark.unit
class TestTheDropDownsAreTheWorkersOptions:
    def test_the_template_offers_every_option_of_the_worker_once(self):
        by_key = {key: tag for key, (tag, _allowed, _default) in cad_formats.OPTION_KEYS.items()}
        offered = set(_tags()) - {"OUTPUT_FORMAT", cad_formats.VIEW_LAYER_TAG}
        assert offered == set(by_key.values())
        assert {"CAD_CURVES", "CAD_REVIT_DETAIL"} <= offered

    def test_each_drop_down_offers_exactly_the_values_the_worker_reads(self):
        for _key, (tag, allowed, default) in cad_formats.OPTION_KEYS.items():
            entry = _tags()[tag]
            assert entry["type"] == "enum" and entry["enumValues"] == list(allowed), tag
            expected = TEMPLATE_DEFAULTS.get(tag, default)
            if expected is None:
                assert "default" not in entry, tag
            else:
                assert entry["default"] == expected, tag
                assert expected in allowed, tag

    def test_the_revit_levels_are_zero_to_three_and_the_curve_option_is_off_by_default(self):
        assert _tags()["CAD_REVIT_DETAIL"]["enumValues"] == ["0", "1", "2", "3"]
        assert "default" not in _tags()["CAD_REVIT_DETAIL"]
        assert _tags()["CAD_CURVES"]["default"] == "off"
        assert _tags()["CAD_METADATA"]["default"] == "on"

    def test_the_output_formats_are_the_workers(self):
        assert _tags()["OUTPUT_FORMAT"]["enumValues"] == list(cad_formats.OUTPUT_TYPES)
        assert _tags()["OUTPUT_FORMAT"]["default"] == ".usdc"

    def test_the_view_layer_is_a_string_the_worker_bounds(self):
        entry = _tags()[cad_formats.VIEW_LAYER_TAG]
        assert entry["type"] == "string" and entry["required"] is False and "default" not in entry
        assert str(cad_formats.VIEW_LAYER_MAX_CHARS) in entry["description"]

    def test_the_body_names_only_keys_the_worker_reads_and_each_tag_one_of_them(self):
        body = json.loads(_template()["configBody"])
        read = set(cad_formats.OPTION_KEYS) | {cad_formats.VIEW_LAYER_KEY, "outputType", cadFormats.TEMPLATE_KEY}
        assert set(body) == read
        placeholders = re.findall(r"\{\{([A-Z0-9_]+)\}\}", _template()["configBody"])
        assert len(placeholders) == len(set(placeholders)) == len(_tags())

    def test_the_shared_options_read_the_same_as_in_the_native_template(self):
        native = {tag["tagKey"]: tag for tag in _template(NATIVE_TEMPLATE_ID)["tagSchema"]}
        for key, tag in _tags().items():
            if key in native and key not in TEMPLATE_DEFAULTS:
                assert tag == native[key], key


@pytest.mark.unit
class TestWhatTheTemplateWritesIsWhatTheWorkerAccepts:
    def test_with_its_defaults_the_worker_gets_the_up_axis_and_metadata_and_curves_off(self):
        config = _rendered()
        options = cad_formats.CadOptions.from_config(config, config["outputType"])
        assert dict(options) == {"cadUpAxis": "file", "cadMetadata": "on", "cadCurves": "off"}

    def test_with_every_option_cleared_the_worker_gets_nothing_but_the_defaults_it_applies(self):
        cleared = {tag: "" for tag in _tags()}
        cleared["OUTPUT_FORMAT"] = ".usdc"
        config = _rendered(**cleared)
        assert dict(cad_formats.CadOptions.from_config(config, config["outputType"])) == {}

    @pytest.mark.parametrize("tag", sorted(_tags()))
    def test_every_value_of_every_drop_down_is_accepted(self, tag):
        entry = _tags()[tag]
        for value in entry.get("enumValues") or ["Layer 1"]:
            config = _rendered(**{tag: value})
            output = config["outputType"]
            if tag == "CAD_COMPOSITION" and value != "none":
                output = ".usdc"
            options = cad_formats.CadOptions.from_config(config, output)
            if tag != "OUTPUT_FORMAT":
                key = next(k for k, (t, _a, _d) in cad_formats.OPTION_KEYS.items() if t == tag) \
                    if tag != cad_formats.VIEW_LAYER_TAG else cad_formats.VIEW_LAYER_KEY
                assert options[key] == value, (tag, value)

    def test_the_illegal_combination_is_refused_by_the_worker_before_a_download(self):
        config = _rendered(OUTPUT_FORMAT=".usdz", CAD_COMPOSITION="payload")
        with pytest.raises(ValueError, match="CAD_COMPOSITION must be none"):
            cad_formats.CadOptions.from_config(config, config["outputType"])

    def test_the_template_says_which_combination_is_illegal(self):
        text = _template()["inputInstructions"] + _tags()["OUTPUT_FORMAT"]["description"] \
            + _tags()["CAD_COMPOSITION"]["description"]
        assert ".usdz" in text and "composition" in text.lower()


@pytest.mark.unit
class TestTheTemplateOptionsReachTheConverter:
    def test_curves_on_adds_convert_curves_for_a_drawing(self):
        assert "--convert-curves" in _argv(".dxf", CAD_CURVES="on")
        assert "--convert-curves" in _argv(".dwg", CAD_CURVES="on")
        assert "--convert-curves" not in _argv(".dwg")
        assert "--convert-curves" not in _argv(".dwg", CAD_CURVES="off")

    def test_each_revit_level_adds_revit_lod_for_a_revit_file_only(self):
        for level in ("0", "1", "2", "3"):
            argv = _argv(".rvt", CAD_REVIT_DETAIL=level)
            assert argv[argv.index("--revit-lod") + 1] == level
            assert "--revit-lod" in _argv(".rfa", CAD_REVIT_DETAIL=level)
            assert "--revit-lod" not in _argv(".dwg", CAD_REVIT_DETAIL=level)
        assert "--revit-lod" not in _argv(".rvt")

    def test_metadata_is_converted_by_default_and_not_when_the_choice_is_off(self):
        assert "--convert-metadata" in _argv(".dwg")
        assert "--convert-metadata" not in _argv(".dwg", CAD_METADATA="off")


@pytest.mark.unit
class TestTheFiltersAndTheMarker:
    def test_the_template_filter_is_exactly_the_four_autocad_and_revit_extensions(self):
        filters = _template()["overrides"]["inputFileFilters"]
        assert {p[1:] for p in filters["allow"]} == set(cad_formats.AUTOCAD_REVIT_EXTENSIONS)
        assert len(filters["allow"]) == 4 and filters["exclude"] == []
        assert set(_template()["overrides"]) == {"inputFileFilters"}

    def test_the_two_cad_templates_share_no_extension(self):
        mine = {p.lower() for p in _template()["overrides"]["inputFileFilters"]["allow"]}
        native = {p.lower() for p in _template(NATIVE_TEMPLATE_ID)["overrides"]["inputFileFilters"]["allow"]}
        assert not mine & native

    def test_the_marker_is_the_launchers_autocad_revit_marker(self):
        body = json.loads(_template()["configBody"])
        assert body[cadFormats.TEMPLATE_KEY] == cadFormats.TEMPLATE_AUTOCAD_REVIT
        assert _template()["templateName"] == cadFormats.TEMPLATE_NAMES[cadFormats.TEMPLATE_AUTOCAD_REVIT]
        assert _template()["templateId"] == TEMPLATE_ID

    def test_the_launcher_accepts_what_the_template_writes_and_names_the_template_otherwise(self):
        config = _rendered()
        for extension in sorted(cad_formats.AUTOCAD_REVIT_EXTENSIONS):
            cadFormats.check_template("a" + extension, extension, config)
            with pytest.raises(cadFormats.CadRefused, match="'AutoCAD and Revit to USD' template"):
                cadFormats.check_template("a" + extension, extension, {"cadTemplate": "native"})
        for extension in sorted(cad_formats.NATIVE_CAD_EXTENSIONS):
            with pytest.raises(cadFormats.CadRefused, match="'Native CAD to USD' template"):
                cadFormats.check_template("a" + extension, extension, config)

    def test_the_marker_of_the_two_cad_templates_differ_and_no_mesh_template_writes_one(self):
        native = json.loads(_template(NATIVE_TEMPLATE_ID)["configBody"])[cadFormats.TEMPLATE_KEY]
        assert native != json.loads(_template()["configBody"])[cadFormats.TEMPLATE_KEY]
        for name in os.listdir(os.path.join(_SCHEMA, "templates")):
            if name[:-5] not in (TEMPLATE_ID, NATIVE_TEMPLATE_ID) and name.endswith(".json"):
                assert cadFormats.TEMPLATE_KEY not in json.loads(_load("templates", name)["configBody"]), name

    def test_the_instructions_state_the_limits(self):
        text = _template()["inputInstructions"]
        for needle in ("model space", "2 GiB", "Rooms and Spaces", "x86_64", "Revit connector"):
            assert needle in text, needle


@pytest.mark.unit
class TestTheTemplateIsRegisteredOnlyWithBothSwitches:
    def test_the_construct_gates_the_template_file_on_both_switches(self):
        # The behaviour is asserted on the synthesized stack in
        # ``infra/test/pipelines/conversion3dBasicCadTemplateRegistration.test.ts``; this holds the file name the
        # construct gates equal to the template's.
        with open(_CONSTRUCT, encoding="utf-8") as handle:
            text = handle.read()
        assert f'file: "{TEMPLATE_ID}.json"' in text
        assert "block.nvidiaCadConverter.enableAutoCadRevitInput === true" in text
