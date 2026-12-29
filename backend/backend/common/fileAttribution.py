# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Which asset an S3 object belongs to, for every consumer of an S3 record.

Rule: a file belongs to the asset whose stored location (``assetLocation.Key``) contains it, in the
same bucket. ``attribute_object`` answers it in this order:

1. The record's ``vamsBinding``, the answer bucket sync forwards on the file-indexer topic and on the
   ``asset.file.uploaded`` event. It is accepted only when its ``bucketId`` is a registration of the
   event's bucket, the asset row exists (strongly consistent read) in that registration, and the row's
   stored location contains the key. A binding that fails a check is logged and not used.
2. The location index (``assetLocations.resolve_owner``, archived rows included): the deepest stored
   location that holds the key decides, live or archived. Without ``include_archived`` an archived
   deepest owner attributes nothing, so a file of an archived asset nested in a live asset's location is
   never the live asset's. A hit is used at any time; a miss is final only once ``index_ready()`` is
   True. A key the index cannot answer for (more candidate locations than it resolves, or a lookup that
   does not finish within its page limit) goes on to step 3, as before the index.
3. Before the index is ready: the stamp metadata (``databaseid``/``assetid``) the caller read from the
   object, then the first folder under a registered prefix (``assetIdGSI``), each accepted only when
   the asset row's registration is in the event's bucket and its stored location contains the key. On a
   ``{databaseId}/{assetId}`` registration the first two folders name the asset, which is read by its key. A
   stamped file outside its asset's location, or in another bucket, is not attributed to that asset.

Two live assets on one location, or two databases with the asset id of the first folder, attribute
nothing and are logged at ERROR. The stamp's change source (``vams-changesource``) never decides
attribution; consumers that read it keep reading it themselves.

The module builds no AWS client: callers pass their asset table and bucket registration table handles
(boto3 ``Table`` resources). Registrations are cached per container for
REGISTRATION_CACHE_TTL_SECONDS.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from boto3.dynamodb.conditions import Key
from common.bucketRegistrations import (
    active_registrations, primary_registrations, registered_prefixes, same_registration,
)
from common.s3PathPatterns import is_system_key_in_bucket
from common.assetLocations import (
    ARCHIVED_DATABASE_SUFFIX,
    LOOKUP_POOL_SIZE,
    RESOLVED_AMBIGUOUS,
    RESOLVED_FOUND,
    RESOLVED_TOO_DEEP,
    NestedLocations,
    Resolution,
    derive_location,
    index_ready,
    names_database,
    nested_locations_in_index,
    nested_locations_of,
    normalize_base_prefix,
    normalize_location,
    parse_layout,
    relative_path_in,
    resolve_owner,
)
from common.s3MetadataKeys import ASSET_ID_METADATA_KEY, DATABASE_ID_METADATA_KEY, decode_metadata
from customLogging.logger import safeLogger

logger = safeLogger()

VAMS_BINDING_FIELD = "vamsBinding"

# How an attribution was decided. Bucket sync writes the first two into `vamsBinding.resolvedBy`.
RESOLVED_BY_FAST_PATH = "fastPath"
RESOLVED_BY_LOCATION_INDEX = "locationIndex"
RESOLVED_BY_BINDING = "binding"
RESOLVED_BY_STAMP = "stamp"
RESOLVED_BY_FIRST_FOLDER = "firstFolder"
# Bucket sync: an object listed when its folder was imported, attributed to the importing asset.
RESOLVED_BY_IMPORT = "import"

ATTRIBUTED = "attributed"
NOT_ATTRIBUTED = "notAttributed"
AMBIGUOUS = "ambiguous"

REGISTRATION_CACHE_TTL_SECONDS = 300


class FileAttribution(NamedTuple):
    """The answer of `attribute_object`. `database_id` is the live id, also for an archived asset;
    `asset_row` is the row as read (from `{databaseId}#deleted` when `archived`)."""
    status: str
    database_id: str = ''
    asset_id: str = ''
    bucket_id: str = ''
    relative_path: str = ''
    resolved_by: str = ''
    location: str = ''
    asset_row: Optional[Dict[str, Any]] = None
    archived: bool = False

    @property
    def attributed(self) -> bool:
        return self.status == ATTRIBUTED


