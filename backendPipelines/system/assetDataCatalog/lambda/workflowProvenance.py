# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The provenance stamp a workflow writes onto an object it puts into an asset directly.

Bucket sync keeps the stamp: the version's history row names the workflow and its execution, and
trigger chaining reads the stamp to refuse a self-relaunch. Standard library only, so a pipeline can
vendor a byte-identical copy of this module.
"""
from typing import Dict, Optional

# Same names and values as common/s3MetadataKeys.py (a test pins each one).
DATABASE_ID_METADATA_KEY = "databaseid"
ASSET_ID_METADATA_KEY = "assetid"
VAMS_CHANGE_SOURCE_METADATA_KEY = "vams-changesource"
VAMS_CHANGE_USER_ID_METADATA_KEY = "vams-changeuserid"
VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY = "vams-changeworkflowid"
VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY = "vams-changeworkflowexecutionid"
VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION = "workflowExecution"
SYSTEM_USER_ID = "SYSTEM_USER"


def workflow_change_keys(
    change_user_id: Optional[str], workflow_id: Optional[str], workflow_execution_id: Optional[str]
) -> Dict[str, str]:
    """The four change keys of a workflow-execution write."""
    return {
        VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
        VAMS_CHANGE_USER_ID_METADATA_KEY: change_user_id or SYSTEM_USER_ID,
        VAMS_CHANGE_WORKFLOW_ID_METADATA_KEY: workflow_id or "",
        VAMS_CHANGE_WORKFLOW_EXECUTION_ID_METADATA_KEY: workflow_execution_id or "",
    }


def build_workflow_provenance_metadata(
    database_id: str,
    asset_id: str,
    change_user_id: Optional[str],
    workflow_id: str,
    workflow_execution_id: str,
) -> Dict[str, str]:
    """The six keys a direct write into an asset carries. Raises ValueError naming an empty id."""
    for name, value in (
        ("database_id", database_id),
        ("asset_id", asset_id),
        ("workflow_id", workflow_id),
        ("workflow_execution_id", workflow_execution_id),
    ):
        if not value:
            raise ValueError(f"{name} is required")
    return {
        DATABASE_ID_METADATA_KEY: database_id,
        ASSET_ID_METADATA_KEY: asset_id,
        **workflow_change_keys(change_user_id, workflow_id, workflow_execution_id),
    }
