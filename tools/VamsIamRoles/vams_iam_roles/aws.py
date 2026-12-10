"""The only module that imports boto3, and only inside functions: the offline commands never need it.

Install the optional extra for the commands that call AWS: `pip install vams-iam-roles[aws]`. Credentials
come from the standard boto3 chain (environment, profile, SSO, instance role); `--profile` picks a named profile.
A message never carries a credential, a policy body or a service response body, only the error code.
"""

from __future__ import annotations

import re
from typing import Any

from .errors import EXIT_AWS, ToolError
from .trust import PLACEHOLDER_POOL_ID

# IAM is a global service with one endpoint per partition; the Region only selects that endpoint.
IAM_REGION = {"aws": "us-east-1", "aws-us-gov": "us-gov-west-1", "aws-eusc": "eusc-de-east-1", "aws-cn": "cn-north-1"}
POOL_ID_RE = re.compile(r"\A[a-z]{2,3}(?:-[a-z]+)+-\d:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def is_placeholder_pool(pool_id: str) -> bool:
    return pool_id.split(":", 1)[-1] == PLACEHOLDER_POOL_ID


class AwsError(ToolError):
    def __init__(self, message: str):
        super().__init__(EXIT_AWS, message, "aws")


def error_code(error: Any) -> str:
    return str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))


def is_missing(error: Any) -> bool:
    return error_code(error) in ("NoSuchEntity", "NoSuchEntityException")


def translate(error: BaseException) -> ToolError | None:
    """Map a botocore exception to a ToolError with the error code only; None for any other exception."""
    try:
        import botocore.exceptions as be
    except ImportError:  # boto3 is absent: only a duck-typed service error can reach this point
        be = None
    if be is None:
        return _service_error(error)
    if isinstance(error, be.NoCredentialsError):
        return AwsError("no AWS credentials found (standard boto3 chain; --profile selects a named profile)")
    if isinstance(error, be.ProfileNotFound):
        return AwsError("the AWS profile was not found")
    if isinstance(error, be.ClientError):
        return AwsError(f"AWS call failed: {error.operation_name}: {error_code(error) or 'unknown error'}")
    if isinstance(error, be.BotoCoreError):
        return AwsError(f"AWS call failed: {error.__class__.__name__}")
    return _service_error(error)


def _service_error(error: BaseException) -> ToolError | None:
    if error_code(error):
        return AwsError(f"AWS call failed: {getattr(error, 'operation_name', 'call')}: {error_code(error)}")
    return None


# A botocore older than the partition resolves the wrong IAM endpoint (EU Sovereign calls would go to the commercial one).
ENDPOINT_MARKER = {"aws-eusc": ".amazonaws.eu", "aws-us-gov": "us-gov"}


def check_endpoint(partition: str, service: str, url: str) -> None:
    marker = ENDPOINT_MARKER.get(partition)
    if service in ("iam", "sts") and marker and marker not in url:
        raise AwsError(
            f"the installed boto3 does not know the {partition} endpoints (it resolved {service} to {url}); "
            "upgrade boto3: pip install -U 'vams-iam-roles[aws]'"
        )


class Aws:
    """Clients for one run. `factory` is replaced in tests by a fake that returns an in-memory client."""

    def __init__(self, partition: str, region: str | None, profile: str | None = None, factory=None):
        self.partition = partition
        self.region = region or IAM_REGION.get(partition, "us-east-1")
        self.profile = profile
        self._factory = factory or self._boto_factory
        self._clients: dict = {}

    def _boto_factory(self, service: str, region: str):
        try:
            import boto3
            from botocore.config import Config
        except ImportError:
            raise AwsError("boto3 is not installed: pip install 'vams-iam-roles[aws]'") from None
        session = boto3.session.Session(profile_name=self.profile, region_name=region)
        client = session.client(service, region_name=region, config=Config(retries={"mode": "adaptive", "max_attempts": 10}))
        check_endpoint(self.partition, service, client.meta.endpoint_url)
        return client

    def client(self, service: str, region: str | None = None):
        if service == "iam":
            region = IAM_REGION.get(self.partition, self.region)
        elif service == "sts":
            region = region or self.region
        region = region or self.region
        key = (service, region)
        if key not in self._clients:
            self._clients[key] = self._factory(service, region)
        return self._clients[key]

    def identity(self) -> tuple[str, str]:
        """(account, partition) of the caller."""
        data = self.client("sts").get_caller_identity()
        partition = str(data["Arn"]).split(":")[1]
        return str(data["Account"]), partition


def paged(client: Any, operation: str, key: str, **kwargs: Any) -> list:
    """All items of a paginated list call."""
    out: list = []
    for page in client.get_paginator(operation).paginate(**kwargs):
        out.extend(page.get(key, []))
    return out


def identity_pool_verifier(aws: Aws, account: str):
    """Returns a callable that says whether an identity pool id exists in this account (read-only DescribeIdentityPool)."""
    cache: dict = {}

    def verify(pool_id: str) -> bool:
        if pool_id in cache:
            return cache[pool_id]
        ok = False
        if POOL_ID_RE.match(pool_id) and not is_placeholder_pool(pool_id):
            region = pool_id.split(":")[0]
            try:
                data = aws.client("cognito-identity", region).describe_identity_pool(IdentityPoolId=pool_id)
                ok = data.get("IdentityPoolId") == pool_id
            except Exception as error:  # a pool of another account or Region is not visible: treat as unknown
                if translate(error) is None and not hasattr(error, "response"):
                    raise
                ok = False
        cache[pool_id] = ok
        return ok

    return verify
