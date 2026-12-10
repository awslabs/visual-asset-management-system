# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Runs the REAL inline Python of the S3 asset buckets table populator custom resource (extracted from
# the synthesized template by populateS3AssetBucketsTableIdentity.test.ts) against a fake boto3 and prints
# one JSON object per scenario: how the populator matches stored registrations, pages the scan, retires
# rows that left the configuration and handles two rows for one registration. boto3 and botocore are
# replaced by small fakes so the harness needs only the Python standard library.
import json
import re
import sys
import types

SORT_KEY = "bucketName:baseAssetsPrefix"


class ClientError(Exception):
    def __init__(self, error_response, operation_name):
        self.response = error_response
        self.operation_name = operation_name
        code = error_response.get("Error", {}).get("Code", "")
        super().__init__(f"An error occurred ({code}) when calling the {operation_name} operation")


class FakeKey:
    def __init__(self, name):
        self.name = name

    def eq(self, value):
        return ("eq", self.name, value)


class FakeBucketsTable:
    """The buckets table: items keyed (bucketId, sort key), a scan served in pages of `page_size`."""

    def __init__(self, items, page_size=100):
        self.items = {(item["bucketId"], item[SORT_KEY]): dict(item) for item in items}
        self.page_size = page_size
        self.calls = []

    def scan(self, **kwargs):
        self.calls.append({"op": "scan", "start": kwargs.get("ExclusiveStartKey")})
        ordered = sorted(self.items)
        start = 0
        if kwargs.get("ExclusiveStartKey"):
            start_key = kwargs["ExclusiveStartKey"]
            start = ordered.index((start_key["bucketId"], start_key[SORT_KEY])) + 1
        page = ordered[start:start + self.page_size]
        response = {"Items": [dict(self.items[key]) for key in page]}
        if start + self.page_size < len(ordered):
            last = page[-1]
            response["LastEvaluatedKey"] = {"bucketId": last[0], SORT_KEY: last[1]}
        return response

    def put_item(self, Item):
        # Recorded so a case can tell a whole-item replace from a merge of the owned fields.
        self.calls.append({"op": "put", "bucketId": Item["bucketId"], "sortKey": Item[SORT_KEY]})
        self.items[(Item["bucketId"], Item[SORT_KEY])] = dict(Item)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues,
                    ConditionExpression=None):
        # A conditional update is the retire update (the row must still exist); an unconditional one is
        # the merge write of a configured row, which creates the row when it is missing.
        op = "retire" if ConditionExpression else "write"
        self.calls.append({"op": op, "bucketId": Key["bucketId"], "sortKey": Key[SORT_KEY]})
        key = (Key["bucketId"], Key[SORT_KEY])
        if key not in self.items:
            if ConditionExpression:
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
            self.items[key] = {"bucketId": Key["bucketId"], SORT_KEY: Key[SORT_KEY]}
        apply_update(self.items[key], UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)

    def delete_item(self, **kwargs):
        self.calls.append({"op": "delete"})
        raise AssertionError("the populator never deletes a registration row")


def apply_update(item, expression, names, values):
    """Apply a `SET #a = :a, ... [REMOVE #b, ...]` update expression to an item, as DynamoDB does."""
    set_part, _, remove_part = expression.partition(" REMOVE ")
    if not set_part.startswith("SET "):
        raise AssertionError(f"unexpected update expression: {expression}")
    # Split on the commas between assignments, not the one inside if_not_exists(...).
    for assignment in re.split(r", (?![^()]*\))", set_part[len("SET "):]):
        name, value = assignment.split(" = ")
        if value.startswith("if_not_exists("):
            # `#a = if_not_exists(#a, :a)`: the stored value wins.
            placeholder = value[len("if_not_exists("):-1].split(" ")[-1]
            if names[name] not in item:
                item[names[name]] = values[placeholder]
            continue
        item[names[name]] = values[value]
    for name in remove_part.split(", ") if remove_part else []:
        item.pop(names[name], None)


