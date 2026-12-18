# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reporting to the workflow: the task token, the results status file and the SIGTERM handler."""

import json
import logging
import os
import signal

import boto3
from botocore.config import Config

from .errors import EXIT_SIGTERM

logger = logging.getLogger("vams_pointcloud_labeling")

ERROR_NAME = "Pipeline Failure"
CAUSE_LIMIT = 1024
STATUS_ERROR_LIMIT = 256
STATUS_FILE_NAME = "execution.status.json"

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})


def scrub(text, secrets=()):
    """The text with each secret replaced, so a token never reaches a log line or a cause."""
    text = str(text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


class Reporter:
    """Sends the run's outcome through the task token, once, and writes the optional status file."""

    def __init__(self, task_token, s3, results_bucket="", results_dir="", region=None, sfn_factory=None):
        self._token = task_token or ""
        self._s3 = s3
        self._results_bucket = results_bucket
        self._results_dir = results_dir
        self._region = region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
        self._sfn_factory = sfn_factory or self._boto_sfn
        self._sfn = None
        self.reported = False

    def _boto_sfn(self):
        return boto3.client("stepfunctions", region_name=self._region, config=retry_config)

    def _client(self):
        if self._sfn is None:
            self._sfn = self._sfn_factory()
        return self._sfn

    def success(self):
        if self.reported:
            return
        self.reported = True
        if not self._token:
            logger.info("No task token; success not reported through a callback.")
            return
        self._client().send_task_success(taskToken=self._token, output=json.dumps({"status": "Pipeline Success"}))
        logger.info("Success callback sent.")

    def failure(self, exit_code, error_name, message):
        """Report a failure once. The cause starts with the exit code and carries the same text the log has."""
        if self.reported:
            return
        self.reported = True
        cause = scrub(f"[exit {exit_code}] {error_name}: {message}", (self._token,))[:CAUSE_LIMIT]
        logger.error("Run failed: %s", cause)
        if not self._token:
            return
        try:
            self._client().send_task_failure(taskToken=self._token, error=ERROR_NAME, cause=cause)
            logger.info("Failure callback sent.")
        except Exception as error:
            logger.error("The failure callback could not be sent (%s).", type(error).__name__)

    def write_status_file(self, error, cause):
        """Write ``execution.status.json`` under the results folder. Returns True when it was written."""
        if not self._results_bucket or not self._results_dir:
            return False
        body = {
            "status": "FAILED",
            "error": scrub(error, (self._token,))[:STATUS_ERROR_LIMIT],
            "cause": scrub(cause, (self._token,))[:CAUSE_LIMIT],
        }
        try:
            self._s3.put_json(self._results_bucket, self._results_dir + STATUS_FILE_NAME,
                              json.dumps(body).encode("utf-8"))
            return True
        except Exception as error_:
            logger.error("The status file could not be written (%s).", type(error_).__name__)
            return False

    def write_note_file(self, file_name, code, message):
        """Write a note document under the results folder. Returns True when it was written.

        A note describes something the run did not do and leaves the run's outcome alone: only
        ``execution.status.json`` is read as a status report.
        """
        if not self._results_bucket or not self._results_dir:
            return False
        if file_name == STATUS_FILE_NAME:
            raise ValueError("A note cannot use the status file name.")
        body = {
            "code": scrub(code, (self._token,))[:STATUS_ERROR_LIMIT],
            "message": scrub(message, (self._token,))[:CAUSE_LIMIT],
        }
        try:
            self._s3.put_json(self._results_bucket, self._results_dir + file_name,
                              json.dumps(body).encode("utf-8"))
            return True
        except Exception as error_:
            logger.error("The note file could not be written (%s).", type(error_).__name__)
            return False

    def install_sigterm_handler(self):
        """On SIGTERM, report a failure and exit 143."""
        def handler(signum, frame):
            self.failure(EXIT_SIGTERM, "Terminated", (
                "The job stopped before it finished. It most likely reached its time limit. A scan that covers "
                "a large area can take longer than the limit: crop or split it into smaller parts, then run "
                "the pipeline again."))
            raise SystemExit(EXIT_SIGTERM)

        signal.signal(signal.SIGTERM, handler)
        return handler
