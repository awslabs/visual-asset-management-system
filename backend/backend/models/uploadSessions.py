# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request models of the resumable upload session API (handlers/assets/uploadSessionService.py, #1528).

Pydantic v1 only (backend Rule 1). Every model ignores unknown fields. The bounds here are the hard
caps of the API; the defaults a client is told to use are in common/uploadSessions.py.
"""

import re
from typing import Dict, List, Optional

from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from pydantic import Field

from common.uploadSessions import (
    BATCH_COMPLETE_CAP,
    CHECKSUM_ALGORITHMS,
    CLIENT_FILE_ID_REGEX,
    COMPLETION_MODES,
    FILE_ID_REGEX,
    FILE_LIST_PAGE_CAP,
    FILES_PER_URL_CALL_CAP,
    REGISTER_FILES_CAP,
    S3_MAX_OBJECT_BYTES,
    S3_MAX_PARTS,
    S3_MAX_PART_BYTES,
    S3_MIN_PART_BYTES,
    SESSION_LIST_PAGE_CAP,
    SESSION_STATES,
    URLS_PER_CALL_CAP,
)
from common.validators import trim_name
from models.assetsV3 import (
    MAX_FREE_TEXT_LENGTH,
    MAX_PAGINATION_TOKEN_LENGTH,
    MAX_S3_KEY_LENGTH,
    validate_asset_file_path,
    validate_asset_identifiers,
)

# Identifier shapes of the optional correlation fields.
_REQUEST_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_GROUP_ID_REGEX = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class CreateUploadSessionRequestModel(BaseModel, extra="ignore"):
    """POST /uploads/sessions"""

    assetId: str = Field(min_length=1, max_length=256)
    databaseId: str = Field(min_length=4, max_length=256)
    completionMode: str = "autoMove"
    partSizeBytes: Optional[int] = Field(None, ge=S3_MIN_PART_BYTES, le=S3_MAX_PART_BYTES)
    checksumAlgorithm: Optional[str] = None
    groupId: Optional[str] = Field(None, max_length=128)
    clientRequestId: Optional[str] = Field(None, max_length=64)

    _trim_ids = validator("assetId", "databaseId", pre=True, allow_reuse=True)(trim_name)

    @validator("completionMode")
    def _mode(cls, value):
        if value not in COMPLETION_MODES:
            raise ValueError("completionMode must be autoMove or holdUntilComplete")
        return value

    @validator("checksumAlgorithm")
    def _checksum(cls, value):
        if value in (None, "", "none"):
            return None
        if value not in CHECKSUM_ALGORITHMS:
            raise ValueError("checksumAlgorithm must be CRC32C or SHA-256")
        return value

    @validator("groupId")
    def _group(cls, value):
        if value is not None and not _GROUP_ID_REGEX.match(value):
            raise ValueError("groupId contains characters that are not allowed")
        return value

    @validator("clientRequestId")
    def _request_id(cls, value):
        if value is not None and not _REQUEST_ID_REGEX.match(value):
            raise ValueError("clientRequestId must be 1-64 letters, digits, hyphens or underscores")
        return value

    @root_validator(skip_on_failure=True)
    def _identifiers(cls, values):
        return validate_asset_identifiers(values)


class SessionFileModel(BaseModel, extra="ignore"):
    """One file of a register call."""

    relativeKey: str = Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)
    sizeBytes: int = Field(ge=0, le=S3_MAX_OBJECT_BYTES)
    contentType: Optional[str] = Field(None, max_length=MAX_FREE_TEXT_LENGTH)
    clientFileId: Optional[str] = Field(None, max_length=64)

    @validator("relativeKey")
    def _key(cls, value):
        return validate_asset_file_path("relativeKey", value, new_object=True, file_only=True)

    @validator("clientFileId")
    def _client_file_id(cls, value):
        if value is not None and not CLIENT_FILE_ID_REGEX.match(value):
            raise ValueError("clientFileId must be 1-64 letters, digits, hyphens or underscores")
        return value


class RegisterFilesRequestModel(BaseModel, extra="ignore"):
    """POST /uploads/sessions/{uploadId}/files"""

    files: List[SessionFileModel] = Field(..., min_items=1, max_items=REGISTER_FILES_CAP)


def _check_file_id(value: str) -> str:
    if not FILE_ID_REGEX.match(value or ""):
        raise ValueError("fileId is invalid")
    return value


def _check_part_checksums(value):
    """Part number -> base64 checksum. Only the shape is checked here; the length and form of each value
    depend on the session's algorithm and are checked by the handler."""
    if value is None:
        return value
    if len(value) > URLS_PER_CALL_CAP:
        raise ValueError("Too many part checksums")
    for number, checksum in value.items():
        if number < 1 or number > S3_MAX_PARTS:
            raise ValueError("partChecksums keys must be part numbers between 1 and 10000")
        if not isinstance(checksum, str) or not checksum or len(checksum) > 64:
            raise ValueError("partChecksums values must be base64 checksums")
    return value


