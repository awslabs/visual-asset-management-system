# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One database, two buckets, one auxiliary base.

The auxiliary bucket holds the preview and viewer data of every asset bucket under
``{databaseId}/{file key}/``, with no bucket in the key. Two assets of one database that sit in
different buckets and whose locations produce overlapping auxiliary bases would read and delete each
other's auxiliary data. Every path that creates an asset location, or makes one live again, calls
``assert_no_cross_bucket_aux_overlap`` before it writes anything (``tests/common/test_aux_key_writers.py``
lists them and fails when a new location writer does not).

The check reads the location index of every OTHER registered bucket name (assets of one bucket are
guarded by the in-bucket ownership check), keeps the rows of the same database (archived rows included
unless the caller says otherwise), and refuses when a row's auxiliary base overlaps the new one
(``assetLocations.aux_bases_overlap``). The refusal names no other asset; the holder goes to the log.
"""

import re
from typing import Any, List, Optional

from common.assetLocations import (
    ARCHIVED_DATABASE_SUFFIX, LocationTooDeepError, aux_bases_overlap, find_conflicts, index_ready,
)
from customLogging.logger import safeLogger
from models.common import AssetLocationInUseError, VAMSGeneralErrorResponse

logger = safeLogger()

# The Reason of a bucket-sync auto-create refused for this rule (the AutoCreateRefused metric).
SHARED_AUX_REASON = "sharedAuxiliaryData"

# The answer to a bucketExistingKey create (the in-bucket ownership refusal's text, extended).
AUX_OVERLAP_EXISTING_KEY_MESSAGE = ("The specified bucketExistingKey is already in use by another asset of this "
                                    "database in a different bucket.")
# The answer to a create on the location a registration derives, and to an unarchive.
AUX_OVERLAP_MESSAGE = ("This storage location is already in use by another asset of this database in a "
                       "different bucket.")


def other_bucket_names(buckets_table: Any, bucket_name: str) -> List[str]:
    """The distinct S3 bucket names of every registration except `bucket_name`, read from the (small)
    registrations table."""
    names = set()
    scan_kwargs = {'ProjectionExpression': 'bucketName'}
    while True:
        response = buckets_table.scan(**scan_kwargs)
        for row in response.get('Items', []):
            name = row.get('bucketName')
            if name and name != bucket_name:
                names.add(name)
        if 'LastEvaluatedKey' not in response:
            return sorted(names)
        scan_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def assert_no_cross_bucket_aux_overlap(asset_table: Any, buckets_table: Any, asset_table_name: str,
                                       database_id: str, bucket_name: Optional[str], location: Optional[str], *,
                                       include_archived: bool = True,
                                       message: str = AUX_OVERLAP_MESSAGE) -> None:
    """Refuse a location whose auxiliary base overlaps that of an asset of the SAME database in ANOTHER bucket.

    An asset of another database does not collide (its auxiliary keys start with its own database id).
    Before the location index is ready, or for a location it cannot answer for, the check is skipped as
    the in-bucket ownership check is.

    Raises:
        AssetLocationInUseError: with `message`; `owner` names the holder for logs only, and `reason` is
            SHARED_AUX_REASON.
    """
    if not bucket_name or not location or not index_ready(asset_table_name):
        return
    # A requested location with repeated slashes is looked up in its collapsed form, the one its auxiliary base has
    location = re.sub(r"/{2,}", "/", location)
    try:
        for other in other_bucket_names(buckets_table, bucket_name):
            for entry in find_conflicts(asset_table, other, location):
                if entry.database_id.replace(ARCHIVED_DATABASE_SUFFIX, '') != database_id:
                    continue
                if entry.archived and not include_archived:
                    continue
                if not aux_bases_overlap(entry.location, location):
                    continue
                holder = f"{entry.database_id}:{entry.asset_id} at {entry.location} in bucket {other}"
                logger.warning(f"Location {location} overlaps asset {holder} of the same database in another "
                               "bucket (shared auxiliary data)")
                raise AssetLocationInUseError(message, owner=holder, reason=SHARED_AUX_REASON)
    except VAMSGeneralErrorResponse:
        raise
    except (LocationTooDeepError, RuntimeError) as e:
        logger.warning(f"Location {location} cannot be checked against the other buckets of the database ({e})")
    except Exception as e:
        logger.exception(f"Error validating the location against the database's other buckets: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")