class FakeAssetTable:
    """The asset table: only Query on the bucketId index is served; anything else fails the case."""

    def __init__(self, referenced, fail=False):
        self.referenced = set(referenced)
        self.fail = fail
        self.calls = []

    def query(self, IndexName, KeyConditionExpression, Limit=None):
        _, name, value = KeyConditionExpression
        self.calls.append({"index": IndexName, "key": name, "value": value, "limit": Limit})
        if self.fail:
            raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "Query")
        return {"Items": [{"bucketId": value, "assetId": "a1"}] if value in self.referenced else []}

    def scan(self, **kwargs):
        raise AssertionError("the populator never scans the asset table")


STACK_ID = "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-storage/aaaa"
PARENT_ID = "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core/bbbb"


class FakeCloudFormation:
    """DescribeStacks of the stack holding the resource (nested, its ParentId the core stack) and of its
    parent. `statuses` maps a stack id to its status; `error` makes every call raise."""

    def __init__(self, statuses, error=None, nested=True):
        self.statuses = statuses
        self.error = error
        self.nested = nested
        self.calls = []

    def describe_stacks(self, StackName):
        self.calls.append(StackName)
        if self.error:
            raise ClientError({"Error": {"Code": self.error}}, "DescribeStacks")
        stack = {"StackId": StackName, "StackStatus": self.statuses[StackName]}
        if StackName == STACK_ID and self.nested:
            stack.update({"ParentId": PARENT_ID, "RootId": PARENT_ID})
        return {"Stacks": [stack]}


class Config:
    """botocore.config.Config: records the options a client is built with."""

    def __init__(self, **kwargs):
        self.options = kwargs


class FakeS3:
    """`listing` maps a bucket name to the keys of its stored object versions and delete markers
    ({"versions": [...], "deleteMarkers": [...]}); `list_errors` maps a bucket name to the error code
    ListObjectVersions raises for it. `calls` records every ListObjectVersions call, shared by every
    client the harness hands out."""

    def __init__(self, listing=None, list_errors=None, calls=None, versioning_error=None):
        self.versioning_error = versioning_error
        self.listing = listing or {}
        self.list_errors = list_errors or {}
        self.calls = calls if calls is not None else []

    def get_bucket_versioning(self, Bucket):
        if self.versioning_error:
            raise ClientError({"Error": {"Code": self.versioning_error}}, "GetBucketVersioning")
        return {"Status": "Enabled"}

    def get_bucket_accelerate_configuration(self, Bucket):
        return {"Status": "Enabled"}

    def list_object_versions(self, **kwargs):
        self.calls.append(dict(kwargs))
        bucket_name = kwargs["Bucket"]
        if bucket_name in self.list_errors:
            raise ClientError({"Error": {"Code": self.list_errors[bucket_name]}}, "ListObjectVersions")
        prefix = kwargs.get("Prefix", "")
        stored = self.listing.get(bucket_name, {})
        versions = [{"Key": key} for key in stored.get("versions", []) if key.startswith(prefix)]
        markers = [{"Key": key} for key in stored.get("deleteMarkers", []) if key.startswith(prefix)]
        limit = kwargs.get("MaxKeys", 1000)
        response = {"Versions": versions[:limit]} if versions else {}
        if markers and len(versions) < limit:
            response["DeleteMarkers"] = markers[:limit - len(versions)]
        return response


def row(bucket_id, name, prefix, sort_prefix=None, **extra):
    item = {
        "bucketId": bucket_id,
        SORT_KEY: f"{name}:{prefix if sort_prefix is None else sort_prefix}",
        "bucketName": name,
        "baseAssetsPrefix": prefix,
        "isDefault": False,
    }
    item.update(extra)
    return item


def bucket(name, prefix, default=False, **extra):
    entry = {"bucketName": name, "prefix": prefix, "bucketRegion": "us-east-1", "isDefault": default,
             "tagSyncedObjects": True}
    entry.update(extra)
    return entry


