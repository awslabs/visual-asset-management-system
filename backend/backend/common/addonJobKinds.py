# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The job kinds of the optional add-ons, registered with the core Jobs framework (``common/jobs``).

Each entry is a ``JobKind`` (``common/jobs/kinds.py``) whose id starts with ``addon.`` and whose
``feature`` names the add-on switch it is offered under (``common/addonFeatures.py``). The registry
leaves a kind out while its switch is off, so its jobs are hidden and no job of the kind can be
created. Shipped empty until an add-on registers a kind.
"""

from typing import Tuple

ADDON_JOB_KINDS: Tuple = ()
