"""
Dual indexing models for VAMS OpenSearch - separate file and asset indexes.
Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: Apache-2.0
"""

from common.indexing.valueCopies import ATTRIBUTE_VALUES_FIELD, METADATA_VALUES_FIELD, lowercase_value_copy
from typing import Dict, List, Optional, Any, Union, Literal
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator
from customLogging.logger import safeLogger

logger = safeLogger()

# Index request limits. These records are built from S3/DynamoDB values by the
# indexer Lambdas rather than from an API caller, so the bounds are generous and
# exist to keep a malformed upstream record from reaching OpenSearch.
# S3 caps an object key at 1024 characters.
MAX_S3_KEY_LENGTH = 1024
# S3 bucket names are at most 63 characters.
MAX_BUCKET_NAME_LENGTH = 63
# Free-text bound for indexed strings with no stricter shape.
MAX_INDEX_TEXT_LENGTH = 1024
# Asset descriptions and version comments are longer free text.
MAX_INDEX_DESCRIPTION_LENGTH = 4096
# Maximum tags carried on one indexed record.
MAX_INDEX_TAGS = 1000

######################## Field Name Sanitization ##########################

def _sanitize_field_name(field_name: str) -> str:
    """
    Sanitize field name for OpenSearch compatibility.
    Removes or replaces characters that are not allowed in OpenSearch field names.
    
    OpenSearch field names:
    - Cannot contain spaces
    - Should only contain alphanumeric characters, underscores, and hyphens
    - Cannot start with underscore (reserved for system fields)
    
    Args:
        field_name: The original field name
        
    Returns:
        Sanitized field name safe for OpenSearch
    """
    import re
    
    # Convert to lowercase
    sanitized = field_name.lower()
    
    # Replace spaces with underscores
    sanitized = sanitized.replace(' ', '_')
    
    # Remove any characters that are not alphanumeric, underscore, or hyphen
    sanitized = re.sub(r'[^a-z0-9_\-]', '', sanitized)
    
    # Remove leading underscores (reserved for system fields)
    sanitized = sanitized.lstrip('_')
    
    # If the field name is now empty or starts with a number, prefix with 'field_'
    if not sanitized or sanitized[0].isdigit():
        sanitized = f"field_{sanitized}"
    
    # Limit length to 255 characters (OpenSearch limit)
    if len(sanitized) > 255:
        sanitized = sanitized[:255]
    
    return sanitized

######################## File Index Models ##########################

class FileDocumentModel(BaseModel, extra='allow'):
    """Model for file documents in the file index"""
    
    # Core identification fields
    str_key: str = Field(..., description="Full S3 file path (relative to bucket)")
    str_databaseid: str = Field(..., description="Database ID")
    str_assetid: str = Field(..., description="Asset ID")
    
    # Asset context fields (from asset lookup)
    str_bucketid: Optional[str] = Field(None, description="Bucket ID")
    str_assetname: Optional[str] = Field(None, description="Asset name")
    str_bucketname: Optional[str] = Field(None, description="Bucket name")
    str_bucketprefix: Optional[str] = Field(None, description="Bucket prefix")
    
    # File-specific fields
    str_fileext: Optional[str] = Field(None, description="File extension")
    date_lastmodified: Optional[str] = Field(None, description="Last modified date")
    num_filesize: Optional[int] = Field(None, description="File size in bytes")
    str_etag: Optional[str] = Field(None, description="S3 ETag")
    str_s3_version_id: Optional[str] = Field(None, description="S3 version ID")
    str_previewfilekey: str = Field("", description="S3 key of the associated preview file, empty if none")
    bool_archived: bool = Field(False, description="Archive status (delete marker present)")
    
    # Asset tags inherited from parent asset
    list_tags: Optional[List[str]] = Field(None, description="Asset tags inherited from parent asset")

    # Geo shape derived from metadata (set by indexer; GeoJSON Point or Polygon)
    geo_MD_location: Optional[Dict[str, Any]] = Field(None, description="GeoJSON shape derived from metadata")

    # Record type identifier
    str_rectype: str = Field("file", description="Record type identifier")

    @root_validator(pre=True, allow_reuse=True)
    def set_record_type(cls, values):
        """Stamp the record type on every document so it survives exclude_unset serialization."""
        if isinstance(values, dict):
            values["str_rectype"] = "file"
        return values

    def add_metadata_fields(self, metadata: Dict[str, Any]) -> None:
        """
        Add metadata as a single flat object field.
        All metadata is stored in the MD_ flat_object field without type prefixes.
        Merges with existing metadata if called multiple times.
        """
        if not metadata:
            return
        
        # Get existing metadata if it exists
        existing_metadata = getattr(self, "MD_", {})
        
        # Merge new metadata with existing (new values overwrite existing for same keys)
        if existing_metadata:
            existing_metadata.update(metadata)
            setattr(self, "MD_", existing_metadata)
        else:
            # No existing metadata, set directly
            setattr(self, "MD_", metadata)
        # The lower-cased copy that case-insensitive "contains" search reads (#1302)
        setattr(self, METADATA_VALUES_FIELD, lowercase_value_copy(getattr(self, "MD_", {})))
    
    def add_attribute_fields(self, attributes: Dict[str, Any]) -> None:
        """
        Add attributes as a single flat object field.
        All attributes are stored in the AB_ flat_object field without type prefixes.
        Merges with existing attributes if called multiple times.
        """
        if not attributes:
            return
        
        # Get existing attributes if they exist
        existing_attributes = getattr(self, "AB_", {})
        
        # Merge new attributes with existing (new values overwrite existing for same keys)
        if existing_attributes:
            existing_attributes.update(attributes)
            setattr(self, "AB_", existing_attributes)
        else:
            # No existing attributes, set directly
            setattr(self, "AB_", attributes)
        setattr(self, ATTRIBUTE_VALUES_FIELD, lowercase_value_copy(getattr(self, "AB_", {})))