def run_case(source, stored, buckets, request_type="Update", referenced=(), asset_fail=False,
             page_size=100, with_asset_table=True, timestamp=None, old_timestamp=None,
             stack_status="UPDATE_IN_PROGRESS", parent_status="UPDATE_IN_PROGRESS", stack_error=None,
             nested=True, with_stack_id=True, listing=None, list_errors=None,
             deployment_account="111111111111", versioning_error=None):
    """`versioning_error`: the error code GetBucketVersioning raises. `timestamp` / `old_timestamp`: the synth timestamps of ResourceProperties and OldResourceProperties.
    `stack_status` / `parent_status`: what DescribeStacks answers for the stack holding the resource and
    for its parent; `stack_error`: the error code every DescribeStacks call raises instead. `listing` and
    `list_errors`: what ListObjectVersions answers per bucket (FakeS3)."""
    buckets_table = FakeBucketsTable(stored, page_size)
    asset_table = FakeAssetTable(referenced, asset_fail)
    cloudformation = FakeCloudFormation({STACK_ID: stack_status, PARENT_ID: parent_status}, stack_error, nested)
    client_configs = []
    list_calls = []

    def make_client(service, region_name=None, config=None, **kwargs):
        if service == "cloudformation":
            client_configs.append({"service": service, "config": config.options if config else None})
            return cloudformation
        return FakeS3(listing, list_errors, list_calls, versioning_error)

    class FakeResource:
        def Table(self, name):
            return asset_table if name == "assets" else buckets_table

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.resource = lambda *args, **kwargs: FakeResource()
    fake_boto3.client = make_client
    fake_dynamodb = types.ModuleType("boto3.dynamodb")
    fake_conditions = types.ModuleType("boto3.dynamodb.conditions")
    fake_conditions.Key = FakeKey
    fake_dynamodb.conditions = fake_conditions
    fake_boto3.dynamodb = fake_dynamodb
    fake_botocore = types.ModuleType("botocore")
    fake_exceptions = types.ModuleType("botocore.exceptions")
    fake_exceptions.ClientError = ClientError
    fake_botocore.exceptions = fake_exceptions
    fake_config = types.ModuleType("botocore.config")
    fake_config.Config = Config
    fake_botocore.config = fake_config
    sys.modules["boto3"] = fake_boto3
    sys.modules["boto3.dynamodb"] = fake_dynamodb
    sys.modules["boto3.dynamodb.conditions"] = fake_conditions
    sys.modules["botocore"] = fake_botocore
    sys.modules["botocore.exceptions"] = fake_exceptions
    sys.modules["botocore.config"] = fake_config

    namespace = {}
    exec(compile(source, "populator_inline.py", "exec"), namespace)
    properties = {"tableName": "buckets", "buckets": json.dumps(buckets)}
    if deployment_account:
        properties["deploymentAccountId"] = deployment_account
    if with_asset_table:
        properties.update({"assetTableName": "assets", "assetTableBucketIdIndex": "BucketIdGSI"})
    if timestamp:
        properties["timestamp"] = timestamp
    event = {"RequestType": request_type, "ResourceProperties": properties}
    if with_stack_id:
        event["StackId"] = STACK_ID
    if old_timestamp:
        event["OldResourceProperties"] = {"timestamp": old_timestamp}
    outcome = {"ok": True, "error": None, "data": None}
    try:
        outcome["data"] = namespace["lambda_handler"](event, None).get("Data")
    except Exception as error:  # noqa: BLE001 - the harness reports whatever the handler raised
        outcome = {"ok": False, "error": str(error), "data": None}
    outcome["rows"] = sorted(
        (
            {
                "bucketId": item["bucketId"],
                "sortKey": item[SORT_KEY],
                "baseAssetsPrefix": item.get("baseAssetsPrefix"),
                "isDefault": item.get("isDefault"),
                "retired": item.get("retired"),
                "retiredAt": item.get("retiredAt"),
                "duplicateOfBucketId": item.get("duplicateOfBucketId"),
                "source": item.get("source"),
                "defaultSyncDatabaseId": item.get("defaultSyncDatabaseId"),
                "bucketKmsKeyArn": item.get("bucketKmsKeyArn"),
                "isAccelerated": item.get("isAccelerated"),
                "assetLayout": item.get("assetLayout"),
                "layoutExplicit": item.get("layoutExplicit"),
                "autoCreateAssets": item.get("autoCreateAssets"),
                "autoCreateDatabases": item.get("autoCreateDatabases"),
            }
            for item in buckets_table.items.values()
        ),
        key=lambda r: (r["bucketId"], r["sortKey"]),
    )
    # Every stored item as it is after the run, for the cases that check an attribute the populator
    # does not own is left in place.
    outcome["items"] = {item["bucketId"] + "|" + item[SORT_KEY]: item for item in buckets_table.items.values()}
    outcome["calls"] = buckets_table.calls
    outcome["assetCalls"] = asset_table.calls
    outcome["describeStacks"] = cloudformation.calls
    outcome["cloudformationClients"] = client_configs
    outcome["listCalls"] = list_calls
    return outcome


