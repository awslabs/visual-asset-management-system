# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /buckets fills a page the caller's filters leave short within the same request (#1735).

A role that may read a few registrations among many got pages of a few rows or none, with a NextToken each
time. The listing now scans on while the page is short: each further scan reads a full page of rows (DynamoDB's
`Limit` counts the rows read before the Tier 2 filter, so asking only for the missing count read one or two rows
per scan with a selective role), and the page keeps every row of a scan the caller may see, so a page can hold
more rows than its size (fewer than twice as many) and NextToken, the last scanned key, never skips a row. It
stops once the page holds its size, at the end of the table, after BUCKETS_FILL_MAX_SCANS scans, or when the
function has less than BUCKETS_FILL_MIN_REMAINING_MS left. Paging through every page lists every readable row
once."""

import uuid
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.databases import databaseService
from backend.tests.handlers.compliance import _cdkTables

READER = {"tokens": ["reader"]}


def _rows(count):
    return [{"bucketId": str(uuid.UUID(int=index + 1, version=4)), "bucketName": f"bucket-{index:03d}",
             "baseAssetsPrefix": "/"} for index in range(count)]


def _pages(rows, visible, page_size, time_left=None, max_pages=200):
    """Every page of `GET /buckets?pageSize=<page_size>` as (bucketIds, NextToken given), and the scans made."""
    enforcer = MagicMock()
    enforcer.enforce.side_effect = lambda obj, action: obj["bucketId"] in visible
    enforcer.service_object.enforce.side_effect = lambda obj, action: True
    pages, scans = [], []
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table_name = databaseService.s3_asset_buckets_table
        cdk_table = _cdkTables.storage_tables()["dynamoTables/s3AssetBucketsStorage"]
        resource.create_table(**cdk_table.create_table_kwargs(table_name))
        table = resource.Table(table_name)
        for row in rows:
            table.put_item(Item={**row, "bucketName:baseAssetsPrefix": f"{row['bucketName']}:/"})
        real_scan = client.scan

        def scan(**kwargs):
            scans.append(kwargs["Limit"])
            return real_scan(**kwargs)

        with patch.object(databaseService, "dbClient", MagicMock(scan=scan)), \
                patch.object(databaseService, "CasbinEnforcer", return_value=enforcer):
            token = None
            for _ in range(max_pages):
                query = {"pageSize": page_size, **({"startingToken": token} if token else {})}
                result = databaseService.get_buckets(query, READER, time_left=time_left)
                pages.append(([item.bucketId for item in result.Items], bool(result.NextToken)))
                token = result.NextToken
                if not token:
                    break
    return pages, scans


def _scan_order(rows):
    """The bucketIds in the order the table scan reads them (the same for the same rows)."""
    pages, _scans = _pages(rows, {row["bucketId"] for row in rows}, page_size=len(rows) + 1)
    assert len(pages) == 1
    return pages[0][0]


@pytest.mark.unit
class TestAShortPageIsFilledWithinTheRequest:
    def test_a_bucket_prefix_role_reading_3_of_253_rows_gets_them_on_one_page(self):
        rows = _rows(253)
        visible = {rows[index]["bucketId"] for index in (7, 130, 251)}
        pages, scans = _pages(rows, visible, page_size=100)
        assert len(pages) == 1
        ids, more = pages[0]
        assert sorted(ids) == sorted(visible) and more is False
        # Three scans of one request, each reading a full page of rows.
        assert scans == [100, 100, 100]

    def test_a_selective_role_at_page_size_2_gets_full_pages_until_the_scan_ends(self):
        """The live case: a small page size and a role whose rows are sparse (one row in nine). Before, each
        further scan read only the one or two missing rows, and the pages held 1, 1, 1, 0, ... rows."""
        rows = _rows(117)
        order = _scan_order(rows)
        visible = set(order[::9])  # 13 rows, eight rows apart
        pages, scans = _pages(rows, visible, page_size=2)
        listed = [bucket_id for ids, _more in pages for bucket_id in ids]
        # The union of the pages is every row the role may read, each once, in scan order.
        assert sorted(listed) == sorted(visible) and len(listed) == len(set(listed))
        assert listed == [bucket_id for bucket_id in order if bucket_id in visible]
        # Every page but the last holds at least its size, and no page twice its size.
        assert all(len(ids) >= 2 for ids, _more in pages[:-1]), pages
        assert all(len(ids) < 4 for ids, _more in pages)
        assert [more for _ids, more in pages] == [True] * (len(pages) - 1) + [False]
        assert len(pages) <= 7
        # Every scan reads a full page of rows.
        assert set(scans) == {2}

    def test_a_scan_that_finds_more_than_the_missing_rows_keeps_them_all(self):
        """Each scan's rows the caller may see stay on the page, so the page can hold more than its size and
        the next page starts after the last scanned row without skipping one."""
        rows = _rows(20)
        order = _scan_order(rows)
        # One readable row on the first scan of 4 rows, then four on the second: the page holds 5.
        visible = {order[0], order[4], order[5], order[6], order[7], order[12]}
        pages, scans = _pages(rows, visible, page_size=4)
        assert pages[0] == ([order[0], order[4], order[5], order[6], order[7]], True)
        assert scans[:2] == [4, 4]
        listed = [bucket_id for ids, _more in pages for bucket_id in ids]
        assert sorted(listed) == sorted(visible) and len(listed) == len(set(listed))

    def test_a_page_holds_fewer_than_twice_its_size_and_every_row_is_listed_once(self):
        rows = _rows(60)
        visible = {row["bucketId"] for row in rows[::3]}  # 20 rows
        pages, _scans = _pages(rows, visible, page_size=7)
        listed = [bucket_id for ids, _more in pages for bucket_id in ids]
        assert all(len(ids) < 14 for ids, _more in pages)
        assert sorted(listed) == sorted(visible) and len(listed) == len(set(listed))
        # Every page but the last holds at least its size.
        assert all(len(ids) >= 7 for ids, _more in pages[:-1])

    def test_every_row_is_listed_once_at_every_page_size(self):
        rows = _rows(45)
        order = _scan_order(rows)
        visible = {order[index] for index in (0, 1, 2, 3, 9, 10, 23, 24, 25, 26, 27, 28, 44)}
        for page_size in (1, 2, 3, 5, 8, 50):
            pages, _scans = _pages(rows, visible, page_size=page_size)
            listed = [bucket_id for ids, _more in pages for bucket_id in ids]
            assert listed == [bucket_id for bucket_id in order if bucket_id in visible], page_size
            assert all(len(ids) < 2 * page_size for ids, _more in pages), page_size

    def test_the_scans_of_one_request_are_bounded(self):
        rows = _rows(40)
        pages, scans = _pages(rows, visible=set(), page_size=2, max_pages=1)
        assert scans == [2] * databaseService.BUCKETS_FILL_MAX_SCANS
        assert pages == [([], True)]

    def test_no_further_scan_when_the_function_runs_out_of_time(self):
        rows = _rows(30)
        pages, scans = _pages(rows, visible={rows[29]["bucketId"]}, page_size=5, max_pages=1,
                              time_left=lambda: databaseService.BUCKETS_FILL_MIN_REMAINING_MS - 1)
        assert scans == [5] and pages == [([], True)]

    def test_a_clock_that_answers_no_number_allows_no_further_scan(self):
        rows = _rows(30)
        _pages_, scans = _pages(rows, visible=set(), page_size=5, max_pages=1, time_left=MagicMock())
        assert scans == [5]

    def test_with_time_left_the_page_is_filled(self):
        rows = _rows(30)
        pages, scans = _pages(rows, visible={rows[29]["bucketId"]}, page_size=5, max_pages=1,
                              time_left=lambda: 60000)
        assert pages[0][0] == [rows[29]["bucketId"]]
        assert len(scans) > 1
