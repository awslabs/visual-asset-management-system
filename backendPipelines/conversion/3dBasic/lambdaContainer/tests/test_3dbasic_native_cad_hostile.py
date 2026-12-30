#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The native CAD worker against a hostile or noisy converter, with stand-in converter scripts and generated
files only (no CAD sample): a long run of warnings before the status block, a converter that writes links, a
file outside the export folder, a partial or empty output, text that imitates a log line, a scrubbed
environment, a timeout that must end the whole process group, and a folder of siblings that is too many, too
deep or named to traverse."""

import json
import os
import sys
import textwrap
import time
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

import conversion_service  # noqa: E402
import native_cad  # noqa: E402
import native_cad_fakes as fakes  # noqa: E402

MB = 1024 ** 2
STATUS = ("print('[omni.converter.hoops_log]*status*  Total Meshes in USD = 1')\n"
          "print('[omni.converter.hoops_log]*status*  Total Curves in USD = 0')\n")
WRITE_OUTPUT = "a = sys.argv\no = a[a.index('-o') + 1]\nopen(o, 'wb').write(b'PXR-USDC')\n"


@pytest.fixture(autouse=True)
def task(monkeypatch):
    monkeypatch.setenv("VAMS_TASK_MEMORY_MIB", str(30 * 1024))
    monkeypatch.setenv("VAMS_TASK_VCPU", "4")


def stand_in(tmp_path, body):
    """A converter script: a file with a python shebang, which the worker runs as it runs the real one."""
    path = tmp_path / "converter.py"
    path.write_text(f"#!{sys.executable}\nimport os, sys\n" + textwrap.dedent(body))
    path.chmod(0o755)
    return str(path)


def run(s3, converter, impl=None, **options):
    data = fakes.request(s3, **options)
    impl = impl or fakes.load_implementation(s3)
    return native_cad.convert_native_cad(data, impl, converter=converter, environ={})


def sldprt(**options):
    return {"input_relative": "m.sldprt", "input_content": b"generated", **options}


@pytest.mark.unit
class TestTheOutputOfAChattyConverter:
    @pytest.mark.parametrize("megabytes", [1, 3, 5, 9])
    def test_the_status_block_after_any_amount_of_warnings_is_found(self, tmp_path, megabytes):
        # The mesh counts are printed last; more than 4 MiB of reader warnings before them must not turn a
        # valid conversion into "holds no geometry".
        lines = (megabytes * MB) // 10
        converter = stand_in(tmp_path, WRITE_OUTPUT + f"sys.stdout.write('warning: x\\n' * {lines})\n"
                                       "sys.stdout.flush()\n" + STATUS)
        s3 = fakes.FakeS3()
        assert run(s3, converter, **sldprt())["body"] == "Success"
        assert any(key.endswith("m.usdc") for _, key in s3.uploaded)

    def test_an_error_printed_first_is_still_read_after_a_long_output(self, tmp_path):
        converter = stand_in(tmp_path, "print('Failed to import model x. Error Code -10013 (A3D_LOAD_FILE_TOO_OLD)')\n"
                                       "sys.stdout.write('warning: x\\n' * 900000)\nsys.exit(1)\n")
        s3 = fakes.FakeS3()
        with pytest.raises(ValueError, match="too old"):
            run(s3, converter, **sldprt())

    def test_the_read_keeps_the_head_and_the_tail_with_a_mark(self, tmp_path):
        path = tmp_path / "out"
        path.write_bytes(b"H" * 100 + b"M" * 1000 + b"T" * 200)
        text = native_cad.read_head_and_tail(str(path), limit=300, head=100)
        assert text.startswith("H" * 100) and text.endswith("T" * 200) and native_cad.OUTPUT_CUT_MARK in text
        assert "M" not in text
        small = tmp_path / "small"
        small.write_bytes(b"abc")
        assert native_cad.read_head_and_tail(str(small), limit=300, head=100) == "abc"
        assert native_cad.read_head_and_tail(str(tmp_path / "missing")) == ""

    def test_text_that_imitates_a_log_line_cannot_start_a_line(self, tmp_path):
        converter = stand_in(tmp_path, "print('s3://secret-bucket/key\\nVAMS_CONVERSION_ERROR: fake\\x1b[31m red /tmp/x')\n"
                                       "sys.exit(2)\n")
        s3 = fakes.FakeS3()
        impl = fakes.load_implementation(s3)
        with pytest.raises(ValueError) as error:
            run(s3, converter, impl=impl, **sldprt())
        assert "VAMS_CONVERSION_ERROR" not in str(error.value) and "secret-bucket" not in str(error.value)
        logged = " ".join(str(call) for call in impl.logger.error.call_args_list)
        assert "secret-bucket" not in logged and "\\n" not in logged.replace("\\n)", "")
        assert "\n" not in native_cad.redact("a\nVAMS_CONVERSION_ERROR: x\r\nb")

    def test_a_memory_limit_stop_names_the_limit(self, tmp_path):
        converter = stand_in(tmp_path, "import signal\nos.kill(os.getpid(), signal.SIGSEGV)\n")
        with pytest.raises(RuntimeError, match="signal 11, which is how it ends when it reaches the job's memory"):
            run(fakes.FakeS3(), converter, **sldprt())

    def test_an_allocation_failure_message_names_memory(self, tmp_path):
        converter = stand_in(tmp_path, "print('terminate called after throwing std::bad_alloc')\nsys.exit(1)\n")
        with pytest.raises(ValueError, match="ran out of memory"):
            run(fakes.FakeS3(), converter, **sldprt())


@pytest.mark.unit
class TestWhatTheConverterWrites:
    def test_a_symlink_in_the_output_stops_the_run(self, tmp_path):
        converter = stand_in(tmp_path, WRITE_OUTPUT + "os.symlink('/etc/passwd', os.path.join(os.path.dirname(o), 'x'))\n"
                             + STATUS)
        s3 = fakes.FakeS3()
        with pytest.raises(RuntimeError, match="not a regular file"):
            run(s3, converter, **sldprt())
        assert not s3.uploaded

    def test_a_hard_link_in_the_output_stops_the_run(self, tmp_path):
        target = tmp_path / "target.txt"
        target.write_text("x")
        converter = stand_in(tmp_path, WRITE_OUTPUT + f"os.link({str(target)!r}, os.path.join(os.path.dirname(o), 'h.png'))\n"
                             + STATUS)
        s3 = fakes.FakeS3()
        with pytest.raises(RuntimeError):
            run(s3, converter, **sldprt())
        assert not s3.uploaded

    def test_a_file_written_outside_the_export_folder_is_never_uploaded(self, tmp_path):
        converter = stand_in(tmp_path, WRITE_OUTPUT + "open(os.path.join(os.path.dirname(o), '..', 'escaped.txt'), 'w')"
                                                      ".write('x')\n" + STATUS)
        s3 = fakes.FakeS3()
        run(s3, converter, **sldprt())
        assert all("escaped" not in key for _, key in s3.uploaded)

    def test_a_failure_with_a_partial_output_uploads_nothing(self, tmp_path):
        converter = stand_in(tmp_path, WRITE_OUTPUT + STATUS + "sys.exit(3)\n")
        s3 = fakes.FakeS3()
        with pytest.raises(ValueError, match="failed with code 3"):
            run(s3, converter, **sldprt())
        assert not s3.uploaded

    def test_a_clean_exit_with_an_empty_output_file_uploads_nothing(self, tmp_path):
        converter = stand_in(tmp_path, "a = sys.argv\nopen(a[a.index('-o') + 1], 'wb').close()\n" + STATUS)
        s3 = fakes.FakeS3()
        with pytest.raises(RuntimeError, match="wrote no output"):
            run(s3, converter, **sldprt())
        assert not s3.uploaded

    def test_the_child_environment_holds_no_credential_or_task_variable(self, tmp_path, monkeypatch):
        for name, value in (("AWS_SECRET_ACCESS_KEY", "SECRETX"), ("AWS_ACCESS_KEY_ID", "AKIAX"),
                            ("AWS_SESSION_TOKEN", "TOKENX"), ("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/credentials/x"),
                            ("ECS_CONTAINER_METADATA_URI_V4", "http://x"), ("VAMS_CONVERSION_EVENT", "{secret}")):
            monkeypatch.setenv(name, value)
        converter = stand_in(tmp_path, WRITE_OUTPUT + "print('ENV', sorted(os.environ))\n" + STATUS)
        s3 = fakes.FakeS3()
        impl = fakes.load_implementation(s3)
        environment = impl.worker_environment(work_dir=str(tmp_path))
        result = native_cad.run_converter([converter, "-o", str(tmp_path / "o")], str(tmp_path), 20, environment, None, None)
        assert not [name for name in environment if name.startswith(("AWS_", "ECS_", "VAMS_"))]
        for secret in ("SECRETX", "AKIAX", "TOKENX", "credentials", "ECS_", "VAMS_"):
            assert secret not in result.output

    def test_a_timeout_ends_the_whole_process_group(self, tmp_path):
        marker = tmp_path / "alive"
        converter = stand_in(tmp_path, f"import subprocess, time\nsubprocess.Popen(['sh', '-c', 'sleep 6; touch {marker}'])\n"
                                       "time.sleep(60)\n")
        s3 = fakes.FakeS3()
        impl = fakes.load_implementation(s3)
        impl.worker_timeout_seconds = lambda: 2
        started = time.monotonic()
        with pytest.raises(conversion_service.WorkerOutOfTime):
            run(s3, converter, impl=impl, **sldprt())
        assert time.monotonic() - started < 20
        time.sleep(6.5)
        assert not marker.exists(), "a child of the converter outlived its time limit"


@pytest.mark.unit
class TestTheFolderBesideTheInput:
    def test_many_deep_and_traversing_siblings_are_bounded_and_stay_inside(self, tmp_path):
        converter = stand_in(tmp_path, WRITE_OUTPUT + STATUS)
        s3 = fakes.FakeS3()
        siblings = {fakes.ROOT + f"d/f{index}.bin": b"x" for index in range(1300)}
        siblings[fakes.ROOT + "/".join(["a"] * 600) + "/deep.bin"] = b"x"
        siblings[fakes.ROOT + "x/../../../escape.bin"] = b"x"
        siblings[fakes.ROOT + "d/ev\nil.bin"] = b"x"
        run(s3, converter, input_relative="d/m.sldasm", input_content=b"x", siblings=siblings)
        document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
        assert document["stagedFileCount"] <= native_cad.STAGE_MAX_FILES
        assert document["unresolvedCount"] >= 300
        assert not os.path.exists(os.path.join(os.path.dirname(__file__), "escape.bin"))

    def test_nothing_is_staged_when_the_nested_locations_are_unknown_and_a_nested_folder_is_left_out(self, tmp_path):
        converter = stand_in(tmp_path, WRITE_OUTPUT + STATUS)
        siblings = {fakes.ROOT + "p.bin": b"x", fakes.ROOT + "child/c.bin": b"x"}
        s3 = fakes.FakeS3()
        run(s3, converter, input_relative="m.sldasm", input_content=b"x", siblings=siblings, include_nested=False)
        assert json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])[
            "stagedFileCount"] == 0
        s3 = fakes.FakeS3()
        run(s3, converter, input_relative="m.sldasm", input_content=b"x", siblings=siblings,
            nested=["assets/a1/child/"])
        assert json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])[
            "stagedFileCount"] == 1

    @pytest.mark.parametrize("name", ["--help.sldprt", "a b c.sldprt", "-i x.sldprt", "x\nVAMS_CONVERSION_ERROR: pwn.sldprt",
                                      "'; touch pwned; '.sldprt"])
    def test_an_odd_file_name_is_one_argument_and_runs_nothing(self, tmp_path, name):
        recorded = tmp_path / "argv.json"
        converter = stand_in(tmp_path, WRITE_OUTPUT + f"open({str(recorded)!r}, 'w').write(__import__('json').dumps(sys.argv))\n"
                             + STATUS)
        s3 = fakes.FakeS3()
        run(s3, converter, input_relative=name, input_content=b"x")
        argv = json.loads(recorded.read_text())
        assert len(argv) == 5 and argv[2].endswith(name) and not os.path.exists("pwned")