def layout_cases(source):
    """#1979: the layout of a registration row, the warnings and the non-empty prefix check."""
    data = {"versions": ["team1/x/a.glb"]}
    archived_only = {"deleteMarkers": ["team1/x/a.glb"]}
    return {
        # FRESH: a new external entry on an empty prefix with no assetLayout takes the default.
        "freshEmptyDefault": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            request_type="Create", listing={"b": {"versions": ["other/x.glb"]}}),
        # The same entry on a prefix that holds a file: refused, nothing written (G10).
        "freshNonEmptyRefused": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False),
                         bucket("c", "/", defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            request_type="Create", listing={"b": data, "c": {"versions": ["x/y.glb"]}}),
        # Only delete markers and noncurrent versions under the prefix: refused the same way (G17, D19).
        "freshArchivedOnlyRefused": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            request_type="Create", listing={"b": archived_only}),
        # An explicit layout skips the check (G11, G12).
        "freshNonEmptyExplicitAssetId": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{assetId}", layoutExplicit=True)],
            request_type="Create", listing={"b": data}),
        "freshNonEmptyExplicitDatabase": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=True)],
            request_type="Create", listing={"b": data}),
        # A prefix that cannot be listed fails closed, naming the permission (G16).
        "listDeniedFailsClosed": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            request_type="Create", list_errors={"b": "AccessDenied"}),
        # The bucket the deployment creates names app.assetBuckets in a refusal; an external entry names its
        # app.assetBuckets.externalAssetBuckets entry (D5).
        "createdNonEmptyRefused": run_case(
            source, [], [bucket("vams-created", "/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False, createdBucket=True)],
            request_type="Create", listing={"vams-created": data}),
        "createdListDeniedFailsClosed": run_case(
            source, [], [bucket("vams-created", "/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False, createdBucket=True)],
            request_type="Create", list_errors={"vams-created": "AccessDenied"}),
        # A cross-account bucket lists with its own account as the expected owner.
        "crossAccountOwner": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                bucketAccountId="222222222222", assetLayout="{databaseId}/{assetId}",
                                layoutExplicit=False)],
            request_type="Create"),
        # UPGRADE: rows from an earlier version are stamped {assetId}; no list call, no warning (G0).
        "upgradeStampsAssetId": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True), row("id-c", "c", "/")],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False),
             bucket("c", "/", defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            listing={"b": data, "c": {"versions": ["x/y.glb"]}}),
        # UPGRADE: a new entry on an empty prefix next to stored rows (G13) ...
        "upgradeNewEmpty": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True)],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False),
             bucket("b", "team2/", defaultSyncDatabaseId="db2",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            listing={"b": data}),
        # ... and on a prefix that holds objects: the update is refused before any row is written (G14).
        "upgradeNewNonEmptyRefused": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True, assetLayout="{assetId}")],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False),
             bucket("b", "team2/", defaultSyncDatabaseId="db2",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            listing={"b": {"versions": ["team2/old/f.glb"]}}),
        # The rollback of that update finds the table as it was and sends the previous properties.
        "upgradeRollbackAfterRefusal": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True, assetLayout="{assetId}")],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            listing={"b": {"versions": ["team2/old/f.glb"]}},
            stack_status="UPDATE_ROLLBACK_IN_PROGRESS"),
        # A retired registration on a prefix that holds objects returns with no assetLayout: its stored
        # layout is kept and nothing is listed (G15).
        "retiredReturnsKeepsLayout": run_case(
            source,
            [row("id-r", "b", "team1/", retired=True, retiredAt="2026-01-01T00:00:00Z"),
             row("id-c", "c", "/", isDefault=True, assetLayout="{assetId}")],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False),
             bucket("b", "team1/", defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            listing={"b": data}),
        # An explicit layout that differs from the stored one keeps the stored one and warns (G4) ...
        "explicitDifferentWarns": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True, assetLayout="{assetId}")],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=True)]),
        # ... and an explicit layout equal to the stored one does not.
        "explicitSameQuiet": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True)],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{assetId}", layoutExplicit=True)]),
        # The direct-write settings follow the configuration on each deploy.
        "autoCreateSettingsFollowConfig": run_case(
            source,
            [row("id-a", "b", "team1/", isDefault=True, assetLayout="{databaseId}/{assetId}",
                 autoCreateAssets=True, autoCreateDatabases=False)],
            [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                    assetLayout="{databaseId}/{assetId}", layoutExplicit=True,
                    autoCreateAssets=False, autoCreateDatabases=True)]),
        # Delete never lists.
        "deleteNeverLists": run_case(
            source, [], [bucket("b", "team1/", default=True, defaultSyncDatabaseId="db1",
                                assetLayout="{databaseId}/{assetId}", layoutExplicit=False)],
            request_type="Delete", listing={"b": data}),
    }