NOT_ATTRIBUTED_RESULT = FileAttribution(NOT_ATTRIBUTED)
AMBIGUOUS_RESULT = FileAttribution(AMBIGUOUS)


class RegistrationUnavailableError(RuntimeError):
    """A bucket registration could not be read (throttling, a timeout, access denied). The record can
    be attributed once the read succeeds, so callers retry it rather than treat it as unattributed."""


def live_database_id(database_id: Optional[str]) -> str:
    """A database id without the archived-partition suffix."""
    database_id = database_id or ''
    if database_id.endswith(ARCHIVED_DATABASE_SUFFIX):
        return database_id[:-len(ARCHIVED_DATABASE_SUFFIX)]
    return database_id


def binding_of(record: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The record's `vamsBinding` when it names a database, an asset and a bucket registration."""
    binding = (record or {}).get(VAMS_BINDING_FIELD)
    if not isinstance(binding, dict):
        return None
    if not all(isinstance(binding.get(f), str) and binding.get(f) for f in ('databaseId', 'assetId', 'bucketId')):
        return None
    return binding


#######################
# Registrations
#######################

_registration_cache: Dict[Tuple[str, str], Tuple[float, List[Dict[str, Any]]]] = {}
_registration_cache_lock = threading.Lock()


def clear_registration_cache() -> None:
    """Forget the cached bucket registrations in this container (tests)."""
    with _registration_cache_lock:
        _registration_cache.clear()


def _query_all(table, **query_kwargs) -> List[Dict[str, Any]]:
    """Every item of a query, paged on the presence of LastEvaluatedKey."""
    items: List[Dict[str, Any]] = []
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get('Items', []))
        if 'LastEvaluatedKey' not in response:
            return items
        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']


def _cached_registrations(buckets_table, cache_key: Tuple[str, str], load: Callable[[], List[Dict[str, Any]]]
                          ) -> List[Dict[str, Any]]:
    now = time.monotonic()
    with _registration_cache_lock:
        cached = _registration_cache.get(cache_key)
    if cached is not None and now - cached[0] < REGISTRATION_CACHE_TTL_SECONDS:
        return cached[1]
    rows = load()
    with _registration_cache_lock:
        _registration_cache[cache_key] = (now, rows)
    return rows


def registrations_of_bucket_id(buckets_table, bucket_id: str) -> List[Dict[str, Any]]:
    """The registration rows with this `bucketId` (one in a consistent table)."""
    if not bucket_id:
        return []
    return _cached_registrations(buckets_table, ('id', bucket_id), lambda: _query_all(
        buckets_table, KeyConditionExpression=Key('bucketId').eq(bucket_id)))


def registrations_of_bucket(buckets_table, bucket_name: str) -> List[Dict[str, Any]]:
    """Every registration row of one S3 bucket (`bucketNameGSI`), whatever its prefix."""
    if not bucket_name:
        return []
    return _cached_registrations(buckets_table, ('name', bucket_name), lambda: _query_all(
        buckets_table, IndexName='bucketNameGSI', KeyConditionExpression=Key('bucketName').eq(bucket_name)))


def read_prefixes_registrations(buckets_table, bucket_name: str) -> List[Dict[str, Any]]:
    """The registration rows `is_system_object` reads the bucket's prefixes from (a seam for tests)."""
    return registrations_of_bucket(buckets_table, bucket_name)


