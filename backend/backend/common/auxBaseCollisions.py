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
guarded by the in-bucket ownership check) with ``assetLocations.first_aux_overlap``: the rows at the new
location and above it, and every row under it, so a row of another database, or an archived row the
caller does not count, never hides one that it does. It refuses when a row of the same database overlaps
(``assetLocations.aux_bases_overlap``). The refusal names no other asset; the holder goes to the log.

Archived holders. A create counts an archived asset of the same database: it keeps its auxiliary data and
can be unarchived. The API unarchive and bucket sync's restore count only live holders: two overlapping
archived assets can only come from data written before this check, which the upgrade's
``auxBaseCollisionsReport`` step lists; counting archived holders there would keep both of such a pair
archived for good, while once one is live, an unarchive of the other is refused. The asset being
unarchived is never its own holder: its row is in its own bucket, which is not read, and it is archived.

Cost. For each other bucket name: one exact index query per candidate location (about two per folder
level of the new location), and the walk under it, which is one query when its first
``AUX_OVERLAP_PAGE_SIZE`` rows settle it and at most ``AUX_OVERLAP_MAX_PAGES`` queries.
"""

from typing import Any, Callable, List, Optional

from common.assetLocations import (
    ARCHIVED_DATABASE_SUFFIX, LocationEntry, LocationTooDeepError, first_aux_overlap, index_ready,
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


def _holder_of(database_id: str, include_archived: bool) -> Callable[[LocationEntry], bool]:
    """Whether an index row is a holder: a row of `database_id`, live, or archived when `include_archived`."""
    def holder(entry: LocationEntry) -> bool:
        if entry.database_id.replace(ARCHIVED_DATABASE_SUFFIX, '') != database_id:
            return False
        return include_archived or not entry.archived
    return holder


def assert_no_cross_bucket_aux_overlap(asset_table: Any, buckets_table: Any, asset_table_name: str,
                                       database_id: str, bucket_name: Optional[str], location: Optional[str], *,
                                       include_archived: bool = True,
                                       message: str = AUX_OVERLAP_MESSAGE) -> None:
    """Refuse a location whose auxiliary base overlaps that of an asset of the SAME database in ANOTHER bucket.

    An asset of another database does not collide (its auxiliary keys start with its own database id).
    `include_archived` is True on a create and False on an unarchive or a restore (module docstring).
    Before the location index is ready, or for a location it cannot answer for (more candidate locations
    than it checks, or a walk past its page limit), the check is skipped with a warning.

    Raises:
        AssetLocationInUseError: with `message`; `owner` names the holder for logs only, and `reason` is
            SHARED_AUX_REASON.
    """
    if not bucket_name or not location or not index_ready(asset_table_name):
        return
    holder_of_database = _holder_of(database_id, include_archived)
    try:
        for other in other_bucket_names(buckets_table, bucket_name):
            entry = first_aux_overlap(asset_table, other, location, holder_of_database)
            if entry is None:
                continue
            holder = f"{entry.database_id}:{entry.asset_id} at {entry.location} in bucket {other}"
            logger.warning(f"Location {location} overlaps asset {holder} of the same database in another "
                           "bucket (shared auxiliary data)")
            raise AssetLocationInUseError(message, owner=holder, reason=SHARED_AUX_REASON)
    except VAMSGeneralErrorResponse:
        raise
    except (LocationTooDeepError, RuntimeError) as e:
        # shortcut: past AUX_OVERLAP_MAX_PAGES pages of rows under the location in one other bucket with no
        # holder among them (5,000 rows), the check is skipped; refuse there, or read the database's own rows
        # instead, if deployments hold that many assets under one location of another bucket.
        logger.warning(f"Location {location} cannot be checked against the other buckets of the database ({e})")
    except Exception as e:
        logger.exception(f"Error validating the location against the database's other buckets: {e}")
        raise VAMSGeneralErrorResponse("Error validating S3 location")
