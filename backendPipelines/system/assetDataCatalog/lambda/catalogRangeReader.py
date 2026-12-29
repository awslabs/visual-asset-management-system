# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Ranged reads of one pinned S3 object version, for bags above the whole-file download bound.

``VersionedRangeSource`` is a ``catalogSqlite.PageSource`` (``read(offset, length)``): the SQLite reader of a ``.db3``
bag takes it as it is, and ``RangeFile`` wraps it as the small file object (``read``, ``seek``, ``tell``) the MCAP
record reader uses. Nothing is written to disk and the read window is flat: at most ``cached_pages`` pages of
``page_bytes`` are held (least recently used first out), whatever the object's size.

Every request is ``GetObject`` with ``Range`` and ``VersionId`` and nothing else (the job role's existing
``s3:GetObject`` and ``s3:GetObjectVersion``). The object is pinned to one version for the whole run, and each answer
is checked against what the first ``HeadObject`` said: the version id, the ETag and the total length in
``Content-Range``. A pinned version that is gone, an answer from another version, another ETag or another length ends the
run with ``ObjectChanged`` (reason ``objectChanged``), never with bytes of a different object.

Failures that are not the data are retried a bounded number of times with exponential backoff and jitter:
throttling (``SlowDown``, ``Throttling``, HTTP 429 and 503), other 5xx answers, a dropped connection and a body that is
shorter than the range asked for. The wait is checked against the caller's deadline. When the retries are spent the
read fails with ``RangeReadError`` (a read error, not a verdict on the file).

