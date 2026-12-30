#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The shipped templates bound the GPU memory a training run needs, and a run that still runs out of
GPU memory says so (#1357).

With the upstream default model (`splatfacto`) the number of Gaussians grows without a bound until
densification stops at the last step. A 165-photo capture (4864x3648, trained at the 4K cap of
3840x2880) reached 8.3 million Gaussians at step 14,000 of 15,000 and ran out of memory on a 22 GiB
NVIDIA L4 after about 88 GPU minutes. Both templates now train `splatfacto-mcmc`, whose Gaussian count
is capped by `NUM_GAUSSIANS`, a template tag. A run whose training still runs out of GPU memory
reports that as its failure cause instead of a bare exit status.
"""

import json
import os
import re
import subprocess
import sys
from unittest import mock

import pytest

_TEMPLATES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "vamsSchema", "templates")
TEMPLATES = ("splat-objects.json", "splat-environments-360.json")


def _template(name):
    with open(os.path.join(_TEMPLATES_DIR, name)) as f:
        return json.load(f)


def _rendered_defaults(template):
    """The template's configBody with every tag at its default, as the execute form renders it."""
    body = template["configBody"]
    for tag in template["tagSchema"]:
        default = tag["default"]
        text = default if isinstance(default, str) else json.dumps(default)
        body = body.replace("{{" + tag["tagKey"] + "}}", text)
    assert "{{" not in body, body
    return json.loads(body)


@pytest.mark.unit
class TestTemplatesCapTheGaussianCount:
    @pytest.mark.parametrize("name", TEMPLATES)
    def test_default_run_trains_the_capped_model(self, name):
        config = _rendered_defaults(_template(name))

        assert config["MODEL"] == "splatfacto-mcmc"
        assert config["NUM_GAUSSIANS"] == 3000000

    @pytest.mark.parametrize("name", TEMPLATES)
    def test_the_cap_is_a_tag_the_execute_form_can_change(self, name):
        template = _template(name)
        (tag,) = [t for t in template["tagSchema"] if t["tagKey"] == "NUM_GAUSSIANS"]

        assert tag["type"] == "integer"
        assert tag["default"] == 3000000
        assert tag["required"] is False
        assert '"NUM_GAUSSIANS":{{NUM_GAUSSIANS}}' in template["configBody"]
        assert len(tag["description"]) <= 1024


@pytest.mark.unit
class TestGaussianCapValidation:
    @pytest.mark.parametrize("value", [None, "3000000", "1", " 500000 "])
    def test_a_positive_whole_number_or_no_value_is_accepted(self, container_main, value):
        assert container_main.gaussian_cap_cause(value) is None

    # "²" passes str.isdigit() and fails int(); "٣" (Arabic-Indic three) passes both.
    @pytest.mark.parametrize("value", ["0", "-5", "3e6", "3000000.0", "many", "", "²", "٣"])
    def test_anything_else_is_refused_before_the_run_starts(self, container_main, value):
        cause = container_main.gaussian_cap_cause(value)

        assert cause.startswith("NUM_GAUSSIANS must be a positive whole number")
        assert len(cause) <= container_main.FAILURE_CAUSE_MAX_LENGTH


@pytest.mark.unit
class TestGpuOutOfMemoryIsReported:
    def _run(self, container_main, capsys, script):
        status, tail, out_of_memory = container_main._run_streaming(
            [sys.executable, "-c", script], env=dict(os.environ), cwd=os.getcwd())
        return status, out_of_memory, tail, capsys.readouterr().out

    def test_output_is_passed_through_and_an_out_of_memory_error_is_noticed(self, container_main, capsys):
        script = ("import sys\n"
                  "print('Step 13700: 109893 GSs pruned. Now having 8000128 GSs.', flush=True)\n"
                  "sys.stderr.write('torch.OutOfMemoryError: CUDA out of memory. Tried to allocate "
                  "1.43 GiB.\\n')\n"
                  "sys.exit(27)\n")

        status, out_of_memory, tail, output = self._run(container_main, capsys, script)

        assert status == 27
        assert out_of_memory is True
        assert "Now having 8000128 GSs." in output
        assert "CUDA out of memory" in output
        assert tail.endswith("CUDA out of memory. Tried to allocate 1.43 GiB.")

    def test_a_run_without_the_error_is_not_reported_as_one(self, container_main, capsys):
        status, out_of_memory, tail, output = self._run(
            container_main, capsys, "import sys\nprint('Training finished')\nsys.exit(3)\n")

        assert (status, out_of_memory) == (3, False)
        assert output == "Training finished\n"
        assert tail == "Training finished"

    def test_an_error_followed_by_more_output_than_the_tail_holds_is_still_noticed(
            self, container_main, capsys):
        script = ("print('torch.OutOfMemoryError: CUDA out of memory.', flush=True)\n"
                  "for step in range(200):\n"
                  "    print('cleanup line %d' % step, flush=True)\n")

        status, out_of_memory, tail, _ = self._run(container_main, capsys, script)

        assert (status, out_of_memory) == (0, True)
        assert len(tail.splitlines()) == container_main._TAIL_LINES
        assert "CUDA out of memory" not in tail

    def test_output_that_is_not_utf8_is_forwarded_with_replacement(self, container_main, capsys):
        script = "import sys\nsys.stdout.buffer.write(b'caf\\xe9 done\\n')\n"

        status, out_of_memory, _, output = self._run(container_main, capsys, script)

        assert (status, out_of_memory) == (0, False)
        assert output == "caf\ufffd done\n"

    def test_the_child_is_waited_for_when_forwarding_its_output_fails(self, container_main, monkeypatch):
        started = []
        real_popen = subprocess.Popen

        def recording_popen(*args, **kwargs):
            started.append(real_popen(*args, **kwargs))
            return started[-1]

        class _ForwardingFailed(Exception):
            pass

        def failing_print(*_args, **_kwargs):
            raise _ForwardingFailed()

        monkeypatch.setattr(container_main.subprocess, "Popen", recording_popen)
        monkeypatch.setattr(container_main, "print", failing_print, raising=False)

        with pytest.raises(_ForwardingFailed):
            container_main._run_streaming([sys.executable, "-c", "print('first line', flush=True)"])

        (child,) = started
        assert child.returncode is not None
        assert child.stdout.closed

    def test_the_failure_cause_names_gpu_memory_and_the_cap(self, container_main, monkeypatch):
        monkeypatch.setenv("MODEL", "splatfacto-mcmc")
        monkeypatch.setenv("NUM_GAUSSIANS", "3000000")
        error = subprocess.CalledProcessError(27, "main.py")

        cause = container_main.failure_cause(error, gpu_out_of_memory=True)

        assert cause.startswith("The GPU ran out of memory (exit status 27, model splatfacto-mcmc,")
        assert "NUM_GAUSSIANS 3000000" in cause
        assert "Lower NUM_GAUSSIANS" in cause
        # The markers match an out-of-memory line from any GPU stage, not only training.
        assert "during training" not in cause
        assert len(cause) <= container_main.FAILURE_CAUSE_MAX_LENGTH

    def test_any_other_failure_keeps_the_exit_status_cause(self, container_main):
        error = subprocess.CalledProcessError(2, "main.py")

        assert container_main.failure_cause(error) == "Pipeline execution failed with exit status 2"

    def test_the_launcher_runs_main_py_through_the_streaming_runner(self, container_dir):
        with open(os.path.join(container_dir, "__main__.py")) as f:
            source = f.read()

        assert re.search(r"_run_streaming\(\s*\[sys\.executable, '-c', launcher\]", source)
        assert "failure_cause(e, gpu_out_of_memory, output_tail)" in source
        assert "returncode, output_tail, gpu_out_of_memory = _run_streaming(" in source


class _RanPastTheCapCheck(Exception):
    """Raised by the steps ``main()`` takes after its Gaussian cap check."""


def _splat_definition():
    """A pipeline definition shaped like the one ``constructPipeline`` writes."""
    return {
        "jobName": "splat-job",
        "stages": [{
            "type": "SPLAT",
            "inputFile": {"bucketName": "asset-bucket", "objectKey": "asset-1/capture.zip",
                          "fileExtension": ".zip"},
            "outputFiles": {"bucketName": "asset-bucket", "objectDir": "pipelines/out/files/"},
        }],
        "bucketRegions": {},
        "inputMetadataS3Location": "s3://aux-bucket/run/metadata.json",
        "inputConfigurationS3Location": "s3://aux-bucket/run/configuration.json",
        "externalSfnTaskToken": "task-token-placeholder",
    }


@pytest.mark.unit
class TestABadCapStopsTheRunBeforeTheLaunch:
    @pytest.mark.parametrize("value", ["abc", 0])
    def test_main_reports_the_cause_and_exits_before_the_launcher_runs(
            self, container_main, monkeypatch, tmp_path, value):
        # set_config_parameters writes os.environ directly; delenv records each key so it is restored.
        for key in ("MODEL", "NUM_GAUSSIANS", "VAMS_INPUT_METADATA", "VAMS_INPUT_PARAMETERS"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.json").write_text(json.dumps({"MODEL": "splatfacto", "NUM_GAUSSIANS": "1000000"}))
        monkeypatch.setattr(sys, "argv", ["__main__.py", json.dumps(_splat_definition())])

        manifest_io = mock.MagicMock()
        manifest_io.fetch_metadata.return_value = {}
        manifest_io.fetch_input_configuration.return_value = {"MODEL": "splatfacto-mcmc", "NUM_GAUSSIANS": value}
        monkeypatch.setattr(container_main, "manifest_io", manifest_io)
        aws = mock.MagicMock()
        monkeypatch.setattr(container_main, "boto3", aws)
        vams_s3 = mock.MagicMock()
        vams_s3.register_bucket_regions.side_effect = _RanPastTheCapCheck
        monkeypatch.setattr(container_main, "vams_s3", vams_s3)
        launcher = mock.MagicMock(side_effect=_RanPastTheCapCheck)
        monkeypatch.setattr(container_main, "_run_streaming", launcher)

        with pytest.raises(SystemExit) as exit_info:
            container_main.main()

        assert exit_info.value.code == 1
        assert aws.client.call_args.args == ("stepfunctions",)
        aws.client.return_value.send_task_failure.assert_called_once_with(
            taskToken="task-token-placeholder", error="Pipeline Failure",
            cause=f"NUM_GAUSSIANS must be a positive whole number of Gaussians, not {str(value)!r}")
        vams_s3.register_bucket_regions.assert_not_called()
        launcher.assert_not_called()


# The end of the container log of a run whose training diverged (#3255): the toolbox's numbered error,
# then the traceback of the nested command that stopped.
_DIVERGED_TAIL = """[step 14999] loss=nan
Error 766: Gaussian splat training diverged: all Gaussians are NaN/Inf after export of /opt/ml/code/outputs/run/splat.ply
Traceback (most recent call last):
  File "/opt/ml/code/pipeline.py", line 88, in run
    subprocess.run(cmd, check=True)
subprocess.CalledProcessError: Command '['ns-export']' returned non-zero exit status 254."""


class TestAFailedRunNamesItsReason:
    """A failure other than GPU memory names the reason the pipeline printed after the exit status
    (#3255), within the 256-character cap and without container paths (#1779)."""

    def test_the_toolbox_error_follows_the_exit_status(self, container_main):
        error = subprocess.CalledProcessError(254, "main.py")

        cause = container_main.failure_cause(error, output_tail=_DIVERGED_TAIL)

        assert cause == ("Pipeline execution failed with exit status 254: Error 766: Gaussian splat "
                         "training diverged: all Gaussians are NaN/Inf after export of splat.ply")

    def test_the_toolbox_error_wins_over_a_later_traceback_line(self, container_main):
        assert container_main.last_error_line(_DIVERGED_TAIL).startswith("Error 766:")

    def test_without_a_toolbox_error_the_last_exception_line_is_used(self, container_main):
        tail = ("Traceback (most recent call last):\n"
                "  File \"/opt/ml/code/main.py\", line 3, in <module>\n"
                "ValueError: no images found in /tmp/work/input/images")
        error = subprocess.CalledProcessError(1, "main.py")

        cause = container_main.failure_cause(error, output_tail=tail)

        assert cause == "Pipeline execution failed with exit status 1: ValueError: no images found in images"

    def test_a_long_reason_is_cut_to_the_cap(self, container_main):
        tail = "Error 801: " + "x" * 2000
        error = subprocess.CalledProcessError(254, "main.py")

        cause = container_main.failure_cause(error, output_tail=tail)

        assert len(cause) == container_main.FAILURE_CAUSE_MAX_LENGTH
        assert cause.startswith("Pipeline execution failed with exit status 254: Error 801: xxx")
        assert cause.endswith("...")

    def test_output_without_a_failure_line_keeps_the_exit_status_cause(self, container_main):
        error = subprocess.CalledProcessError(2, "main.py")

        cause = container_main.failure_cause(error, output_tail="step 10 done\nsaving checkpoint")

        assert cause == "Pipeline execution failed with exit status 2"

    def test_the_gpu_memory_cause_is_unchanged_by_the_output(self, container_main, monkeypatch):
        monkeypatch.setenv("MODEL", "splatfacto-mcmc")
        monkeypatch.setenv("NUM_GAUSSIANS", "3000000")
        error = subprocess.CalledProcessError(27, "main.py")

        with_tail = container_main.failure_cause(error, gpu_out_of_memory=True, output_tail=_DIVERGED_TAIL)

        assert with_tail == container_main.failure_cause(error, gpu_out_of_memory=True)
        assert with_tail.startswith("The GPU ran out of memory (exit status 27,")
