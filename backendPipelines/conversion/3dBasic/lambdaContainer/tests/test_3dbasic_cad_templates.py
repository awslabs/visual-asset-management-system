#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Native CAD to USD template is held to what the worker and the launcher accept.

- every drop-down of the template offers exactly the values ``cad_formats`` reads, and no other;
- the template's body names only configuration keys the worker reads, and what it writes with every option
  empty is a configuration the worker accepts;
- (the AutoCAD and Revit template has its own file, ``test_3dbasic_autocad_revit_template.py``)
- the template's input filter is the native CAD set of the worker plus STEP, and the pipeline-level list
  holds no CAD extension, so only a CAD template reaches a CAD format;
- the marker the template writes (``cadTemplate``) is the launcher's, and the CDK registers the template only
  with ``nvidiaCadConverter.enabled`` on.

The checks the backend validators make over the same files (tag schema, rendering, the execute-time filter of
every mesh template) are in ``backend/tests/common/workflows/test_3dBasic_native_cad_template.py``.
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

TEMPLATE_ID = "convert-native-cad-to-usd"
STEP = {".step", ".stp"}


def _load(*parts):
    with open(os.path.join(_SCHEMA, *parts), encoding="utf-8") as handle:
        return json.load(handle)


def _template():
    return _load("templates", TEMPLATE_ID + ".json")


def _tags():
    return {tag["tagKey"]: tag for tag in _template()["tagSchema"]}


def _rendered(**choices):
    """The configuration the template writes: each tag filled from ``choices``, else its default, else empty."""
    body = _template()["configBody"]
    for tag in _template()["tagSchema"]:
        value = choices.get(tag["tagKey"], tag.get("default", ""))
        body = body.replace("{{" + tag["tagKey"] + "}}", value)
    return json.loads(body)


@pytest.mark.unit
class TestTheDropDownsAreTheWorkersOptions:
    def test_every_option_of_the_worker_has_one_tag_and_every_tag_one_option(self):
        by_key = {key: tag for key, (tag, _allowed, _default) in cad_formats.OPTION_KEYS.items()}
        offered = set(_tags()) - {"OUTPUT_FORMAT", cad_formats.VIEW_LAYER_TAG}
        # The template is the native CAD one: the 2D curve and Revit detail options belong to the AutoCAD and
        # Revit template.
        assert offered == set(by_key.values()) - {"CAD_CURVES", "CAD_REVIT_DETAIL"}

    def test_each_drop_down_offers_exactly_the_values_the_worker_reads(self):
        for key, (tag, allowed, default) in cad_formats.OPTION_KEYS.items():
            if tag not in _tags():
                continue
            entry = _tags()[tag]
            assert entry["type"] == "enum" and entry["enumValues"] == list(allowed), tag
            # A default the worker names is the template's; otherwise none, and the option stays empty so the
            # converter's own default stands.
            if default is None:
                assert "default" not in entry, tag
            else:
                assert entry["default"] == default, tag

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
        assert set(body) <= read, sorted(set(body) - read)
        placeholders = re.findall(r"\{\{([A-Z0-9_]+)\}\}", _template()["configBody"])
        assert len(placeholders) == len(set(placeholders)) == len(_tags())


