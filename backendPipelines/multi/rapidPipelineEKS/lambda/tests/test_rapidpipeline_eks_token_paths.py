#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""multi/rapidPipelineEKS: each of the four EKS token paths returns a ``k8s-aws-v1.`` token (#1645).

``get_k8s_client`` mints the Kubernetes token in ``get_eks_token`` with four code paths, tried in order:
the manual SigV4 presign (A), the official ``RequestSigner`` presign (B), the fallback ``RequestSigner``
presign (C), and the fallback manual presign (D). B passed ``RequestSigner`` a plain string where botocore
needs a ``ServiceId``, and C did that and also built a request dictionary without the ``url`` key
``generate_presigned_url`` reads, so both raised before signing and only A and D could ever produce a token.

The tests run the real ``get_eks_token`` with a stubbed botocore session (static credentials, no AWS call).
A path is selected by making the paths before it fail through ``sts_host_for_region``.
"""

import base64
import logging
import os
import sys
import types
import urllib.parse
from unittest.mock import MagicMock, patch

import botocore.session
import pytest
from botocore.credentials import Credentials

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

if "customLogging" not in sys.modules:
    _cl_pkg = types.ModuleType("customLogging")
    _cl_logger = types.ModuleType("customLogging.logger")
    _cl_logger.safeLogger = lambda **kw: MagicMock()
    _cl_pkg.logger = _cl_logger
    sys.modules["customLogging"] = _cl_pkg
    sys.modules["customLogging.logger"] = _cl_logger

import kubernetes_utils as ku  # noqa: E402

_CLUSTER = "vams-test-cluster"


class _Done(BaseException):
    """Stops get_k8s_client right after the token is minted."""


class _Eks:
    """An EKS client without ``get_token`` (as in boto3), so the token comes from the presign paths."""

    def describe_cluster(self, name):
        return {
            "cluster": {
                "certificateAuthority": {"data": base64.b64encode(b"cert").decode()},
                "endpoint": "https://eks.invalid",
                "status": "ACTIVE",
                "version": "1.36",
            }
        }


class _StubSession:
    region_name = "us-east-1"
    access_key = "AKIAEXAMPLE000000000"
    session_token = "session-token"

    def __init__(self, *args, **kwargs):
        self.events = botocore.session.Session().get_component("event_emitter")
        self._creds = Credentials(self.access_key, "s" * 40, self.session_token)

    def get_credentials(self):
        return self._creds

    def client(self, *args, **kwargs):
        return MagicMock()


def _mint_token(monkeypatch, failing_host_lookups=0, break_request_signer=False, break_manual=False,
                host_name="sts.{region}.amazonaws.com", session_cls=_StubSession):
    """Run the real get_eks_token; the first ``failing_host_lookups`` STS host lookups raise, the others
    answer ``host_name``."""
    monkeypatch.setenv("EKS_CLUSTER_NAME", _CLUSTER)
    calls = {"n": 0}

    def host(region):
        calls["n"] += 1
        if calls["n"] <= failing_host_lookups:
            raise RuntimeError("forced failure of an earlier path")
        return host_name.format(region=region)

    result = {}

    def with_retries(func, *args, **kwargs):
        if func.__name__ == "get_eks_token":
            result["token"] = func()
            raise _Done()
        return func()

    def boto_client(service, *args, **kwargs):
        return _Eks() if service == "eks" else MagicMock()

    patches = [
        patch.object(ku, "with_retries", with_retries),
        patch.object(ku, "sts_host_for_region", host),
        patch.object(ku.boto3, "client", boto_client),
        patch.object(ku.boto3, "Session", session_cls),
        patch.object(ku.boto3.session, "Session", session_cls),
        patch("ssl.create_default_context", MagicMock()),
        patch("socket.gethostbyname", lambda h: "10.0.0.1"),
        patch("subprocess.run", MagicMock(returncode=1, stdout="", stderr="")),
    ]
    if break_manual:
        # The manual paths (A, D) build their query with quote_plus; botocore's signer does not.
        patches.append(patch("urllib.parse.quote_plus", MagicMock(side_effect=RuntimeError("manual path broken"))))
    if break_request_signer:
        patches.append(patch("botocore.signers.RequestSigner", MagicMock(side_effect=RuntimeError("signer broken"))))
    for p in patches:
        p.start()
    try:
        with pytest.raises(_Done):
            ku.get_k8s_client()
    finally:
        for p in reversed(patches):
            p.stop()
    return result["token"], calls["n"]


def _decode(token):
    assert token.startswith("k8s-aws-v1.")
    body = token[len("k8s-aws-v1.") :]
    url = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
    return urllib.parse.urlparse(url), urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


@pytest.mark.unit
class TestEksTokenPaths:
    @pytest.mark.parametrize(
        "label, failing, break_signer, break_manual, min_host_lookups",
        [
            ("A manual presign", 0, False, False, 1),
            # B and C must sign on their own: the manual paths are broken, so a fall-through cannot hide a failure.
            ("B official RequestSigner presign", 1, False, True, 2),
            ("C fallback RequestSigner presign", 2, False, True, 3),
            ("D fallback manual presign", 1, True, False, 2),
        ],
    )
    def test_each_path_returns_a_signed_token(
        self, monkeypatch, label, failing, break_signer, break_manual, min_host_lookups
    ):
        token, lookups = _mint_token(monkeypatch, failing, break_signer, break_manual)
        # The earlier paths ran and failed (D: B and C fail on the broken signer), so the token is from the path under test.
        assert lookups >= min_host_lookups
        parsed, query = _decode(token)
        assert parsed.hostname == "sts.us-east-1.amazonaws.com"
        assert query["Action"] == ["GetCallerIdentity"]
        assert query["X-Amz-Signature"][0]
        assert "x-k8s-aws-id" in query["X-Amz-SignedHeaders"][0]
        assert query["X-Amz-Expires"] == ["60"]

    @pytest.mark.parametrize(
        "label, failing",
        [("B official RequestSigner presign", 1), ("C fallback RequestSigner presign", 2)],
    )
    def test_signer_paths_keep_the_partition_host(self, monkeypatch, label, failing):
        # B and C name the host from sts_host_for_region, not a literal. The manual paths are broken, so
        # the token cannot come from a manual path, which uses the same host lookup.
        token, lookups = _mint_token(
            monkeypatch, failing, break_manual=True, host_name="sts.{region}.amazonaws.eu"
        )
        assert lookups >= failing + 1
        assert _decode(token)[0].hostname == "sts.us-east-1.amazonaws.eu"


_EXAMPLE_KEY_ID = "AKIAIOSFODNN7EXAMPLE"


class _ExampleKeySession(_StubSession):
    access_key = _EXAMPLE_KEY_ID
    session_token = "example-session-token-value"


def _windows(text, width):
    return {text[i : i + width] for i in range(len(text) - width + 1)}


def _token_chars_for(token, value):
    """The token body characters whose base64url bits come from ``value`` in the presigned URL."""
    body = token[len("k8s-aws-v1.") :]
    url = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    start = url.index(value.encode())
    end = start + len(value.encode())
    return body[(8 * start) // 6 : -(-(8 * end) // 6)]


@pytest.mark.unit
class TestEksSignInDebugLines:
    """The sign-in debug lines name the presigned request's host and path, and no part of its query."""

    @pytest.mark.parametrize(
        "label, failing, break_signer, break_manual",
        [
            ("A manual presign", 0, False, False),
            ("B official RequestSigner presign", 1, False, True),
            ("C fallback RequestSigner presign", 2, False, True),
            ("D fallback manual presign", 1, True, False),
        ],
    )
    def test_debug_lines_carry_no_part_of_the_presigned_query(
        self, monkeypatch, caplog, label, failing, break_signer, break_manual
    ):
        # The module logger may be a stub here, so a real logger takes its place for caplog to read.
        module_logger = logging.getLogger("rapidpipeline_eks_sign_in_debug_lines")
        monkeypatch.setattr(ku, "logger", module_logger)
        caplog.set_level(logging.DEBUG, logger=module_logger.name)

        token, _ = _mint_token(
            monkeypatch, failing, break_signer, break_manual, session_cls=_ExampleKeySession
        )
        messages = [r.getMessage() for r in caplog.records if r.name == module_logger.name]
        logged = "\n".join(messages)
        # The sign-in debug lines ran.
        assert "AUTH DEBUG" in logged

        _, query = _decode(token)
        assert query["X-Amz-Credential"][0].startswith(_EXAMPLE_KEY_ID + "/")
        key = _EXAMPLE_KEY_ID
        assert key not in logged
        assert urllib.parse.quote(key, safe="") not in logged
        assert sorted(w for w in _windows(key, 4) if w in logged) == []
        # The token is the base64url of the presigned URL, so a logged token prefix carries the same text.
        assert sorted(w for w in _windows(_token_chars_for(token, key), 4) if w in logged) == []
        body = token[len("k8s-aws-v1.") :]
        assert sorted(w for w in _windows(body, 8) if w in logged) == []
        assert "Action=GetCallerIdentity" not in logged
        for name in ("X-Amz-Credential", "X-Amz-Date", "X-Amz-Security-Token", "X-Amz-Signature"):
            value = query[name][0]
            assert value not in logged
            assert urllib.parse.quote_plus(value) not in logged

        # Each URL line names exactly the request's scheme, host and path.
        url_lines = [m.split("host and path: ", 1)[1] for m in messages if "host and path: " in m]
        assert url_lines
        assert set(url_lines) == {"https://sts.us-east-1.amazonaws.com/"}