def is_system_object(buckets_table, bucket_name: str, s3_key: str) -> bool:
    """Whether a key of `bucket_name` is VAMS system data (`s3PathPatterns.is_system_key`), for a consumer of
    a forwarded S3 record that does not carry the prefix of the registration it came from: the key is tested
    against each registered prefix of the bucket. When the registrations cannot be read the key is tested as
    a bucket-root key (a key whose first segment is reserved is still system data); the key's owner is
    resolved separately, and no asset location holds a system folder."""
    try:
        prefixes = registered_prefixes(bucket_name, read_prefixes_registrations(buckets_table, bucket_name))
    except Exception as error:
        logger.warning(f"Could not read the registrations of bucket {bucket_name} to classify {s3_key}: {error}")
        prefixes = []
    return is_system_key_in_bucket(s3_key, prefixes)


def registration_in_bucket(buckets_table, bucket_id: str, bucket_name: str,
                           get_registration: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None
                           ) -> Optional[Dict[str, Any]]:
    """The registration `bucket_id` when it is one of `bucket_name`'s, else None. `get_registration`
    replaces the registration read (a caller's own cached lookup by `bucketId`)."""
    if not bucket_id:
        return None
    for registration in read_registrations(buckets_table, bucket_id, get_registration):
        if registration.get('bucketName') == bucket_name:
            return registration
    return None


def read_registrations(buckets_table, bucket_id: str,
                       get_registration: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None
                       ) -> List[Dict[str, Any]]:
    """The registration rows of `bucket_id` ([] when none exists). A read that fails raises
    RegistrationUnavailableError."""
    if not bucket_id:
        return []
    try:
        if get_registration:
            registration = get_registration(bucket_id)
            return [registration] if registration else []
        return registrations_of_bucket_id(buckets_table, bucket_id)
    except Exception as e:
        raise RegistrationUnavailableError(f"Bucket registration {bucket_id} could not be read: "
                                           f"{type(e).__name__}") from e


#######################
# Asset rows
#######################

def stored_location(asset_row: Optional[Dict[str, Any]], registration: Optional[Dict[str, Any]]) -> str:
    """The asset's stored location (no leading `/`), or the folder derived from its id under the
    registration's prefix for a legacy row that carries none."""
    row = asset_row or {}
    location = normalize_location((row.get('assetLocation') or {}).get('Key'))
    if location:
        return location
    asset_id = str(row.get('assetId') or '')
    return derive_location(registration or {}, live_database_id(row.get('databaseId')), asset_id) if asset_id else ''


def read_asset_row(asset_table, database_id: str, asset_id: str, include_archived: bool
                   ) -> Tuple[Optional[Dict[str, Any]], bool]:
    """(row, archived) for an asset id pair, live partition first, strongly consistent."""
    live_id = live_database_id(database_id)
    row = asset_table.get_item(Key={'databaseId': live_id, 'assetId': asset_id}, ConsistentRead=True).get('Item')
    if row and row.get('status') != 'archived':
        return row, False
    if include_archived:
        archived = asset_table.get_item(Key={'databaseId': live_id + ARCHIVED_DATABASE_SUFFIX, 'assetId': asset_id},
                                        ConsistentRead=True).get('Item')
        if archived:
            return archived, True
        if row:
            return row, True
    return None, False


def _attribution_from_row(row: Dict[str, Any], archived: bool, registration: Dict[str, Any], object_key: str,
                          resolved_by: str, database_id: str = '', asset_id: str = ''
                          ) -> Optional[FileAttribution]:
    """The attribution of `object_key` to `row`, or None when the row's location does not contain it.
    `database_id` and `asset_id` name the row when it was read by its key."""
    row = {**row, 'databaseId': row.get('databaseId') or database_id, 'assetId': row.get('assetId') or asset_id}
    location = stored_location(row, registration)
    relative = relative_path_in(location, object_key)
    if relative is None:
        return None
    return FileAttribution(
        status=ATTRIBUTED,
        database_id=live_database_id(row.get('databaseId')),
        asset_id=str(row.get('assetId') or ''),
        bucket_id=str(row.get('bucketId') or registration.get('bucketId') or ''),
        relative_path=relative,
        resolved_by=resolved_by,
        location=location,
        asset_row=row,
        archived=archived,
    )


