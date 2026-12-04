# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The metadata of an asset or file as the OpenSearch indexers read it from the metadata table.

The asset and file indexers (``handlers/osSemanticSearch/osAssetIndexer.py``, ``osFileIndexer.py``) turn the
metadata table's records of one asset or file into the flat ``{key: value}`` object they index as ``MD_`` and
derive ``geo_MD_location`` from. A search that has no OpenSearch to read those fields from (natural-language
search on a deployment without OpenSearch, #1738) reads the same records and applies the same rules here, so
a hit's location is the one the indexers would have written.

``normalize_metadata_value`` is a copy of the function both indexers define. The indexers load the table
clients and the OpenSearch client at import, so this module cannot be imported from them (nor they from it)
without widening this change; ``tests/common/test_metadataRecords_drift.py`` fails when either
indexer's copy stops matching this one.
"""

from typing import Any, Dict, Iterable, Optional

from common.dynamoDbMetadataKeys import is_excluded_metadata_record, is_internal_metadata_field
from customLogging.logger import safeLogger

# normalize_metadata_value (copied from the indexers) logs through this name, as they do
logger = safeLogger(service_name="MetadataRecords")

# The metadata table's global secondary index of one asset's or file's records, and its key attribute
METADATA_INDEX_NAME = "DatabaseIdAssetIdFilePathIndex"
METADATA_KEY_ATTRIBUTE = "databaseId:assetId:filePath"


def asset_metadata_key(database_id: str, asset_id: str) -> str:
    """The index key of an asset's own metadata (file path ``/``)."""
    return f"{database_id}:{asset_id}:/"


def file_metadata_key(database_id: str, asset_id: str, file_path: str) -> str:
    """The index key of one file's metadata, with the file path as the file indexer passes it."""
    return f"{database_id}:{asset_id}:{file_path}"


def normalize_metadata_value(value: str, value_type: Optional[str] = None) -> Any:
    """
    Normalize metadata values for OpenSearch indexing with type detection.
    Handles dates, booleans, numbers, and strings with fallback to string.
    
    Args:
        value: The metadata value to normalize (from DynamoDB)
        value_type: Optional type hint from metadataValueType field
        
    Returns:
        Normalized value in the appropriate type, or string if parsing fails
    """
    import re
    
    if not isinstance(value, str):
        return value
    
    # If we have a type hint, try to use it
    if value_type:
        try:
            if value_type == 'boolean' or value_type == 'bool':
                # Handle boolean values
                if value.lower() in ('true', '1', 'yes', 'on'):
                    return True
                elif value.lower() in ('false', '0', 'no', 'off'):
                    return False
                else:
                    return value  # Return as string if not parseable
                    
            elif value_type in ('number', 'integer', 'int'):
                # Try integer first
                try:
                    return int(value)
                except ValueError:
                    # Try float
                    try:
                        return float(value)
                    except ValueError:
                        return value  # Return as string if not parseable
                        
            elif value_type in ('float', 'double'):
                try:
                    return float(value)
                except ValueError:
                    return value  # Return as string if not parseable
                    
            elif value_type in ('date', 'datetime'):
                # Handle datetime - strip microseconds
                datetime_pattern = r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)(Z|[+-]\d{2}:\d{2})'
                match = re.match(datetime_pattern, value)
                if match:
                    base_datetime = match.group(1)
                    timezone = match.group(3)
                    return f"{base_datetime}{timezone}"
                else:
                    return value  # Return as-is if already in correct format
                    
        except Exception as e:
            logger.warning(f"Error parsing metadata value with type hint '{value_type}': {e}")
            # Fall through to auto-detection
    
    # Auto-detection if no type hint or type hint parsing failed
    
    # 1. Try to detect and normalize datetime with microseconds
    datetime_pattern = r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)(Z|[+-]\d{2}:\d{2})'
    match = re.match(datetime_pattern, value)
    if match:
        base_datetime = match.group(1)
        timezone = match.group(3)
        normalized = f"{base_datetime}{timezone}"
        logger.debug("Normalized a datetime metadata value (fractional seconds removed)")
        return normalized
    
    # 2. Try boolean detection
    if value.lower() in ('true', 'false'):
        return value.lower() == 'true'
    
    # 3. Try number detection
    try:
        # Try integer first (no decimal point or scientific notation)
        if '.' not in value and 'e' not in value.lower():
            return int(value)
    except ValueError:
        pass
    
    try:
        # Try float
        return float(value)
    except ValueError:
        pass
    
    # 4. Default: return as string
    return value


def metadata_from_records(items: Iterable[Dict[str, Any]], keep_empty: bool) -> Dict[str, Any]:
    """The flat metadata object of the table records ``items``, as the indexers build it: system and internal
    keys dropped, each value normalized with its type hint. ``keep_empty`` is the file indexer's rule (any
    value that is not None is kept); the asset indexer's rule (False) drops an empty value."""
    metadata: Dict[str, Any] = {}
    for item in items:
        metadata_key = item.get('metadataKey')
        metadata_value = item.get('metadataValue')
        if is_excluded_metadata_record(metadata_key):
            continue
        if metadata_key and is_internal_metadata_field(metadata_key):
            continue
        keep = metadata_value is not None if keep_empty else bool(metadata_value)
        if metadata_key and keep:
            metadata[metadata_key] = normalize_metadata_value(metadata_value, item.get('metadataValueType'))
    return metadata
