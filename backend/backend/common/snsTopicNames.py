# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""SNS topic name helpers for asset notification topics.

SNS topic names allow only [A-Za-z0-9_-] and at most 256 characters. Asset IDs
may contain dots and spaces (filename_pattern / ASSET_ID), and an asset ID is
unique within its database only. A topic lives in the account and Region, which
more than one deployment can share, so the name is built from three parts:

    AssetTopic{databaseId}-{asset ID with disallowed characters replaced}-{digest}

The digest is the first 20 hex characters of the SHA-256 of the deployment
marker, the database ID and the asset ID, each written as ``<length>:<value>``
(length in UTF-8 bytes) so that no choice of values can produce the same input
for a different triple. The marker is the deployment's resource-name parameter
prefix (``VAMS_RESOURCE_PARAM_PREFIX``), which is unique per deployment in an
account and Region and reaches no part of the readable name. The readable part is
shortened to keep the whole name within 256 characters; the digest never is.
The ``AssetTopic`` prefix stays first because the Lambda grants match
``AssetTopic*``.

Readers use the topic ARN stored on the asset, never a rebuilt name, so topics
named by an earlier format keep working.
"""

import hashlib
import os
import re
from typing import Optional

SNS_TOPIC_NAME_MAX_LEN = 256
SNS_TOPIC_NAME_PREFIX = "AssetTopic"
SNS_TOPIC_DIGEST_LEN = 20
DEPLOYMENT_MARKER_ENV = "VAMS_RESOURCE_PARAM_PREFIX"
_DISALLOWED_TOPIC_CHARS = re.compile(r'[^a-zA-Z0-9_-]')


def deployment_marker(explicit: Optional[str] = None) -> str:
    """The deployment marker: the explicit value, else VAMS_RESOURCE_PARAM_PREFIX, trailing '/' removed.

    Raises ValueError when neither gives a value; an empty marker would give two deployments one name."""
    marker = (explicit if explicit is not None else os.environ.get(DEPLOYMENT_MARKER_ENV, "")).rstrip("/")
    if not marker:
        raise ValueError(
            f"A deployment marker is required to name an asset topic: set {DEPLOYMENT_MARKER_ENV}.")
    return marker


def _length_prefixed(value: str) -> str:
    return f"{len(value.encode('utf-8'))}:{value}"


def asset_topic_digest(deployment_marker_value: str, database_id: str, asset_id: str) -> str:
    """The digest of one (deployment, database, asset) triple that ends every topic name."""
    material = "|".join(_length_prefixed(part) for part in (deployment_marker_value, database_id, asset_id))
    return hashlib.sha256(material.encode('utf-8')).hexdigest()[:SNS_TOPIC_DIGEST_LEN]


def asset_sns_topic_name(database_id: str, asset_id: str, deployment_marker_override: Optional[str] = None) -> str:
    """Build the full SNS topic name of an asset within a database of this deployment."""
    marker = deployment_marker(deployment_marker_override)
    digest = asset_topic_digest(marker, database_id, asset_id)
    readable = _DISALLOWED_TOPIC_CHARS.sub('-', f"{database_id}-{asset_id}")
    suffix = f"-{digest}"
    room = SNS_TOPIC_NAME_MAX_LEN - len(SNS_TOPIC_NAME_PREFIX) - len(suffix)
    return f"{SNS_TOPIC_NAME_PREFIX}{readable[:room]}{suffix}"
