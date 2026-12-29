"""
This file is responsible for handling bucket syncing events.
When syncing is enabled and files are created or deleted in a specified Amazon S3 bucket,
the business logic below manages mapping the Amazon S3 information to VAMS assets.
"""
import json
import os
import boto3
import time
import urllib.parse
from common.timestamps import utc_now
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from common.resourceNames import get_table_name, ResourceKeys
from handlers.assets.createAsset import create_asset
from handlers.assets.assetCount import update_asset_count
from models.assetsV3 import CreateAssetRequestModel
from handlers.databases.createDatabase import create_database
from models.databases import CreateDatabaseRequestModel
from typing import Dict, List, Optional, Tuple
from botocore.exceptions import ClientError
from botocore.config import Config as BotoConfig
from boto3.dynamodb.conditions import Key
from common.validators import (
    NEW_ASSET_ID_MAX_UTF8_BYTES, new_asset_id_fits_byte_bound, new_asset_id_regex, object_name_regex, validate,
)
from common.eventLogSummary import event_log_summary
from common.usageMetrics import EXTERNAL_WRITE_ACTOR, record_upload
from common.usageMetricsLifecycle import buffer_revive, flush_revives
from models.usageMetrics import parse_event_time
from common.s3MetadataKeys import (
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_RELOCATION_VALUES,
    VAMS_CHANGE_SOURCE_DIRECT,
    change_fields_from_metadata,
    normalize_history_file_path,
)
from common.s3PathPatterns import (
    AUXILIARY_PREPARED_DOWNLOADS_PREFIX, RESERVED_S3_PREFIX_FOLDERS, key_has_reserved_segment,
)
from common.s3 import is_object_version_archived, region_routing_s3_client
from common.bucketRegistrations import (
    REGISTRATION_DUPLICATE_OF_FIELD,
    SOURCE_RUNTIME,
    STATE_ACTIVE,
    active_registrations,
    database_id_reserved_on,
    find_registration,
    generated_fallback_database_id,
    is_retired,
    location_prefix,
    location_registration,
    primary_bucket_id,
    registration_source,
    registration_state,
    same_registration,
)
from common.runtimeBucketEvents import (
    DROP_DELETED,
    DROP_DISABLED,
    DROP_NO_REGISTRATION,
    DROP_OTHER_PATH,
    DROP_PENDING,
    DROP_RETIRED,
    DROP_RUNTIME_REGISTRATION,
    DROP_STATIC_REGISTRATION,
    DROP_VALIDATION_PROBE,
    DROPPED_METRIC,
    INGEST_PATH_FIELD,
    INGEST_PATH_RUNTIME,
    INGEST_PATH_STATIC,
    PROBE_CREATED_FIELD,
    PROBE_DELETED_FIELD,
    probe_entry,
    probe_update,
    runtime_registration_enabled,
    validation_probe_run_id,
)
from common.s3EventBridge import normalize_sqs_event, sns_notification
from common.indexerEvents import BUCKET_ID_STAMP_FIELD
from common.vamsObjectTags import emit_bucket_sync_count, tag_synced_version, tagging_enabled
from models.common import AssetLocationInUseError, VAMSGeneralErrorResponse
from pydantic import ValidationError
from common.assetHistory import (
    CHANGE_SOURCE_UNARCHIVE_DIRECT,
    build_asset_snapshot,
    write_asset_history_record,
)
from common.batchItemFailures import all_batch_item_failures, with_batch_item_failures
from common.fileAttribution import (
    nested_locations_for_asset_type,
    RESOLVED_BY_FAST_PATH,
    RESOLVED_BY_IMPORT,
    RESOLVED_BY_LOCATION_INDEX,
    VAMS_BINDING_FIELD,
)
from common.auxBaseCollisions import assert_no_cross_bucket_aux_overlap
from common.assetLocations import (
    ARCHIVED_DATABASE_SUFFIX,
    RESOLVED_AMBIGUOUS,
    RESOLVED_FOUND,
    RESOLVED_TOO_DEEP,
    LocationEntry,
    LocationTooDeepError,
    NestedLocations,
    Resolution,
    contains,
    derive_location,
    fill_location_attributes,
    find_conflicts,
    held_objects,
    index_ready,
    names_database,
    normalize_base_prefix,
    nested_locations_in_rows,
    nested_locations_of,
    normalize_location,
    parse_layout,
    relative_path_in,
    resolve_owner,
    unarchive_conflicts,
)
from common.constants import SYSTEM_USER_ID

# The prepared-downloads folder name is a valid asset id, so a key under it would otherwise auto-create
# an asset over system data; it is skipped with the reserved folders (read at call time, so a test that
# substitutes RESERVED_S3_PREFIX_FOLDERS still reaches the check).
PREPARED_DOWNLOADS_FOLDERS = frozenset({AUXILIARY_PREPARED_DOWNLOADS_PREFIX.strip('/')})


def _is_system_key(object_key: str, prefix: str) -> bool:
    """Whether a key is VAMS system data: a reserved folder or the prepared-downloads folder as a segment."""
    return key_has_reserved_segment(object_key, prefix, RESERVED_S3_PREFIX_FOLDERS | PREPARED_DOWNLOADS_FOLDERS)

# Initialize AWS clients
retry_config = BotoConfig(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
sns_client = boto3.client('sns', config=retry_config)
s3_client = region_routing_s3_client()
lambda_client = boto3.client('lambda', config=retry_config)
# Bounded timeouts on the EventBridge client so an unreachable endpoint (e.g. an isolated-subnet
# deployment missing the events VPC endpoint) fails fast rather than blocking the ingestion hot
# path for the full default connect timeout on every batch. The publish is best-effort.
events_client = boto3.client(
    'events',
    config=BotoConfig(connect_timeout=3, read_timeout=5, retries={'max_attempts': 2}))
dynamodb_client = boto3.client('dynamodb', config=retry_config)
sqs_client = boto3.client('sqs', config=retry_config)
logger = safeLogger(service_name="sqsBucketSync")

# Environment variables
try:
    asset_bucket_name = os.environ.get('ASSET_BUCKET_NAME')
    asset_bucket_prefix = os.environ.get('ASSET_BUCKET_PREFIX')
    s3_asset_buckets_table = get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    db_table_name = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    database_id = os.environ.get('DEFAULT_DATABASE_ID')
    file_indexer_sns_topic_arn = os.environ.get("FILE_INDEXER_SNS_TOPIC_ARN", "")
    # Orchestration EventBridge bus + deployment event-source prefix for publishing file-upload
    # trigger events (Phase 2 fileUpload delivery). Optional: empty disables the EventBridge publish.
    orchestration_bus_name = os.environ.get("ORCHESTRATION_BUS_NAME", "")
    orchestration_event_source_prefix = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")
    asset_file_metadata_table_name = get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE)
    file_attribute_table_name = get_table_name(ResourceKeys.FILE_ATTRIBUTE_STORAGE_TABLE)
    asset_file_version_history_table_name = get_table_name(ResourceKeys.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE)
    # The deployment's queue for records bucket sync cannot attribute by rule (two live assets on
    # one location). Optional: without it a rejected record is only logged.
    rejected_queue_url = os.environ.get("BUCKET_SYNC_REJECTED_QUEUE_URL", "")
    # This function's own created-events queue, to which it sends the objects of an imported folder.
    created_queue_url = os.environ.get("BUCKET_SYNC_CREATED_QUEUE_URL", "")
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

# A function deployed for one registration (ASSET_BUCKET_NAME set) always has its fallback database in
# the environment; the registration row carries it too (defaultSyncDatabaseId), and the row's value wins.
if asset_bucket_name and not database_id:
    raise Exception('databaseId not configured')

# This function's own name, used to recognize the ObjectCreated event of a metadata stamp copy an
# earlier release of this handler made (see is_vams_metadata_stamp_echo). The Lambda runtime always
# sets it; an empty value simply disables the recognition, which treats such an echo as a content
# change rather than anything unsafe.
self_function_name = os.environ.get('AWS_LAMBDA_FUNCTION_NAME', '')

# Initialize metadata tables
asset_file_metadata_table = dynamodb.Table(asset_file_metadata_table_name) if asset_file_metadata_table_name else None
file_attribute_table = dynamodb.Table(file_attribute_table_name) if file_attribute_table_name else None
asset_file_version_history_table = dynamodb.Table(asset_file_version_history_table_name) if asset_file_version_history_table_name else None

# Cache implementation
class SimpleCache:
    """Simple in-memory cache with TTL. `clock` (seconds, `time.time` by default) is the cache's clock, which a
    test replaces to move time."""
    def __init__(self, clock=time.time):
        self.cache = {}
        self._clock = clock

    def get(self, key):
        """Get value from cache if it exists and is not expired"""
        if key in self.cache:
            value, expiry, _stored_at = self.cache[key]
            if expiry > self._clock():
                return value
            else:
                # Remove expired item
                del self.cache[key]
        return None

    def age(self, key):
        """Seconds since the entry of `key` was set, or None when there is no live entry."""
        if self.get(key) is None:
            return None
        return self._clock() - self.cache[key][2]

    def set(self, key, value, ttl=60):  # Default TTL: 60 seconds
        """Set value in cache with expiry time"""
        now = self._clock()
        self.cache[key] = (value, now + ttl, now)

    def delete(self, key):
        """Remove a single cache entry if present"""
        self.cache.pop(key, None)

    def clear(self):
        """Clear all cache entries"""
        self.cache = {}

# Initialize caches
s3_buckets_cache = SimpleCache()  # Cache for S3 asset buckets table
database_cache = SimpleCache()    # Cache for database lookups
asset_cache = SimpleCache()       # Cache for asset lookups


#######################
# Ingest path (static or run time)
#######################

def ingest_path() -> str:
    """This function's ingest path (common.runtimeBucketEvents): static when it is deployed for one
    registration of the configuration (ASSET_BUCKET_NAME set), run time when it serves the registrations
    added at run time."""
    return INGEST_PATH_STATIC if asset_bucket_name else INGEST_PATH_RUNTIME


def guards_ingest_paths() -> bool:
    """Whether this function keeps to its own source and marks the sync ledger with its path: always on
    the run-time path, and on the static path when run-time registration is on in this deployment (with
    it off no run-time row or run-time path exists, and the static path works exactly as before)."""
    return not asset_bucket_name or runtime_registration_enabled()


# Records dropped in the current invocation, by reason (one summary log line and one count per reason at
# the end of the invocation), and the buckets whose registrations were read fresh in it.
_dropped_records: Dict[str, int] = {}
_fresh_bucket_reads: set = set()


def _start_invocation() -> None:
    _dropped_records.clear()
    _fresh_bucket_reads.clear()


def count_dropped(reason: str, count: int = 1) -> None:
    """Count a record this function drops: not processed and not forwarded to the indexers."""
    if count > 0:
        _dropped_records[reason] = _dropped_records.get(reason, 0) + count


def _report_dropped(handler: str) -> None:
    """One log line and one embedded-metric count per reason for the records dropped in this invocation."""
    if not _dropped_records:
        return
    total = sum(_dropped_records.values())
    summary = ", ".join(f"{reason} {count}" for reason, count in sorted(_dropped_records.items()))
    logger.info(f"{handler}: dropped {total} record(s) on the {ingest_path()} ingest path: {summary}")
    for reason, count in sorted(_dropped_records.items()):
        emit_bucket_sync_count(DROPPED_METRIC, reason, count=count)
    _dropped_records.clear()


def runtime_drop_reason(row: Optional[Dict]) -> str:
    """Why the run-time path drops a record of this registration row ('' when it processes it): it
    processes only run-time rows that are active."""
    if not row:
        return DROP_NO_REGISTRATION
    if registration_source(row) != SOURCE_RUNTIME:
        return DROP_RETIRED if is_retired(row) else DROP_STATIC_REGISTRATION
    if is_retired(row):
        return DROP_DELETED
    state = registration_state(row)
    if state == STATE_ACTIVE:
        return ""
    return DROP_DISABLED if state == "disabled" else DROP_PENDING

# Cached in place of a database id when a bucket's auto-generated database is archived, so a repeated
# miss is served from the cache (None is what the cache returns for "not cached").
ARCHIVED_DATABASE_CACHE_VALUE = "#archived"

# How bucket sync found the asset a file belongs to (RESOLVED_BY_FAST_PATH: the first folder under the
# bucket's prefix, for normal assets and assets it auto-creates; RESOLVED_BY_LOCATION_INDEX: any other
# stored location), and VAMS_BINDING_FIELD, the additive field on each forwarded S3 record that carries
# that answer to its consumers, come from common.fileAttribution, which the consumers read them with.

# Why a record went to the rejected-record queue.
REJECTED_REASON_AMBIGUOUS = "ambiguousLocation"
# A file written into an archived asset's location while another live asset is stored at exactly that location:
# restoring the archived asset would make the location shared again (the API unarchive refuses it too), so
# nothing is restored or attributed and the record goes to the rejected-record queue.
REJECTED_REASON_ARCHIVED_OWNER_LOCATION_IN_USE = "archivedOwnerLocationInUse"
# A file no stored location holds, written under a first-level folder named by the id of an asset (live or archived)
# of the database the folder's asset would be created in, stored elsewhere: an asset is addressed by its database and
# asset ids, so a second asset with that id in that database cannot be created, and the record goes to the
# rejected-record queue. An asset with the id in another database does not stop the create.
REJECTED_REASON_ASSET_ID_IN_USE = "assetIdInUse"
# A `{databaseId}/{assetId}` registration (#1979): a key no stored location holds names its database in the first
# folder. The database exists but is assigned to another registration, so the file is not attributed there.
REJECTED_REASON_DATABASE_ON_OTHER_BUCKET = "databaseOnOtherBucket"
# The first folder is not a valid database id.
REJECTED_REASON_INVALID_DATABASE_ID = "invalidDatabaseId"
# The first folder is a folder name VAMS reserves (in another letter case than the system folders, which are
# skipped as system data before this point).
REJECTED_REASON_RESERVED_DATABASE_ID = "reservedDatabaseId"
# The first folder names an archived database: nothing is created in it or recreated over it.
REJECTED_REASON_ARCHIVED_DATABASE = "archivedDatabase"

# A first-level auto-create whose folder already holds other objects is deferred once by this many
# seconds, so an asset created through the API a moment earlier reaches the location index first.
DEFERRED_AUTO_CREATE_VISIBILITY_SECONDS = 10

# Amazon SNS message and Amazon EventBridge entry size limits, less a margin for the envelope.
SNS_MESSAGE_MAX_BYTES = 256 * 1024
EVENTBRIDGE_ENTRY_MAX_BYTES = 256 * 1024
PUBLISH_SIZE_MARGIN_BYTES = 8 * 1024


class RecordRedrive(Exception):
    """A record whose SQS message must be received again: it is reported as a batch item failure,
    and its visibility timeout is set to `visibility_timeout` seconds when one is given."""

    def __init__(self, message: str, visibility_timeout: Optional[int] = None):
        super().__init__(message)
        self.visibility_timeout = visibility_timeout


class AssetIdInUseError(Exception):
    """An auto-create named an asset id its target database already holds: `holders` are its rows there,
    live or archived."""

    def __init__(self, asset_id: str, holders: List[Dict]):
        super().__init__(f"Asset id {asset_id} is already in use")
        self.holders = holders


def record_identity(record: Dict) -> str:
    """A stable key for one S3 record, equal for equal records (the event is parsed from JSON)."""
    return json.dumps(record, sort_keys=True, default=str)


def asset_location_of(asset_row: Optional[Dict], base_prefix: str, asset_id: str) -> str:
    """The asset's stored location (no leading `/`), or the folder derived from its id for a row
    that carries none."""
    stored = normalize_location(((asset_row or {}).get('assetLocation') or {}).get('Key'))
    return stored or derive_location({'baseAssetsPrefix': base_prefix}, '', asset_id)


def build_binding(database_id: str, asset_id: str, bucket_id: str, relative_path: str,
                  resolved_by: str) -> Dict[str, str]:
    """The `vamsBinding` bucket sync adds to a forwarded record: which asset holds the file and how
    that was decided. The database id is the live one, also for an archived asset."""
    live_database_id = (database_id or '')
    if live_database_id.endswith('#deleted'):
        live_database_id = live_database_id[:-len('#deleted')]
    return {
        'databaseId': live_database_id,
        'assetId': asset_id,
        'bucketId': bucket_id,
        'relativePath': relative_path,
        'resolvedBy': resolved_by,
    }


def with_binding(record: Dict, bindings: Optional[Dict[str, Dict]]) -> Dict:
    """The record with its `vamsBinding` added, or the record unchanged when it has none."""
    binding = (bindings or {}).get(record_identity(record))
    return {**record, VAMS_BINDING_FIELD: binding} if binding else record


def reject_record(record: Dict, bucket_name: str, object_key: str, reason: str,
                  candidates) -> Tuple[bool, bool, str]:
    """Log a record that cannot be attributed by rule and send it to the rejected-record queue.

    Nothing is attributed and nothing is forwarded. A send that fails raises RecordRedrive, so the
    record is received again rather than lost.
    """
    candidate_assets = [f"{c.database_id}:{c.asset_id}" for c in (candidates or ())]
    logger.error(f"Bucket sync rejected key {object_key} in bucket {bucket_name} ({reason}); "
                 f"candidate assets: {candidate_assets}")
    if not rejected_queue_url:
        logger.error("No rejected-record queue is configured; the rejected record is only logged")
        return True, False, f"Rejected {object_key}: {reason}"
    body = {
        'reason': reason,
        'bucket': bucket_name,
        'key': object_key,
        'candidateAssets': candidate_assets,
        'record': record,
    }
    try:
        sqs_client.send_message(QueueUrl=rejected_queue_url, MessageBody=json.dumps(body, default=str))
    except Exception as e:
        logger.exception(f"Could not send key {object_key} to the rejected-record queue: {e}")
        raise RecordRedrive(f"Could not send {object_key} to the rejected-record queue")
    return True, False, f"Rejected {object_key}: {reason}"


def asset_id_rows(asset_id: str) -> List[Dict]:
    """Every asset row with `asset_id`, live or archived, in any database and bucket (`assetIdGSI`, paged
    to the end). A read that fails raises RecordRedrive, so no asset is created on an id that could not
    be checked."""
    table = dynamodb.Table(asset_table_name)
    query_kwargs = {'IndexName': 'assetIdGSI', 'KeyConditionExpression': Key('assetId').eq(asset_id)}
    rows: List[Dict] = []
    try:
        while True:
            response = table.query(**query_kwargs)
            rows.extend(response.get('Items', []))
            if 'LastEvaluatedKey' not in response:
                return rows
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    except Exception as e:
        logger.exception(f"Could not read the asset rows of id {asset_id}: {e}")
        raise RecordRedrive(f"Could not check whether asset id {asset_id} is in use")


def asset_id_entries(rows: List[Dict]) -> List[LocationEntry]:
    """The asset rows of an id in use, as the candidates of a rejected record."""
    return [LocationEntry(database_id=str(row.get('databaseId') or ''), asset_id=str(row.get('assetId') or ''),
                          bucket_id=str(row.get('bucketId') or ''),
                          location=normalize_location((row.get('assetLocation') or {}).get('Key')))
            for row in rows]


def database_asset_id_rows(database_id: str, asset_id: str) -> List[Dict]:
    """The asset rows of `asset_id` in `database_id`, live and archived (`{databaseId}#deleted`), read by key
    with a consistent read. A read that fails raises RecordRedrive, so no asset is created on an id that could
    not be checked."""
    table = dynamodb.Table(asset_table_name)
    rows: List[Dict] = []
    try:
        for partition in (database_id, f"{database_id}{ARCHIVED_DATABASE_SUFFIX}"):
            item = table.get_item(Key={'databaseId': partition, 'assetId': asset_id},
                                  ConsistentRead=True).get('Item')
            if item:
                rows.append(item)
    except Exception as e:
        logger.exception(f"Could not read asset id {asset_id} in database {database_id}: {e}")
        raise RecordRedrive(f"Could not check whether asset id {asset_id} is in use in database {database_id}")
    return rows


def in_registration(row: Optional[Dict], bucket_id: str, registration: Optional[Dict]) -> bool:
    """Whether an asset row names this registration: its `bucketId`, or the row this registration duplicates
    (`duplicateOfBucketId`). A row of any other registration is not this one's."""
    row_bucket_id = str((row or {}).get('bucketId') or '')
    return bool(row_bucket_id) and row_bucket_id in {bucket_id, primary_bucket_id(registration)}


def lookup_asset_in_database(database_id: str, asset_id: str, bucket_id: str, registration: Optional[Dict],
                             object_key: str) -> Tuple[Optional[Dict], Optional[Dict]]:
    """The fast path of a `{databaseId}/{assetId}` registration: the asset the key's first two folders name,
    read by its key (`database_asset_id_rows`, consistent) rather than by asset id within the registration,
    where two databases may each hold an asset with one id. Returns `(live row, archived row)`, each only when
    it is this registration's asset and its stored location holds the key. A read that fails raises
    RecordRedrive."""
    live, archived = None, None
    for row in database_asset_id_rows(database_id, asset_id):
        if not in_registration(row, bucket_id, registration):
            continue
        location = normalize_location((row.get('assetLocation') or {}).get('Key'))
        if not location or not contains(location, object_key):
            continue
        if str(row.get('databaseId') or '').endswith(ARCHIVED_DATABASE_SUFFIX) or row.get('status') == 'archived':
            archived = archived or row
        else:
            live = live or row
    return live, archived


class FolderDatabase:
    """Which database a new asset of a `{databaseId}/{assetId}` registration goes in (#1979, requirement 5), for
    a key no stored location holds. `action` is `use` (the database is assigned to this registration),
    `create` (it does not exist and the registration has `autoCreateDatabases`), `fallback` (it does not exist:
    the registration's fallback database, with the asset's location kept at the real folder) or `reject`
    (`reason` is the rejected-record reason)."""

    def __init__(self, action: str, database_id: str = '', reason: str = ''):
        self.action = action
        self.database_id = database_id
        self.reason = reason


def lookup_database_row(database_id: str) -> Tuple[Optional[Dict], bool]:
    """(live database row, archived) for a database id, read by key (consistent). A read that fails raises
    RecordRedrive, so no database or asset is created on an id that could not be checked."""
    table = dynamodb.Table(db_table_name)
    try:
        live = table.get_item(Key={'databaseId': database_id}, ConsistentRead=True).get('Item')
        if live:
            return live, False
        archived = table.get_item(Key={'databaseId': f"{database_id}#deleted"}, ConsistentRead=True).get('Item')
    except Exception as e:
        logger.exception(f"Could not read database {database_id}: {e}")
        raise RecordRedrive(f"Could not check database {database_id}")
    return None, bool(archived)


def database_id_creatable(database_id: str) -> bool:
    """Whether database create accepts `database_id` as a new database id: the `databaseId` field rules of
    `CreateDatabaseRequestModel` (4 to 63 characters of the ID pattern, as written) and the database `ID` rule,
    which refuses GLOBAL in any case. The create model's reserved folder names are checked by the caller, which
    gives them their own rejected reason. A folder the create would refuse is no database it may create, nor
    one an API create could have made, so bucket sync rejects it instead of dropping the record (#1979)."""
    field = CreateDatabaseRequestModel.__fields__['databaseId']
    value, errors = field.validate(database_id, {}, loc='databaseId', cls=CreateDatabaseRequestModel)
    if errors or value != database_id:
        return False
    (valid, _) = validate({'databaseId': {'value': database_id, 'validator': 'ID'}})
    return valid


