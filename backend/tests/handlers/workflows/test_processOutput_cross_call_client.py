# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The output step's synchronous cross-calls are sent once (#1205).

The file completion and the metadata service were invoked with botocore's default 60 s read timeout
and retries, so a completion that ran 82 s was sent a second and a third time while the first still
ran, and the run was recorded FAILED although its files landed. The synchronous client now has a
read timeout above the invoked functions' 900 s timeout and no automatic retry; only a throttle,
which Lambda refuses before the function runs, and a failed connection (#2949) are sent again, with a
jittered backoff inside the invocation's time.

TestNoSecondInvokeOnTimeout drives the real botocore client against a local endpoint that accepts
the request and never answers: with the step's synchronous retry setting the request is sent once,
where the asynchronous client's setting (the one the cross-calls used) sends it again.
"""

import json
import socket
import threading

import pytest
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from unittest.mock import MagicMock, patch

import os

import boto3

for _k, _v in {
    "WORKFLOW_STORAGE_TABLE_V2_NAME": "t-wf-v2",
    "WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME": "t-inputs",
    "WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME": "t-locks",
    "WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME": "t-config",
    "LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE_NAME": "t-copy-jobs",
}.items():
    os.environ.setdefault(_k, _v)

from backend.tests.handlers.workflows import test_processOutput_ingestion_outcome as base  # noqa: E402

po = base.po


class _SilentEndpoint:
    """A local HTTP endpoint that accepts every request and never answers; counts the requests."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.requests = 0
        self.connections = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.sock.getsockname()[1]}"

    def _serve(self):
        self.sock.settimeout(0.1)
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            self.connections.append(conn)
            conn.settimeout(2)
            try:
                if conn.recv(65536):
                    self.requests += 1
            except socket.timeout:
                pass

    def close(self):
        self.stop.set()
        self.thread.join(2)
        for conn in self.connections:
            conn.close()
        self.sock.close()


def _client(config, endpoint):
    # The step's own retry setting, with a short read timeout so the test does not wait 910 s.
    return boto3.client("lambda", region_name="us-east-1", endpoint_url=endpoint.url,
                        aws_access_key_id="x", aws_secret_access_key="x",
                        config=config.merge(Config(read_timeout=1, connect_timeout=1)))


@pytest.mark.unit
class TestTheSynchronousClientConfig:
    def test_read_timeout_is_above_the_invoked_functions_timeout(self):
        config = po.invoke_client.meta.config
        assert config.read_timeout == po.CROSS_CALL_READ_TIMEOUT_SECONDS > 900

    def test_botocore_does_not_retry_it(self):
        assert po.invoke_client.meta.config.retries["total_max_attempts"] == 1

    def test_the_cross_calls_use_it(self):
        with patch.object(po, "invoke_client") as invoke_client, patch.object(po, "client") as event_client:
            po._lambda_file_ingestion({"a": 1})
            po._lambda_metadata_service({"b": 2})
        assert [c.kwargs["FunctionName"] for c in invoke_client.invoke.call_args_list] == [
            po.file_upload_function, po.metadata_service_function]
        assert {c.kwargs["InvocationType"] for c in invoke_client.invoke.call_args_list} == {"RequestResponse"}
        event_client.invoke.assert_not_called()


@pytest.mark.unit
class TestNoSecondInvokeOnTimeout:
    def test_a_timed_out_completion_is_sent_once(self):
        endpoint = _SilentEndpoint()
        try:
            client = _client(po.invoke_client.meta.config, endpoint)
            with patch.object(po, "invoke_client", client), pytest.raises(ReadTimeoutError):
                po._lambda_file_ingestion({"body": "{}"})
        finally:
            endpoint.close()
        assert endpoint.requests == 1

    def test_the_old_retrying_setting_sent_it_again(self):
        # The control: the setting the cross-calls used to share retries a read timeout.
        endpoint = _SilentEndpoint()
        try:
            client = _client(Config(retries={"max_attempts": 2, "mode": "standard"}), endpoint)
            with pytest.raises(ReadTimeoutError):
                client.invoke(FunctionName="f", InvocationType="RequestResponse", Payload=b"{}")
        finally:
            endpoint.close()
        assert endpoint.requests > 1

    def test_a_timed_out_completion_fails_the_write_back_without_a_repeat(self):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = ReadTimeoutError(endpoint_url="https://lambda")
        with patch.object(po, "invoke_client", invoke_client):
            result = po.process_external_upload(
                "upl-1", "asset1", "db1", "assetFile", ["a/model.glb"], "a/", {"http": {}})
        assert result is None
        invoke_client.invoke.assert_called_once()


