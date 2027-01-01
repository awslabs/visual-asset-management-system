# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The asset capability registry and the helpers every asset and database handler uses to validate it.

A capability is an optional behaviour an asset (and, through its allowed and default lists, a database)
can carry. This module is generic: it names no capability. A capability is a registry entry, supplied by
one of three lanes, merged once at import, core first:

* ``CORE_ASSET_CAPABILITIES`` in this file (a capability of a core feature, shipped empty)
* ``ADDON_ASSET_CAPABILITIES`` in ``common/addonAssetCapabilities.py`` (the optional add-ons)
* ``CUSTOM_ASSET_CAPABILITIES`` in ``custom/customAssetCapabilities.py`` (a fork, shipped empty)

Availability is decided at synth in CDK, not here: an entry is offered only when the feature switch it
names (``requiredFeature``) is enabled in the deployment and its optional ``isAvailable`` hook allows it.
An entry with no feature declares ``coreAvailability`` true instead and is then offered on its hook alone.
CDK hands the result to the Lambdas as ``VAMS_AVAILABLE_ASSET_CAPABILITIES``.

A broken rule raises ``AssetCapabilityExtensionError`` at import, naming the lane file and the entry, so
a bad entry fails every Lambda and the backend tests rather than loosening a check at runtime. The
TypeScript twin is ``infra/common/assetCapabilities.ts``; ``infra/test/common/assetCapabilitiesMirror
.test.ts`` holds the two equal.

What an asset may carry is the intersection of two things, both decided here, in the API:

1. What is available system-wide: the entry is in the registry, is not retired, and the deployment has
   enabled it. The deployment lists the available ids in ``VAMS_AVAILABLE_ASSET_CAPABILITIES`` (set by
   CDK from configuration, ``infra/lib/helper/assetCapabilityAvailability.ts``). A Lambda without the
   variable sees an empty set and refuses every added id (fail closed).
2. What the asset's database allows: the database record's ``allowedAssetCapabilities``. A missing or
   empty list allows nothing, so an existing database and an existing asset keep working with no
   capability.

A database record also carries ``allowedAssetCapabilities`` and ``defaultAssetCapabilities`` (see "A
database's allowed and default capabilities" below). Every entry must set the boolean key ``allowedOnNewDatabases`` (the merge refuses an
entry without it; there is no default). ``True`` makes a new database allow the capability when its create
request names no list, if the capability is available and the bucket suits it; ``False`` leaves a new database
allowing nothing unless the request names it.

