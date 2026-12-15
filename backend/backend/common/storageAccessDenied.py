#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The one answer for an asset request that Amazon S3 refused for a reason the caller cannot fix: the
role lacks a grant on the bucket or on the bucket's AWS KMS key.

An owner mismatch (the registered ``bucketAccountId`` is not the owner) has its own answer
(``common.bucketOwnerMismatch``) and is checked first: ``common.s3`` records it while the S3 call is
still in flight, so by the time a handler sees the ``ClientError`` the record is already set. What is
left is a missing grant, which answers 403 with a fixed message. The S3 error text (it can name a role
and a key) and the bucket go to the server log only.
"""

from botocore.exceptions import ClientError

from common.bucketOwnerMismatch import bucket_owner_mismatch_seen
from customLogging.logger import safeLogger
from models.common import VAMSGeneralErrorResponse

logger = safeLogger(service_name="StorageAccessDenied")

STORAGE_ACCESS_DENIED_MESSAGE = (
    "The storage encryption key or bucket permission is not available. Contact an administrator.")

_ACCESS_DENIED_CODES = frozenset({"AccessDenied", "AccessDeniedException", "KMS.AccessDeniedException", "403"})


class StorageAccessDeniedError(VAMSGeneralErrorResponse):
    """A storage permission refusal; answers 403 with the fixed message."""

    def __init__(self):
        super().__init__(STORAGE_ACCESS_DENIED_MESSAGE, status_code=403)

    def __str__(self):
        return STORAGE_ACCESS_DENIED_MESSAGE


def is_storage_access_denied(error) -> bool:
    """Whether ``error`` is an S3 or KMS ``AccessDenied`` refusal that is not an owner mismatch."""
    if not isinstance(error, ClientError) or bucket_owner_mismatch_seen():
        return False
    return str((error.response.get("Error") or {}).get("Code", "")) in _ACCESS_DENIED_CODES


def raise_if_storage_access_denied(error, operation: str) -> None:
    """Raise ``StorageAccessDeniedError`` when ``error`` is a storage permission refusal; otherwise
    return, so the caller handles ``error`` as before. ``operation`` names the step for the log."""
    if is_storage_access_denied(error):
        logger.error(
            f"S3 refused {operation} with AccessDenied: check the IAM role, bucket policy and AWS KMS "
            f"key grants for the asset bucket: {error}")
        raise StorageAccessDeniedError() from error
