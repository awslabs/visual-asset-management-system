# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Refuses every CloudWatch Logs request that a test leaves unstubbed (installed by backend/conftest.py).

A botocore request that neither moto nor a ``botocore.stub.Stubber`` answered reaches
``Endpoint._send``, the point where it would leave the host. ``install()`` wraps that method: a
CloudWatch Logs request is recorded in ``refused_requests`` and refused with ``RealRequestRefused``
instead of being sent, and the conftest fixture fails the test that sent it. Requests to other
services pass through unchanged.

shortcut: only CloudWatch Logs is guarded, because tests in the suite still send unstubbed requests to
other services (DynamoDB, S3, Lambda, Amazon Cognito); widen ``is_guarded_request`` as those tests stub
their clients.
"""

from urllib.parse import urlsplit

import botocore.endpoint

# The CloudWatch Logs JSON protocol target prefix, as in "Logs_20140328.CreateLogStream".
CLOUDWATCH_LOGS_TARGET_PREFIX = "Logs_"

# "<operation> <url>" of each refused request, in the order sent. The conftest fixture reads the
# entries a test added and fails it; a test that sends one on purpose removes its own entries.
refused_requests = []

_unguarded_send = botocore.endpoint.Endpoint._send


class RealRequestRefused(RuntimeError):
    """A CloudWatch Logs request reached the transport with no stub to answer it."""


def _target(request):
    target = request.headers.get("X-Amz-Target") or ""
    return target.decode("ascii", "replace") if isinstance(target, bytes) else str(target)


def is_guarded_request(request):
    """True for a CloudWatch Logs request: its protocol target, or the first label of its endpoint host
    (``logs`` in ``logs.<region>.<dns suffix>``), names the service."""
    first_host_label = (urlsplit(request.url).hostname or "").split(".", 1)[0]
    return _target(request).startswith(CLOUDWATCH_LOGS_TARGET_PREFIX) or first_host_label == "logs"


def _guarded_send(endpoint, request):
    if is_guarded_request(request):
        operation = _target(request).rpartition(".")[2] or "request"
        refused_requests.append(f"{operation} {request.url}")
        raise RealRequestRefused(
            f"a test sent a CloudWatch Logs {operation} request that no stub answered. "
            "It was refused before leaving the host. Stub the client the code path uses."
        )
    return _unguarded_send(endpoint, request)


def install():
    """Wrap Endpoint._send once per process."""
    if botocore.endpoint.Endpoint._send is not _guarded_send:
        botocore.endpoint.Endpoint._send = _guarded_send