A read past the end of the object returns what is left (empty at or beyond the end); a request is never made for bytes
beyond the size the head reported. The bytes of accepted pages are bounded by ``budget_bytes`` (a retried page counts once; its retries are bounded by the attempts per page and the
item deadline): a reader that asks for more than that (a hostile index sending it back and forth) ends with
``RangeBudgetExceeded``. No object key, version id or payload byte is part of an exception message.
"""

import random
import time
from collections import OrderedDict
from typing import Any, Callable, Optional

from botocore.exceptions import BotoCoreError, ClientError

import catalogSqlite

PAGE_BYTES = 16 * 1024 * 1024
CACHED_PAGES = 4
ATTEMPTS = 6
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_MAX_SECONDS = 8.0

# Error codes of an object or version that is no longer there, and of a range the object cannot answer any more
# (it is shorter than the head said).
_GONE = ("NoSuchKey", "NoSuchVersion", "404", "NotFound", "MethodNotAllowed", "405")
_RANGE_REFUSED = ("InvalidRange", "416")
_RETRYABLE = ("SlowDown", "Throttling", "ThrottlingException", "RequestLimitExceeded", "TooManyRequestsException",
              "RequestTimeout", "RequestTimeTooSkewed", "InternalError", "ServiceUnavailable", "429", "500", "502",
              "503", "504")


class ObjectChanged(Exception):
    """The pinned version is gone, or an answer came from another object or length."""


class RangeReadError(Exception):
    """A read failed for a reason that is not the data and did not clear within the retries."""


class RangeBudgetExceeded(Exception):
    """The reader asked for more bytes in all than the budget allows."""


def _code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _status(error: ClientError) -> int:
    return int(error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) or 0)


class VersionedRangeSource(catalogSqlite.PageSource):
    """``read(offset, length)`` over ranged ``GetObject`` calls on one version of one object."""

    def __init__(self, client: Any, bucket: str, key: str, version_id: str, size: int, etag: Optional[str] = None,
                 page_bytes: int = PAGE_BYTES, cached_pages: int = CACHED_PAGES,
                 budget_bytes: Optional[int] = None, check: Optional[Callable[[], None]] = None,
                 sleep: Callable[[float], None] = time.sleep, attempts: int = ATTEMPTS,
                 jitter: Callable[[], float] = random.random):
        if not version_id or version_id == "null":
            raise ValueError("a ranged read needs a version id")
        if page_bytes < 1 or cached_pages < 1 or attempts < 1:
            raise ValueError("the window and the attempts must be positive")
        self._client, self._bucket, self._key, self._version = client, bucket, key, version_id
        self.size = size
        self._etag = etag
        self._page = page_bytes
        self._kept = cached_pages
        self._budget = budget_bytes
        self._check = check
        self._sleep = sleep
        self._attempts = attempts
        self._jitter = jitter
        self._pages: "OrderedDict[int, bytes]" = OrderedDict()
        self.fetched_bytes = 0
        self.requests = 0
        self.retries = 0

    # -- the page source -------------------------------------------------------------------------------------

    def read(self, offset: int, length: int) -> bytes:
        if length <= 0 or offset < 0 or offset >= self.size:
            return b""
        end = min(offset + length, self.size)
        pieces = []
        position = offset
        while position < end:
            number = position // self._page
            data = self._load(number)
            base = number * self._page
            piece = data[position - base:end - base]
            if not piece:
                raise ObjectChanged()  # the page is shorter than the size the head reported
            pieces.append(piece)
            position += len(piece)
        return pieces[0] if len(pieces) == 1 else b"".join(pieces)

    def close(self) -> None:
        self._pages.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    # -- pages -------------------------------------------------------------------------------------------------

    def _load(self, number: int) -> bytes:
        found = self._pages.get(number)
        if found is not None:
            self._pages.move_to_end(number)
            return found
        start = number * self._page
        end = min(start + self._page, self.size)
        if start >= end:
            return b""
        if self._budget is not None and self.fetched_bytes + (end - start) > self._budget:
            raise RangeBudgetExceeded()
        data = self._fetch(start, end)
        self.fetched_bytes += len(data)
        while len(self._pages) >= self._kept:
            self._pages.popitem(last=False)
        self._pages[number] = data
        return data

    def _wait(self, attempt: int) -> None:
        delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** attempt))
        self._sleep(delay * (0.5 + 0.5 * self._jitter()))
        if self._check:
            self._check()

    def _fetch(self, start: int, end: int) -> bytes:
        """The bytes ``[start, end)`` of the pinned version, retrying what is not the data."""
        expected = end - start
        for attempt in range(self._attempts):
            if self._check:
                self._check()
            last = attempt == self._attempts - 1
            self.requests += 1
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=self._key, VersionId=self._version,
                                                   Range=f"bytes={start}-{end - 1}")
            except ClientError as error:
                code, status = _code(error), _status(error)
                if code in _GONE or code in _RANGE_REFUSED:
                    raise ObjectChanged() from None
                if (code in _RETRYABLE or status in (429,) or status >= 500) and not last:
                    self.retries += 1
                    self._wait(attempt)
                    continue
                raise RangeReadError("the ranged read failed") from error
            except (BotoCoreError, OSError) as error:
                if not last:
                    self.retries += 1
                    self._wait(attempt)
                    continue
                raise RangeReadError("the ranged read failed") from error
            self._verify(response, start, end)
            body = response["Body"]
            failure = None
            try:
                data = body.read(expected + 1)
            except Exception as error:  # noqa: BLE001 - a reset or timed-out stream is a read error
                data = None
                failure = error
            finally:
                close = getattr(body, "close", None)
                if close:
                    close()
            if data is not None and len(data) == expected:
                return data
            if last:
                raise RangeReadError("the ranged read returned the wrong number of bytes") \
                    from (failure if data is None else None)
            self.retries += 1
            self._wait(attempt)
        raise RangeReadError("the ranged read failed")  # pragma: no cover - the loop returns or raises

    def _verify(self, response: Any, start: int, end: int) -> None:
        """The answer must come from the pinned version of the object the head described."""
        # The request names the version and the range, so an answer must say which version and which range it is. A
        # missing field (an S3-compatible endpoint that drops it) is not evidence of the pinned object.
        version = response.get("VersionId")
        if version != self._version:
            raise ObjectChanged()
        etag = response.get("ETag")
        if etag is not None:
            if self._etag is None:
                self._etag = etag
            elif etag != self._etag:
                raise ObjectChanged()
        content_range = response.get("ContentRange")
        try:
            span, total = str(content_range).split(" ", 1)[1].split("/", 1)
            first, last = span.split("-", 1)
            ok = int(total) == self.size and int(first) == start and int(last) == end - 1
        except (IndexError, ValueError):
            ok = False
        if not ok:
            raise ObjectChanged()


class RangeFile:
    """The part of a binary file object the MCAP record reader uses (``read``, ``seek``, ``tell``), over a page
    source. ``read`` with no length is refused: a reader never needs the rest of an object in one piece."""

    def __init__(self, source: catalogSqlite.PageSource, size: int):
        self._source, self._size, self._position = source, size, 0

    def read(self, length: int = -1) -> bytes:
        if length is None or length < 0:
            raise ValueError("an unbounded read of a ranged object is refused")
        data = self._source.read(self._position, length)
        self._position += len(data)
        return data

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._position, 2: self._size}.get(whence)
        if base is None:
            raise ValueError("bad whence")
        self._position = max(0, base + offset)
        return self._position

    def tell(self) -> int:
        return self._position

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
