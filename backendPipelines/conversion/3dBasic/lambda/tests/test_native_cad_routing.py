#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Routing of a native CAD input by the 3D Basic launcher lambdas: openPipeline sends a CAD file straight
to the native CAD job definition with the job size its input needs (no Lambda attempt), refuses a CAD file
the deployment does not accept naming the configuration key, and refuses an input no job size admits;
constructPipeline registers the CAD container's log source; the extension sets and the size check of
``cadFormats`` and ``computeTier`` are the container's (``lambdaContainer/tests/test_3dbasic_cad_drift.py``)."""

import importlib
import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

if "customLogging" not in sys.modules:
    _pkg = types.ModuleType("customLogging")
    _logger = types.ModuleType("customLogging.logger")
    _logger.safeLogger = lambda **kw: MagicMock()
    _pkg.logger = _logger
    sys.modules["customLogging"] = _pkg
    sys.modules["customLogging.logger"] = _logger

os.environ.setdefault("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:111111111111:stateMachine:test")
os.environ.setdefault("ALLOWED_INPUT_FILEEXTENSIONS", ".stl,.step,.glb,.usdc")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import cadFormats  # noqa: E402
import computeTier  # noqa: E402

MB = 1024 ** 2
GIB = 1024 ** 3
NATIVE = ".prt,.asm,.jt,.catpart,.catproduct,.cgr,.sldprt,.sldasm,.ipt,.iam,.par,.psm,.x_t,.x_b,.xmt_txt,.xmt_bin,.sat,.sab,.dgn,.ifc,.igs,.iges"
BASE = ".stl,.obj,.ply,.gltf,.glb,.xyz,.usd,.usda,.usdc,.usdz,.dae,.3mf,.off,.fbx,.step,.stp"


def _open(native, autocad, size_bytes=5 * MB, allowed=None, token="TOKEN-123"):
    """openPipeline loaded with the deployment's switches, and the fakes it calls."""
    env = {"ENABLE_NATIVE_CAD_INPUT": native, "ENABLE_AUTOCAD_REVIT_INPUT": autocad,
           "ALLOWED_INPUT_FILEEXTENSIONS": allowed or (BASE + ("," + NATIVE if native == "true" else "")
                                                       + (",.dwg,.dxf,.rvt,.rfa" if native == "true" and autocad == "true" else "")),
           "MAX_MEMORY_GIB": "120"}
    with patch.dict(os.environ, env), patch("boto3.client", MagicMock()):
        sys.modules.pop("openPipeline", None)
        module = importlib.import_module("openPipeline")
    module.sfn = MagicMock()
    module.sfn.start_execution.return_value = {"executionArn": "arn", "startDate": __import__("datetime").datetime(2026, 1, 1)}
    module.s3_client = MagicMock()
    module.s3_client.head_object.return_value = {"ContentLength": size_bytes}
    module.events_client = MagicMock()
    module.forced_tier = lambda event: (computeTier.TIER_AUTO, None)
    module.real_native_cad_configuration = module.native_cad_configuration
    # The run's configuration comes from the template written for the file's format, unless a test says otherwise.
    module.native_cad_configuration = lambda event: {
        "cadTemplate": cadFormats.required_template(cadFormats.cad_extension(event["inputS3AssetFilePath"]))}
    return module


def _event(name, token="TOKEN-123"):
    return {"inputS3AssetFilePath": f"s3://bucket/assets/a1/{name}", "sfnExternalTaskToken": token,
            "inputManifestS3Location": "s3://aux/m.json", "orchestrationEventPrefix": "",
            "inputBucketRegion": "", "inputVersionId": "v1"}


def _started(module):
    return json.loads(module.sfn.start_execution.call_args.kwargs["input"])


