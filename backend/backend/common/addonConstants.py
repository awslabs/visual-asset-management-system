# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Backend constants the optional add-ons (``handlers/addon/``) add to the core lists in
``common/constants.py``. Upstream-owned; each add-on keeps its entries in its own section, and a
list no add-on extends stays empty.

``common/constants.py`` merges each one into its core list at import, as core + add-on + custom
(``custom/customConstants.py``), and raises naming this file and the entry when one breaks a rule:

* ``ADDON_PERMISSION_CONSTRAINT_FIELDS`` -- constraint fields an add-on object type is authorized on,
  each mapped to its sample value: ``""`` for a single value, ``[]`` for a list of values (a list
  field accepts only the ``is_one_of`` / ``is_not_one_of`` operators, like ``tags``). A name matches
  ``^[A-Za-z][A-Za-z0-9]{1,63}$``, is not a Python keyword, and is not a core or custom field in
  any letter case.
* ``ADDON_CONSTRAINT_OBJECT_TYPE_FIELDS`` -- permission object types, each mapped to
  ``{"label": "...", "fields": [{"label": "...", "value": "<field>"}]}``. A type name follows the same
  pattern and is not a core or custom type in any letter case; each field it lists is a core field
  (for example ``databaseId``) or one declared above. A new type grants nothing until a constraint
  allows it, the seeded admin role included.
* ``ADDON_CONSTRAINT_OBJECT_TYPE_FEATURES`` -- the add-on feature switch (``common/addonFeatures.py``)
  each type above is offered under, one entry per type. On a deployment without that switch the
  type is left out of ``GET /auth/constraints/permissionObjects`` and a new constraint of the type
  is refused; a stored one still reads, lists and deletes (``tests/common/test_addon_features.py``).
* ``ADDON_UNALLOWED_FILE_EXTENSIONS`` / ``ADDON_UNALLOWED_MIME_TYPES`` -- entries added to the upload
  deny lists, append-only: a lower-case extension with its leading dot (``".xyz"``), a lower-case
  MIME type (``"application/x-example"``). A core entry cannot be removed or repeated.
* ``ADDON_LOG_SENSITIVE_KEYS`` -- key, header or field names whose values are never logged, added
  to both log redactors (the structured logger and the free-text redactor of returned log text),
  append-only. A key matches ``^[A-Za-z][A-Za-z0-9_-]{1,63}$`` and does not repeat a core or custom
  key in any letter case.
* ``ADDON_SYSTEM_OWNED_FOLDERS`` / ``ADDON_SYSTEM_OWNED_USER_PATHS`` -- folder names an add-on writes its
  own data under inside an asset, reserved at any depth on every deployment (``common/systemFolders.py``
  merges them, with its own rules), and the exact asset-relative paths under them a user may still upload
  (``/<folder>/<name>``).

The module also holds add-on system-pipeline ids as plain constants, which ``constants.py`` does not
merge.

This file is pure data: the backend test harness loads it by path.
"""

from typing import Dict, List, Union

ADDON_PERMISSION_CONSTRAINT_FIELDS: Dict[str, Union[str, List[str]]] = {
    # EDH Workstations (handlers/addon/edh/)
    "edhImageId": "",
    "edhStackName": "",
    "edhRecipeId": "",
    "edhOsFamily": "",
    "edhInstanceType": "",
    "edhCapacityReservationId": "",
    "edhJobDefinition": "",
}

ADDON_CONSTRAINT_OBJECT_TYPE_FIELDS: Dict[str, dict] = {
    # EDH Workstations (handlers/addon/edh/)
    "edhWorkstation": {"label": "EDH Workstation", "fields": [
        {"label": "EDH Image ID", "value": "edhImageId"},
        {"label": "EDH OS Family", "value": "edhOsFamily"},
        {"label": "EDH Instance Type", "value": "edhInstanceType"}]},
    # An image (an EDH software stack) or an AMI recipe. Each field names one identifier; a route that has
    # no value for a field evaluates it as "": the stack id is unknown on registration, and the image
    # fields are empty on the AMI recipe routes, as the recipe id is on the image routes.
    "edhImage": {"label": "EDH Image", "fields": [
        {"label": "EDH Image ID", "value": "edhImageId"},
        {"label": "EDH Stack Name", "value": "edhStackName"},
        {"label": "EDH AMI Recipe ID", "value": "edhRecipeId"},
        {"label": "EDH OS Family", "value": "edhOsFamily"}]},
    # A registered EC2 capacity reservation: GET lists it in the launch catalog, POST launches into it.
    "edhCapacityReservation": {"label": "EDH Capacity Reservation", "fields": [
        {"label": "EDH Capacity Reservation ID", "value": "edhCapacityReservationId"}]},
    "edhContainer": {"label": "EDH Container Job", "fields": [
        {"label": "EDH Job Definition", "value": "edhJobDefinition"}]},
}

ADDON_CONSTRAINT_OBJECT_TYPE_FEATURES: Dict[str, str] = {
    # EDH Workstations (handlers/addon/edh/); container jobs are an optional feature of the add-on.
    "edhWorkstation": "EDH_WORKSTATIONS",
    "edhImage": "EDH_WORKSTATIONS",
    "edhCapacityReservation": "EDH_WORKSTATIONS",
    "edhContainer": "EDH_CONTAINERS",
}

ADDON_UNALLOWED_FILE_EXTENSIONS: List[str] = []

ADDON_UNALLOWED_MIME_TYPES: List[str] = []

ADDON_LOG_SENSITIVE_KEYS: List[str] = [
    # EDH Workstations (handlers/addon/edh/): the EDH root key travels as the X-EDH-TOKEN header and
    # as the rootKey field of its secret; a desktop row carries its DCV session_token,
    # authentication_token (returned a second time under broker_session_id) and
    # session_local_admin_password; a connection_string embeds an authToken. The throw-away password
    # of the directory user the client creates is a "password" field, which the core lists redact.
    "X-EDH-TOKEN",
    "rootKey",
    "connection_string",
    "authToken",
    "session_token",
    "authentication_token",
    "session_local_admin_password",
    "broker_session_id",
]

# Folder names an add-on owns inside an asset, and the user-writable paths under them (common/systemFolders.py).
ADDON_SYSTEM_OWNED_FOLDERS: List[str] = [
    # Asset Data Catalog (handlers/addon/assetDataCatalog/): each asset's catalog (schema, tables,
    # ROS 2 job outputs) is written under this folder. Reserved on every deployment.
    ".vams-catalog",
]

ADDON_SYSTEM_OWNED_USER_PATHS: List[str] = [
    # Asset Data Catalog: the schema a user declares for the asset's catalog.
    "/.vams-catalog/schema.json",
]

# Asset Data Catalog system pipeline; infra/common/addonSystemPipelines.ts declares the same ids.
SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID = "system-asset-data-catalog"
SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID = "system-asset-data-catalog"
SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID = "system-asset-data-catalog-default"
