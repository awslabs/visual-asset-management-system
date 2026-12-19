#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The file extension blocklist check, with no AWS client and no logging.

The same rule as the extension half of ``common.s3.validateUnallowedFileExtensionAndContentType``, for a caller
that must not log a key (the Asset Data Catalog query routes). ``tests/common/test_unallowedFileExtensions_parity.py``
pins the two against each other.
"""

import os

from common.constants import UNALLOWED_FILE_EXTENSION_LIST


def has_unallowed_file_extension(keyPath: str) -> bool:
    """Whether the key's extension is on the deployment's extension blocklist, read as the comment in
    ``validateUnallowedFileExtensionAndContentType`` describes."""
    for name in os.path.basename(keyPath.rstrip('/')).split(':'):
        while name and (name[-1] == '.' or name[-1].isspace()):
            name = name[:-1]
        extension = name[name.rfind('.'):].lower() if '.' in name else ''
        if extension and extension in UNALLOWED_FILE_EXTENSION_LIST:
            return True
    return False
