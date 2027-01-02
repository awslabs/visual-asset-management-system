# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Failures against REAL botocore clients and local servers bound to 127.0.0.1 only.


An ``SSLError`` can be raised after the whole request reached the server, so a start that ends in one is
UNCERTAIN (the record and the slots are kept), not NOT_SENT.


Botocore tries every address a name resolves to, each with the full connect timeout, so the per-attempt
arithmetic did not bound a call. Each gated call is now held to CALL_CAP_SECONDS on a worker thread, and the
connect timeout is low enough that MAX_ENDPOINT_ADDRESSES silent addresses end as a ``ConnectTimeoutError`` (the
request never left) before the cap. These tests measure wall-clock time, not a fake clock.
"""

import ast
import datetime
import os
import pathlib
import socket
import sys
import ssl
import threading
import time

import boto3
import pytest
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError, SSLError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as compiler
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

from .query_lifecycle_world import a4, a6, body_of, make_world

pytestmark = pytest.mark.unit

LIMIT = 29.0
# localhost: the request guard (tests/awsRequestGuard.py) lets a request to a loopback host through, and the
# resolver below answers it with the silent addresses.
SILENT_HOST = "localhost"
UNAVAILABLE = {"message": "Service unavailable"}


# --------------------------------------------------------------------------------------------------------------
# Local servers
# --------------------------------------------------------------------------------------------------------------

class SilentAddresses:
    """``count`` listening sockets whose accept queues are full, so a connect to any of them is never answered
    (a blackhole), and a resolver that answers ``SILENT_HOST`` with all of them."""

    def __init__(self, count):
        self.listeners, self.fillers, self.ports = [], [], []
        for _ in range(count):
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(0)
            port = listener.getsockname()[1]
            for _ in range(4):
                filler = socket.socket()
                filler.setblocking(False)
                filler.connect_ex(("127.0.0.1", port))
                self.fillers.append(filler)
            self.listeners.append(listener)
            self.ports.append(port)
        time.sleep(0.1)

    def resolver(self, real):
        def getaddrinfo(host, port, *args, **kwargs):
            if host == SILENT_HOST:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)) for p in self.ports]
            return real(host, port, *args, **kwargs)
        return getaddrinfo

    def close(self):
        for sock in self.fillers + self.listeners:
            sock.close()


@pytest.fixture
def silent(monkeypatch):
    # A full accept queue stays silent only where a listen backlog of 0 refuses no further connect; the other
    # operating systems round the backlog up or reset the connect, so the test runs on Linux only.
    if sys.platform != "linux":
        pytest.skip("the silent-host fixture relies on Linux listen backlog semantics")
    holder = {}

    def make(count):
        addresses = SilentAddresses(count)
        holder["addresses"] = addresses
        monkeypatch.setattr(socket, "getaddrinfo", addresses.resolver(socket.getaddrinfo))
        return addresses

    yield make
    if "addresses" in holder:
        holder["addresses"].close()


def _real_athena(config, endpoint):
    return boto3.client("athena", region_name="us-east-1", endpoint_url=endpoint, verify=False,
                        aws_access_key_id="testing", aws_secret_access_key="testing", config=config)


def _self_signed(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1)).sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "c.pem", tmp_path / "k.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_path), str(key_path)


class TlsFailsAfterDelivery:
    """Completes the TLS handshake, reads the WHOLE HTTP request (headers and the Content-Length body), then sends
    a corrupt TLS record, so the client's read fails with an SSL error after the request was delivered."""

    def __init__(self, tmp_path):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(*_self_signed(tmp_path))
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.delivered = []  # (bytes received, bytes the request declared) per connection
        self.closing = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self.closing:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            try:
                tls = self.context.wrap_socket(raw, server_side=True)
                data = b""
                while b"\r\n\r\n" not in data:
                    data += tls.recv(65536)
                head, _, body = data.partition(b"\r\n\r\n")
                length = 0
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                while len(body) < length:
                    body += tls.recv(65536)
                self.delivered.append((len(head) + 4 + len(body), len(head) + 4 + length))
                corrupt = socket.socket(fileno=os.dup(tls.fileno()))
                corrupt.sendall(b"\x17\x03\x03\x00\x20" + b"x" * 32)
                corrupt.close()
                time.sleep(0.2)
                tls.close()
            except (OSError, ssl.SSLError):
                continue

    def close(self):
        self.closing = True
        self.listener.close()


