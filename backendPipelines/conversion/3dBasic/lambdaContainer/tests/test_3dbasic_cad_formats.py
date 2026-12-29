#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``cad_formats.py``: the format switch, the option validators and the converter argument list for every
allowed option value, and the reading of the converter's answer."""

import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONTAINER = os.path.dirname(_HERE)
if _CONTAINER not in sys.path:
    sys.path.insert(0, _CONTAINER)

import cad_formats  # noqa: E402


@pytest.mark.unit
class TestTheFormatSwitch:
    @pytest.mark.parametrize("extension", sorted(cad_formats.NATIVE_CAD_EXTENSIONS))
    def test_a_native_format_needs_no_switch(self, extension):
        cad_formats.check_format("m" + extension, extension, {})

    @pytest.mark.parametrize("extension", sorted(cad_formats.AUTOCAD_REVIT_EXTENSIONS))
    def test_autocad_and_revit_need_the_switch_and_the_message_names_the_key(self, extension):
        with pytest.raises(cad_formats.CadFormatRefused, match="enableAutoCadRevitInput"):
            cad_formats.check_format("m" + extension, extension, {})
        for value in ("false", "", "yes", "1"):
            with pytest.raises(cad_formats.CadFormatRefused):
                cad_formats.check_format("m" + extension, extension, {"ENABLE_AUTOCAD_REVIT_INPUT": value})
        cad_formats.check_format("m" + extension, extension, {"ENABLE_AUTOCAD_REVIT_INPUT": "TRUE"})

    @pytest.mark.parametrize("extension", [".stl", ".step", ".stp", ".obj", ".usdc", "", ".zip"])
    def test_anything_else_is_not_a_cad_format(self, extension):
        with pytest.raises(cad_formats.CadFormatRefused, match="not a CAD format"):
            cad_formats.check_format("m" + extension, extension, {"ENABLE_AUTOCAD_REVIT_INPUT": "true"})


@pytest.mark.unit
class TestTheOptions:
    def test_every_allowed_value_of_every_option_is_accepted_and_reaches_the_command_line(self):
        for key, (tag, allowed, _default) in cad_formats.OPTION_KEYS.items():
            for value in allowed:
                options = cad_formats.CadOptions.from_config({key: value})
                assert options[key] == value
                argv = cad_formats.build_argv("c", "in.rvt", "out.usdc", options, ".rvt")
                assert argv[:5] == ["c", "-i", "in.rvt", "-o", "out.usdc"]

    def test_the_template_tags_are_upper_snake_names(self):
        for key, (tag, _allowed, _default) in cad_formats.OPTION_KEYS.items():
            assert tag.startswith("CAD_") and tag == tag.upper() and " " not in tag, key

    @pytest.mark.parametrize("output", cad_formats.OUTPUT_TYPES)
    def test_every_output_type_is_accepted(self, output):
        assert cad_formats.CadOptions.from_config({}, output) == {}

    def test_usdz_takes_the_default_composition_only(self):
        cad_formats.CadOptions.from_config({"cadComposition": "none"}, ".usdz")
        cad_formats.CadOptions.from_config({}, ".usdz")
        for value in ("reference", "payload"):
            with pytest.raises(ValueError, match="CAD_COMPOSITION"):
                cad_formats.CadOptions.from_config({"cadComposition": value}, ".usdz")

    @pytest.mark.parametrize("value", [True, 3.5, ["1"], {"a": 1}, "9", "-1", "yes"])
    def test_a_value_outside_the_set_is_refused_naming_the_tag(self, value):
        with pytest.raises(ValueError, match="CAD_TESSELLATION must be one of 0, 1, 2, 3, 4"):
            cad_formats.CadOptions.from_config({"cadTessellation": value})

    def test_an_integer_value_is_read_as_its_string(self):
        assert cad_formats.CadOptions.from_config({"cadTessellation": 3}) == {"cadTessellation": "3"}

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_an_empty_value_leaves_the_converter_default(self, value):
        assert cad_formats.CadOptions.from_config({"cadTessellation": value, "cadViewLayer": value}) == {}

    @pytest.mark.parametrize("layer", ["Layer 1", "A-B_c", "名前"])
    def test_a_view_layer_name_is_accepted(self, layer):
        assert cad_formats.CadOptions.from_config({"cadViewLayer": layer})["cadViewLayer"] == layer

    @pytest.mark.parametrize("layer", [" lead", "trail ", "a\x00b", "a\nb", "x" * 129, 5])
    def test_an_unsafe_view_layer_name_is_refused(self, layer):
        with pytest.raises(ValueError, match="CAD_VIEW_LAYER"):
            cad_formats.CadOptions.from_config({"cadViewLayer": layer})

    def test_an_unknown_output_type_is_refused(self):
        with pytest.raises(ValueError, match="output type"):
            cad_formats.CadOptions.from_config({}, ".glb")

    def test_the_command_line_carries_no_flag_for_a_default_that_is_the_converters(self):
        options = cad_formats.CadOptions.from_config({"cadUpAxis": "file", "cadMaterials": "on",
                                                      "cadMetadata": "off", "cadCurves": "off",
                                                      "cadConstraints": "off"})
        assert cad_formats.build_argv("c", "i", "o", options, ".prt") == ["c", "-i", "i", "-o", "o"]

    def test_a_view_layer_that_starts_with_a_dash_stays_one_word_with_the_option(self):
        argv = cad_formats.build_argv("c", "i", "o", {"cadViewLayer": "-x --help"}, ".prt")
        assert argv[-1] == "--view-layer-name=-x --help" and "--help" not in argv


