# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The state of a row in the S3 asset buckets table (a bucket registration).

Inside VAMS a bucket registration is identified by its `bucketId`. The deploy-time custom resource
(`handlers/buckets/crPopulateS3AssetBucketsTable.py`) writes the rows of the configuration, updating only the attributes it owns,
and it never deletes a row, so an asset or a database that names a `bucketId` always resolves it. These
attributes say what a row still stands for:

- `retired` (True), reported as `disconnected`: the registration left the deployment's configuration. The row stays so the assets
  and databases that name its `bucketId` still resolve, but it answers no lookup by bucket name and
  prefix, is never the default bucket and is not offered for a new database. The custom resource sets
  `isDefault` False on it too. A registration that returns to the configuration is matched on its
  bucket name and prefix, keeps its `bucketId` and loses the flag.
- `duplicateOfBucketId`: a second row for the same bucket name and prefix (an earlier release minted a
  new `bucketId` when only the prefix's spelling changed, for example `assets` to `assets/`). The row
  names the registration that answers lookups by name and prefix (its primary). Both describe the same
  S3 location, so an asset of either belongs to that location, and `same_registration` treats them
  as one.

- `source`: `static` for a row the custom resource writes from the configuration (a row without the
  field is one too), `runtime` for a registration added at run time. The custom resource never rewrites
  or retires a runtime row of a location the configuration does not name; a runtime row of a configured
  location is adopted (it becomes a configuration row with its `bucketId`, `adoptedAt` and a `transitions`
  entry). A runtime row's `status` (`pending`, `active`, `disabled`) is its own.

Each row also carries what serves it: `bucketRegion`, `bucketAccountId`, `defaultSyncDatabaseId` (bucket
sync's fallback database) and `bucketKmsKeyArn` when the bucket uses a customer managed key.

- `assetLayout`: where a new asset's folder goes under the prefix, `{assetId}` or `{databaseId}/{assetId}`
  (`layout_of`; a row without it is `{assetId}`). The custom resource writes it only on a row it creates, so
  the stored layout wins. `layoutExplicit` records whether it came from the configuration.
  `autoCreateAssets` (missing means true) and `autoCreateDatabases` (missing means false) are bucket sync's
  settings for a direct write into a folder no asset owns.

The helpers are pure: callers read the rows (bucketNameGSI, a scan, a get by `bucketId`) and pass them in.
"""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from common.assetLocations import normalize_base_prefix
from models.common import BucketNotConnectedError
from common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS
# The layout of a registration's new assets (`assetLayout`, written by the custom resource; missing on a row
# from an earlier version, which is `{assetId}`). Defined beside the key composition that follows it.
from common.assetLocations import (  # noqa: F401 (re-exported for the registration readers)
    ASSET_LAYOUT_ASSET_ID,
    ASSET_LAYOUT_DATABASE_ASSET_ID,
    ASSET_LAYOUT_FIELD,
    ASSET_LAYOUTS,
    layout_of,
    names_database,
)

REGISTRATION_RETIRED_FIELD = "retired"
REGISTRATION_DUPLICATE_OF_FIELD = "duplicateOfBucketId"
REGISTRATION_SOURCE_FIELD = "source"
REGISTRATION_STATUS_FIELD = "status"
# What a deployment's adoption of a run-time registration writes on the row (handlers/buckets/
# crPopulateS3AssetBucketsTable.py): when it was adopted, and what a rollback of that deployment needs to
# put the run-time row back. A row brought back at run time drops all three: it belongs to no adoption.
REGISTRATION_ADOPTION_FIELDS = ("adoptedAt", "adoptedByDeployment", "adoptionUndo")

SOURCE_STATIC = "static"
SOURCE_RUNTIME = "runtime"

STATE_ACTIVE = "active"
# A registration that left the configuration. It is stored as `retired: true` (see REGISTRATION_RETIRED_FIELD)
# and the API reports it as `disconnected`; `STATE_RETIRED` is kept as an alias for existing imports.
STATE_DISCONNECTED = "disconnected"
STATE_RETIRED = STATE_DISCONNECTED
STATE_PENDING = "pending"
STATE_DISABLED = "disabled"
_RUNTIME_STATES = (STATE_PENDING, STATE_ACTIVE, STATE_DISABLED)

# The permission object type of a registration (Tier 2). Checked on the bucket routes only: the bucket
# listing and the bucket a database is put on. Never on asset, file, sync, indexing or workflow paths.
BUCKET_OBJECT_TYPE = "bucket"

# The one answer database create and update give for a bucket id that does not exist, is not active,
# or the caller may not read, so the answer does not tell them apart. Both answer it as the same 400
# body ({"message": BUCKET_NOT_AVAILABLE_MESSAGE}).
BUCKET_NOT_AVAILABLE_MESSAGE = "Bucket ID not found or not available"

# The answer (400) database update gives when a database whose id is a folder name VAMS reserves
# (`s3PathPatterns.RESERVED_S3_PREFIX_FOLDERS`, compared without case as the create model compares it) moves to
# a registration whose layout is `{databaseId}/{assetId}`: its folder there would be read as system data, so
# bucket sync would skip its files. Checked after authorization, on a registration the caller may read. A new
# database cannot take such an id on any registration (`models.databases`), so only a database from before
# that rule can reach the check.
RESERVED_DATABASE_ID_MESSAGE = ("This database ID is a folder name VAMS reserves, so the database cannot be on "
                                "a bucket that stores assets under {databaseId}/{assetId}")


def database_id_reserved_on(registration: Optional[Dict[str, Any]], database_id: Optional[str]) -> bool:
    """Whether `database_id` is a reserved folder name and the registration's layout puts it in the key."""
    return names_database(registration) and str(database_id or "").strip().lower() in RESERVED_S3_PREFIX_FOLDERS


def generated_fallback_database_id(fallback_database_id: str, bucket_name: str, prefix: Optional[str]) -> str:
    """The id of the database bucket sync creates on a registration (and uses from then on) when the
    registration's fallback database (`defaultSyncDatabaseId`) is not one of the databases on it:
    `<fallback id>-<first 8 hex of md5("<bucket name>:<prefix without its trailing '/'>")>`, with `root` for an
    empty prefix. `prefix` is the one bucket sync works with: `location_prefix` of the row for a registration
    added at run time. Bucket sync (`handlers/indexing/sqsBucketSync._fallback_database`) and the bucket
    registration routes, which name this id when they refuse a fallback database on another bucket, both call
    this function."""
    prefix_for_hash = prefix.rstrip('/') if prefix else 'root'
    prefix_hash = hashlib.md5(f"{bucket_name}:{prefix_for_hash}".encode(), usedforsecurity=False).hexdigest()[:8]
    return f"{fallback_database_id}-{prefix_hash}"


# The one answer (409) an asset, file or workflow action gives when the registration its asset sits on is not
# connected (disconnected, or a run-time registration that is pending or disabled). Raised by `require_connected`
# after authorization.
BUCKET_NOT_CONNECTED_MESSAGE = (
    "The storage bucket of this asset is not connected to this deployment. An administrator can reconnect it; "
    "see 'Disconnected bucket registrations' in the external bucket guide."
)


def require_connected(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the registration row when it is active; raise `BucketNotConnectedError` (409) when it is
    disconnected or a run-time row that is not active. A missing row (None or empty) is returned as given:
    the caller keeps its own 'bucket details not found' answer. Call it after authorization."""
    if row and registration_state(row) != STATE_ACTIVE:
        raise BucketNotConnectedError(BUCKET_NOT_CONNECTED_MESSAGE)
    return row


def bucket_status(row: Optional[Dict[str, Any]]) -> str:
    """The `bucketStatus` an asset or database answer carries: `active`, or `disconnected` for any registration
    that is not active. A missing row reads as `active` (the answer stays as it was for old data)."""
    if row and registration_state(row) != STATE_ACTIVE:
        return STATE_DISCONNECTED
    return STATE_ACTIVE


def is_retired(row: Optional[Dict[str, Any]]) -> bool:
    """Whether the registration left the configuration."""
    return (row or {}).get(REGISTRATION_RETIRED_FIELD) is True


def registration_source(row: Optional[Dict[str, Any]]) -> str:
    """`runtime` for a registration added at run time, else `static`."""
    return SOURCE_RUNTIME if (row or {}).get(REGISTRATION_SOURCE_FIELD) == SOURCE_RUNTIME else SOURCE_STATIC


def registration_state(row: Optional[Dict[str, Any]]) -> str:
    """The state of a registration: `disconnected` (stored as `retired`) when it left the configuration; for a runtime row its
    stored `status` (`pending`, `active`, `disabled`), and `pending` when that is missing or unknown, so a
    runtime row is never active by default; `active` otherwise."""
    row = row or {}
    if is_retired(row):
        return STATE_RETIRED
    if registration_source(row) == SOURCE_RUNTIME:
        status = row.get(REGISTRATION_STATUS_FIELD)
        return status if status in _RUNTIME_STATES else STATE_PENDING
    return STATE_ACTIVE


def find_registration(bucket_name: str, object_key: str,
                      rows: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The registration an object of `bucket_name` belongs to: among the active rows of that bucket
    whose prefix holds the key, the one with the longest prefix, and for one location the row that
    answers for it before a row that duplicates it. None when no active row holds the key. The rows are
    those of the bucket (bucketNameGSI); rows of other buckets are ignored. Prefixes are compared in the
    shared normalized form (`assetLocations.normalize_base_prefix`, '' for the bucket root, which holds
    every key)."""
    candidates = []
    for row in rows or []:
        prefix = normalize_base_prefix(row.get("baseAssetsPrefix"))
        if (row.get("bucketName") == bucket_name and registration_state(row) == STATE_ACTIVE
                and str(object_key or "").startswith(prefix)):
            candidates.append((prefix, row))
    if not candidates:
        return None
    return min(candidates, key=lambda candidate: (
        -len(candidate[0]), 1 if candidate[1].get(REGISTRATION_DUPLICATE_OF_FIELD) else 0))[1]


def location_registration(bucket_name: str, object_key: str,
                          rows: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The registration row whose location holds an object of `bucket_name`, in any state: the active row
    `find_registration` answers when one holds the key, else the row with the longest prefix that holds it
    whatever its state. At one location a static row comes before a run-time one and a primary before its
    duplicate. None when no row of the bucket holds the key. A caller uses it to tell why a key has no
    active registration (pending, disabled, disconnected, another source)."""
    candidates = []
    for row in rows or []:
        prefix = normalize_base_prefix(row.get("baseAssetsPrefix"))
        if row.get("bucketName") == bucket_name and str(object_key or "").startswith(prefix):
            candidates.append((prefix, row))
    if not candidates:
        return None
    return min(candidates, key=lambda candidate: (
        0 if registration_state(candidate[1]) == STATE_ACTIVE else 1,
        -len(candidate[0]),
        0 if registration_source(candidate[1]) == SOURCE_STATIC else 1,
        1 if candidate[1].get(REGISTRATION_DUPLICATE_OF_FIELD) else 0))[1]


def bucket_authorization_object(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The Tier 2 authorization object of a registration row."""
    row = row or {}
    return {
        "object__type": BUCKET_OBJECT_TYPE,
        "bucketId": str(row.get("bucketId") or ""),
        "bucketName": str(row.get("bucketName") or ""),
        "bucketRegion": str(row.get("bucketRegion") or ""),
        "source": registration_source(row),
    }


# What DELETE /buckets/{bucketId} does to a run-time registration: a registration nothing ever named is
# removed (its rows deleted), one that was ever active is disconnected (its rows kept).
DELETE_ACTION_REMOVE = "remove"
DELETE_ACTION_DISCONNECT = "disconnect"


def ever_active(row: Optional[Dict[str, Any]]) -> bool:
    """Whether the registration ever answered lookups: enabled once at run time, or a configuration row
    brought back (its assets and databases name it)."""
    row = row or {}
    return bool(row.get("activatedAt") or row.get("revivedFrom") or row.get("adoptedAt"))


def delete_action(row: Optional[Dict[str, Any]]) -> Optional[str]:
    """What a DELETE of the registration does (`DELETE_ACTION_REMOVE` or `DELETE_ACTION_DISCONNECT`), by
    the rule the route applies; None for a row the route refuses whatever its state (a configuration row,
    a disconnected one)."""
    if registration_source(row) != SOURCE_RUNTIME or is_retired(row):
        return None
    return DELETE_ACTION_DISCONNECT if ever_active(row) else DELETE_ACTION_REMOVE


# The endpoints whose answers carry the advisory `permissions` of a registration. A refusal found there was
# not attempted by the caller, so it is written as a probe-marked denial (`[probe: <endpoint>]`, the batch of
# common/denialAuditBatch.py `DenialAuditBatch`), not as an ordinary one; the server sets the marker.
PROBE_ENDPOINT_BUCKETS = "GET /buckets"
PROBE_ENDPOINT_BUCKET = "GET /buckets/{bucketId}"
PROBE_ENDPOINT_BUCKET_REGISTER = "POST /buckets/register"
PROBE_ENDPOINT_BUCKET_UPDATE = "PUT /buckets/{bucketId}"

# The Tier 1 probe of `PUT` and `DELETE /buckets/{bucketId}`, as the route listing (GET /auth/routes/api/allowed)
# probes a route: the template with its `{bucketId}` segment replaced by the probe segment of
# handlers/auth/routes.py (`API_ROUTE_PROBE_SEGMENT`; tests pin the two together).
BUCKET_ROUTE_TEMPLATE = "/buckets/{bucketId}"
BUCKET_ROUTE_PROBE_PATH = "/buckets/vams:any"
# The summary record of an answer's refused advisory decisions names at most this many ids per refused check and
# counts them all, so it does not grow with the rows of a page.
ADVISORY_SUMMARY_MAX_IDS = 10
ADVISORY_SUMMARY_ACTION = "advisorySummary"
ADVISORY_SUMMARY_OBJECT_TYPE = "bucketAnswer"


class AdvisoryDecisions:
    """The advisory decisions of one bucket answer (a page of `GET /buckets`, or one `{bucketId}` answer): the
    caller's Tier 1 decision of each run-time route an action stands for, decided once per answer, and the Tier 2
    decisions of its rows, all made without the enforcer's own audit write (`service_object`).

    The caller did not attempt any of them, so their refusals are not written one per row: `flush()` writes at
    most one probe-marked summary record for the answer (`summary()`), whatever the number of rows. An action
    whose route Tier 1 refuses is answered false on every row with no Tier 2 decision."""

    def __init__(self, batch: Any, enforcer: Any):
        self._batch = batch
        self._enforcer = enforcer
        self._routes: Dict[str, bool] = {}
        self._refused: Dict[str, Dict[str, Any]] = {}

    def route_allows(self, method: str) -> bool:
        """Whether Tier 1 allows `method` on `/buckets/{bucketId}` (probed once per answer)."""
        if method not in self._routes:
            self._routes[method] = self._enforcer.service_object.enforce(
                {"object__type": "api", "route__path": BUCKET_ROUTE_PROBE_PATH}, method) is True
        return self._routes[method]

    def enforce(self, obj: Dict[str, Any], act: str) -> bool:
        """The Tier 2 decision of `act` on `obj`, a refusal kept for the summary."""
        allowed = self._enforcer.service_object.enforce(obj, act) is True
        if not allowed:
            key = f"{obj.get('object__type')} {act}"
            entry = self._refused.setdefault(key, {"count": 0, "ids": []})
            entry["count"] += 1
            object_id = str(obj.get("bucketId") or obj.get("databaseId") or "")
            if object_id and object_id not in entry["ids"] and len(entry["ids"]) < ADVISORY_SUMMARY_MAX_IDS:
                entry["ids"].append(object_id)
        return allowed

    def summary(self) -> Optional[Dict[str, Any]]:
        """The object of the answer's summary record, or None when nothing was refused: `routesRefused` (the
        methods of `/buckets/{bucketId}` Tier 1 refused, so no row was decided for them) and `refused` (per
        refused check, `<object type> <action>`: how many rows or ids, and up to `ADVISORY_SUMMARY_MAX_IDS` ids)."""
        routes_refused = sorted(method for method, allowed in self._routes.items() if not allowed)
        if not routes_refused and not self._refused:
            return None
        return {"object__type": ADVISORY_SUMMARY_OBJECT_TYPE,
                "routesRefused": [f"{method} {BUCKET_ROUTE_TEMPLATE}" for method in routes_refused],
                "refused": {key: {"count": entry["count"], "ids": list(entry["ids"])}
                            for key, entry in sorted(self._refused.items())}}

    def flush(self) -> None:
        """Write the summary record, if any, as one probe-marked denial of the answering endpoint."""
        summary = self.summary()
        self._routes, self._refused = {}, {}
        if summary is not None:
            self._batch.add_denial(summary, ADVISORY_SUMMARY_ACTION)
        self._batch.flush()


def advisory_permission_batch(claims_and_roles: Dict[str, Any], enforcer: Any, probe_endpoint: str) -> Any:
    """The decider for `bucket_row_permissions` and `database_reader`: the `AdvisoryDecisions` of one answer on
    the caller's enforcer, writing through a `DenialAuditBatch` for `probe_endpoint`. Call its `flush()` once the
    answer is built (in a `finally`). None without an enforcer (`bucket_row_permissions` then denies every
    action)."""
    if enforcer is None:
        return None
    # Imported here: this module is pure and loads before the audit writer the batch uses.
    from common.denialAuditBatch import DenialAuditBatch
    return AdvisoryDecisions(DenialAuditBatch(claims_and_roles or {}, enforcer, probe_endpoint), enforcer)


def bucket_row_permissions(enforcer: Any, row: Optional[Dict[str, Any]], routes_enabled: bool) -> Dict[str, bool]:
    """The caller's allowed actions on one registration, computed server-side so a client shows only the
    controls the API would accept: `update`, `validate` and `accessPolicy` (the routes' Tier 2 `bucket` PUT) and
    `delete` (`bucket` DELETE), decided on the row as the routes decide it, each only when Tier 1 allows the
    route (`PUT` / `DELETE /buckets/{bucketId}`, decided once per answer). Deny by default: all false for a
    configuration row (the routes refuse it), without the run-time routes (`routes_enabled` false) and
    without an enforcer. Advisory: each route still decides its own call, on every row of the location
    and on the row's state. `enforcer` is the `AdvisoryDecisions` from `advisory_permission_batch`, so the
    refusals are summarized in one probe-marked record of the answering endpoint when it is flushed."""
    denied = {"update": False, "validate": False, "accessPolicy": False, "delete": False}
    if not routes_enabled or enforcer is None or registration_source(row) != SOURCE_RUNTIME:
        return denied
    obj = bucket_authorization_object(row)
    may_put = enforcer.route_allows("PUT") and enforcer.enforce(obj, "PUT") is True
    may_delete = enforcer.route_allows("DELETE") and enforcer.enforce(obj, "DELETE") is True
    return {"update": may_put, "validate": may_put, "accessPolicy": may_put, "delete": may_delete}


def choosable_registration(rows: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The row of a `bucketId` a database may be put on: the first active one, or None when the id has
    no row or every row is retired (or, for a runtime registration, not active)."""
    return next((row for row in rows or [] if registration_state(row) == STATE_ACTIVE), None)


def primary_bucket_id(row: Optional[Dict[str, Any]]) -> str:
    """The `bucketId` that answers for this row's location: the row it duplicates, else its own."""
    row = row or {}
    return str(row.get(REGISTRATION_DUPLICATE_OF_FIELD) or row.get("bucketId") or "")


def active_registrations(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows that still answer lookups by bucket name and prefix: rows that are not active
    (`registration_state`) left out, and a row that duplicates another placed after the rows that do not
    (stable, so the caller's order holds otherwise). The first row is the one a lookup that needs a
    single answer uses."""
    active = [row for row in rows or [] if registration_state(row) == STATE_ACTIVE]
    return sorted(active, key=lambda row: 1 if row.get(REGISTRATION_DUPLICATE_OF_FIELD) else 0)


def primary_registrations(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per location among the active rows, in the caller's order: the row whose own `bucketId`
    answers for the location, or the first active row of the location when that row is missing."""
    chosen: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for row in active_registrations(rows):
        key = primary_bucket_id(row)
        if key not in chosen:
            chosen[key] = row
            order.append(key)
        elif str(row.get("bucketId") or "") == key:
            chosen[key] = row
    return [chosen[key] for key in order]


def same_registration(first: Optional[Dict[str, Any]], second: Optional[Dict[str, Any]]) -> bool:
    """Whether two registration rows stand for one location: the same `bucketId`, or one duplicates the
    other, or both duplicate the same row."""
    first_id = primary_bucket_id(first)
    return bool(first_id) and first_id == primary_bucket_id(second)


#######################
# Location comparison (registrations added at run time)
#######################

def canonical_prefix(prefix: Optional[str]) -> str:
    """A registration prefix with exactly one trailing '/', and '/' for the bucket root; a leading '/' is
    kept as written. The deploy-time table populator (`handlers/buckets/crPopulateS3AssetBucketsTable.py`)
    matches configured entries to their rows with it."""
    trimmed = (prefix or '').rstrip('/')
    return trimmed + '/' if trimmed else '/'


def prefixes_overlap(first: str, second: str) -> bool:
    """Whether two canonical prefixes of one bucket can hold the same object: equal, one inside the
    other, or either is the bucket root. The table populator checks configured entries with it too."""
    if first == '/' or second == '/':
        return True
    return first == second or first.startswith(second) or second.startswith(first)


def location_prefix(prefix: Optional[str]) -> str:
    """The canonical prefix of the S3 keys a registration covers, in the form `canonical_prefix` and
    `prefixes_overlap` compare: the shared normalizer's form (`assetLocations.normalize_base_prefix`: no
    leading '/', one trailing '/'), with '/' for the bucket root. `/assets/`, `assets` and `assets//` are
    one location. A registration added at run time stores its prefix in this form."""
    return normalize_base_prefix(prefix) or '/'


def runtime_registration_pair(row: Optional[Dict[str, Any]]):
    """(bucket name, `location_prefix`) of a stored row."""
    row = row or {}
    return str(row.get("bucketName") or ""), location_prefix(row.get("baseAssetsPrefix"))


# The attributes of a registration whose change voids a passed validation: what the checks read from S3.
VALIDATION_SETTINGS_FIELDS = ("bucketName", "baseAssetsPrefix", "bucketRegion", "bucketAccountId",
                              "bucketKmsKeyArn", "assetLayout")


def validation_settings_hash(row: Optional[Dict[str, Any]]) -> str:
    """The hash a validation run records (`validation.settingsHash`) and enabling compares: the
    registration's location, Region, account, KMS key and layout. A change to any of them needs a new
    validation before the registration can be enabled."""
    row = row or {}
    settings = {field: str(row.get(field) or "") for field in VALIDATION_SETTINGS_FIELDS}
    settings["baseAssetsPrefix"] = location_prefix(row.get("baseAssetsPrefix"))
    settings["assetLayout"] = layout_of(row)
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()


# The most transitions a registration row keeps (newest first). `trimmed_transitions` decides which go. The
# largest stored list is these 10 entries: four strings each (`at` 20 characters, `from` and `to` at most 20,
# `by` `deployment` or a user id of at most 256), under 4 KB in all, under 1% of the 400 KB a DynamoDB item
# allows.
MAX_TRANSITIONS = 10
# The `by` of a transition a deployment made (the creation of a configuration row, an adoption, the removal
# of a configuration row and its return to the configuration, the rollback of an adoption); a route records
# the caller's user id.
TRANSITION_BY_DEPLOYMENT = "deployment"
# The `from` of the transition that creates a row (a registration at run time, a configuration row a
# deployment writes): there was no row before.
TRANSITION_FROM_NONE = "none"
# The time of every `transitions` entry, and of the row timestamp the same change writes (`createdAt`,
# `registeredAt`, `activatedAt`, `retiredAt`, `adoptedAt`): UTC, to the second, with `Z`.
TRANSITION_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def transition_time(now: Optional[datetime] = None) -> str:
    """The time a change of kind or state is recorded at, by every writer of `transitions` (the registration
    routes and the deploy-time table populator, its rollback included): `TRANSITION_TIME_FORMAT`, so one
    row's history reads in one format. The writer uses the same value for the row timestamp of the change,
    so the history line matches the two at the same instant. `now` defaults to the current time."""
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime(TRANSITION_TIME_FORMAT)


# The `<source>:<state>` labels the history line reads its steps from.
_CONFIGURED_LABEL = f"{SOURCE_STATIC}:{STATE_ACTIVE}"
_RUNTIME_PENDING_LABEL = f"{SOURCE_RUNTIME}:{STATE_PENDING}"
_RUNTIME_ACTIVE_LABEL = f"{SOURCE_RUNTIME}:{STATE_ACTIVE}"


def _ends_disconnected(label: Any) -> bool:
    return isinstance(label, str) and label.endswith(f":{STATE_DISCONNECTED}")


def _transition_step(entry: Any, awaiting_enable: bool) -> Optional[str]:
    """The step of the web page's history line one entry names (`transitionStep` in
    web/src/features/buckets/bucketRegistrations.ts reads the same rule), or None for a change the line does
    not name: a disable, a re-enable, an enable after a key change, or an entry that is not a change."""
    if not isinstance(entry, dict):
        return None
    source = entry.get("from") if isinstance(entry.get("from"), str) else ""
    target = entry.get("to") if isinstance(entry.get("to"), str) else ""
    if source == TRANSITION_FROM_NONE and target == _CONFIGURED_LABEL:
        return "created" if entry.get("by") == TRANSITION_BY_DEPLOYMENT else None
    if target == _RUNTIME_PENDING_LABEL and (source == TRANSITION_FROM_NONE or _ends_disconnected(source)):
        return "registration"
    if target == _RUNTIME_ACTIVE_LABEL and source == _RUNTIME_PENDING_LABEL and awaiting_enable:
        return "enabled"
    if target == _CONFIGURED_LABEL and source.startswith(f"{SOURCE_RUNTIME}:"):
        return "adopted"
    if target == _CONFIGURED_LABEL and _ends_disconnected(source) and source.startswith(f"{SOURCE_STATIC}:"):
        return "returned"
    if source.startswith(f"{SOURCE_STATIC}:") and target.startswith(f"{SOURCE_RUNTIME}:"):
        return "rolledBack"
    if _ends_disconnected(target) and not _ends_disconnected(source):
        return "left"
    return None


def transition_steps(transitions: List[Any]) -> List[Optional[str]]:
    """For each entry of a history (newest first, as stored), the step of the history line it names, or
    None. Read oldest first: an enable is a step only as the first one after a registration or a revive."""
    steps: List[Optional[str]] = [None] * len(transitions)
    awaiting_enable = False
    for index in range(len(transitions) - 1, -1, -1):
        entry = transitions[index]
        step = _transition_step(entry, awaiting_enable)
        steps[index] = step
        if step == "registration":
            awaiting_enable = True
        target = entry.get("to") if isinstance(entry, dict) else None
        if target == _RUNTIME_ACTIVE_LABEL or _ends_disconnected(target):
            awaiting_enable = False
    return steps


def _without_one_entry(transitions: List[Any]) -> List[Any]:
    """The history with one entry dropped to make room: the oldest one the line does not name, else the
    oldest named one after the first named step; never the newest entry (the latest change), and never one
    whose removal changes the step another kept entry names (when another choice exists)."""
    steps = transition_steps(transitions)
    named = [index for index, step in enumerate(steps) if step]
    first_step = max(named) if named else None
    oldest_first = range(len(transitions) - 1, 0, -1)
    choices = ([index for index in oldest_first if not steps[index]] +
               [index for index in oldest_first if steps[index] and index != first_step])
    for index in choices:
        rest = transitions[:index] + transitions[index + 1:]
        if transition_steps(rest) == steps[:index] + steps[index + 1:]:
            return rest
    index = choices[0] if choices else len(transitions) - 1
    return transitions[:index] + transitions[index + 1:]


def trimmed_transitions(transitions: Any) -> List[Any]:
    """A history (newest first) cut to at most MAX_TRANSITIONS entries, the one rule every writer keeps
    (the routes, the deploy-time populator and its rollback, `with_recorded_removal`). Entries the history
    line does not name (a disable, a re-enable, an enable after a key change) go first, oldest first, so
    the steps the line reads stay: the registration or the deployment's creation, each first enable,
    deletion, revive, adoption, removal from the configuration, return and rollback. Only a row whose named
    steps alone pass the cap loses one of them, the oldest after the first step, which is kept until the
    end. The newest entry always stays. A value that is not a list is no history."""
    entries = list(transitions) if isinstance(transitions, list) else []
    while len(entries) > MAX_TRANSITIONS:
        entries = _without_one_entry(entries)
    return entries


def with_transition(transitions: Any, entry: Dict[str, Any]) -> List[Any]:
    """The history `transitions` (newest first) with `entry` added in front, trimmed by
    `trimmed_transitions`."""
    previous = transitions if isinstance(transitions, list) else []
    return trimmed_transitions([entry] + list(previous))


def with_recorded_removal(row: Dict[str, Any]) -> Dict[str, Any]:
    """The row as the next change records its history from: a configuration row an earlier version removed
    from the configuration has `retiredAt` and no `transitions` entry for it (a deployment records the
    removal since #1735), so the entry is added from `retiredAt` (`static:active` to `static:disconnected`,
    by the deployment), because both ways back remove `retiredAt`: a revive at run time, and a deployment
    whose configuration names the row again. A row whose latest entry records its disconnection is returned
    as it is, as is a run-time row (its delete records the entry)."""
    retired_at = row.get("retiredAt")
    if registration_source(row) != SOURCE_STATIC or not retired_at:
        return row
    previous = row.get("transitions") if isinstance(row.get("transitions"), list) else []
    latest = previous[0] if previous and isinstance(previous[0], dict) else {}
    if str(latest.get("to") or "").endswith(f":{STATE_DISCONNECTED}"):
        return row
    removal = {"at": retired_at, "from": f"{SOURCE_STATIC}:{STATE_ACTIVE}",
               "to": f"{SOURCE_STATIC}:{STATE_DISCONNECTED}", "by": TRANSITION_BY_DEPLOYMENT}
    return {**row, "transitions": with_transition(previous, removal)}


def database_reader(decider: Any) -> Callable[[Optional[str]], bool]:
    """Whether the caller may read (`database` GET) a database id, decided once per id for one answer (a page of
    `GET /buckets`, or one `{bucketId}` answer). `decider` is the advisory batch of the answer
    (`advisory_permission_batch`), so a refusal is counted in the answer's one probe-marked summary record with the
    row permissions' refusals, not written as an ordinary denial. The object is the id alone (as `common.dynamodb.database_authorization_object`
    builds it for an id with no record), so no database row is read and nothing tells whether it exists. Deny by
    default: without a decider every id is refused."""
    decided: Dict[str, bool] = {}

    def may_read(database_id: Optional[str]) -> bool:
        if not database_id or decider is None:
            return False
        if database_id not in decided:
            decided[database_id] = decider.enforce({"databaseId": database_id, "object__type": "database"},
                                                   "GET") is True
        return decided[database_id]

    return may_read


def bucket_listing_fields(row: Optional[Dict[str, Any]],
                          may_read_database: Optional[Callable[[Optional[str]], bool]] = None,
                          deployment_account_id: str = "") -> Dict[str, Any]:
    """The fields of a registration a bucket answer carries (`models.databases.BucketModel`), from its row.
    Attributes a row from an earlier version lacks read as that version behaved.

    `defaultSyncDatabaseId` is answered only when the caller may read that database (`may_read_database`, from
    `database_reader`), else null: a registration reader is not told the database ids of other teams.
    `bucketAccountId` names the owning account only when it is not the deployment account
    (`deployment_account_id`); a row added at run time is always of the deployment account (run-time
    registration is same-account only), so it answers null whatever is stored."""
    row = row or {}
    transitions = row.get("transitions")
    owner = row.get("bucketAccountId") or None
    if owner and (owner == deployment_account_id or registration_source(row) == SOURCE_RUNTIME):
        owner = None
    fallback = row.get("defaultSyncDatabaseId") or None
    if fallback and not (may_read_database is not None and may_read_database(fallback)):
        fallback = None
    return {
        "bucketId": row.get("bucketId"),
        "bucketName": row.get("bucketName", ""),
        "baseAssetsPrefix": row.get("baseAssetsPrefix", ""),
        "isDefault": bool(row.get("isDefault", False)),
        "bucketRegion": row.get("bucketRegion") or None,
        "bucketAccountId": owner,
        "isAccelerated": row.get("isAccelerated") is True,
        "source": registration_source(row),
        "status": registration_state(row),
        "duplicateOfBucketId": row.get(REGISTRATION_DUPLICATE_OF_FIELD) or None,
        "assetLayout": layout_of(row),
        "autoCreateAssets": row.get("autoCreateAssets") is not False,
        # Bucket sync creates databases only on a `{databaseId}/{assetId}` registration; on a row whose
        # stored layout is `{assetId}` the stored flag has no effect and is reported false (#1979).
        "autoCreateDatabases": names_database(row) and row.get("autoCreateDatabases") is True,
        "defaultSyncDatabaseId": fallback,
        "tagSyncedObjects": row.get("tagSyncedObjects") is not False,
        "bucketKmsKeyArn": row.get("bucketKmsKeyArn") or None,
        "description": row.get("description") or None,
        # When a run-time registration created the row: a revive keeps it (it sets `registeredAt`), so the
        # history keeps the first registration; None on a row a deployment created.
        "createdAt": row.get("createdAt") or None,
        "registeredAt": row.get("registeredAt") or None,
        "activatedAt": row.get("activatedAt") or None,
        "adoptedAt": row.get("adoptedAt") or None,
        "retiredAt": row.get("retiredAt") or None,
        "transitions": [dict(entry) for entry in trimmed_transitions(transitions)],
        "deleteAction": delete_action(row),
    }
