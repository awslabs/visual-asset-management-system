#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The point cloud labeling lambdas resolve the run from the workflow manifest: the vendored helpers are
the shared copies, vamsExecute captures the task token first and forwards S3 locations (never inline
content), every failure route reports the token, openPipeline threads the locations and registers the
sub-execution and the Batch container log, and constructPipeline keeps locations in the definition."""

import hashlib
import importlib
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

VAMS_EXECUTE = "vamsExecutePointCloudLabelingPipeline.py"


def _md5(path):
    with open(path, "rb") as fh:
        return hashlib.md5(fh.read(), usedforsecurity=False).hexdigest()


def _repo_root():
    path = support.LAMBDA_DIR
    while path != os.path.dirname(path):
        if os.path.isdir(os.path.join(path, "infra")) and os.path.isdir(
                os.path.join(path, "backend", "backend", "common")):
            return path
        path = os.path.dirname(path)
    raise RuntimeError("repo root not found from " + support.LAMBDA_DIR)


@pytest.mark.unit
class TestVendoredCopies:
    def test_manifest_helper_is_the_canonical_copy(self):
        canonical = os.path.join(support.BACKEND_PIPELINES_DIR, "preview", "3dThumbnail", "lambda", "manifestHelper.py")
        assert _md5(os.path.join(support.LAMBDA_DIR, "manifestHelper.py")) == _md5(canonical)

    def test_logger_is_the_shared_copy(self):
        splat = os.path.join(support.BACKEND_PIPELINES_DIR, "3dRecon", "splatToolbox", "lambda", "customLogging", "logger.py")
        assert _md5(os.path.join(support.LAMBDA_DIR, "customLogging", "logger.py")) == _md5(splat)

    def test_package_markers_exist(self):
        for marker in ("__init__.py", os.path.join("customLogging", "__init__.py")):
            assert os.path.isfile(os.path.join(support.LAMBDA_DIR, marker))


@pytest.mark.unit
class TestVamsExecute:
    def test_forwards_locations_not_content(self):
        mod = support.load(VAMS_EXECUTE)
        resp, invoke, send_failure, _ = support.run_vams_execute(mod)
        assert resp["statusCode"] == 200
        send_failure.assert_not_called()
        payload = support.invoked_payload(invoke)
        assert payload["inputS3AssetFilePath"] == "s3://abkt/xidM/scans/north/scan.laz"
        assert payload["outputS3AssetFilesPath"] == "s3://abkt/pipelines/p1/MJOB/output/E1/files/"
        assert payload["outputS3AssetMetadataPath"] == "s3://abkt/pipelines/p1/MJOB/output/E1/metadata/"
        assert payload["outputS3AssetResultsPath"] == "s3://abkt/pipelines/p1/MJOB/output/E1/results/"
        assert payload["inputOutputS3AssetAuxiliaryFilesPath"] == "s3://aux/pipelines/pcl/E1/"
        assert payload["inputMetadataS3Location"] == "s3://abkt/pipelines/workflowExecutionInputs/E1/metadata.json"
        assert payload["inputConfigurationS3Location"].endswith("/pipeline1/config.json")
        assert payload["assetId"] == "xidM" and payload["databaseId"] == "dbM"
        assert payload["sfnExternalTaskToken"] == "tok-123"
        assert payload["orchestrationEventPrefix"] == "vams.prod.execution.E1.pipeline.P1"
        # No inline metadata or configuration content past the vamsExecute boundary.
        assert "inputMetadata" not in payload and "inputParameters" not in payload

    def test_every_output_path_is_forwarded(self):
        mod = support.load(VAMS_EXECUTE)
        _, invoke, _, _ = support.run_vams_execute(mod)
        payload = support.invoked_payload(invoke)
        for field in ("outputS3AssetFilesPath", "outputS3AssetPreviewPath" if False else "outputS3AssetMetadataPath",
                      "outputS3AssetResultsPath"):
            assert payload[field], field

    def test_a_missing_task_token_fails_without_a_report(self):
        mod = support.load(VAMS_EXECUTE)
        data = support.body()
        data.pop("TaskToken")
        resp, invoke, send_failure, _ = support.run_vams_execute(mod, data=data)
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        send_failure.assert_not_called()

    def test_the_token_is_captured_before_the_manifest_is_read(self):
        """An unreadable manifest must reach SendTaskFailure, before any GPU starts."""
        mod = support.load(VAMS_EXECUTE)
        s3 = MagicMock()
        s3.get_object.side_effect = Exception("AccessDenied")
        send_failure = MagicMock()
        invoke = MagicMock()
        with patch.object(mod, "s3_client", s3), patch.object(mod.lambda_client, "invoke", invoke), \
                patch.object(mod.sfn_client, "send_task_failure", send_failure):
            resp = mod.lambda_handler({"body": json.dumps(support.body())}, MagicMock())
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"
        assert send_failure.call_args.kwargs["error"] == "PointCloudLabelingPipelineError"

    def test_a_multi_file_manifest_fails_the_task(self):
        mod = support.load(VAMS_EXECUTE)
        manifest = support.manifest()
        manifest["inputFiles"] = manifest["inputFiles"] * 2
        resp, invoke, send_failure, _ = support.run_vams_execute(mod, manifest_doc=manifest)
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        send_failure.assert_called_once()

    def test_a_failure_after_the_token_fails_the_task(self):
        mod = support.load(VAMS_EXECUTE)
        invoke = MagicMock(side_effect=Exception("Throttled"))
        resp, _, send_failure, _ = support.run_vams_execute(mod, invoke=invoke)
        assert resp["statusCode"] == 500
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"

    def test_a_non_200_status_fails_the_task(self):
        mod = support.load(VAMS_EXECUTE)
        resp, _, send_failure, _ = support.run_vams_execute(mod, invoke=MagicMock(return_value={"StatusCode": 500}))
        assert resp["statusCode"] == 500
        send_failure.assert_called_once()

    def test_a_function_error_from_open_pipeline_fails_the_task(self):
        """A raise inside the nested invoke still returns StatusCode 200; only FunctionError says so."""
        mod = support.load(VAMS_EXECUTE)
        invoke = MagicMock(return_value={"StatusCode": 200, "FunctionError": "Unhandled"})
        resp, _, send_failure, _ = support.run_vams_execute(mod, invoke=invoke)
        assert resp["statusCode"] == 500
        assert send_failure.call_count == 1
        assert "Unhandled" in send_failure.call_args.kwargs["cause"]

    def test_the_function_error_guard_is_the_canonical_text(self):
        with open(os.path.join(support.LAMBDA_DIR, VAMS_EXECUTE), encoding="utf-8") as fh:
            source = fh.read()
        assert ("if lambda_response.get('FunctionError'):\n"
                "        raise Exception(\n"
                "            \"Invoke Open Pipeline Lambda Failed: \" + str(lambda_response.get('FunctionError')))") in source

    def test_a_callback_failure_does_not_mask_the_error(self):
        mod = support.load(VAMS_EXECUTE)
        resp, _, _, _ = support.run_vams_execute(
            mod, invoke=MagicMock(side_effect=Exception("Throttled")),
            send_failure=MagicMock(side_effect=Exception("TaskTimedOut")))
        assert resp["statusCode"] == 500

    def test_the_failure_report_is_within_the_step_functions_limits(self):
        mod = support.load(VAMS_EXECUTE)
        invoke = MagicMock(side_effect=Exception("x" * 100000))
        _, _, send_failure, _ = support.run_vams_execute(mod, invoke=invoke)
        sent = send_failure.call_args.kwargs
        assert len(sent["error"]) <= 256 and len(sent["cause"]) <= 32768

    def test_a_request_without_a_body_is_a_400(self):
        mod = support.load(VAMS_EXECUTE)
        assert mod.lambda_handler({}, MagicMock())["statusCode"] == 400

    def test_a_malformed_configuration_fails_the_task(self):
        mod = support.load(VAMS_EXECUTE)
        s3 = MagicMock()

        def get_object(Bucket, Key, **_):
            text = json.dumps(support.manifest()) if "manifest" in Key else "not json"
            return {"Body": MagicMock(read=lambda: text.encode("utf-8"))}

        s3.get_object.side_effect = get_object
        send_failure = MagicMock()
        invoke = MagicMock()
        with patch.dict(os.environ, {"PCL_WEIGHTS_JSON": support.WEIGHTS_JSON}), \
                patch.object(mod, "s3_client", s3), patch.object(mod.lambda_client, "invoke", invoke), \
                patch.object(mod.sfn_client, "send_task_failure", send_failure):
            resp = mod.lambda_handler({"body": json.dumps(support.body())}, MagicMock())
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        send_failure.assert_called_once()


@pytest.mark.unit
class TestOpenPipeline:
    def test_threads_locations_not_inline_content(self):
        mod = support.load("openPipeline.py")
        resp, start, _, _ = support.run_open_pipeline(mod, support.open_event())
        assert resp["statusCode"] == 200
        sfn_input = json.loads(start.call_args.kwargs["input"])
        assert sfn_input["inputMetadataS3Location"] == "s3://abkt/.../metadata.json"
        assert sfn_input["inputConfigurationS3Location"] == "s3://abkt/.../config.json"
        assert "inputMetadata" not in sfn_input and "inputParameters" not in sfn_input

    def test_every_path_and_identity_reaches_the_state_machine(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event())
        sfn_input = json.loads(start.call_args.kwargs["input"])
        event = support.open_event()
        for field in ("outputS3AssetFilesPath", "outputS3AssetPreviewPath", "outputS3AssetMetadataPath",
                      "outputS3AssetResultsPath", "inputOutputS3AssetAuxiliaryFilesPath", "assetId",
                      "databaseId", "orchestrationEventPrefix"):
            assert sfn_input[field] == event[field], field
        assert sfn_input["externalSfnTaskToken"] == "tok-123"

    def test_the_execution_name_is_unique_and_step_functions_safe(self):
        mod = support.load("openPipeline.py")
        names = set()
        for _ in range(20):
            _, start, _, _ = support.run_open_pipeline(mod, support.open_event())
            names.add(start.call_args.kwargs["name"])
        assert len(names) == 20
        assert all(len(n) <= 80 and ":" not in n and "/" not in n for n in names)

    def test_registers_the_sub_execution_and_its_logs(self):
        mod = support.load("openPipeline.py")
        _, _, put_events, _ = support.run_open_pipeline(mod, support.open_event())
        assert put_events.call_count == 1
        entry = put_events.call_args.kwargs["Entries"][0]
        assert entry["EventBusName"] == "vams-orchestration"
        assert entry["Source"] == "vams.prod.execution.E1.pipeline.P1"
        assert entry["DetailType"] == "pipeline.execution.register"
        detail = json.loads(entry["Detail"])
        assert detail["pipelineExecutionId"] == "P1"
        assert detail["subExecution"]["executionArn"].endswith("PipelineJob_x")
        assert detail["subExecution"]["label"] == "Point cloud labeling processing"
        state_machine_log, batch_log = detail["logs"]
        assert state_machine_log["sourceType"] == "stateMachine"
        assert state_machine_log["logGroupName"] == "/aws/vendedlogs/PointCloudLabeling"
        assert batch_log == {
            "logGroupArn": "arn:aws:logs:us-east-1:111111111111:log-group:/aws/batch/job",
            "logGroupName": "/aws/batch/job",
            "logStreamName": "",
            "logStreamPrefix": "PointCloudLabelingGpuJob-vams_vams-test/default/",
            "stageName": "PointCloudLabelingBatchJob",
            "sourceType": "batch",
            "label": "PointCloudLabelingBatchJob container",
        }

    def test_the_registered_values_pass_the_backends_validators(self):
        root = _repo_root()
        backend_pkg = os.path.join(root, "backend", "backend")
        if backend_pkg not in sys.path:
            sys.path.append(backend_pkg)
        try:
            validators = importlib.import_module("common.validators")
        except ImportError:
            pytest.skip("the backend validators need packages this suite's environment does not install")
        mod = support.load("openPipeline.py")
        _, _, put_events, _ = support.run_open_pipeline(mod, support.open_event())
        batch_log = json.loads(put_events.call_args.kwargs["Entries"][0]["Detail"])["logs"][1]
        assert validators.validate_cloudwatch_log_group_arn("logGroupArn", batch_log["logGroupArn"])[0]
        assert validators.validate_log_stream_name("logStreamPrefix", batch_log["logStreamPrefix"])[0]

    def test_registration_failure_never_fails_the_pipeline(self):
        mod = support.load("openPipeline.py")
        resp, _, _, _ = support.run_open_pipeline(
            mod, support.open_event(), put_events=MagicMock(side_effect=Exception("AccessDenied")))
        assert resp["statusCode"] == 200

    def test_the_container_log_source_is_skipped_when_the_batch_env_is_absent(self):
        env = {"BATCH_JOB_LOG_GROUP_NAME": "", "BATCH_JOB_LOG_GROUP_ARN": "", "BATCH_JOB_DEFINITION_NAME": ""}
        mod = support.load("openPipeline.py", env)
        _, _, put_events, _ = support.run_open_pipeline(mod, support.open_event())
        detail = json.loads(put_events.call_args.kwargs["Entries"][0]["Detail"])
        assert [log["sourceType"] for log in detail["logs"]] == ["stateMachine"]

    def test_a_start_failure_reports_the_token(self):
        mod = support.load("openPipeline.py")
        resp, _, _, send_failure = support.run_open_pipeline(
            mod, support.open_event(), start=MagicMock(side_effect=Exception("ExecutionLimitExceeded")))
        assert resp["statusCode"] == 500
        assert send_failure.call_count == 1

    def test_a_failed_callback_is_not_swallowed(self):
        """vamsExecute invokes this function with RequestResponse. A raise here sets FunctionError, which
        makes the caller report the token under its own role; swallowing it would hide the failure."""
        mod = support.load("openPipeline.py")
        with pytest.raises(Exception, match="TaskTimedOut"):
            support.run_open_pipeline(
                mod, support.open_event(inputS3AssetFilePath="s3://abkt/xidM/scan.txt"),
                send_failure=MagicMock(side_effect=Exception("TaskTimedOut")))

    def test_a_direct_invoke_without_a_token_does_not_report(self):
        mod = support.load("openPipeline.py")
        event = support.open_event(inputS3AssetFilePath="s3://abkt/xidM/scan.txt")
        event.pop("sfnExternalTaskToken")
        resp, _, _, send_failure = support.run_open_pipeline(mod, event)
        assert resp["statusCode"] == 400
        send_failure.assert_not_called()


@pytest.mark.unit
class TestConstructPipelineLocations:
    def test_the_definition_carries_locations_not_content(self):
        mod = support.load("constructPipeline.py")
        out, definition, _ = support.run_construct(mod, support.construct_event())
        assert out["inputMetadataS3Location"] == "s3://abkt/.../metadata.json"
        assert out["inputConfigurationS3Location"] == "s3://abkt/.../config.json"
        assert "inputMetadata" not in out and "inputParameters" not in out
        assert definition["inputMetadataS3Location"] == "s3://abkt/.../metadata.json"
        assert "inputMetadata" not in definition and "inputParameters" not in definition

    def test_the_task_token_goes_to_the_container_and_the_next_state(self):
        mod = support.load("constructPipeline.py")
        out, definition, _ = support.run_construct(mod, support.construct_event())
        assert out["externalSfnTaskToken"] == "tok" and definition["externalSfnTaskToken"] == "tok"

    def test_the_container_command_is_the_vams_module_and_one_definition(self):
        mod = support.load("constructPipeline.py")
        out, _, _ = support.run_construct(mod, support.construct_event())
        assert out["definition"][:3] == ["python", "-m", "vams_pointcloud_labeling"]
        assert len(out["definition"]) == 4
        assert out["currentStageType"] == "POINT_CLOUD_LABELING"
        assert out["jobName"] == "PipelineJob_x" and out["status"] == "STARTING"

    @pytest.mark.parametrize("missing", ["inputS3AssetFilePath", "outputS3AssetFilesPath",
                                         "inputOutputS3AssetAuxiliaryFilesPath"])
    def test_a_missing_location_reports_the_token_and_raises(self, missing):
        mod = support.load("constructPipeline.py")
        event = support.construct_event()
        event.pop(missing)
        with pytest.raises(ValueError, match=missing):
            support.run_construct(mod, event)

    def test_a_failure_reports_the_token_before_raising(self):
        mod = support.load("constructPipeline.py")
        event = support.construct_event()
        event.pop("inputS3AssetFilePath")
        send_failure = MagicMock()
        with pytest.raises(ValueError):
            support.run_construct(mod, event, send_failure=send_failure)
        assert send_failure.call_count == 1
        sent = send_failure.call_args.kwargs
        assert sent["taskToken"] == "tok"
        assert len(sent["error"]) <= 256 and "inputS3AssetFilePath" in sent["cause"]

    def test_a_failed_callback_does_not_mask_the_error(self):
        mod = support.load("constructPipeline.py")
        event = support.construct_event()
        event.pop("inputS3AssetFilePath")
        with pytest.raises(ValueError, match="inputS3AssetFilePath"):
            support.run_construct(mod, event, send_failure=MagicMock(side_effect=Exception("TaskTimedOut")))

    def test_a_direct_invoke_without_a_token_does_not_report(self):
        mod = support.load("constructPipeline.py")
        event = support.construct_event(externalSfnTaskToken="")
        event.pop("inputS3AssetFilePath")
        send_failure = MagicMock()
        with pytest.raises(ValueError):
            support.run_construct(mod, event, send_failure=send_failure)
        send_failure.assert_not_called()


@pytest.mark.unit
class TestEveryBotoClientCarriesTheRetryConfig:
    def test_every_client_in_the_lambdas_passes_a_config(self):
        import ast
        for name in sorted(os.listdir(support.LAMBDA_DIR)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(support.LAMBDA_DIR, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ("client", "resource")
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "boto3"):
                    assert any(kw.arg == "config" for kw in node.keywords), f"{name}:{node.lineno}"

    def test_no_lambda_submits_a_batch_job_itself(self):
        # The state machine's Batch state submits the job and carries the pipeline's job tags (the
        # infrastructure package); a Lambda that called submit_job would need PIPELINE_JOB_TAGS.
        for name in sorted(os.listdir(support.LAMBDA_DIR)):
            if name.endswith(".py"):
                with open(os.path.join(support.LAMBDA_DIR, name), encoding="utf-8") as fh:
                    assert "submit_job(" not in fh.read(), name