@pytest.mark.unit
class TestOpenPipelineRoutesNativeCad:
    @pytest.mark.parametrize("name", ["a.sldprt", "A.CATPart", "x.prt.16", "y.ifc", "z.jt", "a.x_t"])
    def test_a_native_cad_file_goes_straight_to_the_cad_job_definition(self, name):
        module = _open("true", "false")
        response = module.lambda_handler(_event(name), MagicMock())
        assert response["statusCode"] == 200
        started = _started(module)
        assert started["nativeCad"] is True and started["computeTier"] == "batch"
        assert started["forcedJobSize"] == {"vcpu": 4, "memoryMiB": 30 * 1024, "key": "30"}
        # No Lambda attempt reads this run, so the task token never reaches the request.
        assert "TOKEN-123" not in json.dumps(started["conversionRequest"])

    def test_the_job_size_follows_the_input_size(self):
        limit_30 = cadFormats.memory_limit_bytes(".sldprt", 30 * 1024 * MB)
        limit_60 = cadFormats.memory_limit_bytes(".sldprt", 60 * 1024 * MB)
        for size, memory in ((limit_30, 30 * 1024), (limit_30 + 1, 60 * 1024), (limit_60, 60 * 1024),
                             (limit_60 + 1, 120 * 1024)):
            module = _open("true", "false", size_bytes=size)
            module.lambda_handler(_event("a.sldprt"), MagicMock())
            assert _started(module)["forcedJobSize"]["memoryMiB"] == memory

    def test_the_input_is_measured_at_its_launch_version(self):
        module = _open("true", "false")
        module.lambda_handler(_event("a.sldprt"), MagicMock())
        module.s3_client.head_object.assert_called_once_with(Bucket="bucket", Key="assets/a1/a.sldprt",
                                                             VersionId="v1")

    def test_an_input_over_the_largest_job_is_refused_with_the_standard_message(self):
        limit = cadFormats.memory_limit_bytes(".sldprt", 120 * 1024 * MB)
        module = _open("true", "false", size_bytes=limit + 5 * MB)
        response = module.lambda_handler(_event("big.sldprt"), MagicMock())
        assert response["statusCode"] == 400
        message = response["body"]["message"]
        for part in ("big.sldprt", "over the", "native CAD (.sldprt)", "16 vCPU and 120 GiB", "Reduce the model"):
            assert part in message
        module.sfn.start_execution.assert_not_called()
        failure = module.sfn.send_task_failure.call_args.kwargs
        # D4: the full text is the cause only; the error is a short label, so the run does not show the
        # sentence twice (and does not cut the first copy at 256 characters).
        assert failure["cause"] == message and len(failure["error"]) <= 256
        assert message not in failure["error"] and failure["error"].count(".") == 1

    def test_a_dxf_over_the_time_cap_is_refused_before_any_job_on_every_size(self):
        # D6: 300 MiB is inside the memory limit of the 30 GiB size (522 MiB) but not converted in time.
        module = _open("true", "true", size_bytes=300 * MB)
        response = module.lambda_handler(_event("dense.dxf"), MagicMock())
        assert response["statusCode"] == 400
        message = response["body"]["message"]
        for part in ("dense.dxf", "250.0 MB", "whatever the job size", "15,300 second"):
            assert part in message
        module.sfn.start_execution.assert_not_called()

    def test_a_dxf_at_the_time_cap_runs_on_the_smallest_size(self):
        module = _open("true", "true", size_bytes=cadFormats.AUTOCAD_MAX_BYTES)
        assert module.lambda_handler(_event("dense.dxf"), MagicMock())["statusCode"] == 200

    def test_a_revit_file_of_2_gib_is_refused_on_every_size(self):
        module = _open("true", "true", size_bytes=2 * GIB)
        response = module.lambda_handler(_event("p.rvt"), MagicMock())
        assert response["statusCode"] == 400 and "2 GiB or more cannot be converted" in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()

    def test_a_deployment_that_caps_the_job_size_says_so(self):
        limit_30 = cadFormats.memory_limit_bytes(".sldprt", 30 * 1024 * MB)
        module = _open("true", "false", size_bytes=limit_30 + 1)
        module.MAX_MEMORY_GIB = 30
        response = module.lambda_handler(_event("a.sldprt"), MagicMock())
        assert response["statusCode"] == 400
        assert "app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB" in response["body"]["message"]

    def test_an_unreadable_size_fails_the_run_without_starting_it(self):
        module = _open("true", "false")
        module.s3_client.head_object.side_effect = RuntimeError("denied")
        response = module.lambda_handler(_event("a.sldprt"), MagicMock())
        assert response["statusCode"] == 500 and "size could not be read" in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()
        module.sfn.send_task_failure.assert_called_once()

    def test_an_input_in_another_region_is_measured_with_that_regions_client(self):
        module = _open("true", "false")
        event = _event("a.sldprt")
        event["inputBucketRegion"] = "eu-west-1"
        regional = MagicMock()
        regional.head_object.return_value = {"ContentLength": 1000}
        with patch("boto3.client", MagicMock(return_value=regional)) as client:
            module.lambda_handler(event, MagicMock())
        assert client.call_args.kwargs["region_name"] == "eu-west-1"
        module.s3_client.head_object.assert_not_called()


