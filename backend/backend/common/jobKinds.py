# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The core job kinds: the kinds of asynchronous work that core VAMS registers with the Jobs framework
(``common/jobs``).

A kind of a core feature is listed here as a ``JobKind`` whose id starts with ``core.``
(Download as Zip, ``common/zipJobKind.py``, is the first); an add-on's kinds are in ``common/addonJobKinds.py`` and a fork's in
``custom/customJobKinds.py``. ``common/jobs/registry.py`` merges the three lists in that order and
fails closed on a repeated id, an id outside its lane's prefix or a malformed entry. Core job code
names no add-on and no pipeline (``tests/common/jobs/test_core_names_nothing.py``).
"""

from typing import Tuple

from common.zipJobKind import ZIP_DOWNLOAD_JOB_KIND

CORE_JOB_KINDS: Tuple = (ZIP_DOWNLOAD_JOB_KIND,)
