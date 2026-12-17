# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Tier 2 checks a scoped route listing applies, per route and method.

``GET /auth/routes/api/allowed?databaseId=<id>[&assetId=<id>]`` decides each route whose template
has a ``{databaseId}`` segment for the given database. Tier 1 runs on the route's path with the
scope's ids filled in. Then each check listed here for the route and method runs on an object built
only from the scope -- no record is read -- with the object type and action the route's handler
passes to ``CasbinEnforcer.enforce`` on a normal successful call.

Only checks on the scoped database or asset are listed. Checks on another object that the request
body names (a copy destination, the pipelines a workflow references, the schema a binding chooses,
a trigger's templates, the changed name or tags of a rename) depend on what the user enters in the
form, and the API decides them when the form is submitted. A check on an object a stored record
decides (the schema bound to a database, a metadata schema's own database) is ``RECORD_UNKNOWN``:
the listing cannot decide it, so the route keeps its unscoped answer.

Every public route with a ``{databaseId}`` segment has an entry (an add-on route in
``common/addonScopedListingChecks.py``); a route added without one fails
``tests/handlers/auth/test_routes_allowed_scope.py``. Keep an entry in step with its handler.

A route whose path names no database but whose handler takes the database from the request body is
decided for the scope's database only when ``SCOPED_BODY_DATABASE_CHECKS`` lists it; every other such
route keeps its unscoped answer in a scoped listing.
"""

from typing import Dict, NamedTuple, Optional, Tuple

from common.addonScopedListingChecks import ADDON_SCOPED_TIER_TWO_CHECKS as _ADDON_CHECKS

# The partition-key suffix of an archived asset or deleted database record; the same value as
# handlers/authz ARCHIVED_DATABASE_ID_SUFFIX, which decides such a record on both forms.
ARCHIVED_DATABASE_ID_SUFFIX = "#deleted"

# How a check's object is formed from the scope.
RECORD_LIVE = "live"                    # {databaseId: <scope database>}
RECORD_ARCHIVED = "archived"            # {databaseId: "<scope database>#deleted"}: an archived record
RECORD_LIVE_AND_ARCHIVED = "both"       # the route acts on the live or the archived record: both must pass
RECORD_UNKNOWN = "unknown"              # the object is decided by a stored record the listing does not read

# When a check applies.
WHEN_ALWAYS = "always"
WHEN_GLOBAL_DATABASE = "global"         # only when the scope's database is GLOBAL
WHEN_NOT_GLOBAL_DATABASE = "notGlobal"  # only when the scope's database is not GLOBAL
WHEN_POLICY_HAS_ASSET_LINES = "asset"   # only when the caller's policy has a line for asset objects


class ScopedCheck(NamedTuple):
    object_type: str
    action: str
    record: str = RECORD_LIVE
    when: str = WHEN_ALWAYS
    # A field the handler always sets to this value (the compliance state a quarantine route
    # checks), so it counts as known when the listing decides whether the check is determinable.
    fixed_field: Optional[Tuple[str, str]] = None


def _asset(action, record=RECORD_LIVE):
    return ScopedCheck("asset", action, record)


def _database(action):
    return ScopedCheck("database", action)


def _pipeline(action):
    return ScopedCheck("pipeline", action)


def _workflow(action):
    return ScopedCheck("workflow", action)


# common/compliance/assetAccess.py AssetAccess.decide: the complianceEvaluation check, then asset
# GET when the caller's policy has any asset line.
def _compliance_asset(action, compliance_state=None):
    evaluation = ScopedCheck(
        "complianceEvaluation", action,
        fixed_field=("complianceState", compliance_state) if compliance_state is not None else None)
    return (evaluation, ScopedCheck("asset", "GET", when=WHEN_POLICY_HAS_ASSET_LINES))


_GLOBAL_PIPELINE_PUT = ScopedCheck("pipeline", "PUT", when=WHEN_GLOBAL_DATABASE)
# A listing scoped to one database reads the database first; GLOBAL names no database.
_DATABASE_READ_UNLESS_GLOBAL = ScopedCheck("database", "GET", when=WHEN_NOT_GLOBAL_DATABASE)
_RECORD_SCHEMA_READ = ScopedCheck("complianceSchema", "GET", record=RECORD_UNKNOWN)
_RECORD_METADATA_SCHEMA = ScopedCheck("metadataSchema", "GET", record=RECORD_UNKNOWN)

_ASSET = "/database/{databaseId}/assets/{assetId}"
_PIPELINE = "/database/{databaseId}/pipelines/{pipelineId}"
_WORKFLOW = "/database/{databaseId}/workflows/{workflowId}"

# (route template, method) -> the checks, in the handler's order. An empty tuple: the route has no
# Tier 2 gate (a list the handler filters per item), so Tier 1 decides it.
CORE_SCOPED_TIER_TWO_CHECKS: Dict[Tuple[str, str], Tuple[ScopedCheck, ...]] = {
    # databases/databaseService.py
    ("/database/{databaseId}", "GET"): (_database("GET"),),
    ("/database/{databaseId}", "PUT"): (_database("PUT"),),
    ("/database/{databaseId}", "DELETE"): (_database("DELETE"),),
    # assets/assetService.py
    ("/database/{databaseId}/assets", "GET"): (_database("GET"),),
    (_ASSET, "GET"): (_asset("GET"),),
    (_ASSET, "PUT"): (_asset("PUT"),),
    (_ASSET + "/archiveAsset", "DELETE"): (_asset("DELETE"),),
    (_ASSET + "/unarchiveAsset", "PUT"): (_asset("PUT", RECORD_ARCHIVED),),
    (_ASSET + "/deleteAsset", "DELETE"): (_asset("DELETE", RECORD_LIVE_AND_ARCHIVED),),
    # assets/downloadAsset.py, streamAsset.py, streamAuxiliaryPreviewAsset.py, assetExportService.py,
    # assetHistory.py, zipDownloadService.py
    (_ASSET + "/download", "POST"): (_asset("GET"),),
    (_ASSET + "/download/stream/{proxy+}", "GET"): (_asset("GET"),),
    (_ASSET + "/download/stream/{proxy+}", "HEAD"): (_asset("GET"),),
    (_ASSET + "/auxiliaryPreviewAssets/stream/{proxy+}", "GET"): (_asset("GET"),),
    (_ASSET + "/auxiliaryPreviewAssets/stream/{proxy+}", "HEAD"): (_asset("GET"),),
    (_ASSET + "/export", "POST"): (_asset("GET"),),
    (_ASSET + "/assetHistory", "GET"): (_asset("GET"),),
    (_ASSET + "/download/zip", "GET"): (_asset("GET"),),
    (_ASSET + "/download/zip", "POST"): (_asset("GET"),),
    (_ASSET + "/download/zip/{requestId}", "GET"): (_asset("GET"),),
    (_ASSET + "/download/zip/{requestId}", "DELETE"): (_asset("GET"),),
    (_ASSET + "/download/zip/{requestId}/url", "POST"): (_asset("GET"),),
    (_ASSET + "/download/zip-all-users", "GET"): (_asset("GET"),),
    # assets/assetFiles.py
    (_ASSET + "/listFiles", "GET"): (_asset("GET"),),
    (_ASSET + "/fileInfo", "GET"): (_asset("GET"),),
    (_ASSET + "/moveFile", "POST"): (_asset("POST"),),
    (_ASSET + "/copyFile", "POST"): (_asset("GET"), _asset("POST")),
    (_ASSET + "/archiveFile", "DELETE"): (_asset("POST"),),
    (_ASSET + "/unarchiveFile", "POST"): (_asset("POST"),),
    (_ASSET + "/deleteFile", "DELETE"): (_asset("POST"),),
    (_ASSET + "/deleteAssetPreview", "DELETE"): (_asset("POST"),),
    (_ASSET + "/deleteAuxiliaryPreviewAssetFiles", "DELETE"): (_asset("POST"),),
    (_ASSET + "/revertFileVersion/{versionId}", "POST"): (_asset("POST"),),
    (_ASSET + "/setPrimaryFile", "PUT"): (_asset("POST"),),
    (_ASSET + "/createFolder", "POST"): (_asset("POST"),),
    # assets/assetVersions.py
    (_ASSET + "/createVersion", "POST"): (_asset("POST"),),
    # A revert with revertMetadata also makes the metadata routes' DELETE checks (the file metadata
    # route's when the version holds files); those routes' own entries answer them, so a caller who
    # may revert without metadata keeps this route.
    (_ASSET + "/revertAssetVersion/{assetVersionId}", "POST"): (_asset("POST"),),
    (_ASSET + "/getVersions", "GET"): (_asset("GET"),),
    (_ASSET + "/getVersion/{assetVersionId}", "GET"): (_asset("GET"),),
    (_ASSET + "/assetversions/{assetVersionId}", "PUT"): (_asset("PUT"),),
    (_ASSET + "/assetversions/{assetVersionId}/archive", "POST"): (_asset("POST"),),
    (_ASSET + "/assetversions/{assetVersionId}/unarchive", "POST"): (_asset("POST"),),
    # comments/
    ("/comments" + _ASSET, "GET"): (_asset("GET"),),
    ("/comments" + _ASSET, "POST"): (_asset("POST"),),
    ("/comments" + _ASSET + "/{commentId}", "GET"): (_asset("GET"),),
    ("/comments" + _ASSET + "/{commentId}", "PUT"): (_asset("POST"),),
    ("/comments" + _ASSET + "/{commentId}", "DELETE"): (_asset("DELETE"),),
    # metadata/metadataService.py (PUT: the UPDATE form; REPLACE_ALL adds POST and DELETE)
    (_ASSET + "/metadata", "GET"): (_asset("GET"),),
    (_ASSET + "/metadata", "POST"): (_asset("POST"),),
    (_ASSET + "/metadata", "PUT"): (_asset("PUT"),),
    (_ASSET + "/metadata", "DELETE"): (_asset("DELETE"),),
    (_ASSET + "/metadata/file", "GET"): (_asset("GET"),),
    (_ASSET + "/metadata/file", "POST"): (_asset("POST"),),
    (_ASSET + "/metadata/file", "PUT"): (_asset("PUT"),),
    (_ASSET + "/metadata/file", "DELETE"): (_asset("DELETE"),),
    ("/database/{databaseId}/metadata", "GET"): (_database("GET"),),
    ("/database/{databaseId}/metadata", "POST"): (_database("POST"),),
    ("/database/{databaseId}/metadata", "PUT"): (_database("PUT"),),
    ("/database/{databaseId}/metadata", "DELETE"): (_database("DELETE"),),
    # metadataschema/metadataSchemaService.py: decided on the stored schema's own database
    ("/database/{databaseId}/metadataSchema/{metadataSchemaId}", "GET"): (_RECORD_METADATA_SCHEMA,),
    ("/database/{databaseId}/metadataSchema/{metadataSchemaId}", "DELETE"): (
        ScopedCheck("metadataSchema", "DELETE", record=RECORD_UNKNOWN),),
    # assetLinks/assetLinksService.py
    (_ASSET + "/asset-links", "GET"): (_asset("GET"),),
    # pipelines/pipelineService.py, pipelineTemplateService.py
    ("/database/{databaseId}/pipelines", "GET"): (_DATABASE_READ_UNLESS_GLOBAL,),
    ("/database/{databaseId}/pipelines", "POST"): (_pipeline("POST"), _GLOBAL_PIPELINE_PUT),
    (_PIPELINE, "GET"): (_pipeline("GET"),),
    (_PIPELINE, "PUT"): (_pipeline("PUT"),),
    (_PIPELINE, "DELETE"): (_pipeline("DELETE"),),
    (_PIPELINE + "/templates", "GET"): (_pipeline("GET"),),
    (_PIPELINE + "/templates", "POST"): (_pipeline("POST"), _GLOBAL_PIPELINE_PUT),
    (_PIPELINE + "/templates/{templateId}", "GET"): (_pipeline("GET"),),
    (_PIPELINE + "/templates/{templateId}", "PUT"): (_pipeline("PUT"),),
    (_PIPELINE + "/templates/{templateId}", "DELETE"): (_pipeline("DELETE"), _GLOBAL_PIPELINE_PUT),
    (_PIPELINE + "/templates/{templateId}/tagSchema", "GET"): (_pipeline("GET"),),
    (_PIPELINE + "/templates/{templateId}/tagSchema", "PUT"): (_pipeline("PUT"),),
    # workflows/workflowService.py, workflowTriggerService.py, executionService.py
    ("/database/{databaseId}/workflows", "GET"): (_DATABASE_READ_UNLESS_GLOBAL,),
    ("/database/{databaseId}/workflows", "POST"): (_workflow("POST"),),
    (_WORKFLOW, "GET"): (_workflow("GET"),),
    (_WORKFLOW, "PUT"): (_workflow("PUT"),),
    (_WORKFLOW, "DELETE"): (_workflow("DELETE"),),
    (_WORKFLOW + "/triggers", "GET"): (_workflow("GET"),),
    (_WORKFLOW + "/triggers/{triggerType}", "GET"): (_workflow("GET"),),
    (_WORKFLOW + "/triggers/{triggerType}", "PUT"): (_workflow("PUT"),),
    (_WORKFLOW + "/triggers/{triggerType}", "DELETE"): (_workflow("DELETE"),),
    (_ASSET + "/workflows/executions", "GET"): (_asset("GET"),),
    (_ASSET + "/workflows/executions/{workflowId}", "GET"): (_asset("GET"),),
    # compliance/complianceSchemaBindingService.py
    ("/compliance/bind/{databaseId}", "GET"): (_database("GET"), _RECORD_SCHEMA_READ),
    ("/compliance/bind/{databaseId}", "PUT"): (
        ScopedCheck("complianceBinding", "PUT"), _database("GET")),
    ("/compliance/bind/{databaseId}", "DELETE"): (
        ScopedCheck("complianceBinding", "DELETE"), _database("GET"), _RECORD_SCHEMA_READ),
    ("/compliance/bind/{databaseId}/{assetId}", "PUT"): (
        ScopedCheck("complianceBinding", "PUT"), _asset("GET")),
    ("/compliance/bind/{databaseId}/{assetId}", "DELETE"): (
        ScopedCheck("complianceBinding", "DELETE"), _asset("GET"), _RECORD_SCHEMA_READ),
    # compliance/complianceEvaluateService.py, complianceQuarantineService.py, complianceAuditService.py
    ("/compliance/evaluate/{databaseId}/{assetId}", "POST"): _compliance_asset("POST", ""),
    ("/compliance/evaluate/{databaseId}", "POST"): (ScopedCheck(
        "complianceEvaluation", "POST", fixed_field=("complianceState", "")),),
    ("/compliance/evaluations/{databaseId}/{assetId}", "GET"): _compliance_asset("GET", ""),
    # The asset's stored compliance state reaches this check, so it is not fixed.
    ("/compliance/state/{databaseId}/{assetId}", "GET"): _compliance_asset("GET"),
    ("/compliance/state/{databaseId}", "GET"): (ScopedCheck(
        "complianceEvaluation", "GET", fixed_field=("complianceState", "")),),
    ("/compliance/quarantine/{databaseId}/{assetId}/release", "POST"):
        _compliance_asset("POST", "quarantined"),
    ("/compliance/quarantine/{databaseId}/{assetId}/exception", "POST"):
        _compliance_asset("POST", "quarantined"),
    ("/compliance/quarantine/{databaseId}/{assetId}/exception", "DELETE"):
        _compliance_asset("DELETE", "exception"),
    ("/compliance/audit/{databaseId}/{assetId}", "GET"): _compliance_asset("GET", ""),
}

# The add-ons' routes with a {databaseId} segment (common/addonScopedListingChecks.py), in the same form.
ADDON_SCOPED_TIER_TWO_CHECKS: Dict[Tuple[str, str], Tuple[ScopedCheck, ...]] = {
    route: tuple(ScopedCheck(object_type, action) for object_type, action in checks)
    for route, checks in _ADDON_CHECKS.items()
}

SCOPED_TIER_TWO_CHECKS: Dict[Tuple[str, str], Tuple[ScopedCheck, ...]] = {
    **CORE_SCOPED_TIER_TWO_CHECKS,
    **ADDON_SCOPED_TIER_TWO_CHECKS,
}


class BodyDatabaseRoute(NamedTuple):
    """A route whose request body names the database it acts in, decided for the scope's database."""
    checks: Tuple[ScopedCheck, ...]
    # The shortest database id the handler's request model accepts in the body; a scope database id
    # shorter than this is a request the handler refuses, so the method is not listed for it.
    min_database_id_length: int
    # Whether the handler accepts GLOBAL as the body's database.
    accepts_global: bool = False


# (route template, method) -> how a listing scoped to one database decides a route whose path names
# no database: Tier 1 on the route as it is, then each check on an object built from the scope's
# database alone, in the handler's order, as for SCOPED_TIER_TWO_CHECKS. A check that a rule on any
# other field can decide (the new asset's name, type or tags) keeps the unscoped answer, which is the
# Tier 1 answer. A database id the handler's request model refuses is never listed.
SCOPED_BODY_DATABASE_CHECKS: Dict[Tuple[str, str], BodyDatabaseRoute] = {
    # assets/createAsset.py: asset PUT on the new asset; CreateAssetRequestModel refuses GLOBAL and a
    # databaseId shorter than four characters.
    ("/assets", "POST"): BodyDatabaseRoute((_asset("PUT"),), min_database_id_length=4),
}
