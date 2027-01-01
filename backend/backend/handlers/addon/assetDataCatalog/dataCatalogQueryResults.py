# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog query results and resolution of result rows to file identities.

This module holds the pure parts: Athena rows to JSON values, the paging arithmetic, the response budget and the
mapping of a result row to ``{databaseId, assetId, relativeFileKey, versionId}``. It makes exactly one Athena call
(``read_results_page``, through the client the caller passes, which is the service's deadline-gated one) and no
authorization decision: who may see which row is decided by the caller, through the page filter of
``dataCatalogAuthzScope`` (``authorize_page``), which the service runs on every page.

What a page is. One request reads ONE ``GetQueryResults`` call, so its cost is bounded whatever the page size. A
page therefore ends at the end of an Athena page (the response then carries the next Athena token), at the end of a
chunk (the next token moves to the next chunk), or early at the response ceiling (the next token resumes inside the
Athena page, ``s`` rows in). A page may be shorter than the page size; a client keeps reading until ``NextToken``
is null.

The paging token (``models.addon.assetDataCatalog.PagingToken``) holds the query id, the chunk, Athena's own token
and a skip count. It is not signed, and does not need to be: the query record is found by the caller's own id and
creator before the token is read, so the token cannot name another user's or another query's results; the chunk
and the skip count only choose a place among rows the caller may already read, and every page re-runs the scope
check; Athena's token is only valid for the execution id the RECORD names, so a forged one gets Athena's
refusal, which is the same ``Invalid paging token`` answer as any malformed token.
"""

import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from botocore.exceptions import BotoCoreError, ClientError

from common import assetLocations
from common.catalogPaths import asset_root_key, canonical_relative_key
from common.responseBudget import fits, wire_bytes
from common.unallowedFileExtensions import has_unallowed_file_extension
from customLogging.logger import safeLogger
from models.addon.assetDataCatalog import (
    INVALID_PAGING_TOKEN_MESSAGE,
    MAX_WARNINGS,
    DataCatalogQueryBodyError,
    PagingToken,
    encode_paging_token,
)

from .dataCatalogAuthzScope import QUARANTINE_EXCLUDED_WARNING
from .dataCatalogKeys import is_canonical_relative_key
from .dataCatalogQueryCompiler import MAX_CELL_CHARS, UNION_ASSET_NAME_COLUMN as ASSET_NAME_COLUMN

logger = safeLogger(service_name="DataCatalogQueryResults")

# --------------------------------------------------------------------------------------------------------------
# Constants (response budget, 15.1 Athena contract)
# --------------------------------------------------------------------------------------------------------------

# A page is built while it stays under this many WIRE bytes (the body counted as the Lambda proxy sends it) and is
# checked once more, whole, against the wire ceiling: both sit under API Gateway's 6 MB limit.
RESULTS_RESPONSE_BYTE_CEILING = 5 * 1024 * 1024
RESULTS_WIRE_CEILING = 5632 * 1024
# The most one request asks Athena for, estimated from the columns before the call.
RESULTS_FETCH_BUDGET_BYTES = 16 * 1024 * 1024
MAX_SAFE_INTEGER = 2**53 - 1
# The form in which Athena returns "$path" for a table whose Location is written raw (probes, 2026-12-11:
# the key comes back raw, spaces, plus signs, accents and hash signs included). No percent-decoding is applied.
IN_PLACE_PATH_ENCODING = "raw"
RESULTS_NOT_READY_MESSAGE = "Query results are available only after the query succeeds"
RESOLVE_NOT_FILES_MESSAGE = "Only a files-mode query can be resolved"

MAX_ATHENA_PAGE_ROWS = 1000
WARNING_TRUNCATED_CELLS = "truncated:cells"
WARNING_TRUNCATED_ROWS = "truncated:rows"
# Warnings kept from the query record: they describe the scope or the order of the whole result.
_STORED_WARNINGS = frozenset({"truncated:assets", "order:perChunk", QUARANTINE_EXCLUDED_WARNING})
_STORED_WARNING_PREFIXES = ("approximate:",)

_INTEGER_TYPES = frozenset({"bigint", "integer", "int", "smallint", "tinyint"})
_FLOAT_TYPES = frozenset({"double", "real", "float"})
_TIMESTAMP = re.compile(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}(?:\.\d+)?)\Z")
# ASCII digits only, and no longer than any integer Athena returns (a bigint is at most 20 characters): a longer
# text is kept as text, so ``int()`` never meets Python's 4,300-digit limit or a Unicode digit.
_INTEGER_TEXT = re.compile(r"-?[0-9]{1,40}\Z")

# Estimated bytes one cell of a type adds to a fetched row (used only to size ``MaxResults``).
_NARROW_CELL_BYTES = 40
_WIDE_CELL_BYTES = MAX_CELL_CHARS * 3
_NARROW_TYPES = _INTEGER_TYPES | _FLOAT_TYPES | frozenset({"boolean", "date", "timestamp"})
_HIDDEN_CELL_BYTES = 1024 * 3


class ResultsUnavailable(Exception):
    """The results of a finished query can no longer be read (expired from the results bucket, or Athena no longer
    knows the execution). The service answers it as an unknown query."""


# --------------------------------------------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------------------------------------------

def convert_value(text: Optional[str], athena_type: str) -> Any:
    """One Athena cell as a JSON value. A cell Athena returned without ``VarCharValue`` (NULL) is ``None``.

    Integers beyond 2^53 - 1 in magnitude stay strings, because a JSON number loses them in a browser; a double
    that is not finite stays the string Athena wrote (JSON has no NaN); decimals stay strings (no rounding);
    timestamps without a zone become ISO 8601 UTC; every other type, the nested ones included, is the text Athena
    returned. A value that does not parse as its type is returned as the text, never an error."""
    if text is None:
        return None
    kind = (athena_type or "").strip().lower()
    base = kind.split("(", 1)[0].strip()
    if base in _INTEGER_TYPES:
        if _INTEGER_TEXT.match(text) is None:
            return text
        try:
            number = int(text)
        except ValueError:
            return text
        return number if abs(number) <= MAX_SAFE_INTEGER else text
    if base in _FLOAT_TYPES:
        try:
            number = float(text)
        except ValueError:
            return text
        return number if number == number and number not in (float("inf"), float("-inf")) else text
    if base == "boolean":
        lowered = text.lower()
        return True if lowered == "true" else False if lowered == "false" else text
    if kind == "timestamp":
        matched = _TIMESTAMP.match(text)
        return f"{matched.group(1)}T{matched.group(2)}Z" if matched else text
    return text


def _cell_texts(row: Dict[str, Any]) -> List[Optional[str]]:
    return [cell.get("VarCharValue") if isinstance(cell, dict) else None for cell in (row.get("Data") or [])]


def strip_header_row(rows: Sequence[Dict[str, Any]], aliases: Sequence[str]) -> List[Dict[str, Any]]:
    """The first row of a chunk's first page is Athena's header. It is dropped only when its cells are exactly the
    generated aliases (so a data row that happens to be first is never lost)."""
    rows = list(rows)
    if rows and _cell_texts(rows[0]) == list(aliases):
        return rows[1:]
    return rows


# --------------------------------------------------------------------------------------------------------------
# Reading a page
# --------------------------------------------------------------------------------------------------------------

@dataclass
class ResultsPage:
    """The rows one Athena call yielded for a page (every cell, the hidden ones included, converted and cut) and
    where the next page starts. ``resume_at(n)`` is the token that continues after the first ``n`` rows of this page
    when the response had to end early; ``next_token`` is the one that continues after all of them."""
    rows: List[List[Any]]
    next_token: Optional[PagingToken]
    warnings: List[str]
    query_id: str = ""
    chunk: int = 0
    athena_token: Optional[str] = None
    skip: int = 0
    cell_types: List[str] = field(default_factory=list)
    # Rows (indexes into ``rows``) with a cell cut at ``MAX_CELL_CHARS``: the resolve route never resolves such a row, because a cut
    # path or key names another file.
    cut_rows: frozenset = frozenset()

    def resume_at(self, consumed: int) -> PagingToken:
        return PagingToken(1, self.query_id, self.chunk, self.athena_token, self.skip + consumed)


def estimated_row_bytes(record: Dict[str, Any]) -> int:
    total = 64
    for column in record.get("columns") or []:
        kind = str((column or {}).get("type") or "").strip().lower().split("(", 1)[0]
        total += _NARROW_CELL_BYTES if kind in _NARROW_TYPES else _WIDE_CELL_BYTES
    visible = len(record.get("columns") or [])
    total += max(0, len(record.get("aliases") or []) - visible) * _HIDDEN_CELL_BYTES
    return total


def max_results_for(record: Dict[str, Any], wanted: int) -> int:
    """``MaxResults`` of the call: what the page needs, at most 1,000, and at most what keeps the rows fetched by
    this request inside ``RESULTS_FETCH_BUDGET_BYTES`` at the columns' estimated width."""
    affordable = max(1, RESULTS_FETCH_BUDGET_BYTES // estimated_row_bytes(record))
    return max(1, min(MAX_ATHENA_PAGE_ROWS, wanted, affordable))


def _error_code(error: BaseException) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", ""))
    return type(error).__name__


def _results_exist(athena: Any, execution_id: str) -> bool:
    """Whether the execution's results can still be read at all. An error other than Athena's refusal propagates."""
    try:
        athena.get_query_results(QueryExecutionId=execution_id, MaxResults=1)
        return True
    except (ClientError, BotoCoreError) as error:
        if _error_code(error) == "InvalidRequestException":
            return False
        raise


# A read that did not answer in time, or that Athena failed on its side, is repeated ONCE with the same token and half
# the rows: ``GetQueryResults`` is a read, so the repeat is safe, and a page that is too wide to come back inside the
# client's read timeout comes back smaller instead of failing on every try. The service's deadline gate refuses the
# repeat when the request's budget is spent (then the caller gets a 503 as before), so the worst case of a request
# does not change.
_RETRYABLE_CODES = frozenset({"InternalServerException", "InternalFailure", "ServiceUnavailable"})


def _retryable(error: BaseException) -> bool:
    if isinstance(error, ClientError):
        return _error_code(error) in _RETRYABLE_CODES
    return isinstance(error, BotoCoreError)


def _get_results(athena: Any, request: Dict[str, Any], least_rows: int) -> Dict[str, Any]:
    try:
        return athena.get_query_results(**request)
    except (ClientError, BotoCoreError) as error:
        if not _retryable(error):
            raise
        logger.warning("A results read failed and is repeated once", extra={"errorType": _error_code(error)})
        # Never below the rows the skip count has to step over, or the repeat would return rows already served.
        repeat = dict(request, MaxResults=max(least_rows, request["MaxResults"] // 2))
        return athena.get_query_results(**repeat)


def read_results_page(athena: Any, record: Dict[str, Any], token: Optional[PagingToken], page_size: int
                      ) -> ResultsPage:
    """One page of a finished query's results. Makes one ``GetQueryResults`` call."""
    query_id = str(record["queryId"])
    execution_ids = [str(item) for item in (record.get("athenaQueryExecutionIds") or [])]
    if not execution_ids:
        return ResultsPage([], None, [], query_id)
    chunk = token.c if token is not None else 0
    athena_token = token.t if token is not None else None
    skip = token.s if token is not None else 0
    if not 0 <= chunk < len(execution_ids):
        raise DataCatalogQueryBodyError(INVALID_PAGING_TOKEN_MESSAGE)
    header_rows = 1 if athena_token is None else 0
    request: Dict[str, Any] = {
        "QueryExecutionId": execution_ids[chunk],
        "MaxResults": max_results_for(record, skip + page_size + header_rows),
    }
    if athena_token is not None:
        request["NextToken"] = athena_token
    try:
        response = _get_results(athena, request, skip + header_rows + 1)
    except (ClientError, BotoCoreError) as error:
        if _error_code(error) == "InvalidRequestException":
            # Athena gives one answer for a token that is not the execution's own and for results that expired
            # from the results bucket. Without a token only the second is possible; with one, a single read of the
            # first row tells them apart (one more call, on this rare path only).
            if athena_token is not None and _results_exist(athena, execution_ids[chunk]):
                raise DataCatalogQueryBodyError(INVALID_PAGING_TOKEN_MESSAGE) from None
            raise ResultsUnavailable() from None
        raise
    result_set = response.get("ResultSet") or {}
    raw_rows = list(result_set.get("Rows") or [])
    types = [str((info or {}).get("Type") or "") for info in
             ((result_set.get("ResultSetMetadata") or {}).get("ColumnInfo") or [])]
    aliases = [str(item) for item in (record.get("aliases") or [])]
    data_rows = strip_header_row(raw_rows, aliases) if athena_token is None else raw_rows
    after_skip = data_rows[skip:]
    taken = after_skip[:page_size]
    leftover = len(after_skip) > page_size
    athena_next = response.get("NextToken")
    if leftover:
        following: Optional[PagingToken] = PagingToken(1, query_id, chunk, athena_token, skip + len(taken))
    elif athena_next:
        following = PagingToken(1, query_id, chunk, str(athena_next), 0)
    elif chunk + 1 < len(execution_ids):
        following = PagingToken(1, query_id, chunk + 1, None, 0)
    else:
        following = None
    if not types:  # no metadata: the stored types of the visible columns, text for the rest
        types = [str((column or {}).get("type") or "") for column in (record.get("columns") or [])]
    rows: List[List[Any]] = []
    cut_rows = set()
    for raw in taken:
        cells = _cell_texts(raw)
        converted: List[Any] = []
        for index, text in enumerate(cells):
            value = convert_value(text, types[index] if index < len(types) else "")
            if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
                value = value[:MAX_CELL_CHARS]
                cut_rows.add(len(rows))
            converted.append(value)
        rows.append(converted)
    return ResultsPage(rows, following, [WARNING_TRUNCATED_CELLS] if cut_rows else [], query_id, chunk,
                       athena_token, skip, types, frozenset(cut_rows))


# --------------------------------------------------------------------------------------------------------------
# The results route response
# --------------------------------------------------------------------------------------------------------------

# A page filter answers, for each row of the page, whether the caller may see it NOW, and whether any row was
# dropped by a check other than quarantine, and whether any was dropped because its asset is quarantined.
PostFilter = Callable[[List[List[Any]]], Tuple[List[bool], bool, bool]]


def visible_count(record: Dict[str, Any]) -> int:
    return len(record.get("columns") or [])


def _merge_warnings(*groups: Iterable[str]) -> List[str]:
    merged: List[str] = []
    for group in groups:
        for warning in group:
            if warning not in merged:
                merged.append(warning)
    return merged[:MAX_WARNINGS]


def stored_warnings(record: Dict[str, Any]) -> List[str]:
    return [str(item) for item in (record.get("warnings") or [])
            if item in _STORED_WARNINGS or str(item).startswith(_STORED_WARNING_PREFIXES)]


def query_truncated(record: Dict[str, Any]) -> bool:
    """True when a chunk's output reached the query's LIMIT. A record whose row counts are not known (Athena had
    not published them) is reported as truncated: a client must not read an unknown as complete."""
    counts = record.get("chunkOutputRows")
    if not isinstance(counts, (list, tuple)):
        return True
    limit = record.get("limit")
    try:
        return any(int(count) >= int(limit) for count in counts)
    except (TypeError, ValueError):
        return True


def _envelope(columns: List[Dict[str, Any]], warnings: List[str], next_token: Optional[str],
              truncated: bool) -> Dict[str, Any]:
    return {"columns": columns, "rows": [], "NextToken": next_token, "truncated": truncated, "warnings": warnings}


def _fit_rows(envelope: Dict[str, Any], candidates: List[Tuple[int, Any]]
              ) -> Tuple[List[Tuple[int, Any]], Optional[int]]:
    """The candidates, in order, that fit the response ceiling beside the envelope, and the index (a raw row
    index) of the first one left out, if any. At least one candidate is always kept, so a page makes progress."""
    used = wire_bytes(envelope) + 64  # the token a cut page carries is longer than a null
    kept: List[Tuple[int, Any]] = []
    for index, item in candidates:
        size = wire_bytes(item)
        if kept and used + size > RESULTS_RESPONSE_BYTE_CEILING:
            return kept, index
        used += size
        kept.append((index, item))
    return kept, None


def _final_wire_check(envelope: Dict[str, Any], kept: List[Tuple[int, Any]], key: str, resume: Callable[[int], str]
                      ) -> Tuple[List[Tuple[int, Any]], Optional[int]]:
    """The authoritative measure of the whole body. Rows are removed from the end until it fits the wire ceiling;
    the first removed row's index is returned so the token can resume there."""
    cut_at: Optional[int] = None
    while len(kept) > 1:
        body = dict(envelope)
        body[key] = [item for _, item in kept]
        if cut_at is not None:
            body["NextToken"] = resume(cut_at)
        if fits(body, RESULTS_WIRE_CEILING):
            return kept, cut_at
        drop = max(1, len(kept) // 10)
        cut_at = kept[-drop][0]
        kept = kept[:-drop]
    return kept, cut_at


def results_response(record: Dict[str, Any], page: ResultsPage, *, post_filter: Optional[PostFilter] = None,
                     asset_names: Optional[Callable[[List[str]], Dict[str, str]]] = None) -> Dict[str, Any]:
    """The results route body for a page: logical column names, hidden columns stripped, rows the caller may see now, ended
    early when the response would pass the ceiling."""
    visible = visible_count(record)
    columns = [{"name": str(column["name"]), "type": str(column["type"])} for column in (record.get("columns") or [])]
    warnings = list(page.warnings)
    keep = [True] * len(page.rows)
    if post_filter is not None and page.rows:
        keep, dropped, quarantined = post_filter(page.rows)
        if dropped:
            warnings.append(WARNING_TRUNCATED_ROWS)
        if quarantined:
            warnings.append(QUARANTINE_EXCLUDED_WARNING)
    warnings = _merge_warnings(stored_warnings(record), warnings)
    candidates = [(index, row[:visible]) for index, row in enumerate(page.rows) if keep[index]]
    if record.get("assetNameColumn") and asset_names is not None:
        # A query across assets: each kept row gains the name of its asset, read now for the rows the filter kept.
        columns.append({"name": ASSET_NAME_COLUMN, "type": "string"})
        owners = {index: row_asset(record, page.rows[index])[1] for index, _row in candidates}
        names = asset_names([owner for owner in owners.values() if owner]) if owners else {}
        candidates = [(index, list(row) + [names.get(owners[index])]) for index, row in candidates]
    envelope = _envelope(columns, warnings, None, query_truncated(record))
    kept, cut_at = _fit_rows(envelope, candidates)

    def resume(index: int) -> str:
        return encode_paging_token(page.resume_at(index))

    kept, final_cut = _final_wire_check(envelope, kept, "rows", resume)
    cut_at = final_cut if final_cut is not None else cut_at
    next_token = resume(cut_at) if cut_at is not None else (
        encode_paging_token(page.next_token) if page.next_token is not None else None)
    envelope["rows"] = [row for _, row in kept]
    envelope["NextToken"] = next_token
    return envelope


# --------------------------------------------------------------------------------------------------------------
# Resolution to file identities
# --------------------------------------------------------------------------------------------------------------

def path_to_key(path: str, bucket_name: str, encoding: Optional[str] = None) -> Optional[str]:
    """The object key of an Athena ``"$path"`` value, or ``None`` when the path is not in the asset's bucket. The
    ``raw`` form (what Athena returns for a raw Location, as probed) is the key as it stands; the
    ``percentEncoded`` form is decoded with ``unquote``, never ``unquote_plus``, so a ``+`` stays a plus."""
    if not isinstance(path, str):
        return None
    encoding = encoding or IN_PLACE_PATH_ENCODING
    prefix = f"s3://{bucket_name}/"
    if not path.startswith(prefix):
        return None
    key = path[len(prefix):]
    return urllib.parse.unquote(key) if encoding == "percentEncoded" else key


def _cell_at(row: List[Any], aliases: Sequence[str], alias: str) -> Any:
    try:
        index = list(aliases).index(alias)
    except ValueError:
        return None
    return row[index] if index < len(row) else None


def row_asset(record: Dict[str, Any], row: List[Any]) -> Tuple[Optional[str], Optional[str]]:
    """The ``(databaseId, assetId)`` a row of a ROWS or FILES query belongs to: the hidden projection of a database
    scope, else the record's own asset."""
    aliases = record.get("aliases") or []
    hidden = record.get("hidden") or {}
    if record.get("assetId") is None:
        database_alias, asset_alias = hidden.get("databaseId"), hidden.get("assetId")
        if not database_alias or not asset_alias:
            return None, None
        database_id, asset_id = _cell_at(row, aliases, database_alias), _cell_at(row, aliases, asset_alias)
        return (database_id if isinstance(database_id, str) else None,
                asset_id if isinstance(asset_id, str) else None)
    return record.get("databaseId"), record.get("assetId")


def resolve_in_place_path(path: Any, asset_row: Dict[str, Any], registration: Dict[str, Any],
                          nested: Any = None) -> Optional[str]:
    """The asset-relative path of a ``"$path"`` value of an in-place table, or ``None`` when the asset cannot name it:
    not a string, a cell that may have been cut, outside the asset's bucket or folder, held by a nested asset, or
    not canonical (an empty, ``.`` or ``..`` segment, a trailing slash). The resolve route resolves with this and the results route keeps a row of
    an in-place files query only when it returns a path, so the two routes answer for the same files."""
    if not isinstance(path, str) or len(path) >= MAX_CELL_CHARS:
        return None
    object_key = path_to_key(path, registration["bucketName"])
    if object_key is None:
        return None
    if nested is not None and nested.holder(object_key) is not None:
        return None
    key = canonical_relative_key(asset_row, object_key, registration)
    return key if isinstance(key, str) and is_canonical_relative_key(key) else None


def _held_by_nested(nested: Any, asset_row: Optional[Dict[str, Any]], registration: Optional[Dict[str, Any]],
                    relative_key: str) -> bool:
    """Whether the object an asset-relative path names is held by a location nested in the asset. Without the asset
    row or its registration the path cannot be placed, and it counts as held (closed)."""
    if asset_row is None or registration is None:
        return True
    object_key = assetLocations.object_key_for_path(asset_root_key(asset_row, registration), relative_key)
    return object_key is None or nested.holder(object_key) is not None


def resolve_rows(record: Dict[str, Any], page: ResultsPage, keep: Sequence[bool],
                 asset_rows: Dict[Tuple[str, str], Optional[Dict[str, Any]]],
                 registration_by_asset: Dict[Tuple[str, str], Dict[str, Any]],
                 nested: Any = None) -> List[Tuple[int, Dict[str, Any]]]:
    """``(row index, identity)`` for each row of the page that resolves to a file, in order and distinct. A row that
    does not resolve (outside the asset's location, an empty segment or a dot segment in the path, a missing cell,
    an asset that is not the record's, a cell that was cut at 2,048 characters, a file a nested asset holds) is left
    out and never guessed. ``nested`` is the asset's ``NestedLocations``: a path in a table that reads files in place
    is the outer asset's only when no asset nested in it holds the key, the rule the download route applies, and the
    file is left out without a trace in the answer, as a missing one is."""
    aliases = record.get("aliases") or []
    hidden = record.get("hidden") or {}
    seen = set()
    resolved: List[Tuple[int, Dict[str, Any]]] = []
    for index, row in enumerate(page.rows):
        if not keep[index] or index in page.cut_rows:
            continue
        row_db, row_asset_id = row_asset(record, row)
        if not row_db or not row_asset_id:
            continue
        version: Optional[str] = None
        key: Optional[str]
        if "c0" in aliases:  # file_index: the identity is in the row
            cells = (_cell_at(row, aliases, "c0"), _cell_at(row, aliases, "c1"))
            if cells != (row_db, row_asset_id):
                continue
            key = _cell_at(row, aliases, "c2")
            raw_version = _cell_at(row, aliases, "c3")
            version = raw_version if isinstance(raw_version, str) and raw_version else None
        elif "c2" in aliases:  # another extract table: the ids are the record's
            key = _cell_at(row, aliases, "c2")
            raw_version = _cell_at(row, aliases, "c3")
            version = raw_version if isinstance(raw_version, str) and raw_version else None
        elif hidden.get("path"):  # inPlace and catalog tables: the object's path
            registration = registration_by_asset.get((row_db, row_asset_id))
            asset_row = asset_rows.get((row_db, row_asset_id))
            path = _cell_at(row, aliases, hidden["path"])
            if registration is None or asset_row is None:
                continue
            key = resolve_in_place_path(path, asset_row, registration, nested)
        else:
            continue
        if not isinstance(key, str) or not is_canonical_relative_key(key):
            continue
        if has_unallowed_file_extension(key):
            continue  # a file the download routes refuse by extension is not named to a caller either
        if nested is not None and record.get("assetId") is not None and _held_by_nested(
                nested, asset_rows.get((row_db, row_asset_id)), registration_by_asset.get((row_db, row_asset_id)),
                key):
            continue  # a stale row naming a file an asset nested in this one now holds
        identity = (row_db, row_asset_id, key, version)
        if identity in seen:
            continue
        seen.add(identity)
        resolved.append((index, {"databaseId": row_db, "assetId": row_asset_id, "relativeFileKey": key,
                                 "versionId": version}))
    return resolved


def resolve_page(record: Dict[str, Any], page: ResultsPage, asset_rows: Dict[Tuple[str, str], Any],
                 registration_by_asset: Dict[Tuple[str, str], Dict[str, Any]],
                 keep: Optional[Sequence[bool]] = None, nested: Any = None) -> List[Dict[str, Any]]:
    """The distinct file identities of a page, in order."""
    mask = list(keep) if keep is not None else [True] * len(page.rows)
    return [item for _, item in resolve_rows(record, page, mask, asset_rows, registration_by_asset, nested)]


def resolve_response(record: Dict[str, Any], page: ResultsPage, resolved: List[Tuple[int, Dict[str, Any]]]
                     ) -> Dict[str, Any]:
    """The resolve route body: the identities that fit the response ceiling, and the token that continues after them."""
    envelope: Dict[str, Any] = {"files": [], "NextToken": None}
    kept, cut_at = _fit_rows(envelope, list(resolved))

    def resume(index: int) -> str:
        return encode_paging_token(page.resume_at(index))

    kept, final_cut = _final_wire_check(envelope, kept, "files", resume)
    cut_at = final_cut if final_cut is not None else cut_at
    envelope["files"] = [item for _, item in kept]
    envelope["NextToken"] = resume(cut_at) if cut_at is not None else (
        encode_paging_token(page.next_token) if page.next_token is not None else None)
    return envelope


def in_place_path_mask(record: Dict[str, Any], rows: Sequence[List[Any]], asset_row: Dict[str, Any],
                       registration: Optional[Dict[str, Any]], nested: Any = None) -> List[bool]:
    """For the rows of an in-place FILES query over one asset: whether the asset can name each row's file
    (``resolve_in_place_path``). The rows of such a query hold no visible cell, so the row count is all the results route returns,
    and a count that included paths the asset does not own (a table registered over another asset's folder, a
    nested asset's files) would tell how many objects that folder holds. A row the asset cannot name is dropped. With
    no registration (a bucket that is not connected) no row is named. Rows of a query with no path column are all
    kept."""
    aliases = record.get("aliases") or []
    path_alias = (record.get("hidden") or {}).get("path")
    if not path_alias:
        return [True] * len(rows)
    if registration is None:
        return [False] * len(rows)
    return [resolve_in_place_path(_cell_at(row, aliases, path_alias), asset_row, registration, nested) is not None
            for row in rows]
