# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A real botocore Amazon S3 client that sends nothing, for tests of what VAMS writes as object metadata.

The client is boto3's own, so every request goes through botocore's parameter handlers and serialisation
(including ``validate_ascii_metadata``, which refuses a non-ASCII metadata value before sending). A
``before-send`` hook answers every request locally and records it; the endpoint is a closed localhost
port, so nothing could leave the host if the hook were bypassed.
"""

import base64
from unittest.mock import MagicMock

import boto3
from botocore.awsrequest import AWSResponse
from botocore.config import Config

META_PREFIX = "x-amz-meta-"


def encoded_word(text: str) -> str:
    """The RFC 2047 encoded word of ``text``, computed here so a test does not depend on the code under test."""
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def s3_returned(text: str) -> str:
    """``text`` as Amazon S3 returns a non-ASCII metadata value it stored: one Q word for a short value, and
    for a long one several space-separated B words of at most 24 bytes each, split between characters
    (the forms a HeadObject of a VAMS-written object returned on a deployed stack)."""
    data = text.encode("utf-8")
    if len(data) <= 24:
        return "=?UTF-8?Q?" + "".join(
            chr(b) if 0x21 <= b <= 0x7E and chr(b) not in "=?_" else ("_" if b == 0x20 else "=%02X" % b)
            for b in data) + "?="
    words, chunk = [], b""
    for char in text:
        encoded = char.encode("utf-8")
        if len(chunk) + len(encoded) > 24:
            words.append(chunk)
            chunk = b""
        chunk += encoded
    words.append(chunk)
    return " ".join("=?UTF-8?B?" + base64.b64encode(word).decode("ascii") + "?=" for word in words)


class _Raw:
    def __init__(self, body=b""):
        self._body = body

    def stream(self, **_):
        yield self._body


def _header_text(value):
    return value.decode("latin-1") if isinstance(value, bytes) else str(value)


class RecordingS3:
    """``client`` is a real boto3 S3 client; ``sent`` lists each request it would have sent."""

    def __init__(self):
        self.sent = []
        self.client = boto3.client(
            "s3", region_name="us-east-1", endpoint_url="http://127.0.0.1:9",
            aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="example",
            config=Config(retries={"max_attempts": 1}, s3={"addressing_style": "path"}))
        self.client.meta.events.register("before-send.s3.*", self._answer)

    def _answer(self, request, **_):
        headers = {str(k).lower(): _header_text(v) for k, v in request.headers.items()}
        self.sent.append({"method": request.method, "url": request.url, "headers": headers})
        body = b""
        if "uploads" in request.url and request.method == "POST":
            body = (b'<?xml version="1.0" encoding="UTF-8"?><InitiateMultipartUploadResult>'
                    b"<Bucket>b</Bucket><Key>k</Key><UploadId>u1</UploadId></InitiateMultipartUploadResult>")
        elif request.method == "PUT" and "x-amz-copy-source" in headers:
            body = (b'<?xml version="1.0" encoding="UTF-8"?><CopyObjectResult><ETag>"e"</ETag>'
                    b"<LastModified>2026-12-09T00:00:00.000Z</LastModified></CopyObjectResult>")
        return AWSResponse(request.url, 200, {"ETag": '"e"', "x-amz-version-id": "v1"}, _Raw(body))

    def metadata_sent(self, index: int = -1) -> dict:
        """The user metadata of one recorded request, as the x-amz-meta-* headers carried it."""
        headers = self.sent[index]["headers"]
        return {k[len(META_PREFIX):]: v for k, v in headers.items() if k.startswith(META_PREFIX)}

    def copy_with(self, extra_args: dict, bucket="asset-bucket", key="dest/key"):
        """Send a CopyObject with managed-copy ExtraArgs as a writer built them; returns the metadata sent."""
        args = {k: v for k, v in (extra_args or {}).items()}
        self.client.copy_object(Bucket=bucket, Key=key, CopySource={"Bucket": bucket, "Key": "src/key"}, **args)
        return self.metadata_sent()

    def multipart_with(self, metadata: dict, bucket="asset-bucket", key="dest/key"):
        """Send a CreateMultipartUpload with ``metadata``; returns the metadata sent."""
        self.client.create_multipart_upload(Bucket=bucket, Key=key, Metadata=metadata)
        return self.metadata_sent()


class WritingS3:
    """A stand-in for a module's S3 client: the metadata writes (PutObject, CreateMultipartUpload,
    CopyObject) go to a RecordingS3 client; any other call goes to a MagicMock, ``other``."""

    def __init__(self):
        self.recorder = RecordingS3()
        self.other = MagicMock()

    def put_object(self, **kwargs):
        return self.recorder.client.put_object(**kwargs)

    def create_multipart_upload(self, **kwargs):
        return self.recorder.client.create_multipart_upload(**kwargs)

    def copy_object(self, **kwargs):
        return self.recorder.client.copy_object(**kwargs)

    def __getattr__(self, name):
        return getattr(self.other, name)