@pytest.mark.unit
class TestTheConvertersAnswer:
    STATUS = ("[omni.converter.hoops_log]*status*  Total Meshes in USD = 3\n"
              "[omni.converter.hoops_log]*status*  Total Triangles in USD = 2199\n"
              "[omni.converter.hoops_log]*status*  Total Curves in USD = 4\n")

    def test_the_counts_are_read(self):
        report = cad_formats.parse_output(self.STATUS)
        assert (report["meshes"], report["triangles"], report["curves"]) == (3, 2199, 4)
        assert cad_formats.has_geometry(report)

    def test_a_missing_or_empty_report_has_no_geometry(self):
        assert not cad_formats.has_geometry(cad_formats.parse_output(""))
        assert not cad_formats.has_geometry(cad_formats.parse_output(
            "  Total Meshes in USD = 0\n  Total Curves in USD = 0\n"))
        assert not cad_formats.has_geometry(cad_formats.parse_output(None))

    def test_only_curves_count_as_geometry(self):
        assert cad_formats.has_geometry(cad_formats.parse_output("Total Meshes in USD = 0\nTotal Curves in USD = 5"))

    def test_the_last_report_wins(self):
        assert cad_formats.parse_output("Total Meshes in USD = 9\nTotal Meshes in USD = 2")["meshes"] == 2

    def test_a_reader_error_code_and_name_are_read(self):
        report = cad_formats.parse_output(
            "Failed to import model x. Error Code -10013 (A3D_LOAD_FILE_TOO_OLD)\n"
            "Error: conversion failed with code -10013\n")
        assert (report["errorCode"], report["errorName"]) == (-10013, "A3D_LOAD_FILE_TOO_OLD")
        assert "too old" in cad_formats.failure_message("a.prt", report)

    def test_a_bare_failure_code_is_read(self):
        report = cad_formats.parse_output("Error: conversion failed with code 5")
        assert report["errorCode"] == 5 and report["errorName"] is None
        assert "code 5" in cad_formats.failure_message("a.prt", report)

    def test_an_unmapped_reader_code_still_names_the_code(self):
        report = {"errorCode": -1, "errorName": "A3D_UNKNOWN"}
        assert "A3D_UNKNOWN" in cad_formats.failure_message("a.prt", report)

    def test_no_code_at_all_is_a_plain_failure(self):
        assert cad_formats.failure_message("a.prt", {}) == "a.prt could not be converted: the converter failed."

    def test_the_no_geometry_message_says_what_to_do(self):
        assert "component files" in cad_formats.no_geometry_message("a.iam", ".iam", 0, {})
        assert "CAD_CURVES to on" in cad_formats.no_geometry_message("a.dxf", ".dxf", 0, {})
        assert "CAD_CURVES" not in cad_formats.no_geometry_message("a.dxf", ".dxf", 0, {"cadCurves": "on"})
        assert "3 files of the asset folder" in cad_formats.no_geometry_message("a.iam", ".iam", 3, {})