def _from_named_asset(readers: '_Readers', bucket_name: str, object_key: str, database_id: str,
                      asset_id: str, include_archived: bool, resolved_by: str,
                      expected_bucket_id: Optional[str] = None) -> Optional[FileAttribution]:
    """An asset named by a binding or a stamp, accepted only in the event's bucket and when its stored
    location contains the key."""
    row, archived = readers.get_row(database_id, asset_id, include_archived)
    if not row:
        return None
    row_bucket_id = str(row.get('bucketId') or '')
    if expected_bucket_id and row_bucket_id and row_bucket_id != expected_bucket_id:
        logger.warning(f"Asset {asset_id} in database {live_database_id(database_id)} is in registration "
                       f"{row_bucket_id}, not {expected_bucket_id}; {resolved_by} not used for {object_key}")
        return None
    registration_id = row_bucket_id or expected_bucket_id or ''
    registrations = readers.registrations(registration_id)
    if not registrations:
        logger.error(f"Asset {asset_id} in database {live_database_id(database_id)} names bucket registration "
                     f"{registration_id or '(none)'}, which does not exist; {resolved_by} not used for {object_key}")
        return None
    registration = next((r for r in registrations if r.get('bucketName') == bucket_name), None)
    if registration is None:
        logger.warning(f"Asset {asset_id} in database {live_database_id(database_id)} is not in bucket "
                       f"{bucket_name}; {resolved_by} not used for {object_key}")
        return None
    attribution = _attribution_from_row(row, archived, registration, object_key, resolved_by,
                                        database_id=live_database_id(database_id), asset_id=asset_id)
    if attribution is None:
        logger.warning(f"Asset {asset_id} in database {live_database_id(database_id)} does not hold "
                       f"{object_key} at its stored location; {resolved_by} not used")
    return attribution


def _from_first_folder(asset_table, buckets_table, bucket_name: str, object_key: str,
                       include_archived: bool) -> FileAttribution:
    """Today's attribution by the first folder under a registered prefix, with the bucket and
    containment checks: the asset id is looked up across databases (`assetIdGSI`) and kept only in a
    registration of this bucket whose prefix the key is under and whose stored location holds it."""
    try:
        bucket_registrations = registrations_of_bucket(buckets_table, bucket_name)
    except Exception as e:
        raise RegistrationUnavailableError(f"The registrations of bucket {bucket_name} could not be read: "
                                           f"{type(e).__name__}") from e
    # A retired registration (it left the configuration) answers no lookup by name. Two rows for one
    # location (a duplicate and the row it names) are one registration: an asset of either is found.
    active = active_registrations(bucket_registrations)
    registrations = sorted(primary_registrations(active),
                           key=lambda r: -len(normalize_base_prefix(r.get('baseAssetsPrefix'))))
    for registration in registrations:
        prefix = normalize_base_prefix(registration.get('baseAssetsPrefix'))
        if prefix and not object_key.startswith(prefix):
            continue
        group_ids = {str(r.get('bucketId') or '') for r in active if same_registration(r, registration)}
        if names_database(registration):
            # A {databaseId}/{assetId} registration names the asset by its key: two databases may each hold an
            # asset with one id there, so the id alone is never looked up.
            return _from_layout_key(asset_table, registration, group_ids, object_key, include_archived)
        first_folder, separator, _ = object_key[len(prefix):].partition('/')
        if not first_folder or not separator:
            continue
        rows = _query_all(asset_table, IndexName='assetIdGSI', KeyConditionExpression=Key('assetId').eq(first_folder))
        live: List[FileAttribution] = []
        archived: List[FileAttribution] = []
        for row in rows:
            if str(row.get('bucketId') or '') not in group_ids:
                continue
            is_archived = str(row.get('databaseId') or '').endswith(ARCHIVED_DATABASE_SUFFIX) \
                or row.get('status') == 'archived'
            attribution = _attribution_from_row(row, is_archived, registration, object_key,
                                                RESOLVED_BY_FIRST_FOLDER)
            if attribution is not None:
                (archived if is_archived else live).append(attribution)
        # As before the location index: with archived rows counted, an asset id held by a live and an
        # archived asset of the registration is as ambiguous as one held by two live ones.
        counted = live + archived if include_archived else live
        if len({a.database_id for a in counted}) > 1:
            logger.error(f"Key {object_key} in bucket {bucket_name}: asset id {first_folder} is held in "
                         f"{len({a.database_id for a in counted})} databases; nothing is attributed")
            return AMBIGUOUS_RESULT
        chosen = live or (archived if include_archived else [])
        if chosen:
            return chosen[0]
        return NOT_ATTRIBUTED_RESULT
    return NOT_ATTRIBUTED_RESULT


