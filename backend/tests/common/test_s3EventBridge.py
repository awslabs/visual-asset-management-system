# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An Amazon S3 event delivered through Amazon EventBridge reads as an S3 event notification (#1735).

The events below are the examples of the Amazon S3 User Guide page "EventBridge event message structure"
(read 2026-12-22), with the key and the reason varied. Each converted record must give back, through bucket
sync's own `decode_s3_event_key`, the key the bucket stores, and carry the event name S3 notifications use.
"""

import copy
import json

import pytest

from common import s3EventBridge as eb
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

CREATED = {
    "version": "0", "id": "17793124-05d4-b198-2fde-7ededc63b103", "detail-type": "Object Created",
    "source": "aws.s3", "account": "111122223333", "time": "2021-11-12T00:00:00Z", "region": "ca-central-1",
    "resources": ["arn:aws:s3:::amzn-s3-demo-bucket1"],
    "detail": {"version": "0", "bucket": {"name": "amzn-s3-demo-bucket1"},
               "object": {"key": "example-key", "size": 5, "etag": "b1946ac92492d2347c6235b4d2611184",
                          "version-id": "IYV3p45BT0ac8hjHg1houSdS1a.Mro8e", "sequencer": "617f08299329d189"},
               "request-id": "N4N7GDK58NMKJ12R", "requester": "123456789012", "source-ip-address": "192.0.2.1",
               "reason": "PutObject"},
}
DELETED = {
    "version": "0", "id": "2ee9cc15-d022-99ea-1fb8-1b1bac4850f9", "detail-type": "Object Deleted",
    "source": "aws.s3", "account": "111122223333", "time": "2021-11-12T00:00:00Z", "region": "ca-central-1",
    "resources": ["arn:aws:s3:::amzn-s3-demo-bucket1"],
    "detail": {"version": "0", "bucket": {"name": "amzn-s3-demo-bucket1"},
               "object": {"key": "example-key", "etag": "d41d8cd98f00b204e9800998ecf8427e",
                          "version-id": "1QW9g1Z99LUNbvaaYVpW9xDlOLU.qxgF", "sequencer": "617f0837b476e463"},
               "request-id": "0BH729840619AG5K", "requester": "123456789012", "source-ip-address": "192.0.2.1",
               "reason": "DeleteObject", "deletion-type": "Delete Marker Created"},
}


# The record of an Amazon S3 event notification (Amazon S3 User Guide, "Event message structure", version 2.1),
# for the CREATED object above: the record a configured bucket's topic delivers. The converter's record is
# compared with this one, not with its own output.
DOCUMENTED_NOTIFICATION_RECORD = {
    "eventVersion": "2.1", "eventSource": "aws:s3", "awsRegion": "ca-central-1",
    "eventTime": "2021-11-12T00:00:00Z", "eventName": "ObjectCreated:Put",
    "userIdentity": {"principalId": "AWS:AIDAEXAMPLE"},
    "requestParameters": {"sourceIPAddress": "192.0.2.1"},
    "responseElements": {"x-amz-request-id": "N4N7GDK58NMKJ12R", "x-amz-id-2": "example-id-2"},
    "s3": {"s3SchemaVersion": "1.0", "configurationId": "example-configuration",
           "bucket": {"name": "amzn-s3-demo-bucket1", "ownerIdentity": {"principalId": "A3NL1KOZZKExample"},
                      "arn": "arn:aws:s3:::amzn-s3-demo-bucket1"},
           "object": {"key": "example-key", "size": 5, "eTag": "b1946ac92492d2347c6235b4d2611184",
                      "versionId": "IYV3p45BT0ac8hjHg1houSdS1a.Mro8e", "sequencer": "617f08299329d189"}},
}
# What the EventBridge event does not carry, so the converted record leaves it out. A reader of the bucket
# sync messages that needs one of these fields cannot get it for a bucket registered at run time.
LEFT_OUT_OF_THE_CONVERTED_RECORD = {"userIdentity.principalId", "requestParameters.sourceIPAddress",
                                    "responseElements.x-amz-id-2", "s3.configurationId",
                                    "s3.bucket.ownerIdentity.principalId"}


def _paths(value, prefix=""):
    if not isinstance(value, dict):
        return {prefix}
    return {path for key, item in value.items() for path in _paths(item, f"{prefix}.{key}" if prefix else key)}


@pytest.mark.unit
class TestTheConvertedRecordAgainstTheDocumentedNotification:
    def test_every_field_but_the_left_out_ones_is_there_with_the_documented_value(self):
        converted = eb.s3_record_from_eventbridge(CREATED)
        documented = DOCUMENTED_NOTIFICATION_RECORD
        assert _paths(documented) - _paths(converted) == LEFT_OUT_OF_THE_CONVERTED_RECORD
        # The converter adds only its origin marker.
        assert _paths(converted) - _paths(documented) == {eb.RECORD_ORIGIN_FIELD}

        def value(record, path):
            for part in path.split("."):
                record = record[part]
            return record

        for path in _paths(documented) - LEFT_OUT_OF_THE_CONVERTED_RECORD:
            assert value(converted, path) == value(documented, path), path


def _event(base, **detail):
    event = copy.deepcopy(base)
    obj = detail.pop("object", None)
    event["detail"].update(detail)
    if obj is not None:
        event["detail"]["object"].update(obj)
    return event


@pytest.mark.unit
class TestEachEventMapsToItsNotificationName:
    @pytest.mark.parametrize("reason, name", [
        ("PutObject", "ObjectCreated:Put"),
        ("POST Object", "ObjectCreated:Post"),
        ("CopyObject", "ObjectCreated:Copy"),
        ("CompleteMultipartUpload", "ObjectCreated:CompleteMultipartUpload"),
    ])
    def test_each_object_created_reason(self, reason, name):
        record = eb.s3_record_from_eventbridge(_event(CREATED, reason=reason))
        assert record["eventName"] == name
        assert record["eventSource"] == "aws:s3"
        assert (record["awsRegion"], record["eventTime"]) == ("ca-central-1", "2021-11-12T00:00:00Z")
        assert record["s3"]["bucket"] == {"name": "amzn-s3-demo-bucket1", "arn": "arn:aws:s3:::amzn-s3-demo-bucket1"}
        assert record["s3"]["object"] == {"key": "example-key", "size": 5, "eTag": "b1946ac92492d2347c6235b4d2611184",
                                          "versionId": "IYV3p45BT0ac8hjHg1houSdS1a.Mro8e",
                                          "sequencer": "617f08299329d189"}
        assert record["responseElements"] == {"x-amz-request-id": "N4N7GDK58NMKJ12R"}
        # The requester is an account id or a service principal, not a notification principalId.
        assert "userIdentity" not in record

    def test_a_reason_this_module_does_not_know_keeps_its_name(self):
        assert eb.s3_record_from_eventbridge(_event(CREATED, reason="RenameObject"))["eventName"] == \
            "ObjectCreated:RenameObject"

    @pytest.mark.parametrize("deletion_type, reason, name", [
        ("Delete Marker Created", "DeleteObject", "ObjectRemoved:DeleteMarkerCreated"),
        ("Permanently Deleted", "DeleteObject", "ObjectRemoved:Delete"),
        # Lifecycle expirations come as Object Deleted too; the deletion type decides the name.
        ("Delete Marker Created", "Lifecycle Expiration", "ObjectRemoved:DeleteMarkerCreated"),
        ("Permanently Deleted", "Lifecycle Expiration", "ObjectRemoved:Delete"),
    ])
    def test_each_deletion_type(self, deletion_type, reason, name):
        record = eb.s3_record_from_eventbridge(_event(DELETED, **{"deletion-type": deletion_type, "reason": reason}))
        assert record["eventName"] == name
        assert record["s3"]["object"]["versionId"] == "1QW9g1Z99LUNbvaaYVpW9xDlOLU.qxgF"

    def test_a_delete_without_size_has_no_size(self):
        assert eb.s3_record_from_eventbridge(DELETED)["s3"]["object"] == {
            "key": "example-key", "eTag": "d41d8cd98f00b204e9800998ecf8427e",
            "versionId": "1QW9g1Z99LUNbvaaYVpW9xDlOLU.qxgF", "sequencer": "617f0837b476e463"}


@pytest.mark.unit
class TestTheKeyRoundTrips:
    KEYS = ["example-key", "red flower.jpg", "a+b/c+d.glb", "100%/50%25 done.txt", "dossier/\u00e9t\u00e9 \u65e5\u672c.obj",
            "a/b/c//d.glb", "sp  ace/ +%2B+/x", "key=value&x?y#z.txt", "~tilde/*star*/(paren).txt",
            "BACC66K41F158AM+---.CATPart"]

    @pytest.mark.parametrize("key", KEYS)
    def test_the_decoded_key_is_the_stored_key(self, key):
        sync = _load()
        record = eb.s3_record_from_eventbridge(_event(CREATED, object={"key": key}))
        assert sync.decode_s3_event_key(record["s3"]["object"]["key"]) == key

    def test_spaces_and_plus_are_encoded_as_notifications_encode_them(self):
        record = eb.s3_record_from_eventbridge(_event(CREATED, object={"key": "red flower+1.jpg"}))
        assert record["s3"]["object"]["key"] == "red+flower%2B1.jpg"

    def test_slashes_stay_as_they_are(self):
        record = eb.s3_record_from_eventbridge(_event(CREATED, object={"key": "assets/a1/model.glb"}))
        assert record["s3"]["object"]["key"] == "assets/a1/model.glb"


@pytest.mark.unit
class TestAnEventThatCannotBeReadIsRefused:
    @pytest.mark.parametrize("change, reason", [
        ({"source": "aws.ec2"}, eb.DROP_UNSUPPORTED),
        ({"detail-type": "Object Restore Completed"}, eb.DROP_UNSUPPORTED),
        ({"detail": "text"}, eb.DROP_UNREADABLE),
    ])
    def test_another_event(self, change, reason):
        with pytest.raises(eb.UnreadableEvent) as refused:
            eb.s3_record_from_eventbridge({**CREATED, **change})
        assert refused.value.reason == reason

    @pytest.mark.parametrize("detail", [
        {"bucket": {"name": "Not_A_Bucket"}},
        {"bucket": {}},
        {"object": {"key": ""}},
        {"object": {"key": 7}},
        {"object": {"key": "x" * 1025}},
        {"object": {"size": "5"}},
        {"object": {"size": True}},
        {"object": {"size": -1}},
        {"object": {"version-id": 3}},
        {"reason": None},
        {"reason": "Put Object; drop"},
    ])
    def test_a_missing_or_mistyped_field(self, detail):
        with pytest.raises(eb.UnreadableEvent) as refused:
            eb.s3_record_from_eventbridge(_event(CREATED, **detail))
        assert refused.value.reason == eb.DROP_UNREADABLE

    @pytest.mark.parametrize("deletion_type", [None, "Soft Deleted"])
    def test_a_delete_of_unknown_kind(self, deletion_type):
        with pytest.raises(eb.UnreadableEvent):
            eb.s3_record_from_eventbridge(_event(DELETED, **{"deletion-type": deletion_type}))

    def test_a_key_of_multibyte_characters_is_bounded_in_bytes(self):
        with pytest.raises(eb.UnreadableEvent):
            eb.s3_record_from_eventbridge(_event(CREATED, object={"key": "\u00e9" * 513}))
        assert eb.s3_record_from_eventbridge(_event(CREATED, object={"key": "\u00e9" * 512}))


def _sqs(message_id, body):
    return {"messageId": message_id, "eventSource": "aws:sqs", "receiptHandle": f"rh-{message_id}",
            "body": body if isinstance(body, str) else json.dumps(body)}


@pytest.mark.unit
class TestAnSqsBatchIsNormalized:
    def test_eventbridge_bodies_are_rewritten_and_every_other_body_kept(self):
        sns_body = {"Type": "Notification", "Message": json.dumps({"Records": [{"eventSource": "aws:s3"}]})}
        import_request = {"vamsImportRequest": {"bucket": "b"}}
        batch = {"Records": [_sqs("eb-1", CREATED), _sqs("sns-1", sns_body), _sqs("imp-1", import_request),
                             _sqs("txt-1", "not json"), _sqs("eb-2", DELETED)]}

        event, dropped = eb.normalize_sqs_event(batch)

        assert dropped == {}
        assert [r["messageId"] for r in event["Records"]] == ["eb-1", "sns-1", "imp-1", "txt-1", "eb-2"]
        # The body is the configured path's: the S3 event inside the SNS notification of a bucket topic.
        first = json.loads(event["Records"][0]["body"])
        assert first == {"Type": "Notification",
                         "Message": json.dumps({"Records": [eb.s3_record_from_eventbridge(CREATED)]})}
        assert event["Records"][0]["receiptHandle"] == "rh-eb-1"
        assert [r["body"] for r in event["Records"][1:4]] == [r["body"] for r in batch["Records"][1:4]]
        last = json.loads(json.loads(event["Records"][4]["body"])["Message"])
        assert last["Records"][0]["eventName"] == "ObjectRemoved:DeleteMarkerCreated"
        # The input is not changed in place.
        assert json.loads(batch["Records"][0]["body"]) == CREATED

    def test_a_rewritten_body_is_read_by_bucket_sync_as_a_configured_bucket_body(self):
        m = _load()
        rewritten, _ = eb.normalize_sqs_event({"Records": [_sqs("eb-1", CREATED)]})
        record = eb.s3_record_from_eventbridge(CREATED)
        configured = {"Records": [_sqs("eb-1", {"Type": "Notification", "Message": json.dumps({"Records": [record]})})]}
        assert rewritten == configured
        assert m.parse_event(rewritten) == {"Records": [record]}

    def test_an_eventbridge_body_that_cannot_be_read_is_left_out_and_counted(self):
        unreadable = _event(CREATED, object={"key": ""})
        other = {**CREATED, "source": "aws.events", "detail-type": "Scheduled Event"}
        batch = {"Records": [_sqs("ok", CREATED), _sqs("bad", unreadable), _sqs("other", other)]}

        event, dropped = eb.normalize_sqs_event(batch)

        assert [r["messageId"] for r in event["Records"]] == ["ok"]
        assert dropped == {eb.DROP_UNREADABLE: 1, eb.DROP_UNSUPPORTED: 1}

    @pytest.mark.parametrize("deletion_type", ["Delete Marker Created", "Permanently Deleted"])
    def test_a_lifecycle_expiration_is_left_out_and_counted(self, deletion_type):
        # The configuration path never receives lifecycle expirations (its notification is
        # s3:ObjectRemoved:*), so the run-time path leaves them out too.
        expired = _event(DELETED, **{"reason": "Lifecycle Expiration", "deletion-type": deletion_type})
        batch = {"Records": [_sqs("exp", expired), _sqs("del", DELETED), _sqs("new", CREATED)]}

        event, dropped = eb.normalize_sqs_event(batch)

        assert [r["messageId"] for r in event["Records"]] == ["del", "new"]
        assert dropped == {eb.DROP_LIFECYCLE_EXPIRATION: 1}

    @pytest.mark.parametrize("event, expected", [
        (_event(DELETED, reason="Lifecycle Expiration"), True),
        (DELETED, False),
        # Only a deleted event: a created event never carries this reason, and another source is not S3's.
        (_event(CREATED, reason="Lifecycle Expiration"), False),
        ({**_event(DELETED, reason="Lifecycle Expiration"), "source": "aws.events"}, False),
        ({"Records": []}, False),
    ])
    def test_which_events_are_lifecycle_expirations(self, event, expected):
        assert eb.is_lifecycle_expiration(event) is expected

    @pytest.mark.parametrize("event", [
        {"Records": [{"eventSource": "aws:s3", "s3": {}}]},
        {"Records": []},
        {},
        CREATED,
        "text",
    ])
    def test_an_event_that_is_not_an_sqs_batch_is_returned_as_it_is(self, event):
        assert eb.normalize_sqs_event(event) == (event, {})

    def test_a_batch_without_eventbridge_bodies_is_the_same_object(self):
        batch = {"Records": [_sqs("sns-1", {"Type": "Notification", "Message": "{}"})]}
        event, dropped = eb.normalize_sqs_event(batch)
        assert event is batch and dropped == {}