@pytest.mark.unit
class TestTheSizeCheckRefusals:
    def test_each_message_names_the_file_the_size_the_limit_the_format_and_the_job(self):
        with pytest.raises(ValueError) as error:
            cad_formats.check_size("big.sldasm", ".sldasm", 900 * 1024 ** 2, 30 * 1024 ** 3, 4)
        text = str(error.value)
        for part in ("big.sldasm", "900.0 MB (943,718,400 bytes)", "native CAD (.sldasm)", "4 vCPU and 30 GiB", "Reduce the model's size"):
            assert part in text

    def test_a_revit_file_over_2_gib_is_refused_at_any_memory(self):
        with pytest.raises(ValueError, match="2 GiB or more"):
            cad_formats.check_size("p.rvt", ".rvt", 2 * 1024 ** 3, 10 ** 15)
        cad_formats.check_size("p.rvt", ".rvt", 2 * 1024 ** 3 - 1, 10 ** 15)

    def test_an_input_inside_the_limit_is_admitted(self):
        assert cad_formats.check_size("a.prt", ".prt", 100 * 1024 ** 2, 30 * 1024 ** 3) > 100 * 1024 ** 2


@pytest.mark.unit
class TestTheFailureMessages:
    @pytest.mark.parametrize("signal_number", [6, 11, 25])
    def test_a_limit_signal_names_the_memory_or_disk_limit(self, signal_number):
        text = cad_formats.signal_message("a.prt", signal_number)
        assert f"signal {signal_number}" in text and "memory or disk limit" in text

    def test_another_signal_is_named_without_a_cause(self):
        text = cad_formats.signal_message("a.prt", 15)
        assert "signal 15" in text and "limit" not in text

    def test_an_allocation_failure_in_the_output_names_memory(self):
        text = cad_formats.failure_message("a.prt", {}, "terminate called after throwing std::bad_alloc")
        assert "ran out of memory" in text

    def test_the_exit_status_is_the_code_when_the_output_has_none(self):
        assert "failed with code 3" in cad_formats.failure_message("a.prt", {}, "", 3)
        assert "failed with code 7" in cad_formats.failure_message("a.prt", {"errorCode": 7}, "", 3)

    def test_a_revit_file_over_the_job_limit_says_the_2_gib_rule_too(self):
        text = cad_formats.refusal_text("p.rvt", ".rvt", 2 * 1024 ** 3 - 1, 1454 * 1024 ** 2, 16, 120)
        assert "under 2 GiB" in text and "p.rvt" in text
        assert "under 2 GiB" not in cad_formats.refusal_text("p.dwg", ".dwg", 5, 3, 16, 120)


@pytest.mark.unit
class TestTheRefusalNumbersAndTheDxfTimeCap:
    def test_a_size_one_byte_over_the_limit_prints_a_different_number_than_the_limit(self):
        # D4: both rounded to 2,181.1 MB and read as "2,181.1 MB, over the 2,181.1 MB limit".
        limit = 2_287_070_085
        text = cad_formats.refusal_text("d.sldprt", ".sldprt", limit + 1, limit, 16, 120)
        assert "(2,287,070,086 bytes)" in text and "(2,287,070,085 bytes)" in text

    def test_a_dwg_or_dxf_limit_is_the_time_cap_on_every_job_size(self):
        # D6: the memory check alone admitted 522 MiB on 30 GiB and about 2.1 GiB on 120 GiB.
        for memory_mib in (30 * 1024, 60 * 1024, 120 * 1024):
            for extension in (".dxf", ".dwg"):
                assert cad_formats.memory_limit_bytes(extension, memory_mib * 1024 ** 2) == \
                    cad_formats.AUTOCAD_MAX_BYTES
        assert cad_formats.AUTOCAD_MAX_BYTES == 250 * 1024 ** 2

    def test_other_formats_keep_their_memory_limits(self):
        usable = int(30 * 1024 * 1024 ** 2 * 0.9) - 1536 * 1024 ** 2
        assert cad_formats.memory_limit_bytes(".sldprt", 30 * 1024 * 1024 ** 2) == usable // 50
        assert cad_formats.memory_limit_bytes(".rvt", 30 * 1024 * 1024 ** 2) == usable // 75

    def test_a_dxf_over_the_cap_is_refused_naming_the_cap_and_the_timeout(self):
        with pytest.raises(ValueError) as error:
            cad_formats.check_size("big.dxf", ".dxf", 300 * 1024 ** 2, 120 * 1024 ** 3, 16)
        text = str(error.value)
        for part in ("big.dxf", "250.0 MB", "whatever the job size", "15,300 second", "Split the drawing"):
            assert part in text
        assert "set by the job memory" not in text

    def test_a_dxf_at_the_cap_is_admitted(self):
        cad_formats.check_size("ok.dxf", ".dxf", cad_formats.AUTOCAD_MAX_BYTES, 120 * 1024 ** 3, 16)