def folder_database(database_folder: str, bucket_id: str, registration: Optional[Dict]) -> FolderDatabase:
    """The database rules of a `{databaseId}/{assetId}` registration for the first folder of a key no stored
    location holds:

    - not a valid database id (the database create rules, `database_id_creatable`), or a reserved folder name:
      rejected (`invalidDatabaseId`, `reservedDatabaseId`);
    - a database assigned to this registration: that database;
    - a database assigned to another registration: rejected (`databaseOnOtherBucket`), logged at ERROR;
    - an archived database: rejected (`archivedDatabase`); nothing is created in it or over it;
    - no such database: created on this registration when it has `autoCreateDatabases`, otherwise the asset
      goes in the registration's fallback database and keeps the real folder as its location."""
    (valid, _) = validate({'databaseId': {'value': database_folder, 'validator': 'ID'}})
    if not valid:
        return FolderDatabase('reject', reason=REJECTED_REASON_INVALID_DATABASE_ID)
    if database_id_reserved_on(registration, database_folder):
        return FolderDatabase('reject', reason=REJECTED_REASON_RESERVED_DATABASE_ID)
    if not database_id_creatable(database_folder):
        return FolderDatabase('reject', reason=REJECTED_REASON_INVALID_DATABASE_ID)
    database, archived = lookup_database_row(database_folder)
    if database:
        assigned_id = str(database.get('defaultBucketId') or '')
        assigned = assigned_id == bucket_id or same_registration(
            registration_row(assigned_id) if assigned_id else None, registration)
        if assigned:
            return FolderDatabase('use', database_id=database_folder)
        return FolderDatabase('reject', reason=REJECTED_REASON_DATABASE_ON_OTHER_BUCKET)
    if archived:
        return FolderDatabase('reject', reason=REJECTED_REASON_ARCHIVED_DATABASE)
    if (registration or {}).get('autoCreateDatabases') is True:
        return FolderDatabase('create', database_id=database_folder)
    return FolderDatabase('fallback')


def create_folder_database(bucket_id: str, database_id: str, registration: Optional[Dict]) -> FolderDatabase:
    """Create the database a `{databaseId}/{assetId}` registration's folder names (`autoCreateDatabases`), on this
    registration, with an audit record of the system action. A database created this way has no constraint of
    its own, so only roles whose constraints already match its id reach it.

    Returns `use` with the database, or `reject` with a reason. When the create does not land because a
    concurrent write created the database a moment earlier, the folder's rules are read again: that database is
    used if it is assigned to this registration, and the record is rejected if they now reject it. A create that
    failed for another reason raises RecordRedrive (create_new_database), and so does one after which the
    database still cannot be used, so the record is retried instead of being dropped."""
    created = create_new_database(bucket_id, database_id)
    if created:
        _log_sync("databaseSync", "create", database_id=created)
        logger.info(f"Created database {created} on bucket registration {bucket_id} for a direct write")
        return FolderDatabase('use', database_id=created)
    again = folder_database(database_id, bucket_id, registration)
    if again.action in ('use', 'reject'):
        return again
    raise RecordRedrive(f"Database {database_id} was not created")


def lookup_asset_for_key(bucket_id: str, asset_id: str, base_prefix: str,
                         object_key: str) -> Tuple[Optional[Dict], List[Dict]]:
    """The live asset of this registration named by the key's first folder whose stored location holds the key.

    The same asset id can be held by assets of several databases in one registration. The first live row of
    `(bucketId, assetId)` answers when its stored location holds the key; otherwise every live row of the id in
    this registration is read and the one whose stored location holds the key is used, the deepest when
    several do. Returns `(row, [])`, `(None, [])` when no row holds the key, or `(None, rows)` when two or more
    rows hold it at one location. A read that fails raises RecordRedrive.
    """
    first = lookup_asset(bucket_id, asset_id)
    if not first:
        return None, []
    if contains(asset_location_of(first, base_prefix, asset_id), object_key):
        return first, []
    holding = []
    for row in asset_id_rows(asset_id):
        if (str(row.get('bucketId') or '') != bucket_id
                or str(row.get('databaseId') or '').endswith(ARCHIVED_DATABASE_SUFFIX)):
            continue
        location = asset_location_of(row, base_prefix, asset_id)
        if contains(location, object_key):
            holding.append((location, row))
    if not holding:
        logger.info(f"No live asset {asset_id} of bucket {bucket_id} holds {object_key} at its stored location; "
                    "resolving by location")
        return None, []
    deepest = max(len(location) for location, _ in holding)
    at_deepest = [row for location, row in holding if len(location) == deepest]
    if len(at_deepest) > 1:
        logger.info(f"{len(at_deepest)} live assets {asset_id} of bucket {bucket_id} hold {object_key} at one location")
        return None, at_deepest
    return at_deepest[0], []


def auto_create_refusal(asset_table, bucket_name: str, location: str) -> Optional[str]:
    """Why an auto-created asset may not take `location`, or None when the location index shows no
    asset sharing a key with it. Read only once the index is ready. When the index cannot answer for
    the location (more candidate locations than it checks, or a lookup that does not finish within its
    page limit), the answer is None and createAsset's own ownership check decides, as before the index."""
    try:
        conflicts = find_conflicts(asset_table, bucket_name, location)
    except (LocationTooDeepError, RuntimeError) as e:
        logger.warning(f"The location index cannot check {location} for an auto-created asset ({e}); "
                       "createAsset's ownership check decides")
        return None
    if conflicts:
        owners = [f"{c.database_id}:{c.asset_id} at {c.location}" for c in conflicts[:5]]
        return f"its location overlaps existing assets {owners}"
    return None


def resolve_by_location(asset_table, bucket_name: str, object_key: str, include_archived: bool = False,
                        use_cache: bool = True) -> Optional[Resolution]:
    """`resolve_owner`'s answer for a key, or None when the location index cannot answer for it (more
    candidate locations than it resolves, or a lookup that does not finish within its page limit). The
    caller then attributes the key as it did before the index."""
    try:
        resolution = resolve_owner(asset_table, bucket_name, object_key, include_archived=include_archived,
                                   use_cache=use_cache)
    except RuntimeError as e:
        logger.warning(f"The location index cannot resolve {object_key} in bucket {bucket_name}: {e}")
        return None
    return None if resolution.status == RESOLVED_TOO_DEEP else resolution


def held_by_another_location(asset_table, bucket_name: str, asset_row: Dict, location: str, object_key: str,
                             use_cache: bool = True) -> bool:
    """Whether a stored location other than `asset_row`'s own holds `object_key`: the location of another
    asset nested in `location` (live or archived), or another live asset stored at `location` itself. The
    deepest stored location that contains a key owns it, so the first-folder fast path then does not decide
    and the location index names the owner (D10). One location-index query on `location`, reused for a few
    seconds in this container (`use_cache` False reads it fresh). It is read at any time, as bucket sync reads
    the index for every key: a hit counts before the backfill marker exists too, and a miss before it proves
    nothing, so the first folder decides as before. A location the index cannot list within its page limit
    counts as held elsewhere, and the owner lookup, which reads a bounded set of candidates, decides."""
    owner = (str(asset_row.get('databaseId') or ''), str(asset_row.get('assetId') or ''))
    nested = nested_locations_of(asset_table, bucket_name, location, asset_table_name=asset_table_name,
                                 owner=owner, include_shared=True, index_hits_any_time=True, use_cache=use_cache)
    return nested.source != "index" or nested.holder(object_key) is not None


def folder_holds_other_objects(bucket_name: str, folder: str, object_key: str) -> bool:
    """Whether anything besides `object_key` is stored under `folder` (one short listing)."""
    response = s3_client.list_objects_v2(Bucket=bucket_name, Prefix=folder, MaxKeys=2)
    return any(item.get('Key') != object_key for item in (response.get('Contents') or []))


def _sync_file_path(object_key: str, prefix: str, asset_id: str) -> str:
    """The asset-relative file path in the form the API records name a file ('/dir/file.ext'): '/' + the key
    after the asset's folder, so '{assetId}//x' is '//x', the listed path (#1977)."""
    return "/" + extract_relative_file_path(object_key, prefix, asset_id)


def _written_by_vams(object_metadata) -> bool:
    """Whether an object was written through VAMS (an upload, copy, move, revert, archive or pipeline
    output), which stamps its change source on the object; those writes are recorded by the action
    that made them. A direct write to the bucket carries no change source, or the direct one."""
    source = (object_metadata or {}).get(VAMS_CHANGE_SOURCE_METADATA_KEY)
    return bool(source) and source != VAMS_CHANGE_SOURCE_DIRECT


def _log_sync(action: str, operation: str, **kwargs) -> None:
    """Record a bucket sync action of the invocation being served (the actor is the system)."""
    ctx = current_audit_context()
    if ctx is not None:
        log_action(ctx.event, action, details={"source": "bucketSync", "operation": operation}, **kwargs)


def validate_asset_id(asset_id: str) -> bool:
    """
    Validate asset ID format using the common validator
    
    Args:
        asset_id: The asset ID to validate
        
    Returns:
        bool: True if valid, False otherwise
    """
    # Use the common validator for ASSET_ID
    (valid, _) = validate({
        'assetId': {
            'value': asset_id,
            'validator': 'ASSET_ID'
        }
    })
    
    return valid

def get_bucket_id(bucket_name: str, prefix: str) -> Optional[str]:
    """
    Get bucket ID from S3 asset buckets table
    
    Args:
        bucket_name: The S3 bucket name
        prefix: The prefix in the bucket
        
    Returns:
        str: Bucket ID if found, None otherwise
    """
    # The prefix as the deploy-time custom resource stores it: exactly one trailing slash, and '/'
    # for the bucket root.
    trimmed_prefix = (prefix or '').rstrip('/')
    prefix = f"{trimmed_prefix}/" if trimmed_prefix else '/'

    # Check cache first
    cache_key = f"{bucket_name}:{prefix}"
    cached_result = s3_buckets_cache.get(cache_key)
    if cached_result is not None:
        logger.info(f"Cache hit for bucket {bucket_name} with prefix {prefix}")
        return cached_result
    
    try:
        # Query the S3 asset buckets table, paged to the end
        table = dynamodb.Table(s3_asset_buckets_table)
        query_kwargs = {
            'IndexName': "bucketNameGSI",
            'KeyConditionExpression': Key('bucketName').eq(bucket_name) & Key('baseAssetsPrefix').eq(prefix),
        }
        items = []
        while True:
            response = table.query(**query_kwargs)
            items.extend(response.get('Items', []))
            if 'LastEvaluatedKey' not in response:
                break
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']

        # A retired row (its registration left the configuration) answers no lookup, and a row that
        # duplicates another comes after it, so the registration that answers is the same on every
        # call.
        # A configuration row answers before a run-time row of the same pair (one can exist next to it until
        # the next deploy adopts it), so the static path reads its own row.
        registrations = sorted(active_registrations(items),
                               key=lambda row: 1 if registration_source(row) == SOURCE_RUNTIME else 0)
        if registrations:
            primaries = [r for r in registrations if not r.get(REGISTRATION_DUPLICATE_OF_FIELD)]
            if len(primaries) > 1:
                logger.error(f"{len(primaries)} bucket registrations answer for bucket {bucket_name} prefix "
                             f"{prefix}; using {registrations[0].get('bucketId')}. Deploy again so the "
                             "registration table is rewritten from the configuration.")
            bucket_id = registrations[0].get('bucketId')
            is_versioning_enabled = registrations[0].get('isVersioningEnabled', False)
            
            # Cache the result
            s3_buckets_cache.set(cache_key, bucket_id)
            s3_buckets_cache.set(f"{bucket_id}:versioning", is_versioning_enabled)
            
            return bucket_id
        
        return None
    except Exception as e:
        logger.exception(f"Error getting bucket ID: {e}")
        return None

def registrations_of_bucket_name(bucket_name: str) -> List[Dict]:
    """Every registration row of one bucket (bucketNameGSI, paged), cached for the cache's TTL. A read
    that fails is logged and answers [] (the record is then skipped and still forwarded, as when
    get_bucket_id finds nothing)."""
    cache_key = f"registrations:{bucket_name}"
    cached = s3_buckets_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        table = dynamodb.Table(s3_asset_buckets_table)
        query_kwargs = {'IndexName': "bucketNameGSI", 'KeyConditionExpression': Key('bucketName').eq(bucket_name)}
        rows = []
        while True:
            response = table.query(**query_kwargs)
            rows.extend(response.get('Items', []))
            if 'LastEvaluatedKey' not in response:
                break
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    except Exception as e:
        logger.exception(f"Error reading the registrations of bucket {bucket_name}: {e}")
        return []
    s3_buckets_cache.set(cache_key, rows)
    return rows


# A run-time registration's rows read from the cache are trusted for an active row for at most this long; an
# older entry is read again (once per invocation and bucket), so a registration disabled or deleted while the
# container is warm stops adding files within this window instead of the cache's 60 seconds.
ACTIVE_ROW_CACHE_SECONDS = 5


def _bucket_rows_or_redrive(bucket_name: str, fresh: bool = False) -> Tuple[List[Dict], bool]:
    """Every registration row of one bucket for the run-time path, and whether they came from the cache.
    `fresh` reads the table even when the cache holds the rows. A read that fails raises RecordRedrive:
    the run-time path drops a record it finds no active row for, so a guess would lose the record."""
    cache_key = f"registrations:{bucket_name}"
    if not fresh:
        cached = s3_buckets_cache.get(cache_key)
        if cached is not None:
            return cached, True
    try:
        table = dynamodb.Table(s3_asset_buckets_table)
        query_kwargs = {'IndexName': "bucketNameGSI", 'KeyConditionExpression': Key('bucketName').eq(bucket_name)}
        rows = []
        while True:
            response = table.query(**query_kwargs)
            rows.extend(response.get('Items', []))
            if 'LastEvaluatedKey' not in response:
                break
            query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    except Exception as e:
        logger.error(f"Could not read the registrations of bucket {bucket_name}; the record is redriven: "
                     f"{type(e).__name__}")
        raise RecordRedrive(f"Could not read the registrations of bucket {bucket_name}")
    s3_buckets_cache.set(cache_key, rows)
    return rows, False


def runtime_registration(bucket_name: str, object_key: str) -> Tuple[Optional[Dict], str]:
    """The registration row an object belongs to on the run-time path and why it is dropped: `(row, '')`
    for an active run-time row, `(row or None, reason)` otherwise (common.runtimeBucketEvents). A drop
    decided from cached rows is checked once per invocation and bucket against a fresh read, so a
    registration enabled, adopted or revived while the container was warm is seen at once. An active row
    from a cache entry older than ACTIVE_ROW_CACHE_SECONDS is checked the same way, so a registration
    disabled or deleted while the container was warm stops adding files within that window."""
    rows, cached = _bucket_rows_or_redrive(bucket_name)
    row = location_registration(bucket_name, object_key, rows)
    reason = runtime_drop_reason(row)
    stale_active = (not reason and cached
                    and (s3_buckets_cache.age(f"registrations:{bucket_name}") or 0) > ACTIVE_ROW_CACHE_SECONDS)
    if (reason or stale_active) and cached and bucket_name not in _fresh_bucket_reads:
        _fresh_bucket_reads.add(bucket_name)
        rows, _ = _bucket_rows_or_redrive(bucket_name, fresh=True)
        row = location_registration(bucket_name, object_key, rows)
        reason = runtime_drop_reason(row)
    if row and not reason and row.get('bucketId'):
        s3_buckets_cache.set(f"{row['bucketId']}:versioning", row.get('isVersioningEnabled', False))
        s3_buckets_cache.set(f"bucket_info:{row['bucketId']}", row)
    return row, reason


def static_path_registration(bucket_name: str, prefix: str, bucket_id: str,
                             row: Optional[Dict]) -> Tuple[Optional[Dict], str]:
    """The static path's registration row for its own bucket and prefix, with its bucketId: `row` when it
    is a configuration row, else read again past the cache (a row adopted while the container was warm),
    and (None, '') when the pair's row is still a run-time row, whose records the run-time path serves."""
    if registration_source(row) != SOURCE_RUNTIME:
        return row, bucket_id
    trimmed = (prefix or '').rstrip('/')
    s3_buckets_cache.delete(f"{bucket_name}:{trimmed}/" if trimmed else f"{bucket_name}:/")
    s3_buckets_cache.delete(f"bucket_info:{bucket_id}")
    fresh_id = get_bucket_id(bucket_name, prefix)
    fresh_row = registration_row(fresh_id) if fresh_id else None
    if fresh_row and registration_source(fresh_row) != SOURCE_RUNTIME:
        return fresh_row, fresh_id
    return None, ''


def pair_has_runtime_row(bucket_name: str, prefix: str) -> bool:
    """Whether a run-time registration row (in any state) exists for this bucket and prefix. The static
    path asks only when the pair has no active row; a read that fails answers False (the record is then
    handled as before)."""
    try:
        response = dynamodb.Table(s3_asset_buckets_table).query(
            IndexName="bucketNameGSI",
            KeyConditionExpression=Key('bucketName').eq(bucket_name) & Key('baseAssetsPrefix').eq(
                location_prefix(prefix)))
        items = response.get('Items') if isinstance(response, dict) else None
    except Exception as e:
        logger.warning(f"Could not read the registrations of bucket {bucket_name}: {type(e).__name__}")
        return False
    return any(isinstance(item, dict) and registration_source(item) == SOURCE_RUNTIME for item in items or [])


def record_validation_probe(row: Dict, run_id: str, record: Dict, field: str) -> bool:
    """Record a validation probe event on its registration row (common.runtimeBucketEvents.probe_update).
    A row whose current run is another one is left as it is (False). A write that fails otherwise raises
    RecordRedrive, so the probe is received again within the run's wait."""
    if not run_id:
        return False
    try:
        dynamodb.Table(s3_asset_buckets_table).update_item(
            **probe_update(row, "bucketName:baseAssetsPrefix", run_id, field,
                           probe_entry(record, utc_now().isoformat() + "Z")))
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            logger.info(f"Validation probe of run {run_id} on registration {row.get('bucketId')} is not the "
                        "row's current run; not recorded")
            return False
        logger.error(f"Validation probe of run {run_id} could not be recorded: {type(e).__name__}")
        raise RecordRedrive(f"Validation probe of run {run_id} not recorded")


def registration_for_key(bucket_name: str, object_key: str) -> Optional[Dict]:
    """The registration an object belongs to: the active registration of its bucket with the longest
    prefix that holds the key (common.bucketRegistrations.find_registration), or None."""
    registration = find_registration(bucket_name, object_key, registrations_of_bucket_name(bucket_name))
    if registration and registration.get('bucketId'):
        s3_buckets_cache.set(f"{registration['bucketId']}:versioning",
                             registration.get('isVersioningEnabled', False))
    return registration


def default_sync_database_id(bucket_id: str) -> Optional[str]:
    """The registration's fallback database for bucket sync: the row's `defaultSyncDatabaseId`, or this
    function's DEFAULT_DATABASE_ID for a row that does not carry it yet."""
    row = get_bucket_info_from_bucket_id(bucket_id) if bucket_id else None
    value = (row or {}).get('defaultSyncDatabaseId') if isinstance(row, dict) else None
    if isinstance(value, str) and value:
        return value
    return database_id or None


def is_versioning_enabled(bucket_id: str) -> bool:
    """
    Check if versioning is enabled for a bucket
    
    Args:
        bucket_id: The bucket ID
        
    Returns:
        bool: True if versioning is enabled, False otherwise
    """
    # Check cache first
    cache_key = f"{bucket_id}:versioning"
    cached_result = s3_buckets_cache.get(cache_key)
    if cached_result is not None:
        return cached_result
    
    # The table's key is bucketId plus bucketName:baseAssetsPrefix, so the row is read by a query on
    # bucketId (get_bucket_info_from_bucket_id), never by a get_item that names bucketId alone: that is
    # refused with a ValidationException and made this answer False for every bucket (#1994).
    registration = get_bucket_info_from_bucket_id(bucket_id)
    if registration is None:
        return False

    versioning_enabled = bool(registration.get('isVersioningEnabled', False))

    # Cache the result
    s3_buckets_cache.set(cache_key, versioning_enabled)

    return versioning_enabled

def is_file_archived(bucket: str, key: str, version_id: str = None) -> bool:
    """Determine if file is archived based on S3 delete markers.

    Delegates to the shared head_object-based helper, which is O(1) per check
    regardless of how many versions the key has.
    """
    return is_object_version_archived(bucket, key, version_id, client=s3_client)

def object_still_exists(bucket_name: str, object_key: str) -> bool:
    """Return True if the S3 object still exists (has a live current version).

    Used to guard asset auto-creation: an ObjectCreated event can be delivered
    (or redelivered under SQS at-least-once) after the object — and its asset —
    were deleted, which would otherwise recreate an empty ghost asset. A missing
    object (404) or a current delete marker (405 MethodNotAllowed) means the file
    is gone. On any other/unexpected error, fail open (return True) so a transient
    S3 error never suppresses legitimate ingestion of a genuinely new file.

    On a 404, retry with the alternative encoding (decoded <-> raw), so a genuinely new upload whose
    filename contains a '+' (e.g. BACC66K41F158AM+---.CATPart) is not mistaken
    for a deleted object when the event pipeline delivered the other shape.
    """
    try:
        s3_client.head_object(Bucket=bucket_name, Key=object_key)
        return True
    except ClientError as e:
        code = e.response.get('Error', {}).get('Code', '')
        if code == '405':
            # Current version is a delete marker — archived/gone regardless of
            # encoding, so do not run the +/space fallback.
            return False
        if code in ('404', 'NoSuchKey', 'NotFound'):
            alt_key = urllib.parse.unquote_plus(object_key)
            if alt_key == object_key:
                alt_key = urllib.parse.quote(object_key, safe="/+")
            if alt_key == object_key:
                return False  # nothing else to try
            try:
                s3_client.head_object(Bucket=bucket_name, Key=alt_key)
                return True
            except ClientError as e2:
                code2 = e2.response.get('Error', {}).get('Code', '')
                if code2 in ('404', 'NoSuchKey', 'NotFound'):
                    return False
                logger.warning(f"Unexpected error checking existence of {alt_key}; failing open: {e2}")
                return True
            except Exception as e2:
                logger.warning(f"Unexpected error checking existence of {alt_key}; failing open: {e2}")
                return True
        logger.warning(f"Unexpected error checking existence of {object_key}; failing open: {e}")
        return True
    except Exception as e:
        logger.warning(f"Unexpected error checking existence of {object_key}; failing open: {e}")
        return True

def is_object_permanently_deleted(bucket_name: str, object_key: str) -> bool:
    """Return True only when no versions or delete markers remain for the key.

    Distinguishes a permanent delete (all versions removed — metadata cleanup is
    safe) from an archive (delete marker over live versions — reversible, so
    metadata must be preserved). Fails closed: on any error, treat the object as
    NOT permanently deleted so metadata is never destroyed on uncertainty.
    """
    try:
        response = s3_client.list_object_versions(
            Bucket=bucket_name,
            Prefix=object_key,
            MaxKeys=25
        )
        for version in response.get('Versions', []):
            if version.get('Key') == object_key:
                return False
        for marker in response.get('DeleteMarkers', []):
            if marker.get('Key') == object_key:
                return False
        return True
    except Exception as e:
        logger.warning(f"Error checking version state for {object_key}; preserving metadata: {e}")
        return False


def determine_asset_type(assetId, bucket, prefix, nested: Optional[NestedLocations] = None):
    """Determine the asset type based on S3 contents, as the upload path does
    (uploadFile.determine_asset_type): a sample of the objects the location holds (`held_objects`, at
    most ASSET_TYPE_DETECTION_SAMPLE_SIZE per listing), folder markers and archived files left out."""
    try:
        logger.info(f"Determining asset type from bucket: {bucket}, prefix: {prefix}")

        def sample(list_prefix, cap):
            limit = min(cap or ASSET_TYPE_DETECTION_SAMPLE_SIZE, ASSET_TYPE_DETECTION_SAMPLE_SIZE)
            return s3_client.list_objects_v2(Bucket=bucket, Prefix=list_prefix, MaxKeys=limit).get('Contents', [])

        contents = list(held_objects(prefix, sample)) if prefix else sample(prefix, None)

        # Filter out archived files
        non_archived_files = []
        file_count = 0
        for item in contents:
            if (item['Key'].endswith('/') or (prefix and not contains(prefix, item['Key']))
                    or (nested and not nested.keep(item['Key']))):
                # Skip folder markers, keys the location does not hold and keys a nested asset's location holds
                continue

            try:
                # Check if file is archived using the new method
                if not is_file_archived(bucket, item['Key']):
                    non_archived_files.append(item)
                    file_count += 1

                    # Short circuit if we've found more than one file
                    if file_count > 1:
                        logger.info(f"Found multiple files, short-circuiting and returning 'folder'")
                        return 'folder'
            except Exception as e:
                logger.warning(f"Error checking if file {item['Key']} is archived: {e}")
                # If we can't check archive status, include the file by default
                non_archived_files.append(item)
                file_count += 1
                if file_count > 1:
                    return 'folder'

        if file_count == 0:
            logger.info("No non-archived files found, returning None")
            return None  # No files found
        else:  # file_count == 1
            # Extract file extension from the single file
            file_key = non_archived_files[0]['Key']
            file_name = os.path.basename(file_key)
            
            # Skip if the file is just a folder marker
            if file_name == '':
                logger.info("Single object is a folder marker, returning 'folder'")
                return 'folder'
                
            if '.' in file_name:
                extension = '.' + file_name.split('.')[-1].lower()  # Convert to lowercase for consistency
                logger.info(f"Determined asset type as file with extension: {extension}")
                return extension
            else:
                logger.info("Determined asset type as unknown (no file extension)")
                return 'unknown'
    except Exception as e:
        logger.exception(f"Error determining asset type: {e}")
        return None
    