@pytest.mark.unit
class TestWhatTheTemplateWritesIsWhatTheWorkerAccepts:
    def test_with_nothing_chosen_the_worker_gets_only_the_output_and_the_up_axis(self):
        config = _rendered()
        options = cad_formats.CadOptions.from_config(config, config["outputType"])
        assert dict(options) == {"cadUpAxis": "file"}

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
class TestTheFiltersAndTheMarker:
    def test_the_template_filter_is_the_native_cad_set_plus_step_and_versioned_creo_names(self):
        allow = _template()["overrides"]["inputFileFilters"]["allow"]
        assert {p[1:] for p in allow if p.count(".") == 1} == set(cad_formats.NATIVE_CAD_EXTENSIONS) | STEP
        assert {p for p in allow if p.count(".") == 2} == {
            f"*.{ext}." + "[0-9]" * digits for ext in ("prt", "asm") for digits in range(1, cadFormats.CREO_VERSION_MAX_DIGITS + 1)}
        assert _template()["overrides"]["inputFileFilters"]["exclude"] == []
        assert set(_template()["overrides"]) == {"inputFileFilters"}

    def test_the_template_says_the_cad_options_do_not_apply_to_step(self):
        text = _template()["inputInstructions"] + _template()["description"]
        assert "STEP" in text and "do not apply" in text

    def test_the_creo_version_bound_is_one_in_the_filter_the_launcher_and_the_worker(self):
        assert cadFormats.CREO_VERSION_MAX_DIGITS == cad_formats.CREO_VERSION_MAX_DIGITS == 6
        assert cadFormats._CREO_VERSIONED.pattern == cad_formats._CREO_VERSIONED.pattern
        digits = {p.count("[0-9]") for p in _template()["overrides"]["inputFileFilters"]["allow"] if "[0-9]" in p}
        assert digits == set(range(1, cadFormats.CREO_VERSION_MAX_DIGITS + 1))
        for count in (1, 6):
            assert cadFormats.cad_extension("part.prt." + "7" * count) == ".prt"
            assert cad_formats.cad_extension("part.asm." + "7" * count) == ".asm"
        for name in ("part.prt." + "7" * 7, "part.prt.1a", "part.prt.stl"):
            assert cadFormats.cad_extension(name) != ".prt"
            assert cad_formats.cad_extension(name) != ".prt"

    def test_the_filter_has_no_autocad_or_revit_extension(self):
        allow = {p[1:] for p in _template()["overrides"]["inputFileFilters"]["allow"] if p.count(".") == 1}
        assert not allow & set(cad_formats.AUTOCAD_REVIT_EXTENSIONS)

    def test_the_pipeline_filter_has_no_cad_extension(self):
        allow = {p[1:].lower() for p in _load("pipeline.json")["systemConfig"]["inputFileFilters"]["allow"]}
        assert not allow & set(cad_formats.ALL_CAD_EXTENSIONS)

    def test_the_pipeline_description_names_no_cad_format_it_does_not_allow(self):
        description = _load("pipeline.json")["description"].upper()
        for extension in cad_formats.ALL_CAD_EXTENSIONS:
            assert not re.search(r"[ ,]" + re.escape(extension[1:].upper()) + r"[ ,.]", description), extension

    def test_the_marker_is_the_launchers_native_marker(self):
        body = json.loads(_template()["configBody"])
        assert body[cadFormats.TEMPLATE_KEY] == cadFormats.TEMPLATE_NATIVE
        assert _template()["templateName"] == cadFormats.TEMPLATE_NAMES[cadFormats.TEMPLATE_NATIVE]

    def test_the_launcher_accepts_what_the_template_writes_and_names_the_template_otherwise(self):
        config = _rendered()
        for extension in sorted(cad_formats.NATIVE_CAD_EXTENSIONS):
            cadFormats.check_template("a" + extension, extension, config)
            with pytest.raises(cadFormats.CadRefused, match="'Native CAD to USD' template"):
                cadFormats.check_template("a" + extension, extension, {"outputType": ".stl"})
        for extension in sorted(cad_formats.AUTOCAD_REVIT_EXTENSIONS):
            with pytest.raises(cadFormats.CadRefused, match="'AutoCAD and Revit to USD' template"):
                cadFormats.check_template("a" + extension, extension, config)

    def test_a_mesh_template_never_writes_the_marker(self):
        for name in os.listdir(os.path.join(_SCHEMA, "templates")):
            if name[:-5] not in (TEMPLATE_ID, "convert-autocad-revit-to-usd") and name.endswith(".json"):
                body = json.loads(_load("templates", name)["configBody"])
                assert cadFormats.TEMPLATE_KEY not in body, name


@pytest.mark.unit
class TestTheTemplateIsRegisteredOnlyWithItsSwitch:
    def _source(self):
        with open(_CONSTRUCT, encoding="utf-8") as handle:
            return handle.read()

    def test_the_construct_gates_the_template_file_on_the_switch(self):
        # The behaviour is asserted on the synthesized stack in
        # ``infra/test/pipelines/conversion3dBasicCadTemplateRegistration.test.ts``; this holds the file name the
        # construct gates equal to the template's.
        text = self._source()
        assert f'file: "{TEMPLATE_ID}.json"' in text
        assert "block.nvidiaCadConverter?.enabled === true" in text


class TestTheInstructionsPromiseOnlyWhatTheWorkerDoes:
    def test_a_missing_assembly_part_is_not_promised_in_the_results(self):
        # D3: the converter names no component it cannot find, so the results cannot list one.
        text = _template()["inputInstructions"]
        assert "listed in the run's results" not in text
        assert "nothing in the results names the missing ones" in text