@pytest.mark.unit
class TestOpenPipelineRefusesWhatTheDeploymentDoesNotAccept:
    @pytest.mark.parametrize("name", ["a.sldprt", "a.catpart", "u.prt.16", "a.ifc", "a.step"])
    def test_with_native_cad_off_a_cad_file_is_refused_naming_the_key(self, name):
        module = _open("false", "false")
        response = module.lambda_handler(_event(name), MagicMock())
        if name == "a.step":
            # STEP stays on the existing path: the Lambda attempt, not a refusal.
            assert response["statusCode"] == 200 and _started(module)["nativeCad"] is False
            return
        assert response["statusCode"] == 400
        assert "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled" in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()
        module.sfn.send_task_failure.assert_called_once()

    @pytest.mark.parametrize("name", ["a.dwg", "a.dxf", "a.rvt", "a.rfa", "A.DWG"])
    def test_with_autocad_and_revit_off_they_are_refused_naming_the_key(self, name):
        module = _open("true", "false")
        response = module.lambda_handler(_event(name), MagicMock())
        assert response["statusCode"] == 400
        assert "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput" in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()

    @pytest.mark.parametrize("name", ["a.dwg", "a.dxf", "a.rvt", "a.rfa"])
    def test_with_both_on_autocad_and_revit_go_to_the_cad_job_definition(self, name):
        module = _open("true", "true")
        assert module.lambda_handler(_event(name), MagicMock())["statusCode"] == 200
        assert _started(module)["nativeCad"] is True

    def test_the_refusal_comes_before_the_extension_list_so_the_message_names_the_key(self):
        # The list of a deployment with native CAD off holds no CAD extension; the answer is still the
        # named refusal and not "cannot process file type".
        module = _open("false", "false", allowed=BASE)
        response = module.lambda_handler(_event("a.sldprt"), MagicMock())
        assert "cannot process file type" not in response["body"]["message"]

    @pytest.mark.parametrize("native,autocad", [("true", "true"), ("true", "false"), ("false", "false"),
                                                ("false", "true")])
    def test_a_mesh_input_never_takes_the_cad_path(self, native, autocad):
        module = _open(native, autocad)
        module.lambda_handler(_event("m.stl"), MagicMock())
        started = _started(module)
        assert started["nativeCad"] is False and started["computeTier"] == "auto"
        module.s3_client.head_object.assert_not_called()

    def test_a_missing_switch_is_off(self):
        with patch.dict(os.environ, {}, clear=False), patch("boto3.client", MagicMock()):
            os.environ.pop("ENABLE_NATIVE_CAD_INPUT", None)
            os.environ.pop("ENABLE_AUTOCAD_REVIT_INPUT", None)
            sys.modules.pop("openPipeline", None)
            module = importlib.import_module("openPipeline")
        assert module.NATIVE_CAD_ENABLED == "false" and module.AUTOCAD_REVIT_ENABLED == "false"


@pytest.mark.unit
class TestTheRouteDecision:
    @pytest.mark.parametrize("native,autocad,name,routed", [
        ("true", "true", "a.sldprt", True), ("true", "true", "a.dwg", True), ("true", "false", "a.sldprt", True),
        ("false", "false", "a.stl", False), ("true", "true", "a.stl", False), ("true", "true", "a.step", False)])
    def test_the_switch_combinations(self, native, autocad, name, routed):
        assert cadFormats.route(name, native, autocad) is routed

    @pytest.mark.parametrize("native,autocad,name,key", [
        ("false", "true", "a.sldprt", "nvidiaCadConverter.enabled"), ("false", "false", "a.dwg", "nvidiaCadConverter.enabled"),
        ("true", "false", "a.rvt", "nvidiaCadConverter.enableAutoCadRevitInput")])
    def test_each_refusal_names_the_key(self, native, autocad, name, key):
        with pytest.raises(cadFormats.CadRefused, match=key):
            cadFormats.route(name, native, autocad)

    def test_the_job_size_chooser_rejects_over_the_cap(self):
        limit_60 = cadFormats.memory_limit_bytes(".iam", 60 * 1024 * MB)
        assert computeTier.choose_cad_job_size("a.iam", limit_60, 60)["memoryMiB"] == 60 * 1024
        with pytest.raises(computeTier.JobSizeRefused, match="caps jobs at 60 GiB"):
            computeTier.choose_cad_job_size("a.iam", limit_60 + 1, 60)

    def test_the_launcher_ladder_is_unchanged(self):
        assert computeTier.JOB_SIZES == ((4, 30 * 1024), (8, 60 * 1024), (16, 120 * 1024))


