# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /buckets fills a page the caller's filters leave short within the same request (#1735).

A role that may read a few registrations among many got pages of a few rows or none, with a NextToken each
time. The listing now scans on while the page is short, each scan reading max(pageSize, BUCKETS_FILL_SCAN_ROWS)
rows (DynamoDB's `Limit` counts the rows read before the Tier 2 filter, so at a small page size a scan of
`pageSize` rows found none of a selective role's rows). A page holds at most `pageSize` rows: it stops at the
row that fills it, and NextToken is that row's table key, so the next page starts right after it and no row is
skipped or repeated. A page that does not fill stops at the end of the table, after BUCKETS_FILL_MAX_SCANS
scans, or when the function has less than BUCKETS_FILL_MIN_REMAINING_MS left, with the last scanned key as its
NextToken. Paging through every page lists every readable row once."""

import uuid
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.databases import databaseService
from backend.tests.handlers.compliance import _cdkTables
from common.pagingToken import read_token

READER = {"tokens": ["reader"]}
SCAN_ROWS = databaseService.BUCKETS_FILL_SCAN_ROWS


def _rows(count):
    return [{"bucketId": str(uuid.UUID(int=index + 1, version=4)), "bucketName": f"bucket-{index:03d}",
             "baseAssetsPrefix": "/"} for index in range(count)]


def _pages(rows, visible, page_size, time_left=None, max_pages=200, tokens=None):
    """Every page of `GET /buckets?pageSize=<page_size>` as (bucketIds, NextToken given), and the scans made
    (each scan's `Limit`). With `tokens`, each page's NextToken, read back, is appended to it."""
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
                if tokens is not None:
                    tokens.append(read_token(result.NextToken) if result.NextToken else None)
                token = result.NextToken
                if not token:
                    break
    return pages, scans


def _scan_order(rows):
    """The bucketIds in the order the table scan reads them (the same for the same rows)."""
    pages, _scans = _pages(rows, {row["bucketId"] for row in rows}, page_size=len(rows) + 1)
    assert len(pages) == 1
    return pages[0][0]


def _listed(pages):
    return [bucket_id for ids, _more in pages for bucket_id in ids]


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

    def test_the_live_case_3_of_114_rows_at_page_size_2_has_no_empty_page_before_a_next_token(self):
        """The live re-check: a role that may read 3 of 114 registrations at page size 2 got pages of 1, 1, 0,
        1, 0 and 0 rows, each with a NextToken, because each scan read only `pageSize` rows."""
        rows = _rows(114)
        order = _scan_order(rows)
        visible = {order[5], order[60], order[110]}
        pages, scans = _pages(rows, visible, page_size=2)
        assert pages == [([order[5], order[60]], True), ([order[110]], False)]
        assert set(scans) == {SCAN_ROWS}

    def test_a_sparse_role_at_page_size_2_gets_full_pages_with_more_than_20_rows_between_its_rows(self):
        """Readable rows 30 apart: more than the 20 rows the scans of one request read at page size 2 when each
        scan read `pageSize` rows. Every page holds 2 rows, and no page is empty while a NextToken follows.
        The scan bounds are not reached (each request reads at most 2 scans here). The last page can be
        empty with no NextToken: the page before it filled before the end of the table, at a row whose
        successors it had not examined."""
        rows = _rows(300)
        order = _scan_order(rows)
        visible = set(order[::30])  # 10 rows, 29 rows between each
        pages, scans = _pages(rows, visible, page_size=2)
        listed = _listed(pages)
        assert listed == [bucket_id for bucket_id in order if bucket_id in visible]
        assert all(len(ids) == 2 for ids, _more in pages[:5]), pages
        assert pages[5:] == [([], False)], pages
        assert not any(more and not ids for ids, more in pages), pages
        assert set(scans) == {SCAN_ROWS}

    def test_page_size_2_and_100_give_the_same_rows_each_once(self):
        rows = _rows(260)
        order = _scan_order(rows)
        visible = {order[index] for index in (0, 1, 2, 3, 40, 41, 99, 100, 101, 158, 199, 200, 230, 259)}
        small, _scans = _pages(rows, visible, page_size=2)
        large, _scans = _pages(rows, visible, page_size=100)
        expected = [bucket_id for bucket_id in order if bucket_id in visible]
        assert _listed(small) == expected and _listed(large) == expected

    def test_a_page_that_fills_mid_scan_resumes_right_after_its_last_examined_row(self):
        """The row that fills the page is its last; a readable row right after it is the next page's first,
        and the NextToken is that row's table key alone."""
        rows = _rows(20)
        order = _scan_order(rows)
        by_id = {row["bucketId"]: row for row in rows}
        visible = {order[0], order[2], order[3]}
        tokens = []
        pages, scans = _pages(rows, visible, page_size=2, tokens=tokens)
        assert pages == [([order[0], order[2]], True), ([order[3]], False)]
        filler = by_id[order[2]]
        assert tokens[0] == {"bucketId": {"S": filler["bucketId"]},
                             "bucketName:baseAssetsPrefix": {"S": f"{filler['bucketName']}:/"}}
        assert scans == [SCAN_ROWS, SCAN_ROWS]

    def test_a_page_that_fills_at_the_last_row_of_the_table_gives_no_next_token(self):
        rows = _rows(12)
        order = _scan_order(rows)
        pages, _scans = _pages(rows, {order[4], order[11]}, page_size=2)
        assert pages == [([order[4], order[11]], False)]

    def test_no_page_holds_more_than_its_size_and_every_row_is_listed_once_at_every_page_size(self):
        rows = _rows(45)
        order = _scan_order(rows)
        visible = {order[index] for index in (0, 1, 2, 3, 9, 10, 23, 24, 25, 26, 27, 28, 44)}
        for page_size in (1, 2, 3, 5, 8, 13, 50):
            pages, _scans = _pages(rows, visible, page_size=page_size)
            assert _listed(pages) == [bucket_id for bucket_id in order if bucket_id in visible], page_size
            assert all(len(ids) <= page_size for ids, _more in pages), (page_size, pages)
            # Every page but the last is full.
            assert all(len(ids) == page_size for ids, _more in pages[:-1]), (page_size, pages)

    def test_every_page_of_an_unfiltered_listing_is_exactly_its_size(self):
        rows = _rows(23)
        pages, _scans = _pages(rows, {row["bucketId"] for row in rows}, page_size=5)
        assert [len(ids) for ids, _more in pages] == [5, 5, 5, 5, 3]

    def test_each_scan_reads_at_least_the_scan_rows_and_at_least_the_page_size(self):
        rows = _rows(10)
        _pages_small, small = _pages(rows, set(), page_size=1)
        _pages_large, large = _pages(rows, set(), page_size=SCAN_ROWS + 50)
        assert small == [SCAN_ROWS] and large == [SCAN_ROWS + 50]

    def test_the_scans_of_one_request_are_bounded(self):
        """At the scan-count bound the page is short and its NextToken, the last scanned key, continues."""
        rows = _rows(40)
        with patch.object(databaseService, "BUCKETS_FILL_SCAN_ROWS", 3):
            pages, scans = _pages(rows, visible=set(), page_size=2, max_pages=1)
        assert scans == [3] * databaseService.BUCKETS_FILL_MAX_SCANS
        assert pages == [([], True)]

    def test_the_scan_bound_stops_a_page_then_the_next_page_continues_after_the_last_scanned_row(self):
        rows = _rows(40)
        order = _scan_order(rows)
        visible = {order[35], order[36], order[37]}
        with patch.object(databaseService, "BUCKETS_FILL_SCAN_ROWS", 3):
            pages, _scans = _pages(rows, visible, page_size=2)
        # 10 scans of 3 rows reach row 29: the first page is empty and bounded.
        assert pages == [([], True), ([order[35], order[36]], True), ([order[37]], False)]

    def test_no_further_scan_when_the_function_runs_out_of_time(self):
        rows = _rows(30)
        with patch.object(databaseService, "BUCKETS_FILL_SCAN_ROWS", 5):
            pages, scans = _pages(rows, visible={rows[29]["bucketId"]}, page_size=5, max_pages=1,
                                  time_left=lambda: databaseService.BUCKETS_FILL_MIN_REMAINING_MS - 1)
        assert scans == [5] and pages == [([], True)]

    def test_a_clock_that_answers_no_number_allows_no_further_scan(self):
        rows = _rows(30)
        with patch.object(databaseService, "BUCKETS_FILL_SCAN_ROWS", 5):
            _pages_, scans = _pages(rows, visible=set(), page_size=5, max_pages=1, time_left=MagicMock())
        assert scans == [5]

    def test_with_time_left_the_page_is_filled(self):
        rows = _rows(30)
        with patch.object(databaseService, "BUCKETS_FILL_SCAN_ROWS", 5):
            pages, scans = _pages(rows, visible={rows[29]["bucketId"]}, page_size=5, max_pages=1,
                                  time_left=lambda: 60000)
        assert pages[0][0] == [rows[29]["bucketId"]]
        assert len(scans) > 1
