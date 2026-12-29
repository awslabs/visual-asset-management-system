#!/usr/bin/env python3
# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
VAMS Indexer and OpenSearch Reindexer Lambda Function

This Lambda function provides reindexing capabilities for VAMS global indexing and OpenSearch indexes.
It can be invoked directly or triggered via CloudFormation custom resources or directly.

Key Features:
- Reindex assets and/or files by "touching" the AssetFileMetadata DynamoDB table
- Uses "touch and delete" pattern: creates then immediately deletes REINDEX_METADATA_RECORD
- DynamoDB Streams automatically trigger OpenSearch indexing on both INSERT and REMOVE events
- Supports both direct Lambda invocation and CloudFormation custom resource events
- Table names resolved via common.resourceNames (SSM with environment variable override for testing)
- Comprehensive error handling and logging
- Batch operations for optimal performance

Configuration Required:
- DynamoDB table names: ASSET_STORAGE_TABLE_NAME, S3_ASSET_BUCKETS_STORAGE_TABLE_NAME,
  ASSET_FILE_METADATA_STORAGE_TABLE_NAME (resolved via SSM with env var override)
- OPENSEARCH_ASSET_INDEX_SSM_PARAM: SSM parameter for asset index name
- OPENSEARCH_FILE_INDEX_SSM_PARAM: SSM parameter for file index name
- OPENSEARCH_ENDPOINT_SSM_PARAM: SSM parameter for OpenSearch endpoint
- OPENSEARCH_TYPE: Type of OpenSearch deployment (serverless or provisioned)

Reindexing Strategy:
- Assets: Creates metadata record with composite key "databaseId:assetId:/" (root path)
- Files: Creates metadata record with composite key "databaseId:assetId:filePath"
- Both operations immediately delete the created records to trigger stream events

File assetId/databaseId Resolution:
- The asset context is resolved from the key first, the same way sqsBucketSync does: the
  assetId is the first path segment beneath the bucket's base prefix, and the databaseId is
  looked up from the asset storage table by (bucketId, assetId) via the BucketIdGSI.
- A key that does not resolve to an active asset (for example a file of an archived asset)
  falls back to the assetid/databaseid S3 object metadata stamped on the file, read with
  one HeadObject.
- Object metadata that names a different asset than the key's first segment, as for a file
  under a folder given as bucketExistingKey, is used only when that asset's active record
  belongs to the bucket and its assetLocation.Key holds the key. The file path is then
  relative to that location.
- Files left without an asset ID or databaseId, or whose metadata names an asset whose
  location does not hold the key, are ignored (skipped), mirroring how sqsBucketSync
  declines to process objects that are not valid asset locations.

Usage:
    Direct Invocation:
    {
        "operation": "both",  # or "assets" or "files"
        "dry_run": false,
        "limit": null  # optional limit for testing
    }
    
    Custom Resource (automatic):
    Triggered by CloudFormation during stack operations
