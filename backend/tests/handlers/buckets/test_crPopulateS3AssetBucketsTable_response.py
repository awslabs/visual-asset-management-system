# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset buckets table populator's response stays under CloudFormation's custom resource limit.

CloudFormation limits a custom resource response to 4,096 bytes for the whole body. The provider
framework (`aws-cdk-lib` `custom-resources` runtime, `cfn-response`) sends `Status`, `Reason`,
`StackId`, `RequestId`, `PhysicalResourceId`, `LogicalResourceId` and the handler's `Data`, written with
`JSON.stringify`. The report fields of `Data` share one budget, each shortened field says how many
entries it left out, and the function log names every entry.
"""

import json
import re
from unittest.mock import patch

import pytest

from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator
from backend.tests.handlers.buckets._populatorHarness import bucket, row, run_case

CUSTOM_RESOURCE_RESPONSE_LIMIT = 4096
# The longest ids the body can carry: a 128-character stack name in a partition with a long name, a
# 255-character logical id and a request id.
LONGEST_STACK_ID = ("arn:aws-iso-b:cloudformation:us-isob-east-1:123456789012:stack/" + "s" * 128 + "/"  # public-text: fixture
                    + "0" * 8 + "-0000-0000-0000-" + "0" * 12)
LONGEST_LOGICAL_ID = "L" * 255
REQUEST_ID = "00000000-0000-0000-0000-000000000000"
REPORT_FIELDS = ("RetiredRegistrations", "AdoptedRegistrations", "RevertedAdoptions",
                 "DuplicateRegistrations", "StoredOverlaps", "LayoutWarnings")
SEPARATORS = {"RetiredRegistrations": ", ", "RevertedAdoptions": ", "}


def response_body_bytes(answer):
    """The provider framework's success body for `answer`, as CloudFormation receives it."""
    body = {
        "Status": "SUCCESS",
        "Reason": "SUCCESS",
        "StackId": LONGEST_STACK_ID,
        "RequestId": REQUEST_ID,
        "PhysicalResourceId": answer.get("PhysicalResourceId", "S3AssetBucketsTablePopulator"),
        "LogicalResourceId": LONGEST_LOGICAL_ID,
        "Data": answer["Data"],
    }
    return len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def shown_and_left_out(value, separator):
    """(entries shown, entries the field says it left out) of one report field."""
    only_count = re.fullmatch(r"(\d+) entries \(the function log names each\)", value)
    if only_count:
        return [], int(only_count.group(1))
    parts = value.split(separator)
    tail = re.fullmatch(r"and (\d+) more \(the function log names each\)", parts[-1])
    if tail:
        return parts[:-1], int(tail.group(1))
    return parts, 0


def full_fields(entries_per_field=300):
    """Six report fields, each far longer than the budget, with characters outside ASCII (a prefix may
    hold any UTF-8 character, and JSON.stringify writes them as UTF-8, up to four bytes each)."""
    fields = []
    for name in REPORT_FIELDS:
        separator = SEPARATORS.get(name, "; ")
        entries = [f"{name[:6]}-{index:04d}-bücket-präfix-日本語-{'x' * 40}" for index in range(entries_per_field)]
        fields.append((name, entries, separator, "none" if name == "LayoutWarnings" else ""))
    return fields


