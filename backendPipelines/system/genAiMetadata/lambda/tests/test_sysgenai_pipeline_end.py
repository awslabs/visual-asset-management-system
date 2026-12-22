#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""pipelineEnd is the only state inside the machine that touches the parent workflow's task token:
success when no ``$.error`` is present, failure otherwise. A caught Bedrock failure is NOT ``$.error`` —
it is recorded through execution.status.json — so an execution whose analysisStatus is FAILED still
reports task success and lets the workflow proceed to process-output."""

from unittest.mock import MagicMock

import pytest

import sysgenai_harness as h


def _run(event):
    mod = h.load_handler("pipelineEnd")
    sfn = MagicMock()
    mod.sfn = sfn
    result = mod.lambda_handler(event, MagicMock())
    return result, sfn


@pytest.mark.unit
class TestTokenRoutes:
    def test_no_error_sends_success(self):
        event = {"externalSfnTaskToken": h.TASK_TOKEN, "analysisStatus": "SUCCEEDED"}
        result, sfn = _run(event)
        sfn.send_task_success.assert_called_once_with(
            taskToken=h.TASK_TOKEN, output='{"status": "Pipeline Success"}')
        sfn.send_task_failure.assert_not_called()
        assert result is event

    def test_error_sends_failure_naming_the_error(self):
        event = {"externalSfnTaskToken": h.TASK_TOKEN,
                 "error": {"Error": "Lambda.Unknown", "Cause": "task timed out"}}
        _result, sfn = _run(event)
        sfn.send_task_failure.assert_called_once_with(
            taskToken=h.TASK_TOKEN, error="Pipeline Failure: Lambda.Unknown",
            cause="See AWS cloudwatch logs for error cause.")
        sfn.send_task_success.assert_not_called()

    def test_a_caught_bedrock_failure_still_reports_success(self):
        """analysisStatus FAILED travels through execution.status.json, not the token; sending a task
        failure here would skip process-output and lose the attributes already written."""
        event = {"externalSfnTaskToken": h.TASK_TOKEN, "analysisStatus": "FAILED",
                 "embeddingStatus": "SKIPPED"}
        _result, sfn = _run(event)
        sfn.send_task_success.assert_called_once()
        sfn.send_task_failure.assert_not_called()

    def test_no_token_makes_no_call(self):
        for event in ({"error": {"Error": "x", "Cause": "y"}}, {"externalSfnTaskToken": ""}, {}):
            _result, sfn = _run(event)
            sfn.send_task_success.assert_not_called()
            sfn.send_task_failure.assert_not_called()


JOB_NAME = "PipelineJob_20261221_000000_000_abcdef12"
RENDER_JOB_NAME = "SystemGenAiMetadata-" + JOB_NAME


def _end_render(event, jobs, lookup_error=None):
    """Run the handler with the render queues queue-a and queue-b; ``jobs`` are listed on queue-a."""
    mod = h.load_handler("pipelineEnd", env={"BATCH_JOB_QUEUES": "queue-a,queue-b"})
    sfn, batch = MagicMock(), MagicMock()
    mod.sfn, mod.batch = sfn, batch
    if lookup_error is not None:
        batch.list_jobs.side_effect = lookup_error
    else:
        batch.list_jobs.side_effect = lambda jobQueue, filters: {
            "jobSummaryList": jobs if jobQueue == "queue-a" else []}
    mod.lambda_handler({"jobName": JOB_NAME, "externalSfnTaskToken": h.TASK_TOKEN, **event}, MagicMock())
    return batch, sfn


@pytest.mark.unit
class TestEndsTheRenderJobAfterItsStateTimeout:
    """FargateRenderJob carries its own Step Functions bound; its States.Timeout is caught into
    ``$.renderError`` and the run continues without views. Step Functions ends the .sync job at the bound;
    pipelineEnd ends the run's still-unfinished render job as well, as a backup, so it cannot start or go
    on after the run has moved on (#1715)."""

    def test_a_render_state_timeout_ends_the_unfinished_job_on_every_render_queue(self):
        batch, sfn = _end_render({"renderError": {"Error": "States.Timeout", "Cause": "x"},
                                  "analysisStatus": "SUCCEEDED"},
                                 [{"jobId": "j-queued", "status": "RUNNABLE"},
                                  {"jobId": "j-done", "status": "SUCCEEDED"}])
        assert [c.kwargs["jobQueue"] for c in batch.list_jobs.call_args_list] == ["queue-a", "queue-b"]
        assert all(c.kwargs["filters"] == [{"name": "JOB_NAME", "values": [RENDER_JOB_NAME]}]
                   for c in batch.list_jobs.call_args_list)
        assert [c.kwargs["jobId"] for c in batch.terminate_job.call_args_list] == ["j-queued"]
        # The run degraded and went on to the analysis: the workflow is told it succeeded.
        sfn.send_task_success.assert_called_once()
        sfn.send_task_failure.assert_not_called()

    def test_a_running_render_job_is_ended_too(self):
        batch, _sfn = _end_render({"renderError": {"Error": "States.Timeout"}},
                                  [{"jobId": "j-running", "status": "RUNNING"}])
        assert [c.kwargs["jobId"] for c in batch.terminate_job.call_args_list] == ["j-running"]

    def test_a_later_failure_after_the_timeout_still_ends_the_job_and_reports_the_failure(self):
        batch, sfn = _end_render({"renderError": {"Error": "States.Timeout"},
                                  "error": {"Error": "Lambda.Unknown", "Cause": "analysis timed out"}},
                                 [{"jobId": "j-queued", "status": "SUBMITTED"}])
        assert [c.kwargs["jobId"] for c in batch.terminate_job.call_args_list] == ["j-queued"]
        sfn.send_task_failure.assert_called_once()

    def test_another_render_fault_ends_no_job(self):
        for render_error in ({"Error": "States.TaskFailed", "Cause": "exit 1"},
                             {"Error": "Lambda.Unknown"}, "States.Timeout", None):
            event = {} if render_error is None else {"renderError": render_error}
            batch, sfn = _end_render(event, [{"jobId": "j", "status": "RUNNING"}])
            batch.list_jobs.assert_not_called()
            batch.terminate_job.assert_not_called()
            sfn.send_task_success.assert_called_once()

    def test_a_pipeline_error_alone_ends_no_job(self):
        """A failure with no render timeout (for example constructPipeline) submitted no render job."""
        batch, sfn = _end_render({"error": {"Error": "States.Timeout"}},
                                 [{"jobId": "j", "status": "RUNNABLE"}])
        batch.list_jobs.assert_not_called()
        sfn.send_task_failure.assert_called_once()

    def test_a_failed_lookup_still_reports_the_outcome(self):
        batch, sfn = _end_render({"renderError": {"Error": "States.Timeout"}}, [],
                                 lookup_error=RuntimeError("throttled"))
        assert batch.list_jobs.call_count == 2
        batch.terminate_job.assert_not_called()
        sfn.send_task_success.assert_called_once()

    def test_without_the_render_queues_nothing_is_looked_up(self):
        """The Lambda-only deployment (no Fargate renderer) sets no BATCH_JOB_QUEUES."""
        mod = h.load_handler("pipelineEnd")
        assert mod.BATCH_JOB_QUEUES == []
        batch = MagicMock()
        mod.sfn, mod.batch = MagicMock(), batch
        mod.lambda_handler({"jobName": JOB_NAME, "renderError": {"Error": "States.Timeout"}}, MagicMock())
        batch.list_jobs.assert_not_called()
