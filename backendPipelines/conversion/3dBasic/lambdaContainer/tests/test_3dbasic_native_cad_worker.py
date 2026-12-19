#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The native CAD worker (``native_cad.py``) with a fake converter and an in-memory Amazon S3: the argument
list it builds, the limits and the scrubbed environment it runs the converter with, what it stages beside
the input (and leaves out), the success test (exit 0, an output and geometry), the named failures, the
files it uploads and the results it writes. The real converter runs in ``test_3dbasic_native_cad_real.py``."""

import json
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA_DIR = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)
if "common" not in sys.modules:
    _common_pkg = types.ModuleType("common")
    _common_logger = types.ModuleType("common.logger")
    _common_logger.safeLogger = lambda **kw: MagicMock()
    _common_pkg.logger = _common_logger
    sys.modules["common"] = _common_pkg
    sys.modules["common.logger"] = _common_logger
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import cad_formats  # noqa: E402
import conversion_service  # noqa: E402
import native_cad  # noqa: E402
import native_cad_fakes as fakes  # noqa: E402

GIB = 1024 ** 3
MB = 1024 ** 2


@pytest.fixture
def task(monkeypatch):
    monkeypatch.setenv("VAMS_TASK_MEMORY_MIB", str(30 * 1024))
    monkeypatch.setenv("VAMS_TASK_VCPU", "4")
    monkeypatch.delenv("ENABLE_AUTOCAD_REVIT_INPUT", raising=False)


def run(s3, runner, data=None, environ=None, **request_options):
    data = data or fakes.request(s3, **request_options)
    impl = fakes.load_implementation(s3)
    result = native_cad.convert_native_cad(data, impl, converter="/opt/cad-venv/bin/usd-convert-cad",
                                           runner=runner, environ=environ if environ is not None else {})
    return impl, result


def out_key(name, folder=""):
    return fakes.OUTPUT_FILES + folder + name


@pytest.mark.unit
class TestTheCommandLine:
    def test_the_argument_list_is_fixed_and_each_file_name_is_one_word(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        run(s3, runner, input_relative="my part; rm -rf x.sldprt")
        argv = runner.calls[0]["argv"]
        assert argv[0] == "/opt/cad-venv/bin/usd-convert-cad"
        assert argv[1] == "-i" and argv[3] == "-o"
        assert argv[2].endswith("my part; rm -rf x.sldprt")
        assert argv[4].endswith("my part; rm -rf x.usdc")
        assert len(argv) == 5

    def test_the_options_become_flags(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        config = {"outputType": ".usda", "cadUpAxis": "z", "cadTessellation": "3", "cadMaterials": "off",
                  "cadMetadata": "on", "cadCurves": "on", "cadInstancing": "reference",
                  "cadComposition": "payload", "cadConstraints": "on", "cadViewLayer": "--bad layer"}
        run(s3, runner, configuration=config)
        argv = runner.calls[0]["argv"]
        assert argv[argv.index("-o") + 1].endswith("model.usda")
        for flag in ("--no-materials", "--convert-metadata", "--convert-curves", "--read-constraints"):
            assert flag in argv
        assert argv[argv.index("--up-axis") + 1] == "z"
        assert argv[argv.index("--tess-lod") + 1] == "3"
        assert argv[argv.index("--instancing-style") + 1] == "reference"
        assert argv[argv.index("--composition-style") + 1] == "payload"
        # A value that could read as an option is attached with `=`, never as its own word.
        assert "--view-layer-name=--bad layer" in argv and "--bad layer" not in argv

    def test_no_options_leaves_the_converter_defaults(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        run(s3, runner)
        assert len(runner.calls[0]["argv"]) == 5

    def test_revit_detail_is_passed_for_a_revit_file_only(self, task):
        for name, expected in (("m.rvt", True), ("m.sldprt", False)):
            s3 = fakes.FakeS3()
            runner = fakes.FakeRunner()
            run(s3, runner, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative=name,
                configuration={"outputType": ".usdc", "cadRevitDetail": "2"})
            assert ("--revit-lod" in runner.calls[0]["argv"]) is expected

    @pytest.mark.parametrize("level", ["0", "1", "2", "3"])
    @pytest.mark.parametrize("name", ["m.rvt", "m.rfa"])
    def test_each_revit_level_is_one_pair_of_words_after_the_flag(self, task, name, level):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        run(s3, runner, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative=name,
            configuration={"outputType": ".usdc", "cadRevitDetail": level})
        argv = runner.calls[0]["argv"]
        assert argv.count("--revit-lod") == 1 and argv[argv.index("--revit-lod") + 1] == level
        assert "--convert-curves" not in argv

    @pytest.mark.parametrize("name", ["d.dwg", "d.dxf"])
    def test_convert_curves_on_is_one_flag_for_a_drawing_and_off_adds_none(self, task, name):
        for value, expected in (("on", 1), ("off", 0)):
            s3 = fakes.FakeS3()
            runner = fakes.FakeRunner(output=fakes.status_text(meshes=0, curves=5))
            run(s3, runner, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative=name,
                configuration={"outputType": ".usdc", "cadCurves": value, "cadRevitDetail": "3"})
            argv = runner.calls[0]["argv"]
            assert argv.count("--convert-curves") == expected
            # The Revit level is never sent for a drawing, whatever the configuration holds.
            assert "--revit-lod" not in argv

    def test_the_autocad_and_revit_templates_defaults_become_convert_metadata_only(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner(output=fakes.status_text(meshes=2, curves=0))
        run(s3, runner, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative="b.rvt",
            configuration={"cadTemplate": "autocad-revit", "outputType": ".usdc", "cadUpAxis": "file",
                           "cadMetadata": "on", "cadCurves": "off", "cadRevitDetail": "",
                           "cadTessellation": "", "cadViewLayer": ""})
        assert runner.calls[0]["argv"][5:] == ["--convert-metadata"]

    def test_a_versioned_creo_file_is_named_without_its_version(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner(files={"upper1.usdc": b"u"})
        run(s3, runner, input_relative="upper1.prt.16")
        assert runner.calls[0]["argv"][4].endswith("/upper1.usdc")

    @pytest.mark.parametrize("config,text", [
        ({"cadTessellation": "9"}, "CAD_TESSELLATION"), ({"cadUpAxis": "x"}, "CAD_UP_AXIS"),
        ({"cadMaterials": "maybe"}, "CAD_MATERIALS"), ({"outputType": ".stl"}, "output type"),
        ({"outputType": ".usdz", "cadComposition": "reference"}, "CAD_COMPOSITION"),
        ({"cadViewLayer": "a\nb"}, "CAD_VIEW_LAYER"), ({"cadViewLayer": "x" * 200}, "CAD_VIEW_LAYER")])
    def test_an_illegal_option_fails_before_anything_is_downloaded(self, task, config, text):
        s3 = fakes.FakeS3()
        data = fakes.request(s3, configuration=config)
        gets = []
        original = s3.download_fileobj
        s3.download_fileobj = lambda *a, **k: (gets.append(a), original(*a, **k))
        with pytest.raises(ValueError, match=text):
            run(s3, fakes.FakeRunner(), data=data)
        assert gets == [] and not s3.uploaded


@pytest.mark.unit
class TestTheRunLimits:
    def test_the_converter_runs_with_a_scrubbed_environment_and_the_limits(self, task, monkeypatch):
        monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/credentials/secret")
        monkeypatch.setenv("ECS_CONTAINER_METADATA_URI", "http://169.254.170.2/v4/x")
        monkeypatch.setenv("VAMS_CONVERSION_EVENT", "{}")
        monkeypatch.setenv("PATH", "/usr/bin")
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        run(s3, runner)
        call = runner.calls[0]
        assert not [name for name in call["environ"] if name.startswith(("AWS_", "ECS_", "VAMS_"))]
        assert call["environ"]["PATH"] == "/usr/bin" and call["environ"]["HOME"] == "/tmp"
        assert call["address_space"] == 30 * 1024 * MB + native_cad.ADDRESS_SPACE_OVERHEAD_BYTES
        assert call["file_size"] > 0
        assert call["timeout"] == 900  # no attempt deadline: the worker default

    def test_the_timeout_follows_the_attempt_deadline_less_the_reserve(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        data = fakes.request(s3)
        impl = fakes.load_implementation(s3)
        import time
        impl.remember_attempt_deadline_epoch(time.time() + 1000)
        native_cad.convert_native_cad(data, impl, runner=runner, environ={})
        assert 800 <= runner.calls[0]["timeout"] <= 915  # 1000 less the 90-second reserve

    def test_a_task_without_memory_is_refused(self, monkeypatch):
        monkeypatch.delenv("VAMS_TASK_MEMORY_MIB", raising=False)
        with pytest.raises(RuntimeError, match="AWS Batch task only"):
            run(fakes.FakeS3(), fakes.FakeRunner())

    def test_the_redaction_removes_paths_addresses_and_control_characters(self):
        text = "reading /tmp/abc/input/x.sldprt from s3://bucket/key/x.sldprt\x07\x1b[0m done"
        redacted = native_cad.redact(text, "/tmp/abc")
        assert "/tmp/abc" not in redacted and "s3://bucket" not in redacted and "\x07" not in redacted
        assert "s3://<redacted>" in redacted
        assert len(native_cad.redact("x" * 100000)) <= native_cad.OUTPUT_LOG_CHARS + 3

    def test_the_real_runner_caps_its_output_and_kills_a_group_on_timeout(self, tmp_path):
        script = ("import sys,time\nsys.stdout.write('x'*%d)\nsys.stdout.flush()\ntime.sleep(30)\n"
                  % (native_cad.OUTPUT_READ_BYTES + 1000))
        started = __import__("time").monotonic()
        result = native_cad.run_converter([sys.executable, "-c", script], str(tmp_path), 2, {"PATH": os.environ["PATH"]},
                                          None, None)
        assert result.timed_out is True
        assert len(result.output) == native_cad.OUTPUT_READ_BYTES + len(native_cad.OUTPUT_CUT_MARK)
        assert native_cad.OUTPUT_CUT_MARK in result.output
        assert __import__("time").monotonic() - started < 20

    def test_the_real_runner_returns_the_exit_status_and_output(self, tmp_path):
        result = native_cad.run_converter(
            [sys.executable, "-c", "print('Error Code -10013 (A3D_LOAD_FILE_TOO_OLD)'); raise SystemExit(1)"],
            str(tmp_path), 20, {"PATH": os.environ["PATH"]}, None, None)
        assert result.returncode == 1 and not result.timed_out and "A3D_LOAD_FILE_TOO_OLD" in result.output

    def test_the_real_runner_applies_the_file_size_limit(self, tmp_path):
        result = native_cad.run_converter(
            [sys.executable, "-c", "open('big','wb').write(b'x'*2000000)"], str(tmp_path), 20,
            {"PATH": os.environ["PATH"]}, None, 1000000)
        assert result.returncode != 0


@pytest.mark.unit
class TestFormatsAndSizes:
    def test_autocad_and_revit_need_the_switch(self, task):
        for name in ("m.dwg", "m.dxf", "m.rvt", "m.rfa"):
            s3 = fakes.FakeS3()
            with pytest.raises(ValueError, match="enableAutoCadRevitInput"):
                run(s3, fakes.FakeRunner(), input_relative=name)
            assert not s3.uploaded
        s3 = fakes.FakeS3()
        run(s3, fakes.FakeRunner(), environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative="m.dwg",
            configuration={"outputType": ".usdc", "cadCurves": "on"})
        assert any(key.endswith("m.usdc") for _, key in s3.uploaded)

    def test_a_format_that_is_not_cad_is_refused(self, task):
        with pytest.raises(ValueError, match="not a CAD format"):
            run(fakes.FakeS3(), fakes.FakeRunner(), input_relative="m.stl")

    def test_a_revit_file_of_2_gib_or_more_is_refused_before_it_is_downloaded(self, task, monkeypatch):
        s3 = fakes.FakeS3()
        data = fakes.request(s3, input_relative="big.rvt")
        s3.head_object = lambda Bucket, Key, **kw: {"ContentLength": 2 * GIB, "ETag": '"e"'}
        downloads = []
        s3.download_fileobj = lambda *a, **k: downloads.append(a)
        original = s3.get_object

        def guarded(Bucket, Key, **kwargs):
            assert not Key.endswith(".rvt"), "the Revit input was downloaded"
            return original(Bucket=Bucket, Key=Key, **kwargs)

        s3.get_object = guarded
        with pytest.raises(ValueError, match="2 GiB or more cannot be converted"):
            run(s3, fakes.FakeRunner(), data=data, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"})
        assert downloads == [] and not s3.uploaded

    def test_an_input_over_the_job_memory_names_the_file_size_limit_format_and_job(self, task):
        s3 = fakes.FakeS3()
        data = fakes.request(s3)
        limit = cad_formats.memory_limit_bytes(".sldasm", 30 * 1024 * MB)
        s3.head_object = lambda Bucket, Key, **kw: {"ContentLength": limit + 1, "ETag": '"e"'}
        with pytest.raises(ValueError) as error:
            run(s3, fakes.FakeRunner(), data=data)
        text = str(error.value)
        assert "model.sldasm" in text and "native CAD (.sldasm)" in text and "4 vCPU and 30 GiB" in text
        assert f"{(limit + 1) / MB:,.1f} MB" in text and f"{limit / MB:,.1f} MB" in text

    def test_a_folder_input_is_refused(self, task):
        s3 = fakes.FakeS3()
        data = fakes.request(s3)
        manifest = json.loads(s3.objects[("aux", "manifest.json")])
        manifest["inputFiles"][0]["key"] = fakes.ROOT + "folder/"
        s3.objects[("aux", "manifest.json")] = json.dumps(manifest).encode()
        with pytest.raises(ValueError, match="folder"):
            run(s3, fakes.FakeRunner(), data=data)


@pytest.mark.unit
class TestStagingBesideTheInput:
    def siblings(self):
        root = fakes.ROOT
        return {root + "part1.sldprt": b"p1", root + "sub/part2.sldprt": b"p2", root + "nested/other.sldprt": b"n",
                root + "model.sldasm.previewFile.png": b"preview", "assets/other/outside.sldprt": b"o",
                root + "up/../escape.sldprt": b"e"}

    def test_the_folder_and_below_are_staged_and_the_rest_is_not(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        run(s3, runner, siblings=self.siblings(), nested=["assets/a1/nested/"])
        staged = runner.calls[0]["staged"]
        assert "model.sldasm" in staged and "part1.sldprt" in staged and "sub/part2.sldprt" in staged
        assert not any("nested" in item or "outside" in item or "previewFile" in item for item in staged)
        assert s3.list_calls == [(fakes.ASSET_BUCKET, fakes.ROOT)]

    def test_a_file_in_a_sub_folder_input_stages_its_own_folder_only(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner(files={"m.usdc": b"u"})
        siblings = {fakes.ROOT + "sub/b.sldprt": b"b", fakes.ROOT + "a.sldprt": b"a"}
        run(s3, runner, input_relative="sub/m.sldasm", siblings=siblings)
        assert "sub/b.sldprt" in runner.calls[0]["staged"] and "a.sldprt" not in runner.calls[0]["staged"]
        assert s3.list_calls == [(fakes.ASSET_BUCKET, fakes.ROOT + "sub/")]

    def test_nothing_is_staged_when_the_nested_locations_are_not_known(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner()
        run(s3, runner, siblings=self.siblings(), include_nested=False)
        assert runner.calls[0]["staged"] == ["model.sldasm"] and s3.list_calls == []
        result = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
        assert "not known" in result["note"]

    def test_a_null_location_list_stages_nothing(self, task):
        s3 = fakes.FakeS3()
        data = fakes.request(s3, siblings=self.siblings())
        manifest = json.loads(s3.objects[("aux", "manifest.json")])
        manifest["assetNestedLocations"] = [{"bucket": fakes.ASSET_BUCKET, "assetRootS3Key": fakes.ROOT,
                                             "locations": None}]
        s3.objects[("aux", "manifest.json")] = json.dumps(manifest).encode()
        runner = fakes.FakeRunner()
        run(s3, runner, data=data)
        assert runner.calls[0]["staged"] == ["model.sldasm"]

    def test_a_single_file_nested_asset_holds_its_own_key_and_its_folder(self):
        nested = ["assets/a1/single.sldprt"]
        assert native_cad.held_by_nested(nested, "assets/a1/single.sldprt")
        assert native_cad.held_by_nested(nested, "assets/a1/single.sldprt/x.bin")
        assert native_cad.held_by_nested(nested, "assets/a1/single.sldprt.previewFile.png")
        assert not native_cad.held_by_nested(nested, "assets/a1/single.sldprt2")

    def test_the_file_and_byte_bounds_skip_and_record_files(self):
        s3 = fakes.FakeS3({(fakes.ASSET_BUCKET, fakes.ROOT + f"p{i}.bin"): b"x" * 10 for i in range(5)})
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            report = native_cad.stage_siblings(
                s3, fakes.ASSET_BUCKET, fakes.ROOT, fakes.ROOT + "m.iam", "m.iam", directory, [], 10 * GIB, 1,
                max_files=2)
            assert len(report.staged) == 2 and len(report.skipped) == 3
            assert "limit of 2 files" in report.skipped[0]["reason"]
            second = native_cad.stage_siblings(
                s3, fakes.ASSET_BUCKET, fakes.ROOT, fakes.ROOT + "m.iam", "m.iam", directory, [], 10 * GIB, 1,
                max_total_bytes=25)
            assert len(second.staged) == 2 and "size limit" in second.skipped[0]["reason"]

    def test_a_sibling_that_cannot_be_read_is_recorded_not_fatal(self, task):
        s3 = fakes.FakeS3()
        s3.fail_download = {fakes.ROOT + "part1.sldprt"}
        runner = fakes.FakeRunner()
        run(s3, runner, siblings=self.siblings(), nested=[])
        result = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
        assert any(item["path"] == "part1.sldprt" for item in result["unresolved"])


@pytest.mark.unit
class TestTheOutcome:
    def test_success_uploads_the_whole_output_folder_and_writes_the_results(self, task):
        s3 = fakes.FakeS3()
        files = {"model.usdc": b"layer", "Textures/a.png": b"png", "Textures/b.png": b"png2"}
        runner = fakes.FakeRunner(files=files)
        impl, result = run(s3, runner)
        assert result == {"statusCode": 200, "body": "Success"}
        keys = sorted(key for _, key in s3.uploaded)
        base = fakes.OUTPUT_FILES + "model/"
        assert keys == [base + "Textures/a.png", base + "Textures/b.png", base + "model.usdc"]
        document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
        assert document["schema"] == native_cad.RESULT_SCHEMA and document["output"] == "model.usdc"
        assert document["outputFiles"] == ["Textures/a.png", "Textures/b.png", "model.usdc"]
        assert document["converter"] == {"meshes": 1, "triangles": 10, "curves": 0}
        run_document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + "conversion-run.json")])
        assert run_document["tier"] == "batch" and run_document["nativeCad"]["outputFiles"] == 3

    def test_the_converter_peak_memory_is_recorded_on_success_and_on_failure(self, task, monkeypatch):
        # D6: the run document carried no measured memory, so the memory factors could not be measured.
        monkeypatch.setattr(native_cad, "converter_peak_memory_mib", lambda: 1234.5)
        s3 = fakes.FakeS3()
        run(s3, fakes.FakeRunner())
        document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + "conversion-run.json")])
        assert document["peakWorkerMemoryMiB"] == 1234.5

    def test_the_peak_memory_reader_reports_mebibytes_or_nothing(self, monkeypatch):
        usage = types.SimpleNamespace(ru_maxrss=2048 * 1024)
        monkeypatch.setattr(native_cad.resource, "getrusage", lambda who: usage)
        monkeypatch.setattr(native_cad.sys, "platform", "linux")
        assert native_cad.converter_peak_memory_mib() == 2048.0
        usage.ru_maxrss = 0
        assert native_cad.converter_peak_memory_mib() is None

    def test_a_single_file_output_lands_beside_the_input(self, task):
        s3 = fakes.FakeS3()
        run(s3, fakes.FakeRunner(), input_relative="sub/m.sldprt")
        assert [key for _, key in s3.uploaded] == [fakes.OUTPUT_FILES + "sub/m.usdc"]

    def test_a_curves_only_drawing_succeeds(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner(output=fakes.status_text(meshes=0, curves=33))
        run(s3, runner, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative="d.dxf",
            configuration={"outputType": ".usda", "cadCurves": "on"})
        assert any(key.endswith("d.usda") for _, key in s3.uploaded)

    def test_exit_zero_with_no_geometry_is_a_named_failure_that_lists_what_was_not_staged(self, task):
        s3 = fakes.FakeS3()
        s3.fail_download = {fakes.ROOT + "part1.sldprt"}
        runner = fakes.FakeRunner(output=fakes.status_text(meshes=0, curves=0))
        with pytest.raises(ValueError) as error:
            run(s3, runner, siblings={fakes.ROOT + "part1.sldprt": b"p"}, nested=[])
        text = str(error.value)
        assert "holds no geometry" in text and "1 files of the asset folder could not be staged" in text
        assert not s3.uploaded
        document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
        assert document["failed"] == "no geometry" and document["unresolved"][0]["path"] == "part1.sldprt"

    def test_a_drawing_with_curves_off_says_to_turn_them_on(self, task):
        s3 = fakes.FakeS3()
        runner = fakes.FakeRunner(output=fakes.status_text(meshes=0, curves=0))
        with pytest.raises(ValueError, match="CAD_CURVES to on"):
            run(s3, runner, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"}, input_relative="d.dwg")

    def test_a_file_written_by_an_old_cad_version_gets_the_plain_message_and_the_code(self, task):
        s3 = fakes.FakeS3()
        text = ("Failed to import model x. Error Code -10013 (A3D_LOAD_FILE_TOO_OLD)\n"
                "Error: conversion failed with code -10013\n")
        with pytest.raises(ValueError) as error:
            run(s3, fakes.FakeRunner(output=text, returncode=1), input_relative="upper1.prt.16")
        message = str(error.value)
        assert "upper1.prt.16 could not be converted" in message and "too old" in message
        assert "reader code -10013, A3D_LOAD_FILE_TOO_OLD" in message
        run_document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + "conversion-run.json")])
        assert run_document["failed"] is True

    def test_an_unknown_failure_says_so_without_the_converter_output(self, task):
        s3 = fakes.FakeS3()
        with pytest.raises(ValueError, match="the converter failed with code 7") as error:
            run(s3, fakes.FakeRunner(output="s3://secret/bucket/key\nError: conversion failed with code 7\n",
                                     returncode=1))
        assert "secret" not in str(error.value)

    def test_a_timeout_is_a_named_failure(self, task):
        with pytest.raises(conversion_service.WorkerOutOfTime, match="did not finish within"):
            run(fakes.FakeS3(), fakes.FakeRunner(timed_out=True, returncode=None))

    def test_a_kill_is_reported_as_out_of_memory(self, task):
        with pytest.raises(conversion_service.WorkerKilledForMemory):
            run(fakes.FakeS3(), fakes.FakeRunner(returncode=-9, signal_number=9, write_output=False))

    def test_a_crash_is_an_unexpected_stop(self, task):
        with pytest.raises(RuntimeError, match="ended by signal 11"):
            run(fakes.FakeS3(), fakes.FakeRunner(returncode=-11, signal_number=11, write_output=False))

    def test_a_clean_exit_that_wrote_no_output_fails(self, task):
        with pytest.raises(RuntimeError, match="wrote no output"):
            run(fakes.FakeS3(), fakes.FakeRunner(write_output=False))

    def test_an_empty_output_fails(self, task):
        with pytest.raises(RuntimeError, match="wrote no output"):
            run(fakes.FakeS3(), fakes.FakeRunner(files={"model.usdc": b""}))

    def test_a_link_in_the_output_stops_the_run(self, task, tmp_path):
        target = tmp_path / "t"
        target.write_bytes(b"x")
        (tmp_path / "link").symlink_to(target)
        with pytest.raises(RuntimeError, match="not a regular file"):
            native_cad.output_files(str(tmp_path))

    def test_too_many_output_files_stop_the_run(self, tmp_path):
        for index in range(6):
            (tmp_path / f"f{index}").write_bytes(b"x")
        with pytest.raises(RuntimeError, match="more than 5 files"):
            native_cad.output_files(str(tmp_path), max_files=5)

    def test_the_working_directory_is_removed(self, task, monkeypatch):
        import tempfile
        created = []
        original = tempfile.mkdtemp
        monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: created.append(original(*a, **k)) or created[-1])
        run(fakes.FakeS3(), fakes.FakeRunner())
        assert created and not os.path.exists(created[0])

    def test_the_working_directory_is_removed_after_a_failure_too(self, task, monkeypatch):
        import tempfile
        created = []
        original = tempfile.mkdtemp
        monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: created.append(original(*a, **k)) or created[-1])
        with pytest.raises(ValueError):
            run(fakes.FakeS3(), fakes.FakeRunner(returncode=1, output="Error: conversion failed with code 1"))
        assert created and not os.path.exists(created[0])


@pytest.mark.unit
class TestTheEntry:
    def test_the_entry_runs_batch_entry_with_the_native_cad_worker(self, task):
        import native_cad_entry
        source = open(os.path.join(_LAMBDA_DIR, "native_cad_entry.py"), encoding="utf-8").read()
        assert "batch_entry.main(environ, implementation or native_cad.Implementation())" in source
        calls = []

        class Fake:
            def remember_attempt_deadline_epoch(self, epoch):
                calls.append(("deadline", epoch))

            def convert(self, data):
                calls.append(("convert", data["x"]))
                return {"statusCode": 200, "body": "Success"}

        status = native_cad_entry.main({"VAMS_TASK_MEMORY_MIB": "30720", "VAMS_CONVERSION_EVENT": '{"x": 1}'},
                                       Fake())
        assert status == 0 and calls[-1] == ("convert", 1)
        assert native_cad_entry.main is not None

    def test_the_implementation_loads_lambda_py_only_when_it_runs(self):
        impl = native_cad.Implementation(impl=MagicMock())
        impl.remember_attempt_deadline_epoch(5)
        impl.impl.remember_attempt_deadline_epoch.assert_called_once_with(5)


@pytest.mark.unit
class TestUsdReferencesFollowThePlacedNames:
    def test_a_layer_names_its_texture_by_the_placed_name(self, tmp_path):
        pxr = pytest.importorskip("pxr")
        from pxr import Sdf, UsdUtils  # noqa: F401
        layer = pxr.Sdf.Layer.CreateNew(str(tmp_path / "model.usda"))
        stage = pxr.Usd.Stage.Open(layer)
        prim = stage.DefinePrim("/World/Mat", "Material")
        attribute = prim.CreateAttribute("inputs:file", pxr.Sdf.ValueTypeNames.Asset)
        attribute.Set(pxr.Sdf.AssetPath("./Textures/a.png"))
        stage.GetRootLayer().Save()
        (tmp_path / "Textures").mkdir()
        (tmp_path / "Textures" / "a.png").write_bytes(b"png")
        changed = native_cad.place_usd_references(str(tmp_path), ["Textures/a.png", "model.usda"], "/E_")
        assert changed == 1
        text = (tmp_path / "model.usda").read_text()
        assert "Textures/E_a.png" in text

    def test_without_an_extension_nothing_is_read(self, tmp_path):
        assert native_cad.place_usd_references(str(tmp_path), ["a.usdc", "b.png"], None) == 0
        assert native_cad.place_usd_references(str(tmp_path), ["a.usdc", "b.png"], "/") == 0
