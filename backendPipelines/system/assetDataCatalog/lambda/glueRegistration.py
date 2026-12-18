#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""AWS Glue registration of an asset's tables and its ``file_index`` partition (spec 7.6 steps 1 and 2).

Every function takes the Glue client and the add-on database's name; none builds a client. A Glue name is derived
here from a validated asset key and a validated table name and from nothing else: no file name, key or schema text
becomes a Glue name. No user description or other free text is written to Glue (AD-03): the table input carries
names, types, a Location and the SerDe's own parameters.

Locations are the raw ``s3://`` form (S0a, ``catalogLayout.LOCATION_ENCODING``): a percent-encoded Location is
taken literally by Athena and reads as an empty table.

Glue errors are mapped to the failures the commit decides on: ``GlueTableQuotaExceeded`` (the table is reported
``failed``), ``GlueCatalogAccessDenied`` (a catalog-encrypted account the role cannot use), ``GuardFailed`` (a
stale ``VersionId``: ``ConcurrentModificationException``) and ``GluePartitionError`` (a non-empty ``Errors`` list
of a batch partition call).
"""

import re
from typing import Any, Dict, Iterable, List, Optional

from botocore.exceptions import ClientError

import catalogExtract
import catalogLayout
from dataCatalogGlueTypes import HiveTypeError, parse_hive_type
from fileIndex import FILE_INDEX_COLUMNS

SERDE_PARQUET = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
SERDE_OPEN_CSV = "org.apache.hadoop.hive.serde2.OpenCSVSerde"
SERDE_HIVE_JSON = "org.apache.hive.hcatalog.data.JsonSerDe"
PARQUET_INPUT_FORMAT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
PARQUET_OUTPUT_FORMAT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"
TEXT_INPUT_FORMAT = "org.apache.hadoop.mapred.TextInputFormat"
TEXT_OUTPUT_FORMAT = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

FILE_INDEX_TABLE = catalogLayout.FILE_INDEX_TABLE
TABLE_TYPE = "EXTERNAL_TABLE"
# The keys of a Glue ``Table`` the ``TableInput`` of ``UpdateTable`` accepts.
TABLE_INPUT_KEYS = ("Name", "Description", "Owner", "LastAccessTime", "LastAnalyzedTime", "Retention",
                    "StorageDescriptor", "PartitionKeys", "ViewOriginalText", "ViewExpandedText", "TableType",
                    "Parameters", "TargetTable", "ViewDefinition")

_ASSET_KEY = re.compile(r"^[0-9a-f]{32}$")
_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_COLUMN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_PARTITION_VALUE = re.compile(r"^[0-9a-f]{32}$")


class GlueRegistrationError(Exception):
    """Base of the errors below. ``code`` is the Glue error code and ``operation`` the API operation (both safe to
    log: neither names a table, a key or a value)."""

    def __init__(self, code: str = "", operation: str = ""):
        super().__init__(code)
        self.code, self.operation = code, operation


class GuardFailed(GlueRegistrationError):
    """A stale ``VersionId`` (``ConcurrentModificationException``): the commit re-reads and tries again."""


class GlueTableQuotaExceeded(GlueRegistrationError):
    """``ResourceNumberLimitExceededException``: the table is reported ``failed``, the other tables commit."""


class GlueTableRejected(GlueRegistrationError):
    """``InvalidInputException``: Glue refused this table's input. The table is reported ``failed``, the other tables
    commit (like a quota refusal)."""


class GlueCatalogAccessDenied(GlueRegistrationError):
    """``AccessDeniedException``: the role cannot use this account's Glue Data Catalog."""


class GluePartitionError(GlueRegistrationError):
    """A batch partition call answered a non-empty ``Errors`` list. ``codes`` holds the Glue error codes only."""

    def __init__(self, codes: Iterable[str], operation: str = ""):
        self.codes = sorted(set(codes))
        super().__init__(",".join(self.codes), operation)


