# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lookups keyed by asset id alone, on a `{databaseId}/{assetId}` registration (#1979, requirement 7).

On such a registration two databases may each hold an asset with one id. The readers that attribute a key
before the location index is ready (`common.fileAttribution`), walk the buckets for the reindexers
(`common.indexing.fileEnumeration`, `crReindexer`) or remove a permanently deleted file's document
(`osFileIndexer`) read the asset by its key, the first two folders, never the first row of the asset id. A
row of another registration, or whose stored location does not hold the key, is not the key's asset.
"""

import importlib.util
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from tests.common.fileAttributionFakes import AttributionAssetTable, AttributionBucketsTable, asset_row
from tests.handlers.indexing.test_crReindexer_fileEnumeration_parity import FakeS3
from tests.handlers.osSemanticSearch.test_osFileIndexer_permanent_delete_bucket_scoping import (  # noqa: F401
    fileIndexer,
)

fa = sys.modules['common.fileAttribution']
al = sys.modules['common.assetLocations']

BUCKET = 'team-bucket'
LAYOUT_REGISTRATION = {'bucketId': 'reg-1', 'bucketName': BUCKET, 'baseAssetsPrefix': 'team1/',
                       'bucketName:baseAssetsPrefix': f'{BUCKET}:team1/', 'assetLayout': '{databaseId}/{assetId}'}
OTHER_REGISTRATION = {'bucketId': 'reg-2', 'bucketName': BUCKET, 'baseAssetsPrefix': 'team2/',
                      'bucketName:baseAssetsPrefix': f'{BUCKET}:team2/', 'assetLayout': '{databaseId}/{assetId}'}
ROWS = [
    asset_row('dbA', 'asset9', 'reg-1', 'team1/dbA/asset9/', BUCKET),
    asset_row('dbB', 'asset9', 'reg-1', 'team1/dbB/asset9/', BUCKET),
    # The same database and asset ids in the other registration of the bucket.
    asset_row('dbC', 'asset9', 'reg-2', 'team2/dbC/asset9/', BUCKET),
]
KEYS = ['team1/dbA/asset9/a.glb', 'team1/dbB/asset9/b.glb', 'team1/dbC/asset9/c.glb', 'team1/dbA/loose.glb',
        'team1/dbA/y/orphan.glb']

_ENUMERATION_PATH = os.path.join(os.path.dirname(__file__), '..', '..', 'backend', 'common', 'indexing',
                                 'fileEnumeration.py')
_CR_REINDEXER_PATH = os.path.join(os.path.dirname(__file__), '..', '..', 'backend', 'handlers', 'indexing',
                                  'crReindexer.py')


@pytest.fixture(autouse=True)
def _fresh():
    fa.clear_registration_cache()
    al.clear_location_cache()
    yield
    fa.clear_registration_cache()
    al.clear_location_cache()


def _load(path, name):
    with patch('boto3.client', return_value=MagicMock()), patch('boto3.resource', return_value=MagicMock()):
        spec = importlib.util.spec_from_file_location(name, os.path.abspath(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


# Rows the location index does not list yet (written before the backfill reached them): only the step
# before the index decides for them.
UNINDEXED_ROWS = [asset_row('dbA', 'asset9', 'reg-1', 'team1/dbA/asset9/', BUCKET, indexed=False),
                  asset_row('dbB', 'asset9', 'reg-1', 'team1/dbB/asset9/', BUCKET, indexed=False),
                  asset_row('dbC', 'asset9', 'reg-2', 'team2/dbC/asset9/', BUCKET, indexed=False)]


@pytest.mark.unit
class TestAttributionBeforeTheIndex:
    def _attribute(self, monkeypatch, key, include_archived=False):
        monkeypatch.setattr(fa, 'index_ready', lambda table_name: False)
        return fa.attribute_object(BUCKET, key, asset_table=AttributionAssetTable(UNINDEXED_ROWS),
                                   buckets_table=AttributionBucketsTable([LAYOUT_REGISTRATION, OTHER_REGISTRATION]),
                                   include_archived=include_archived)

    def test_two_databases_with_one_asset_id_are_kept_apart(self, monkeypatch):
        first = self._attribute(monkeypatch, 'team1/dbA/asset9/a.glb')
        second = self._attribute(monkeypatch, 'team1/dbB/asset9/b.glb')
        assert (first.database_id, first.asset_id, first.relative_path) == ('dbA', 'asset9', '/a.glb')
        assert (second.database_id, second.asset_id, second.relative_path) == ('dbB', 'asset9', '/b.glb')

    def test_an_asset_of_another_registration_is_not_the_keys(self, monkeypatch):
        assert not self._attribute(monkeypatch, 'team1/dbC/asset9/c.glb').attributed

    def test_a_key_that_names_no_asset_attributes_nothing(self, monkeypatch):
        assert not self._attribute(monkeypatch, 'team1/dbA/loose.glb').attributed
        assert not self._attribute(monkeypatch, 'team1/dbA/y/orphan.glb').attributed


@pytest.mark.unit
class TestTheReindexWalksBeforeTheIndex:
    def test_file_enumeration_lists_each_databases_asset(self):
        fe = _load(_ENUMERATION_PATH, 'fileEnumeration_layout_under_test')
        buckets_table = MagicMock()
        buckets_table.scan.return_value = {'Items': [LAYOUT_REGISTRATION]}
        asset_table = AttributionAssetTable(ROWS)
        with patch.object(fe, 'index_ready', return_value=False):
            refs, token = fe.enumerate_latest_live_files(s3_client=FakeS3(KEYS), buckets_table=buckets_table,
                                                         asset_table=asset_table)
        assert token is None
        assert sorted((r.database_id, r.asset_id, r.relative_file_key) for r in refs) == [
            ('dbA', 'asset9', '/a.glb'), ('dbB', 'asset9', '/b.glb')]

    def test_the_opensearch_reindexer_touches_each_databases_asset(self):
        m = _load(_CR_REINDEXER_PATH, 'crReindexer_layout_under_test')
        captured = []

        def capture(files, timestamp):
            captured.extend(files)
            return {'success': len(files), 'failed': 0, 'errors': []}

        utility = m.ReindexUtility('test-asset-table', 'test-buckets-table', 'test-file-metadata-table')
        s3 = FakeS3(KEYS)
        with patch.object(m, 's3_client', s3), patch.object(m, 'index_ready', return_value=False), \
                patch.object(m.dynamodb_resource, 'Table', return_value=AttributionAssetTable(ROWS)), \
                patch.object(utility, '_update_files_in_metadata_table', side_effect=capture):
            results = utility._process_bucket(BUCKET, 'team1/', dry_run=False, bucket_id='reg-1',
                                              member_bucket_ids=['reg-1'], asset_layout='{databaseId}/{assetId}')
        assert sorted((f['databaseId'], f['assetId'], f['relative_path']) for f in captured) == [
            ('dbA', 'asset9', '/a.glb'), ('dbB', 'asset9', '/b.glb')]
        assert results['total'] == 2


@pytest.mark.unit
class TestThePermanentDeleteFallback:
    def _wire(self, fileIndexer, rows):  # noqa: F811
        fileIndexer.s3_asset_buckets_table = AttributionBucketsTable([LAYOUT_REGISTRATION, OTHER_REGISTRATION])
        table = AttributionAssetTable(rows)
        fileIndexer.get_asset_details_any_state = lambda database_id, asset_id: (
            (table.get_item(Key={'databaseId': database_id, 'assetId': asset_id}).get('Item'), False))
        fileIndexer.delete_file_document = MagicMock(return_value=True)

    def test_the_document_of_the_keys_asset_is_removed(self, fileIndexer):  # noqa: F811
        self._wire(fileIndexer, ROWS)
        response = fileIndexer.permanent_delete_by_layout(BUCKET, 'team1/dbB/asset9/b.glb')
        assert response.operation == 'delete'
        fileIndexer.delete_file_document.assert_called_once_with('dbB', 'asset9', '/b.glb')

    def test_an_asset_of_another_registration_keeps_its_documents(self, fileIndexer):  # noqa: F811
        self._wire(fileIndexer, ROWS)
        response = fileIndexer.permanent_delete_by_layout(BUCKET, 'team1/dbC/asset9/c.glb')
        assert response.operation == 'skip'
        fileIndexer.delete_file_document.assert_not_called()

    @pytest.mark.parametrize("layout", ["{databaseId}/{assetId}", "{assetId}"])
    def test_the_registrations_are_read_once_for_many_keys(self, layout, fileIndexer):  # noqa: F811
        # A bulk permanent delete of keys no asset owns reads the bucket's registrations once per container.
        self._wire(fileIndexer, ROWS)
        buckets = AttributionBucketsTable([{**LAYOUT_REGISTRATION, 'assetLayout': layout}, OTHER_REGISTRATION])
        fileIndexer.s3_asset_buckets_table = buckets
        for index in range(5):
            fileIndexer.permanent_delete_by_layout(BUCKET, f'team1/dbC/gone{index}/c.glb')
        assert len([read for read in buckets.reads if read.get('IndexName') == 'bucketNameGSI']) == 1

    def test_another_layout_is_left_to_the_first_folder_fallback(self, fileIndexer):  # noqa: F811
        self._wire(fileIndexer, ROWS)
        fileIndexer.s3_asset_buckets_table = AttributionBucketsTable(
            [{**LAYOUT_REGISTRATION, 'assetLayout': '{assetId}'}])
        assert fileIndexer.permanent_delete_by_layout(BUCKET, 'team1/asset9/a.glb') is None