class FileIndexRequest(BaseModel, extra='ignore'):
    """Request model for file index operations"""
    
    # Primary identifiers
    databaseId: str = Field(..., min_length=1, max_length=MAX_INDEX_TEXT_LENGTH, description="Database ID")
    assetId: str = Field(..., min_length=1, max_length=MAX_INDEX_TEXT_LENGTH, description="Asset ID")
    filePath: str = Field(..., min_length=1, max_length=MAX_S3_KEY_LENGTH, description="File path relative to asset")

    # S3 information
    bucketName: str = Field(..., min_length=1, max_length=MAX_BUCKET_NAME_LENGTH, description="S3 bucket name")
    s3Key: str = Field(..., min_length=1, max_length=MAX_S3_KEY_LENGTH, description="Full S3 key")

    # File metadata
    fileSize: Optional[int] = Field(None, ge=0, description="File size in bytes")
    lastModified: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="Last modified timestamp")
    etag: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="S3 ETag")
    versionId: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="S3 version ID")
    isArchived: bool = Field(False, description="Whether file is archived")

    # Additional metadata
    metadata: Optional[Dict[str, Any]] = Field(None, description="Additional metadata fields")

    # Operation type
    operation: Literal["index", "delete"] = Field(..., description="Operation type: index, delete")

######################## Asset Index Models ##########################

class AssetDocumentModel(BaseModel, extra='allow'):
    """Model for asset documents in the asset index"""
    
    # Core identification fields
    str_databaseid: str = Field(..., description="Database ID")
    str_assetid: str = Field(..., description="Asset ID")
    
    # Asset context fields
    str_bucketid: Optional[str] = Field(None, description="Bucket ID")
    str_assetname: Optional[str] = Field(None, description="Asset name")
    str_bucketname: Optional[str] = Field(None, description="Bucket name")
    str_bucketprefix: Optional[str] = Field(None, description="Bucket prefix")
    
    # Asset-specific fields
    str_assettype: Optional[str] = Field(None, description="Asset type")
    str_description: Optional[str] = Field(None, description="Asset description")
    bool_isdistributable: Optional[bool] = Field(None, description="Distributable flag")
    list_tags: Optional[List[str]] = Field(None, description="Asset tags")
    
    # Version information
    str_asset_version_id: Optional[str] = Field(None, description="Current version ID (with alias if set)")
    date_asset_version_createdate: Optional[str] = Field(None, description="Version creation date")
    str_asset_version_comment: Optional[str] = Field(None, description="Version comment")
    
    # Asset location
    str_assetlocationkey: str = Field("", description="S3 key from asset's assetLocation, empty if none")

    # Preview
    str_previewfilekey: str = Field("", description="S3 key of the asset preview file, empty if none")

    # Relationship flags
    bool_has_asset_children: bool = Field(False, description="Has child assets")
    bool_has_asset_parents: bool = Field(False, description="Has parent assets")
    bool_has_assets_related: bool = Field(False, description="Has related assets")
    
    # Archive status
    bool_archived: bool = Field(False, description="Archive status (#deleted marker)")

    # Geo shape derived from metadata (set by indexer; GeoJSON Point or Polygon)
    geo_MD_location: Optional[Dict[str, Any]] = Field(None, description="GeoJSON shape derived from metadata")

    # Record type identifier
    str_rectype: str = Field("asset", description="Record type identifier")

    @root_validator(pre=True, allow_reuse=True)
    def set_record_type(cls, values):
        """Stamp the record type on every document so it survives exclude_unset serialization."""
        if isinstance(values, dict):
            values["str_rectype"] = "asset"
        return values

    def add_metadata_fields(self, metadata: Dict[str, Any]) -> None:
        """
        Add metadata as a single flat object field.
        All metadata is stored in the MD_ flat_object field without type prefixes.
        Merges with existing metadata if called multiple times.
        """
        if not metadata:
            return
        
        # Get existing metadata if it exists
        existing_metadata = getattr(self, "MD_", {})
        
        # Merge new metadata with existing (new values overwrite existing for same keys)
        if existing_metadata:
            existing_metadata.update(metadata)
            setattr(self, "MD_", existing_metadata)
        else:
            # No existing metadata, set directly
            setattr(self, "MD_", metadata)
        # The lower-cased copy that case-insensitive "contains" search reads (#1302)
        setattr(self, METADATA_VALUES_FIELD, lowercase_value_copy(getattr(self, "MD_", {})))
    
    def add_attribute_fields(self, attributes: Dict[str, Any]) -> None:
        """
        Add attributes as a single flat object field.
        All attributes are stored in the AB_ flat_object field without type prefixes.
        Merges with existing attributes if called multiple times.
        """
        if not attributes:
            return
        
        # Get existing attributes if they exist
        existing_attributes = getattr(self, "AB_", {})
        
        # Merge new attributes with existing (new values overwrite existing for same keys)
        if existing_attributes:
            existing_attributes.update(attributes)
            setattr(self, "AB_", existing_attributes)
        else:
            # No existing attributes, set directly
            setattr(self, "AB_", attributes)

