# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The stream relay flags an asset-table MODIFY that changed only the compliance provenance stamp.

The compliance trigger stamps `lastChangeSource` / `lastChangeAt` / `lastChangeRecordedAt` on the
asset row for every metadata or link change. That write is an asset-table MODIFY the asset indexers
need not reindex (the stamp is not part of the document) but the trigger still needs. The relay
flags the record (`vamsProvenanceOnly`); every doubtful case stays unflagged, which only costs one
extra reindex."""

import importlib.util
import json
import os
import re
from unittest.mock import MagicMock, patch

import pytest

from common import assetProvenance
from common.assetProvenance import (
    PROVENANCE_ONLY_FLAG,
    PROVENANCE_STAMP_ATTRIBUTES,
    is_provenance_only_change,
)

os.environ.setdefault("SNS_TOPIC_ARN", "arn:aws:sns:us-east-1:123456789012:test-indexer-topic")

_SNS_QUEUING_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "indexing", "snsQueuing.py")


@pytest.fixture
def sns_queuing():
    with patch("boto3.client", return_value=MagicMock()):
        spec = importlib.util.spec_from_file_location(
            "snsQueuing_provenance_under_test", os.path.abspath(_SNS_QUEUING_PATH))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    module.sns_client.publish.return_value = {"MessageId": "m-1"}
    return module


def _row(**overrides):
    row = {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}, "assetName": {"S": "Asset"},
           "isDistributable": {"BOOL": True}, "previewLocation": {"S": "p/1.png"}}
    row.update(overrides)
    return {k: v for k, v in row.items() if v is not None}


def _stamp(source="metadataEdit", at="2026-12-01T10:00:00+00:00", rec="2026-12-01T10:00:01.000001+00:00"):
    return {"lastChangeSource": {"S": source}, "lastChangeAt": {"S": at},
            "lastChangeRecordedAt": {"S": rec}}


def _modify(old, new):
    return {"eventID": "e", "eventName": "MODIFY", "eventSource": "aws:dynamodb",
            "dynamodb": {"Keys": {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}},
                         "OldImage": old, "NewImage": new, "SequenceNumber": "1"}}


def _published(module, record):
    module.sns_client.publish.reset_mock()
    module.lambda_handler({"Records": [record]}, MagicMock())
    (message,) = [json.loads(c.kwargs["Message"]) for c in module.sns_client.publish.call_args_list]
    return message


@pytest.mark.unit
class TestIsProvenanceOnlyChange:

    @pytest.mark.parametrize("source", ["metadataEdit", "linkChange"])
    def test_a_first_or_repeated_stamp_is_provenance_only(self, source):
        assert is_provenance_only_change(_row(), _row(**_stamp(source)))
        old = _row(**_stamp(source))
        new = _row(**_stamp(source, rec="2026-12-01T10:05:00.000001+00:00"))
        assert is_provenance_only_change(old, new)

    def test_a_stamp_that_removes_the_workflow_execution_id_is_provenance_only(self):
        old = _row(**_stamp("workflowExecution"), lastChangeWorkflowExecutionId={"S": "x"})
        new = _row(**_stamp("metadataEdit"))
        assert is_provenance_only_change(old, new)

    @pytest.mark.parametrize("change", [
        {"isDistributable": {"BOOL": False}},
        {"previewLocation": {"S": "p/2.png"}},
        {"assetName": {"S": "Renamed"}},
        {"description": {"S": "new"}},
    ])
    def test_a_stamp_together_with_another_changed_attribute_is_not(self, change):
        assert not is_provenance_only_change(_row(), _row(**_stamp(), **change))

    @pytest.mark.parametrize("change", [
        {"isDistributable": {"BOOL": False}},
        {"previewLocation": {"S": "p/2.png"}},
    ])
    def test_a_write_that_leaves_the_stamp_alone_is_not(self, change):
        old = _row(**_stamp())
        assert not is_provenance_only_change(old, _row(**_stamp(), **change))

    @pytest.mark.parametrize("source", ["assetEdit", "upload", "workflowExecution", "assetVersion"])
    def test_a_source_the_trigger_does_not_stamp_is_not(self, source):
        assert not is_provenance_only_change(_row(), _row(**_stamp(source)))

    @pytest.mark.parametrize("old,new", [
        (None, _row(**_stamp())), (_row(), None), ({}, {}), ("x", "y"),
        (_row(**_stamp()), _row(**_stamp())),
        (_row(), {"lastChangeSource": "metadataEdit", "lastChangeAt": {"S": "t"}}),
    ])
    def test_missing_malformed_or_unchanged_images_are_not(self, old, new):
        assert not is_provenance_only_change(old, new)


@pytest.mark.unit
class TestRelayFlag:

    def test_a_stamp_only_modify_is_published_flagged_and_without_its_old_image(self, sns_queuing):
        message = _published(sns_queuing, _modify(_row(), _row(**_stamp())))
        assert message[PROVENANCE_ONLY_FLAG] is True
        assert "OldImage" not in message["dynamodb"]
        assert message["dynamodb"]["NewImage"]["lastChangeSource"] == {"S": "metadataEdit"}

    @pytest.mark.parametrize("old,new", [
        (_row(**_stamp()), _row(**_stamp(), isDistributable={"BOOL": False})),
        (_row(), _row(**_stamp(), assetName={"S": "Renamed"})),
        (_row(), _row(**_stamp("assetEdit"))),
        (_row(), _row(**_stamp("workflowExecution"), lastChangeWorkflowExecutionId={"S": "x"})),
    ])
    def test_every_other_modify_is_published_unflagged(self, sns_queuing, old, new):
        message = _published(sns_queuing, _modify(old, new))
        assert PROVENANCE_ONLY_FLAG not in message
        assert message["dynamodb"]["NewImage"] == new

    def test_a_modify_without_an_old_image_and_an_insert_are_unflagged(self, sns_queuing):
        record = _modify(_row(), _row(**_stamp()))
        del record["dynamodb"]["OldImage"]
        assert PROVENANCE_ONLY_FLAG not in _published(sns_queuing, record)
        insert = _modify(_row(), _row(**_stamp()))
        insert["eventName"] = "INSERT"
        assert PROVENANCE_ONLY_FLAG not in _published(sns_queuing, insert)

    def test_an_asset_remove_is_published_without_its_old_image(self, sns_queuing):
        record = _modify(_row(**_stamp()), None)
        record["eventName"] = "REMOVE"
        del record["dynamodb"]["NewImage"]
        message = _published(sns_queuing, record)
        assert "OldImage" not in message["dynamodb"]
        assert message["dynamodb"]["Keys"] == {"databaseId": {"S": "db"}, "assetId": {"S": "a1"}}
        assert PROVENANCE_ONLY_FLAG not in message

    def test_a_remove_of_another_table_keeps_its_old_image(self, sns_queuing):
        record = {"eventName": "REMOVE", "eventSource": "aws:dynamodb",
                  "dynamodb": {"Keys": {"assetLinkId": {"S": "l-1"}}, "SequenceNumber": "1",
                               "OldImage": {"assetLinkId": {"S": "l-1"}}}}
        assert _published(sns_queuing, record)["dynamodb"]["OldImage"] == {"assetLinkId": {"S": "l-1"}}


@pytest.mark.unit
class TestWriterAndReaderStayInSync:

    def test_every_attribute_record_indexed_change_writes_is_a_stamp_attribute(self):
        table = MagicMock()
        for workflow in (None, "exec-1"):
            assetProvenance.record_indexed_change(table, "db", "a1", "metadataEdit",
                                                  "2026-12-01T10:00:00+00:00", workflow)
            kwargs = table.update_item.call_args.kwargs
            names = kwargs["ExpressionAttributeNames"]
            used = {names[token] for token in re.findall(r"#\w+", kwargs["UpdateExpression"])}
            assert used and used <= PROVENANCE_STAMP_ATTRIBUTES, used