def update_asset_type(bucket_id: str, asset_id: str, bucket_name: str, asset_base_key: str,
                      asset_data: Optional[Dict] = None, database_id: Optional[str] = None) -> bool:
    """
    Update asset type based on bucket contents
    
    Args:
        bucket_id: The bucket ID
        asset_id: The asset ID
        bucket_name: The S3 bucket name
        asset_base_key: The asset's stored location in S3 (a folder, or a single-file key)
        asset_data: The live asset row when the caller already read it; read here otherwise
        database_id: The asset's (live) database, when the caller knows it: the row is then read by its key.
            Without it the row is the first live row of the id in the registration (BucketIdGSI), which is
            the asset only where an id is unique in the registration (an `{assetId}` registration)
        
    Returns:
        bool: True if updated successfully, False otherwise
    """
    try:
        # Look up asset in DynamoDB unless the caller already holds the live row
        if asset_data is None or str(asset_data.get('databaseId', '')).endswith('#deleted'):
            if database_id:
                asset_data = next((row for row in database_asset_id_rows(database_id, asset_id)
                                   if row.get('databaseId') == database_id), None)
            else:
                asset_data = lookup_asset(bucket_id, asset_id)
        if not asset_data:
            logger.warning(f"Asset {asset_id} not found in bucket {bucket_id}, cannot update asset type")
            return False
        
        # Determine asset type from the keys the asset owns (not a nested asset's)
        nested = nested_locations_for_asset_type(dynamodb.Table(asset_table_name), asset_data, bucket_name,
                                                 asset_base_key, asset_table_name=asset_table_name)
        asset_type = determine_asset_type(asset_id, bucket_name, asset_base_key, nested=nested)
        logger.info(f"Asset type determined for asset {asset_id}: {asset_type}")
        
        # Update asset type if it has changed
        current_asset_type = asset_data.get('assetType')
        if asset_type and asset_type != current_asset_type:
            logger.info(f"Updating asset type for {asset_id} from {current_asset_type} to {asset_type}")

            if not _update_asset_type_attribute(bucket_id, asset_id, asset_data['databaseId'], asset_type):
                return False

            # Update cache
            cache_key = f"{bucket_id}:{asset_id}"
            asset_data['assetType'] = asset_type
            asset_cache.set(cache_key, asset_data)

            return True
        elif not asset_type and not current_asset_type:
            # If both are None/empty, set to 'none'
            logger.info(f"Setting default asset type 'none' for {asset_id}")

            if not _update_asset_type_attribute(bucket_id, asset_id, asset_data['databaseId'], 'none'):
                return False

            # Update cache
            cache_key = f"{bucket_id}:{asset_id}"
            asset_data['assetType'] = 'none'
            asset_cache.set(cache_key, asset_data)

            return True

        logger.info(f"Asset type for {asset_id} remains unchanged: {current_asset_type}")
        return True
    except Exception as e:
        logger.exception(f"Error updating asset type: {e}")
        return False


def _update_asset_type_attribute(bucket_id: str, asset_id: str, database_id: str, asset_type: str) -> bool:
    """Set assetType on an existing asset record.

    The update is conditional on the record still existing: the asset may have
    been archived or deleted (moved out of this databaseId partition) between
    the cached lookup and this update, and an unconditional update_item would
    re-create a phantom record containing only the key and assetType.

    Args:
        bucket_id: The bucket ID (for cache invalidation)
        asset_id: The asset ID
        database_id: The databaseId partition the asset was looked up in
        asset_type: The asset type value to set

    Returns:
        bool: True if updated, False if the record no longer exists
    """
    table = dynamodb.Table(asset_table_name)
    try:
        table.update_item(
            Key={
                'databaseId': database_id,
                'assetId': asset_id
            },
            UpdateExpression="SET assetType = :assetType",
            ConditionExpression="attribute_exists(assetId)",
            ExpressionAttributeValues={
                ':assetType': asset_type
            }
        )
        return True
    except ClientError as e:
        if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
            # Asset moved (archived/deleted) since the cached lookup - drop the
            # stale cache entries so later events re-query the current location
            logger.warning(
                f"Asset {asset_id} no longer exists in {database_id}; "
                "skipping asset type update and invalidating cache"
            )
            asset_cache.delete(f"{bucket_id}:{asset_id}")
            asset_cache.delete(f"{bucket_id}:{asset_id}:archived")
            return False
        raise

def _cached_asset_still_exists(cached: Dict, asset_id: str) -> bool:
    """Whether the live row a cache entry holds still exists: one `GetItem` on its key, consistent, key only.
    A read that fails answers False, so the caller reads the index instead of trusting the entry."""
    database_id = cached.get('databaseId')
    if not database_id:
        return False
    try:
        response = dynamodb.Table(asset_table_name).get_item(
            Key={'databaseId': database_id, 'assetId': asset_id},
            ConsistentRead=True, ProjectionExpression='assetId')
        return bool(response.get('Item'))
    except Exception as e:
        logger.warning(f"Could not confirm the cached asset {database_id}/{asset_id}; reading the index: {e}")
        return False


def lookup_asset(bucket_id: str, asset_id: str) -> Optional[Dict]:
    """
    Look up asset in DynamoDB
    
    Args:
        bucket_id: The bucket ID
        asset_id: The asset ID
        
    Returns:
        dict: Asset data if found, None otherwise
    """
    # Check cache first
    cache_key = f"{bucket_id}:{asset_id}"
    cached_result = asset_cache.get(cache_key)
    if cached_result is not None:
        # A permanent delete runs in another function and cannot clear this container's cache, so a cached row
        # is confirmed with one strongly consistent read of its key before it is trusted (#1999): a row that is
        # gone is evicted and the lookup goes on to the index, so a new file is never attributed to an asset
        # that was deleted a moment ago.
        if _cached_asset_still_exists(cached_result, asset_id):
            logger.info(f"Cache hit for asset {asset_id} in bucket {bucket_id}")
            return cached_result
        asset_cache.delete(cache_key)
    
    try:
        # Query the asset table using the GSI. The GSI matches records in BOTH
        # the live and archived ({databaseId}#deleted) partitions — only a live
        # record counts here, otherwise an archived asset would be treated as
        # active (and its archived databaseId would leak into metadata keys).
        table = dynamodb.Table(asset_table_name)
        response = table.query(
            IndexName="BucketIdGSI",
            KeyConditionExpression=Key('bucketId').eq(bucket_id) & Key('assetId').eq(asset_id)
        )

        for item in response.get('Items', []):
            if not item.get('databaseId', '').endswith('#deleted'):
                # Cache the result
                asset_cache.set(cache_key, item)
                return item

        return None
    except Exception as e:
        logger.exception(f"Error looking up asset: {e}")
        return None

def lookup_archived_asset(bucket_id: str, asset_id: str) -> Optional[Dict]:
    """
    Look up archived asset in DynamoDB (with #deleted suffix in databaseId)
    
    Args:
        bucket_id: The bucket ID
        asset_id: The asset ID
        
    Returns:
        dict: Archived asset data if found, None otherwise
    """
    # Check cache first
    cache_key = f"{bucket_id}:{asset_id}:archived"
    cached_result = asset_cache.get(cache_key)
    if cached_result is not None:
        logger.info(f"Cache hit for archived asset {asset_id} in bucket {bucket_id}")
        return cached_result
    
    try:
        # Query the asset table using the GSI
        table = dynamodb.Table(asset_table_name)
        response = table.query(
            IndexName="BucketIdGSI",
            KeyConditionExpression=Key('bucketId').eq(bucket_id) & Key('assetId').eq(asset_id)
        )
        
        # Filter for archived assets (databaseId ends with #deleted)
        for item in response.get('Items', []):
            if item.get('databaseId', '').endswith('#deleted'):
                logger.info(f"Found archived asset {asset_id} in bucket {bucket_id}")
                # Cache the result
                asset_cache.set(cache_key, item)
                return item
        
        return None
    except Exception as e:
        logger.exception(f"Error looking up archived asset: {e}")
        return None

def lookup_archived_database(database_id: str) -> Optional[Dict]:
    """
    Look up archived database in DynamoDB (with #deleted suffix)
    
    Args:
        database_id: The database ID (without #deleted suffix)
        
    Returns:
        dict: Archived database data if found, None otherwise
    """
    # Check cache first
    cache_key = f"database:{database_id}:archived"
    cached_result = database_cache.get(cache_key)
    if cached_result is not None:
        logger.info(f"Cache hit for archived database {database_id}")
        return cached_result
    
    try:
        table = dynamodb.Table(db_table_name)
        archived_db_id = f"{database_id}#deleted"
        response = table.get_item(Key={'databaseId': archived_db_id})
        
        if 'Item' in response:
            logger.info(f"Found archived database {database_id}")
            # Cache the result
            database_cache.set(cache_key, response['Item'])
            return response['Item']
        
        return None
    except Exception as e:
        logger.exception(f"Error looking up archived database: {e}")
        return None

def lookup_databases(bucket_id: str) -> List[Dict]:
    """
    Look up LIVE databases by bucket ID

    A soft-deleted database keeps its row with `#deleted` appended to its databaseId, and the scan
    matches it just as readily as a live one. The caller uses `matching_databases[0]` when the
    configured default is not among the results, so an ingested object could be written into a deleted
    database — where it is invisible to every list and unreachable through the API, with the sync logged
    as successful. Filtering here rather than at the call site keeps every caller safe, and matches how
    the rest of this module already treats the suffix (see the archived-asset lookups below).

    Args:
        bucket_id: The bucket ID

    Returns:
        list: List of live database data
    """
    try:
        # Scan the database table for matching bucket ID, paging to exhaustion.
        #
        # A FilterExpression is applied AFTER each 1 MB page is read, so a single call is not a lookup:
        # empty (or partial) Items alongside a LastEvaluatedKey is the normal shape for "the match is on
        # a later page". Stopping at the first page is a false negative that grows with the table, and
        # the caller does not treat a miss as an error — it mints a NEW databaseId with a hash suffix
        # (see create_new_database below) and ingests the object there. So the object lands in a
        # database nobody expects, and the sync is logged as successful.
        table = dynamodb.Table(db_table_name)
        databases = []
        scan_kwargs = {'FilterExpression': Key('defaultBucketId').eq(bucket_id)}
        while True:
            response = table.scan(**scan_kwargs)
            databases.extend(
                db for db in response.get('Items', [])
                if not str(db.get('databaseId', '')).endswith('#deleted')
            )
            # Presence, not truthiness: DynamoDB omits the key when the scan is exhausted and never
            # returns a falsy one, so `in` is the accurate test — and the one that terminates against an
            # under-stubbed reader, where `.get(...)` returns a truthy MagicMock on every iteration.
            if 'LastEvaluatedKey' not in response:
                break
            scan_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']

        # Cache each database individually by databaseId
        for db in databases:
            if 'databaseId' in db:
                cache_key = f"database:{db['databaseId']}"
                database_cache.set(cache_key, db)
        
        return databases
    except Exception as e:
        logger.exception(f"Error looking up databases: {e}")
        return []

# The description of a database bucket sync creates: users who can read the database see it, so it names no registration id
AUTO_CREATED_DATABASE_DESCRIPTION = "Created by bucket sync"
# createDatabase.create_database's answer when the database id is taken (its conditional put failed)
DATABASE_ALREADY_EXISTS_MESSAGE = "Database already exists"


def create_new_database(bucket_id: str, database_id: str) -> Optional[str]:
    """
    Create a new database
    
    Args:
        bucket_id: The bucket ID
        database_id: The database ID
        
    Returns:
        str: Database ID if created successfully, None when the create rules refuse it or the database already
        exists (a concurrent write created it)

    Raises:
        RecordRedrive: the create failed for any other reason (a database write that did not land), so the
            record is retried instead of being dropped.
    """
    try:
        # Create database request model
        request_model = CreateDatabaseRequestModel(
            databaseId=database_id,
            description=AUTO_CREATED_DATABASE_DESCRIPTION,
            defaultBucketId=bucket_id
        )
        
        # Create the database
        response = create_database(request_model)
        
        # Add the new database to the cache by databaseId
        new_db = {
            'databaseId': database_id,
            'description': AUTO_CREATED_DATABASE_DESCRIPTION,
            'defaultBucketId': bucket_id
        }
        cache_key = f"database:{database_id}"
        database_cache.set(cache_key, new_db)
        
        return response.databaseId
    except ValidationError as e:
        # The create rules refuse the request, so a retry would be refused too
        logger.error(f"Database {database_id} cannot be created: {e}")
        return None
    except VAMSGeneralErrorResponse as e:
        if str(e).endswith(DATABASE_ALREADY_EXISTS_MESSAGE):
            # A concurrent write created it a moment earlier; the caller reads it again
            logger.info(f"Database {database_id} already exists")
            return None
        logger.error(f"Database {database_id} was not created ({e}); the record is redriven")
        raise RecordRedrive(f"Database {database_id} was not created")
    except Exception as e:
        logger.exception(f"Error creating database {database_id}; the record is redriven: {e}")
        raise RecordRedrive(f"Database {database_id} was not created")

def registration_row(bucket_id: str) -> Optional[Dict]:
    """The registration row of a bucketId from the S3 asset buckets table, or None when there is none. Cached
    (`s3_buckets_cache`). A read that fails raises RecordRedrive, logged once here: the row carries the
    registration's layout, and a record read without it would be attributed with the `{assetId}` layout, which
    on a `{databaseId}/{assetId}` registration takes the database folder for an asset id (#1979)."""
    cache_key = f"bucket_info:{bucket_id}"
    cached_result = s3_buckets_cache.get(cache_key)
    if cached_result is not None:
        logger.info(f"Cache hit for bucket info {bucket_id}")
        return cached_result
    try:
        buckets_table = dynamodb.Table(s3_asset_buckets_table)
        bucket_response = buckets_table.query(
            KeyConditionExpression=Key('bucketId').eq(bucket_id)
        )
    except Exception as e:
        logger.error(f"Could not read bucket registration {bucket_id}; the record is redriven: {e}")
        raise RecordRedrive(f"Could not read bucket registration {bucket_id}")
    if bucket_response.get('Items'):
        bucket_info = bucket_response['Items'][0]
        s3_buckets_cache.set(cache_key, bucket_info)
        return bucket_info
    return None


def get_bucket_info_from_bucket_id(bucket_id: str) -> Optional[Dict]:
    """
    Get bucket information from S3 asset buckets table using bucket ID (registration_row), for the readers
    that go on without it: a read that fails gives None.

    Args:
        bucket_id: The bucket ID

    Returns:
        dict: Bucket information if found, None otherwise
    """
    try:
        return registration_row(bucket_id)
    except RecordRedrive:
        return None

def get_or_create_database_for_bucket(bucket_id: str, bucket_name: str, prefix: str) -> Optional[str]:
    """
    The database a new asset of an `{assetId}` registration goes in: the one database assigned to the
    registration, otherwise the registration's fallback database (get_or_create_fallback_database).
    Uses caching to prevent excessive DynamoDB calls.
    
    Args:
        bucket_id: The bucket ID
        bucket_name: The S3 bucket name
        prefix: The base prefix in the bucket
        
    Returns:
        str: Database ID if found or created successfully, None if archived or error
    """
    # Check cache for this registration. The registration is the bucketId: two registrations that
    # share a bucket name and prefix are kept apart.
    cache_key = f"db_for_bucket:{bucket_id}"
    cached_db_id = database_cache.get(cache_key)
    if cached_db_id is not None:
        logger.info(f"Cache hit for database for bucket registration {bucket_id}")
        return None if cached_db_id == ARCHIVED_DATABASE_CACHE_VALUE else cached_db_id
    
    # The databases assigned to this registration: their defaultBucketId is its bucketId.
    matching_databases = [db for db in lookup_databases(bucket_id) if db.get('defaultBucketId') == bucket_id]

    # Exactly one database assigned to this registration: that one. None, or several: the
    # registration's fallback database. Never an arbitrary one.
    if len(matching_databases) == 1:
        only_db_id = matching_databases[0]['databaseId']
        logger.info(f"Using database {only_db_id}, the one database assigned to bucket {bucket_name} prefix {prefix}")
        database_cache.set(cache_key, only_db_id)
        return only_db_id
    return _fallback_database(bucket_id, bucket_name, prefix, cache_key, matching_databases)


def get_or_create_fallback_database(bucket_id: str, bucket_name: str, prefix: str) -> Optional[str]:
    """
    The registration's fallback database: the configured default sync database (`defaultSyncDatabaseId`) when
    it is assigned to the registration, otherwise the registration's auto-generated database, created when
    missing and never recreated when archived. A new asset of a `{databaseId}/{assetId}` registration whose
    first folder names a database that does not exist goes here (without `autoCreateDatabases`), whatever
    databases are assigned to the registration (#1979, requirement 5). Cached apart from
    get_or_create_database_for_bucket, whose one-assigned-database rule it does not apply.

    Returns:
        str: Database ID if found or created successfully, None if archived or error
    """
    cache_key = f"fallback_db_for_bucket:{bucket_id}"
    cached_db_id = database_cache.get(cache_key)
    if cached_db_id is not None:
        logger.info(f"Cache hit for the fallback database of bucket registration {bucket_id}")
        return None if cached_db_id == ARCHIVED_DATABASE_CACHE_VALUE else cached_db_id
    matching_databases = [db for db in lookup_databases(bucket_id) if db.get('defaultBucketId') == bucket_id]
    return _fallback_database(bucket_id, bucket_name, prefix, cache_key, matching_databases)


def _database_assigned_to_registration(database: Optional[Dict], bucket_id: str) -> bool:
    """Whether a database row is assigned to this registration (its `defaultBucketId` is the bucketId, or the
    row of the registration this one duplicates). A database of another registration is not used."""
    assigned_id = str((database or {}).get('defaultBucketId') or '')
    if not assigned_id:
        return False
    return assigned_id == bucket_id or same_registration(registration_row(assigned_id), registration_row(bucket_id))


def _fallback_database(bucket_id: str, bucket_name: str, prefix: str, cache_key: str,
                       matching_databases: List[Dict]) -> Optional[str]:
    """The registration's fallback database, given the databases assigned to it (`matching_databases`): the
    configured default sync database when it is one of them, otherwise the auto-generated database below. The
    result is cached under `cache_key`."""
    # The registration's fallback database, read from its row.
    fallback_database_id = default_sync_database_id(bucket_id)
    default_db = next((db for db in matching_databases if db['databaseId'] == fallback_database_id), None)
    if default_db:
        logger.info(f"Using default database {fallback_database_id} for bucket {bucket_name} prefix {prefix}")
        database_cache.set(cache_key, default_db['databaseId'])
        return default_db['databaseId']
    if matching_databases:
        logger.info(f"{len(matching_databases)} databases are assigned to bucket {bucket_name} prefix {prefix} "
                    f"and the default sync database {fallback_database_id} is not one of them; using the bucket's "
                    "auto-generated database")
    if not fallback_database_id:
        logger.error(f"Bucket registration {bucket_id} ({bucket_name} prefix {prefix}) has no fallback database "
                     "(defaultSyncDatabaseId); no database is created for it")
        return None
    
    # No matching database found - need to create one
    # Generate unique database ID based on bucket and prefix (the bucket registration routes name the same id)
    unique_db_id = generated_fallback_database_id(fallback_database_id, bucket_name, prefix)
    
    # Check cache for this specific database ID
    db_cache_key = f"database:{unique_db_id}"
    cached_db = database_cache.get(db_cache_key)
    if cached_db is not None:
        if not _database_assigned_to_registration(cached_db, bucket_id):
            logger.warning(f"Database {unique_db_id} is not assigned to bucket registration {bucket_id}; not used")
            return None
        logger.info(f"Cache hit for database {unique_db_id}")
        # Cache the bucket/prefix mapping as well
        database_cache.set(cache_key, unique_db_id)
        return unique_db_id
    
    # Check if this database ID already exists (active)
    existing_db = None
    try:
        db_table = dynamodb.Table(db_table_name)
        response = db_table.get_item(Key={'databaseId': unique_db_id})
        existing_db = response.get('Item')
        if existing_db:
            # Cache the result
            database_cache.set(db_cache_key, existing_db)
    except Exception as e:
        logger.warning(f"Error checking for existing database: {e}")
    
    # If database exists and is active, use it
    if existing_db:
        if not _database_assigned_to_registration(existing_db, bucket_id):
            logger.warning(f"Database {unique_db_id} is not assigned to bucket registration {bucket_id}; not used")
            return None
        logger.info(f"Using existing database {unique_db_id} for bucket {bucket_name} prefix {prefix}")
        # Cache the bucket/prefix mapping
        database_cache.set(cache_key, unique_db_id)
        return existing_db['databaseId']
    
    # Check for archived version - DO NOT recreate if archived
    archived_db = lookup_archived_database(unique_db_id)
    if archived_db:
        logger.info(f"Database {unique_db_id} is archived, skipping creation")
        # Cache the fact that this database is archived, so the next miss is served from the cache
        database_cache.set(cache_key, ARCHIVED_DATABASE_CACHE_VALUE)
        return None
    
    # Create new database
    logger.info(f"Creating new database {unique_db_id} for bucket {bucket_name} prefix {prefix}")
    created_db_id = create_new_database(bucket_id, unique_db_id)
    
    # Cache the result if creation was successful
    if created_db_id:
        database_cache.set(cache_key, created_db_id)
        return created_db_id

    # The create did not land. When a concurrent sync worker created the database a moment earlier, read it
    # again (by key, consistent) and use it, as the look before the create would have: the record is not
    # dropped (#2211). A read that fails raises RecordRedrive (lookup_database_row).
    live_db, archived = lookup_database_row(unique_db_id)
    if live_db:
        if not _database_assigned_to_registration(live_db, bucket_id):
            logger.warning(f"Database {unique_db_id} is not assigned to bucket registration {bucket_id}; not used")
            return None
        logger.info(f"Using database {unique_db_id}, created by a concurrent write, for bucket {bucket_name} "
                    f"prefix {prefix}")
        database_cache.set(db_cache_key, live_db)
        database_cache.set(cache_key, unique_db_id)
        return unique_db_id
    if archived:
        logger.info(f"Database {unique_db_id} is archived, skipping creation")
        database_cache.set(cache_key, ARCHIVED_DATABASE_CACHE_VALUE)
    return None

# restore_archived_asset's outcome when the asset has neither an archived nor a live record any more
# (it was permanently deleted after the caller looked it up). The caller handles the key like any other
# key with no asset.
ARCHIVED_RECORD_GONE = object()