@pytest.mark.unit
class TestAThrottleIsRetried:
    def _throttle(self):
        return ClientError({"Error": {"Code": "TooManyRequestsException", "Message": "Rate exceeded"}},
                           "Invoke")

    def test_a_throttled_invoke_is_sent_again(self):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = [self._throttle(), self._throttle(), {"Payload": "ok"}]
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep"):
            assert po._lambda_file_ingestion({}) == {"Payload": "ok"}
        assert invoke_client.invoke.call_count == 3

    def test_throttling_stops_after_the_bound(self):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = self._throttle()
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep"), \
                pytest.raises(po.CrossCallThrottled):
            po._lambda_file_ingestion({})
        assert invoke_client.invoke.call_count == po.CROSS_CALL_ATTEMPTS

    def test_another_error_is_not_retried(self):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = ClientError(
            {"Error": {"Code": "ServiceException", "Message": "x"}}, "Invoke")
        with patch.object(po, "invoke_client", invoke_client), pytest.raises(ClientError):
            po._lambda_file_ingestion({})
        invoke_client.invoke.assert_called_once()


# The failures #2949 saw (a pooled connection closed before any response, over the Lambda interface
# endpoint) and the two that come before delivery; each fails the call at once on the base code.
CONNECTION_FAILURES = [
    pytest.param(lambda: ConnectionClosedError(endpoint_url="https://lambda"), id="connection-closed"),
    pytest.param(lambda: EndpointConnectionError(endpoint_url="https://lambda"), id="endpoint-connection"),
    pytest.param(lambda: ConnectTimeoutError(endpoint_url="https://lambda"), id="connect-timeout"),
]


class _Context:
    """A Lambda context whose remaining time is fixed."""

    def __init__(self, remaining_ms):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


def _ok_answer():
    return {"Payload": MagicMock(read=MagicMock(return_value=json.dumps(
        {"statusCode": 200, "body": json.dumps({"message": "ok"})}).encode("utf-8")))}


