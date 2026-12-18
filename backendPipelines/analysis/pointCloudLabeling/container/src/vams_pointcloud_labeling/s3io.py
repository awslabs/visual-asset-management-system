# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""S3 access: per-Region clients, version-pinned reads, streaming SHA-256 and JSON writes."""

import hashlib
import os

import boto3
from botocore.config import Config

CHUNK_BYTES = 1024 * 1024

# Adaptive retry with client-side rate limiting, and Signature Version 4 for every request.
_CLIENT_CONFIG = Config(
    retries={"max_attempts": 5, "mode": "adaptive"},
    signature_version="s3v4",
    s3={"us_east_1_regional_endpoint": "regional"},
)


class S3Access:
    """S3 clients keyed by Region, and the bucket name to Region map the definition carries.

    A bucket the map leaves out is served by the client for the job's own Region. The client factory is
    injectable so a test can supply stubs.
    """

    def __init__(self, bucket_regions=None, default_region=None, client_factory=None):
        self.bucket_regions = dict(bucket_regions or {})
        self.default_region = default_region or os.environ.get("AWS_REGION") or os.environ.get(
            "AWS_DEFAULT_REGION")
        self._factory = client_factory or self._boto_client
        self._clients = {}

    @staticmethod
    def _boto_client(region):
        return boto3.client("s3", region_name=region, config=_CLIENT_CONFIG)

    def region_for(self, bucket):
        return self.bucket_regions.get(bucket) or self.default_region

    def client_for(self, bucket):
        region = self.region_for(bucket)
        client = self._clients.get(region)
        if client is None:
            client = self._factory(region)
            self._clients[region] = client
        return client

    def head(self, bucket, key, version_id=""):
        args = {"Bucket": bucket, "Key": key}
        if version_id:
            args["VersionId"] = version_id
        return self.client_for(bucket).head_object(**args)

    def download(self, bucket, key, destination, version_id=""):
        """Stream an object to ``destination``, hashing it as it arrives.

        Every read sends the VersionId when one is known. Returns ``{"sha256", "size", "versionId"}``;
        the size is the byte count written and is checked against the object's length.
        """
        args = {"Bucket": bucket, "Key": key}
        if version_id:
            args["VersionId"] = version_id
        response = self.client_for(bucket).get_object(**args)
        digest = hashlib.sha256()
        written = 0
        body = response["Body"]
        try:
            with open(destination, "wb") as handle:
                for chunk in body.iter_chunks(CHUNK_BYTES):
                    handle.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
        finally:
            close = getattr(body, "close", None)
            if close:
                close()
        expected = response.get("ContentLength")
        if expected is not None and int(expected) != written:
            raise IOError(f"A download ended after {written} of {expected} bytes")
        return {
            "sha256": digest.hexdigest(),
            "size": written,
            "versionId": response.get("VersionId") or version_id or "",
        }

    def put_json(self, bucket, key, body_bytes):
        self.client_for(bucket).put_object(
            Bucket=bucket, Key=key, Body=body_bytes, ContentType="application/json")

    def put_bytes(self, bucket, key, body_bytes):
        self.client_for(bucket).put_object(
            Bucket=bucket, Key=key, Body=body_bytes, ContentType="application/octet-stream")


def sha256_of_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()