# --------------------------------------------------------------------------------------------------------------
# The model
# --------------------------------------------------------------------------------------------------------------

def test_the_connect_phase_of_every_client_ends_before_the_call_cap():
    for config in (svc._athena_read_config, svc._athena_start_config, svc._dependency_config):
        assert svc.MAX_ENDPOINT_ADDRESSES * config.connect_timeout < svc.CALL_CAP_SECONDS
        assert svc._worst_call_seconds(config) <= svc.CALL_CAP_SECONDS
    assert svc.MAX_ENDPOINT_ADDRESSES >= 8  # measured for Athena and Glue


def test_the_model_carries_the_audit_flush_of_the_audit_module():
    # Read from the real module's source: the tests' ``customLogging.auditLogging`` is a no-op mock.
    source = pathlib.Path(svc.__file__).parents[3] / "customLogging" / "auditLogging.py"
    flush = [node.value.value for node in ast.parse(source.read_text()).body
             if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "AUDIT_FLUSH_DEADLINE_SECONDS"
                                                     for t in node.targets)]
    assert flush and flush[0] <= svc.AUDIT_FLUSH_SECONDS
    assert svc.WORST_REQUEST_SECONDS == (svc.REQUEST_BUDGET_SECONDS + 2 * svc.WORST_CALL_SECONDS
                                         + svc.CLEANUP_BUDGET_SECONDS + svc.AUDIT_FLUSH_SECONDS)
    assert svc.WORST_REQUEST_SECONDS + svc.COLD_START_MARGIN_SECONDS <= LIMIT


# --------------------------------------------------------------------------------------------------------------
# The call cap
# --------------------------------------------------------------------------------------------------------------

class _Hangs:
    def __init__(self):
        self.release = threading.Event()

    def call(self):
        self.release.wait(10)
        return "late"

    def raises_timeout(self):
        raise TimeoutError("the call's own")

    def returns(self, value):
        return value


def test_the_cap_ends_a_call_that_does_not_return_as_a_read_timeout(monkeypatch):
    monkeypatch.setattr(svc, "CALL_CAP_SECONDS", 0.2)
    target = _Hangs()
    started = time.monotonic()
    with pytest.raises(ReadTimeoutError) as caught:
        svc.gated(target).call()
    elapsed = time.monotonic() - started
    target.release.set()
    assert 0.15 <= elapsed < 1.0
    assert svc.start_error_outcome(caught.value) == svc.UNCERTAIN  # the call may have taken effect


def test_a_calls_own_errors_and_values_pass_through_the_cap():
    target = _Hangs()
    with pytest.raises(TimeoutError, match="the call's own"):
        svc.gated(target).raises_timeout()
    assert svc.gated(target).returns(7) == 7


def test_eight_silent_addresses_end_as_not_sent_before_the_cap(silent):
    silent(8)
    client = svc.gated(_real_athena(svc._athena_start_config, f"https://{SILENT_HOST}"))
    started = time.monotonic()
    with pytest.raises(ConnectTimeoutError) as caught:
        client.start_query_execution(QueryString="select 1", ClientRequestToken="t" * 40, WorkGroup="primary")
    elapsed = time.monotonic() - started
    assert svc.start_error_outcome(caught.value) == svc.NOT_SENT
    assert elapsed <= svc._worst_call_seconds(svc._athena_start_config) + 0.5
    assert elapsed < svc.CALL_CAP_SECONDS


def test_four_silent_addresses_on_a_two_attempt_client_stay_inside_the_model(silent):
    silent(4)
    client = svc.gated(_real_athena(svc._dependency_config, f"https://{SILENT_HOST}"))
    started = time.monotonic()
    with pytest.raises(ConnectTimeoutError):
        client.get_query_execution(QueryExecutionId="a" * 36)
    assert time.monotonic() - started <= svc._worst_call_seconds(svc._dependency_config) + 0.5


def test_more_addresses_than_the_model_are_ended_by_the_cap_as_uncertain(silent, monkeypatch):
    monkeypatch.setattr(svc, "CALL_CAP_SECONDS", 2.0)  # the cap fires before 8 x 0.5 s of connects end
    silent(8)
    client = svc.gated(_real_athena(svc._athena_start_config, f"https://{SILENT_HOST}"))
    started = time.monotonic()
    with pytest.raises(ReadTimeoutError) as caught:
        client.start_query_execution(QueryString="select 1", ClientRequestToken="t" * 40, WorkGroup="primary")
    assert time.monotonic() - started < 2.5
    assert svc.start_error_outcome(caught.value) == svc.UNCERTAIN