def restore_archived_asset(bucket_id: str, asset_id: str, archived_asset: Dict, bucket_name: Optional[str] = None):
    """Restore an archived asset record after a direct S3 upload to its prefix.

    `bucket_name` is the event's bucket, the bucket of `bucket_id`'s registration. The restored row gets
    the location index attributes from it when the archived row lacks them (`fill_location_attributes`).

    DynamoDB-only unarchive: the asset record moves back from the
    {databaseId}#deleted partition to the live partition. Previously archived
    files keep their S3 delete markers — the files now present under the prefix
    define the asset's contents; users unarchive individual old files via the
    file unarchive API as needed.

    Only the archived record as stored now is restored. ``archived_asset`` comes from an eventually
    consistent index read kept in a 60-second container cache, so the record is read again with a
    consistent read; when it is gone, nothing is written from the caller's image (#1799).

    Concurrency: a batch of ObjectCreated events for the same archived asset can
    race here. The live-partition write is conditional on no live record
    existing, and the archived-record delete is keyed exactly, so the restore
    happens once; losers treat the asset as already restored.

    Returns:
        The live database ID on success (or when already restored); ARCHIVED_RECORD_GONE when the
        asset has no archived and no live record (permanently deleted); None on error or when the
        asset's database has been deleted.
    """
    archived_db_id = archived_asset.get('databaseId', '')
    if not archived_db_id.endswith('#deleted'):
        logger.warning(f"Archived asset {asset_id} has unexpected databaseId {archived_db_id}")
        return None
    live_db_id = archived_db_id[:-len('#deleted')]

    try:
        table = dynamodb.Table(asset_table_name)

        # Only into a database that still exists; a deleted database's archived assets stay archived
        if not verify_database_exists(live_db_id):
            logger.warning(f"Not restoring archived asset {asset_id}: database {live_db_id} has been deleted")
            return None

        # Copy the archived row as stored now: the caller's image comes from an eventually consistent
        # index read and a container cache, and can predate a write to the row or its deletion.
        current = table.get_item(Key={'databaseId': archived_db_id, 'assetId': asset_id},
                                 ConsistentRead=True).get('Item')
        if not current:
            asset_cache.delete(f"{bucket_id}:{asset_id}")
            asset_cache.delete(f"{bucket_id}:{asset_id}:archived")
            # No archived row: a concurrent event restored it, or the asset was permanently deleted.
            live = table.get_item(Key={'databaseId': live_db_id, 'assetId': asset_id},
                                  ConsistentRead=True).get('Item')
            if live:
                logger.info(f"Asset {asset_id} already restored in {live_db_id} by a concurrent event")
                return live_db_id
            logger.info(f"Not restoring asset {asset_id}: its archived record no longer exists")
            return ARCHIVED_RECORD_GONE
        restored = {k: v for k, v in current.items()
                    if k not in ('status', 'archivedAt', 'archivedBy', 'archivedReason')}
        # A row the location index backfill has not reached gets the attributes on the copy.
        fill_location_attributes(restored, bucket_name)
        restored['databaseId'] = live_db_id
        restored['unarchivedAt'] = utc_now().isoformat()
        restored['unarchivedBy'] = SYSTEM_USER_ID
        restored['unarchivedReason'] = 'Auto-restored by bucket sync: new file uploaded directly to S3 under archived asset prefix'

        try:
            table.put_item(
                Item=restored,
                ConditionExpression='attribute_not_exists(databaseId) AND attribute_not_exists(assetId)'
            )
        except ClientError as e:
            if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                logger.info(f"Asset {asset_id} already restored in {live_db_id} by a concurrent event")
                asset_cache.delete(f"{bucket_id}:{asset_id}")
                asset_cache.delete(f"{bucket_id}:{asset_id}:archived")
                return live_db_id
            raise

        table.delete_item(Key={'databaseId': archived_db_id, 'assetId': asset_id})

        # Invalidate caches so subsequent events in this container see the live record
        asset_cache.delete(f"{bucket_id}:{asset_id}")
        asset_cache.delete(f"{bucket_id}:{asset_id}:archived")

        # Keep the database's asset count in sync (best-effort, matching the
        # API unarchive flow)
        try:
            update_asset_count(db_table_name, asset_table_name, {}, live_db_id)
        except Exception as e:
            logger.warning(f"Asset count update failed after restoring {asset_id}: {e}")

        # Record the auto-restore in asset history (best-effort)
        write_asset_history_record(
            live_db_id, asset_id, CHANGE_SOURCE_UNARCHIVE_DIRECT, SYSTEM_USER_ID,
            build_asset_snapshot(restored, unarchived_reason=restored.get('unarchivedReason'))
        )

        return live_db_id
    except Exception as e:
        logger.exception(f"Error restoring archived asset {asset_id}: {e}")
        return None


# The longest assetName and description an asset takes (CreateAssetRequestModel)
AUTO_CREATED_ASSET_NAME_MAX_LENGTH = 256
AUTO_CREATED_ASSET_DESCRIPTION_MAX_LENGTH = 256
# What stands in for each folder-name character the asset name rule refuses
AUTO_CREATED_ASSET_NAME_REPLACEMENT = "_"


def auto_created_asset_name(asset_id: str) -> str:
    """The name of the asset bucket sync creates for the first-level folder `asset_id` (#1813).

    The asset ID is the folder name, which the asset ID rule (`filename_pattern`) admits with commas,
    apostrophes and non-ASCII letters; the asset name rule (`object_name_pattern`) refuses those. The folder
    name is not trusted to satisfy the name rule: each character the rule refuses is replaced by `_`, one for
    one, so `site,a` is named `site_a` and a name the rule accepts is kept as it is.
    """
    name = "".join(character if object_name_regex.fullmatch(character) else AUTO_CREATED_ASSET_NAME_REPLACEMENT
                   for character in asset_id)
    return name[:AUTO_CREATED_ASSET_NAME_MAX_LENGTH]


def auto_created_asset_description(asset_id: str) -> str:
    """The description of the asset bucket sync creates for `asset_id`, cut to the description limit."""
    return f"Auto-created asset for {asset_id}"[:AUTO_CREATED_ASSET_DESCRIPTION_MAX_LENGTH]


def create_new_asset(bucket_id: str, database_id: str, asset_id: str,
                     location: Optional[str] = None) -> Optional[str]:
    """
    Create a new asset

    The asset ID is the folder name; the name and description are derived from it to the asset rules
    (`auto_created_asset_name`, `auto_created_asset_description`).

    Args:
        bucket_id: The bucket ID
        database_id: The database ID
        asset_id: The asset ID
        location: The folder the asset is created on, when it is not the one its database's registration
            derives (an asset of a `{databaseId}/{assetId}` registration placed in the fallback database keeps
            the folder that names another database)
        
    Returns:
        str: Asset ID if created successfully, None otherwise

    Raises:
        AssetIdInUseError: `database_id` already holds `asset_id`, live or archived. An asset with the id in
            another database does not stop the create.
        AssetLocationInUseError: another asset's location holds the folder.
        RecordRedrive: the id could not be checked.
    """
    # The folder name is a NEW asset id. Its last character must be one the rest
    # of the id admits, and it holds no two dots in a row; the shared ASSET_ID
    # rule stays broader so an id an earlier release stored (for example one
    # ending in '#', or '..x') stays addressable.
    if not new_asset_id_regex.fullmatch(asset_id):
        logger.warning(
            f"Bucket sync cannot create asset {asset_id!r}: a new asset ID ends with "
            "a letter, digit, underscore, comma, apostrophe or hyphen, and holds no two dots in a row"
        )
        return None
    # A folder name longer than the byte bound would make an asset no API route can address (#2588)
    if not new_asset_id_fits_byte_bound(asset_id):
        logger.warning(
            f"Bucket sync cannot create asset {asset_id!r}: the folder name is longer than "
            f"{NEW_ASSET_ID_MAX_UTF8_BYTES} bytes in UTF-8"
        )
        return None
    # A folder name with a control character (a tab, a newline) is refused as asset create refuses it; other
    # characters the asset id rule admits, non-ASCII ones included, create as before (#2152)
    if not asset_id.isprintable():
        logger.warning(
            f"Bucket sync cannot create asset {asset_id!r}: the folder name has a character that cannot be "
            "printed (a control character)"
        )
        return None
    holders = database_asset_id_rows(database_id, asset_id)
    if holders:
        raise AssetIdInUseError(asset_id, holders)
    asset_name = auto_created_asset_name(asset_id)
    description = auto_created_asset_description(asset_id)
    try:
        # Create asset request model
        request_model = CreateAssetRequestModel(
            databaseId=database_id,
            assetId=asset_id,
            assetName=asset_name,
            description=description,
            isDistributable=True,
            tags=[],
            **({'bucketExistingKey': location} if location else {})
        )
        
        # Create the asset
        # Note: We're passing an empty dict for claims_and_roles since this is a system operation.
        # AssetLocationInUseError (another asset's location holds the folder) reaches the caller.
        response = create_asset(request_model, {"tokens": [SYSTEM_USER_ID]}, True)
        
        # Add the new asset to the cache instead of clearing it
        cache_key = f"{bucket_id}:{asset_id}"
        new_asset = {
            'databaseId': database_id,
            'assetId': asset_id,
            'assetName': request_model.assetName,
            'description': request_model.description,
            'isDistributable': True,
            'tags': [],
            'bucketId': bucket_id
        }
        asset_cache.set(cache_key, new_asset)
        
        return response.assetId
    except AssetLocationInUseError:
        raise
    except Exception as e:
        logger.exception(f"Error creating asset: {e}")
        return None

def decode_s3_event_key(raw_key: str) -> str:
    """Decode an S3 key from an S3 event notification.

    AWS documents that S3 event notifications URL-encode object keys using
    form encoding (spaces → '+', other specials → '%XX'). The canonical
    AWS SDK convention for reversing this is ``urllib.parse.unquote_plus``.

    However, literal '+' characters in real S3 keys are also common (VAMS
    file uploads include filenames like ``BACC66K41F158AM+---.CATPart``),
    and some event sources deliver the key without any encoding applied.
    Blindly calling ``unquote_plus`` on a literal ``+`` turns it into a
    space, which then 404s on ``head_object``.

    Strategy: return the ``unquote_plus`` form if it actually differs
    (indicating the event WAS encoded); otherwise return the raw key.
    Callers that make an S3 API call with this key should additionally
    fall back to the raw key if the decoded-first attempt 404s — see
    ``object_still_exists`` for the template.
    """
    if not raw_key:
        return raw_key
    decoded = urllib.parse.unquote_plus(raw_key)
    return decoded if decoded != raw_key else raw_key


# The notification names of the metadata stamp copy earlier releases made: boto3's managed copy()
# issues a single CopyObject below its 8 MiB multipart threshold and a multipart copy at or above it.
_METADATA_STAMP_EVENT_NAMES = ('ObjectCreated:Copy', 'ObjectCreated:CompleteMultipartUpload')


def is_vams_metadata_stamp_echo(record: Dict) -> bool:
    """Return True when this record is the echo of a metadata stamp copy this function made.

    Earlier releases stamped ``databaseid`` / ``assetid`` / ``vams-changesource`` onto a directly
    written object by copying it onto itself, which raised a second ``ObjectCreated`` notification for
    a file that changed once. This handler no longer copies anything (it writes the VAMS object tags
    instead, which raise no event it subscribes to), but echoes of copies made before an upgrade may
    still be queued, so they are still recognized and dropped: forwarding one would index the file
    again and fire its ``fileUpload`` triggers a second time.

    Two conditions, and both are required:

    *   ``eventName`` is ``ObjectCreated:Copy`` or ``ObjectCreated:CompleteMultipartUpload``. The
        stamp copy was the only object write this handler made, and it completed as a multipart
        upload at or above 8 MiB.
    *   the copy was performed by **this function**. ``userIdentity.principalId`` on an S3 event is
        ``AWS:<roleId>:<roleSessionName>``, and for a Lambda the session name is the function name.

    Requiring both is what keeps this from swallowing real work. A file COPY or MOVE performed by
    the VAMS file-operations handlers, or by any other principal, is a genuine content change at the
    destination key and still forwards — it fails the second condition, as does a large direct write,
    which completes as ``CompleteMultipartUpload`` under the writer's principal. A plain
    ``ObjectCreated:Put`` always forwards, whatever its metadata already says, which matters because
    ``uploadFile`` stamps the same three keys at upload time: recognizing the echo by "the metadata
    already matches" would have discarded every VAMS upload.
    """
    if not self_function_name:
        return False
    event_name = str(record.get('eventName') or '')
    # S3 delivers this without the "s3:" prefix on the notification record, but an event routed
    # through EventBridge or hand-built by a test may carry it; accept either spelling.
    if not any(name in event_name for name in _METADATA_STAMP_EVENT_NAMES):
        return False
    principal_id = str((record.get('userIdentity') or {}).get('principalId') or '')
    # Exact component match on the session name, not a substring of the whole id: a substring test
    # would also match a different function whose name merely contains this one's.
    return self_function_name in principal_id.split(':')


def is_init_marker(object_key: str) -> bool:
    """
    Whether the key is an import marker: an object named exactly `init`, or a folder
    marker named `init/`, at any depth. Matching is case-sensitive.
    """
    return (object_key in ('init', 'init/')
            or object_key.endswith('/init')
            or object_key.endswith('/init/'))

def delete_s3_object(bucket_name: str, object_key: str, versioning_enabled: bool) -> bool:
    """
    Delete S3 object and all its versions if versioning is enabled
    
    Args:
        bucket_name: The S3 bucket name
        object_key: The S3 object key
        versioning_enabled: Whether versioning is enabled
        
    Returns:
        bool: True if deleted successfully, False otherwise
    """
    try:
        if versioning_enabled:
            # The listing for Prefix=object_key also returns longer keys (`init.txt`, `init/...`).
            # Keys come back in ascending order and the exact key sorts first, so the object's own
            # versions and delete markers end at the first entry for another key. All of them are
            # collected before any is deleted, so the continuation markers stay valid.
            # Not common.s3.list_all_object_versions: it reads the whole prefix, folder contents
            # included, and its cap counts entries, not keys.
            own_version_ids = []
            list_kwargs = {'Bucket': bucket_name, 'Prefix': object_key}
            while True:
                page = s3_client.list_object_versions(**list_kwargs)
                entries = (page.get('Versions') or []) + (page.get('DeleteMarkers') or [])
                own_version_ids.extend(e['VersionId'] for e in entries if e.get('Key') == object_key)
                if any(e.get('Key') != object_key for e in entries) or page.get('IsTruncated') is not True:
                    break
                list_kwargs['KeyMarker'] = page.get('NextKeyMarker')
                list_kwargs['VersionIdMarker'] = page.get('NextVersionIdMarker')

            for version_id in own_version_ids:
                s3_client.delete_object(
                    Bucket=bucket_name,
                    Key=object_key,
                    VersionId=version_id
                )
        else:
            # Delete the object
            s3_client.delete_object(
                Bucket=bucket_name,
                Key=object_key
            )
        
        logger.info(f"Deleted object {object_key}")
        return True
    except Exception as e:
        logger.exception(f"Error deleting S3 object: {e}")
        return False

def is_directly_under_prefix(object_key: str, prefix: str) -> bool:
    """Whether the key is an object placed directly under the registration's base prefix (no folder between
    the prefix and the object): `ext/root.glb` under `ext/`, or `root.glb` under the bucket root. A folder marker
    (`ext/foo/`) is not: its first folder is an asset's. A key outside the prefix is not either."""
    if not prefix or prefix == '/':
        relative = object_key
    else:
        base = prefix if prefix.endswith('/') else prefix + '/'
        if not object_key.startswith(base):
            return False
        relative = object_key[len(base):]
    return bool(relative) and '/' not in relative


def extract_asset_id_from_key(object_key: str, prefix: str) -> Optional[str]:
    """
    Extract asset ID from object key
    
    Args:
        object_key: The S3 object key
        prefix: The base prefix
        
    Returns:
        str: Asset ID if found, None otherwise
    """

    #ignore prefix if we don't have one or process by removing path start
    if not prefix or prefix == '' or prefix == '/':
        # The asset ID is the first part of the path
        parts = object_key.split('/')
        if parts:
            return parts[0]
    else:
        if not prefix.endswith('/'):
            prefix = prefix + '/'
            
        # Remove the prefix from the object key
        if object_key.startswith(prefix):
            relative_path = object_key[len(prefix):]
            
            # The asset ID is the first part of the path
            parts = relative_path.split('/')
            if parts:
                return parts[0]
    return None


def extract_relative_file_path(object_key: str, prefix: str, asset_id: str) -> str:
    """
    Extract the relative file path from S3 object key
    
    This removes the prefix and asset_id to get the file path relative to the asset base.
    
    Args:
        object_key: The S3 object key (e.g., "prefix/assetId/folder/file.txt")
        prefix: The base prefix (e.g., "prefix/")
        asset_id: The asset ID (e.g., "assetId")
        
    Returns:
        str: Relative file path (e.g., "folder/file.txt")
    """
    # Normalize prefix
    if prefix and prefix != '/' and prefix != '':
        if not prefix.endswith('/'):
            prefix = prefix + '/'
    else:
        prefix = ''
    
    # Remove prefix from object key
    if prefix and object_key.startswith(prefix):
        path_after_prefix = object_key[len(prefix):]
    else:
        path_after_prefix = object_key
    
    # Remove asset_id and the following slash
    asset_prefix = f"{asset_id}/"
    if path_after_prefix.startswith(asset_prefix):
        relative_path = path_after_prefix[len(asset_prefix):]
        return relative_path
    
    # If we can't extract properly, return the path after prefix
    return path_after_prefix


def delete_file_metadata_on_s3_delete(database_id: str, asset_id: str, relative_file_path: str):
    """Delete metadata and attributes when file is deleted directly in S3

    Args:
        database_id: The database ID
        asset_id: The asset ID
        relative_file_path: The path the file is listed at (`relative_path_for_key`). A `/` is added
            when it has none, and repeated leading slashes are kept, so `//x` (the key with an empty
            segment after the location) is not `/x` (#1977, #2127)
    """
    try:
        # Skip if relative path is empty
        if not relative_file_path:
            logger.info("Skipping metadata deletion for empty relative path")
            return

        # Skip if this is a folder (ends with /)
        if relative_file_path.endswith('/'):
            logger.info(f"Skipping metadata deletion for folder: {relative_file_path}")
            return

        # Metadata and attribute rows are keyed by the path the file is listed at,
        # {databaseId}:{assetId}:{path}, as metadataService.file_record_path and
        # assetFiles.delete_files_metadata key them: a '/' is added only when there is
        # none, so '//x' stays '//x' and never names the rows of '/x'.
        if not relative_file_path.startswith("/"):
            relative_file_path = "/" + relative_file_path
        composite_key = f"{database_id}:{asset_id}:{relative_file_path}"
        
        deleted_metadata_count = 0
        deleted_attribute_count = 0
        
        # Delete from asset_file_metadata_table (file metadata)
        if asset_file_metadata_table:
            try:
                # Query all metadata for this file using GSI
                response = asset_file_metadata_table.query(
                    IndexName='DatabaseIdAssetIdFilePathIndex',
                    KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
                )
                
                # Delete all metadata items
                for item in response.get('Items', []):
                    asset_file_metadata_table.delete_item(
                        Key={
                            'metadataKey': item['metadataKey'],
                            'databaseId:assetId:filePath': composite_key
                        }
                    )
                    deleted_metadata_count += 1
                
                if deleted_metadata_count > 0:
                    logger.info(f"Deleted {deleted_metadata_count} metadata items for file {composite_key}")
                    
            except Exception as e:
                logger.warning(f"Error deleting file metadata: {e}")
        
        # Delete from file_attribute_table (file attributes)
        if file_attribute_table:
            try:
                # Query all attributes for this file using GSI
                response = file_attribute_table.query(
                    IndexName='DatabaseIdAssetIdFilePathIndex',
                    KeyConditionExpression=Key('databaseId:assetId:filePath').eq(composite_key)
                )
                
                # Delete all attribute items
                for item in response.get('Items', []):
                    file_attribute_table.delete_item(
                        Key={
                            'attributeKey': item['attributeKey'],
                            'databaseId:assetId:filePath': composite_key
                        }
                    )
                    deleted_attribute_count += 1
                
                if deleted_attribute_count > 0:
                    logger.info(f"Deleted {deleted_attribute_count} attribute items for file {composite_key}")
                    
            except Exception as e:
                logger.warning(f"Error deleting file attributes: {e}")
        
        if deleted_metadata_count == 0 and deleted_attribute_count == 0:
            logger.info(f"No metadata or attributes found for file {composite_key}")
        
    except Exception as e:
        logger.exception(f"Error deleting metadata for file on S3 delete: {e}")
        # Don't fail the whole operation if metadata deletion fails
        pass

def verify_database_exists(database_id):
    """Check if a database exists"""
    table = dynamodb.Table(db_table_name)
    try:
        response = table.get_item(Key={'databaseId': database_id}, ConsistentRead=True)
        if 'Item' not in response:
            return False
        return True
    except Exception as e:
        logger.exception(f"Error verifying database: {e}")
        raise Exception(f"Error verifying database.")

def verify_asset_exists(database_id, asset_id):
    """Check if an asset exists in the database"""
    table = dynamodb.Table(asset_table_name)
    try:
        response = table.get_item(Key={
            'databaseId': database_id,
            'assetId': asset_id
        })
        return 'Item' in response
    except Exception as e:
        logger.exception(f"Error verifying asset: {e}")
        raise Exception(f"Error verifying asset.")

def build_filtered_event(original_event, successful_s3_records, bindings=None):
    """
    Build a filtered event that preserves the original structure
    but only includes successfully processed S3 records.
    
    Args:
        original_event: The original event (SQS, SNS, or direct S3)
        successful_s3_records: List of S3 records that were successfully processed
        bindings: Optional `vamsBinding` per record (by `record_identity`), added to the records kept
        
    Returns:
        dict: Filtered event with same structure as original, or None if no records
    """
    if not successful_s3_records:
        return None
    
    try:
        # Check if this is a direct S3 event
        if 'Records' in original_event and original_event['Records'] and 'eventSource' in original_event['Records'][0] and original_event['Records'][0]['eventSource'] == 'aws:s3':
            logger.info("Building filtered direct S3 event")
            return {
                'Records': [with_binding(r, bindings) for r in successful_s3_records]
            }
        
        # Check if this is an SQS event
        if 'Records' in original_event and original_event['Records'] and 'eventSource' in original_event['Records'][0] and original_event['Records'][0]['eventSource'] == 'aws:sqs':
            logger.info("Building filtered SQS event")
            filtered_sqs_records = []
            
            for sqs_record in original_event['Records']:
                if not sqs_record.get('body'):
                    continue
                
                try:
                    parsed_body = json.loads(sqs_record['body'])
                    
                    # Check if this is an SNS message
                    if 'Message' in parsed_body:
                        try:
                            message = json.loads(parsed_body['Message'])
                            if 'Records' in message:
                                # Filter S3 records in the SNS message
                                filtered_s3_records = [with_binding(r, bindings) for r in message['Records']
                                                       if r in successful_s3_records]
                                if filtered_s3_records:
                                    message['Records'] = filtered_s3_records
                                    parsed_body['Message'] = json.dumps(message)
                                    sqs_record_copy = sqs_record.copy()
                                    sqs_record_copy['body'] = json.dumps(parsed_body)
                                    filtered_sqs_records.append(sqs_record_copy)
                        except json.JSONDecodeError:
                            # If Message is not valid JSON, keep original if any successful records
                            if successful_s3_records:
                                filtered_sqs_records.append(sqs_record)
                    elif 'Records' in parsed_body:
                        # Direct S3 event in SQS body
                        filtered_s3_records = [with_binding(r, bindings) for r in parsed_body['Records']
                                               if r in successful_s3_records]
                        if filtered_s3_records:
                            parsed_body['Records'] = filtered_s3_records
                            sqs_record_copy = sqs_record.copy()
                            sqs_record_copy['body'] = json.dumps(parsed_body)
                            filtered_sqs_records.append(sqs_record_copy)
                except json.JSONDecodeError:
                    logger.warning("Could not parse SQS body, skipping record")
                    continue
            
            if filtered_sqs_records:
                return {
                    'Records': filtered_sqs_records
                }
            return None
        
        # Check if this is an SNS event
        if 'Records' in original_event and original_event['Records'] and 'EventSource' in original_event['Records'][0] and original_event['Records'][0]['EventSource'] == 'aws:sns':
            logger.info("Building filtered SNS event")
            filtered_sns_records = []
            
            for sns_record in original_event['Records']:
                if not sns_record.get('Sns') or not sns_record['Sns'].get('Message'):
                    continue
                
                try:
                    message = json.loads(sns_record['Sns']['Message'])
                    if 'Records' in message:
                        # Filter S3 records in the SNS message
                        filtered_s3_records = [with_binding(r, bindings) for r in message['Records']
                                               if r in successful_s3_records]
                        if filtered_s3_records:
                            message['Records'] = filtered_s3_records
                            sns_record_copy = sns_record.copy()
                            sns_record_copy['Sns'] = sns_record['Sns'].copy()
                            sns_record_copy['Sns']['Message'] = json.dumps(message)
                            filtered_sns_records.append(sns_record_copy)
                except json.JSONDecodeError:
                    logger.warning("Could not parse SNS message, skipping record")
                    continue
            
            if filtered_sns_records:
                return {
                    'Records': filtered_sns_records
                }
            return None
        
        # If we can't determine the event type, return None
        logger.warning("Could not determine event type for filtering, returning None")
        return None
    except Exception as e:
        logger.exception(f"Error building filtered event: {e}")
        return None