"""

import json
import os
import random
import time
import urllib3
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple, Any
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError
from botocore.config import Config
from common.s3MetadataKeys import (
    ASSET_ID_METADATA_KEY,
    DATABASE_ID_METADATA_KEY,
    decode_metadata,
)
from common.s3 import region_routing_s3_client
from common.dynamoDbMetadataKeys import REINDEX_METADATA_RECORD_KEY
from common.indexing.fileEnumeration import (
    extract_asset_id_from_key,
    is_excluded_s3_key,
    is_folder_marker,
    is_valid_asset_id,
    list_objects_kwargs,
    normalize_base_prefix,
    relative_file_key,
    resolve_live_database_id,
    scan_bucket_registrations,
)
from common.bucketRegistrations import active_registrations, primary_bucket_id, primary_registrations
from common.assetLocations import (
    RESOLVED_FOUND,
    index_ready,
    reset_index_ready_cache,
    layout_of,
    load_bucket_locations,
    names_database,
    parse_layout,
    relative_path_in,
)
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_action

logger = safeLogger(service_name="CrReindexer")


def registrations_to_walk(registrations: List[Dict]) -> Tuple[List[Dict], Dict[str, List[str]]]:
    """(the registration rows a file reindex walks, {location bucketId: every row's bucketId}).

    Retired rows are left out; of the rows for one location (`duplicateOfBucketId`) only the row that
    answers for it is walked, and the map names every active row of that location, the walked row
    first."""
    active = active_registrations([r for r in registrations or [] if r.get('bucketName')])
    walked = primary_registrations(active)
    member_ids: Dict[str, List[str]] = {}
    for row in walked:
        member_ids[primary_bucket_id(row)] = [row.get('bucketId') or '']
    for row in active:
        ids = member_ids.setdefault(primary_bucket_id(row), [])
        if (row.get('bucketId') or '') not in ids:
            ids.append(row.get('bucketId') or '')
    return walked, member_ids

# Initialize AWS clients
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb_client = boto3.client('dynamodb', config=retry_config)
dynamodb_resource = boto3.resource('dynamodb', config=retry_config)
s3_client = region_routing_s3_client()
ssm_client = boto3.client('ssm', config=retry_config)

# HTTP client for CloudFormation responses
http = urllib3.PoolManager()

# Environment Variables - Loaded at module initialization
from common.resourceNames import get_table_name, ResourceKeys

try:
    ASSET_STORAGE_TABLE_NAME = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
except Exception:
    ASSET_STORAGE_TABLE_NAME = ''

try:
    S3_ASSET_BUCKETS_STORAGE_TABLE_NAME = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
except Exception:
    S3_ASSET_BUCKETS_STORAGE_TABLE_NAME = ''

try:
    ASSET_FILE_METADATA_STORAGE_TABLE_NAME = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
except Exception:
    ASSET_FILE_METADATA_STORAGE_TABLE_NAME = ''

OPENSEARCH_ASSET_INDEX_SSM_PARAM = os.environ.get('OPENSEARCH_ASSET_INDEX_SSM_PARAM', '')
OPENSEARCH_FILE_INDEX_SSM_PARAM = os.environ.get('OPENSEARCH_FILE_INDEX_SSM_PARAM', '')
OPENSEARCH_ENDPOINT_SSM_PARAM = os.environ.get('OPENSEARCH_ENDPOINT_SSM_PARAM', '')
OPENSEARCH_TYPE = os.environ.get('OPENSEARCH_TYPE', 'serverless')

# AWS region for OpenSearch authentication
AWS_REGION = os.environ.get('AWS_REGION', 'us-east-1')


class DecimalEncoder(json.JSONEncoder):
    """Helper class to convert Decimal to int/float for JSON serialization"""
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super(DecimalEncoder, self).default(obj)


# Bounded retry for the writes DynamoDB rejects. batch_write_item does not raise on a
# throttle: it returns the rejected writes under UnprocessedItems, and dropping that
# response loses them silently. The bound matters as much as the retry -- this Lambda
# already runs at the 15-minute maximum and walks every asset and every S3 object, so an
# unbounded retry converts silent data loss into a stack-hanging timeout. Four retries
# with exponential backoff plus jitter add at most ~1.5s per 25-item batch, which covers
# the sub-second partition throttles this path provokes; anything left after that is
# reported as a failure rather than retried further.
BATCH_WRITE_MAX_ATTEMPTS = 5
BATCH_WRITE_BACKOFF_BASE_SECONDS = 0.1


def batch_write_with_retry(table_name: str, requests: List[Dict]) -> Tuple[int, List[Dict]]:
    """Write one batch, retrying only the items DynamoDB reports as unprocessed.

    Args:
        table_name: Target table name.
        requests: Up to 25 PutRequest/DeleteRequest entries.

    Returns:
        Tuple of (written_count, still_unprocessed_requests). The caller must treat
        the returned requests as failures -- they were never written.
    """
    pending = list(requests)
    written = 0

    for attempt in range(BATCH_WRITE_MAX_ATTEMPTS):
        if not pending:
            break

        response = dynamodb_client.batch_write_item(RequestItems={table_name: pending})
        unprocessed = (response.get('UnprocessedItems') or {}).get(table_name, [])
        written += len(pending) - len(unprocessed)
        pending = unprocessed

        if not pending:
            break

        if attempt < BATCH_WRITE_MAX_ATTEMPTS - 1:
            wait_time = (BATCH_WRITE_BACKOFF_BASE_SECONDS * (2 ** attempt)) + random.uniform(0, 0.05)
            logger.warning(
                f"DynamoDB returned {len(pending)} unprocessed write(s) for {table_name}; "
                f"retrying in {wait_time:.2f}s (attempt {attempt + 1}/{BATCH_WRITE_MAX_ATTEMPTS})"
            )
            time.sleep(wait_time)

    if pending:
        logger.error(
            f"{len(pending)} write(s) to {table_name} remained unprocessed after "
            f"{BATCH_WRITE_MAX_ATTEMPTS} attempts; reporting them as failures"
        )

    return written, pending


def reindex_composite_key(request: Dict) -> Optional[str]:
    """Return the databaseId:assetId:filePath key a batch-write request addresses."""
    for verb, holder in (('PutRequest', 'Item'), ('DeleteRequest', 'Key')):
        body = request.get(verb)
        if body:
            return (body.get(holder, {}).get('databaseId:assetId:filePath', {}) or {}).get('S')
    return None


class ReindexUtility:
    """
    Utility class for triggering OpenSearch reindexing of VAMS assets and files
    by "touching" the AssetFileMetadata DynamoDB table.
    
    Uses a "touch and delete" pattern where temporary metadata records are created
    and immediately deleted to trigger DynamoDB stream events for reindexing.
    """
    
    def __init__(
        self,
        asset_table_name: str,
        s3_buckets_table_name: str,
        assets_metadata_table_name: str,
        asset_batch_size: int = 25,
        file_batch_size: int = 100,
        memory_batch_size: int = 1000,
        time_remaining_ms: Optional[Callable[[], int]] = None,
        min_remaining_ms: int = 60000
    ):
        """
        Initialize the reindex utility.

        Args:
            asset_table_name: Name of the DynamoDB asset storage table (source)
            s3_buckets_table_name: Name of the DynamoDB S3 buckets table (source)
            assets_metadata_table_name: Name of the AssetsMetadata table (target)
            asset_batch_size: Number of assets to process in each DynamoDB batch (max 25)
            file_batch_size: Number of files to process in each batch
            memory_batch_size: Number of items to load into memory before batch writing
            time_remaining_ms: Callable returning the Lambda's remaining time in
                milliseconds (context.get_remaining_time_in_millis). When omitted no
                time guard is applied.
            min_remaining_ms: Reserve below which the run stops early and reports a
                failure rather than being killed mid-write with no response sent
        """
        self.asset_table_name = asset_table_name
        self.s3_buckets_table_name = s3_buckets_table_name
        self.assets_metadata_table_name = assets_metadata_table_name
        self.asset_batch_size = min(asset_batch_size, 25)  # DynamoDB batch limit
        self.file_batch_size = file_batch_size
        self.memory_batch_size = memory_batch_size
        self.time_remaining_ms = time_remaining_ms
        self.min_remaining_ms = min_remaining_ms

        # Cache of resolved databaseId per (bucketId, assetId) for files missing S3 metadata
        self._asset_db_cache: Dict[str, Optional[str]] = {}
        # Cache of (bucketId, assetLocation.Key) per (databaseId, assetId) named by object metadata
        self._stamped_asset_cache: Dict[Tuple[str, str], Optional[Tuple[str, str]]] = {}

        logger.info(f"ReindexUtility initialized:")
        logger.info(f"  Asset table (source): {asset_table_name}")
        logger.info(f"  S3 buckets table (source): {s3_buckets_table_name}")
        logger.info(f"  AssetsMetadata table (target): {assets_metadata_table_name}")
    
    def out_of_time(self) -> bool:
        """True when too little Lambda time remains to keep going.

        The reindex walks every asset and every S3 object inside a function already
        set to the 15-minute maximum. Being killed mid-run means no CloudFormation
        response is ever sent, so the stack waits on its own timeout with the
        indexes possibly cleared; stopping early lets the caller report an explicit
        failure instead.
        """
        if self.time_remaining_ms is None:
            return False
        try:
            return self.time_remaining_ms() < self.min_remaining_ms
        except Exception as e:
            logger.warning(f"Could not read remaining Lambda time: {e}")
            return False

    def clear_opensearch_indexes(
        self,
        asset_index: str,
        file_index: str,
        endpoint: str
    ) -> Dict:
        """
        Clear all documents from OpenSearch indexes without deleting the indexes.
        
        Args:
            asset_index: Name of the asset index
            file_index: Name of the file index
            endpoint: OpenSearch endpoint URL
            
        Returns:
            dict: Results with deleted document counts
        """
        logger.info("=" * 80)
        logger.info("CLEARING OPENSEARCH INDEXES")
        logger.info("=" * 80)
        
        results = {
            'asset_index': {
                'name': asset_index,
                'deleted_count': 0,
                'success': False
            },
            'file_index': {
                'name': file_index,
                'deleted_count': 0,
                'success': False
            }
        }
        
        try:
            from opensearchpy import OpenSearch, RequestsHttpConnection, AWSV4SignerAuth
            from botocore.session import Session
            
            # Create OpenSearch client with AWS authentication
            host = endpoint.replace('https://', '').replace('http://', '')
            service = 'aoss' if OPENSEARCH_TYPE == 'serverless' else 'es'
            
            # Get AWS credentials from boto3 session
            session = Session()
            credentials = session.get_credentials()
            
            # Use AWSV4SignerAuth for AWS authentication
            awsauth = AWSV4SignerAuth(credentials, AWS_REGION, service)
            
            client = OpenSearch(
                hosts=[{'host': host, 'port': 443}],
                http_auth=awsauth,
                use_ssl=True,
                verify_certs=True,
                connection_class=RequestsHttpConnection,
                pool_maxsize=20,
                timeout=30,
                max_retries=3,
                retry_on_timeout=True
            )
            
            # Determine deletion strategy based on OpenSearch type
            use_search_after = OPENSEARCH_TYPE == 'serverless'
            logger.info(f"Using {'search_after' if use_search_after else 'delete_by_query/scroll'} strategy for {OPENSEARCH_TYPE} OpenSearch")
            
            # Clear asset index
            logger.info(f"Clearing asset index: {asset_index}")
            if client.indices.exists(index=asset_index):
                if use_search_after:
                    # Use search_after for Serverless
                    logger.info(f"Using search_after pagination for: {asset_index}")
                    deleted_count = self._search_after_and_delete_documents(client, asset_index)
                    results['asset_index']['deleted_count'] = deleted_count
                    results['asset_index']['success'] = True
                    logger.info(f"Deleted {deleted_count} documents from {asset_index}")
                else:
                    # Try delete_by_query first for Provisioned
                    try:
                        response = client.delete_by_query(
                            index=asset_index,
                            body={"query": {"match_all": {}}}
                        )
                        results['asset_index']['deleted_count'] = response.get('deleted', 0)
                        results['asset_index']['success'] = True
                        logger.info(f"Deleted {results['asset_index']['deleted_count']} documents from {asset_index}")
                    except Exception as e:
                        if '404' in str(e) or 'NotFoundError' in str(type(e).__name__):
                            # Fallback to scroll if delete_by_query not available
                            logger.info(f"delete_by_query not supported, using scroll for: {asset_index}")
                            deleted_count = self._scroll_and_delete_documents(client, asset_index)
                            results['asset_index']['deleted_count'] = deleted_count
                            results['asset_index']['success'] = True
                            logger.info(f"Deleted {deleted_count} documents from {asset_index}")
                        else:
                            raise
            else:
                logger.warning(f"Asset index {asset_index} does not exist")
            
            # Clear file index
            logger.info(f"Clearing file index: {file_index}")
            if client.indices.exists(index=file_index):
                if use_search_after:
                    # Use search_after for Serverless
                    logger.info(f"Using search_after pagination for: {file_index}")
                    deleted_count = self._search_after_and_delete_documents(client, file_index)
                    results['file_index']['deleted_count'] = deleted_count
                    results['file_index']['success'] = True
                    logger.info(f"Deleted {deleted_count} documents from {file_index}")
                else:
                    # Try delete_by_query first for Provisioned
                    try:
                        response = client.delete_by_query(
                            index=file_index,
                            body={"query": {"match_all": {}}}
                        )
                        results['file_index']['deleted_count'] = response.get('deleted', 0)
                        results['file_index']['success'] = True
                        logger.info(f"Deleted {results['file_index']['deleted_count']} documents from {file_index}")
                    except Exception as e:
                        if '404' in str(e) or 'NotFoundError' in str(type(e).__name__):
                            # Fallback to scroll if delete_by_query not available
                            logger.info(f"delete_by_query not supported, using scroll for: {file_index}")
                            deleted_count = self._scroll_and_delete_documents(client, file_index)
                            results['file_index']['deleted_count'] = deleted_count
                            results['file_index']['success'] = True
                            logger.info(f"Deleted {deleted_count} documents from {file_index}")
                        else:
                            raise
            else:
                logger.warning(f"File index {file_index} does not exist")
            
            logger.info("=" * 80)
            logger.info("INDEX CLEARING COMPLETE")
            logger.info(f"  Asset index: {results['asset_index']['deleted_count']} documents deleted")
            logger.info(f"  File index: {results['file_index']['deleted_count']} documents deleted")
            logger.info("=" * 80)
            
            return results
            
        except Exception as e:
            logger.exception(f"Error clearing OpenSearch indexes: {e}")
            results['error'] = str(e)
            return results
    
    def _search_after_and_delete_documents(self, client, index_name: str) -> int:
        """
        Delete all documents from an index using search_after and bulk delete.
        This is the recommended approach for OpenSearch Serverless.
        
        Args:
            client: OpenSearch client
            index_name: Name of the index to clear
            
        Returns:
            int: Number of documents deleted
        """
        deleted_count = 0
        
        try:
            batch_size = 1000
            search_after = None
            
            while True:
                # Build search query with search_after
                search_body = {
                    "query": {"match_all": {}},
                    "size": batch_size,
                    "sort": [{"_id": "asc"}],  # Sort by _id for consistent pagination
                    "_source": False  # We only need IDs
                }
                
                if search_after:
                    search_body["search_after"] = search_after
                
                # Execute search
                response = client.search(
                    index=index_name,
                    body=search_body
                )
                
                hits = response.get('hits', {}).get('hits', [])
                
                # If no hits, we're done
                if not hits:
                    logger.info(f"No more documents to process in {index_name}")
                    break
                
                # Build bulk delete operations
                bulk_body = []
                for hit in hits:
                    bulk_body.append({
                        "delete": {
                            "_index": index_name,
                            "_id": hit['_id']
                        }
                    })
                
                # Execute bulk delete
                if bulk_body:
                    bulk_response = client.bulk(body=bulk_body)
                    
                    # Count successful deletes
                    for item in bulk_response.get('items', []):
                        if 'delete' in item and item['delete'].get('result') in ['deleted', 'not_found']:
                            deleted_count += 1
                    
                    logger.info(f"Deleted batch of {len(bulk_body)} documents from {index_name} (total: {deleted_count})")
                
                # Get search_after value from last hit for next iteration
                if hits:
                    search_after = hits[-1].get('sort')
                    if not search_after:
                        # If no sort value, we can't continue
                        logger.warning(f"No sort value in response, stopping pagination")
                        break
                else:
                    break
            
            return deleted_count
            
        except Exception as e:
            logger.exception(f"Error in search_after and delete for {index_name}: {e}")
            return deleted_count
    
    def _scroll_and_delete_documents(self, client, index_name: str) -> int:
        """
        Delete all documents from an index using scroll and bulk delete.
        This is used for OpenSearch Provisioned where scroll is supported.
        
        Args:
            client: OpenSearch client
            index_name: Name of the index to clear
            
        Returns:
            int: Number of documents deleted
        """
        deleted_count = 0
        scroll_id = None
        
        try:
            # Use search with scroll to get all document IDs
            scroll_size = 1000
            scroll_time = '2m'
            
            # Initial search
            response = client.search(
                index=index_name,
                scroll=scroll_time,
                size=scroll_size,
                body={
                    "query": {"match_all": {}},
                    "_source": False  # We only need IDs
                }
            )
            
            scroll_id = response.get('_scroll_id')
            hits = response.get('hits', {}).get('hits', [])
            
            while hits:
                # Build bulk delete operations
                bulk_body = []
                for hit in hits:
                    bulk_body.append({
                        "delete": {
                            "_index": index_name,
                            "_id": hit['_id']
                        }
                    })
                
                # Execute bulk delete
                if bulk_body:
                    bulk_response = client.bulk(body=bulk_body)
                    
                    # Count successful deletes
                    for item in bulk_response.get('items', []):
                        if 'delete' in item and item['delete'].get('result') in ['deleted', 'not_found']:
                            deleted_count += 1
                    
                    logger.info(f"Deleted batch of {len(bulk_body)} documents from {index_name} (total: {deleted_count})")
                
                # Get next batch
                if scroll_id:
                    try:
                        response = client.scroll(scroll_id=scroll_id, scroll=scroll_time)
                        scroll_id = response.get('_scroll_id')
                        hits = response.get('hits', {}).get('hits', [])
                        
                        # If no hits returned, we're done
                        if not hits:
                            logger.info(f"No more documents to process in {index_name}")
                            break
                            
                    except Exception as scroll_error:
                        # Scroll may not be fully supported in OpenSearch Serverless
                        # Check if we've processed all documents by attempting a new search
                        logger.info(f"Scroll continuation error: {scroll_error}")
                        
                        # Try one more search to see if there are remaining documents
                        try:
                            verify_response = client.search(
                                index=index_name,
                                size=1,
                                body={"query": {"match_all": {}}, "_source": False}
                            )
                            remaining = verify_response.get('hits', {}).get('total', {}).get('value', 0)
                            if remaining == 0:
                                logger.info(f"Verified all documents deleted from {index_name}")
                                break
                            else:
                                logger.warning(f"Scroll failed but {remaining} documents may remain in {index_name}")
                                break
                        except Exception as verify_error:
                            logger.warning(f"Could not verify remaining documents: {verify_error}")
                            break
                else:
                    break
            
            # Clear scroll context
            if scroll_id:
                try:
                    client.clear_scroll(scroll_id=scroll_id)
                except Exception as e:
                    logger.debug(f"Error clearing scroll context (expected in Serverless): {e}")
            
            return deleted_count
            
        except Exception as e:
            logger.exception(f"Error in scroll and delete for {index_name}: {e}")
            return deleted_count
    
    def reindex_assets(
        self,
        dry_run: bool = False,
        limit: Optional[int] = None
    ) -> Dict:
        """
        Reindex assets by inserting/updating records in AssetsMetadata table.
        
        Args:
            dry_run: If True, don't actually update records
            limit: Optional limit on number of assets to process (for testing)
            
        Returns:
            dict: Results with success_count, failed_count, total_count, errors
        """
        logger.info("=" * 80)
        logger.info("ASSET REINDEXING")
        logger.info("=" * 80)
        
        if dry_run:
            logger.info("DRY RUN MODE - No changes will be made")
        
        results = {
            'success_count': 0,
            'failed_count': 0,
            'total_count': 0,
            'errors': [],
            'start_time': datetime.now(timezone.utc).isoformat(),
            'end_time': None
        }
        
        try:
            # Scan asset table
            logger.info(f"Scanning asset table: {self.asset_table_name}")
            assets = self._scan_asset_table(limit)
            results['total_count'] = len(assets)
            
            logger.info(f"Found {len(assets)} assets to reindex")
            
            if len(assets) == 0:
                logger.warning("No assets found in table")
                results['end_time'] = datetime.now(timezone.utc).isoformat()
                return results
            
            # Process assets in memory batches
            current_timestamp = datetime.now(timezone.utc).isoformat()
            
            for i in range(0, len(assets), self.memory_batch_size):
                if self.out_of_time():
                    remaining = len(assets) - i
                    logger.error(
                        f"Stopping asset reindex with {remaining} asset(s) unprocessed: "
                        "insufficient Lambda time remaining"
                    )
                    results['failed_count'] += remaining
                    results['errors'].append({
                        'error': f"Aborted with {remaining} asset(s) unprocessed",
                        'type': 'timeout_guard'
                    })
                    break

                memory_batch = assets[i:i + self.memory_batch_size]
                batch_num = (i // self.memory_batch_size) + 1
                total_batches = (len(assets) + self.memory_batch_size - 1) // self.memory_batch_size
                
                logger.info(f"Processing memory batch {batch_num}/{total_batches} ({len(memory_batch)} assets)")
                
                if dry_run:
                    results['success_count'] += len(memory_batch)
                    logger.info(f"DRY RUN: Would update {len(memory_batch)} assets")
                else:
                    batch_results = self._update_assets_in_metadata_table(
                        memory_batch,
                        current_timestamp
                    )
                    results['success_count'] += batch_results['success']
                    results['failed_count'] += batch_results['failed']
                    results['errors'].extend(batch_results['errors'])
                
                # Log progress
                if (i + self.memory_batch_size) % 5000 == 0:
                    logger.info(f"Progress: {results['success_count']}/{results['total_count']} assets updated")
            
            results['end_time'] = datetime.now(timezone.utc).isoformat()
            
            logger.info("=" * 80)
            logger.info("ASSET REINDEXING COMPLETE")
            logger.info(f"  Total: {results['total_count']}")
            logger.info(f"  Success: {results['success_count']}")
            logger.info(f"  Failed: {results['failed_count']}")
            logger.info("=" * 80)
            
            return results
            
        except Exception as e:
            logger.exception(f"Error during asset reindexing: {e}")
            results['end_time'] = datetime.now(timezone.utc).isoformat()
            results['errors'].append({'error': str(e), 'type': 'fatal'})
            return results
    
    def reindex_files(
        self,
        dry_run: bool = False,
        limit: Optional[int] = None
    ) -> Dict:
        """
        Reindex files by inserting/updating records in AssetsMetadata table.
        
        Args:
            dry_run: If True, don't actually update records
            limit: Optional limit on number of files to process (for testing)
            
        Returns:
            dict: Results with success_count, failed_count, total_count, errors
        """
        logger.info("=" * 80)
        logger.info("S3 FILE REINDEXING")
        logger.info("=" * 80)
        
        if dry_run:
            logger.info("DRY RUN MODE - No changes will be made")
        
        results = {
            'success_count': 0,
            'failed_count': 0,
            'total_count': 0,
            'buckets_processed': 0,
            'objects_scanned': 0,
            'skipped_no_asset': 0,
            'errors': [],
            'start_time': datetime.now(timezone.utc).isoformat(),
            'end_time': None
        }
        
        try:
            # Get all S3 bucket configurations
            logger.info(f"Scanning S3 buckets table: {self.s3_buckets_table_name}")
            registrations = self._scan_s3_buckets_table()
            # A retired registration (it left the configuration) is not walked: no bucket sync and no
            # grants serve it. Two rows for one location are walked once, as the row that answers for
            # it, and an asset of either row is found (common/bucketRegistrations.py, as
            # fileEnumeration walks them).
            bucket_configs, member_ids = registrations_to_walk(registrations)

            logger.info(f"Found {len(bucket_configs)} bucket configurations to walk "
                        f"({len(registrations)} registration rows)")
            
            if len(bucket_configs) == 0:
                logger.warning("No bucket configurations found")
                results['end_time'] = datetime.now(timezone.utc).isoformat()
                return results
            
            # Process each bucket
            for bucket_config in bucket_configs:
                bucket_name = bucket_config.get('bucketName')
                base_prefix = bucket_config.get('baseAssetsPrefix', '')
                bucket_id = bucket_config.get('bucketId')

                if not bucket_name:
                    logger.warning(f"Skipping invalid bucket config: {bucket_config}")
                    continue

                logger.info(f"Processing bucket: {bucket_name} (prefix: {base_prefix}, bucketId: {bucket_id})")

                bucket_results = self._process_bucket(
                    bucket_name,
                    base_prefix,
                    dry_run,
                    limit - results['total_count'] if limit else None,
                    bucket_id,
                    member_ids.get(primary_bucket_id(bucket_config)),
                    layout_of(bucket_config)
                )
                
                results['success_count'] += bucket_results['success']
                results['failed_count'] += bucket_results['failed']
                results['total_count'] += bucket_results['total']
                results['objects_scanned'] += bucket_results['objects_scanned']
                results['skipped_no_asset'] += bucket_results.get('skipped_no_asset', 0)
                results['errors'].extend(bucket_results['errors'])
                results['buckets_processed'] += 1

                logger.info(f"Bucket {bucket_name} complete: {bucket_results['success']}/{bucket_results['total']} files processed")

                # A bucket aborted by the time guard leaves the remaining buckets
                # unprocessed too; stop rather than starting one that cannot finish.
                if bucket_results.get('aborted'):
                    results['aborted'] = True
                    break

                # Stop if we've reached the limit
                if limit and results['total_count'] >= limit:
                    logger.info(f"Reached limit of {limit} files")
                    break
            
            results['end_time'] = datetime.now(timezone.utc).isoformat()
            
            logger.info("=" * 80)
            logger.info("S3 FILE REINDEXING COMPLETE")
            logger.info(f"  Buckets processed: {results['buckets_processed']}")
            logger.info(f"  Objects scanned: {results['objects_scanned']}")
            logger.info(f"  Valid files processed: {results['total_count']}")
            logger.info(f"  Skipped (no resolvable asset): {results['skipped_no_asset']}")
            logger.info(f"  Success: {results['success_count']}")
            logger.info(f"  Failed: {results['failed_count']}")
            logger.info("=" * 80)
            
            return results
            
        except Exception as e:
            logger.exception(f"Error during S3 file reindexing: {e}")
            results['end_time'] = datetime.now(timezone.utc).isoformat()
            results['errors'].append({'error': str(e), 'type': 'fatal'})
            return results
    
    def _scan_asset_table(self, limit: Optional[int] = None) -> List[Dict]:
        """Scan the asset storage table and return all asset records."""
        table = dynamodb_resource.Table(self.asset_table_name)
        assets = []
        
        try:
            scan_kwargs = {}
            if limit:
                scan_kwargs['Limit'] = limit
            
            response = table.scan(**scan_kwargs)
            assets.extend(response.get('Items', []))
            
            # Paginate if necessary
            while 'LastEvaluatedKey' in response and (not limit or len(assets) < limit):
                scan_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
                response = table.scan(**scan_kwargs)
                assets.extend(response.get('Items', []))
                
                if len(assets) % 1000 == 0:
                    logger.info(f"Scanned {len(assets)} assets...")
            
            # Filter valid assets
            valid_assets = [
                asset for asset in assets
                if asset.get('databaseId') and asset.get('assetId')
            ]
            
            if len(valid_assets) < len(assets):
                logger.warning(f"Filtered out {len(assets) - len(valid_assets)} invalid asset records")
            
            return valid_assets
            
        except ClientError as e:
            logger.error(f"Error scanning asset table: {e}")
            raise
    
    def _scan_s3_buckets_table(self) -> List[Dict]:
        """Scan the S3 buckets table and return all bucket configurations."""
        try:
            return scan_bucket_registrations(dynamodb_resource.Table(self.s3_buckets_table_name))
        except ClientError as e:
            logger.error(f"Error scanning S3 buckets table: {e}")
            raise
    
    
    def _update_assets_in_metadata_table(
        self,
        assets: List[Dict],
        timestamp: str
    ) -> Dict:
        """Touch assets by creating and immediately deleting metadata records.
        
        This triggers DynamoDB streams which will update the OpenSearch index.
        """
        results = {'success': 0, 'failed': 0, 'errors': []}
        
        try:
            # Step 1: Batch CREATE metadata records
            items_to_create = []
            successfully_prepared_assets = []
            
            for asset in assets:
                try:
                    database_id = asset['databaseId']
                    asset_id = asset['assetId']
                    composite_key = f"{database_id}:{asset_id}:/"
                    
                    item = {
                        'metadataKey': {'S': REINDEX_METADATA_RECORD_KEY},
                        'databaseId:assetId:filePath': {'S': composite_key},
                        'metadataValue': {'S': timestamp},
                        'metadataValueType': {'S': 'string'}
                    }
                    items_to_create.append({'PutRequest': {'Item': item}})
                    successfully_prepared_assets.append(asset)
                except Exception as e:
                    results['failed'] += 1
                    logger.warning(f"Error preparing asset {asset.get('assetId')}: {e}")
                    results['errors'].append({
                        'assetId': asset.get('assetId'),
                        'error': str(e)
                    })
            
            # Write in batches of 25
            uncreated_keys = set()
            for i in range(0, len(items_to_create), 25):
                batch = items_to_create[i:i+25]
                try:
                    _, unprocessed = batch_write_with_retry(
                        self.assets_metadata_table_name, batch
                    )
                    for request in unprocessed:
                        uncreated_keys.add(reindex_composite_key(request))
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch create left unprocessed items',
                            'details': reindex_composite_key(request)
                        })
                except Exception as e:
                    logger.exception(f"Error in batch create: {e}")
                    for item in batch:
                        uncreated_keys.add(reindex_composite_key(item))
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch create failed',
                            'details': str(e)
                        })

            # Step 2: Batch DELETE the same records (only for successfully prepared assets).
            # An asset whose touch record was never created is skipped: deleting a
            # non-existent item emits no stream event, so the reindex never happens
            # and must not be counted as a success.
            items_to_delete = []
            for asset in successfully_prepared_assets:
                try:
                    database_id = asset['databaseId']
                    asset_id = asset['assetId']
                    composite_key = f"{database_id}:{asset_id}:/"

                    if composite_key in uncreated_keys:
                        continue

                    items_to_delete.append({
                        'DeleteRequest': {
                            'Key': {
                                'metadataKey': {'S': REINDEX_METADATA_RECORD_KEY},
                                'databaseId:assetId:filePath': {'S': composite_key}
                            }
                        }
                    })
                except Exception as e:
                    logger.warning(f"Error preparing delete for asset {asset.get('assetId')}: {e}")

            # Delete in batches of 25
            for i in range(0, len(items_to_delete), 25):
                batch = items_to_delete[i:i+25]
                try:
                    written, unprocessed = batch_write_with_retry(
                        self.assets_metadata_table_name, batch
                    )
                    # Only genuinely written deletes are successes -- the delete is
                    # what emits the REMOVE stream event the indexer consumes.
                    results['success'] += written
                    for request in unprocessed:
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch delete left unprocessed items',
                            'details': reindex_composite_key(request)
                        })
                except Exception as e:
                    logger.exception(f"Error in batch delete: {e}")
                    for item in batch:
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch delete failed',
                            'details': str(e)
                        })

            return results
            
        except Exception as e:
            logger.error(f"Error in touch and delete: {e}")
            results['failed'] = len(assets) - results['success']
            results['errors'].append({'error': str(e), 'type': 'batch_error'})
            return results
    
    @staticmethod
    def _extract_asset_id_from_key(object_key: str, base_prefix: str) -> Optional[str]:
        """Return the asset ID (first path segment beneath base_prefix), mirroring sqsBucketSync."""
        return extract_asset_id_from_key(object_key, base_prefix)

    @staticmethod
    def _is_valid_asset_id(asset_id: str) -> bool:
        """Validate an asset ID with the common ASSET_ID validator (as sqsBucketSync does)."""
        return is_valid_asset_id(asset_id)

    def _resolve_database_id(self, bucket_id: Optional[str], asset_id: str) -> Optional[str]:
        """Resolve the active databaseId for (bucketId, assetId) via BucketIdGSI; cached, ignores archived."""
        if not bucket_id or not asset_id:
            return None

        cache_key = f"{bucket_id}:{asset_id}"
        if cache_key in self._asset_db_cache:
            return self._asset_db_cache[cache_key]

        database_id = None
        try:
            database_id = resolve_live_database_id(
                dynamodb_resource.Table(self.asset_table_name), bucket_id, asset_id
            )
        except Exception as e:
            logger.warning(f"Error resolving databaseId for asset {asset_id} in bucket {bucket_id}: {e}")

        # Cache hits and misses alike to avoid repeated lookups for the same asset
        self._asset_db_cache[cache_key] = database_id
        return database_id

    def _resolve_in_location(self, bucket_ids: List[str], asset_id: str) -> Optional[str]:
        """The active databaseId of `asset_id` in the first of `bucket_ids` (the rows of one location)
        that holds it, or None."""
        for bucket_id in bucket_ids or [None]:
            database_id = self._resolve_database_id(bucket_id, asset_id)
            if database_id:
                return database_id
        return None

    def _stamped_asset_file_path(
        self,
        bucket_id: Optional[str],
        database_id: Optional[str],
        asset_id: Optional[str],
        object_key: str,
        location_ids: Optional[List[str]] = None
    ) -> Optional[str]:
        """Asset-relative path of object_key under the active asset its metadata names, or None.

        The binding holds only when that asset's record belongs to the bucket registration (`bucket_id`,
        or any of `location_ids`, the rows of its location) and its assetLocation.Key holds the key on
        a path boundary.
        """
        if not database_id or not asset_id:
            return None

        cache_key = (database_id, asset_id)
        if cache_key not in self._stamped_asset_cache:
            location = None
            try:
                table = dynamodb_resource.Table(self.asset_table_name)
                item = table.get_item(Key={'databaseId': database_id, 'assetId': asset_id}).get('Item')
                if item:
                    asset_location = item.get('assetLocation') or {}
                    location_key = asset_location.get('Key', '') if isinstance(asset_location, dict) else ''
                    location = (item.get('bucketId', ''), location_key or '')
            except Exception as e:
                logger.warning(f"Error reading asset {database_id}/{asset_id}: {e}")
            # Cache hits and misses alike to avoid repeated lookups for the same asset
            self._stamped_asset_cache[cache_key] = location

        location = self._stamped_asset_cache[cache_key]
        if not location:
            return None
        asset_bucket_id, location_key = location
        allowed_ids = set(location_ids or []) or ({bucket_id} if bucket_id else set())
        if allowed_ids and asset_bucket_id not in allowed_ids:
            return None

        normalized_base = location_key.lstrip('/')
        normalized_key = object_key.lstrip('/')
        if not normalized_base or not normalized_key.startswith(normalized_base):
            return None
        remainder = normalized_key[len(normalized_base):]
        # Containment: the location is a prefix ending in '/', or the remainder starts at a
        # path boundary. A shared name prefix ("projects/a1" vs "projects/a10/x.glb") is not
        # containment.
        if not (normalized_base.endswith('/') or remainder.startswith('/')):
            return None
        # The path is everything after the location, as relative_path_in gives it, so an empty segment right after
        # the location stays: in the folder A1/, A1//x is the file //x, not A1/x's /x (#2128). After a single-file
        # location the remainder already starts with its '/'.
        path = '/' + remainder if normalized_base.endswith('/') else remainder
        return path if path.strip('/') else None

    def _process_bucket(
        self,
        bucket_name: str,
        base_prefix: str,
        dry_run: bool,
        limit: Optional[int] = None,
        bucket_id: Optional[str] = None,
        member_bucket_ids: Optional[List[str]] = None,
        asset_layout: Optional[str] = None
    ) -> Dict:
        """Process all objects in a bucket and update AssetsMetadata table.

        `member_bucket_ids` are the bucketIds of every row for the walked registration's location (the
        walked row first); an asset of any of them is the location's. None means `bucket_id` alone.
        `asset_layout` is the registration's layout (#1979): on `{databaseId}/{assetId}` the first two folders
        name the asset by its key before the location index is ready."""
        location_ids = [i for i in (member_bucket_ids or [bucket_id]) if i]
        results = {
            'success': 0,
            'failed': 0,
            'total': 0,
            'objects_scanned': 0,
            'skipped_excluded': 0,
            'skipped_no_asset': 0,
            'errors': []
        }

        try:
            # Collect files in memory batches
            files_batch = []
            current_timestamp = datetime.now(timezone.utc).isoformat()

            base_prefix = normalize_base_prefix(base_prefix)
            layout_registration = {'baseAssetsPrefix': base_prefix, 'assetLayout': asset_layout}
            database_layout = names_database(layout_registration)
            # Once the location index is ready, the bucket's index partition is read once and each
            # key is attributed in memory to the asset (live, else archived) whose stored location
            # holds it, with no HeadObject. Before that, the first folder and the stamp decide.
            bucket_locations = None
            if index_ready(self.asset_table_name):
                bucket_locations = load_bucket_locations(
                    dynamodb_resource.Table(self.asset_table_name), bucket_name)
            
            # List all objects in the bucket recursively
            paginator = s3_client.get_paginator('list_objects_v2')
            
            for page in paginator.paginate(**list_objects_kwargs(bucket_name, base_prefix)):
                if self.out_of_time():
                    logger.error(
                        f"Stopping file reindex of {bucket_name} mid-scan: "
                        "insufficient Lambda time remaining"
                    )
                    results['aborted'] = True
                    results['errors'].append({
                        'bucket': bucket_name,
                        'error': 'Aborted mid-scan with objects unprocessed',
                        'type': 'timeout_guard'
                    })
                    break

                objects = page.get('Contents', [])
                results['objects_scanned'] += len(objects)

                for obj in objects:
                    s3_key = obj['Key']
                    if is_folder_marker(s3_key):
                        continue
                    if is_excluded_s3_key(s3_key, base_prefix):
                        results['skipped_excluded'] += 1
                        continue
                    
                    # Stop if we've reached the limit
                    if limit and results['total'] >= limit:
                        break
                    
                    try:
                        if bucket_locations is not None:
                            resolution = bucket_locations.owner(s3_key, include_archived=True)
                            if resolution.status != RESOLVED_FOUND:
                                logger.info(f"Skipping {s3_key}: no asset location holds it ({resolution.status})")
                                results['skipped_no_asset'] += 1
                                continue
                            entry = resolution.entry
                            # The owner is found by bucket name; it must be in the registration being
                            # walked (any row of its location), or a nested registration's files would
                            # be reindexed under the walk of the outer one, as fileEnumeration checks.
                            if entry.bucket_id and location_ids and entry.bucket_id not in location_ids:
                                logger.warning(f"Skipping {s3_key}: held by asset {entry.asset_id} of "
                                               f"registration {entry.bucket_id}, not of {bucket_id}")
                                results['skipped_no_asset'] += 1
                                continue
                            live_database_id = entry.database_id[:-len('#deleted')] \
                                if entry.database_id.endswith('#deleted') else entry.database_id
                            files_batch.append({
                                'databaseId': live_database_id,
                                'assetId': entry.asset_id,
                                'original_asset_id': entry.asset_id,
                                'relative_path': relative_path_in(entry.location, s3_key),
                            })
                            results['total'] += 1
                            if len(files_batch) >= self.memory_batch_size:
                                if dry_run:
                                    results['success'] += len(files_batch)
                                else:
                                    batch_results = self._update_files_in_metadata_table(
                                        files_batch, current_timestamp)
                                    results['success'] += batch_results['success']
                                    results['failed'] += batch_results['failed']
                                    results['errors'].extend(batch_results['errors'])
                                files_batch = []
                            continue

                        # Resolve the asset context from the key first: the assetId is
                        # the first path segment beneath the base prefix and the
                        # databaseId is looked up (and cached) from the asset table, as
                        # sqsBucketSync does. list_objects_v2 does not return user
                        # metadata, so reading the assetid/databaseid object metadata
                        # costs one HeadObject per object; at realistic object counts
                        # that alone exhausts the Lambda's 15-minute ceiling. HeadObject
                        # is issued only when the key does not resolve to an active
                        # asset (for example an archived asset, whose record has moved
                        # to the {databaseId}#deleted partition).
                        # On a {databaseId}/{assetId} registration the key names the asset by its key, read with
                        # its registration and containment checked; the first folder is the database, so it is
                        # never resolved as an asset id here (the stamp below still binds when it is held).
                        if database_layout:
                            parsed = parse_layout(layout_registration, obj['Key'])
                            if parsed and self._is_valid_asset_id(parsed.asset_id):
                                file_path = self._stamped_asset_file_path(
                                    bucket_id, parsed.database_id, parsed.asset_id, obj['Key'], location_ids)
                                if file_path:
                                    files_batch.append({
                                        'databaseId': parsed.database_id,
                                        'assetId': parsed.asset_id,
                                        'original_asset_id': parsed.asset_id,
                                        'relative_path': file_path,
                                    })
                                    results['total'] += 1
                                    if len(files_batch) >= self.memory_batch_size:
                                        if dry_run:
                                            results['success'] += len(files_batch)
                                        else:
                                            batch_results = self._update_files_in_metadata_table(
                                                files_batch, current_timestamp)
                                            results['success'] += batch_results['success']
                                            results['failed'] += batch_results['failed']
                                            results['errors'].extend(batch_results['errors'])
                                        files_batch = []
                                    continue
                        asset_id = None if database_layout else self._extract_asset_id_from_key(obj['Key'],
                                                                                               base_prefix)
                        if asset_id and not self._is_valid_asset_id(asset_id):
                            asset_id = None
                        database_id = self._resolve_in_location(location_ids, asset_id) if asset_id else None
                        file_path = None

                        if not asset_id or not database_id:
                            # Read as text: a non-ASCII asset ID is stored encoded (encode_metadata)
                            metadata = decode_metadata(s3_client.head_object(
                                Bucket=bucket_name,
                                Key=obj['Key']
                            ).get('Metadata', {}))

                            # Try both lowercase and original case for metadata keys
                            stamped_asset_id = metadata.get(ASSET_ID_METADATA_KEY) or metadata.get('assetId')
                            if stamped_asset_id and stamped_asset_id != asset_id:
                                # The metadata names an asset other than the key's first segment,
                                # such as one created with bucketExistingKey. It binds only when
                                # that asset's own location holds the key.
                                stamped_database_id = metadata.get(DATABASE_ID_METADATA_KEY) or metadata.get('databaseId')
                                file_path = self._stamped_asset_file_path(
                                    bucket_id, stamped_database_id, stamped_asset_id, obj['Key'],
                                    location_ids)
                                if not file_path:
                                    logger.info(
                                        f"Skipping {obj['Key']}: object metadata names asset "
                                        f"{stamped_asset_id}, whose location does not hold the key"
                                    )
                                    results['skipped_no_asset'] += 1
                                    continue
                                asset_id = stamped_asset_id
                                database_id = stamped_database_id
                            else:
                                asset_id = asset_id or metadata.get(ASSET_ID_METADATA_KEY) or metadata.get('assetId')
                                database_id = database_id or metadata.get(DATABASE_ID_METADATA_KEY) or metadata.get('databaseId')

                        # Files that don't resolve to a valid asset location are skipped.
                        if not asset_id:
                            logger.info(f"Skipping {obj['Key']}: no valid asset ID derivable from key or object metadata")
                            results['skipped_no_asset'] += 1
                            continue

                        if not database_id:
                            logger.info(f"Skipping {obj['Key']}: asset {asset_id} not found for bucket {bucket_id}")
                            results['skipped_no_asset'] += 1
                            continue

                        if file_path is None:
                            # No path was set from a stored location above (the layout and stamp
                            # branches do that), so before the location index is ready the path is
                            # the key minus the base prefix and the asset id (its first segment).
                            # Once the index is ready the stored location decides the path.
                            file_path = relative_file_key(obj['Key'], base_prefix, asset_id)

                        files_batch.append({
                            'databaseId': database_id,
                            'assetId': asset_id,
                            'original_asset_id': asset_id,
                            'relative_path': file_path
                        })
                        
                        results['total'] += 1
                        
                        # Process batch when it reaches memory_batch_size
                        if len(files_batch) >= self.memory_batch_size:
                            if dry_run:
                                results['success'] += len(files_batch)
                            else:
                                batch_results = self._update_files_in_metadata_table(
                                    files_batch,
                                    current_timestamp
                                )
                                results['success'] += batch_results['success']
                                results['failed'] += batch_results['failed']
                                results['errors'].extend(batch_results['errors'])
                            
                            files_batch = []
                        
                    except Exception as e:
                        results['failed'] += 1
                        error_msg = f"Error processing {obj['Key']}: {str(e)}"
                        logger.warning(error_msg)
                        results['errors'].append({
                            'key': obj['Key'],
                            'error': str(e)
                        })
                
                # Log progress every 1000 objects
                if results['objects_scanned'] % 1000 == 0:
                    logger.info(f"Scanned {results['objects_scanned']} objects in {bucket_name}, processed {results['total']} files")
                
                # Break if we've reached the limit
                if limit and results['total'] >= limit:
                    break
            
            # Process remaining files in batch
            if files_batch:
                if dry_run:
                    results['success'] += len(files_batch)
                else:
                    batch_results = self._update_files_in_metadata_table(
                        files_batch,
                        current_timestamp
                    )
                    results['success'] += batch_results['success']
                    results['failed'] += batch_results['failed']
                    results['errors'].extend(batch_results['errors'])
            
            return results
            
        except Exception as e:
            logger.error(f"Error processing bucket {bucket_name}: {e}")
            results['errors'].append({
                'bucket': bucket_name,
                'error': str(e),
                'type': 'bucket_error'
            })
            return results
    
    def _update_files_in_metadata_table(
        self,
        files: List[Dict],
        timestamp: str
    ) -> Dict:
        """Touch files by creating and immediately deleting metadata records.
        
        This triggers DynamoDB streams which will update the OpenSearch index.
        """
        results = {'success': 0, 'failed': 0, 'errors': []}
        
        try:
            # Step 1: Batch CREATE metadata records
            items_to_create = []
            successfully_prepared_files = []
            
            for file_record in files:
                try:
                    database_id = file_record['databaseId']
                    original_asset_id = file_record['original_asset_id']
                    relative_path = file_record['relative_path']
                    
                    # Construct composite key using the file path
                    composite_key = f"{database_id}:{original_asset_id}:{relative_path}"
                    
                    item = {
                        'metadataKey': {'S': REINDEX_METADATA_RECORD_KEY},
                        'databaseId:assetId:filePath': {'S': composite_key},
                        'metadataValue': {'S': timestamp},
                        'metadataValueType': {'S': 'string'}
                    }
                    items_to_create.append({'PutRequest': {'Item': item}})
                    successfully_prepared_files.append(file_record)
                except Exception as e:
                    results['failed'] += 1
                    logger.warning(f"Error preparing file {file_record.get('relative_path')}: {e}")
                    results['errors'].append({
                        'filePath': file_record.get('relative_path'),
                        'error': str(e)
                    })
            
            # Write in batches of 25
            uncreated_keys = set()
            for i in range(0, len(items_to_create), 25):
                batch = items_to_create[i:i+25]
                try:
                    _, unprocessed = batch_write_with_retry(
                        self.assets_metadata_table_name, batch
                    )
                    for request in unprocessed:
                        uncreated_keys.add(reindex_composite_key(request))
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch create left unprocessed items',
                            'details': reindex_composite_key(request)
                        })
                except Exception as e:
                    logger.exception(f"Error in batch create: {e}")
                    for item in batch:
                        uncreated_keys.add(reindex_composite_key(item))
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch create failed',
                            'details': str(e)
                        })

            # Step 2: Batch DELETE the same records (only for successfully prepared files).
            # A file whose touch record was never created is skipped: deleting a
            # non-existent item emits no stream event, so the reindex never happens
            # and must not be counted as a success.
            items_to_delete = []
            for file_record in successfully_prepared_files:
                try:
                    database_id = file_record['databaseId']
                    original_asset_id = file_record['original_asset_id']
                    relative_path = file_record['relative_path']

                    # Construct composite key using the file path
                    composite_key = f"{database_id}:{original_asset_id}:{relative_path}"

                    if composite_key in uncreated_keys:
                        continue

                    items_to_delete.append({
                        'DeleteRequest': {
                            'Key': {
                                'metadataKey': {'S': REINDEX_METADATA_RECORD_KEY},
                                'databaseId:assetId:filePath': {'S': composite_key}
                            }
                        }
                    })
                except Exception as e:
                    logger.warning(f"Error preparing delete for file {file_record.get('relative_path')}: {e}")

            # Delete in batches of 25
            for i in range(0, len(items_to_delete), 25):
                batch = items_to_delete[i:i+25]
                try:
                    written, unprocessed = batch_write_with_retry(
                        self.assets_metadata_table_name, batch
                    )
                    # Only genuinely written deletes are successes -- the delete is
                    # what emits the REMOVE stream event the indexer consumes.
                    results['success'] += written
                    for request in unprocessed:
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch delete left unprocessed items',
                            'details': reindex_composite_key(request)
                        })
                except Exception as e:
                    logger.exception(f"Error in batch delete: {e}")
                    for item in batch:
                        results['failed'] += 1
                        results['errors'].append({
                            'error': 'Batch delete failed',
                            'details': str(e)
                        })

            return results
            
        except Exception as e:
            logger.error(f"Error in touch and delete: {e}")
            results['failed'] = len(files) - results['success']
            results['errors'].append({'error': str(e), 'type': 'batch_error'})
            return results


class ReindexIncompleteError(Exception):
    """A CloudFormation-driven reindex that did not complete.

    The custom resource runs behind the CDK provider framework, whose onEvent
    wrapper submits SUCCESS to CloudFormation for any invocation that RETURNS,
    and FAILED only when the handler raises. The FAILED response this handler
    PUTs itself would therefore race the framework's SUCCESS, so the raise is
    what makes the failure reach CloudFormation.
    """


def reindex_failure_reasons(results: Dict) -> List[str]:
    """Return one reason per part of a reindex run that did not fully succeed.

    An empty list means every requested step completed. This drives the
    CloudFormation response: reporting SUCCESS after a partial reindex leaves the
    search indexes silently incomplete, and when ClearIndexes ran they were emptied
    first, so the operator has no signal that search no longer matches DynamoDB.
    """
    reasons: List[str] = []

    if 'clear_indexes_error' in results:
        reasons.append(f"index clearing raised: {results['clear_indexes_error']}")

    clear_results = results.get('clear_indexes') or {}
    for index_key in ('asset_index', 'file_index'):
        index_result = clear_results.get(index_key)
        if index_result is not None and not index_result.get('success'):
            reasons.append(f"index clearing did not complete for {index_key}")

    for part in ('assets', 'files'):
        part_results = results.get(part) or {}
        failed_count = part_results.get('failed_count', 0)
        if failed_count:
            reasons.append(f"{failed_count} {part} failed to reindex")
        elif part_results.get('errors'):
            reasons.append(f"{len(part_results['errors'])} error(s) during {part} reindex")

    return reasons


def send_cfn_response(event: Dict, context: Any, status: str, data: Dict = None, physical_resource_id: str = None, reason: str = None):
    """
    Send response to CloudFormation for custom resource.
    
    Args:
        event: CloudFormation event
        context: Lambda context
        status: SUCCESS or FAILED
        data: Optional response data
        physical_resource_id: Optional physical resource ID
        reason: Optional reason for failure
    """
    response_body = {
        'Status': status,
        'Reason': reason or f'See CloudWatch Log Stream: {context.log_stream_name}',
        'PhysicalResourceId': physical_resource_id or context.log_stream_name,
        'StackId': event['StackId'],
        'RequestId': event['RequestId'],
        'LogicalResourceId': event['LogicalResourceId'],
        'Data': data or {}
    }
    
    json_response_body = json.dumps(response_body)
    
    headers = {
        'content-type': '',
        'content-length': str(len(json_response_body))
    }
    
    try:
        response = http.request(
            'PUT',
            event['ResponseURL'],
            body=json_response_body,
            headers=headers
        )
        logger.info(f"CloudFormation response status: {response.status}")
    except Exception as e:
        # An HTTP failure names the request URI in its own message (urllib3 renders
        # "Max retries exceeded with url: ..."), and for the ResponseURL that URI carries
        # the presigned signature. Log the failure type, not the exception text.
        logger.error(f"Failed to send CloudFormation response: {type(e).__name__}")


def _log_reindex(event: Dict, results: Dict, failure_reasons: List[str], operation: str,
                 clear_indexes: bool, dry_run: bool = False) -> None:
    """Record one reindex run: what it reindexed and how many records succeeded."""
    counts = [part.get('success_count') for part in (results.get('assets'), results.get('files'))
              if isinstance(part, dict) and isinstance(part.get('success_count'), int)]
    log_action(event, "searchReindex", outcome="failed" if failure_reasons else "success",
               reason="internal" if failure_reasons else None, item_count=sum(counts) if counts else None,
               details={"operation": operation, "clearIndexes": bool(clear_indexes), "dryRun": bool(dry_run)})


@audited_handler
def lambda_handler(event: Dict, context: Any) -> Dict:
    """
    Lambda handler for reindexing operations.
    
    Supports two invocation modes:
    1. Direct invocation with parameters
    2. CloudFormation custom resource events
    
    Args:
        event: Lambda event
        context: Lambda context
        
    Returns:
        dict: Results of the reindexing operation
    """
    # Check if this is a CloudFormation custom resource event
    is_cfn_event = 'RequestType' in event and 'ResponseURL' in event

    # The custom-resource event carries ResponseURL, a presigned S3 PUT that lets
    # its holder send an arbitrary SUCCESS/FAILED for the in-flight stack
    # operation. Log only the identifying fields, never the event itself: redaction
    # is key-driven and would not mask an interpolated URL.
    if is_cfn_event:
        logger.info(
            "Received CloudFormation custom-resource event",
            extra={
                'requestType': event.get('RequestType'),
                'stackId': event.get('StackId'),
                'logicalResourceId': event.get('LogicalResourceId'),
                'requestId': event.get('RequestId'),
            })
    else:
        logger.info(
            "Received direct invocation",
            extra={
                'operation': event.get('operation', 'both'),
                'dryRun': event.get('dry_run', False),
                'limit': event.get('limit'),
                'clearIndexes': event.get('clear_indexes', False),
            })
    
    try:
        # Validate required table name configuration
        if not all([ASSET_STORAGE_TABLE_NAME, S3_ASSET_BUCKETS_STORAGE_TABLE_NAME, ASSET_FILE_METADATA_STORAGE_TABLE_NAME]):
            error_msg = "Missing required table name configuration"
            logger.error(error_msg)
            logger.error(f"  ASSET_STORAGE_TABLE_NAME: {ASSET_STORAGE_TABLE_NAME}")
            logger.error(f"  S3_ASSET_BUCKETS_STORAGE_TABLE_NAME: {S3_ASSET_BUCKETS_STORAGE_TABLE_NAME}")
            logger.error(f"  ASSET_FILE_METADATA_STORAGE_TABLE_NAME: {ASSET_FILE_METADATA_STORAGE_TABLE_NAME}")
            if is_cfn_event:
                send_cfn_response(event, context, 'FAILED', reason=error_msg)
                raise ReindexIncompleteError(error_msg)
            else:
                return {'statusCode': 500, 'body': json.dumps({'error': error_msg})}
        
        # Log environment configuration
        logger.info("Environment Configuration:")
        logger.info(f"  ASSET_STORAGE_TABLE_NAME: {ASSET_STORAGE_TABLE_NAME}")
        logger.info(f"  S3_ASSET_BUCKETS_STORAGE_TABLE_NAME: {S3_ASSET_BUCKETS_STORAGE_TABLE_NAME}")
        logger.info(f"  ASSET_FILE_METADATA_STORAGE_TABLE_NAME: {ASSET_FILE_METADATA_STORAGE_TABLE_NAME}")
        logger.info(f"  OPENSEARCH_TYPE: {OPENSEARCH_TYPE}")
        logger.info(f"  OPENSEARCH_ASSET_INDEX_SSM_PARAM: {OPENSEARCH_ASSET_INDEX_SSM_PARAM}")
        logger.info(f"  OPENSEARCH_FILE_INDEX_SSM_PARAM: {OPENSEARCH_FILE_INDEX_SSM_PARAM}")
        logger.info(f"  OPENSEARCH_ENDPOINT_SSM_PARAM: {OPENSEARCH_ENDPOINT_SSM_PARAM}")
        
        # Initialize reindex utility
        utility = ReindexUtility(
            asset_table_name=ASSET_STORAGE_TABLE_NAME,
            s3_buckets_table_name=S3_ASSET_BUCKETS_STORAGE_TABLE_NAME,
            assets_metadata_table_name=ASSET_FILE_METADATA_STORAGE_TABLE_NAME,
            time_remaining_ms=getattr(context, 'get_remaining_time_in_millis', None)
        )
        
        # Handle CloudFormation custom resource events
        if is_cfn_event:
            request_type = event['RequestType']
            logger.info(f"CloudFormation {request_type} request")
            
            # Only perform reindexing on Create and Update
            if request_type in ['Create', 'Update']:
                try:
                    # Get operation from properties (default to 'both')
                    properties = event.get('ResourceProperties', {})
                    operation = properties.get('Operation', 'both')
                    clear_indexes = properties.get('ClearIndexes', 'false').lower() == 'true'
                    
                    logger.info(f"Starting reindex operation: {operation}, Clear indexes: {clear_indexes}")
                    
                    results = {}
                    
                    # Clear indexes if requested
                    if clear_indexes:
                        try:
                            # Get index names and endpoint from SSM
                            asset_index = ssm_client.get_parameter(Name=OPENSEARCH_ASSET_INDEX_SSM_PARAM)['Parameter']['Value']
                            file_index = ssm_client.get_parameter(Name=OPENSEARCH_FILE_INDEX_SSM_PARAM)['Parameter']['Value']
                            endpoint = ssm_client.get_parameter(Name=OPENSEARCH_ENDPOINT_SSM_PARAM)['Parameter']['Value']
                            
                            logger.info(f"Clearing indexes - Asset: {asset_index}, File: {file_index}, Endpoint: {endpoint}")
                            
                            clear_results = utility.clear_opensearch_indexes(
                                asset_index=asset_index,
                                file_index=file_index,
                                endpoint=endpoint
                            )
                            results['clear_indexes'] = clear_results
                            
                            if not clear_results.get('asset_index', {}).get('success') or \
                               not clear_results.get('file_index', {}).get('success'):
                                logger.warning("Index clearing completed with issues")
                        except Exception as e:
                            logger.error(f"Error clearing indexes: {e}")
                            results['clear_indexes_error'] = str(e)
                    
                    if operation in ['assets', 'both']:
                        logger.info("Reindexing assets...")
                        asset_results = utility.reindex_assets(dry_run=False)
                        results['assets'] = asset_results
                        
                        if asset_results.get('failed_count', 0) > 0:
                            logger.warning(f"Asset reindexing had {asset_results['failed_count']} failures")
                    
                    if operation in ['files', 'both']:
                        logger.info("Reindexing files...")
                        file_results = utility.reindex_files(dry_run=False)
                        results['files'] = file_results
                        
                        if file_results.get('failed_count', 0) > 0:
                            logger.warning(f"File reindexing had {file_results['failed_count']} failures")
                    
                    # A partial reindex must not report SUCCESS: with ClearIndexes the
                    # indexes were emptied first, so a SUCCESS after partial restore
                    # leaves search silently incomplete with no signal.
                    failure_reasons = reindex_failure_reasons(results)
                    _log_reindex(event, results, failure_reasons, operation, clear_indexes)
                    if failure_reasons:
                        reason = ("Reindexing did not complete: " + "; ".join(failure_reasons))[:1000]
                        logger.error(reason)
                        send_cfn_response(event, context, 'FAILED', reason=reason)
                        raise ReindexIncompleteError(reason)

                    # Send success response
                    send_cfn_response(
                        event,
                        context,
                        'SUCCESS',
                        data={
                            'Message': 'Reindexing completed',
                            'Results': json.dumps(results, cls=DecimalEncoder)
                        }
                    )

                    return {
                        'statusCode': 200,
                        'body': json.dumps({
                            'message': 'Reindexing completed',
                            'results': results
                        }, cls=DecimalEncoder)
                    }


                except ReindexIncompleteError:
                    raise
                except Exception as e:
                    error_msg = f"Reindexing failed: {str(e)}"
                    logger.exception(error_msg)
                    send_cfn_response(event, context, 'FAILED', reason=error_msg)
                    raise ReindexIncompleteError(error_msg) from e
            
            else:  # Delete
                logger.info("Delete request - no action needed")
                send_cfn_response(event, context, 'SUCCESS', data={'Message': 'Delete completed'})
                return {'statusCode': 200, 'body': json.dumps({'message': 'Delete completed'})}
        
        # Handle direct Lambda invocation
        else:
            operation = event.get('operation', 'both')
            dry_run = event.get('dry_run', False)
            limit = event.get('limit')
            clear_indexes = event.get('clear_indexes', False)
            refresh_location_index = event.get('refresh_location_index', False) is True
            if refresh_location_index:
                # The migration writes the location index's completion marker and invokes this function seconds
                # later: a warm container may hold a cached "not ready" answer, which would make the file walk read
                # the v2.6 layout and skip every file of an asset not stored at {assetId}/ (#2388).
                reset_index_ready_cache()

            logger.info(f"Direct invocation - Operation: {operation}, Dry run: {dry_run}, Limit: {limit}, Clear indexes: {clear_indexes}")
            
            results = {}
            
            # Clear indexes if requested
            if clear_indexes:
                try:
                    # Get index names and endpoint from SSM
                    asset_index = ssm_client.get_parameter(Name=OPENSEARCH_ASSET_INDEX_SSM_PARAM)['Parameter']['Value']
                    file_index = ssm_client.get_parameter(Name=OPENSEARCH_FILE_INDEX_SSM_PARAM)['Parameter']['Value']
                    endpoint = ssm_client.get_parameter(Name=OPENSEARCH_ENDPOINT_SSM_PARAM)['Parameter']['Value']
                    
                    logger.info(f"Clearing indexes - Asset: {asset_index}, File: {file_index}, Endpoint: {endpoint}")
                    
                    clear_results = utility.clear_opensearch_indexes(
                        asset_index=asset_index,
                        file_index=file_index,
                        endpoint=endpoint
                    )
                    results['clear_indexes'] = clear_results
                    
                    if not clear_results.get('asset_index', {}).get('success') or \
                       not clear_results.get('file_index', {}).get('success'):
                        logger.warning("Index clearing completed with issues")
                except Exception as e:
                    logger.error(f"Error clearing indexes: {e}")
                    results['clear_indexes_error'] = str(e)
            
            if operation in ['assets', 'both']:
                logger.info("Reindexing assets...")
                asset_results = utility.reindex_assets(dry_run=dry_run, limit=limit)
                results['assets'] = asset_results
            
            if operation in ['files', 'both']:
                logger.info("Reindexing files...")
                file_results = utility.reindex_files(dry_run=dry_run, limit=limit)
                results['files'] = file_results

            failure_reasons = reindex_failure_reasons(results)
            _log_reindex(event, results, failure_reasons, operation, clear_indexes, dry_run)
            if failure_reasons:
                logger.error("Reindexing did not complete: " + "; ".join(failure_reasons))

            body = {
                'message': 'Reindexing completed',
                'failures': failure_reasons,
                'results': results
            }
            if refresh_location_index:
                # What the file walk used: the migration fails its step when this is false
                body['locationIndexUsed'] = index_ready(ASSET_STORAGE_TABLE_NAME)
            return {
                'statusCode': 200,
                'body': json.dumps(body, cls=DecimalEncoder)
            }
    
    except ReindexIncompleteError:
        # Already reported to CloudFormation; re-raised so the provider framework
        # reports FAILED too rather than SUCCESS for a returning invocation.
        raise
    except Exception as e:
        error_msg = f"Unexpected error: {str(e)}"
        logger.exception(error_msg)

        if is_cfn_event:
            send_cfn_response(event, context, 'FAILED', reason=error_msg)
            raise ReindexIncompleteError(error_msg) from e

        return {
            'statusCode': 500,
            'body': json.dumps({'error': error_msg})
        }