def main():
    source = open(sys.argv[1]).read()
    if len(sys.argv) > 2 and sys.argv[2] == "layout":
        print(json.dumps(layout_cases(source)))
        return
    default_a = row("id-a", "b", "assets/", sort_prefix="assets", isDefault=True)
    default_b = row("id-b", "b", "assets/", isDefault=True)
    results = {
        # Stored before the edit as 'assets' (sort key b:assets); the configuration now says 'assets/'.
        "prefixSpellingChange": run_case(source, [default_a], [bucket("b", "assets/", default=True)]),
        "prefixDoubleSlash": run_case(source, [row("id-a", "b", "assets//")], [bucket("b", "assets")]),
        # The configured registration is on the second page of the scan.
        "pagedScan": run_case(
            source,
            [row("id-1", "b", "one/"), row("id-2", "b", "two/"), row("id-3", "c", "/")],
            [bucket("c", "/", default=True)],
            page_size=1,
        ),
        "newRegistration": run_case(source, [], [bucket("b", "new", default=True)], request_type="Create"),
        "retireRemoved": run_case(
            source,
            [row("id-a", "b", "a/", isDefault=True), row("id-x", "c", "x/", isDefault=True)],
            [bucket("b", "a/", default=True)],
        ),
        "retiredReturns": run_case(
            source,
            [row("id-a", "b", "a/", retired=True, retiredAt="2026-01-01T00:00:00Z")],
            [bucket("b", "a/", default=True)],
        ),
        "retiredStaysRetired": run_case(
            source,
            [row("id-a", "b", "a/", isDefault=True), row("id-x", "c", "x/", retired=True)],
            [bucket("b", "a/", default=True)],
        ),
        "deleteRetiresNothing": run_case(
            source,
            [row("id-a", "b", "a/", isDefault=True), row("id-x", "c", "x/")],
            [bucket("b", "a/", default=True)],
            request_type="Delete",
        ),
        # #1927: an unreadable versioning setting never blocks a Delete, and a Delete reads and writes nothing.
        "deleteVersioningDenied": run_case(
            source, [row("id-a", "b", "a/", isDefault=True)], [bucket("b", "a/", default=True)],
            request_type="Delete", versioning_error="AccessDenied"),
        "updateVersioningDenied": run_case(
            source, [row("id-a", "b", "a/", isDefault=True)], [bucket("b", "a/", default=True)],
            request_type="Update", versioning_error="AccessDenied"),
        "emptyListRetiresNothing": run_case(source, [row("id-x", "c", "x/")], []),
        # Two rows for one registration (an earlier release minted id-b after the spelling change).
        "duplicatesOneReferenced": run_case(
            source, [default_a, default_b], [bucket("b", "assets/", default=True)], referenced=["id-a"]),
        "duplicatesStickyPrimary": run_case(
            source,
            [row("id-a", "b", "assets/", sort_prefix="assets", isDefault=True),
             row("id-b", "b", "assets/", duplicateOfBucketId="id-a")],
            [bucket("b", "assets/", default=True)],
            referenced=["id-b"],
        ),
        "duplicatesBothReferenced": run_case(
            source, [default_a, default_b], [bucket("b", "assets/", default=True)],
            referenced=["id-a", "id-b"]),
        "duplicatesNoneReferenced": run_case(
            source, [default_a, default_b], [bucket("b", "assets/", default=True)]),
        "duplicatesReferenceReadFails": run_case(
            source, [default_a, default_b], [bucket("b", "assets/", default=True)], asset_fail=True),
        "duplicatesWithoutAssetTable": run_case(
            source, [default_a, default_b], [bucket("b", "assets/", default=True)], with_asset_table=False),
        "duplicatesRetiredTogether": run_case(
            source,
            [default_a, row("id-b", "b", "assets/", duplicateOfBucketId="id-a"), row("id-c", "c", "/")],
            [bucket("c", "/", default=True)],
        ),
        "twoEntriesOnePair": run_case(source, [], [bucket("b", "assets"), bucket("b", "assets/")]),
        # #1978: the configured row is merged, not replaced. An attribute the populator does not own
        # (a later release's layout field) stays; the row gains source, the fallback database and the
        # declared key; owned fields the configuration no longer gives are removed.
        "mergeKeepsUnowned": run_case(
            source,
            [row("id-a", "b", "assets/", isDefault=True, assetLayout="{assetId}", isAccelerated=True,
                 bucketKmsKeyArn="arn:aws:kms:us-east-1:111111111111:key/old")],
            [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1")],
        ),
        "upgradeGainsFields": run_case(
            source,
            [row("id-a", "b", "assets/", isDefault=True), row("id-r", "c", "/", retired=True,
                                                              retiredAt="2026-01-01T00:00:00Z")],
            [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1",
                    bucketKmsKeyArn="arn:aws:kms:us-east-1:111111111111:key/k1")],
        ),
        # A registration added at run time is never matched, rewritten or retired.
        "runtimeRowSurvives": run_case(
            source,
            [row("id-a", "b", "a/", isDefault=True),
             row("id-rt", "r", "rt/", source="runtime", status="active", createdBy="admin",
                 defaultSyncDatabaseId="dbr")],
            [bucket("b", "a/", default=True, defaultSyncDatabaseId="db1")],
        ),
        "runtimeRowSamePair": run_case(
            source,
            [row("id-rt", "b", "a/", source="runtime", status="active")],
            [bucket("b", "a/", default=True, defaultSyncDatabaseId="db1")],
        ),
        # A configured prefix that equals or nests with a stored row the configuration does not include
        # fails the deployment before anything is written.
        "nestedInRetired": run_case(
            source,
            [row("id-old", "b", "assets/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")],
        ),
        "retiredNestedInConfigured": run_case(
            source,
            [row("id-old", "b", "assets/team1/", retired=True)],
            [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1")],
        ),
        "retiredRootOverlaps": run_case(
            source,
            [row("id-old", "b", "/", retired=True)],
            [bucket("b", "x/", default=True, defaultSyncDatabaseId="db1")],
        ),
        "nestedInRowBeingRetired": run_case(
            source,
            [row("id-old", "b", "old/", isDefault=True)],
            [bucket("b", "old/new/", default=True, defaultSyncDatabaseId="db1")],
        ),
        "nestedInRuntimeRow": run_case(
            source,
            [row("id-rt", "b", "rt/", source="runtime", status="pending")],
            [bucket("b", "rt/sub/", default=True, defaultSyncDatabaseId="db1")],
        ),
        "siblingPrefixesDoNotOverlap": run_case(
            source,
            [row("id-old", "b", "assets/", retired=True), row("id-o", "o", "assets/team1/", retired=True)],
            [bucket("b", "assets2/", default=True, defaultSyncDatabaseId="db1")],
        ),
        # A configured registration that already has a row is not refused for an overlap that is
        # already stored: a release before the check kept b:assets/ active after its entry moved to
        # b:assets/team1/. The same input is the rollback of that upgrade (the previous properties name
        # the same stored pair), so refusing it would also leave the stack unable to roll back.
        "storedOverlapNotRefused": run_case(
            source,
            [row("id-old", "b", "assets/", isDefault=True), row("id-t", "b", "assets/team1/")],
            [bucket("b", "assets/team1/", default=True, defaultSyncDatabaseId="db1")],
        ),
        # Control: the rollback of the refused addition nestedInRetired. CloudFormation sends the
        # previous properties to the updated function; they add nothing, so nothing is refused.
        "rollbackAfterRefusedAdd": run_case(
            source,
            [row("id-old", "b", "assets/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1")],
        ),
        # #1978 D2: configuring a retired registration again makes it active now, so it is checked like
        # an added one: a retired b:assets/ re-activated over an active b:assets/team1/ ...
        "reactivateOverActive": run_case(
            source,
            [row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", isDefault=True)],
            [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1")],
            timestamp="2026-11-26T02:00:00.000Z", old_timestamp="2026-11-25T02:00:00.000Z",
        ),
        # ... and over a retired b:assets/team1/.
        "reactivateOverRetired": run_case(
            source,
            [row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
             row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "assets/", defaultSyncDatabaseId="db1")],
        ),
        # A rollback re-activates a pair the failed update retired (b:assets/team1/ was configured, with a
        # stored overlap on the retired b:assets/): it is reported, not refused, so the stack rolls back.
        # A rollback is read from the stack: the stack holding the resource is rolling back ...
        "rollbackReactivatesOverlap": run_case(
            source,
            [row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
             row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")],
            timestamp="2026-11-25T02:00:00.000Z", old_timestamp="2026-11-26T02:00:00.000Z",
            stack_status="UPDATE_ROLLBACK_IN_PROGRESS",
        ),
        # ... or its parent is (the nested stack is rolled back as part of the parent's rollback) ...
        "parentRollbackReactivatesOverlap": run_case(
            source,
            [row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
             row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")],
            stack_status="UPDATE_IN_PROGRESS", parent_status="UPDATE_ROLLBACK_IN_PROGRESS",
        ),
        # ... whatever the synth timestamps say: a rollback with the newer timestamp is still a rollback.
        "rollbackStatusNewerTimestamp": run_case(
            source,
            [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "new1978/", defaultSyncDatabaseId="db1")],
            timestamp="2026-11-26T02:00:00.000Z", old_timestamp="2026-11-25T02:00:00.000Z",
            stack_status="UPDATE_ROLLBACK_IN_PROGRESS",
        ),
        # R1: a forward deploy of an assembly synthesized before the stack's last deployment (its timestamp
        # is the older one) adding a prefix that overlaps a retired registration is refused.
        "olderSynthForwardRefused": run_case(
            source,
            [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "new1978/", defaultSyncDatabaseId="db1")],
            timestamp="2026-11-26T05:49:00.000Z", old_timestamp="2026-11-26T05:50:00.000Z",
        ),
        # A status that cannot be read is treated as a forward deployment: the check runs.
        "stackStatusUnreadable": run_case(
            source,
            [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "new1978/", defaultSyncDatabaseId="db1")],
            timestamp="2026-11-26T05:49:00.000Z", old_timestamp="2026-11-26T05:50:00.000Z",
            stack_error="AccessDenied",
        ),
        "eventWithoutStackId": run_case(
            source,
            [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "new1978/", defaultSyncDatabaseId="db1")],
            stack_status="UPDATE_ROLLBACK_IN_PROGRESS", with_stack_id=False,
        ),
        # A stack that is not nested: only its own status is read.
        "notNestedForward": run_case(
            source,
            [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "new1978/", defaultSyncDatabaseId="db1")],
            nested=False,
        ),
        # The cleanup after a rollback is not a rollback in progress (it sends Delete requests only).
        "cleanupStatusIsNotRollback": run_case(
            source,
            [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "new1978/", defaultSyncDatabaseId="db1")],
            stack_status="UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
            parent_status="UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
        ),
        # The same input as a forward update is refused.
        "forwardReactivatesOverlap": run_case(
            source,
            [row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
             row("id-c", "c", "/", isDefault=True)],
            [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
             bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")],
            timestamp="2026-11-26T02:00:00.000Z", old_timestamp="2026-11-25T02:00:00.000Z",
        ),
        "deleteSkipsOverlapCheck": run_case(
            source,
            [row("id-old", "b", "assets/", retired=True)],
            [bucket("b", "assets/team1/", default=True, defaultSyncDatabaseId="db1")],
            request_type="Delete",
        ),
    }
    print(json.dumps(results))


main()