@pytest.mark.unit
class TestAConnectionFailureIsRetried:
    """#2949: a closed connection failed the metadata write-back at once ("The asset metadata write-back
    failed."). Both callees answer a repeat safely (the metadata write is idempotent, the file completion
    runs once per upload id), so a connection failure is sent again like a throttle."""

    @pytest.mark.parametrize("failure", CONNECTION_FAILURES)
    @pytest.mark.parametrize("call", ["_lambda_metadata_service", "_lambda_file_ingestion"])
    def test_the_call_is_sent_again_after_a_connection_failure(self, failure, call):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = [failure(), {"Payload": "ok"}]
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep"):
            assert getattr(po, call)({"a": 1}) == {"Payload": "ok"}
        assert invoke_client.invoke.call_count == 2
        first, second = invoke_client.invoke.call_args_list
        assert first.kwargs == second.kwargs

    def test_the_metadata_write_back_lands_after_a_closed_connection(self):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = [
            ConnectionClosedError(endpoint_url="https://lambda"), _ok_answer()]
        content = json.dumps({"metadata": [{"metadataKey": "genai_title", "metadataValue": "A pump"}]})
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep"), \
                patch.object(po.s3c, "get_object", return_value={"Body": MagicMock(
                    read=MagicMock(return_value=content.encode("utf-8")))}):
            applied = po.process_metadata_file(
                bucket_name="run-bucket", s3_key="pipelines/p/j/output/E1/metadata/pump.png.metadata.json",
                metadata_path_key="pipelines/p/j/output/E1/metadata/", database_id="db1",
                asset_id="asset1", file_path="pump.png", metadata_type="metadata", request_context={},
                workflow_execution_id="E1")
        assert applied == [{"metadataKey": "genai_title", "metadataValue": "A pump"}]
        assert invoke_client.invoke.call_count == 2

    @pytest.mark.parametrize("failure", CONNECTION_FAILURES)
    def test_attempts_stop_at_the_cap_and_the_last_failure_is_raised(self, failure):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = lambda **kwargs: (_ for _ in ()).throw(failure())
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep") as sleep, \
                pytest.raises(type(failure())):
            po._lambda_metadata_service({})
        assert invoke_client.invoke.call_count == po.CROSS_CALL_ATTEMPTS == 4
        assert sleep.call_count == po.CROSS_CALL_ATTEMPTS - 1

    def test_a_connection_failure_on_every_attempt_fails_the_write_back(self):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = ConnectionClosedError(endpoint_url="https://lambda")
        content = json.dumps({"metadata": [{"metadataKey": "k", "metadataValue": "v"}]})
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep"), \
                patch.object(po.s3c, "get_object", return_value={"Body": MagicMock(
                    read=MagicMock(return_value=content.encode("utf-8")))}):
            applied = po.process_metadata_file(
                bucket_name="b", s3_key="m/f.metadata.json", metadata_path_key="m/", database_id="db1",
                asset_id="asset1", file_path="f", metadata_type="metadata", request_context={})
        assert applied is None
        assert invoke_client.invoke.call_count == po.CROSS_CALL_ATTEMPTS

    @pytest.mark.parametrize("error", [
        pytest.param(lambda: ReadTimeoutError(endpoint_url="https://lambda"), id="read-timeout"),
        pytest.param(lambda: ClientError({"Error": {"Code": "ServiceException", "Message": "x"}}, "Invoke"),
                     id="lambda-service-error"),
        pytest.param(lambda: ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "x"}},
                                         "Invoke"), id="function-not-found"),
    ])
    def test_a_non_transient_error_is_not_retried(self, error):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = error()
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep") as sleep, \
                pytest.raises(type(error())):
            po._lambda_metadata_service({})
        invoke_client.invoke.assert_called_once()
        sleep.assert_not_called()

    def _run_with_clock(self, failures, clock):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = failures
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep"), \
                patch.object(po, "_monotonic", side_effect=clock):
            try:
                result = po._lambda_file_ingestion({})
            except Exception as e:  # noqa: BLE001 - the raised type is what the tests assert
                result = e
        return result, invoke_client.invoke.call_count

    @pytest.mark.parametrize("over", [0.001, 1.0])
    def test_a_connection_closed_after_a_long_attempt_is_not_sent_again(self, over):
        # A delivered call that ran a while: a repeat of the completion could wait for the first call's
        # result past the step's time, so the failure stands, and the log says why.
        with patch.object(po.logger, "warning") as warning:
            result, calls = self._run_with_clock(
                [ConnectionClosedError(endpoint_url="x"), {"Payload": "ok"}],
                [0.0, po.CROSS_CALL_CONNECT_TIMEOUT_SECONDS + over])
        assert isinstance(result, ConnectionClosedError)
        assert calls == 1
        assert "not sending it again" in warning.call_args.args[0]

    def test_a_connection_closed_at_the_bound_is_still_sent_again(self):
        result, calls = self._run_with_clock(
            [ConnectionClosedError(endpoint_url="x"), {"Payload": "ok"}],
            [0.0, float(po.CROSS_CALL_CONNECT_TIMEOUT_SECONDS), 11.0])
        assert result == {"Payload": "ok"}
        assert calls == 2

    def test_a_fast_connection_drop_is_sent_again(self):
        result, calls = self._run_with_clock(
            [ConnectionClosedError(endpoint_url="x"), {"Payload": "ok"}], [0.0, 0.2, 1.0])
        assert result == {"Payload": "ok"}
        assert calls == 2

    @pytest.mark.parametrize("failure", [
        pytest.param(lambda: ConnectTimeoutError(endpoint_url="x"), id="connect-timeout"),
        pytest.param(lambda: EndpointConnectionError(endpoint_url="x"), id="endpoint-connection"),
    ])
    def test_a_failure_before_delivery_is_sent_again_however_long_it_took(self, failure):
        result, calls = self._run_with_clock(
            [failure(), {"Payload": "ok"}], [0.0, po.CROSS_CALL_CONNECT_TIMEOUT_SECONDS + 5, 20.0])
        assert result == {"Payload": "ok"}
        assert calls == 2

    def test_a_function_error_is_returned_once_and_not_repeated(self):
        # The callee ran and raised: Lambda answers 200 with FunctionError, which is an answer.
        answer = {"FunctionError": "Unhandled", "Payload": "boom"}
        invoke_client = MagicMock()
        invoke_client.invoke.return_value = answer
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep") as sleep:
            assert po._lambda_metadata_service({}) is answer
        invoke_client.invoke.assert_called_once()
        sleep.assert_not_called()


