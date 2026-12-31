# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A moto-backed environment for the upload session service tests (#1528).

``SessionEnv`` creates the tables the service reads (uploads with its three indexes, session files, assets,
databases, asset buckets) and an asset bucket in moto, and patches the service module's table handles, its
queue client, its enforcer and its identity. A test drives ``lambda_handler`` with ``call`` and reads the
tables and the queue back. Nothing here reaches AWS: the awsRequestGuard refuses any request moto does not answer.
"""

import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
from botocore.config import Config

REGION = "us-east-1"
BUCKET = "asset-bucket"
DATABASE_ID = "db-one"
ASSET_ID = "asset-one"
BUCKET_ID = "bucket-1"
PREFIX = "assets/"

ALICE = {"tokens": ["alice"], "roles": ["database-user"], "mfaEnabled": False}
BOB = {"tokens": ["bob"], "roles": ["database-user"], "mfaEnabled": False}


class FakeEnforcer:
    """Tier 1 and Tier 2 verdicts a test sets; every Tier 2 check is recorded."""

    api_allowed = True
    deny_asset_actions = set()
    deny_api_paths = set()
    checks = []

    def __init__(self, claims_and_roles):
        self.user = claims_and_roles["tokens"][0]

    def enforceAPI(self, event):
        path = event["requestContext"]["http"]["path"]
        return FakeEnforcer.api_allowed and path not in FakeEnforcer.deny_api_paths

    def enforce(self, obj, action):
        FakeEnforcer.checks.append((obj.get("object__type"), obj.get("assetId"), action, self.user))
        if obj.get("object__type") == "api":
            return FakeEnforcer.api_allowed and obj.get("route__path") not in FakeEnforcer.deny_api_paths
        return action not in FakeEnforcer.deny_asset_actions

    @classmethod
    def reset(cls):
        cls.api_allowed = True
        cls.deny_asset_actions = set()
        cls.deny_api_paths = set()
        cls.checks = []


def _table(ddb, name, hash_key, range_key=None, gsis=(), extra_attrs=()):
    schema = [{"AttributeName": hash_key, "KeyType": "HASH"}]
    attrs = [{"AttributeName": hash_key, "AttributeType": "S"}]
    if range_key:
        schema.append({"AttributeName": range_key, "KeyType": "RANGE"})
        attrs.append({"AttributeName": range_key, "AttributeType": "S"})
    seen = {a["AttributeName"] for a in attrs}
    gsi_defs = []
    for index_name, pk, sk in gsis:
        keys = [{"AttributeName": pk, "KeyType": "HASH"}]
        for attribute in (pk, sk):
            if attribute and attribute not in seen:
                attrs.append({"AttributeName": attribute, "AttributeType": "S"})
                seen.add(attribute)
        if sk:
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
        gsi_defs.append({"IndexName": index_name, "KeySchema": keys, "Projection": {"ProjectionType": "ALL"}})
    kwargs = {"TableName": name, "KeySchema": schema, "AttributeDefinitions": attrs, "BillingMode": "PAY_PER_REQUEST"}
    if gsi_defs:
        kwargs["GlobalSecondaryIndexes"] = gsi_defs
    return ddb.create_table(**kwargs)


class SessionEnv:
    """Create the moto resources and patch the service module. Use inside ``mock_aws()``."""

    def __init__(self, svc, monkeypatch):
        self.svc = svc
        self.monkeypatch = monkeypatch
        ddb = boto3.resource("dynamodb", region_name=REGION)
        self.uploads = _table(ddb, "t-uploads", "uploadId", "assetId", gsis=(
            ("AssetIdGSI", "assetId", "uploadId"), ("DatabaseIdGSI", "databaseId", "uploadId"),
            ("UserIdGSI", "UserId", "createdAt")))
        self.files = _table(ddb, "t-session-files", "uploadId", "fileId")
        self.assets = _table(ddb, "t-assets", "databaseId", "assetId")
        self.databases = _table(ddb, "t-databases", "databaseId")
        self.buckets = _table(ddb, "t-buckets", "bucketId", "bucketName", gsis=(("bucketNameGSI", "bucketName", None),))
        self.s3 = boto3.client("s3", region_name=REGION, config=Config(signature_version="s3v4"))
        self.s3.create_bucket(Bucket=BUCKET)
        self.buckets.put_item(Item={"bucketId": BUCKET_ID, "bucketName": BUCKET, "baseAssetsPrefix": PREFIX})
        self.databases.put_item(Item={"databaseId": DATABASE_ID})
        self.assets.put_item(Item={"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucketId": BUCKET_ID,
                                   "assetName": "Asset one",
                                   "assetLocation": {"Key": f"{PREFIX}{ASSET_ID}/"}})
        self.queue = MagicMock()
        self.audit = MagicMock()
        self.claims = ALICE
        FakeEnforcer.reset()
        for name, value in (("uploads_table", self.uploads), ("files_table", self.files), ("asset_table", self.assets),
                            ("database_table", self.databases), ("buckets_table", self.buckets),
                            ("sqs", self.queue), ("log_action", self.audit), ("CasbinEnforcer", FakeEnforcer),
                            ("FINALISER_QUEUE_URL", "https://queue.example/finaliser"),
                            ("request_to_claims", lambda event: self.claims)):
            monkeypatch.setattr(svc, name, value)
        # The service's S3 client is the Region-routing wrapper; moto answers the same calls.
        monkeypatch.setattr(svc, "s3", self.s3)

    # --- drivers -------------------------------------------------------------------------------
    def call(self, method, path, body=None, query=None, claims=None):
        """Invoke the handler on a concrete path; returns (status, parsed body, response)."""
        if claims is not None:
            self.claims = claims
        parts = path.strip("/").split("/")
        params = {}
        if len(parts) > 2:
            params["uploadId"] = parts[2]
        if len(parts) > 4 and parts[3] == "files":
            params["fileId"] = parts[4]
        event = {"requestContext": {"http": {"method": method, "path": path}},
                 "pathParameters": params or None, "queryStringParameters": query,
                 "body": json.dumps(body) if body is not None else None, "headers": {}}
        response = self.svc.lambda_handler(event, MagicMock())
        text = response.get("body") or "{}"
        return response["statusCode"], json.loads(text), response

    def create(self, **overrides):
        body = {"databaseId": DATABASE_ID, "assetId": ASSET_ID, **overrides}
        status, data, _ = self.call("POST", "/uploads/sessions", body)
        assert status in (200, 201), data
        return data["sessionId"]

    def register(self, session_id, files):
        status, data, _ = self.call("POST", f"/uploads/sessions/{session_id}/files", {"files": files})
        assert status == 200, data
        return data["files"]

    def head(self, session_id):
        return self.svc.us.get_head(self.uploads, session_id)

    def file_item(self, session_id, file_id):
        return self.files.get_item(Key={"uploadId": session_id, "fileId": file_id}).get("Item")

    def put_all_parts(self, item):
        """Upload every part of the file to moto the way a client would (without presigned URLs)."""
        count = int(item["partCount"])
        size = int(item["sizeBytes"])
        part_size = int(item["partSizeBytes"])
        upload_id = item.get("s3UploadId")
        parts = []
        for number in range(1, count + 1):
            length = part_size if number < count else size - part_size * (count - 1)
            response = self.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=upload_id,
                                           PartNumber=number, Body=b"x" * length)
            parts.append({"PartNumber": number, "ETag": response["ETag"]})
        return parts

    def multipart_uploads(self):
        return self.s3.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])


def small_file(name="a.txt", size=10):
    return {"relativeKey": f"/{name}", "sizeBytes": size, "contentType": "text/plain"}


def new_uuid():
    return str(uuid.uuid4())


def wait_until(predicate, seconds=2.0):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


NS = SimpleNamespace