def split_event_to_size(event: Dict, limit: int) -> List[Dict]:
    """The event as one message, or split by its top-level `Records` into messages that each fit in
    `limit` bytes. A single record that does not fit is returned as it is, and its publish fails."""
    records = event.get('Records') or []
    if len(records) <= 1 or len(json.dumps(event, default=str).encode('utf-8')) <= limit:
        return [event]
    middle = len(records) // 2
    return (split_event_to_size({**event, 'Records': records[:middle]}, limit)
            + split_event_to_size({**event, 'Records': records[middle:]}, limit))


def registration_stamp(registration: Optional[Dict] = None) -> Dict[str, str]:
    """The registration this function serves, stamped on every message it forwards: its bucket name
    and prefix as configured, and its bucketId when the registration can be read (cached). A message
    without the bucketId is still forwarded, as from an earlier release. The run-time path, which serves
    many registrations, forwards each message for one `registration` (its row) and stamps that one."""
    if registration is not None:
        stamp = {
            "ASSET_BUCKET_NAME": registration.get("bucketName"),
            "ASSET_BUCKET_PREFIX": normalize_base_prefix(registration.get("baseAssetsPrefix")) or "/",
        }
        if registration.get("bucketId"):
            stamp[BUCKET_ID_STAMP_FIELD] = registration["bucketId"]
        return stamp
    stamp = {
        "ASSET_BUCKET_NAME": asset_bucket_name,
        "ASSET_BUCKET_PREFIX": asset_bucket_prefix,
    }
    prefix = asset_bucket_prefix
    if prefix and prefix != '/':
        prefix = prefix.lstrip('/')
    bucket_id = get_bucket_id(asset_bucket_name, prefix or "") if asset_bucket_name else None
    if bucket_id:
        stamp[BUCKET_ID_STAMP_FIELD] = bucket_id
    return stamp


def publish_to_file_indexer_sns(event, registration: Optional[Dict] = None):
    """
    Publish S3 event to file indexer SNS topic for downstream processing.
    
    Args:
        event: The S3 event to publish
        registration: The registration row stamped on the message (registration_stamp); None for this
            function's own

    Returns:
        bool: True when the event reached the topic or no topic is configured; False when the
        publish failed, which leaves its records undelivered to every file indexer.
    """
    try:
        if not file_indexer_sns_topic_arn:
            logger.warning("FILE_INDEXER_SNS_TOPIC_ARN not configured, skipping SNS publish")
            return True
        
        # Prepare payload for indexing: the registration's name and prefix (to split keys) and its
        # bucketId (the identity consumers verify an owner against).
        event.update(registration_stamp(registration))
        
        # Publish to SNS topic, split by message when the records would exceed one message
        for part in split_event_to_size(event, SNS_MESSAGE_MAX_BYTES - PUBLISH_SIZE_MARGIN_BYTES):
            response = sns_client.publish(
                TopicArn=file_indexer_sns_topic_arn,
                Message=json.dumps(part, default=str),
                Subject='S3 Bucket Sync Event'
            )
            logger.info(f"Successfully published to file indexer SNS topic: {response['MessageId']}")
        return True
    except Exception as e:
        logger.exception(f"Error publishing to file indexer SNS topic: {e}")
        return False

# PutEvents result codes for a transient refusal of an entry; an entry refused with one of these is
# re-sent once. EventBridge reports a refused entry in a normal response (FailedEntryCount plus the
# entry's ErrorCode and ErrorMessage) rather than as an error, so botocore's retry layer never
# re-sends it.
RETRYABLE_PUT_EVENTS_ERROR_CODES = frozenset({"ThrottlingException", "InternalFailure"})

def _refused_put_events_entry(response):
    """Return the first result entry a PutEvents response reports as refused, or None when every
    entry was accepted. Result entries match the request entries one for one; a refused entry
    carries ErrorCode and ErrorMessage in place of an EventId."""
    for entry in (response or {}).get("Entries") or []:
        if entry.get("ErrorCode"):
            return entry
    return None

def publish_to_orchestration_bus(successful_records, registration: Optional[Dict] = None):
    """Publish an asset.file.uploaded event to the VAMS orchestration EventBridge bus (Phase 2
    fileUpload trigger delivery). A standing rule on the bus routes these to the SQS buffer the
    workflowTriggerDispatch lambda consumes.

    Publishes a CLEAN, flat detail — {"Records": [{"s3": {...}}], ASSET_BUCKET_*} — built from the
    already-unwrapped S3 records, so the dispatcher does not re-implement the SQS->SNS->S3 unwrapping.
    Every S3 record is published, including workflow-written ones: the re-trigger decision belongs to
    the dispatcher, which knows the candidate workflow (see the loop-guard note in the body).

    Best-effort: a publish failure is logged, not raised (auto-trigger is non-critical to the primary
    ingestion path). An entry PutEvents refuses with a retryable code is re-sent once; a refusal that
    remains is logged as an error naming the objects whose fileUpload triggers do not fire."""
    try:
        if not orchestration_bus_name or not orchestration_event_source_prefix:
            return
        # Every S3 record is published, including workflow-written ones. The re-trigger decision is
        # made per candidate WORKFLOW by the dispatcher (which already reads the object's provenance
        # metadata), because it depends on that workflow's allowWorkflowTriggerChaining and on whether
        # the file came from that same workflow. Filtering here would drop the record before any
        # workflow is known, making a per-workflow opt-in unreachable.
        publishable_records = [r for r in (successful_records or []) if r.get("s3")]
        if not publishable_records:
            return
        parts = split_event_to_size(
            {"Records": publishable_records, **registration_stamp(registration)},
            EVENTBRIDGE_ENTRY_MAX_BYTES - PUBLISH_SIZE_MARGIN_BYTES,
        )
        for detail in parts:
            _put_file_uploaded_entry(detail)
    except Exception as e:
        logger.exception(f"Error publishing to orchestration bus: {e}")


def _put_file_uploaded_entry(detail):
    """Put one asset.file.uploaded entry; a retryable refusal is re-sent once, and a refusal that
    remains is logged as an error naming the objects whose fileUpload triggers do not fire."""
    publishable_records = detail["Records"]
    entry = {
        "EventBusName": orchestration_bus_name,
        "Source": f"{orchestration_event_source_prefix}.trigger.fileUpload",
        "DetailType": "asset.file.uploaded",
        "Detail": json.dumps(detail, default=str),
    }
    try:
        refused = _refused_put_events_entry(events_client.put_events(Entries=[entry]))
        if refused and refused.get("ErrorCode") in RETRYABLE_PUT_EVENTS_ERROR_CODES:
            logger.warning(
                f"EventBridge refused asset.file.uploaded on bus {orchestration_bus_name} "
                f"({refused.get('ErrorCode')}: {refused.get('ErrorMessage')}); re-sending once")
            refused = _refused_put_events_entry(events_client.put_events(Entries=[entry]))
    except Exception as e:
        logger.exception(f"EventBridge put_events failed for asset.file.uploaded on bus {orchestration_bus_name}: {e}")
        return
    if refused:
        object_keys = [r["s3"].get("object", {}).get("key") for r in publishable_records]
        logger.error(
            f"EventBridge put_events refused asset.file.uploaded on bus {orchestration_bus_name} "
            f"({refused.get('ErrorCode')}: {refused.get('ErrorMessage')}); the fileUpload triggers for "
            f"{len(publishable_records)} record(s) will not fire: {object_keys}")
        return
    logger.info(f"Published asset.file.uploaded event ({len(publishable_records)} record(s)) to the orchestration bus")

def tag_version(bucket_id: str, bucket_name: str, object_key: str, version_id: str, database_id: str,
                asset_id: str):
    """Write the VAMS tags on an attributed version (`common.vamsObjectTags`), unless the bucket
    registration turns tagging off (`tagSyncedObjects` false; a registration without the field has it
    on). Returns the outcome for the ledger row, or None when tagging is off."""
    if not tagging_enabled(get_bucket_info_from_bucket_id(bucket_id)):
        return None
    return tag_synced_version(s3_client, bucket_name, object_key, version_id, database_id, asset_id)


def build_history_record(database_id, asset_id, relative_file_path, version_id,
                         s3_metadata, s3_last_modified, etag=None, size=None, resolved_by=None,
                         vams_tags=None):
    """Build an asset-file change-history item from an ingested object's S3 metadata.

    No vams-changesource present means the file was changed outside VAMS (e.g. a
    direct S3 upload): record changeSource="direct" with no provenance columns.
    Otherwise map the vams-change* metadata to flat columns (skipping blanks).

    The row is also the sync ledger entry of that version: `etag` and `size` of the version,
    `resolvedBy`, how bucket sync found its asset, and `vamsTags` (`written`, `already` or
    `skipped`) with `vamsTagsReason` when a tag was skipped or left off. Each is written only when
    known; a registration with `tagSyncedObjects` off records no `vamsTags`.
    """
    change_fields = change_fields_from_metadata(s3_metadata)
    change_source = change_fields["changeSource"]
    relative_file_path = normalize_history_file_path(relative_file_path)
    record = {
        "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{relative_file_path}",
        "versionId": version_id or "null",
        "databaseId:assetId": f"{database_id}:{asset_id}",
        "databaseId": database_id,
        "assetId": asset_id,
        "filePath": relative_file_path,
        "changeSource": change_source,
        "recordCreated": utc_now().isoformat() + "Z",
        "s3LastModified": s3_last_modified or "",
    }
    if etag:
        record["etag"] = str(etag).strip('"')
    if size is not None:
        record["size"] = int(size)
    if resolved_by:
        record["resolvedBy"] = resolved_by
    if vams_tags is not None:
        record["vamsTags"] = vams_tags.status
        if vams_tags.reason:
            record["vamsTagsReason"] = vams_tags.reason
    record.update(change_fields)
    return record


LEDGER_WRITTEN = "written"
LEDGER_OTHER_PATH = "otherIngestPath"


def write_file_version_history(database_id, asset_id, relative_file_path, version_id,
                               s3_metadata, s3_last_modified, etag=None, size=None, resolved_by=None,
                               vams_tags=None):
    """Write a single change-history record for an ingested object version.

    Best-effort: no-op when the table is not configured, and never raises -- a
    history-write failure must not break the bucket sync / indexing flow. The
    put_item overwrites the same PK+SK (last-write-wins, idempotent on re-sync), except
    a version the other ingest path already wrote (see the body). Returns LEDGER_WRITTEN,
    LEDGER_OTHER_PATH (that version came on the other path: the caller drops the record),
    or None (no row written).

    A relocated version (`VAMS_CHANGE_SOURCE_RELOCATION_VALUES`) gets no row here: its writer moves the
    row of the version it was copied from to it, with that version's provenance and a `relocatedBy` mark,
    or writes one naming the relocation when that version had none, so a row written here would replace
    that provenance or make the writer's move find its target taken.
    """
    if not asset_file_version_history_table:
        return None
    if (s3_metadata or {}).get(VAMS_CHANGE_SOURCE_METADATA_KEY) in VAMS_CHANGE_SOURCE_RELOCATION_VALUES:
        logger.info(f"No history row written for {asset_id}/{relative_file_path} version {version_id}: a "
                    "relocated version keeps the row its writer moved to it")
        return None
    try:
        record = build_history_record(
            database_id, asset_id, relative_file_path, version_id,
            s3_metadata, s3_last_modified, etag=etag, size=size, resolved_by=resolved_by,
            vams_tags=vams_tags,
        )
        # The row names the ingest path that wrote it. A version (a real version id) that already arrived
        # on the other path is not written again: while a registration moves between the configuration and
        # run time both paths can deliver one version, and the second delivery is then dropped. A row with
        # no path (written by VAMS for its own change, or by an earlier release) and a redelivery on this
        # path are written as before.
        path = ingest_path()
        put_kwargs = {"Item": record}
        if guards_ingest_paths():
            record[INGEST_PATH_FIELD] = path
        if guards_ingest_paths() and record.get("versionId") and record["versionId"] != "null":
            put_kwargs["ConditionExpression"] = "attribute_not_exists(#path) OR #path = :path"
            put_kwargs["ExpressionAttributeNames"] = {"#path": INGEST_PATH_FIELD}
            put_kwargs["ExpressionAttributeValues"] = {":path": path}
        asset_file_version_history_table.put_item(**put_kwargs)
        return LEDGER_WRITTEN
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            logger.info(f"Version {version_id} of {asset_id}/{relative_file_path} already arrived on the other "
                        "ingest path; not processed again")
            return LEDGER_OTHER_PATH
        logger.exception(f"Failed writing file version history for {asset_id}/{relative_file_path}: {e}")
    except Exception as e:
        logger.exception(f"Failed writing file version history for {asset_id}/{relative_file_path}: {e}")
    return None


def build_delete_marker_history_record(database_id, asset_id, relative_file_path, marker_version_id,
                                       event_time=None, resolved_by=None):
    """The change-history row of a delete marker made straight in Amazon S3: change source direct, no provenance
    (a marker carries no metadata). Keyed like every row, by the file's path and the marker's version id."""
    relative_file_path = normalize_history_file_path(relative_file_path)
    record = {
        "databaseId:assetId:filePath": f"{database_id}:{asset_id}:{relative_file_path}",
        "versionId": marker_version_id,
        "databaseId:assetId": f"{database_id}:{asset_id}",
        "databaseId": database_id,
        "assetId": asset_id,
        "filePath": relative_file_path,
        "changeSource": VAMS_CHANGE_SOURCE_DIRECT,
        "recordCreated": utc_now().isoformat() + "Z",
        "s3LastModified": str(event_time or ""),
    }
    if resolved_by:
        record["resolvedBy"] = resolved_by
    return record


def write_direct_delete_marker_history(database_id, asset_id, relative_file_path, marker_version_id,
                                       event_time=None, resolved_by=None) -> bool:
    """Record a delete marker as a direct change (#2151), only when no row has the marker yet: a conditional put
    (attribute_not_exists), so the row VAMS writes for a marker it made (fileArchive, assetArchive, fileMove,
    fileRename) is never replaced, and VAMS's own write, which replaces any row, wins when it lands after this one.
    A delete by version id removes a version rather than adding one and is not recorded here: VAMS deletes
    versions by id itself (permanent deletes, unarchives, rolled-back uploads) and writes no row for them, so
    the event cannot say who made it. Best-effort: returns whether a row was written and never raises."""
    if not asset_file_version_history_table or not marker_version_id or marker_version_id == "null":
        return False
    try:
        asset_file_version_history_table.put_item(
            Item=build_delete_marker_history_record(database_id, asset_id, relative_file_path, marker_version_id,
                                                    event_time=event_time, resolved_by=resolved_by),
            ConditionExpression="attribute_not_exists(versionId)",
        )
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            logger.info(f"Delete marker {marker_version_id} of {asset_id}/{relative_file_path} already has a "
                        "history row; kept")
            return False
        logger.exception(f"Failed writing delete marker history for {asset_id}/{relative_file_path}: {e}")
    except Exception as e:
        logger.exception(f"Failed writing delete marker history for {asset_id}/{relative_file_path}: {e}")
    return False


#######################
# Folder import
#######################

# Files already in a folder when it becomes an asset's location (an `init` marker written into a
# first-level folder) get no S3 event of their own. Bucket sync lists the asset's objects and sends
# them to its own created-events queue as ObjectCreated records marked `vamsImport` (the importing
# asset), IMPORT_RECORDS_PER_MESSAGE to a message, in the SNS notification shape the queue receives.
# Each is processed like an event for that asset: tags, a ledger row and the file-indexer topic;
# a version the ledger already has is skipped. A listing that runs out of time sends an
# `vamsImportRequest` message with its markers, which the next invocation continues.
#
# Lambda recursive-loop detection counts the hops: the import fans out from one invocation (a page
# message starts no further message), so a chain is two invocations long, plus one per continuation.
IMPORT_RECORD_FIELD = "vamsImport"
IMPORT_REQUEST_FIELD = "vamsImportRequest"
# Every version and delete marker of an imported key gets its change-history row (#2151); the current version
# alone is tagged and forwarded to the indexers, as before. An older version or a marker is queued with this field.
IMPORT_HISTORY_ONLY_FIELD = "vamsImportHistoryOnly"
IMPORT_HISTORY_ONLY_VERSION = "version"
IMPORT_HISTORY_ONLY_DELETE_MARKER = "deleteMarker"
IMPORT_RECORDS_PER_MESSAGE = 200
IMPORT_LIST_PAGE_SIZE = 1000
IMPORT_LIST_TIME_RESERVE_MS = 120_000
# Imported files were already in the bucket, so they reach search, semantic search, compliance and the
# add-ons but start no fileUpload workflow (no asset.file.uploaded event). True publishes them too.
IMPORTED_FILES_START_UPLOAD_WORKFLOWS = False

# The asset type is classified from a sample of the location's objects, as the upload path does.
ASSET_TYPE_DETECTION_SAMPLE_SIZE = 1000

# A bucket-sync auto-create refused because another asset's location already holds the folder.
AUTO_CREATE_REFUSED_METRIC = "AutoCreateRefused"
# A direct write into a folder no asset owns on a registration with `autoCreateAssets: false`: counted, and
# nothing is created.
UNATTRIBUTED_METRIC = "Unattributed"

# The remaining time of the invocation being served, when its context reports one.
_time_left_ms = None


def _remaining_ms() -> Optional[int]:
    try:
        value = _time_left_ms() if _time_left_ms else None
    except Exception:
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def import_owner_of(database_id: str, asset_id: str, bucket_id: str) -> Dict[str, str]:
    return {"databaseId": database_id, "assetId": asset_id, "bucketId": bucket_id}


def import_record(bucket_name: str, entry: Dict, owner: Dict[str, str], history_only: Optional[str] = None) -> Dict:
    """An ObjectCreated record for one listed object version, keyed as S3 notifications encode keys.
    `history_only` (IMPORT_HISTORY_ONLY_VERSION or IMPORT_HISTORY_ONLY_DELETE_MARKER) marks an older version or a
    delete marker of the key, which gets only its change-history row."""
    last_modified = entry.get("LastModified")
    record = {
        "eventVersion": "2.1",
        "eventSource": "aws:s3",
        "awsRegion": os.environ.get("AWS_REGION", ""),
        "eventTime": last_modified.isoformat() if hasattr(last_modified, "isoformat") else str(last_modified or ""),
        "eventName": "ObjectCreated:Put",
        "s3": {
            "s3SchemaVersion": "1.0",
            "bucket": {"name": bucket_name},
            "object": {"key": urllib.parse.quote_plus(entry["Key"], safe="/"), "size": entry.get("Size"),
                       "eTag": str(entry.get("ETag") or "").strip('"'),
                       "versionId": entry.get("VersionId") or "null"},
        },
        IMPORT_RECORD_FIELD: dict(owner),
    }
    if history_only:
        record[IMPORT_HISTORY_ONLY_FIELD] = history_only
    return record


def _send_to_own_queue(body: Dict) -> None:
    if not created_queue_url:
        raise RuntimeError("BUCKET_SYNC_CREATED_QUEUE_URL is not set; the folder cannot be imported")
    sqs_client.send_message(QueueUrl=created_queue_url, MessageBody=json.dumps(body))


def _send_import_page(records: List[Dict]) -> None:
    _send_to_own_queue(sns_notification({"Records": records}))


def nested_locations(bucket_id: str, location: str, database_id_value: str, asset_id: str,
                     base_prefix: str) -> NestedLocations:
    """The stored locations of the registration's other assets, live and archived, nested in `location`
    (`assetLocations.is_nested_in`). The deepest stored location that contains a key owns it, so each of
    them keeps its own keys when `location` is imported. One walk of the registration's BucketIdGSI
    partition."""
    rows = []
    table = dynamodb.Table(asset_table_name)
    query_kwargs = {"IndexName": "BucketIdGSI", "KeyConditionExpression": Key("bucketId").eq(bucket_id)}
    while True:
        response = table.query(**query_kwargs)
        for item in response.get("Items", []):
            if (str(item.get("databaseId") or ""), str(item.get("assetId") or "")) == (database_id_value, asset_id):
                continue
            item_asset_id = str(item.get("assetId") or "")
            rows.append({**item, "assetLocation": {"Key": asset_location_of(item, base_prefix, item_asset_id)}})
        if "LastEvaluatedKey" not in response:
            return nested_locations_in_rows(rows, location)
        query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def held_by_nested(nested: NestedLocations, location: str, object_key: str) -> bool:
    """Whether a key of `location` is held by one of `nested`, the locations nested in it: it is then that
    asset's key."""
    return bool(nested) and nested.holder(object_key) is not None


def import_folder(bucket_name: str, location: str, owner: Dict[str, str], prefix: str,
                  key_marker: Optional[str] = None, version_id_marker: Optional[str] = None) -> int:
    """Queue every version and delete marker of every object `location` holds (folder markers and VAMS
    system folders left out) for processing as `owner`'s files: the current version as an imported file,
    each older version and marker for its change-history row only (#2151). Returns the number queued.

    Before the location index is ready, the keys held by the stored locations of the registration's
    other live assets inside `location` are left out (`nested_locations`, read once per listing); once
    it is ready, each imported record is checked against the index when it is processed."""
    nested = (NestedLocations(location) if index_ready(asset_table_name)
              else nested_locations(owner["bucketId"], location, owner["databaseId"], owner["assetId"],
                                    normalize_base_prefix(prefix)))
    kwargs = {"Bucket": bucket_name, "Prefix": location, "MaxKeys": IMPORT_LIST_PAGE_SIZE}
    if key_marker:
        kwargs["KeyMarker"] = key_marker
        if version_id_marker:
            kwargs["VersionIdMarker"] = version_id_marker
    queued, page = 0, []
    while True:
        response = s3_client.list_object_versions(**kwargs)
        entries = ([(entry, None if entry.get("IsLatest") else IMPORT_HISTORY_ONLY_VERSION)
                    for entry in response.get("Versions", [])]
                   + [(entry, IMPORT_HISTORY_ONLY_DELETE_MARKER) for entry in response.get("DeleteMarkers", [])])
        for entry, history_only in entries:
            key = entry.get("Key", "")
            if (key.endswith("/") or not contains(location, key)
                    or _is_system_key(key, prefix) or held_by_nested(nested, location, key)):
                continue
            page.append(import_record(bucket_name, entry, owner, history_only=history_only))
            if len(page) >= IMPORT_RECORDS_PER_MESSAGE:
                _send_import_page(page)
                queued, page = queued + len(page), []
        if response.get("IsTruncated") is not True:
            break
        kwargs["KeyMarker"] = response.get("NextKeyMarker")
        kwargs["VersionIdMarker"] = response.get("NextVersionIdMarker")
        remaining = _remaining_ms()
        if remaining is not None and remaining < IMPORT_LIST_TIME_RESERVE_MS:
            if page:
                _send_import_page(page)
                queued, page = queued + len(page), []
            _send_to_own_queue({IMPORT_REQUEST_FIELD: {
                "bucket": bucket_name, "location": location, "owner": owner,
                "keyMarker": kwargs["KeyMarker"], "versionIdMarker": kwargs.get("VersionIdMarker")}})
            logger.info(f"Import of {location} continues in another invocation after {queued} files")
            return queued
    if page:
        _send_import_page(page)
        queued += len(page)
    logger.info(f"Queued {queued} existing files of {location} in bucket {bucket_name} for import")
    return queued


def split_import_requests(event) -> Tuple[Dict, List[Tuple[str, Dict]]]:
    """The event without its import-request messages, and each request with its message id."""
    records = (event or {}).get("Records") if isinstance(event, dict) else None
    if not records or not isinstance(records[0], dict) or records[0].get("eventSource") != "aws:sqs":
        return event, []
    kept, requests = [], []
    for sqs_record in records:
        try:
            body = json.loads(sqs_record.get("body") or "")
        except (TypeError, ValueError):
            body = None
        if isinstance(body, dict) and isinstance(body.get(IMPORT_REQUEST_FIELD), dict):
            requests.append((sqs_record.get("messageId", ""), body[IMPORT_REQUEST_FIELD]))
        else:
            kept.append(sqs_record)
    return {**event, "Records": kept}, requests


