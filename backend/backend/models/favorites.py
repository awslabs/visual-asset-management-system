#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""API models of the favorites routes (#3103, Pydantic v1).

  GET    /favorites                                          the caller's favorites, joined with the asset
  PUT    /database/{databaseId}/assets/{assetId}/favorite    add (idempotent)
  DELETE /database/{databaseId}/assets/{assetId}/favorite    remove (idempotent)

`entityType` is `asset` on every item today. File favorites are reserved (`F#` sort keys) and are not
served, so a request for another entity type is refused.
"""

from typing import Any, Dict, List, Optional

from aws_lambda_powertools.utilities.parser import BaseModel
from pydantic import Field, validator

ENTITY_TYPE_ASSET = "asset"
SUPPORTED_ENTITY_TYPES = (ENTITY_TYPE_ASSET,)
DEFAULT_FAVORITES_PAGE = 100
# One page is read with at most one batch read of asset rows (100 keys).
MAX_FAVORITES_PAGE = 100
MAX_STARTING_TOKEN_LENGTH = 8192


def _parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1"):
            return True
        if lowered in ("false", "0", ""):
            return False
    raise ValueError("value must be true or false")


class ListFavoritesRequestModel(BaseModel, extra="ignore"):
    """Query of GET /favorites."""
    databaseId: Optional[str] = Field(None, min_length=3, max_length=63, regex=r"^[-_a-zA-Z0-9]{3,63}$")
    entityType: str = Field(ENTITY_TYPE_ASSET, max_length=16)
    maxItems: int = Field(DEFAULT_FAVORITES_PAGE, ge=1, le=MAX_FAVORITES_PAGE)
    startingToken: Optional[str] = Field(None, max_length=MAX_STARTING_TOKEN_LENGTH)
    includeMetrics: bool = False

    @validator("entityType")
    def _entity_type_supported(cls, value):
        if value not in SUPPORTED_ENTITY_TYPES:
            raise ValueError("entityType must be asset")
        return value

    @validator("includeMetrics", pre=True)
    def _bool(cls, value):
        return _parse_bool(value)


class FavoriteItemModel(BaseModel, extra="ignore"):
    entityType: str = ENTITY_TYPE_ASSET
    databaseId: str
    assetId: str
    assetName: Optional[str] = None
    addedAt: Optional[str] = None
    # Present only with includeMetrics=true: the asset's metrics map (the same shape as the metrics route).
    metrics: Optional[Dict[str, Any]] = None


class ListFavoritesResponseModel(BaseModel, extra="ignore"):
    Items: List[FavoriteItemModel]
    NextToken: Optional[str] = None


class FavoriteStateResponseModel(BaseModel, extra="ignore"):
    """Answer of PUT and DELETE: the state after the call, and whether this call changed it."""
    databaseId: str
    assetId: str
    entityType: str = ENTITY_TYPE_ASSET
    isFavorite: bool
    changed: bool
    message: str