class GlueTableInputInvalid(ValueError):
    """A table declaration cannot be registered (a name or type that fails the Glue rules). Never echoes a value."""

    code, operation = "GlueTableInputInvalid", "build_table_input"


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _mapped(error: ClientError) -> Exception:
    code = _code(error)
    operation = getattr(error, "operation_name", "") or ""
    for name, kind in (("ResourceNumberLimitExceededException", GlueTableQuotaExceeded),
                       ("AccessDeniedException", GlueCatalogAccessDenied),
                       ("InvalidInputException", GlueTableRejected),
                       ("ConcurrentModificationException", GuardFailed)):
        if code == name:
            return kind(code, operation)
    return error


def error_fields(error: BaseException) -> Dict[str, str]:
    """The loggable fields of a Glue failure: the error type, the Glue error code and the operation. Never a table
    name, a key, a Location or a message (a message can name the resource)."""
    fields = {"errorType": type(error).__name__}
    if isinstance(error, GluePartitionError):
        fields.update(errorCode=",".join(error.codes), operation=error.operation)
    elif isinstance(error, GlueRegistrationError):
        fields.update(errorCode=getattr(error, "code", ""), operation=getattr(error, "operation", ""))
    elif isinstance(error, ClientError):
        fields.update(errorCode=_code(error), operation=getattr(error, "operation_name", "") or "")
    return fields


def glue_table_name(asset_key: str, table: str) -> str:
    """``a_{asset_key}_{table}``. Both parts are validated: a Glue name is never built from other text."""
    if not isinstance(asset_key, str) or not _ASSET_KEY.fullmatch(asset_key):
        raise GlueTableInputInvalid("the asset key is not 32 hex characters")
    if not isinstance(table, str) or not _TABLE_NAME.fullmatch(table):
        raise GlueTableInputInvalid("the table name is not a valid table name")
    return f"a_{asset_key}_{table}"


def _columns(decl: Dict[str, Any]) -> List[Dict[str, str]]:
    pairs = (catalogExtract.table_columns(decl) if decl.get("source") == "extract"
             else [(c["name"], c["type"]) for c in decl.get("columns") or []])
    columns = []
    for name, kind in pairs:
        try:
            parse_hive_type(kind)
        except HiveTypeError:
            raise GlueTableInputInvalid("a column type is not a supported Hive type") from None
        if not isinstance(name, str) or not _COLUMN_NAME.fullmatch(name):
            raise GlueTableInputInvalid("a column name is not a valid name")
        columns.append({"Name": name, "Type": kind})
    if not columns:
        raise GlueTableInputInvalid("a table needs at least one column")
    return columns


def _csv_parameters(options: Dict[str, Any]) -> Dict[str, str]:
    return {"separatorChar": options.get("separatorChar", ","), "quoteChar": options.get("quoteChar", '"'),
            "escapeChar": options.get("escapeChar", "\\")}


def check_serde_parameters(table_input: Dict[str, Any]) -> None:
    """Raise ``GlueTableInputInvalid`` unless every SerDe parameter is one printable character (the CSV separator,
    quote and escape) and the header count is ``"1"`` (review L4)."""
    descriptor = table_input.get("StorageDescriptor") or {}
    for value in ((descriptor.get("SerdeInfo") or {}).get("Parameters") or {}).values():
        if not isinstance(value, str) or len(value) != 1 or not value.isprintable():
            raise GlueTableInputInvalid("a SerDe parameter is not one printable character")
    header = (table_input.get("Parameters") or {}).get("skip.header.line.count")
    if header not in (None, "1"):
        raise GlueTableInputInvalid("the header line count is not 1")