class TestTheSharedBudget:
    def test_every_report_field_full_keeps_the_whole_response_under_the_limit(self):
        fields = full_fields()
        with patch.object(populator, "logger"):
            data = populator.bounded_report_data("Successfully processed 999 buckets", fields)
        answer = {"PhysicalResourceId": "S3AssetBucketsTablePopulator", "Data": data}
        assert response_body_bytes(answer) < CUSTOM_RESOURCE_RESPONSE_LIMIT
        assert set(data) == {"Message", *REPORT_FIELDS}

    def test_each_shortened_field_says_how_many_entries_it_left_out(self):
        fields = full_fields()
        with patch.object(populator, "logger"):
            data = populator.bounded_report_data("m", fields)
        for name, entries, separator, _empty in fields:
            shown, left_out = shown_and_left_out(data[name], separator)
            assert left_out > 0, name
            assert shown == entries[:len(shown)], name
            assert len(shown) + left_out == len(entries), name

    def test_a_field_late_in_the_order_still_says_how_many_entries_it_has(self):
        fields = full_fields()
        with patch.object(populator, "logger"):
            data = populator.bounded_report_data("m", fields)
        # The first field takes what the budget allows; the last ones keep at least their count.
        assert data["LayoutWarnings"] == "300 entries (the function log names each)" or \
            shown_and_left_out(data["LayoutWarnings"], "; ")[1] > 0

    def test_the_log_names_every_entry_of_a_shortened_field(self):
        fields = full_fields()
        with patch.object(populator, "logger") as log:
            populator.bounded_report_data("m", fields)
        logged = "\n".join(str(call.args[0]) for call in log.info.call_args_list)
        for _name, entries, _separator, _empty in fields:
            for entry in entries:
                assert entry in logged

    def test_fields_that_fit_are_answered_whole_with_no_note_and_no_extra_log_line(self):
        fields = [("RetiredRegistrations", ["id-a", "id-b"], ", ", ""),
                  ("AdoptedRegistrations", [], "; ", ""),
                  ("LayoutWarnings", [], "; ", "none")]
        with patch.object(populator, "logger") as log:
            data = populator.bounded_report_data("m", fields)
        assert data == {"Message": "m", "RetiredRegistrations": "id-a, id-b", "AdoptedRegistrations": "",
                        "LayoutWarnings": "none"}
        assert log.info.call_count == 0

    @pytest.mark.parametrize("budget", [1000, 2000, 3000])
    def test_data_never_passes_the_budget(self, budget):
        with patch.object(populator, "REPORT_DATA_MAX_BYTES", budget), patch.object(populator, "logger"):
            data = populator.bounded_report_data("m", full_fields(50))
        assert populator.serialized_size(data) <= budget


class TestTheHandlersResponse:
    """A deployment that retires, adopts and keeps duplicates of many registrations at once, and whose
    entries set layouts that differ from the stored ones: four report fields at once."""

    def _case(self):
        prefix = "a-team-folder-with-a-rather-long-name-"
        stored, configured = [], [bucket("default-bucket", "assets/", default=True)]
        stored.append(row("id-default", "default-bucket", "assets/", isDefault=True, assetLayout="{assetId}"))
        for index in range(40):
            name = f"bucket-{index:03d}-with-a-long-name-for-the-report"
            configured.append(bucket(name, f"{prefix}{index}/", layoutExplicit=True,
                                     assetLayout="{databaseId}/{assetId}"))
            stored.append(row(f"id-dup-a-{index:03d}-0000-0000-000000000000", name, f"{prefix}{index}/",
                              assetLayout="{assetId}"))
            stored.append(row(f"id-dup-b-{index:03d}-0000-0000-000000000000", name, f"{prefix}{index}",
                              sort_prefix=f"{prefix}{index}", assetLayout="{assetId}"))
            stored.append(row(f"id-gone-{index:03d}-0000-0000-000000000000", f"left-{index:03d}", "old/"))
            runtime_name = f"runtime-bucket-{index:03d}-taken-over"
            configured.append(bucket(runtime_name, "projects/"))
            stored.append(row(f"id-rt-{index:03d}-0000-0000-0000-000000000000", runtime_name, "projects/",
                              source="runtime", status="disabled"))
        return stored, configured

    def test_the_response_stays_under_the_limit_and_names_every_entry_in_the_log(self):
        stored, configured = self._case()
        with patch.object(populator, "logger") as log:
            result = run_case(stored, configured)
        assert result["ok"] is True, result["error"]
        data = result["data"]
        assert response_body_bytes({"Data": data}) < CUSTOM_RESOURCE_RESPONSE_LIMIT
        # Control: the case reports 40 entries in each of four fields, which written whole would take
        # far more than the limit; every field accounts for all 40.
        for name in ("RetiredRegistrations", "AdoptedRegistrations", "DuplicateRegistrations",
                     "LayoutWarnings"):
            shown, left_out = shown_and_left_out(data[name], SEPARATORS.get(name, "; "))
            assert len(shown) + left_out == 40, (name, data[name])
        assert sum(shown_and_left_out(data[name], SEPARATORS.get(name, "; "))[1]
                   for name in REPORT_FIELDS) > 0
        assert response_body_bytes({"Data": data}) < CUSTOM_RESOURCE_RESPONSE_LIMIT
        logged = "\n".join(str(call.args[0]) for method in (log.info, log.warning, log.error)
                           for call in method.call_args_list)
        for index in range(40):
            assert f"id-gone-{index:03d}-0000-0000-000000000000" in logged
            assert f"id-rt-{index:03d}-0000-0000-0000-000000000000" in logged
            assert f"id-dup-b-{index:03d}-0000-0000-000000000000" in logged