class PartUrlsRequestModel(BaseModel, extra="ignore"):
    """POST /uploads/sessions/{uploadId}/files/{fileId}/parts/urls: exactly one selection mode."""

    partNumbers: Optional[List[int]] = Field(None, min_items=1, max_items=URLS_PER_CALL_CAP)
    fromPart: Optional[int] = Field(None, ge=1, le=S3_MAX_PARTS)
    count: Optional[int] = Field(None, ge=1, le=URLS_PER_CALL_CAP)
    missing: Optional[bool] = None
    nextToken: Optional[str] = Field(None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    # Checksum sessions only: part number (as a string key) -> the base64 checksum of that part's bytes.
    partChecksums: Optional[Dict[int, str]] = None

    _checksums = validator("partChecksums", allow_reuse=True)(_check_part_checksums)

    @validator("partNumbers", each_item=True)
    def _part_number(cls, value):
        if value < 1 or value > S3_MAX_PARTS:
            raise ValueError("partNumbers must be between 1 and 10000")
        return value

    @root_validator(skip_on_failure=True)
    def _one_mode(cls, values):
        modes = [bool(values.get("partNumbers")), values.get("fromPart") is not None,
                 values.get("missing") is True]
        if sum(modes) != 1:
            raise ValueError("Send exactly one of partNumbers, fromPart with count, or missing")
        if values.get("count") is not None and values.get("fromPart") is None and values.get("missing") is not True:
            raise ValueError("count goes with fromPart or missing")
        return values


class FilePartsRequestModel(BaseModel, extra="ignore"):
    fileId: str
    # Exactly one of partNumbers or missing: missing asks for the parts S3 lacks (first
    # MULTI_MISSING_PARTS_PER_FILE of them).
    partNumbers: Optional[List[int]] = Field(None, min_items=1, max_items=URLS_PER_CALL_CAP)
    missing: Optional[bool] = None
    # missing mode: the token an earlier answer for this file returned when it was cut short
    nextToken: Optional[str] = Field(None, max_length=MAX_PAGINATION_TOKEN_LENGTH)
    partChecksums: Optional[Dict[int, str]] = None

    _file_id = validator("fileId", allow_reuse=True)(_check_file_id)
    _checksums = validator("partChecksums", allow_reuse=True)(_check_part_checksums)

    @validator("partNumbers", each_item=True)
    def _part_number(cls, value):
        if value < 1 or value > S3_MAX_PARTS:
            raise ValueError("partNumbers must be between 1 and 10000")
        return value

    @root_validator(skip_on_failure=True)
    def _one_mode(cls, values):
        if bool(values.get("partNumbers")) == (values.get("missing") is True):
            raise ValueError("Send exactly one of partNumbers or missing for each file")
        return values


class MultiFilePartUrlsRequestModel(BaseModel, extra="ignore"):
    """POST /uploads/sessions/{uploadId}/parts/urls: the part numbers of several (small) files."""

    files: List[FilePartsRequestModel] = Field(..., min_items=1, max_items=FILES_PER_URL_CALL_CAP)

    @root_validator(skip_on_failure=True)
    def _total(cls, values):
        total = sum(len(entry.partNumbers or []) for entry in values.get("files", []))
        if total > URLS_PER_CALL_CAP:
            raise ValueError("Too many part numbers in one request")
        ids = [entry.fileId for entry in values.get("files", [])]
        if len(ids) != len(set(ids)):
            raise ValueError("A file may appear once per request")
        return values


class BatchFileCompleteRequestModel(BaseModel, extra="ignore"):
    """POST /uploads/sessions/{uploadId}/files/complete"""

    fileIds: List[str] = Field(..., min_items=1, max_items=BATCH_COMPLETE_CAP)

    @validator("fileIds", each_item=True)
    def _file_ids(cls, value):
        return _check_file_id(value)


class CompleteSessionRequestModel(BaseModel, extra="ignore"):
    """POST /uploads/sessions/{uploadId}/complete"""

    skipFailed: bool = False


class ListSessionsQueryModel(BaseModel, extra="ignore"):
    """GET /uploads/sessions"""

    status: Optional[str] = None
    databaseId: Optional[str] = Field(None, min_length=4, max_length=256)
    assetId: Optional[str] = Field(None, min_length=1, max_length=256)
    pageSize: int = Field(50, ge=1, le=SESSION_LIST_PAGE_CAP)
    nextToken: Optional[str] = Field(None, max_length=MAX_PAGINATION_TOKEN_LENGTH)

    @validator("status")
    def _status(cls, value):
        if value is not None and value not in SESSION_STATES:
            raise ValueError("status is invalid")
        return value

    @root_validator(skip_on_failure=True)
    def _identifiers(cls, values):
        return validate_asset_identifiers(values)


class ListSessionFilesQueryModel(BaseModel, extra="ignore"):
    """GET /uploads/sessions/{uploadId}/files"""

    state: Optional[str] = None
    pageSize: int = Field(200, ge=1, le=FILE_LIST_PAGE_CAP)
    nextToken: Optional[str] = Field(None, max_length=MAX_PAGINATION_TOKEN_LENGTH)

    @validator("state")
    def _state(cls, value):
        from common.uploadSessions import FILE_STATES

        if value is not None and value not in FILE_STATES:
            raise ValueError("state is invalid")
        return value