def build_table_input(name: str, table_decl: Dict[str, Any], location: str) -> Dict[str, Any]:
    """The Glue ``TableInput`` of one declared table. An ``extract`` table is Parquet whatever its source format
    (the extractor writes Parquet parts); an ``inPlace`` table reads its declared format; a ``catalog`` table is
    Parquet. ``name`` is the Glue name from ``glue_table_name``."""
    source, kind = table_decl.get("source"), table_decl.get("format")
    parameters: Dict[str, str] = {}
    if source in ("extract", "catalog") or kind == "parquet":
        serde, serde_parameters = SERDE_PARQUET, {}
        input_format, output_format, classification = PARQUET_INPUT_FORMAT, PARQUET_OUTPUT_FORMAT, "parquet"
    elif kind == "csv":
        options = table_decl.get("csv") or {}
        serde, serde_parameters = SERDE_OPEN_CSV, _csv_parameters(options)
        input_format, output_format, classification = TEXT_INPUT_FORMAT, TEXT_OUTPUT_FORMAT, "csv"
        if options.get("header", True):
            parameters["skip.header.line.count"] = "1"
    elif kind == "jsonl":
        serde, serde_parameters = SERDE_HIVE_JSON, {}
        input_format, output_format, classification = TEXT_INPUT_FORMAT, TEXT_OUTPUT_FORMAT, "json"
    else:
        raise GlueTableInputInvalid("the table format cannot be registered")
    parameters["classification"] = classification
    serde_info: Dict[str, Any] = {"SerializationLibrary": serde}
    if serde_parameters:
        serde_info["Parameters"] = serde_parameters
    return {"Name": name, "TableType": TABLE_TYPE, "Parameters": parameters,
            "StorageDescriptor": {"Columns": _columns(table_decl), "Location": location, "InputFormat": input_format,
                                  "OutputFormat": output_format, "SerdeInfo": serde_info}}


def _get_table(glue: Any, database_name: str, table_name: str) -> Optional[Dict[str, Any]]:
    try:
        return glue.get_table(DatabaseName=database_name, Name=table_name)["Table"]
    except ClientError as error:
        if _code(error) == "EntityNotFoundException":
            return None
        raise _mapped(error)


def table_exists(glue: Any, database_name: str, table_name: str) -> bool:
    """Whether Glue holds the table now (``GetTable``). A stored ``TABLE#`` row is not proof: a table deleted out of
    band, or a database deleted with the add-on (spec 11.4), leaves the row behind (live smoke E, D6)."""
    return _get_table(glue, database_name, table_name) is not None


def register_table(glue: Any, database_name: str, table_input: Dict[str, Any], exists: Optional[bool] = None) -> None:
    """``CreateTable``, or ``UpdateTable`` (``SkipArchive``, the ``VersionId`` just read) for a table that exists.
    ``exists`` is the caller's knowledge (a ``TABLE#`` row): ``True`` goes straight to the update, ``None`` and
    ``False`` try the create first and fall back to the update on ``AlreadyExistsException``."""
    if exists is not True:
        try:
            glue.create_table(DatabaseName=database_name, TableInput=table_input)
            return
        except ClientError as error:
            if _code(error) != "AlreadyExistsException":
                raise _mapped(error)
    current = _get_table(glue, database_name, table_input["Name"])
    if current is None:
        try:
            glue.create_table(DatabaseName=database_name, TableInput=table_input)
            return
        except ClientError as error:
            raise _mapped(error)
    try:
        glue.update_table(DatabaseName=database_name, TableInput=table_input, SkipArchive=True,
                          VersionId=str(current.get("VersionId", "")))
    except ClientError as error:
        raise _mapped(error)


def swap_table_location(glue: Any, database_name: str, table_name: str, location: str,
                        version_id: Optional[str] = None) -> Dict[str, Any]:
    """Point an existing table at ``location`` (``UpdateTable``, ``SkipArchive``), keeping every other part of its
    definition. ``version_id`` is the version the caller read; without one the table is read first. Returns the
    ``TableInput`` sent. Raises ``GuardFailed`` for a stale version and ``GlueTableInputInvalid`` when the table is
    gone."""
    current = _get_table(glue, database_name, table_name)
    if current is None:
        raise GlueTableInputInvalid("the table to point at a location does not exist")
    table_input = {key: current[key] for key in TABLE_INPUT_KEYS if key in current}
    descriptor = dict(table_input.get("StorageDescriptor") or {})
    descriptor["Location"] = location
    table_input["StorageDescriptor"] = descriptor
    try:
        glue.update_table(DatabaseName=database_name, TableInput=table_input, SkipArchive=True,
                          VersionId=str(version_id if version_id is not None else current.get("VersionId", "")))
    except ClientError as error:
        raise _mapped(error)
    return table_input