def serves_registration(registration: Optional[Dict]) -> bool:
    """Whether this function serves a registration row: the static path its configured bucket and prefix
    (a configuration row), the run-time path any active run-time row."""
    if asset_bucket_name:
        return (registration_source(registration) != SOURCE_RUNTIME
                and normalize_base_prefix((registration or {}).get("baseAssetsPrefix"))
                == normalize_base_prefix(asset_bucket_prefix))
    return not runtime_drop_reason(registration)


def registration_base_prefix(registration: Optional[Dict]) -> str:
    """The base prefix keys of a registration this function serves are read under: the configured prefix on
    the static path, the row's own on the run-time path (normalized; '' for the bucket root)."""
    if asset_bucket_name:
        return normalize_base_prefix(asset_bucket_prefix)
    return normalize_base_prefix((registration or {}).get("baseAssetsPrefix"))


def validate_import_request(request: Dict) -> Tuple[Optional[Dict], str]:
    """`(asset row, '')` when an import request names a live asset of a registration this function serves
    (serves_registration) whose stored location is the request's location, in the request's bucket;
    `(None, reason)` otherwise. Nothing in the request is trusted beyond the asset it names."""
    if not isinstance(request, dict):
        return None, "not an object"
    owner = request.get("owner") if isinstance(request.get("owner"), dict) else {}
    database_id_value, asset_id, bucket_id = (owner.get(f) for f in ("databaseId", "assetId", "bucketId"))
    bucket, location = request.get("bucket"), request.get("location")
    if not all(isinstance(v, str) and v for v in (database_id_value, asset_id, bucket_id, bucket, location)):
        return None, "missing fields"
    if database_id_value.endswith(ARCHIVED_DATABASE_SUFFIX):
        return None, "archived database partition"
    if asset_bucket_name and bucket != asset_bucket_name:
        return None, f"bucket {bucket} is not this registration's bucket"
    row = dynamodb.Table(asset_table_name).get_item(
        Key={"databaseId": database_id_value, "assetId": asset_id}, ConsistentRead=True).get("Item")
    if not row or row.get("status") == "archived":
        return None, f"asset {database_id_value}:{asset_id} is not live"
    if str(row.get("bucketId") or "") != bucket_id:
        return None, f"asset {asset_id} is not in registration {bucket_id}"
    registration = get_bucket_info_from_bucket_id(bucket_id) or {}
    if registration.get("bucketName") != bucket or not serves_registration(registration):
        return None, f"registration {bucket_id} is not this function's registration"
    stored = asset_location_of(row, registration_base_prefix(registration), asset_id)
    if not stored or stored != normalize_location(location):
        return None, f"location {location} is not asset {asset_id}'s stored location"
    return row, ""


def continue_import(request: Dict) -> int:
    """List and queue an asset's existing files for import, from a request createAsset or an earlier
    listing sent. The request is validated first, and a request that fails is logged and dropped. The
    first request of an import also sets the asset type from the location's files."""
    row, reason = validate_import_request(request)
    if row is None:
        logger.warning(f"Import request dropped: {reason}")
        return 0
    owner = request["owner"]
    location = normalize_location(request["location"])
    if request.get("start") and not request.get("keyMarker"):
        update_asset_type(owner["bucketId"], owner["assetId"], request["bucket"], location, asset_data=row)
    return import_folder(request["bucket"], location, import_owner_of(owner["databaseId"], owner["assetId"],
                                                                         owner["bucketId"]),
                         registration_base_prefix(None if asset_bucket_name
                                                  else get_bucket_info_from_bucket_id(owner["bucketId"])),
                         key_marker=request.get("keyMarker"), version_id_marker=request.get("versionIdMarker"))


def version_already_synced(database_id: str, asset_id: str, relative_path: str, version_id: str) -> bool:
    """Whether the sync ledger already has a row for this file version."""
    if not asset_file_version_history_table:
        return False
    key = {"databaseId:assetId:filePath": f"{database_id}:{asset_id}:{normalize_history_file_path(relative_path)}",
           "versionId": version_id or "null"}
    return "Item" in asset_file_version_history_table.get_item(Key=key, ProjectionExpression="versionId")


def imported_owner_row(database_id_value: str, asset_id: str, owner_rows: Optional[Dict]) -> Optional[Dict]:
    """The importing asset's row, read strongly consistent, once per batch when `owner_rows` is given."""
    cache_key = ("row", database_id_value, asset_id)
    if owner_rows is not None and cache_key in owner_rows:
        return owner_rows[cache_key]
    row = dynamodb.Table(asset_table_name).get_item(
        Key={"databaseId": database_id_value, "assetId": asset_id}, ConsistentRead=True).get("Item")
    if owner_rows is not None:
        owner_rows[cache_key] = row
    return row


def imported_key_held_elsewhere(bucket_name: str, object_key: str, location: str, bucket_id: str,
                                database_id_value: str, asset_id: str, prefix: str, use_cache: bool,
                                owner_rows: Optional[Dict]) -> Optional[str]:
    """The asset that holds an imported key when that is not the importing asset (text for the log),
    or None when the key is the importing asset's. The deepest stored location that contains a key owns
    it. Once the location index is ready, its answer decides (a key on a location two assets claim is
    not imported either); before, the listing already left out the locations inside the imported one.
    A key the index cannot answer for is checked against those locations, read once per batch."""
    if not index_ready(asset_table_name):
        return None
    resolution = resolve_by_location(dynamodb.Table(asset_table_name), bucket_name, object_key,
                                      include_archived=True, use_cache=use_cache)
    if resolution is not None:
        if resolution.status == RESOLVED_AMBIGUOUS:
            return "several assets that share one location"
        if resolution.status == RESOLVED_FOUND and (
                resolution.entry.database_id, resolution.entry.asset_id) != (database_id_value, asset_id):
            return f"asset {resolution.entry.database_id}:{resolution.entry.asset_id}"
        return None
    cache_key = ("nested", database_id_value, asset_id)
    nested = (owner_rows or {}).get(cache_key)
    if nested is None:
        nested = nested_locations(bucket_id, location, database_id_value, asset_id, normalize_base_prefix(prefix))
        if owner_rows is not None:
            owner_rows[cache_key] = nested
    return "an asset whose location lies inside the imported one" if held_by_nested(
        nested, location, object_key) else None


def import_version_history(record: Dict, bucket_name: str, object_key: str, database_id_value: str,
                           asset_id: str, relative_path: str, history_only: str) -> Tuple[bool, bool, str]:
    """The change-history row of an older version or a delete marker of an imported key (#2151): a version's
    from its own metadata (direct when it has none), a marker's as direct. Nothing else is done for it: no
    tag, no indexer record, no event. A version the ledger already has is skipped."""
    version_id = (record["s3"].get("object") or {}).get("versionId") or "null"
    if version_already_synced(database_id_value, asset_id, relative_path, version_id):
        return True, False, f"Version {version_id} of {object_key} is already synced"
    if history_only == IMPORT_HISTORY_ONLY_DELETE_MARKER:
        write_direct_delete_marker_history(database_id_value, asset_id, relative_path, version_id,
                                           record.get("eventTime"), resolved_by=RESOLVED_BY_IMPORT)
        return True, False, f"Recorded delete marker {version_id} of {object_key}"
    # By version id, "null" included: an older null version is not the key's current version (#2151)
    head_kwargs = {"Bucket": bucket_name, "Key": object_key, "VersionId": version_id}
    try:
        head = s3_client.head_object(**head_kwargs)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NoSuchVersion", "405"):
            return True, False, f"Imported version {version_id} of {object_key} no longer exists"
        raise
    last_modified = head.get("LastModified")
    write_file_version_history(database_id_value, asset_id, relative_path, head.get("VersionId") or version_id,
                               head.get("Metadata", {}) or {}, last_modified.isoformat() if last_modified else "",
                               etag=head.get("ETag"), size=head.get("ContentLength"),
                               resolved_by=RESOLVED_BY_IMPORT)
    return True, False, f"Recorded version {version_id} of {object_key}"


def process_imported_record(record: Dict, bucket_name: str, object_key: str, prefix: str, owner: Dict,
                            binding_out: Optional[Dict], bucket_id: str = "",
                            receive_count: Optional[int] = None,
                            owner_rows: Optional[Dict] = None) -> Tuple[bool, bool, str]:
    """An object of an imported folder: attributed to the importing asset when it is that asset's key,
    tagged and recorded in the ledger, and forwarded to the indexers. Skipped when the record or the
    asset is not in this function's registration `bucket_id`, the asset is not live or no longer holds
    the key, a deeper location of another asset holds it, the ledger already has its version, or the
    object is gone."""
    database_id_value = owner.get("databaseId", "")
    asset_id = owner.get("assetId", "")
    if not bucket_id or owner.get("bucketId") != bucket_id:
        return True, False, f"Imported record for {object_key} is not in registration {bucket_id}; skipped"
    row = imported_owner_row(database_id_value, asset_id, owner_rows)
    if not row or row.get("status") == "archived":
        return True, False, f"Imported asset {asset_id} is not live; skipped {object_key}"
    if str(row.get("bucketId") or "") != bucket_id:
        return True, False, f"Imported asset {asset_id} is not in registration {bucket_id}; skipped {object_key}"
    location = asset_location_of(row, normalize_base_prefix(prefix), asset_id)
    relative_path = relative_path_in(location, object_key)
    if relative_path is None:
        return True, False, f"Asset {asset_id} does not hold {object_key}; not imported"
    holder = imported_key_held_elsewhere(bucket_name, object_key, location, bucket_id, database_id_value,
                                         asset_id, prefix, not (receive_count and receive_count > 1),
                                         owner_rows)
    if holder:
        logger.info(f"{object_key} is held by {holder}, not by the importing asset {asset_id}; not imported")
        return True, False, f"{object_key} is held by another asset; not imported"
    history_only = record.get(IMPORT_HISTORY_ONLY_FIELD)
    if history_only:
        return import_version_history(record, bucket_name, object_key, database_id_value, asset_id,
                                      relative_path, history_only)
    event_version_id = (record["s3"].get("object") or {}).get("versionId")
    head_kwargs = {"Bucket": bucket_name, "Key": object_key}
    if event_version_id and event_version_id != "null":
        head_kwargs["VersionId"] = event_version_id
    try:
        head = s3_client.head_object(**head_kwargs)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NoSuchVersion", "405"):
            return True, False, f"Imported object {object_key} no longer exists"
        raise
    version_id = head.get("VersionId") or event_version_id or "null"
    if version_already_synced(database_id_value, asset_id, relative_path, version_id):
        return True, False, f"Version {version_id} of {object_key} is already synced"
    metadata = head.get("Metadata", {}) or {}
    tags = tag_version(bucket_id, bucket_name, object_key, version_id, database_id_value, asset_id)
    last_modified = head.get("LastModified")
    write_file_version_history(database_id_value, asset_id, relative_path, version_id, metadata,
                               last_modified.isoformat() if last_modified else "", etag=head.get("ETag"),
                               size=head.get("ContentLength"), resolved_by=RESOLVED_BY_IMPORT, vams_tags=tags)
    if binding_out is not None:
        binding_out.update(build_binding(database_id_value, asset_id, bucket_id, relative_path, RESOLVED_BY_IMPORT))
    _log_sync("fileSync", "imported", database_id=database_id_value, asset_id=asset_id, file_path=relative_path,
              bytes=head.get("ContentLength"))
    return True, True, f"Imported {object_key}"