@pytest.mark.unit
class TestTheRetryBackoff:
    def _record_sleeps(self, failure, uniform):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = lambda **kwargs: (_ for _ in ()).throw(failure())
        with patch.object(po, "invoke_client", invoke_client), \
                patch.object(po.time, "sleep") as sleep, patch.object(po, "_uniform", side_effect=uniform), \
                pytest.raises(Exception):
            po._lambda_metadata_service({})
        return [c.args[0] for c in sleep.call_args_list]

    def test_each_wait_is_jittered_within_the_upper_half_of_its_doubling_ceiling(self):
        low = self._record_sleeps(lambda: ConnectionClosedError(endpoint_url="x"), lambda a, b: a)
        high = self._record_sleeps(lambda: ConnectionClosedError(endpoint_url="x"), lambda a, b: b)
        assert low == [0.5, 1.0, 2.0]
        assert high == [1.0, 2.0, 4.0]

    def test_a_throttle_uses_the_same_jittered_backoff(self):
        def throttle():
            return ClientError({"Error": {"Code": "TooManyRequestsException", "Message": "x"}}, "Invoke")
        assert self._record_sleeps(throttle, lambda a, b: b) == [1.0, 2.0, 4.0]

    def test_the_jitter_draws_from_the_range(self):
        with patch.object(po, "_uniform", wraps=po._uniform) as uniform:
            delay = po._cross_call_delay(2)
        uniform.assert_called_once_with(0, 2.0)
        assert 2.0 <= delay <= 4.0


@pytest.mark.unit
class TestTheRetryKeepsTheInvocationsTimeBudget:
    def _run(self, failure, remaining_ms):
        invoke_client = MagicMock()
        invoke_client.invoke.side_effect = failure
        with patch.object(po, "invoke_client", invoke_client), patch.object(po.time, "sleep") as sleep, \
                patch.object(po, "_invocation_context", _Context(remaining_ms)):
            try:
                result = po._lambda_metadata_service({})
            except Exception as e:  # noqa: BLE001 - the raised type is what the tests assert
                result = e
        return result, invoke_client.invoke.call_count, sleep.call_count

    def test_no_retry_once_a_wait_would_reach_the_safety_margin(self):
        # 60.5 s left: the first wait (up to 1 s) would leave less than the 60 s safety margin.
        result, calls, sleeps = self._run(ConnectionClosedError(endpoint_url="x"),
                                          po.loc.INVOCATION_SAFETY_MARGIN_MS + 500)
        assert isinstance(result, ConnectionClosedError)
        assert (calls, sleeps) == (1, 0)

    def test_a_throttle_out_of_time_goes_to_the_workflow_retrier(self):
        throttle = ClientError({"Error": {"Code": "TooManyRequestsException", "Message": "x"}}, "Invoke")
        result, calls, sleeps = self._run(throttle, po.loc.INVOCATION_SAFETY_MARGIN_MS + 500)
        assert isinstance(result, po.CrossCallThrottled)
        assert (calls, sleeps) == (1, 0)

    def test_with_time_left_the_retry_runs(self):
        result, calls, sleeps = self._run(
            [ConnectionClosedError(endpoint_url="x"), {"Payload": "ok"}], 10 * 60 * 1000)
        assert result == {"Payload": "ok"}
        assert (calls, sleeps) == (2, 1)
