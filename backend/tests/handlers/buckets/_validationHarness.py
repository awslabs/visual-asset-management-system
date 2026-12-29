# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Amazon S3 double of the validation run's tests (#1735): `FakeS3`, a versioned bucket that records every
call and refuses the operations a case names, the generated bucket policy it holds by default, and the
constants it reads. Shared by the validation and rollback tests. A support module, not a test file: pytest does
not collect it."""

import io
import json

from botocore.exceptions import ClientError

from backend.backend.common import bucketAccessPolicy as bap
from backend.tests.handlers.buckets._world import DEPLOYMENT_ACCOUNT

BUCKET = "team-data"
PREFIX = "projects/"
WEB_ORIGIN = "https://web.example.com"
CORS_RULE = {"AllowedOrigins": [WEB_ORIGIN], "AllowedMethods": ["GET", "PUT", "POST", "HEAD"],
             "AllowedHeaders": ["*"], "ExposeHeaders": ["ETag", "Content-Range"]}
ACCESS_DEPLOYMENT = bap.AccessPolicyDeployment(
    partition="aws", account_id=DEPLOYMENT_ACCOUNT, stack_name="vams-core-example-us-east-1",
    validation_role_arn=f"arn:aws:iam::{DEPLOYMENT_ACCOUNT}:role/vams-validation",
    rules_role_arn=f"arn:aws:iam::{DEPLOYMENT_ACCOUNT}:role/vams-rules")


def generated_statements():
    return bap.bucket_policy_statements({"bucketName": BUCKET, "baseAssetsPrefix": PREFIX,
                                         "bucketRegion": "us-east-1"}, ACCESS_DEPLOYMENT)


def generated_policy_text(extra=()):
    """A bucket policy holding the generated statements (and `extra` ones of the owner)."""
    return json.dumps({"Version": "2012-10-17", "Statement": generated_statements() + list(extra)})


def _client_error(code, status=400, operation="Operation"):
    return ClientError({"Error": {"Code": code, "Message": "x"}, "ResponseMetadata": {"HTTPStatusCode": status}},
                       operation)


DENIED = _client_error("AccessDenied", 403)


class FakeS3:
    """A versioned bucket that records every call; `errors[op]` (a ClientError, or a callable of the
    call's arguments answering one or None) refuses an operation; `on_put(key)` runs after a write."""

    def __init__(self, **settings):
        self.location = settings.get("location", "")  # us-east-1
        self.versioning = settings.get("versioning", "Enabled")
        self.encryption = settings.get("encryption", [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}])
        self.public = settings.get("public", False)
        self.notification = settings.get("notification", {"EventBridgeConfiguration": {}})
        self.cors = settings.get("cors", [CORS_RULE])
        self.logging = settings.get("logging", {"LoggingEnabled": {"TargetBucket": "logs", "TargetPrefix": "x/"}})
        # The bucket policy text: by default the statements VAMS generates for the registration, and more.
        self.policy = settings.get("policy", generated_policy_text())
        # The Object Lock configuration (GetObjectLockConfiguration's ObjectLockConfiguration); None: none set.
        self.object_lock = settings.get("object_lock")
        self.errors = dict(settings.get("errors", {}))
        self.on_put = settings.get("on_put")
        self.versions = {}  # key -> [{"VersionId", "Body", "marker"}]
        self.calls = []
        self._next = 0
        # Outside the registered prefix the bucket policy refuses a list (the generated policy's condition).
        self.errors.setdefault("list_objects_v2", lambda kw: None if kw["Prefix"].startswith(PREFIX) else DENIED)

    def seed(self, key, marker=False):
        self._add(key, b"data", marker)

    def _add(self, key, body, marker=False):
        self._next += 1
        version = {"VersionId": f"v{self._next}", "Body": body, "marker": marker}
        self.versions.setdefault(key, []).append(version)
        return version

    def _call(self, op, kwargs):
        self.calls.append((op, dict(kwargs)))
        error = self.errors.get(op)
        if callable(error):
            error = error(kwargs)
        if error is not None:
            raise error

    def get_bucket_location(self, **kw):
        self._call("get_bucket_location", kw)
        return {"LocationConstraint": self.location}

    def get_bucket_versioning(self, **kw):
        self._call("get_bucket_versioning", kw)
        return {"Status": self.versioning} if self.versioning else {}

    def get_bucket_encryption(self, **kw):
        self._call("get_bucket_encryption", kw)
        if self.encryption is None:
            raise _client_error("ServerSideEncryptionConfigurationNotFoundError", 404)
        return {"ServerSideEncryptionConfiguration": {"Rules": self.encryption}}

    def get_bucket_policy_status(self, **kw):
        self._call("get_bucket_policy_status", kw)
        return {"PolicyStatus": {"IsPublic": self.public}}

    def get_bucket_notification_configuration(self, **kw):
        self._call("get_bucket_notification_configuration", kw)
        return dict(self.notification)

    def get_bucket_cors(self, **kw):
        self._call("get_bucket_cors", kw)
        if self.cors is None:
            raise _client_error("NoSuchCORSConfiguration", 404)
        return {"CORSRules": self.cors}

    def get_bucket_logging(self, **kw):
        self._call("get_bucket_logging", kw)
        return dict(self.logging)

    def get_object_lock_configuration(self, **kw):
        self._call("get_object_lock_configuration", kw)
        if self.object_lock is None:
            raise _client_error("ObjectLockConfigurationNotFoundError", 404)
        return {"ObjectLockConfiguration": self.object_lock}

    def get_bucket_policy(self, **kw):
        self._call("get_bucket_policy", kw)
        if self.policy is None:
            raise _client_error("NoSuchBucketPolicy", 404)
        return {"Policy": self.policy}

    def list_object_versions(self, **kw):
        self._call("list_object_versions", kw)
        items = []
        for key in sorted(self.versions):
            if not key.startswith(kw.get("Prefix", "")) or (kw.get("KeyMarker") and key <= kw["KeyMarker"]):
                continue
            items += [(key, version) for version in self.versions[key]]
        items = items[:kw.get("MaxKeys", 1000)]
        return {"Versions": [{"Key": k, "VersionId": v["VersionId"]} for k, v in items if not v["marker"]],
                "DeleteMarkers": [{"Key": k, "VersionId": v["VersionId"]} for k, v in items if v["marker"]]}

    def put_object(self, **kw):
        self._call("put_object", kw)
        version = self._add(kw["Key"], kw["Body"])
        if self.on_put:
            self.on_put(kw["Key"])
        return {"VersionId": version["VersionId"]}

    def _current(self, key):
        versions = self.versions.get(key) or []
        return versions[-1] if versions and not versions[-1]["marker"] else None

    def get_object(self, **kw):
        self._call("get_object", kw)
        current = self._current(kw["Key"])
        if current is None:
            raise _client_error("NoSuchKey", 404)
        return {"Body": io.BytesIO(current["Body"])}

    def list_objects_v2(self, **kw):
        self._call("list_objects_v2", kw)
        keys = [key for key in sorted(self.versions) if key.startswith(kw["Prefix"]) and self._current(key)]
        return {"Contents": [{"Key": key} for key in keys[:kw.get("MaxKeys", 1000)]]}

    def delete_object(self, **kw):
        self._call("delete_object", kw)
        versions = self.versions.get(kw["Key"]) or []
        if kw.get("VersionId"):
            self.versions[kw["Key"]] = [v for v in versions if v["VersionId"] != kw["VersionId"]]
            if not self.versions[kw["Key"]]:
                del self.versions[kw["Key"]]
        else:
            self._add(kw["Key"], b"", marker=True)
        return {}

    def ops(self):
        return [op for op, _ in self.calls]