class AssetIndexRequest(BaseModel, extra='ignore'):
    """Request model for asset index operations"""
    
    # Primary identifiers
    databaseId: str = Field(..., min_length=1, max_length=MAX_INDEX_TEXT_LENGTH, description="Database ID")
    assetId: str = Field(..., min_length=1, max_length=MAX_INDEX_TEXT_LENGTH, description="Asset ID")

    # Asset information
    assetName: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="Asset name")
    assetType: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="Asset type")
    description: Optional[str] = Field(None, max_length=MAX_INDEX_DESCRIPTION_LENGTH, description="Asset description")
    isDistributable: Optional[bool] = Field(None, description="Distributable flag")
    tags: Optional[List[str]] = Field(None, max_items=MAX_INDEX_TAGS, description="Asset tags")

    # Bucket information
    bucketId: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="Bucket ID")
    bucketName: Optional[str] = Field(None, max_length=MAX_BUCKET_NAME_LENGTH, description="Bucket name")
    bucketPrefix: Optional[str] = Field(None, max_length=MAX_S3_KEY_LENGTH, description="Bucket prefix")

    # Version information
    currentVersionId: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="Current version ID")
    versionCreatedAt: Optional[str] = Field(None, max_length=MAX_INDEX_TEXT_LENGTH, description="Version creation date")
    versionComment: Optional[str] = Field(None, max_length=MAX_INDEX_DESCRIPTION_LENGTH, description="Version comment")

    # Archive status
    isArchived: bool = Field(False, description="Whether asset is archived")

    # Additional metadata
    metadata: Optional[Dict[str, Any]] = Field(None, description="Additional metadata fields")

    # Operation type
    operation: Literal["index", "delete"] = Field(..., description="Operation type: index, delete")

######################## Common Response Models ##########################

class IndexOperationResponse(BaseModel, extra='ignore'):
    """Response model for index operations"""
    success: bool = Field(..., description="Whether operation was successful")
    message: str = Field(..., description="Operation result message")
    documentId: Optional[str] = Field(None, description="Document ID in index")
    indexName: str = Field(..., description="Target index name")
    operation: str = Field(..., description="Operation performed")

class DualIndexStats(BaseModel, extra='ignore'):
    """Statistics for dual index system"""
    fileIndexCount: int = Field(0, description="Number of documents in file index")
    assetIndexCount: int = Field(0, description="Number of documents in asset index")
    lastUpdated: str = Field(..., description="Last update timestamp")

######################## Index Configuration Models ##########################