def _partition_values(db_key: str, asset_key: str) -> List[str]:
    for value in (db_key, asset_key):
        if not isinstance(value, str) or not _PARTITION_VALUE.fullmatch(value):
            raise GlueTableInputInvalid("a partition value is not 32 hex characters")
    return [db_key, asset_key]


def _partition_input(values: List[str], location: str) -> Dict[str, Any]:
    return {"Values": values, "StorageDescriptor": {
        "Columns": [{"Name": name, "Type": kind} for name, kind in FILE_INDEX_COLUMNS], "Location": location,
        "InputFormat": PARQUET_INPUT_FORMAT, "OutputFormat": PARQUET_OUTPUT_FORMAT,
        "SerdeInfo": {"SerializationLibrary": SERDE_PARQUET}}}


def _error_codes(errors: Iterable[Dict[str, Any]]) -> List[str]:
    return [(entry.get("ErrorDetail") or {}).get("ErrorCode", "Unknown") for entry in errors or []]


def swap_file_index_partition(glue: Any, database_name: str, db_key: str, asset_key: str, location: str,
                              exists: Optional[bool] = None) -> None:
    """The asset's ``file_index`` partition at ``location`` (values ``[db_key, asset_key]``, an explicit
    Location): ``BatchCreatePartition`` when new, ``BatchUpdatePartition`` otherwise. The per-partition ``Errors``
    are checked (AF29): an ``AlreadyExistsException`` of the create (and an ``EntityNotFoundException`` of the update)
    switches to the other call once; any other error raises ``GluePartitionError``."""
    values = _partition_values(db_key, asset_key)
    partition = _partition_input(values, location)

    def create():
        try:
            return glue.batch_create_partition(DatabaseName=database_name, TableName=FILE_INDEX_TABLE,
                                               PartitionInputList=[partition]).get("Errors") or []
        except ClientError as error:
            raise _mapped(error)

    def update():
        try:
            return glue.batch_update_partition(
                DatabaseName=database_name, TableName=FILE_INDEX_TABLE,
                Entries=[{"PartitionValueList": values, "PartitionInput": partition}]).get("Errors") or []
        except ClientError as error:
            raise _mapped(error)

    first, other, switch = (update, create, "EntityNotFoundException") if exists else (
        create, update, "AlreadyExistsException")
    errors = first()
    if errors and set(_error_codes(errors)) == {switch}:
        errors = other()
    if errors:
        raise GluePartitionError(_error_codes(errors), "BatchUpdatePartition" if exists else "BatchCreatePartition")


def delete_table(glue: Any, database_name: str, table_name: str) -> None:
    """``DeleteTable``; a table that is already gone is not an error (R25)."""
    try:
        glue.delete_table(DatabaseName=database_name, Name=table_name)
    except ClientError as error:
        if _code(error) == "EntityNotFoundException":
            return None
        raise _mapped(error)


def delete_partition(glue: Any, database_name: str, db_key: str, asset_key: str) -> None:
    """Delete the asset's ``file_index`` partition; one that is already gone is not an error."""
    values = _partition_values(db_key, asset_key)
    try:
        errors = glue.batch_delete_partition(DatabaseName=database_name, TableName=FILE_INDEX_TABLE,
                                             PartitionsToDelete=[{"Values": values}]).get("Errors") or []
    except ClientError as error:
        if _code(error) == "EntityNotFoundException":
            return None
        raise _mapped(error)
    codes = [code for code in _error_codes(errors) if code != "EntityNotFoundException"]
    if codes:
        raise GluePartitionError(codes, "BatchDeletePartition")


def delete_asset_registration(glue: Any, database_name: str, db_key: str, asset_key: str,
                              table_names: Iterable[str]) -> None:
    """Delete the asset's per-asset tables (``table_names`` are logical names) and its ``file_index`` partition.
    Idempotent."""
    for table in table_names:
        delete_table(glue, database_name, glue_table_name(asset_key, table))
    delete_partition(glue, database_name, db_key, asset_key)