def _from_layout_key(asset_table, registration: Dict[str, Any], group_ids, object_key: str,
                     include_archived: bool) -> FileAttribution:
    """The asset the first two folders of a `{databaseId}/{assetId}` registration's key name, read by its key,
    accepted only in this registration and when its stored location holds the key."""
    parsed = parse_layout(registration, object_key)
    if parsed is None:
        return NOT_ATTRIBUTED_RESULT
    row, archived = read_asset_row(asset_table, parsed.database_id, parsed.asset_id, include_archived)
    if not row or str(row.get('bucketId') or '') not in group_ids:
        return NOT_ATTRIBUTED_RESULT
    attribution = _attribution_from_row(row, archived, registration, object_key, RESOLVED_BY_FIRST_FOLDER,
                                        database_id=parsed.database_id, asset_id=parsed.asset_id)
    return attribution if attribution is not None else NOT_ATTRIBUTED_RESULT


def _held_by_archived_owner(resolution: Resolution) -> bool:
    """Whether the deepest owner the location index found is archived: an archived row (or a row read
    back as archived), or several archived rows on one location and no live one."""
    if resolution.status == RESOLVED_FOUND:
        return resolution.entry.archived or (resolution.row or {}).get('status') == 'archived'
    if resolution.status == RESOLVED_AMBIGUOUS:
        return bool(resolution.candidates) and all(entry.archived for entry in resolution.candidates)
    return False


class _Readers:
    """The row and registration reads `attribute_object` makes, from the tables or the caller's own."""

    def __init__(self, asset_table, buckets_table, get_row, get_registration):
        self.asset_table = asset_table
        self.buckets_table = buckets_table
        self._get_row = get_row
        self._get_registration = get_registration

    def get_row(self, database_id: str, asset_id: str, include_archived: bool):
        if self._get_row:
            return self._get_row(live_database_id(database_id), asset_id, include_archived)
        return read_asset_row(self.asset_table, database_id, asset_id, include_archived)

    def registrations(self, bucket_id: str) -> List[Dict[str, Any]]:
        return read_registrations(self.buckets_table, bucket_id, self._get_registration)

    def registration_in_bucket(self, bucket_id: str, bucket_name: str) -> Optional[Dict[str, Any]]:
        return registration_in_bucket(self.buckets_table, bucket_id, bucket_name, self._get_registration)


#######################
# Attribution
#######################