@pytest.mark.unit
class TestConstructPipelineRegistersTheCadContainerLog:
    def _construct(self):
        env = {"ORCHESTRATION_BUS_NAME": "bus", "BATCH_JOB_LOG_GROUP_NAME": "/aws/vendedlogs/x",
               "BATCH_JOB_DEFINITION_NAME": "StdJob", "CAD_BATCH_JOB_DEFINITION_NAME": "CadJob",
               "BATCH_STATE_NAMES": json.dumps({"30720": "ConversionBatchJob", "61440": "ConversionBatchJob8Vcpu"}),
               "CAD_BATCH_STATE_NAMES": json.dumps({"30720": "ConversionCadBatchJob",
                                                    "61440": "ConversionCadBatchJob8Vcpu"})}
        with patch.dict(os.environ, env), patch("boto3.client", MagicMock()):
            sys.modules.pop("constructPipeline", None)
            module = importlib.import_module("constructPipeline")
        module.events_client = MagicMock()
        return module

    def _event(self, native, memory=61440):
        return {"conversionRequest": {"inputManifestS3Location": "s3://aux/m.json"},
                "selection": {"jobSize": {"vcpu": 8, "memoryMiB": memory, "key": "60"}},
                "orchestrationEventPrefix": "vams.pipeline.exec123", "jobName": "j", "nativeCad": native}

    def test_a_cad_run_registers_the_cad_job_definitions_streams_under_the_cad_state(self):
        module = self._construct()
        with patch.object(module.manifestHelper, "pipeline_execution_id_from_event_prefix", return_value="pe1"):
            module.lambda_handler(self._event(True), MagicMock())
        detail = json.loads(module.events_client.put_events.call_args.kwargs["Entries"][0]["Detail"])
        entry = detail["logs"][0]
        assert entry["logStreamPrefix"] == "CadJob/default/" and entry["stageName"] == "ConversionCadBatchJob8Vcpu"

    def test_a_standard_run_keeps_its_own_log_source(self):
        module = self._construct()
        with patch.object(module.manifestHelper, "pipeline_execution_id_from_event_prefix", return_value="pe1"):
            module.lambda_handler(self._event(False), MagicMock())
        entry = json.loads(module.events_client.put_events.call_args.kwargs["Entries"][0]["Detail"])["logs"][0]
        assert entry["logStreamPrefix"] == "StdJob/default/" and entry["stageName"] == "ConversionBatchJob8Vcpu"

    def test_a_deployment_without_the_cad_definition_registers_nothing_for_a_cad_run(self):
        module = self._construct()
        module.CAD_BATCH_JOB_DEFINITION_NAME = ""
        with patch.object(module.manifestHelper, "pipeline_execution_id_from_event_prefix", return_value="pe1"):
            module.lambda_handler(self._event(True), MagicMock())
        module.events_client.put_events.assert_not_called()

    def test_the_request_never_carries_the_task_token(self):
        module = self._construct()
        event = self._event(True)
        event["conversionRequest"]["TaskToken"] = "secret"
        event["externalSfnTaskToken"] = "secret"
        result = module.lambda_handler(event, MagicMock())
        assert "secret" not in result["conversionEvent"]


