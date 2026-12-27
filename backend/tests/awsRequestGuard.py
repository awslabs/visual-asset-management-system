# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Refuses every AWS request that a test leaves unstubbed (installed by backend/conftest.py).

A botocore request that neither moto nor a ``botocore.stub.Stubber`` (or another ``before-call``
handler) answered reaches ``Endpoint._send``, the point where it would leave the host. ``install()``
wraps that method: a request to any host other than a loopback address is recorded in
``refused_requests`` and refused with ``RealRequestRefused`` instead of being sent. The service and
operation come from ``Endpoint.make_request``, which ``install()`` also wraps, so the record and the
message name them.

The conftest fixture claims the entries a test added and fails that test. An entry no test claimed
(a request sent during collection, by a module or session fixture, or by a thread that outlived its
test) fails the whole run at session end. Loopback requests pass: some tests serve a local HTTP
endpoint to exercise client timeouts, and those requests do not leave the host.
"""

import ipaddress
import os
import threading
from urllib.parse import urlsplit

import botocore.endpoint
import pytest


class RefusedRequest:
    """One refused request: ``description`` is "<service> <operation> <url>"; ``claimed`` is set when the
    conftest fixture fails the test that sent it."""

    def __init__(self, description, test):
        self.description = description
        self.test = test
        self.claimed = False

    def __str__(self):
        return self.description


# Each refused request, in the order sent. The conftest fixture claims the entries a test added and
# fails that test. A test of this guard that sends one on purpose deletes its own entries; nothing
# else may remove or edit them.
refused_requests = []

_unguarded_send = botocore.endpoint.Endpoint._send
_unguarded_make_request = botocore.endpoint.Endpoint.make_request
_current = threading.local()


class RealRequestRefused(RuntimeError):
    """An AWS request reached the transport with no stub to answer it."""


def is_loopback_request(request):
    """True when the request's host is a loopback address (127.0.0.0/8, ::1 or localhost)."""
    host = urlsplit(request.url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _guarded_make_request(endpoint, operation_model, request_dict):
    previous = getattr(_current, "operation", None)
    _current.operation = (operation_model.service_model.service_id, operation_model.name)
    try:
        return _unguarded_make_request(endpoint, operation_model, request_dict)
    finally:
        _current.operation = previous


def _guarded_send(endpoint, request):
    if is_loopback_request(request):
        return _unguarded_send(endpoint, request)
    service, operation = getattr(_current, "operation", None) or ("AWS", "request")
    refused_requests.append(RefusedRequest(f"{service} {operation} {request.url}",
                                           os.environ.get("PYTEST_CURRENT_TEST", "outside any test")))
    raise RealRequestRefused(
        f"a test sent a real {service} {operation} request that no stub answered. "
        "It was refused before leaving the host. Stub the client the code path uses."
    )


def claim(first):
    """The entries added since index ``first``, marked as claimed by the test that is ending."""
    entries = refused_requests[first:]
    for entry in entries:
        entry.claimed = True
    return entries


def unclaimed():
    """The entries no test claimed."""
    return [entry for entry in refused_requests if not entry.claimed]


# Under pytest-xdist each worker hands its unclaimed entries to the controller in its workeroutput,
# because the controller ignores a worker's own exit status.
WORKEROUTPUT_KEY = "vams_unclaimed_aws_requests"
worker_unclaimed = []


def collect_worker_entries(node):
    """Controller side: keep the unclaimed entries a finished worker reported."""
    worker_unclaimed.extend((getattr(node, "workeroutput", None) or {}).get(WORKEROUTPUT_KEY, []))


def unclaimed_descriptions():
    """This process's unclaimed entries, then those the workers reported."""
    return [f"{entry} (during {entry.test})" for entry in unclaimed()] + worker_unclaimed


def finish_session(session):
    """A worker reports its unclaimed entries; any other process fails a run that would otherwise pass."""
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput[WORKEROUTPUT_KEY] = unclaimed_descriptions()
    elif unclaimed_descriptions() and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def install():
    """Wrap Endpoint.make_request and Endpoint._send once per process."""
    if botocore.endpoint.Endpoint.make_request is not _guarded_make_request:
        botocore.endpoint.Endpoint.make_request = _guarded_make_request
    if botocore.endpoint.Endpoint._send is not _guarded_send:
        botocore.endpoint.Endpoint._send = _guarded_send