def attribute_object(bucket_name: str, object_key: str, *, asset_table, buckets_table,
                     binding: Optional[Dict[str, Any]] = None, include_archived: bool = False,
                     read_stamp: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
                     use_index_cache: bool = True, asset_table_name: Optional[str] = None,
                     get_row: Optional[Callable[[str, str, bool], Tuple[Optional[Dict[str, Any]], bool]]] = None,
                     get_registration: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
                     registration_bucket_id: Optional[str] = None
                     ) -> FileAttribution:
    """The asset `object_key` in `bucket_name` belongs to (see the module docstring for the order).

    Args:
        binding: the record's `vamsBinding` (`binding_of(record)`), or None.
        include_archived: also attribute to an archived asset (delete and archive events). Without it a
            key whose deepest owner in the location index is archived attributes nothing.
        read_stamp: returns the object's S3 metadata, or None when it cannot be read. Called only
            before the index is ready and only when nothing else attributed the key.
        use_index_cache: False to resolve without the per-container index cache.
        asset_table_name: the asset table's name for `index_ready` (default `asset_table.name`).
        get_row: `(live database id, asset id, include_archived) -> (row, archived)`, replacing the
            strongly consistent asset-row reads of a binding or a stamp.
        get_registration: `bucketId -> registration row or None`, replacing the registration read.
        registration_bucket_id: the `bucketId` the record was stamped with (`ASSET_BUCKET_ID`, the
            registration whose bucket sync forwarded it). An owner in another registration is not
            used: the answer is NOT_ATTRIBUTED and a warning is logged. A row that duplicates the
            stamped registration, or that it duplicates, is the same registration. None or '' (a
            message from an earlier release, a direct notification) checks nothing.

    Raises:
        RegistrationUnavailableError: a bucket registration the answer depends on could not be read;
            the caller retries the record.
    """
    readers = _Readers(asset_table, buckets_table, get_row, get_registration)
    attribution = _attribute(readers, bucket_name, object_key, asset_table=asset_table,
                             buckets_table=buckets_table, binding=binding, include_archived=include_archived,
                             read_stamp=read_stamp, use_index_cache=use_index_cache,
                             asset_table_name=asset_table_name)
    if not registration_bucket_id or not attribution.attributed:
        return attribution
    if _in_registration(readers, attribution.bucket_id, registration_bucket_id):
        return attribution
    logger.warning(f"Key {normalize_location(object_key)} in bucket {bucket_name} is held by asset "
                   f"{attribution.asset_id} of registration {attribution.bucket_id or '(none)'}, not of "
                   f"{registration_bucket_id}, the registration that forwarded it; nothing is attributed")
    return NOT_ATTRIBUTED_RESULT


def _in_registration(readers: '_Readers', owner_bucket_id: str, registration_bucket_id: str) -> bool:
    """Whether an owner's registration is the stamped one: the same bucketId, or two rows for one
    location (`bucketRegistrations.same_registration`)."""
    if not owner_bucket_id:
        return False
    if owner_bucket_id == registration_bucket_id:
        return True
    owner_rows = readers.registrations(owner_bucket_id)
    stamped_rows = readers.registrations(registration_bucket_id)
    return any(same_registration(owner, stamped) for owner in owner_rows for stamped in stamped_rows)


def _attribute(readers: '_Readers', bucket_name: str, object_key: str, *, asset_table, buckets_table,
               binding: Optional[Dict[str, Any]], include_archived: bool,
               read_stamp: Optional[Callable[[], Optional[Dict[str, Any]]]], use_index_cache: bool,
               asset_table_name: Optional[str]) -> FileAttribution:
    """`attribute_object` without the registration check."""
    key = normalize_location(object_key)
    if not bucket_name or not key:
        return NOT_ATTRIBUTED_RESULT

    if binding:
        attribution = _from_named_asset(readers, bucket_name, key, binding['databaseId'],
                                        binding['assetId'], include_archived, RESOLVED_BY_BINDING,
                                        expected_bucket_id=binding['bucketId'])
        if attribution is not None:
            return attribution
        logger.warning(f"The binding of {key} in bucket {bucket_name} to "
                       f"{binding.get('databaseId')}:{binding.get('assetId')} was not accepted; resolving again")

    # The deepest stored location that holds the key owns it, live or archived (a live row wins at one
    # location). Archived rows are always read, so an archived asset nested in a live one is never
    # skipped over to the live one; a caller that attributes only to live assets gets no owner then.
    try:
        resolution = resolve_owner(asset_table, bucket_name, key, include_archived=True,
                                   use_cache=use_index_cache)
    except RuntimeError as e:
        logger.warning(f"The location index cannot resolve {key} in bucket {bucket_name} ({e}); "
                       "attributing it as before the index")
        resolution = Resolution(RESOLVED_TOO_DEEP)
    if not include_archived and _held_by_archived_owner(resolution):
        logger.info(f"Key {key} in bucket {bucket_name} is in an archived asset's location; nothing is attributed")
        return NOT_ATTRIBUTED_RESULT
    if resolution.status == RESOLVED_AMBIGUOUS:
        logger.error(f"Key {key} in bucket {bucket_name} is in a location several assets claim; "
                     "nothing is attributed")
        return AMBIGUOUS_RESULT
    if resolution.status == RESOLVED_FOUND:
        registration = readers.registration_in_bucket(resolution.entry.bucket_id, bucket_name) or {}
        attribution = _attribution_from_row(resolution.row, resolution.entry.archived, registration, key,
                                            RESOLVED_BY_LOCATION_INDEX)
        if attribution is not None:
            return attribution

    if resolution.status != RESOLVED_TOO_DEEP and index_ready(asset_table_name or asset_table.name):
        return NOT_ATTRIBUTED_RESULT

    # A non-ASCII asset ID is stored encoded (encode_metadata); the stamp is read as text
    stamp = decode_metadata(read_stamp()) if read_stamp else None
    if stamp:
        stamped_database_id = stamp.get(DATABASE_ID_METADATA_KEY)
        stamped_asset_id = stamp.get(ASSET_ID_METADATA_KEY)
        if stamped_database_id and stamped_asset_id:
            attribution = _from_named_asset(readers, bucket_name, key, stamped_database_id,
                                            stamped_asset_id, include_archived, RESOLVED_BY_STAMP)
            if attribution is not None:
                return attribution

    return _from_first_folder(asset_table, buckets_table, bucket_name, key, include_archived)