class FileIndexMapping(BaseModel, extra='ignore'):
    """OpenSearch mapping configuration for file index"""
    
    @staticmethod
    def get_mapping() -> Dict[str, Any]:
        """Get the OpenSearch mapping for file index"""
        mapping = {
            "mappings": {
                "properties": {
                    # Core identification fields
                    "str_key": {"type": "keyword"},
                    "str_databaseid": {"type": "keyword"},
                    "str_assetid": {"type": "keyword"},
                    
                    # Asset context fields
                    "str_bucketid": {"type": "keyword"},
                    "str_assetname": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "str_bucketname": {"type": "keyword"},
                    "str_bucketprefix": {"type": "keyword"},
                    
                    # File-specific fields
                    "str_fileext": {"type": "keyword"},
                    "date_lastmodified": {"type": "date"},
                    "num_filesize": {"type": "long"},
                    "str_etag": {"type": "keyword"},
                    "str_s3_version_id": {"type": "keyword"},
                    "bool_archived": {"type": "boolean"},
                    
                    # Asset tags inherited from parent asset
                    "list_tags": {"type": "keyword"},
                    
                    # Record type
                    "str_rectype": {"type": "keyword"},
                    
                    # Dynamic templates for metadata fields (MD_ prefix)
                    "MD_str_*": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "MD_num_*": {"type": "double"},
                    "MD_bool_*": {"type": "boolean"},
                    "MD_date_*": {"type": "date"},
                    "MD_list_*": {"type": "keyword"},
                    "MD_gp_*": {"type": "geo_point"},
                    "MD_gs_*": {"type": "text"},
                    
                    # Dynamic templates for attribute fields (AB_ prefix)
                    "AB_str_*": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "AB_num_*": {"type": "double"},
                    "AB_bool_*": {"type": "boolean"},
                    "AB_date_*": {"type": "date"},
                    "AB_list_*": {"type": "keyword"},
                    "AB_gp_*": {"type": "geo_point"},
                    "AB_gs_*": {"type": "text"},

                    # Geo shape derived from metadata (location key or lat/lon/altitude)
                    "geo_MD_location": {"type": "geo_shape"}
                }
            },
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 0,
                "analysis": {
                    "analyzer": {
                        "default": {
                            "type": "standard"
                        }
                    }
                }
            }
        }
        # Usage counters (#3103), the same fields deployschema.ts declares.
        from common.usageMetricsIndex import mapping_properties
        from common.usageMetricsRegistry import ENTITY_FILE
        mapping["mappings"]["properties"].update(mapping_properties(ENTITY_FILE))
        return mapping

class AssetIndexMapping(BaseModel, extra='ignore'):
    """OpenSearch mapping configuration for asset index"""
    
    @staticmethod
    def get_mapping() -> Dict[str, Any]:
        """Get the OpenSearch mapping for asset index"""
        mapping = {
            "mappings": {
                "properties": {
                    # Core identification fields
                    "str_databaseid": {"type": "keyword"},
                    "str_assetid": {"type": "keyword"},
                    
                    # Asset context fields
                    "str_bucketid": {"type": "keyword"},
                    "str_assetname": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "str_bucketname": {"type": "keyword"},
                    "str_bucketprefix": {"type": "keyword"},
                    
                    # Asset-specific fields
                    "str_assettype": {"type": "keyword"},
                    "str_description": {"type": "text"},
                    "bool_isdistributable": {"type": "boolean"},
                    "list_tags": {"type": "keyword"},
                    
                    # Version information
                    "str_asset_version_id": {"type": "keyword"},
                    "date_asset_version_createdate": {"type": "date"},
                    "str_asset_version_comment": {"type": "text"},
                    
                    # Relationship flags
                    "bool_has_asset_children": {"type": "boolean"},
                    "bool_has_asset_parents": {"type": "boolean"},
                    "bool_has_assets_related": {"type": "boolean"},
                    
                    # Archive status
                    "bool_archived": {"type": "boolean"},
                    
                    # Record type
                    "str_rectype": {"type": "keyword"},
                    
                    # Dynamic templates for metadata fields (MD_ prefix)
                    "MD_str_*": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "MD_num_*": {"type": "double"},
                    "MD_bool_*": {"type": "boolean"},
                    "MD_date_*": {"type": "date"},
                    "MD_list_*": {"type": "keyword"},
                    "MD_gp_*": {"type": "geo_point"},
                    "MD_gs_*": {"type": "text"},
                    
                    # Dynamic templates for attribute fields (AB_ prefix)
                    "AB_str_*": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "AB_num_*": {"type": "double"},
                    "AB_bool_*": {"type": "boolean"},
                    "AB_date_*": {"type": "date"},
                    "AB_list_*": {"type": "keyword"},
                    "AB_gp_*": {"type": "geo_point"},
                    "AB_gs_*": {"type": "text"},

                    # Geo shape derived from metadata (location key or lat/lon/altitude)
                    "geo_MD_location": {"type": "geo_shape"}
                }
            },
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 0,
                "analysis": {
                    "analyzer": {
                        "default": {
                            "type": "standard"
                        }
                    }
                }
            }
        }
        # Usage counters (#3103), the same fields deployschema.ts declares.
        from common.usageMetricsIndex import mapping_properties
        from common.usageMetricsRegistry import ENTITY_ASSET
        mapping["mappings"]["properties"].update(mapping_properties(ENTITY_ASSET))
        return mapping