def process_s3_record(record: Dict, binding_out: Optional[Dict] = None,
                      receive_count: Optional[int] = None,
                      owner_rows: Optional[Dict] = None,
                      registration_out: Optional[Dict] = None) -> Tuple[bool, bool, str]:
    """
    Process a single S3 record
    
    This function implements the core business logic for processing S3 events:
    *. Validates bucket and prefix against environment variables
    *. Checks if bucket and prefix have a record in S3 asset buckets table
    *. Skips special folders (temp-uploads, preview, pipeline, etc.)
    *. Validates asset ID format
    *. Looks up or creates assets/databases as needed
    *. Handles "init" files by deleting them
    *. Updates S3 metadata with database and asset IDs
    *. Detects folder markers (keys ending with '/') and skips indexing
    
    Args:
        record: The S3 record to process
        binding_out: Filled with the record's `vamsBinding` once its asset is known
        receive_count: How often the record's SQS message was received (None outside SQS)
        
    Raises:
        RecordRedrive: the record's message must be received again (a deferred auto-create, or a
            rejected record the rejected-record queue did not accept)

    Returns:
        tuple: (processing_success, should_index, message) where:
            - processing_success: boolean indicating if processing was successful
            - should_index: boolean indicating if record should be sent to indexer.
              Independent of processing_success: benign skips and most processing
              failures still forward to the indexers so OpenSearch and other
              registered indexers can reconcile their own records. Only records
              that are truly out of scope (wrong bucket/prefix, reserved folders,
              init files, folder markers, malformed records) are withheld.
            - message: string with details about the processing result
    """
    try:
        # Validate record has S3 information
        if not record.get('s3'):
            return False, False, "Record does not contain S3 information"

        # Extract bucket name and object key. S3 event notifications deliver
        # the key URL-encoded per AWS spec (spaces → '+', specials → '%XX');
        # decode it here so downstream comparisons, prefix checks, and S3
        # API calls operate on the actual object key.
        bucket_name = record['s3']['bucket']['name']
        raw_object_key = record['s3']['object']['key']
        object_key = decode_s3_event_key(raw_object_key)

        if object_key != raw_object_key:
            logger.info(
                f"Processing S3 record for bucket {bucket_name}, "
                f"key {object_key} (decoded from {raw_object_key})"
            )
        else:
            logger.info(
                f"Processing S3 record for bucket {bucket_name}, key {object_key}"
            )

        #Copy prefix
        prefix = asset_bucket_prefix
        
        #Make sure prefix doesn't start with a '/'. 
        if prefix and prefix != '/':
            prefix = prefix.lstrip('/')
        
        # 1.a. Check if record bucket and base prefix matches the environment variables
        if asset_bucket_name and bucket_name != asset_bucket_name:
            logger.info(f"Bucket {bucket_name} does not match configured bucket {asset_bucket_name}, skipping")
            return False, False, f"Bucket {bucket_name} does not match configured bucket"
        
        #Note: if '/' given, treat this as no prefix
        if prefix and prefix != '/' and not object_key.startswith(prefix):
            logger.info(f"Object key {object_key} does not start with configured prefix {prefix}, skipping")
            return False, False, f"Object key does not start with configured prefix"
        
        # Use the configured prefix or empty string
        prefix = prefix or ""
        
        # 1.b Check if bucket name and prefix have a record in the S3 asset buckets table
        # Use cache to prevent excessive lookups (TTL: 60 seconds)
        # A missing bucket record (registration race / transient lookup failure) skips
        # VAMS-side processing but still forwards to the indexers — the file indexer
        # resolves bucket details independently via the object's S3 metadata.
        # A function deployed for one registration reads it by its configured bucket and prefix; one
        # that serves any registration finds it by bucket name and the longest prefix holding the key.
        # The run-time path (no ASSET_BUCKET_NAME) processes only the active run-time registrations: every
        # other record is dropped and counted, not forwarded, and a validation probe is recorded on its row.
        registration = None
        if asset_bucket_name:
            bucket_id = get_bucket_id(bucket_name, prefix)
        else:
            registration, drop_reason = runtime_registration(bucket_name, object_key)
            if registration and registration_source(registration) == SOURCE_RUNTIME \
                    and not is_retired(registration):
                run_id = validation_probe_run_id(registration, object_key)
                if run_id is not None:
                    record_validation_probe(registration, run_id, record, PROBE_CREATED_FIELD)
                    count_dropped(DROP_VALIDATION_PROBE)
                    return True, False, f"Validation probe {object_key} recorded"
            if drop_reason:
                count_dropped(drop_reason)
                return True, False, f"No active run-time registration holds {object_key} ({drop_reason})"
            bucket_id = registration.get('bucketId')
            prefix = normalize_base_prefix(registration.get('baseAssetsPrefix')) or "/"
            if registration_out is not None:
                registration_out.update(registration)
        if not bucket_id:
            if asset_bucket_name and guards_ingest_paths() and pair_has_runtime_row(bucket_name, prefix):
                count_dropped(DROP_RUNTIME_REGISTRATION)
                return True, False, f"Bucket {bucket_name} prefix {prefix} is a run-time registration"
            logger.info(f"No bucket ID found for {bucket_name} with prefix {prefix}, skipping processing but forwarding to indexers")
            return False, True, f"No bucket ID found for {bucket_name} with prefix {prefix}"
        # The registration row carries the layout and the direct-write settings (#1979). A read that fails
        # redrives the record (registration_row).
        registration = registration or registration_row(bucket_id) or {}
        if asset_bucket_name and guards_ingest_paths():
            # The static path serves configuration rows only: a run-time row of its pair (before the deploy
            # that adopts it, or revived at run time) belongs to the run-time path.
            registration, bucket_id = static_path_registration(bucket_name, prefix, bucket_id, registration)
            if registration is None:
                count_dropped(DROP_RUNTIME_REGISTRATION)
                return True, False, f"Bucket {bucket_name} prefix {prefix} is a run-time registration"
        database_layout = names_database(registration)

        # Extract asset ID from the object key. Failure to extract or validate an
        # asset ID skips VAMS-side processing but still forwards to the indexers,
        # which resolve asset/database IDs independently via S3 object metadata.
        # On a {databaseId}/{assetId} registration the first folder names the database and the second the
        # asset; a key that names no asset that way (a file directly in a database folder) can still be held
        # by a stored location, which the location index finds.
        parsed_key = parse_layout({**registration, 'baseAssetsPrefix': prefix}, object_key) if database_layout \
            else None
        if database_layout:
            asset_id = parsed_key.asset_id if parsed_key else ''
            database_folder = parsed_key.database_id if parsed_key else None
        else:
            database_folder = None
            asset_id = extract_asset_id_from_key(object_key, prefix)
            if not asset_id:
                logger.info(f"Could not extract asset ID from {object_key}, skipping processing but forwarding to indexers")
                return False, True, f"Could not extract asset ID from {object_key}"

        # 1.c Check if the key is VAMS system data and must be skipped.
        #
        # Tested over EVERY path segment of the whole key, matching fileIndexer and
        # workflowTriggerDispatch. The previous form tested only the extracted asset id -- the first
        # segment after the configured prefix -- which missed a reserved folder nested below an asset
        # id, and could not run at all for a key that does not start with the configured prefix
        # (extraction returns None above).
        if _is_system_key(object_key, prefix):
            logger.info(f"Key {object_key} contains a reserved VAMS folder segment, skipping")
            return False, False, f"Key {object_key} contains a reserved VAMS folder segment"

        # 1.c' An object of an imported folder belongs to the asset that imported it.
        import_owner = record.get(IMPORT_RECORD_FIELD)
        if isinstance(import_owner, dict):
            return process_imported_record(record, bucket_name, object_key, prefix, import_owner, binding_out,
                                           bucket_id=bucket_id, receive_count=receive_count,
                                           owner_rows=owner_rows)

        # 1.d The first folder is an asset id only for the fast path and for auto-create. A file in
        # any other stored location is found through the location index whatever its first folder is.
        first_folder_valid = bool(asset_id) and validate_asset_id(asset_id)

        # 1.e Determine WHAT HAPPENED before doing anything: the ObjectCreated event of a metadata stamp
        # copy an earlier release of this handler made describes no change a consumer needs to see.
        # Everything after this point — asset lookup/creation, the VAMS tags, the asset type
        # recomputation, the version-history row — has already run for the write that preceded the
        # copy, and every one of them would run a second time on identical content.
        #
        # Returns processed-successfully so the SQS message is deleted, and should_index False so
        # neither the indexers nor the fileUpload trigger see it. This is the ONE case where a
        # withheld record is not "out of scope": it is the same file the previous record already
        # carried, which is why withholding it loses nothing.
        if is_vams_metadata_stamp_echo(record):
            logger.info(
                f"Key {object_key} event is this handler's own metadata stamp "
                f"({record.get('eventName')}); no change to process or forward"
            )
            return True, False, f"Skipped own metadata stamp echo for {object_key}"

        base_prefix = normalize_base_prefix(prefix)
        asset_table = dynamodb.Table(asset_table_name)
        # A redelivered record resolves again without the per-container index cache.
        use_index_cache = not (receive_count and receive_count > 1)

        # 2.a Fast path: the first folder under the prefix names the asset (BucketIdGSI). A hit counts
        # only when that asset's stored location holds the key and no other stored location does: the
        # location of another asset nested in it, or another live asset at the same location (D10).
        resolved_by = RESOLVED_BY_FAST_PATH
        owner_asset_id = asset_id
        owner_bucket_id = bucket_id
        # On a {databaseId}/{assetId} registration the first two folders name the asset by its key.
        layout_archived_row = None
        if database_layout:
            asset_data, layout_archived_row = (
                lookup_asset_in_database(database_folder, asset_id, bucket_id, registration, object_key)
                if first_folder_valid and database_folder else (None, None))
            first_folder_tie = []
        else:
            asset_data, first_folder_tie = (lookup_asset_for_key(bucket_id, asset_id, base_prefix, object_key)
                                            if first_folder_valid else (None, []))
        if first_folder_tie:
            return reject_record(record, bucket_name, object_key, REJECTED_REASON_AMBIGUOUS,
                                 asset_id_entries(first_folder_tie))
        fast_path_row = None
        if asset_data:
            fast_path_location = asset_location_of(asset_data, base_prefix, asset_id)
            if held_by_another_location(asset_table, bucket_name, asset_data, fast_path_location, object_key,
                                        use_cache=use_index_cache):
                logger.info(f"Another stored location inside {fast_path_location} holds {object_key}; "
                            "resolving by location")
                fast_path_row, asset_data = asset_data, None

        # 2.b Otherwise the location index names the owner: the asset whose stored location is the deepest
        # that contains the key, live or archived (a live row wins over an archived one at one location).
        # An index hit counts at any time, an archived owner's included: that asset is restored from it
        # before the backfill marker exists exactly as after, so bucket sync and the indexers, which read
        # the same index, give the record one answer. Two live assets on one location attribute nothing;
        # the record goes to the rejected queue. A key the index cannot answer for is attributed as before
        # the index (first folder only).
        index_usable = True
        archived_asset = None
        if not asset_data:
            resolution = resolve_by_location(asset_table, bucket_name, object_key, include_archived=True,
                                             use_cache=use_index_cache)
            if resolution is None:
                index_usable = False
            elif resolution.status == RESOLVED_AMBIGUOUS:
                return reject_record(record, bucket_name, object_key, REJECTED_REASON_AMBIGUOUS,
                                     resolution.candidates)
            elif resolution.status == RESOLVED_FOUND:
                resolved_by = RESOLVED_BY_LOCATION_INDEX
                owner_asset_id = resolution.entry.asset_id
                owner_bucket_id = resolution.entry.bucket_id or bucket_id
                if resolution.entry.archived:
                    archived_asset = resolution.row
                else:
                    asset_data = resolution.row
            if fast_path_row is not None and not asset_data and not archived_asset:
                # The deeper row the index listed is gone, or the index cannot answer for the key: the
                # first folder decides, as before.
                asset_data = fast_path_row

        database_id_to_use = None
        created_location = None
        if asset_data:
            logger.info(f"Asset {owner_asset_id} found in bucket {owner_bucket_id} ({resolved_by})")
            database_id_to_use = asset_data.get('databaseId')
        else:
            # 2.c No live owner. Only a miss waits for readiness: until then the first folder decides as
            # before. Once it is ready, an auto-created asset may not overlap any asset's location.
            index_is_ready = index_usable and index_ready(asset_table_name)
            if not archived_asset and not index_is_ready and first_folder_valid:
                archived_asset = layout_archived_row if database_layout else lookup_archived_asset(bucket_id,
                                                                                                   asset_id)
                if archived_asset and not contains(asset_location_of(archived_asset, base_prefix, asset_id),
                                                   object_key):
                    # Stored elsewhere: an archived asset is restored only for a key its location holds,
                    # like a live one is found (D12). The id check below decides the key.
                    logger.info(f"Archived asset {asset_id} does not hold {object_key} at its stored location")
                    archived_asset = None

            # 2.d No asset holds the key. An asset of this registration that does hold it but that the lookups
            # above did not return (an index that has not caught up with a new row, or an archived row the
            # location index does not list) is used: a live one is looked up again on the next receive, an
            # archived one is restored. Otherwise the first folder becomes a new asset's id below, which
            # create_new_asset refuses when the target database already holds that id.
            if not asset_data and not archived_asset and first_folder_valid:
                holding = [row for row in asset_id_rows(asset_id) if str(row.get('bucketId') or '') == bucket_id
                           and contains(asset_location_of(row, base_prefix, asset_id), object_key)]
                if any(not str(row.get('databaseId') or '').endswith(ARCHIVED_DATABASE_SUFFIX) for row in holding):
                    logger.info(f"Asset {asset_id} holds {object_key} but was not found by its lookups; looking again")
                    raise RecordRedrive(f"Asset {asset_id} holds {object_key}; looking it up again",
                                        DEFERRED_AUTO_CREATE_VISIBILITY_SECONDS)
                if holding:
                    archived_asset = holding[0]
                    resolved_by, owner_asset_id, owner_bucket_id = RESOLVED_BY_FAST_PATH, asset_id, bucket_id

            if asset_data:
                logger.info(f"Asset {owner_asset_id} found in bucket {owner_bucket_id} ({resolved_by})")
            elif archived_asset:
                # A new file placed directly in S3 under an archived asset's location restores the
                # asset record (DynamoDB-only unarchive): the asset becomes active again but previously
                # archived files keep their delete markers — the files present under the location are
                # the asset's files, and users unarchive individual old files via the API.
                if not object_still_exists(bucket_name, object_key):
                    logger.info(
                        f"Object {object_key} no longer exists; not restoring archived asset {owner_asset_id}"
                    )
                    return True, True, f"Skipped stale create event for archived asset {owner_asset_id}"
                # Not while another live asset is stored at exactly the archived asset's location (the API
                # unarchive's rule, once the index is ready): the key goes where a key of a shared location
                # goes, the rejected-record queue, with no restore, ledger row, tags or binding. A live asset
                # nested in it, or around it, does not stop the restore.
                conflicts = unarchive_conflicts(asset_table, archived_asset, bucket_name,
                                                asset_location_of(archived_asset, base_prefix, owner_asset_id),
                                                asset_table_name=asset_table_name) if index_is_ready else []
                if conflicts:
                    logger.info(f"Not restoring archived asset {owner_asset_id} for {object_key}: another live "
                                "asset is stored at its location")
                    owner_entry = LocationEntry(
                        database_id=str(archived_asset.get('databaseId', '')), asset_id=owner_asset_id,
                        bucket_id=owner_bucket_id or '',
                        location=asset_location_of(archived_asset, base_prefix, owner_asset_id))
                    return reject_record(record, bucket_name, object_key,
                                         REJECTED_REASON_ARCHIVED_OWNER_LOCATION_IN_USE, [owner_entry] + conflicts)
                # Nor while a live asset of the database in another bucket holds an overlapping auxiliary base
                # (shared preview and viewer data): rejected the same way.
                if index_is_ready:
                    try:
                        assert_no_cross_bucket_aux_overlap(
                            asset_table, dynamodb.Table(s3_asset_buckets_table), asset_table_name,
                            str(archived_asset.get('databaseId', '')).replace(ARCHIVED_DATABASE_SUFFIX, ''),
                            bucket_name, asset_location_of(archived_asset, base_prefix, owner_asset_id),
                            include_archived=False)
                    except AssetLocationInUseError as e:
                        logger.info(f"Not restoring archived asset {owner_asset_id} for {object_key}: {e.owner}")
                        return reject_record(
                            record, bucket_name, object_key, REJECTED_REASON_ARCHIVED_OWNER_LOCATION_IN_USE,
                            [LocationEntry(database_id=str(archived_asset.get('databaseId', '')),
                                           asset_id=owner_asset_id, bucket_id=owner_bucket_id or '',
                                           location=asset_location_of(archived_asset, base_prefix, owner_asset_id))])
                restored_database_id = restore_archived_asset(owner_bucket_id, owner_asset_id, archived_asset,
                                                              bucket_name=bucket_name)
                if restored_database_id is ARCHIVED_RECORD_GONE:
                    # Deleted since the lookup: handled below like any other key with no asset.
                    logger.info(
                        f"Archived asset {owner_asset_id} no longer exists; "
                        f"treating {object_key} as a key with no asset"
                    )
                    archived_asset = None
                    resolved_by, owner_asset_id, owner_bucket_id = RESOLVED_BY_FAST_PATH, asset_id, bucket_id
                    if fast_path_row is not None:
                        # A nested archived owner gone since the lookup: the containing asset holds the key
                        asset_data = fast_path_row
                        database_id_to_use = asset_data.get('databaseId')
                elif not restored_database_id:
                    logger.error(f"Failed to restore archived asset {owner_asset_id}")
                    return False, True, f"Failed to restore archived asset {owner_asset_id}"
                else:
                    _log_sync("assetSync", "restore", database_id=restored_database_id, asset_id=owner_asset_id)
                    logger.info(
                        f"Restored archived asset {owner_asset_id} to database {restored_database_id} "
                        f"after direct S3 upload of {object_key}"
                    )
                    database_id_to_use = restored_database_id
            if not asset_data and not archived_asset:
                # No asset holds the key. With autoCreateAssets off the write is counted and nothing is created.
                if registration.get('autoCreateAssets') is False:
                    logger.info(f"No asset holds {object_key} and bucket registration {bucket_id} does not create "
                                "assets for direct writes; it is not attributed")
                    emit_bucket_sync_count(UNATTRIBUTED_METRIC, "autoCreateAssetsOff")
                    return False, True, f"{object_key} is not attributed (autoCreateAssets is off)"
                # Auto-create an asset for a new first-level folder. The folder name is a new asset id,
                # so it also follows the new-id rule; an existing asset was found by the lookups above.
                if not first_folder_valid or not new_asset_id_regex.fullmatch(asset_id):
                    logger.info(f"Asset ID {asset_id} is not valid, skipping processing but forwarding to indexers")
                    return False, True, f"Asset ID {asset_id} is not valid"
                # A folder name over the byte bound passes the character rule but would make an asset that the
                # API, the workflow execution records and the indexer cannot hold (#2588): skipped the same way,
                # at WARNING, since the rule it breaks is not visible in the name.
                if not new_asset_id_fits_byte_bound(asset_id):
                    logger.warning(
                        f"Asset ID {asset_id} is longer than {NEW_ASSET_ID_MAX_UTF8_BYTES} bytes in UTF-8, "
                        "skipping processing but forwarding to indexers"
                    )
                    return False, True, f"Asset ID {asset_id} is longer than {NEW_ASSET_ID_MAX_UTF8_BYTES} bytes"
                # A file directly under the base prefix is in no folder, so it names no asset: a folder is
                # an asset's location, and an asset created for the file would hold nothing (#1986). Counted
                # and forwarded to the indexers, never redriven.
                if not database_layout and is_directly_under_prefix(object_key, prefix):
                    logger.info(f"Not attributed: object {object_key} is not inside a folder under the "
                                "registration prefix")
                    emit_bucket_sync_count(UNATTRIBUTED_METRIC, "rootFile")
                    return False, True, f"{object_key} is not inside a folder under the registration prefix"
                folder_db = None
                if database_layout:
                    # The first folder names the database (requirement 5's rules), decided before anything is
                    # created; the asset's folder is the one the key names.
                    folder_db = folder_database(database_folder, bucket_id, registration)
                    if folder_db.action == 'reject':
                        return reject_record(record, bucket_name, object_key, folder_db.reason, [])
                    derived_location = parsed_key.folder
                else:
                    derived_location = derive_location({'baseAssetsPrefix': base_prefix}, '', asset_id)
                if index_is_ready:
                    refusal = auto_create_refusal(asset_table, bucket_name, derived_location)
                    if refusal:
                        logger.warning(f"Not auto-creating asset {asset_id} for {object_key}: {refusal}")
                        emit_bucket_sync_count(AUTO_CREATE_REFUSED_METRIC, "locationInUse")
                        return False, True, f"Auto-create of asset {asset_id} refused"
                    # The folder already holds other objects: an asset created through the API a
                    # moment ago may own one of them and not be in the index yet. Look again once.
                    if receive_count == 1 and folder_holds_other_objects(bucket_name, derived_location, object_key):
                        logger.info(f"Deferring the auto-create of asset {asset_id} for {object_key} once")
                        raise RecordRedrive(f"Deferred auto-create of asset {asset_id}",
                                            DEFERRED_AUTO_CREATE_VISIBILITY_SECONDS)

                # Guard against recreating a ghost asset from a stale / redelivered ObjectCreated event: if
                # the object no longer exists (deleted since the event was enqueued), write nothing, neither
                # the asset nor the database it would go in (#2709). It is checked before the database is
                # resolved, since resolving it can create the registration's fallback database. A genuinely
                # new file still exists here and proceeds to creation as intended. The record is still
                # forwarded to the indexers (should_index=True) so OpenSearch and other registered indexers
                # can reconcile their records for the file.
                if not object_still_exists(bucket_name, object_key):
                    logger.info(
                        f"Object {object_key} no longer exists; skipping asset (re)creation for {asset_id} "
                        "but forwarding event to indexers"
                    )
                    return True, True, f"Skipped stale create event for {object_key}"

                # Get or create database for this bucket/prefix: on a {databaseId}/{assetId} registration the
                # folder's database when it is assigned here (or created for it), else the fallback database.
                location_for_create = None
                if folder_db is not None and folder_db.action == 'use':
                    database_id_to_use = folder_db.database_id
                elif folder_db is not None and folder_db.action == 'create':
                    created_db = create_folder_database(bucket_id, folder_db.database_id, registration)
                    if created_db.action == 'reject':
                        return reject_record(record, bucket_name, object_key, created_db.reason, [])
                    database_id_to_use = created_db.database_id
                elif folder_db is not None:
                    # The folder names a database that does not exist: the registration's fallback database,
                    # never the one database assigned here, and the asset keeps the folder its key names.
                    database_id_to_use = get_or_create_fallback_database(bucket_id, bucket_name, prefix)
                    location_for_create = derived_location
                else:
                    database_id_to_use = get_or_create_database_for_bucket(bucket_id, bucket_name, prefix)

                if not database_id_to_use:
                    logger.error(f"Could not get or create database for bucket {bucket_id} (may be archived)")
                    return False, True, f"Could not get or create database for bucket {bucket_id}"

                # Create the asset
                logger.info(f"Creating new asset {asset_id} in database {database_id_to_use}")
                try:
                    created_asset_id = create_new_asset(
                        bucket_id, database_id_to_use, asset_id,
                        **({'location': location_for_create} if location_for_create else {}))
                except AssetIdInUseError as e:
                    # A live asset of this registration whose own folder holds the key was created a moment
                    # ago (a concurrent invocation, an index that has not caught up): the record is looked up
                    # again, as for an asset the lookups above missed, not refused.
                    if any(not str(row.get('databaseId') or '').endswith(ARCHIVED_DATABASE_SUFFIX)
                           and str(row.get('bucketId') or '') == bucket_id
                           and contains(asset_location_of(row, base_prefix, asset_id), object_key)
                           for row in e.holders):
                        logger.info(f"Asset {asset_id} holding {object_key} was created concurrently; "
                                    "looking it up again")
                        raise RecordRedrive(f"Asset {asset_id} holds {object_key}; looking it up again",
                                            DEFERRED_AUTO_CREATE_VISIBILITY_SECONDS)
                    # The bucket's database already has an asset with this id stored elsewhere: never a second
                    # asset with it in that database.
                    logger.info(f"Asset id {asset_id} of {object_key}'s first folder is in use in database "
                                f"{database_id_to_use} by an asset stored elsewhere; not auto-creating")
                    return reject_record(record, bucket_name, object_key, REJECTED_REASON_ASSET_ID_IN_USE,
                                         asset_id_entries(e.holders))
                except AssetLocationInUseError as e:
                    # An expected refusal: createAsset logged it once at WARNING with the asset that
                    # holds the location.
                    logger.info(f"Auto-create of asset {asset_id} for {object_key} refused: {e.owner}")
                    emit_bucket_sync_count(AUTO_CREATE_REFUSED_METRIC, e.reason)
                    return False, True, f"Auto-create of asset {asset_id} refused"
                if not created_asset_id:
                    logger.error(f"Failed to create asset {asset_id} in database {database_id_to_use}")
                    return False, True, f"Failed to create asset {asset_id} in database {database_id_to_use}"
                _log_sync("assetSync", "create", database_id=database_id_to_use, asset_id=asset_id)
                created_location = derived_location

        # The asset's stored location decides the file's path and the asset type. An asset created above is
        # at the folder its creation used.
        asset_location = (asset_location_of(asset_data or archived_asset, base_prefix, owner_asset_id)
                          if (asset_data or archived_asset or not created_location) else created_location)
        relative_path = relative_path_in(asset_location, object_key)
        if relative_path is None:
            relative_path = "/" + extract_relative_file_path(object_key, prefix, owner_asset_id)
        if binding_out is not None:
            binding_out.update(build_binding(database_id_to_use, owner_asset_id, owner_bucket_id,
                                             relative_path, resolved_by))

        # 3. An "init" import marker is deleted and not indexed when its asset is the first-level folder
        # named by its own id (however the asset was found). In any other stored location an object
        # named `init` is an ordinary file.
        first_level_folder = (parsed_key.folder if parsed_key else None) if database_layout \
            else derive_location({'baseAssetsPrefix': base_prefix}, '', asset_id)
        first_level_asset = owner_asset_id == asset_id and first_level_folder and asset_location == first_level_folder
        if first_level_asset and is_init_marker(object_key):
            # Check if versioning is enabled
            versioning_enabled = is_versioning_enabled(bucket_id)
            
            # Delete the init object
            logger.info(f"Deleting init object {object_key}")
            delete_result = delete_s3_object(bucket_name, object_key, versioning_enabled)
            if not delete_result:
                logger.error(f"Failed to delete init object {object_key}")
                return False, False, f"Failed to delete init object {object_key}"

            # The marker imports its folder: the files already there get no event of their own, so
            # they are typed and queued for import here. The marker itself is not indexed.
            # A listing or send that fails returns the record to its queue: the delete above finds
            # nothing to delete when it runs again, and the ledger skips the files already imported.
            update_asset_type(owner_bucket_id, owner_asset_id, bucket_name, asset_location, asset_data=asset_data,
                              database_id=database_id_to_use)
            try:
                queued = import_folder(bucket_name, asset_location,
                                       import_owner_of(database_id_to_use, owner_asset_id, owner_bucket_id),
                                       prefix)
            except Exception as e:
                logger.exception(f"The import of {asset_location} could not be queued; the init record is "
                                 f"received again: {e}")
                raise RecordRedrive(f"Import of {asset_location} not queued")
            return True, False, f"Deleted init object {object_key}; queued {queued} existing files"
        
        # 4. Update asset type from the files at the asset's stored location. The object itself is
        # never rewritten: a directly written file keeps its version, ETag, LastModified, headers,
        # storage class, tags and owner.
        update_asset_type(owner_bucket_id, owner_asset_id, bucket_name, asset_location, asset_data=asset_data,
                              database_id=database_id_to_use)

        # 5. Tag the version and record its change history row, which is also that version's sync
        # ledger entry (best-effort; never fails the sync). Skip folder markers (no version/content).
        # head_object returns 'null' for VersionId on buckets without versioning.
        object_metadata = None
        ledger = None
        if not object_key.endswith('/'):
            try:
                event_version_id = (record['s3'].get('object') or {}).get('versionId')
                head_kwargs = {'Bucket': bucket_name, 'Key': object_key}
                if event_version_id:
                    head_kwargs['VersionId'] = event_version_id
                head = s3_client.head_object(**head_kwargs)
                object_metadata = head.get('Metadata', {}) or {}
                last_modified = head.get('LastModified')
                version_id = head.get('VersionId') or event_version_id or 'null'
                tags = tag_version(owner_bucket_id, bucket_name, object_key, version_id,
                                   database_id_to_use, owner_asset_id)
                ledger = write_file_version_history(
                    database_id_to_use,
                    owner_asset_id,
                    relative_path,
                    version_id,
                    object_metadata,
                    last_modified.isoformat() if last_modified else "",
                    etag=head.get('ETag'),
                    size=head.get('ContentLength'),
                    resolved_by=resolved_by,
                    vams_tags=tags,
                )
            except Exception as e:
                logger.exception(f"History write skipped for {object_key}: {e}")

        # 5'. The version already arrived on the other ingest path, which forwarded it: dropped here, so the
        # indexers, the fileUpload triggers and the sync audit record see it once.
        if ledger == LEDGER_OTHER_PATH:
            count_dropped(DROP_OTHER_PATH)
            return True, False, f"{object_key} already arrived on the other ingest path"

        # 6. Check if object key ends with '/' (folder marker) - process but skip indexing
        if object_key.endswith('/'):
            logger.info(f"Folder marker detected: {object_key}, processing but skipping indexing")
            return True, False, f"Processed folder marker {object_key}"

        # Usage metrics: a file written at a path whose usage row was flagged archived (the file was
        # archived and written again) shows again. Every write path ends in this event, so the clear is
        # collected here for each created object and sent in batches at the end of the invocation (best effort, never raises, a no-op with the switch off).
        if isinstance(database_id_to_use, str) and not database_id_to_use.endswith("#deleted"):
            try:
                written_at = parse_event_time(record.get("eventTime")) if record.get("eventTime") else None
            except Exception:
                written_at = None
            buffer_revive(database_id_to_use, owner_asset_id, relative_path, written_at)

        if not _written_by_vams(object_metadata):
            _log_sync("fileSync", "created", database_id=database_id_to_use, asset_id=owner_asset_id,
                      file_path=relative_path,
                      bytes=(record.get('s3', {}).get('object') or {}).get('size'))
            # Usage metrics: a file written straight into the bucket is an upload by whoever wrote it.
            # Objects VAMS stamped are counted by the action that wrote them. When the object's metadata
            # could not be read its origin is unknown, so it is not counted (a VAMS write would count twice).
            if object_metadata is not None:
                record_upload(database_id_to_use, owner_asset_id, EXTERNAL_WRITE_ACTOR)
            else:
                logger.warning("Usage metric upload not counted: the object's metadata could not be read")
        return True, True, f"Successfully processed {object_key}"
    except RecordRedrive:
        raise
    except Exception as e:
        logger.exception(f"Error processing S3 record: {e}")
        # Unexpected failure mid-processing: still forward to the indexers so
        # OpenSearch and other registered indexers can reconcile independently.
        return False, True, f"Error processing S3 record."

def on_storage_event_created(event, bindings=None, receive_counts=None, redrives=None, registrations=None):
    """
    Process S3 storage events for created files
    
    This function handles S3 events for file creation, implementing the following process:
    1. Validates bucket and prefix against environment variables
    2. Checks if bucket and prefix have a record in S3 asset buckets table
    3. Skips special folders (temp-uploads, preview, pipeline)
    4. Validates asset ID format
    5. Looks up or creates assets/databases as needed
    6. Handles "init" files by deleting them
    7. Updates S3 metadata with database and asset IDs
    
    Args:
        event: The S3 event containing records to process
        bindings: Filled with each forwarded record's `vamsBinding`, by `record_identity`
        receive_counts: The SQS receive count of each record, by `record_identity`
        redrives: Filled with (record, visibility timeout) for each record to receive again
        registrations: Filled with the registration row of each forwarded record on the run-time path,
            by `record_identity` (the stamp of the message that forwards it)
        
    Returns:
        tuple: (success_status, successful_records) where success_status is a boolean
               indicating if processing completed without hard errors, and successful_records
               is a list of records that were successfully processed
    """
    logger.info(f"Processing storage event: {event_log_summary(event)}")
    
    success_count = 0
    error_count = 0
    skip_count = 0
    successful_records = []
    
    # The importing asset's row is read once per batch for its imported records.
    owner_rows = {}

    # Process each record in the event
    for record in event.get('Records', []):
        # Skip records without S3 information
        if not record.get('s3'):
            logger.warning("Record does not contain S3 information, skipping")
            skip_count += 1
            continue
            
        # Handle records with S3 information
        try:
            # Process the S3 record - now returns (success, should_index, message)
            binding = {}
            resolved = {}
            receive_count = (receive_counts or {}).get(record_identity(record))
            try:
                success, should_index, message = process_s3_record(
                    record, binding_out=binding, receive_count=receive_count, owner_rows=owner_rows,
                    registration_out=resolved)
            except RecordRedrive as redrive:
                if redrives is None:
                    error_count += 1
                    logger.error(f"Record could not be completed and cannot be returned to its queue: {redrive}")
                else:
                    redrives.append((record, redrive.visibility_timeout))
                    logger.info(f"Record returned to its queue: {redrive}")
                continue
            if should_index and binding and bindings is not None:
                bindings[record_identity(record)] = binding
            if should_index and resolved and registrations is not None:
                registrations[record_identity(record)] = resolved

            # Forward to the indexers whenever should_index is True — even when
            # VAMS-side processing failed or was skipped — so OpenSearch and other
            # registered indexers can reconcile their records independently.
            if should_index:
                successful_records.append(record)
                logger.info(f"Record queued for indexing: {message}")

            # Track success/failure counts
            if success:
                success_count += 1
                if not should_index:
                    logger.info(f"Successfully processed record but skipping indexing: {message}")
            else:
                # Classify a non-success result as a skip (benign, expected) vs
                # an error (something that actually failed mid-action). Skips
                # are events we intentionally decline to process — wrong
                # bucket/prefix, special folders like temp-uploads, invalid
                # asset IDs, etc. Errors are downstream action failures like
                # "Failed to ..." or "Could not get or create ...".
                #
                # Note: the message comes from process_s3_record above. None
                # of its benign-skip messages naturally contain the word
                # "skipping", so the older substring-based check was
                # miscategorizing every skip as an error. We now match against
                # the error-prefix set explicitly and default to skip.
                _error_prefixes = (
                    "Record does not contain S3 information",
                    "Failed to",
                    "Could not get or create",
                    "Error processing",
                )
                if any(message.startswith(p) for p in _error_prefixes):
                    error_count += 1
                    logger.error(f"Error processing record: {message}")
                else:
                    skip_count += 1
                    logger.info(f"Skipped record: {message}")
        except Exception as e:
            # Catch any unexpected exceptions during record processing
            error_count += 1
            logger.exception(f"Unexpected error processing record: {e}")
    
    # Log summary of processing results
    logger.info(f"Processed {len(event.get('Records', []))} records: {success_count} successful, {error_count} errors, {skip_count} skipped")
    
    # Return success status and list of successful records
    return (error_count == 0 or success_count > 0), successful_records

def _sqs_messages_with_s3_records(event) -> List[Tuple[Dict, List[Dict]]]:
    """Each SQS message of the event with the S3 records its body carries (an SNS notification or an
    S3 event), parsed as parse_event parses them. Empty for any other event shape."""
    pairs = []
    records = (event or {}).get('Records') or [] if isinstance(event, dict) else []
    if not records or not isinstance(records[0], dict) or records[0].get('eventSource') != 'aws:sqs':
        return pairs
    for sqs_record in records:
        try:
            body = json.loads(sqs_record.get('body') or '')
            if isinstance(body, dict) and 'Message' in body:
                body = json.loads(body['Message'])
        except (TypeError, ValueError):
            continue
        s3_records = body.get('Records') if isinstance(body, dict) else None
        if isinstance(s3_records, list):
            pairs.append((sqs_record, s3_records))
    return pairs