An id already stored on a row is never dropped or re-checked on an unrelated save: only the ids a request
adds are validated, so an id whose capability was later retired, removed from the registry, or turned off
survives reads and unchanged saves, and can be removed.
"""

import os
import re
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from common.addonAssetCapabilities import (
    ADDON_ASSET_CAPABILITIES,
    ADDON_ASSET_CAPABILITY_LOCATION_CHECKS,
)
from common.apiRouteTypes import API_ROUTE_PROBE_SEGMENT
from custom.customAssetCapabilities import CUSTOM_ASSET_CAPABILITIES
from customLogging.logger import safeLogger

# A shared module logs under its caller's service name, so it sets none.
logger = safeLogger()

# The facts the create and update handlers build once per request from core data only (the key the
# asset is or will be stored at and what the location index says about it). A location check, core or
# add-on, reads nothing else. Core owns the type; the add-on lane file types its checks as a plain dict.
AssetLocationFacts = Dict[str, Any]

# The environment variable CDK sets on every Lambda that adds or lists capabilities: the ids available
# system-wide, comma-separated, empty when none.
AVAILABLE_ASSET_CAPABILITIES_ENV = "VAMS_AVAILABLE_ASSET_CAPABILITIES"

ASSET_CAPABILITY_ID_REGEX = re.compile(r"^[a-z][a-zA-Z0-9]{2,63}$")
MAX_CAPABILITIES_PER_LIST = 32

# The error codes, as the API returns them under `code`. They equal the models.common constants; this
# module is loaded by path in the test harness and imports nothing from `models`.
CAPABILITY_NOT_AVAILABLE = "CAPABILITY_NOT_AVAILABLE"
CAPABILITY_NOT_ALLOWED_IN_DATABASE = "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
CAPABILITY_NOT_AVAILABLE_FOR_ASSET = "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
CAPABILITY_NOT_AVAILABLE_FOR_DATABASE = "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
CAPABILITY_DEFAULT_NOT_ALLOWED = "CAPABILITY_DEFAULT_NOT_ALLOWED"

# The most entries the merged registry may hold. It bounds the /secure-config list.
MAX_ASSET_CAPABILITIES = 256

# The 14 keys of an entry, shared with the TypeScript AssetCapabilityDefinition.
ASSET_CAPABILITY_KEYS = (
    "id",
    "kind",
    "requiredFeature",
    "coreAvailability",
    "governingRoute",
    "eligibility",
    "label",
    "description",
    "filesConsidered",
    "produces",
    "systemWorkflowIds",
    "removalEffect",
    "retired",
    "allowedOnNewDatabases",
)

# Every code this module raises. A forwarding handler (asset ingest) that receives one of them from the
# createAsset Lambda hands it on unchanged.
CAPABILITY_ERROR_CODES = frozenset({
    CAPABILITY_NOT_AVAILABLE, CAPABILITY_NOT_ALLOWED_IN_DATABASE, CAPABILITY_NOT_AVAILABLE_FOR_ASSET,
    CAPABILITY_NOT_AVAILABLE_FOR_DATABASE, CAPABILITY_DEFAULT_NOT_ALLOWED})

# The eligibility rules that are about a database's default bucket. `derivedRootOnly` is about one asset's
# location and is never checked for a database.
DATABASE_BUCKET_ELIGIBILITY_RULES = ("sameRegionBucketOnly", "versionedBucketOnly")

ASSET_CAPABILITY_KINDS = ("optIn", "optOut")
ASSET_CAPABILITY_ROUTE_METHODS = ("GET", "POST", "PUT", "DELETE")
_ROUTE_PLACEHOLDERS = frozenset({"databaseId", "assetId"})

CORE_ASSET_CAPABILITIES_SOURCE = "common/assetCapabilities.py"
ADDON_ASSET_CAPABILITIES_SOURCE = "common/addonAssetCapabilities.py"
CUSTOM_ASSET_CAPABILITIES_SOURCE = "custom/customAssetCapabilities.py"


def _same_region_bucket_only(bucket_details, asset_root_is_derived) -> bool:
    from common.s3 import bucket_region, deployment_region

    return bucket_region(bucket_details) == deployment_region()


def _versioned_bucket_only(bucket_details, asset_root_is_derived) -> bool:
    return (bucket_details or {}).get("isVersioningEnabled") is True


def _derived_root_only(bucket_details, asset_root_is_derived) -> bool:
    return bool(asset_root_is_derived)


# The eligibility rules the core evaluates for one asset: rule name -> (passes(bucket_details,
# asset_root_is_derived), the reason that ends the refusal message "Capability {id} is not available for
# this asset because ..."). This table is the single place a rule is known. An entry's `eligibility`
# must hold exactly these names, each a bool; a new rule is added here and to the TypeScript table
# (ASSET_CAPABILITY_ELIGIBILITY_RULES in infra/common/assetCapabilities.ts), never for one capability.
ASSET_CAPABILITY_ELIGIBILITY_RULES: Dict[str, Tuple[Callable[[Any, Any], bool], str]] = {
    "sameRegionBucketOnly": (_same_region_bucket_only, "its bucket is in another Region."),
    "versionedBucketOnly": (_versioned_bucket_only, "its bucket does not have S3 versioning enabled."),
    "derivedRootOnly": (_derived_root_only, "its location is not under the asset's default folder."),
}


class AssetCapabilityExtensionError(ValueError):
    """A registry entry breaks a merge rule; raised at import (fail closed)."""


class CapabilityNotAvailableError(Exception):
    """A request names a capability the caller cannot have on this asset or database. Not a
    ``ValueError``, so an existing ``except ValueError`` cannot swallow its ``code``."""

    def __init__(self, capability_id: str, error_code: str, message: str):
        super().__init__(message)
        self.capability_id = capability_id
        self.error_code = error_code
        self.message = message


def capability_error_body(error: CapabilityNotAvailableError) -> dict:
    """The 400 body: the human message and the machine `code` (the key the CLI reads)."""
    return {"message": error.message, "code": error.error_code}


def _require(condition: bool, source: str, entry: Any, message: str) -> None:
    if not condition:
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        label = entry_id if isinstance(entry_id, str) else "<missing id>"
        raise AssetCapabilityExtensionError(f"{source}: entry {label!r}: {message}")


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(_is_non_empty_str(item) for item in value)


def merge_asset_capability_lanes(lanes: Sequence[Tuple[str, Sequence[dict]]]) -> List[dict]:
    """Return the entries of every lane in order (core, add-on, custom), after checking each rule.

    ``lanes`` is a sequence of ``(source, entries)``. Raises ``AssetCapabilityExtensionError`` naming
    the lane file and the entry id when a rule is broken: the keys are not exactly the 14 of
    ``ASSET_CAPABILITY_KEYS``; an id does not match the pattern or repeats an earlier one ignoring case;
    ``kind`` is not ``optIn`` or ``optOut``; ``retired`` or ``allowedOnNewDatabases`` is not a bool; ``eligibility`` is not exactly the
    rule table's names with a bool each; ``requiredFeature`` is not ``None`` or a non-empty string;
    ``governingRoute`` is malformed; or a text field or list is empty. The inputs are not modified.
    """
    merged: List[dict] = []
    seen = set()
    for source, entries in lanes:
        for entry in entries:
            _require(isinstance(entry, dict), source, entry, "must be a dict")
            _require(set(entry.keys()) == set(ASSET_CAPABILITY_KEYS), source, entry,
                     f"must hold exactly the keys {', '.join(ASSET_CAPABILITY_KEYS)}")
            capability_id = entry["id"]
            _require(isinstance(capability_id, str) and ASSET_CAPABILITY_ID_REGEX.fullmatch(capability_id) is not None,
                     source, entry, f"id must match {ASSET_CAPABILITY_ID_REGEX.pattern}")
            folded = capability_id.casefold()
            _require(folded not in seen, source, entry, "id repeats an earlier capability (compared ignoring case)")
            seen.add(folded)
            _require(entry["kind"] in ASSET_CAPABILITY_KINDS, source, entry, "kind must be optIn or optOut")
            _require(isinstance(entry["retired"], bool), source, entry, "retired must be a boolean")
            _require(isinstance(entry["allowedOnNewDatabases"], bool), source, entry,
                     "allowedOnNewDatabases must be a boolean")
            eligibility = entry["eligibility"]
            _require(isinstance(eligibility, dict)
                     and set(eligibility.keys()) == set(ASSET_CAPABILITY_ELIGIBILITY_RULES)
                     and all(isinstance(value, bool) for value in eligibility.values()),
                     source, entry,
                     "eligibility must hold exactly the boolean members "
                     + ", ".join(ASSET_CAPABILITY_ELIGIBILITY_RULES))
            _require(entry["requiredFeature"] is None or _is_non_empty_str(entry["requiredFeature"]),
                     source, entry, "requiredFeature must be null or a non-empty string")
            # Availability is tied to a feature switch, or the entry says plainly that it has none.
            _require(isinstance(entry["coreAvailability"], bool), source, entry,
                     "coreAvailability must be a boolean")
            _require((entry["requiredFeature"] is None) == entry["coreAvailability"], source, entry,
                     "an entry names the feature switch that makes it available (requiredFeature) or "
                     "declares coreAvailability true with requiredFeature null, never both and never neither")
            route = entry["governingRoute"]
            if route is not None:
                _require(isinstance(route, dict) and set(route.keys()) == {"method", "pathTemplate"}
                         and route["method"] in ASSET_CAPABILITY_ROUTE_METHODS,
                         source, entry, "governingRoute must hold a method (GET, POST, PUT or DELETE) and a pathTemplate")
                template = route["pathTemplate"]
                _require(isinstance(template, str) and template.startswith("/"), source, entry,
                         "governingRoute.pathTemplate must start with /")
                _require(all(name in _ROUTE_PLACEHOLDERS for name in re.findall(r"\{([^}]*)\}", template)),
                         source, entry, "governingRoute.pathTemplate may hold only {databaseId} and {assetId}")
            for field in ("label", "description", "removalEffect"):
                _require(_is_non_empty_str(entry[field]), source, entry, f"{field} must be a non-empty string")
            for field in ("filesConsidered", "produces", "systemWorkflowIds"):
                _require(_is_str_list(entry[field]), source, entry, f"{field} must be a list of non-empty strings")
            merged.append(entry)
    if merged:
        _require(len(merged) <= MAX_ASSET_CAPABILITIES, lanes[-1][0], merged[-1],
                 f"the registry holds more than {MAX_ASSET_CAPABILITIES} entries")
    return merged


# Capabilities of a core feature. Shipped empty: a capability belongs in a lane file, and a core entry
# is added only for a core feature.
CORE_ASSET_CAPABILITIES: List[dict] = []

ASSET_CAPABILITIES: List[dict] = merge_asset_capability_lanes([
    (CORE_ASSET_CAPABILITIES_SOURCE, CORE_ASSET_CAPABILITIES),
    (ADDON_ASSET_CAPABILITIES_SOURCE, ADDON_ASSET_CAPABILITIES),
    (CUSTOM_ASSET_CAPABILITIES_SOURCE, CUSTOM_ASSET_CAPABILITIES),
])


# ---------------------------------------------------------------------------
# Lookup, availability and list validation
# ---------------------------------------------------------------------------

def capability_by_id(capability_id: str) -> Optional[dict]:
    """The registry entry for an id, or None. Reads the module-level registry at call time."""
    for entry in ASSET_CAPABILITIES:
        if entry["id"] == capability_id:
            return entry
    return None


def available_capability_ids() -> FrozenSet[str]:
    """The ids available system-wide in this deployment, from the environment on each call. A missing
    variable is an empty set, and importing this module never raises."""
    raw = os.environ.get(AVAILABLE_ASSET_CAPABILITIES_ENV, "")
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def normalize_capabilities(ids: Optional[Iterable[str]]) -> List[str]:
    """Sorted and unique. Drops nothing else: an id the registry no longer knows is kept."""
    return sorted(set(ids or []))


def validate_capability_id_list(value: Optional[List[str]]) -> Optional[List[str]]:
    """The model validator for an ``assetCapabilities``-style list: each id matches the id pattern and
    none repeats. ``None`` passes (omitted). Raises ``ValueError`` otherwise."""
    if value is None:
        return None
    seen = set()
    for item in value:
        if not isinstance(item, str) or ASSET_CAPABILITY_ID_REGEX.fullmatch(item) is None:
            raise ValueError("Each capability id must match ^[a-z][a-zA-Z0-9]{2,63}$")
        if item in seen:
            raise ValueError("Capability ids must not repeat")
        seen.add(item)
    return value


def validate_search_capability_filter(ids: Optional[List[str]]) -> None:
    """The ids of a search ``assetCapabilities`` filter. An id the registry knows passes, retired or switched
    off included, so an administrator can still find assets that carry a stale capability. An id it does not
    know raises CAPABILITY_NOT_AVAILABLE with the one generic message, without echoing the id. Reads the
    registry only, never the ids available in this deployment."""
    for capability_id in ids or []:
        if capability_by_id(capability_id) is None:
            _refuse(capability_id, CAPABILITY_NOT_AVAILABLE, CAPABILITY_NOT_AVAILABLE_MESSAGE,
                    f"Search capability filter refused: unknown id {capability_id}")


def database_allowed_ids(database_item: Optional[dict]) -> FrozenSet[str]:
    """What the asset's database allows: its ``allowedAssetCapabilities``. A missing database, a record
    without the attribute and an empty list all allow nothing."""
    allowed = (database_item or {}).get("allowedAssetCapabilities")
    return frozenset(allowed) if isinstance(allowed, (list, tuple, set, frozenset)) else frozenset()


# ---------------------------------------------------------------------------
# Validation of the ids a request adds
# ---------------------------------------------------------------------------

def _refuse(capability_id: str, error_code: str, message: str, log_text: str, **log_extra) -> None:
    logger.info(log_text, extra={"capabilityId": capability_id, **log_extra})
    raise CapabilityNotAvailableError(capability_id, error_code, message)


# The one message for an id the deployment does not offer. It is the same for an id the registry does not
# know, a retired one and one that is switched off, and it names no id, so a caller cannot tell the three
# apart. The specifics go to the log.
CAPABILITY_NOT_AVAILABLE_MESSAGE = "A requested capability is not available in this deployment."


def _check_available(capability_id: str, available: FrozenSet[str]) -> dict:
    """The registry entry for an id the system offers, or raise CAPABILITY_NOT_AVAILABLE with the one
    generic message. The requested text is caller data, so it is logged and never echoed."""
    entry = capability_by_id(capability_id)
    if entry is None:
        _refuse(capability_id, CAPABILITY_NOT_AVAILABLE, CAPABILITY_NOT_AVAILABLE_MESSAGE,
                f"Capability refused: unknown id {capability_id}")
    if entry["retired"] or capability_id not in available:
        _refuse(capability_id, CAPABILITY_NOT_AVAILABLE, CAPABILITY_NOT_AVAILABLE_MESSAGE,
                f"Capability refused: retired or unavailable {capability_id}")
    return entry


def _check_allowed_in_database(capability_id: str, allowed: FrozenSet[str], database_id: Optional[str]) -> None:
    if capability_id not in allowed:
        _refuse(capability_id, CAPABILITY_NOT_ALLOWED_IN_DATABASE,
                f"Capability {capability_id} is not allowed in this database.",
                f"Capability refused: not allowed in database {database_id}")


def has_location_check(capability_ids: Iterable[str]) -> bool:
    """Whether any of the ids has a registered location check. The create and update callers build the
    location facts (a few index reads) only when it does, so a request that adds no such capability costs
    no extra read."""
    return any(capability_id in ADDON_ASSET_CAPABILITY_LOCATION_CHECKS for capability_id in capability_ids)


def location_facts(*, location: str, is_stored: bool, is_derived: bool, index_ready: bool,
                   co_owners: List[str], has_location_attributes: bool, pending_move: bool) -> AssetLocationFacts:
    """The seven facts a location check receives, built by the create and update callers from core data
    only. Exactly these keys; a check reads nothing else."""
    return {
        "location": location,
        "isStored": is_stored,
        "isDerived": is_derived,
        "indexReady": index_ready,
        "coOwners": list(co_owners),
        "hasLocationAttributes": has_location_attributes,
        "pendingMove": pending_move,
    }


def _check_eligibility(entry: dict, bucket_details: Optional[dict], asset_root_is_derived: bool,
                       expected_root: Optional[str]) -> None:
    capability_id = entry["id"]
    for rule, (passes, reason) in ASSET_CAPABILITY_ELIGIBILITY_RULES.items():
        if entry["eligibility"].get(rule) is True and not passes(bucket_details, asset_root_is_derived):
            _refuse(capability_id, CAPABILITY_NOT_AVAILABLE_FOR_ASSET,
                    f"Capability {capability_id} is not available for this asset because {reason}",
                    f"Capability refused: asset fails {rule} for {capability_id}",
                    rule=rule, expectedRoot=expected_root)


def _check_location(capability_id: str, location_facts_value: Optional[dict]) -> None:
    if location_facts_value is None:
        return
    check = ADDON_ASSET_CAPABILITY_LOCATION_CHECKS.get(capability_id)
    if check is None:
        return
    message = (f"Capability {capability_id} is not available for this asset because its location "
               "is not supported.")
    try:
        reason = check(location_facts_value)
    except Exception:
        # A check that cannot decide refuses (fail closed); the exception stays in the log.
        logger.exception(f"Capability location check failed for {capability_id}")
        raise CapabilityNotAvailableError(capability_id, CAPABILITY_NOT_AVAILABLE_FOR_ASSET, message)
    if reason is not None:
        # The reason belongs to the registering add-on: core logs it and never returns it.
        _refuse(capability_id, CAPABILITY_NOT_AVAILABLE_FOR_ASSET, message,
                f"Capability refused: location check for {capability_id}: {reason}")


def validate_added_capabilities(requested: Optional[Iterable[str]], stored: Optional[Iterable[str]],
                                bucket_details: Optional[dict], asset_root_is_derived: bool, *,
                                database_allowed: Optional[Iterable[str]],
                                expected_root: Optional[str],
                                location_facts: Optional[dict] = None,
                                database_id: Optional[str] = None) -> None:
    """Refuse the first id in ``requested - stored`` that fails a check, in this order for each id (sorted):

    1. the registry does not know it, it is retired, or it is not available system-wide
       -> CAPABILITY_NOT_AVAILABLE;
    2. the asset's database does not allow it (``database_allowed``: the database record's
       ``allowedAssetCapabilities``; ``None`` or empty allows nothing) -> CAPABILITY_NOT_ALLOWED_IN_DATABASE;
    3. the asset fails one of the entry's eligibility rules (the table above) or the entry's registered
       location check -> CAPABILITY_NOT_AVAILABLE_FOR_ASSET.

    An id in ``stored`` is not checked, so a stored id whose capability was later retired, removed or
    turned off survives an unchanged save. The caller decides ``asset_root_is_derived`` and passes
    ``expected_root`` (the asset's derived location, used only in a log line); this function composes no
    key. Raises ``CapabilityNotAvailableError``; the specifics (the requested text of an unknown id, the
    database id, the location) go to the log and never into the message.
    """
    available = available_capability_ids()
    allowed = frozenset(database_allowed or [])
    added = sorted(set(requested or []) - set(stored or []))
    for capability_id in added:
        entry = _check_available(capability_id, available)
        _check_allowed_in_database(capability_id, allowed, database_id)
        _check_eligibility(entry, bucket_details, asset_root_is_derived, expected_root)
        _check_location(capability_id, location_facts)


def resolve_added_capabilities(requested: Optional[Iterable[str]], stored: Optional[Iterable[str]],
                               database_item: Optional[dict], bucket_details: Optional[dict],
                               asset_root_is_derived: bool, *, expected_root: Optional[str],
                               location_facts: Optional[dict] = None) -> List[str]:
    """``validate_added_capabilities`` with the allowed list read from the database record the handler
    already holds, then the normalized new list. A missing database or attribute allows nothing."""
    validate_added_capabilities(
        requested, stored, bucket_details, asset_root_is_derived,
        database_allowed=database_allowed_ids(database_item), expected_root=expected_root,
        location_facts=location_facts, database_id=(database_item or {}).get("databaseId"))
    return normalize_capabilities(requested)


# ---------------------------------------------------------------------------
# A database's allowed and default capabilities
# ---------------------------------------------------------------------------
#
# ``allowedAssetCapabilities`` on a database record says which capabilities its assets may carry;
# ``defaultAssetCapabilities`` (a subset of it) says which of them a new asset gets when its create request
# names none. A record without the attributes reads as two empty lists and allows nothing. Both lists are
# governed by the database create and update authorization: no route of their own.

def _check_database_bucket(entry: dict, bucket_details: Optional[dict]) -> None:
    """Refuse an allowed id whose bucket-level rule the database's default bucket fails. The reason is the
    asset rule's own: "Capability {id} is not available for this database because {reason}"."""
    for rule in DATABASE_BUCKET_ELIGIBILITY_RULES:
        passes, reason = ASSET_CAPABILITY_ELIGIBILITY_RULES[rule]
        if entry["eligibility"].get(rule) is True and not passes(bucket_details, False):
            capability_id = entry["id"]
            _refuse(capability_id, CAPABILITY_NOT_AVAILABLE_FOR_DATABASE,
                    f"Capability {capability_id} is not available for this database because {reason}",
                    f"Capability refused: database bucket fails {rule} for {capability_id}", rule=rule)


def _bucket_rules_pass(entry: dict, bucket_details: Optional[dict]) -> bool:
    return all(
        not (entry["eligibility"].get(rule) is True
             and not ASSET_CAPABILITY_ELIGIBILITY_RULES[rule][0](bucket_details, False))
        for rule in DATABASE_BUCKET_ELIGIBILITY_RULES)


def validate_database_capabilities(requested_allowed: Optional[Iterable[str]],
                                   requested_default: Optional[Iterable[str]],
                                   stored_allowed: Optional[Iterable[str]],
                                   stored_default: Optional[Iterable[str]],
                                   bucket_details: Optional[dict], *,
                                   bucket_changed: bool = False) -> Tuple[List[str], List[str]]:
    """The normalized effective ``(allowed, default)`` lists of a database after a create or an update.

    The effective list is the requested one where sent (not ``None``) and the stored one otherwise. Checks,
    in this order:

    1. an id added to either list (not in its stored list) must be known, not retired and available
       system-wide -> CAPABILITY_NOT_AVAILABLE;
    2. an id added to the allowed list must pass the bucket-level eligibility rules for the database's
       default bucket (``DATABASE_BUCKET_ELIGIBILITY_RULES``) -> CAPABILITY_NOT_AVAILABLE_FOR_DATABASE; with
       ``bucket_changed`` every effective allowed id the registry still knows is checked against the new
       bucket (a stored id the registry dropped cannot be evaluated and is left alone);
    3. every effective default must be in the effective allowed list -> CAPABILITY_DEFAULT_NOT_ALLOWED.

    ``bucket_details`` (the registration row) may be ``None`` only when no allowed id is added and the
    bucket is unchanged; it is needed otherwise, and ``ValueError`` is raised (fail closed) when it is not
    given. A stored id is never re-checked for availability, so an id whose capability was later retired or
    switched off survives an unrelated save. Raises ``CapabilityNotAvailableError``.
    """
    stored_allowed_set = set(stored_allowed or [])
    stored_default_set = set(stored_default or [])
    effective_allowed = set(stored_allowed_set if requested_allowed is None else requested_allowed)
    effective_default = set(stored_default_set if requested_default is None else requested_default)
    added_allowed = effective_allowed - stored_allowed_set if requested_allowed is not None else set()
    added_default = effective_default - stored_default_set if requested_default is not None else set()

    available = available_capability_ids()
    for capability_id in sorted(added_allowed | added_default):
        _check_available(capability_id, available)

    to_check = effective_allowed if bucket_changed else added_allowed
    if to_check and bucket_details is None:
        raise ValueError("The database's bucket is required to validate its allowed capabilities")
    for capability_id in sorted(to_check):
        entry = capability_by_id(capability_id)
        if entry is not None:
            _check_database_bucket(entry, bucket_details)

    for capability_id in sorted(effective_default - effective_allowed):
        _refuse(capability_id, CAPABILITY_DEFAULT_NOT_ALLOWED,
                f"Default capability {capability_id} must also be allowed.",
                f"Capability refused: default {capability_id} is not in the allowed list")
    return sorted(effective_allowed), sorted(effective_default)


def implicit_database_capabilities(bucket_details: Optional[dict]) -> List[str]:
    """The sorted ids a new database allows when its create request omits ``allowedAssetCapabilities``:
    every entry that is not retired, is available system-wide, sets ``allowedOnNewDatabases`` and whose
    bucket-level rules the database's default bucket passes. An entry the bucket fails is left out
    silently; this never raises."""
    available = available_capability_ids()
    return sorted(
        entry["id"] for entry in ASSET_CAPABILITIES
        if entry["allowedOnNewDatabases"] is True and not entry["retired"] and entry["id"] in available
        and _bucket_rules_pass(entry, bucket_details))


def resolve_new_database_capabilities(requested_allowed: Optional[Iterable[str]],
                                      requested_default: Optional[Iterable[str]],
                                      bucket_details: dict) -> Tuple[List[str], List[str]]:
    """The ``(allowed, default)`` lists a new database stores. A request that omits the allowed list gets
    ``implicit_database_capabilities``; a list the request names is validated as written (an unavailable or
    ineligible id is refused). The default list is ``[]`` when omitted, so a new asset gets no capability
    unless the request says so."""
    allowed = implicit_database_capabilities(bucket_details) if requested_allowed is None else requested_allowed
    return validate_database_capabilities(allowed, requested_default, [], [], bucket_details)


def resolve_create_capabilities(requested: Optional[Iterable[str]], database_item: Optional[dict],
                                bucket_details: Optional[dict], asset_root_is_derived: bool, *,
                                expected_root: Optional[str],
                                location_facts: Optional[dict] = None) -> List[str]:
    """The sorted capability ids a new asset carries, from its create request.

    ``requested`` ``None`` (omitted or null): the database's ``defaultAssetCapabilities`` that are still
    available, allowed by the database and eligible for this asset (bucket rules and the registered location
    check); a default that fails any check is left off, never rejected. ``[]``: none. A list: each id is
    validated as added (``resolve_added_capabilities``) and a failing id raises. ``expected_root`` and
    ``location_facts`` go on to the checks; no key is composed here."""
    if requested is not None:
        return resolve_added_capabilities(
            requested, [], database_item, bucket_details, asset_root_is_derived,
            expected_root=expected_root, location_facts=location_facts)
    kept = []
    for capability_id in normalize_capabilities((database_item or {}).get("defaultAssetCapabilities")):
        try:
            validate_added_capabilities(
                [capability_id], [], bucket_details, asset_root_is_derived,
                database_allowed=database_allowed_ids(database_item), expected_root=expected_root,
                location_facts=location_facts, database_id=(database_item or {}).get("databaseId"))
        except CapabilityNotAvailableError:
            # Already logged by the refusal; a default the asset cannot take is left off.
            continue
        kept.append(capability_id)
    return kept


# ---------------------------------------------------------------------------
# Governing route (Tier 1 probe on toggle)
# ---------------------------------------------------------------------------

def governing_route(capability_id: str) -> Optional[Tuple[str, str]]:
    """(method, path template) of the route a caller must also be allowed to add or remove the
    capability, or None when the entry has none or the id is unknown."""
    entry = capability_by_id(capability_id)
    route = (entry or {}).get("governingRoute")
    return (route["method"], route["pathTemplate"]) if route else None


_ARCHIVED_DATABASE_ID_SUFFIX = "#deleted"


def live_database_id(database_id: str) -> str:
    """The database an id belongs to: an archived asset's partition key ``<databaseId>#deleted`` loses every
    trailing suffix, the same way the authorizer decides an archived record (``_evaluated_database_id``).
    Database ids cannot contain ``#``, so the suffix is unambiguous."""
    while isinstance(database_id, str) and database_id.endswith(_ARCHIVED_DATABASE_ID_SUFFIX):
        database_id = database_id[: -len(_ARCHIVED_DATABASE_ID_SUFFIX)]
    return database_id


def render_governing_route(capability_id: str, database_id: str, asset_id: str) -> Optional[Tuple[str, str]]:
    """The method and path a caller is probed on for ``capability_id``. The path carries the LIVE database id even
    when ``database_id`` is the archived form, so a route rule written on the live database applies to an archived
    asset as it does to a live one."""
    route = governing_route(capability_id)
    if route is None:
        return None
    method, template = route
    return method, template.replace("{databaseId}", live_database_id(database_id)).replace("{assetId}", asset_id)


def denied_governing_route_for_database(enforcer: Any, capability_ids: Iterable[str], database_id: str,
                                        audit_event: Optional[dict] = None) -> Optional[str]:
    """``denied_governing_route`` for a capability a database editor adds to ``defaultAssetCapabilities``.
    No asset exists yet, so the route's ``{assetId}`` takes ``API_ROUTE_PROBE_SEGMENT``, the placeholder the
    ``/auth/routes`` listing evaluates a path parameter with (a template holds only ``{databaseId}`` and
    ``{assetId}``). Never auto-approves a cross-call (``enforceAPIPath`` ignores ``lambdaCrossCall``)."""
    return denied_governing_route(enforcer, capability_ids, database_id, API_ROUTE_PROBE_SEGMENT, audit_event)


def denied_governing_route(enforcer: Any, capability_ids: Iterable[str], database_id: str, asset_id: str,
                           audit_event: Optional[dict] = None) -> Optional[str]:
    """The first id (sorted) whose governing route ``enforcer.enforceAPIPath`` denies, or None. Ids with no
    route are skipped. An id the registry no longer knows has no route, so removing it is not probed."""
    for capability_id in sorted(set(capability_ids)):
        rendered = render_governing_route(capability_id, database_id, asset_id)
        if rendered is None:
            continue
        method, path = rendered
        if not enforcer.enforceAPIPath(path, method, audit_event):
            return capability_id
    return None


# ---------------------------------------------------------------------------
# /secure-config
# ---------------------------------------------------------------------------

def secure_config_entries() -> List[dict]:
    """The entries ``/secure-config`` returns: every non-retired registry entry with ``available`` set
    from the deployment's availability. A retired entry is omitted; an unavailable one is listed with
    ``available: false`` so a client can label a stored id."""
    available = available_capability_ids()
    return [
        {
            "id": entry["id"],
            "kind": entry["kind"],
            "label": entry["label"],
            "description": entry["description"],
            "filesConsidered": list(entry["filesConsidered"]),
            "produces": list(entry["produces"]),
            "removalEffect": entry["removalEffect"],
            "available": entry["id"] in available,
        }
        for entry in ASSET_CAPABILITIES
        if not entry["retired"]
    ]