#######################
# Nested asset locations
#######################

def nested_locations_of_asset(asset_table, buckets_table, asset: Optional[Dict[str, Any]], bucket_name: str,
                              location: Optional[str] = None, *, destructive: bool = False,
                              include_shared: bool = False,
                              asset_table_name: Optional[str] = None) -> NestedLocations:
    """The stored locations of other assets nested in `asset`'s location (`location`, else its stored one) in
    `bucket_name`: the files they hold are theirs, and `asset`'s own file operations leave them alone.

    See `assetLocations.nested_locations_of`. Before the location index is ready a `destructive` operation
    walks the rows of every registration of the bucket (the asset's own registration first); the
    registrations are read only when that walk runs. A destructive answer, and a read with `include_shared`
    (a write into the location), also names the other live assets stored at `asset`'s own location, whose
    keys are left alone too."""
    row = asset or {}
    if location is None:
        location = (row.get('assetLocation') or {}).get('Key')

    def bucket_ids():
        yield row.get('bucketId')
        try:
            for registration in registrations_of_bucket(buckets_table, bucket_name):
                yield registration.get('bucketId')
        except Exception as e:
            logger.warning(f"The registrations of bucket {bucket_name} could not be read for the nested "
                           f"location walk; walking the asset's own registration: {type(e).__name__}")

    owner = (str(row.get('databaseId') or ''), str(row.get('assetId') or '')) if row.get('assetId') else None
    return nested_locations_of(asset_table, bucket_name, location, asset_table_name=asset_table_name,
                               destructive=destructive, bucket_ids=bucket_ids(), owner=owner,
                               include_shared=include_shared)


def folder_input_exclude_locations(asset_table, bucket_name: str, asset_root: Optional[str],
                                   input_key: Optional[str], *,
                                   asset_table_name: Optional[str] = None) -> List[str]:
    """The stored locations of other assets nested in an asset's location that lie under one workflow input,
    sorted: the manifest entry's `excludeLocations`, whose keys a pipeline that lists the folder leaves out.

    Only a folder input (`input_key` empty or ending in `/`: the whole asset or a folder of it) names any; a
    file input names none and reads nothing. The answer comes from the asset's own bucket (`bucket_name`) and
    stored location (`asset_root`) and the input's key, never from a manifest entry's `bucket` and `key`, which
    an earlier step's output may have replaced with a run-bucket key, so every step of a workflow gets it from
    the same rule (executeWorkflow for step 1, the interim step for the rest). A read: from the location index
    once it is ready; before, none."""
    key = normalize_location(input_key)
    if key and not key.endswith('/'):
        return []
    nested = nested_locations_of(asset_table, bucket_name, asset_root, asset_table_name=asset_table_name)
    return sorted(location for location in nested.locations if location.startswith(key))