def receive_counts_by_record(event) -> Dict[str, int]:
    """The SQS `ApproximateReceiveCount` of each S3 record's message, by `record_identity`."""
    counts = {}
    for sqs_record, s3_records in _sqs_messages_with_s3_records(event):
        try:
            count = int((sqs_record.get('attributes') or {}).get('ApproximateReceiveCount') or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        for s3_record in s3_records:
            counts[record_identity(s3_record)] = count
    return counts


_queue_urls: Dict[str, str] = {}


def queue_url_for_arn(queue_arn: str) -> Optional[str]:
    """The URL of the SQS queue an event-source record came from (cached per container). Read with
    GetQueueUrl so no endpoint suffix is assumed for the partition."""
    if queue_arn in _queue_urls:
        return _queue_urls[queue_arn]
    parts = (queue_arn or '').split(':')
    if len(parts) < 6 or not parts[5]:
        return None
    url = sqs_client.get_queue_url(QueueName=parts[5], QueueOwnerAWSAccountId=parts[4])['QueueUrl']
    _queue_urls[queue_arn] = url
    return url


def redrive_failures(event, redrives) -> List[Dict[str, str]]:
    """The batch item failures of the messages whose records are to be received again. A message is
    first given the visibility timeout its record asks for; when that fails it keeps the queue's."""
    failures: List[Dict[str, str]] = []
    if not redrives:
        return failures
    seen = set()
    pairs = _sqs_messages_with_s3_records(event)
    for record, visibility_timeout in redrives:
        for sqs_record, s3_records in pairs:
            message_id = sqs_record.get('messageId')
            if record not in s3_records or not message_id or message_id in seen:
                continue
            seen.add(message_id)
            failures.append({'itemIdentifier': message_id})
            if visibility_timeout is None:
                continue
            try:
                queue_url = queue_url_for_arn(sqs_record.get('eventSourceARN') or '')
                if queue_url:
                    sqs_client.change_message_visibility(QueueUrl=queue_url,
                                                         ReceiptHandle=sqs_record.get('receiptHandle'),
                                                         VisibilityTimeout=visibility_timeout)
            except Exception as e:
                logger.warning(f"Could not set the visibility timeout of message {message_id}: {e}")
    return failures


def merge_failures(*failure_lists) -> List[Dict[str, str]]:
    """Batch item failures from several sources, each message named once."""
    merged, seen = [], set()
    for failures in failure_lists:
        for failure in failures or []:
            identifier = failure.get('itemIdentifier')
            if identifier and identifier not in seen:
                seen.add(identifier)
                merged.append(failure)
    return merged


def relative_path_for_key(asset_location: str, object_key: str, prefix: str, asset_id: str,
                          resolved_by: str) -> Optional[str]:
    """The asset-relative path (leading `/`) of a key in its asset, or None when the asset's stored
    location does not hold it. A legacy first-folder match falls back to the path after the folder."""
    relative = relative_path_in(asset_location, object_key)
    if relative is None and resolved_by == RESOLVED_BY_FAST_PATH:
        relative = "/" + extract_relative_file_path(object_key, prefix, asset_id)
    return relative


def parse_event(event):
    """
    Parse the event to handle different sources (SQS, SNS, direct S3)
    
    Args:
        event: The event to parse
        
    Returns:
        dict: The parsed S3 event
    """
    try:
        # Check if this is a direct S3 event
        if 'Records' in event and event['Records'] and 'eventSource' in event['Records'][0] and event['Records'][0]['eventSource'] == 'aws:s3':
            logger.info("Detected direct S3 event")
            return event
        
        # Check if this is an SQS event
        if 'Records' in event and event['Records'] and 'eventSource' in event['Records'][0] and event['Records'][0]['eventSource'] == 'aws:sqs':
            logger.info("Detected SQS event")
            s3_events = []
            
            for record in event['Records']:
                if not record.get('body'):
                    logger.warning("SQS record missing body field, skipping")
                    continue
                
                try:
                    parsed_body = json.loads(record['body'])
                    
                    # Check if this is an SNS message
                    if 'Message' in parsed_body:
                        try:
                            # Try to parse the Message field as JSON
                            message = json.loads(parsed_body['Message'])
                            if 'Records' in message:
                                s3_events.append(message)
                        except json.JSONDecodeError as e:
                            # Handle case where Message is not valid JSON
                            logger.warning(
                                f"SNS Message field is not valid JSON ({len(parsed_body['Message'])} characters): {e}"
                            )
                            # If Message contains S3 event data in a non-standard format, try to extract it
                            if 's3' in parsed_body['Message'] or 'bucket' in parsed_body['Message']:
                                logger.info("Attempting to process Message as raw S3 event data")
                                # Create a placeholder event with the raw message for further processing
                                s3_events.append({
                                    'Records': [{
                                        'eventSource': 'aws:s3',
                                        'rawMessage': parsed_body['Message']
                                    }]
                                })
                    elif 'Records' in parsed_body:
                        s3_events.append(parsed_body)
                except json.JSONDecodeError as e:
                    logger.exception(f"Error parsing SQS record body as JSON: {e}")
                except Exception as e:
                    logger.exception(f"Unexpected error parsing SQS record: {e}")
            
            if s3_events:
                # Combine all S3 events into a single event
                combined_event = {'Records': []}
                for event in s3_events:
                    if 'Records' in event:
                        combined_event['Records'].extend(event['Records'])
                
                return combined_event
        
        # Check if this is an SNS event
        if 'Records' in event and event['Records'] and 'EventSource' in event['Records'][0] and event['Records'][0]['EventSource'] == 'aws:sns':
            logger.info("Detected SNS event")
            s3_events = []
            
            for record in event['Records']:
                if not record.get('Sns') or not record['Sns'].get('Message'):
                    logger.warning("SNS record missing Sns.Message field, skipping")
                    continue
                
                try:
                    message = json.loads(record['Sns']['Message'])
                    if 'Records' in message:
                        s3_events.append(message)
                except json.JSONDecodeError as e:
                    logger.warning(
                        f"SNS Message field is not valid JSON ({len(record['Sns']['Message'])} characters): {e}"
                    )
                    # If Message contains S3 event data in a non-standard format, try to extract it
                    if 's3' in record['Sns']['Message'] or 'bucket' in record['Sns']['Message']:
                        logger.info("Attempting to process SNS Message as raw S3 event data")
                        # Create a placeholder event with the raw message for further processing
                        s3_events.append({
                            'Records': [{
                                'eventSource': 'aws:s3',
                                'rawMessage': record['Sns']['Message']
                            }]
                        })
                except Exception as e:
                    logger.exception(f"Unexpected error parsing SNS message: {e}")
            
            if s3_events:
                # Combine all S3 events into a single event
                combined_event = {'Records': []}
                for event in s3_events:
                    if 'Records' in event:
                        combined_event['Records'].extend(event['Records'])
                
                return combined_event
    except Exception as e:
        logger.exception(f"Error parsing event: {e}")
    
    # Return the original event if we couldn't parse it
    logger.warning("Could not parse event into a standard format, returning original event")
    return event


@audited_handler
def lambda_handler_created(event, context):
    """
    Handler for file creation events from SQS
    
    This function is the main entry point for processing file creation events.
    It parses the event from different sources (SQS, SNS, direct S3),
    processes the storage event, and runs the OpenSearch indexing lambda for
    every record flagged for indexing — including records whose VAMS-side
    processing failed or was skipped, so OpenSearch and other registered
    indexers can reconcile their records independently. Only truly
    out-of-scope records (wrong bucket/prefix, reserved folders, init files,
    folder markers, malformed records) are withheld from the indexers.

    Args:
        event: The event from the event source (SQS, SNS, or direct S3)
        context: The Lambda context

    Returns:
        dict: for an SQS batch, `batchItemFailures` naming the messages whose records did not
        reach the file indexer topic (every message when the invocation failed unexpectedly);
        an empty list when all of them did.
    """
    logger.info(f"File creation event received: {event_log_summary(event)}")

    failures = []
    redrives = []
    global _time_left_ms
    _time_left_ms = getattr(context, "get_remaining_time_in_millis", None)
    _start_invocation()

    # An Amazon S3 event delivered through EventBridge (the run-time queues) is read as an S3 event
    # notification from here on; one this function cannot read is dropped.
    event, unreadable = normalize_sqs_event(event)
    for reason, count in unreadable.items():
        count_dropped(reason, count)

    # Continuations of a folder import listing carry no S3 records.
    event, import_requests = split_import_requests(event)
    for message_id, request in import_requests:
        try:
            continue_import(request)
        except Exception as e:
            logger.exception(f"Import listing could not continue: {e}")
            failures.append({"itemIdentifier": message_id})
    if not event.get("Records"):
        _report_dropped("lambda_handler_created")
        return with_batch_item_failures({}, event, failures)

    try:
        # Parse the event to handle different sources
        parsed_event = parse_event(event)

        # Process the storage event if it contains records
        if parsed_event.get('Records'):
            # Process the storage event and get success status and indexable records
            bindings = {}
            registrations = {}
            success, successful_records = on_storage_event_created(
                parsed_event, bindings=bindings, receive_counts=receive_counts_by_record(event),
                redrives=redrives, registrations=registrations)

            if not success:
                logger.warning("Hard errors encountered during storage event processing")

            # Publish every record flagged for indexing, regardless of hard errors
            # elsewhere in the batch — withholding them would leave OpenSearch and
            # other registered indexers out of sync.
            if successful_records:
                for registration, records in forwarding_groups(successful_records, registrations):
                    failures = failures + forward_created_records(event, records, bindings, registration)
            else:
                logger.info("No records to publish, skipping file indexer SNS publish")
        else:
            logger.warning("No records found in parsed event, nothing to process")
    except Exception as e:
        logger.exception(f"Unhandled error in lambda_handler_created: {e}")
        # Which records reached the indexers is unknown, so every message is redriven.
        failures = failures + all_batch_item_failures(event)

    _report_dropped("lambda_handler_created")
    # Usage metrics: send the revives collected for the created files, 10 per SendMessageBatch call (best
    # effort, never raises, and nothing was collected with the switch off).
    flush_revives()
    return with_batch_item_failures({}, event, merge_failures(failures, redrive_failures(event, redrives)))


def forwarding_groups(records: List[Dict], registrations: Optional[Dict]) -> List[Tuple[Optional[Dict], List[Dict]]]:
    """The records to forward, grouped by the registration stamped on their message. The static path forwards
    one group under its own registration (None). The run-time path forwards one group per registration it
    resolved (bucketId); a record it resolved none for is dropped (counted), as it serves only active
    run-time registrations."""
    if asset_bucket_name:
        return [(None, records)] if records else []
    groups: Dict[str, Tuple[Dict, List[Dict]]] = {}
    for record in records:
        registration = (registrations or {}).get(record_identity(record))
        if not registration or not registration.get('bucketId'):
            count_dropped(DROP_NO_REGISTRATION)
            continue
        groups.setdefault(registration['bucketId'], (registration, []))[1].append(record)
    return list(groups.values())


def forward_created_records(event, records: List[Dict], bindings: Dict, registration: Optional[Dict]) -> List[Dict]:
    """Publish created records to the file indexer topic and, when that succeeded, to the orchestration bus
    (fileUpload triggers), stamped with `registration` (None: this function's own). Returns the batch item
    failures of the messages to receive again."""
    # Build filtered event preserving original structure
    filtered_event = build_filtered_event(event, records, bindings)
    if not filtered_event:
        logger.error("Indexable records could not be matched to their messages; reporting the batch for redrive")
        return all_batch_item_failures(event)
    logger.info(f"Publishing {len(records)} records to file indexer SNS")
    stamp_kwargs = {"registration": registration} if registration is not None else {}
    if publish_to_file_indexer_sns(filtered_event, **stamp_kwargs):
        # Publish to the orchestration EventBridge bus for the fileUpload trigger
        # dispatcher. Pass the flat S3 records so a clean detail is published.
        triggering = [with_binding(r, bindings) for r in records
                      if IMPORTED_FILES_START_UPLOAD_WORKFLOWS or not r.get(IMPORT_RECORD_FIELD)]
        if triggering:
            publish_to_orchestration_bus(triggering, **stamp_kwargs)
        return []
    # The indexers never saw these records, so their messages are redriven.
    # The trigger is published by the delivery that reaches the topic, so a
    # file fires its fileUpload trigger once rather than once per delivery.
    return all_batch_item_failures(filtered_event)


@audited_handler
def lambda_handler_deleted(event, context):
    """
    Handler for file deleted events from SQS
    
    This function is the entry point for processing file deletion events.
    For deletions, we update the asset type if the file is not a folder marker,
    then run the OpenSearch indexing lambda to update the search index.

    Records are forwarded to the file indexer even when VAMS-side processing is
    skipped or fails (e.g. the asset record or file is already gone) — the
    indexers must still see the delete so OpenSearch and other registered
    indexers can remove their records. Only truly out-of-scope records (no S3
    info, init files, folder markers, reserved folders) are withheld.

    Args:
        event: The event from the event source (SQS, SNS, or direct S3)
        context: The Lambda context

    Returns:
        dict: for an SQS batch, `batchItemFailures` naming the messages whose records did not
        reach the file indexer topic (every message when the invocation failed unexpectedly);
        an empty list when all of them did.
    """
    logger.info(f"File deletion event received: {event_log_summary(event)}")

    failures = []
    # Records whose registration could not be read: received again, not forwarded in this run.
    redrives = []
    # The run-time path's registration of each record it forwards (the stamp of its message).
    record_registrations = {}
    _start_invocation()
    event, unreadable = normalize_sqs_event(event)
    for reason, count in unreadable.items():
        count_dropped(reason, count)

    try:
        # Parse the event to handle different sources
        parsed_event = parse_event(event)

        # Process records if present
        if parsed_event.get('Records'):
            indexable_records = []
            bindings = {}

            # Check each record for files that are not folder markers
            for record in parsed_event.get('Records', []):
                # Skip records without S3 information
                if not record.get('s3'):
                    logger.warning("Record does not contain S3 information, skipping")
                    continue

                # Extract bucket name and object key. S3 event notifications deliver
                # the key URL-encoded per AWS spec (spaces → '+', specials → '%XX');
                # decode it here so metadata paths and S3 version lookups operate on
                # the actual object key. The record forwarded to the indexers keeps
                # the key exactly as received — fileIndexer applies its own decoding.
                bucket_name = record['s3']['bucket']['name']
                raw_object_key = record['s3']['object']['key']
                object_key = decode_s3_event_key(raw_object_key)

                # Skip init import markers entirely (both processing and indexing)
                if is_init_marker(object_key):
                    logger.info(f"Skipping init file: {object_key}")
                    continue

                # Skip folder markers (objects ending with '/')
                if object_key.endswith('/'):
                    logger.info(f"Skipping folder marker: {object_key}")
                    continue

                # VAMS-side cleanup (metadata deletion, asset type update) is
                # best-effort per record: any skip or failure below still forwards
                # the record to the indexers.
                try:
                    # Copy prefix
                    prefix = asset_bucket_prefix

                    # Make sure prefix doesn't start with a '/'
                    if prefix and prefix != '/':
                        prefix = prefix.lstrip('/')

                    # Use the configured prefix or empty string
                    prefix = prefix or ""

                    # Get bucket ID: the static path's configured pair, or on the run-time path the active
                    # run-time registration whose location holds the key (anything else is dropped, not
                    # forwarded; a validation probe's delete is recorded on its row).
                    if asset_bucket_name:
                        bucket_id = get_bucket_id(bucket_name, prefix)
                        if not bucket_id and guards_ingest_paths() and pair_has_runtime_row(bucket_name, prefix):
                            count_dropped(DROP_RUNTIME_REGISTRATION)
                            continue
                    else:
                        try:
                            runtime_row, drop_reason = runtime_registration(bucket_name, object_key)
                            probe_run = (validation_probe_run_id(runtime_row, object_key)
                                         if runtime_row and registration_source(runtime_row) == SOURCE_RUNTIME
                                         and not is_retired(runtime_row) else None)
                            if probe_run is not None:
                                record_validation_probe(runtime_row, probe_run, record, PROBE_DELETED_FIELD)
                        except RecordRedrive:
                            redrives.append((record, None))
                            continue
                        if probe_run is not None:
                            count_dropped(DROP_VALIDATION_PROBE)
                            continue
                        if drop_reason:
                            count_dropped(drop_reason)
                            continue
                        bucket_id = runtime_row.get('bucketId')
                        prefix = normalize_base_prefix(runtime_row.get('baseAssetsPrefix'))
                        record_registrations[record_identity(record)] = runtime_row
                    if not bucket_id:
                        logger.info(f"No bucket ID found for {bucket_name} with prefix {prefix}, skipping cleanup but forwarding to indexers")
                        indexable_records.append(record)
                        continue

                    # Extract asset ID from the object key: the first folder, or on a {databaseId}/{assetId}
                    # registration the second (the first names the database). A registration read that
                    # fails redrives the record, so its layout is never guessed.
                    try:
                        registration = registration_row(bucket_id) or {}
                        if asset_bucket_name and guards_ingest_paths():
                            registration, bucket_id = static_path_registration(bucket_name, prefix, bucket_id,
                                                                               registration)
                    except RecordRedrive:
                        redrives.append((record, None))
                        continue
                    if registration is None:
                        count_dropped(DROP_RUNTIME_REGISTRATION)
                        continue
                    database_layout = names_database(registration)
                    parsed_key = parse_layout({**registration, 'baseAssetsPrefix': prefix}, object_key) \
                        if database_layout else None
                    asset_id = (parsed_key.asset_id if parsed_key else '') if database_layout \
                        else extract_asset_id_from_key(object_key, prefix)
                    if not asset_id and not database_layout:
                        logger.info(f"Could not extract asset ID from {object_key}, skipping cleanup but forwarding to indexers")
                        indexable_records.append(record)
                        continue

                    # Skip VAMS system data (never indexed). Segment-wise over the whole key for the
                    # same reasons as the created path above.
                    if _is_system_key(object_key, prefix):
                        logger.info(f"Key {object_key} contains a reserved VAMS folder segment, skipping")
                        continue

                    # The asset that holds the key, read once: its first folder (BucketIdGSI, live
                    # rows), else the location index (live or archived rows). The asset type update
                    # below takes the row rather than reading it again.
                    base_prefix = normalize_base_prefix(prefix)
                    first_folder_valid = bool(asset_id) and validate_asset_id(asset_id)
                    resolved_by = RESOLVED_BY_FAST_PATH
                    owner_asset_id, owner_bucket_id = asset_id, bucket_id
                    if database_layout:
                        asset_data = (lookup_asset_in_database(parsed_key.database_id, asset_id, bucket_id,
                                                               registration, object_key)[0]
                                      if first_folder_valid else None)
                    else:
                        asset_data, _first_folder_tie = (lookup_asset_for_key(bucket_id, asset_id, base_prefix,
                                                                              object_key)
                                                         if first_folder_valid else (None, []))
                    fast_path_row = None
                    if asset_data:
                        fast_path_location = asset_location_of(asset_data, base_prefix, asset_id)
                        if held_by_another_location(dynamodb.Table(asset_table_name), bucket_name, asset_data,
                                                    fast_path_location, object_key):
                            # The deepest stored location that contains the key owns it (D10)
                            fast_path_row, asset_data = asset_data, None
                    if not asset_data:
                        resolution = resolve_by_location(dynamodb.Table(asset_table_name), bucket_name,
                                                         object_key, include_archived=True)
                        if resolution is not None and resolution.status == RESOLVED_FOUND:
                            asset_data = resolution.row
                            resolved_by = RESOLVED_BY_LOCATION_INDEX
                            owner_asset_id = resolution.entry.asset_id
                            owner_bucket_id = resolution.entry.bucket_id or bucket_id
                        elif fast_path_row is not None and (resolution is None
                                                            or resolution.status != RESOLVED_AMBIGUOUS):
                            asset_data = fast_path_row
                    if not asset_data:
                        # The asset record may already be gone (asset-level delete); the record is
                        # still forwarded so the indexers can clean up.
                        if first_folder_valid:
                            logger.info(f"Asset {asset_id} not found in bucket {bucket_id}; skipping metadata cleanup")
                        else:
                            logger.info(f"Asset ID {asset_id} is not valid, skipping cleanup but forwarding to indexers")
                        indexable_records.append(record)
                        continue

                    asset_location = asset_location_of(asset_data, base_prefix, owner_asset_id)
                    database_id_for_asset = str(asset_data.get('databaseId', ''))
                    asset_is_live = not database_id_for_asset.endswith('#deleted')
                    live_database_id = (database_id_for_asset if asset_is_live
                                        else database_id_for_asset[:-len('#deleted')])

                    # Key spellings to clean up: the decoded key is the real object
                    # key for an encoded event, while a key delivered without any
                    # encoding applied is real as delivered (a literal '+' in a
                    # filename decodes to a space). Both are handled when they differ.
                    key_spellings = [object_key]
                    if raw_object_key != object_key:
                        key_spellings.append(raw_object_key)

                    # Only delete metadata/attributes when the file is permanently
                    # gone (no versions or delete markers remain under any spelling).
                    # A delete-marker event from an archive flow is reversible —
                    # unarchive restores the file and must find its metadata intact.
                    # Remaining versions under either spelling, or an error reading
                    # version state, preserve the metadata. Metadata rows are keyed by
                    # the live database id and the path relative to the asset's location.
                    permanently_deleted = all(
                        is_object_permanently_deleted(bucket_name, key) for key in key_spellings
                    )
                    if permanently_deleted:
                        for key in key_spellings:
                            relative_file_path = relative_path_for_key(asset_location, key, prefix,
                                                                       owner_asset_id, resolved_by)
                            if relative_file_path is None:
                                continue
                            logger.info(f"Deleting metadata/attributes for permanently deleted file: {relative_file_path}")
                            delete_file_metadata_on_s3_delete(live_database_id, owner_asset_id, relative_file_path)
                    else:
                        logger.info(f"File {object_key} still has versions (archived); preserving metadata/attributes")

                    relative_path = relative_path_for_key(asset_location, object_key, prefix,
                                                          owner_asset_id, resolved_by)
                    if relative_path is not None:
                        bindings[record_identity(record)] = build_binding(
                            live_database_id, owner_asset_id, owner_bucket_id, relative_path, resolved_by)

                    # A delete marker is a version of the file the version list shows: one made straight in
                    # Amazon S3 is recorded as a direct change; a marker VAMS made keeps the row VAMS wrote (#2151)
                    marker_version_id = (record['s3'].get('object') or {}).get('versionId')
                    if (relative_path is not None and marker_version_id
                            and str(record.get('eventName') or '') == 'ObjectRemoved:DeleteMarkerCreated'):
                        write_direct_delete_marker_history(live_database_id, owner_asset_id, relative_path,
                                                           marker_version_id, record.get('eventTime'),
                                                           resolved_by=resolved_by)

                    # Update asset type based on remaining files (a live asset only)
                    if asset_is_live:
                        logger.info(f"Updating asset type for {owner_asset_id} after file deletion")
                        update_asset_type(owner_bucket_id, owner_asset_id, bucket_name, asset_location,
                                          asset_data=asset_data)

                    logger.info(f"Successfully processed deletion for {object_key}")
                except Exception as e:
                    logger.exception(f"Error processing deletion record for {object_key}; forwarding to indexers anyway: {e}")

                # Forward the record to the indexers regardless of cleanup outcome
                indexable_records.append(record)

            # Only publish to SNS if we have records to index
            if indexable_records:
                for registration, group in forwarding_groups(indexable_records, record_registrations):
                    # Build filtered event preserving original structure
                    filtered_event = build_filtered_event(event, group, bindings)

                    if filtered_event:
                        logger.info(f"Publishing {len(group)} deletion records to file indexer SNS")
                        stamp_kwargs = {"registration": registration} if registration is not None else {}
                        if not publish_to_file_indexer_sns(filtered_event, **stamp_kwargs):
                            # The indexers never saw these deletes, so their messages are redriven.
                            failures = failures + all_batch_item_failures(filtered_event)
                    else:
                        logger.error("Indexable deletion records could not be matched to their messages; reporting the batch for redrive")
                        failures = failures + all_batch_item_failures(event)
            else:
                logger.info("No deletion records to publish, skipping file indexer SNS publish")
        else:
            logger.warning("No records found in parsed deletion event, nothing to process")
    except Exception as e:
        logger.exception(f"Error in lambda_handler_deleted: {e}")
        # Which records reached the indexers is unknown, so every message is redriven.
        failures = all_batch_item_failures(event)

    _report_dropped("lambda_handler_deleted")
    return with_batch_item_failures({}, event, merge_failures(failures, redrive_failures(event, redrives)))