# --------------------------------------------------------------------------------------------------------------
# An SSL error after delivery
# --------------------------------------------------------------------------------------------------------------

def test_an_ssl_error_after_the_request_was_delivered_is_uncertain(tmp_path):
    server = TlsFailsAfterDelivery(tmp_path)
    try:
        client = _real_athena(svc._athena_start_config, f"https://127.0.0.1:{server.port}")
        with pytest.raises(SSLError) as caught:
            client.start_query_execution(QueryString="select 1", ClientRequestToken="t" * 40, WorkGroup="primary")
        assert server.delivered and server.delivered[0][0] == server.delivered[0][1] > 0  # every byte arrived
        assert svc.start_error_outcome(caught.value) == svc.UNCERTAIN
    finally:
        server.close()


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.asset()
        yield w


def test_a_start_that_ends_in_an_ssl_error_after_delivery_keeps_the_record_and_the_slots(world, tmp_path):
    server = TlsFailsAfterDelivery(tmp_path)
    try:
        real = svc.gated(_real_athena(svc._athena_start_config, f"https://127.0.0.1:{server.port}"))
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(svc, "athena_start", real)
            response = world.run(a4())
        assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
        assert len(server.delivered) == 2  # the repeat under the same token was delivered too
        assert len(world.rows("SLOT#")) == 1 and len(world.rows("USERSLOT#")) == 1
        assert len(world.query_ids()) == 1  # Athena may be running it: the reaper ends it at the runtime cap
    finally:
        server.close()


# --------------------------------------------------------------------------------------------------------------
# A full blackhole on a multi-chunk start, wall clock
# --------------------------------------------------------------------------------------------------------------

def _assets(world, count):
    ids = [f"x{index}" for index in range(count)]
    for asset_id in ids:
        world.asset(asset_id=asset_id)
    return ids


def _assert_inside_the_limit(elapsed):
    assert elapsed <= svc.WORST_REQUEST_SECONDS, f"{elapsed:.1f} s over the model's {svc.WORST_REQUEST_SECONDS} s"
    assert elapsed + svc.COLD_START_MARGIN_SECONDS <= LIMIT


def test_a_multi_chunk_start_with_athena_blackholed_returns_inside_the_limit(world, silent, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    _assets(world, 3)
    silent(8)
    blackholed = _real_athena(svc._athena_start_config, f"https://{SILENT_HOST}")
    monkeypatch.setattr(svc, "athena_start", svc.gated(blackholed))
    monkeypatch.setattr(svc, "athena", svc.gated(_real_athena(svc._athena_read_config, f"https://{SILENT_HOST}")))
    started = time.monotonic()
    response = world.run(a6())
    elapsed = time.monotonic() - started
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []  # nothing left: nothing was held
    assert world.query_ids() == []
    _assert_inside_the_limit(elapsed)


class _FirstStartsThenBlackhole:
    """Chunk 1 starts on the fake Athena; every later start, and every stop, goes to the blackhole."""

    def __init__(self, fake, blackholed):
        self._fake, self._blackholed, self.starts = fake, blackholed, 0

    def start_query_execution(self, **kwargs):
        self.starts += 1
        if self.starts == 1:
            return self._fake.start_query_execution(**kwargs)
        return self._blackholed.start_query_execution(**kwargs)

    def __getattr__(self, name):
        return getattr(self._blackholed, name)


def test_a_multi_chunk_start_whose_later_chunks_and_stops_are_blackholed_returns_inside_the_limit(
        world, silent, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    _assets(world, 3)
    silent(8)
    start_side = _FirstStartsThenBlackhole(world.athena, _real_athena(svc._athena_start_config,
                                                                      f"https://{SILENT_HOST}"))
    monkeypatch.setattr(svc, "athena_start", svc.gated(start_side))
    monkeypatch.setattr(svc, "athena", svc.gated(_real_athena(svc._athena_read_config, f"https://{SILENT_HOST}")))
    started = time.monotonic()
    response = world.run(a6())
    elapsed = time.monotonic() - started
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert start_side.starts >= 2 and len(world.athena.started) == 1
    _assert_inside_the_limit(elapsed)
    # ``_abandon`` frees the state first (a held slot is the harm), then tries the stop; chunk 1's stop is
    # blackholed too, so chunk 1 is left to the workgroup's bytes cutoff, as ``_abandon`` documents.
    assert world.query_ids() == [] and world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []
