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

    def __init__(self, *args, **kwargs):
        self.events = botocore.session.Session().get_component("event_emitter")
        self._creds = Credentials("AKIAEXAMPLE000000000", "s" * 40, "session-token")

    def get_credentials(self):
        return self._creds

    def client(self, *args, **kwargs):
        return MagicMock()


def _mint_token(monkeypatch, failing_host_lookups=0, break_request_signer=False, break_manual=False):
    """Run the real get_eks_token; the first ``failing_host_lookups`` STS host lookups raise."""
    monkeypatch.setenv("EKS_CLUSTER_NAME", _CLUSTER)
    calls = {"n": 0}

    def host(region):
        calls["n"] += 1
        if calls["n"] <= failing_host_lookups:
            raise RuntimeError("forced failure of an earlier path")
        return f"sts.{region}.amazonaws.com"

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
        patch.object(ku.boto3, "Session", _StubSession),
        patch.object(ku.boto3.session, "Session", _StubSession),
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

    def test_signer_paths_keep_the_partition_host(self, monkeypatch):
        # B and C name the host from sts_host_for_region, not a literal.
        def host(region):
            return "sts.us-east-1.amazonaws.eu"

        monkeypatch.setattr(ku, "sts_host_for_region", host)
        monkeypatch.setenv("EKS_CLUSTER_NAME", _CLUSTER)
        # Path B is reached by failing the first lookup, so patch with a counter-aware host.
        seen = {"n": 0}

        def counting_host(region):
            seen["n"] += 1
            if seen["n"] == 1:
                raise RuntimeError("skip path A")
            return "sts.us-east-1.amazonaws.eu"

        monkeypatch.setattr(ku, "sts_host_for_region", counting_host)
        token, _ = _mint_token_with_current_host(monkeypatch)
        assert _decode(token)[0].hostname == "sts.us-east-1.amazonaws.eu"


def _mint_token_with_current_host(monkeypatch):
    """Like _mint_token, but keeps the sts_host_for_region the caller already patched."""
    monkeypatch.setenv("EKS_CLUSTER_NAME", _CLUSTER)
    result = {}

    def with_retries(func, *args, **kwargs):
        if func.__name__ == "get_eks_token":
            result["token"] = func()
            raise _Done()
        return func()

    def boto_client(service, *args, **kwargs):
        return _Eks() if service == "eks" else MagicMock()

    monkeypatch.setattr(ku, "with_retries", with_retries)
    monkeypatch.setattr(ku.boto3, "client", boto_client)
    monkeypatch.setattr(ku.boto3, "Session", _StubSession)
    monkeypatch.setattr(ku.boto3.session, "Session", _StubSession)
    monkeypatch.setattr("ssl.create_default_context", MagicMock())
    monkeypatch.setattr("socket.gethostbyname", lambda h: "10.0.0.1")
    monkeypatch.setattr("subprocess.run", MagicMock(returncode=1, stdout="", stderr=""))
    with pytest.raises(_Done):
        ku.get_k8s_client()
    return result["token"], 0
