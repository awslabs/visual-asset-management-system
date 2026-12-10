#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Change-provenance attributes written onto the asset record.

Shared by the synchronous upload completion (`handlers/assets/uploadFile.py`) and the
asynchronous large-file completion (`handlers/assets/sqsUploadFileLarge.py`) so both paths stamp
the asset row identically, by the asset-version create and revert paths
(`handlers/assets/assetVersions.py`) and by the asset edit (`handlers/assets/assetService.py`
`update_asset`) — each an attribute set on a write the handler already makes — and by the
compliance trigger (`handlers/compliance/complianceTrigger.py`), which records the metadata and
link changes it reads from the indexer events (`record_indexed_change`): a write of asset metadata,
file metadata, file attributes or asset-link metadata, and an asset-link create or delete. The
metadata and link requests themselves write nothing here. The compliance trigger reads the
attributes from the table's stream image and from the row.
`lastChangeSource` / `lastChangeAt` describe the latest change of any of these kinds (`upload`,
`workflowExecution`, `assetVersion`, `assetEdit`, `metadataEdit`, `linkChange`); `lastUploadAt` is
written by a user upload's completion only, so a workflow execution's output write, a new asset
version, an asset edit, a metadata write or a link change — each of which re-stamps `lastChangeAt` —
leaves the instant of the last user upload readable.
`lastAssetVersionAt` is its asset-version analogue: written by an asset-version create or revert
only (the same instant as that stamp's `lastChangeAt`), and left as it is by every other writer, so
the instant of the last asset version — and with it the objects a revert copied before that stamp —
stays readable after a pipeline rule's output write, an edit, a metadata write or a link change
re-stamps `lastChangeSource` / `lastChangeAt`. A pipeline rule's own metadata output is stamped
`workflowExecution` with the execution's id, like its file outputs, so the trigger does not
re-evaluate the asset on it.
"""

from datetime import datetime, timezone

from botocore.exceptions import ClientError

from common.s3MetadataKeys import (
    VAMS_CHANGE_SOURCE_UPLOAD,
    VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
)
# `lastChangeSource` of an asset row whose latest change is a new asset version (created, or made by
# reverting to an earlier one). An asset-row value only: no S3 object carries it as its
# `vams-changesource`.
ASSET_CHANGE_SOURCE_ASSET_VERSION = "assetVersion"

# The asset-row fields `stamp_asset_version_provenance` sets, which the version operation writes to
# the row with its new current version.
ASSET_VERSION_STAMPED_FIELDS = ("lastChangeSource", "lastChangeAt", "lastAssetVersionAt",
                                "lastAssetVersionRevertEndedAt")

# Written by a revert's closing stamp only, with the same instant as `lastAssetVersionAt`. While the
# two are equal the latest asset version stamp is a revert's, so the revert's window (start mark to
# closing stamp) is the one the compliance trigger's stamp condition reads; a later version create
# moves `lastAssetVersionAt` and so ends it.
ASSET_VERSION_REVERT_ENDED_ATTRIBUTE = "lastAssetVersionRevertEndedAt"

# `lastChangeSource` of an asset row whose latest change is an edit of its name, description or tags
# through the asset API. An asset-row value only, like `assetVersion`.
ASSET_CHANGE_SOURCE_ASSET_EDIT = "assetEdit"

# The asset-row fields an edit of which `asset_edit_provenance` stamps: the fields an
# `assetAttributes` compliance rule reads.
ASSET_EDIT_STAMPED_FIELDS = ("assetName", "description", "tags")

# `lastChangeSource` of an asset row whose latest change is a write of the asset's metadata, a file's
# metadata or attributes, or the metadata of one of its links, through the metadata API. An asset-row
# value only, like `assetEdit`.
ASSET_CHANGE_SOURCE_METADATA_EDIT = "metadataEdit"

# `lastChangeSource` of an asset row whose latest change is the creation or deletion of one of its
# asset links. An asset-row value only, like `assetEdit`.
ASSET_CHANGE_SOURCE_LINK_CHANGE = "linkChange"

# The two sources the compliance trigger itself stamps, from the indexer events of the metadata,
# file-attribute, asset-link and asset-link-metadata tables (`record_indexed_change`). Their
# `lastChangeAt` comes from the DynamoDB stream rather than from the writer's clock.
ASYNC_STAMPED_SOURCES = (ASSET_CHANGE_SOURCE_METADATA_EDIT, ASSET_CHANGE_SOURCE_LINK_CHANGE)

# Attributes a metadata row (asset or file metadata, file attribute, asset-link metadata) carries
# when a workflow execution's metadata write-back wrote it (the execution's id), or is about to
# delete it (written onto the row just before the delete, so the stream's old image of the delete
# names the execution). The compliance trigger reads them from the stream image to tell a pipeline
# rule's own metadata output apart from a user change. No other writer sets them, and a user's write
# replaces the whole row, so a row a user rewrote no longer carries the first.
METADATA_ROW_WORKFLOW_EXECUTION_ATTRIBUTE = "lastChangeWorkflowExecutionId"
METADATA_ROW_DELETED_BY_WORKFLOW_ATTRIBUTE = "deletedByWorkflowExecutionId"

# The attributes `record_indexed_change` writes or removes on the asset row. A stream MODIFY of the
# asset table whose changed attributes are all in this set, on a row stamped with one of
# `ASYNC_STAMPED_SOURCES`, is a provenance stamp only: it changes nothing an indexer stores, so the
# stream relay flags it (`PROVENANCE_ONLY_FLAG`) and the search and Garnet indexers skip it. The
# compliance trigger still reads it, because the stamp's MODIFY is what starts an evaluation.
PROVENANCE_STAMP_ATTRIBUTES = frozenset({
    "lastChangeSource", "lastChangeAt", "lastChangeRecordedAt", "lastChangeWorkflowExecutionId",
})

# Top-level key the stream relay adds to a published asset-table record that is a provenance-only
# MODIFY. Consumers that do not know the key ignore it.
PROVENANCE_ONLY_FLAG = "vamsProvenanceOnly"


def is_provenance_only_change(old_image, new_image):
    """True only when a stream MODIFY of the asset table changed nothing but the provenance stamp:
    both images are present, the new image's `lastChangeSource` is in `ASYNC_STAMPED_SOURCES`, and
    every attribute whose typed value differs between the two images is in
    `PROVENANCE_STAMP_ATTRIBUTES`. Any doubtful input (a missing or malformed image, another source,
    an unchanged row) returns False, which costs one extra reindex and never loses one."""
    if not isinstance(old_image, dict) or not isinstance(new_image, dict) or not old_image \
            or not new_image:
        return False
    source = new_image.get("lastChangeSource")
    if not isinstance(source, dict) or source.get("S") not in ASYNC_STAMPED_SOURCES:
        return False
    changed = {name for name in set(old_image) | set(new_image)
               if old_image.get(name) != new_image.get(name)}
    return bool(changed) and changed <= PROVENANCE_STAMP_ATTRIBUTES


def record_indexed_change(table, database_id, asset_id, source, change_at,
                          workflow_execution_id=None):
    """Record a change the compliance trigger read from an indexer event (a metadata, file-attribute,
    asset-link or asset-link-metadata stream record) as the asset row's latest change, with one
    conditional `update_item` on `table` (the asset table): SET `lastChangeSource` (`source`, or `workflowExecution` with
    `lastChangeWorkflowExecutionId` given `workflow_execution_id`), `lastChangeAt` (`change_at`, the
    change's own instant as an ISO-8601 string) and `lastChangeRecordedAt` (now, so a re-stamp at an
    unchanged instant still changes the row and raises its stream MODIFY); a user change also
    REMOVEs `lastChangeWorkflowExecutionId`.

    The condition keeps an event delivered late from moving the stamp backwards: the row is written
    only while it exists under `databaseId` (an archived or deleted asset is not stamped) and its
    `lastChangeAt` is absent or not later than `change_at`. A user change also overwrites a later
    `workflowExecution` stamp, since that stamp's MODIFY starts no evaluation and the user change
    would otherwise never be evaluated. `lastUploadAt` and `lastAssetVersionAt` are left as they are. A change made before a finished asset-version
    revert's closing stamp (its stream second ends at or before it) is not stamped either: the closing
    stamp's evaluation covers it. A change in the closing stamp's own second is stamped.

    Returns True when the row was stamped and False when the condition did not hold. Any other error
    is raised: the caller retries the event rather than lose the change."""
    names = {"#src": "lastChangeSource", "#at": "lastChangeAt", "#rec": "lastChangeRecordedAt",
             "#wf": "lastChangeWorkflowExecutionId", "#asset": "assetId",
             "#rs": ASSET_VERSION_REVERT_STARTED_ATTRIBUTE, "#ver": "lastAssetVersionAt"}
    values = {":at": change_at, ":rec": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
    # A change whose stream second ended at or before a finished revert's closing stamp was made
    # before that stamp, so the evaluation the stamp starts reads it and the change is not stamped
    # (which would start another). `change_at` is the stream's second rounded up, so a change in the
    # closing stamp's own second has `change_at` after the stamp and is stamped; the coverage check
    # decides whether it needs an evaluation. The window is the revert's own: it exists only while
    # the latest asset version stamp is a revert's (`lastAssetVersionRevertEndedAt` equals
    # `lastAssetVersionAt`), so a later version create ends it.
    names["#rend"] = ASSET_VERSION_REVERT_ENDED_ATTRIBUTE
    outside_revert_window = ("(attribute_not_exists(#rs) OR attribute_not_exists(#rend) "
                             "OR attribute_not_exists(#ver) OR #rend <> #ver OR #ver < #rs "
                             "OR #rs > :at OR #ver < :at)")
    if workflow_execution_id:
        values[":src"] = VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION
        values[":wf"] = workflow_execution_id
        expression = "SET #src = :src, #at = :at, #rec = :rec, #wf = :wf"
        condition = ("attribute_exists(#asset) AND (attribute_not_exists(#at) OR #at <= :at) "
                     f"AND {outside_revert_window}")
    else:
        values[":src"] = source
        values[":wfsrc"] = VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION
        expression = "SET #src = :src, #at = :at, #rec = :rec REMOVE #wf"
        condition = ("attribute_exists(#asset) AND "
                     "(attribute_not_exists(#at) OR #at <= :at OR #src = :wfsrc) "
                     f"AND {outside_revert_window}")
    try:
        table.update_item(
            Key={"databaseId": database_id, "assetId": asset_id},
            UpdateExpression=expression,
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as e:
        if (e.response or {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise
    return True


def asset_change_provenance(workflow_execution_id=None):
    """The change-provenance attributes an upload completion writes onto the asset row.

    `lastChangeSource` is `workflowExecution` when the completion writes a workflow execution's
    outputs into the asset (the end-state Lambda's cross-call carries `workflowExecutionId`) and
    `upload` otherwise; `lastChangeWorkflowExecutionId` names that execution and is absent for an
    upload; `lastChangeAt` is the instant of the write. A user upload's completion also writes
    `lastUploadAt`, the same instant; a workflow execution's completion omits the key, so the SET
    the callers build from these attributes leaves the previous upload's instant on the row. Neither
    writes `lastAssetVersionAt`, which that SET also leaves as it is. The asset table's stream image
    carries them, which is how the compliance trigger tells a pipeline rule's own output apart from
    a user change and judges an uploaded object against the upload that completed it rather than
    against a later output write.
    """
    now = datetime.now(timezone.utc).isoformat()
    attributes = {
        'lastChangeSource': (VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION if workflow_execution_id
                             else VAMS_CHANGE_SOURCE_UPLOAD),
        'lastChangeAt': now,
    }
    if workflow_execution_id:
        attributes['lastChangeWorkflowExecutionId'] = workflow_execution_id
    else:
        attributes['lastUploadAt'] = now
    return attributes


def stamp_asset_version_provenance(asset, revert=False):
    """Record a new asset version as the asset row's latest change, in place on the row dict whose
    stamped fields (ASSET_VERSION_STAMPED_FIELDS) the caller writes to the row: `lastChangeSource`
    `assetVersion`, `lastChangeAt` now,
    `lastAssetVersionAt` the same instant, and no `lastChangeWorkflowExecutionId` (the latest change
    is not a workflow execution's). `lastUploadAt` is left as it is. The stream MODIFY that write
    raises is what makes the compliance trigger re-evaluate the asset, so a version-coverage verdict
    follows the new version. The callers stamp after a revert's last object copy, so the objects a
    revert copied are judged against `lastAssetVersionAt`, which a later workflow execution's output
    write or asset edit does not move."""
    now = datetime.now(timezone.utc).isoformat()
    asset['lastChangeSource'] = ASSET_CHANGE_SOURCE_ASSET_VERSION
    asset['lastChangeAt'] = now
    asset['lastAssetVersionAt'] = now
    if revert:
        # A revert's closing stamp also records that the stamp is a revert's (ASSET_VERSION_REVERT_ENDED_ATTRIBUTE)
        asset[ASSET_VERSION_REVERT_ENDED_ATTRIBUTE] = now
    asset.pop('lastChangeWorkflowExecutionId', None)
    return asset


# The asset-row attribute a revert writes before it copies the first object: the instant the revert
# began. While it is later than `lastAssetVersionAt` (the revert's closing stamp, which is later than
# every copy) and recent, the revert is in progress and the compliance trigger leaves the evaluation
# to that closing stamp (written by the revert, or by `close_failed_asset_version_revert` when it fails).
ASSET_VERSION_REVERT_STARTED_ATTRIBUTE = "lastAssetVersionStartedAt"

# How long a revert counts as in progress. It is longer than the longest API Lambda run, so a revert
# that never wrote its closing stamp stops holding back evaluations after that.
ASSET_VERSION_REVERT_MAX_SECONDS = 1200


def mark_asset_version_revert_started(table, database_id, asset_id):
    """Record on the asset row that an asset-version revert is about to copy objects
    (`ASSET_VERSION_REVERT_STARTED_ATTRIBUTE`, now), as a targeted conditional update that touches no
    other attribute. Best effort: a failed write only means the revert's copies are judged as they
    were before the mark existed. Returns True when the mark was written."""
    try:
        table.update_item(
            Key={"databaseId": database_id, "assetId": asset_id},
            UpdateExpression="SET #s = :now",
            ConditionExpression="attribute_exists(assetId)",
            ExpressionAttributeNames={"#s": ASSET_VERSION_REVERT_STARTED_ATTRIBUTE},
            ExpressionAttributeValues={":now": datetime.now(timezone.utc).isoformat()},
        )
        return True
    except Exception:
        return False


def close_failed_asset_version_revert(table, database_id, asset_id):
    """Close a revert that failed after `mark_asset_version_revert_started`: one targeted conditional
    update that records the instant (`lastChangeSource` `assetVersion`, `lastChangeAt` and
    `lastAssetVersionAt`, no `lastChangeWorkflowExecutionId`) and removes the start mark. It makes
    no version current and sets no `currentVersionId`: it only ends the hold-back, and its stream
    MODIFY evaluates the asset once over the files the revert copied before it failed. Best effort:
    returns False when the write fails (the caller re-raises the revert's own error either way)."""
    try:
        now = datetime.now(timezone.utc).isoformat()
        table.update_item(
            Key={"databaseId": database_id, "assetId": asset_id},
            UpdateExpression=("SET #src = :src, #at = :now, #ver = :now "
                              "REMOVE #wf, #started"),
            ConditionExpression="attribute_exists(assetId)",
            ExpressionAttributeNames={
                "#src": "lastChangeSource", "#at": "lastChangeAt", "#ver": "lastAssetVersionAt",
                "#wf": "lastChangeWorkflowExecutionId",
                "#started": ASSET_VERSION_REVERT_STARTED_ATTRIBUTE},
            ExpressionAttributeValues={":src": ASSET_CHANGE_SOURCE_ASSET_VERSION, ":now": now},
        )
        return True
    except Exception:
        return False


def revert_in_progress(started_at, closed_at, now):
    """Whether an asset-version revert that began at `started_at` is still copying: it has not been
    closed by a `lastAssetVersionAt` at or after its start and began less than
    ASSET_VERSION_REVERT_MAX_SECONDS before `now`. All three are datetimes; `started_at` None (no
    revert recorded) or `closed_at` at or after it reads as not in progress."""
    if started_at is None:
        return False
    if closed_at is not None and closed_at >= started_at:
        return False
    return (now - started_at).total_seconds() < ASSET_VERSION_REVERT_MAX_SECONDS


def asset_edit_provenance(stored_asset, edited_attributes):
    """The change-provenance update an asset edit makes beside the attributes it edits, as the
    attributes to SET and the attribute names to REMOVE: `lastChangeSource` `assetEdit`,
    `lastChangeAt` now, and `lastChangeWorkflowExecutionId` removed (the latest change is not a
    workflow execution's). `lastUploadAt` and `lastAssetVersionAt` are left as they are. Both are
    empty when `edited_attributes` changes none of ASSET_EDIT_STAMPED_FIELDS against `stored_asset`,
    the row as read before the edit, so an edit that resubmits the stored values or changes only
    `isDistributable` is not stamped; tags compare regardless of order, a missing tag list as an
    empty one. The stream MODIFY the stamped write raises is what makes the compliance trigger
    re-evaluate the asset, so an asset-attribute verdict follows the edit."""
    if not any(_edit_changes_field(stored_asset, edited_attributes, field)
               for field in ASSET_EDIT_STAMPED_FIELDS):
        return {}, []
    return ({'lastChangeSource': ASSET_CHANGE_SOURCE_ASSET_EDIT,
             'lastChangeAt': datetime.now(timezone.utc).isoformat()},
            ['lastChangeWorkflowExecutionId'])


def _edit_changes_field(stored_asset, edited_attributes, field):
    """Whether `edited_attributes` writes `field` with a value other than the stored one."""
    if field not in edited_attributes:
        return False
    if field == 'tags':
        return sorted(edited_attributes[field] or []) != sorted(stored_asset.get(field) or [])
    return edited_attributes[field] != stored_asset.get(field)