@pytest.mark.unit
class TestOpenPipelineRefusesACadFileUnderAnotherTemplate:
    """The core's execute check refuses a CAD file under a mesh template before a run exists (the bundle's
    pipeline filter holds no CAD extension). A run can still reach the launcher by another route, for example a
    custom template body or a direct invocation, and the launcher names the template that converts the format."""

    @pytest.mark.parametrize("configuration", [None, {}, {"outputType": ".stl"}, {"cadTemplate": "autocad-revit"},
                                               {"cadTemplate": ""}, {"cadTemplate": "NATIVE"}, ["native"]])
    def test_a_native_cad_file_without_the_native_template_marker_is_refused_naming_the_template(self, configuration):
        module = _open("true", "false")
        module.native_cad_configuration = lambda event: configuration
        response = module.lambda_handler(_event("a.sldprt"), MagicMock())
        assert response["statusCode"] == 400
        message = response["body"]["message"]
        assert "'Native CAD to USD' template" in message and ".sldprt" in message and "a.sldprt" in message
        module.sfn.start_execution.assert_not_called()
        assert module.sfn.send_task_failure.call_args.kwargs["cause"] == message

    def test_a_native_cad_file_with_the_marker_starts(self):
        module = _open("true", "false")
        module.native_cad_configuration = lambda event: {"cadTemplate": "native"}
        assert module.lambda_handler(_event("a.sldprt"), MagicMock())["statusCode"] == 200

    @pytest.mark.parametrize("name", ["a.dwg", "a.rvt"])
    def test_an_autocad_or_revit_file_needs_its_own_template(self, name):
        module = _open("true", "true")
        module.native_cad_configuration = lambda event: {"cadTemplate": "native"}
        response = module.lambda_handler(_event(name), MagicMock())
        assert response["statusCode"] == 400 and "'AutoCAD and Revit to USD' template" in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()

    def test_the_refusal_of_a_disabled_switch_comes_first(self):
        module = _open("false", "false")
        module.native_cad_configuration = lambda event: None
        message = module.lambda_handler(_event("a.sldprt"), MagicMock())["body"]["message"]
        assert "nvidiaCadConverter.enabled" in message

    def test_a_mesh_or_step_input_is_not_checked(self):
        for name in ("m.stl", "p.step"):
            module = _open("true", "false")
            module.native_cad_configuration = lambda event: pytest.fail("a mesh input reads no configuration")
            assert module.lambda_handler(_event(name), MagicMock())["statusCode"] == 200

    def test_the_configuration_is_read_from_the_location_the_run_names(self):
        module = _open("true", "false")
        module.native_cad_configuration = module.real_native_cad_configuration
        event = _event("a.sldprt")
        event["inputConfigurationS3Location"] = "s3://aux/config.json"
        with patch.object(module.manifestHelper, "fetch_input_configuration",
                          return_value={"cadTemplate": "native"}) as fetch:
            assert module.lambda_handler(event, MagicMock())["statusCode"] == 200
        fetch.assert_called_once_with(module.s3_client, "s3://aux/config.json")

    def test_an_unreadable_configuration_is_reported_as_unreadable_not_as_a_wrong_template(self):
        module = _open("true", "false")
        module.native_cad_configuration = module.real_native_cad_configuration
        event = _event("a.sldprt")
        event["inputConfigurationS3Location"] = "s3://aux/config.json"
        with patch.object(module.manifestHelper, "fetch_input_configuration", side_effect=RuntimeError("denied")):
            response = module.lambda_handler(event, MagicMock())
        assert response["statusCode"] == 500
        assert "could not be read" in response["body"]["message"]
        assert "template" not in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()
        module.sfn.send_task_failure.assert_called_once()


@pytest.mark.unit
class TestWithBothSwitchesOnEachFormatNeedsItsOwnTemplate:
    """The AutoCAD and Revit template (``cadTemplate: autocad-revit``) converts .dwg, .dxf, .rvt and .rfa; the native
    template converts the rest. A run with the other template's marker is refused naming the right one."""

    @pytest.mark.parametrize("name", ["a.dwg", "a.dxf", "a.rvt", "a.rfa", "A.RVT"])
    def test_an_autocad_or_revit_file_with_its_marker_starts(self, name):
        module = _open("true", "true")
        module.native_cad_configuration = lambda event: {"cadTemplate": "autocad-revit"}
        assert module.lambda_handler(_event(name), MagicMock())["statusCode"] == 200
        assert _started(module)["nativeCad"] is True

    @pytest.mark.parametrize("name", ["a.sldprt", "a.jt", "u.prt.16"])
    def test_a_native_file_under_the_autocad_revit_marker_is_refused_naming_the_native_template(self, name):
        module = _open("true", "true")
        module.native_cad_configuration = lambda event: {"cadTemplate": "autocad-revit"}
        response = module.lambda_handler(_event(name), MagicMock())
        assert response["statusCode"] == 400 and "'Native CAD to USD' template" in response["body"]["message"]
        module.sfn.start_execution.assert_not_called()

    def test_the_two_names_the_launcher_gives_are_the_templates_names(self):
        assert cadFormats.TEMPLATE_NAMES == {"native": "Native CAD to USD", "autocad-revit": "AutoCAD and Revit to USD"}

    @pytest.mark.parametrize("name", ["a.rvt", "a.rfa"])
    def test_a_revit_file_of_2_gib_is_refused_with_the_limit_in_the_runs_error(self, name):
        module = _open("true", "true", size_bytes=2 * GIB)
        module.native_cad_configuration = lambda event: {"cadTemplate": "autocad-revit"}
        response = module.lambda_handler(_event(name), MagicMock())
        message = response["body"]["message"]
        assert response["statusCode"] == 400 and "2 GiB or more cannot be converted" in message
        assert module.sfn.send_task_failure.call_args.kwargs["cause"] == message
        module.sfn.start_execution.assert_not_called()

    def test_a_drawing_of_2_gib_is_not_subject_to_the_revit_limit(self):
        module = _open("true", "true", size_bytes=2 * GIB)
        module.native_cad_configuration = lambda event: {"cadTemplate": "autocad-revit"}
        response = module.lambda_handler(_event("a.dwg"), MagicMock())
        assert "2 GiB or more" not in str(response["body"])
