# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Fork extension point. Upstream VAMS ships this file empty and does not modify it, so edits here do
not conflict on upgrade.

Job kinds a fork registers with the core Jobs framework (``common/jobs``). Each entry is a
``JobKind`` (``common/jobs/kinds.py``) whose id starts with ``custom.``. The registry merges the
core, add-on and custom lists and fails closed on a repeated id or a malformed entry.
"""

from typing import Tuple

CUSTOM_JOB_KINDS: Tuple = ()