# The nested locations one manifest lists across its `assetNestedLocations`. Every pipeline function and
# container of the step reads the manifest whole, so the list is bounded; an asset root whose locations
# would pass the bound gets `locations` None, as a root that cannot be read does.
MAX_MANIFEST_NESTED_LOCATIONS = 2000


def manifest_asset_nested_locations(asset_table, input_files, *,
                                    asset_table_name: Optional[str] = None) -> List[Dict[str, Any]]:
    """The manifest's `assetNestedLocations`: one record per distinct asset root among `input_files` (the
    manifest entries' `assetRootBucket` and `assetRootS3Key`) in which other assets, live or archived, are
    stored, `{"bucket", "assetRootS3Key", "locations"}`, `locations` sorted. The keys those locations hold are
    the nested assets' files, not the input asset's, so a pipeline that reads a file of the run's asset named
    by a run setting refuses one they hold.

    A root with none nested has no record. `locations` is None when the answer is not known: the location
    index is not ready (or its marker cannot be read), the index cannot be read for the root, or the manifest
    would list more than MAX_MANIFEST_NESTED_LOCATIONS; a pipeline then refuses every such file of that asset.
    Entries without an asset root (an earlier step's output that shadows no input) name none.

    The roots are read LOOKUP_POOL_SIZE at a time, in parallel, and the records keep the roots' order. Once
    the bound is passed no further batch is read: that root and every later one get `locations` None."""
    table_name = asset_table_name or getattr(asset_table, 'name', '')
    roots = []
    for entry in input_files or ():
        bucket = (entry or {}).get('assetRootBucket') or ''
        root = normalize_location((entry or {}).get('assetRootS3Key'))
        if bucket and root and (bucket, root) not in roots:
            roots.append((bucket, root))
    if not roots:
        return []

    def read(bucket_and_root):
        bucket, root = bucket_and_root
        try:
            return sorted(nested_locations_in_index(asset_table, bucket, root).locations)
        except Exception as e:
            logger.warning(f"The locations nested in {root} could not be read for the manifest: "
                           f"{type(e).__name__}")
            return None

    passed = not index_ready(table_name)
    records, listed = [], 0
    for start in range(0, len(roots), LOOKUP_POOL_SIZE):
        batch = roots[start:start + LOOKUP_POOL_SIZE]
        if passed:
            results = [None] * len(batch)
        elif len(batch) == 1:
            results = [read(batch[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                results = list(pool.map(read, batch))
        for (bucket, root), locations in zip(batch, results):
            if not passed and locations is not None and listed + len(locations) > MAX_MANIFEST_NESTED_LOCATIONS:
                logger.warning(f"{len(locations)} locations are nested in {root}, more than the manifest lists")
                passed = True
            if passed:
                locations = None
            if locations == []:
                continue
            listed += len(locations or ())
            records.append({"bucket": bucket, "assetRootS3Key": root, "locations": locations})
    return records


def nested_locations_for_asset_type(asset_table, asset: Optional[Dict[str, Any]], bucket_name: str,
                                    location: Optional[str], *,
                                    asset_table_name: Optional[str] = None) -> Optional[NestedLocations]:
    """The nested locations whose keys an asset-type classification of `asset` leaves out, so the type comes
    from the keys the asset owns. A read (no registration walk). A lookup that fails returns None and the type
    is classified from every key the location holds, as before the rule: the type is a label, and the upload
    or copy step that sets it must not fail because of it."""
    try:
        return nested_locations_of_asset(asset_table, None, asset, bucket_name, location,
                                         asset_table_name=asset_table_name)
    except Exception as e:
        logger.warning(f"The locations nested in {location} could not be read for the asset type; classifying "
                       f"every key the location holds: {type(e).__name__}")
        return None
