#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The one answer for an asset request that Amazon S3 refused because the bucket belongs to another
account than the registered ``bucketAccountId``.

``common.s3`` records the refusal here once it has confirmed that the owner check, and not a missing
grant, is what S3 refused. ``customLogging.auditLogging.audited_handler`` resets the record when a
request starts and, when the handler's answer is an error, replaces it with the 403 below. The
message names nothing: not the bucket, not the registered account, not the real owner. The details
go to the server log only. No dependencies, so ``common.s3`` and the audit module can both import it.
"""

import threading

BUCKET_OWNER_MISMATCH_MESSAGE = (
    "Access to the asset's storage location was denied. Contact an administrator.")

# A Lambda container serves one request at a time, and the S3 calls of one request may run on worker
# threads, so the record is a process-wide flag reset at the start of each request rather than a
# context variable (a worker thread does not inherit one).
_seen = False
_lock = threading.Lock()


def note_bucket_owner_mismatch() -> None:
    """Record that S3 refused a request of the current request on the bucket-owner check."""
    global _seen
    with _lock:
        _seen = True


def reset_bucket_owner_mismatch() -> None:
    global _seen
    with _lock:
        _seen = False


def bucket_owner_mismatch_seen() -> bool:
    return _seen


# Statuses that are an answer in their own right and stay as they are: authentication and
# authorization, a registration that is not connected, a throttle.
_KEEP_STATUSES = frozenset({401, 403, 409, 429})


def should_answer_owner_mismatch(status) -> bool:
    """Whether an error response with ``status`` is replaced by the owner-mismatch 403."""
    return (_seen and isinstance(status, int) and status >= 400
            and status not in _KEEP_STATUSES)
