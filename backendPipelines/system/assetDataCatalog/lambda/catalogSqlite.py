# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A bounded, read-only reader of the SQLite 3 file format, for the ROS 2 ``.db3`` bags of the catalog pipeline.

The file is untrusted. This module never imports ``sqlite3`` and never runs SQL: it reads the 100-byte header, walks
table b-trees page by page and decodes records with explicit limits. It supports what a rosbag2 bag needs: rowid
tables (``CREATE TABLE`` with an optional ``INTEGER PRIMARY KEY`` alias), UTF-8 text, and files in rollback-journal or
write-ahead-log mode (only the main file is read: frames that sit in a ``-wal`` file beside it are not seen).
Everything else is refused with ``SqliteUnsupported`` (UTF-16 text, index-organised ``WITHOUT ROWID`` tables, virtual
tables, an unexpected ``sqlite_master`` shape).

Every offset, count and length is checked against the page size, the page count and the bytes left before it is used:
page numbers are bounded by the header's page count, which must fit the file; a page is visited once (a bitmap over
the page count catches cycles and shared pages); b-tree depth, overflow chains, columns, record sizes and the SQL
text of a table are capped by the named constants below; the caller's ``check`` runs every ``CHECK_EVERY_PAGES``
pages for its deadline and memory guard. Errors carry a kind and a fixed message, never file content.

The bytes come through a ``PageSource`` (``read(offset, length)``): a local file for the extractor, ranged reads
with a byte budget for schema inference.
"""

import os
import struct
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

SQLITE_MAGIC = b"SQLite format 3\x00"
HEADER_BYTES = 100
MIN_PAGE_SIZE = 512
MAX_PAGE_SIZE = 65536
# The smallest usable page size (page size less reserved bytes) the format allows.
MIN_USABLE = 480
# The deepest b-tree walked (a b-tree of 24 levels holds more rows than any file can).
BTREE_DEPTH_LIMIT = 24
# The columns of one record, and the bytes of a record header.
RECORD_COLUMNS_LIMIT = 256
RECORD_HEADER_LIMIT = 4096
# The text of one CREATE TABLE statement read, and the columns one statement may declare.
CREATE_SQL_LIMIT = 4096
CREATE_COLUMNS_LIMIT = 64
# Rows read from sqlite_master (a bag has about ten schema objects).
MASTER_ROWS_LIMIT = 256
# The caller's guard runs every this many pages.
CHECK_EVERY_PAGES = 64
# One cell payload (record) read, unless the caller passes its own bound.
DEFAULT_PAYLOAD_LIMIT = 64 * 1024 * 1024

KIND_TRUNCATED = "truncated"
KIND_UNREADABLE = "unreadable"
KIND_UNSUPPORTED = "unsupported"
KIND_EMPTY = "empty"
KIND_LIMIT = "limit"

_BTREE_INTERIOR_TABLE = 0x05
_BTREE_LEAF_TABLE = 0x0D


class SqliteError(Exception):
    """The file cannot be read. ``kind`` is one of the ``KIND_*`` values; the message holds no file content."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class SqliteTruncated(SqliteError):
    def __init__(self, message: str = "the file ends before the data its header describes"):
        super().__init__(KIND_TRUNCATED, message)


class SqliteUnreadable(SqliteError):
    def __init__(self, message: str = "the file is not a readable SQLite database"):
        super().__init__(KIND_UNREADABLE, message)


class SqliteUnsupported(SqliteError):
    def __init__(self, message: str = "the database uses a variant this reader does not support"):
        super().__init__(KIND_UNSUPPORTED, message)


class SqliteLimit(SqliteError):
    """A bound of the reader (a payload, a page budget, the page count) was passed."""

    def __init__(self, message: str = "the database passes a reader bound"):
        super().__init__(KIND_LIMIT, message)


# ---------------------------------------------------------------------------------------------------------------
# Page sources
# ---------------------------------------------------------------------------------------------------------------

class PageSource:
    """``read(offset, length)`` returns exactly ``length`` bytes or fewer when the file ends first."""

    def read(self, offset: int, length: int) -> bytes:
        raise NotImplementedError


class BytesPageSource(PageSource):
    def __init__(self, data: bytes):
        self._data = data

    def read(self, offset: int, length: int) -> bytes:
        return self._data[offset:offset + length]


class FilePageSource(PageSource):
    """A local file, read with ``os.pread`` (no shared file position, no buffering of its own)."""

    def __init__(self, path: str):
        self._descriptor = os.open(path, os.O_RDONLY)

    def read(self, offset: int, length: int) -> bytes:
        return os.pread(self._descriptor, length, offset)

    def close(self):
        if self._descriptor >= 0:
            os.close(self._descriptor)
            self._descriptor = -1

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class RangePageSource(PageSource):
    """Ranged reads through ``fetch(start, end)`` (end exclusive) in aligned read-ahead chunks, a few kept, with a
    budget on the bytes fetched: a database that needs more is refused with ``SqliteLimit``."""

    def __init__(self, fetch: Callable[[int, int], bytes], size: int, chunk_bytes: int, budget_bytes: int,
                 kept_chunks: int = 8):
        self._fetch, self._size = fetch, size
        self._chunk = chunk_bytes
        self._budget = budget_bytes
        self._kept = kept_chunks
        self._chunks: Dict[int, bytes] = {}

    def _load(self, number: int) -> bytes:
        found = self._chunks.get(number)
        if found is not None:
            return found
        start = number * self._chunk
        end = min(start + self._chunk, self._size)
        if start >= end:
            return b""
        if self._budget < end - start:
            raise SqliteLimit("the database needs more bytes than the read budget")
        self._budget -= end - start
        data = self._fetch(start, end)
        if len(self._chunks) >= self._kept:
            self._chunks.pop(next(iter(self._chunks)))
        self._chunks[number] = data
        return data

    def read(self, offset: int, length: int) -> bytes:
        if length <= 0 or offset < 0 or offset >= self._size:
            return b""
        end = min(offset + length, self._size)
        pieces = []
        position = offset
        while position < end:
            number = position // self._chunk
            chunk = self._load(number)
            base = number * self._chunk
            piece = chunk[position - base:end - base]
            if not piece:
                break
            pieces.append(piece)
            position += len(piece)
        return b"".join(pieces)


# ---------------------------------------------------------------------------------------------------------------
# Format helpers
# ---------------------------------------------------------------------------------------------------------------

def read_varint(data: bytes, position: int, end: int) -> Tuple[int, int]:
    """A SQLite varint at ``position``: nine bytes at most, the ninth giving all eight of its bits. Returns the
    value (below 2**64) and the position after it."""
    value = 0
    for index in range(9):
        if position >= end:
            raise SqliteUnreadable("a number runs past the end of its page")
        byte = data[position]
        position += 1
        if index == 8:
            return (value << 8) | byte, position
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, position
    raise SqliteUnreadable()  # pragma: no cover - the loop returns at index 8


def _serial_length(serial: int) -> int:
    if serial < 12:
        return (0, 1, 2, 3, 4, 6, 8, 8, 0, 0)[serial] if serial < 10 else -1
    return (serial - 12) // 2 if serial % 2 == 0 else (serial - 13) // 2


def decode_record(payload: bytes, rowid: Optional[int], alias_index: Optional[int]) -> List[Any]:
    """The column values of one record. Integers are ``int``, floats ``float``, text ``str`` (UTF-8, undecodable
    bytes replaced), blobs ``bytes``, NULL ``None``. A column that is the rowid alias holds the cell's rowid."""
    end = len(payload)
    header_size, position = read_varint(payload, 0, end)
    if header_size < position or header_size > end or header_size > RECORD_HEADER_LIMIT:
        raise SqliteUnreadable("a record header is out of bounds")
    serials: List[int] = []
    while position < header_size:
        serial, position = read_varint(payload, position, header_size)
        if serial in (10, 11):
            raise SqliteUnreadable("a record uses a reserved column type")
        serials.append(serial)
        if len(serials) > RECORD_COLUMNS_LIMIT:
            raise SqliteUnreadable("a record has too many columns")
    values: List[Any] = []
    cursor = header_size
    for index, serial in enumerate(serials):
        length = _serial_length(serial)
        if cursor + length > end:
            raise SqliteUnreadable("a record value runs past the record")
        chunk_end = cursor + length
        if serial == 0:
            value: Any = rowid if index == alias_index else None
        elif serial in (1, 2, 3, 4, 5, 6):
            value = int.from_bytes(payload[cursor:chunk_end], "big", signed=True)
        elif serial == 7:
            value = struct.unpack(">d", payload[cursor:chunk_end])[0]
        elif serial == 8:
            value = 0
        elif serial == 9:
            value = 1
        elif serial % 2 == 0:
            value = bytes(payload[cursor:chunk_end])
        else:
            value = payload[cursor:chunk_end].decode("utf-8", "replace")
        values.append(value)
        cursor = chunk_end
    return values


def _tokens(sql: str) -> List[str]:
    """The tokens of a CREATE TABLE statement: quoted identifiers without their quotes (case kept), punctuation
    alone, words upper-cased only by the caller. Comments are dropped."""
    out: List[str] = []
    position, length = 0, len(sql)
    while position < length:
        char = sql[position]
        if char.isspace():
            position += 1
        elif char == "-" and sql.startswith("--", position):
            newline = sql.find("\n", position)
            position = length if newline < 0 else newline + 1
        elif char == "/" and sql.startswith("/*", position):
            close = sql.find("*/", position + 2)
            if close < 0:
                raise SqliteUnsupported("a table definition has an open comment")
            position = close + 2
        elif char in "\"`[":
            closer = "]" if char == "[" else char
            text, position = _quoted(sql, position + 1, closer)
            out.append("\x00" + text)  # a leading NUL marks a quoted identifier
        elif char == "'":
            _, position = _quoted(sql, position + 1, "'")
            out.append("'")
        elif char.isalnum() or char == "_":
            start = position
            while position < length and (sql[position].isalnum() or sql[position] in "_$"):
                position += 1
            out.append(sql[start:position])
        else:
            out.append(char)
            position += 1
        if len(out) > 4 * CREATE_SQL_LIMIT:
            raise SqliteUnsupported("a table definition is too long")
    return out


def _quoted(sql: str, position: int, closer: str) -> Tuple[str, int]:
    pieces = []
    while True:
        end = sql.find(closer, position)
        if end < 0:
            raise SqliteUnsupported("a table definition has an open quote")
        pieces.append(sql[position:end])
        if closer != "]" and sql.startswith(closer, end + 1):
            pieces.append(closer)
            position = end + 2
            continue
        return "".join(pieces), end + 1


class TableInfo:
    """A table of ``sqlite_master``: its name, root page and column names, and the index of the column that is the
    rowid alias (``INTEGER PRIMARY KEY``), or ``None``."""

    def __init__(self, name: str, root_page: int, sql: str):
        self.name, self.root_page, self.sql = name, root_page, sql
        self.columns: List[str] = []
        self.alias_index: Optional[int] = None

    def index(self, column: str) -> Optional[int]:
        try:
            return self.columns.index(column)
        except ValueError:
            return None


def parse_create_table(sql: str) -> Tuple[List[str], Optional[int]]:
    """Column names (as written, quotes removed) and the rowid alias index of a ``CREATE TABLE`` statement.
    Raises ``SqliteUnsupported`` for a shape it does not understand, ``WITHOUT ROWID`` included."""
    if len(sql) > CREATE_SQL_LIMIT:
        raise SqliteUnsupported("a table definition is too long")
    tokens = _tokens(sql)
    upper = [token.upper() if not token.startswith("\x00") else token for token in tokens]
    if len(upper) < 4 or upper[0] != "CREATE":
        raise SqliteUnsupported("not a plain CREATE TABLE statement")
    position = 1
    while position < len(upper) and upper[position] in ("TEMP", "TEMPORARY", "IF", "NOT", "EXISTS"):
        position += 1
    if position >= len(upper) or upper[position] != "TABLE":
        raise SqliteUnsupported("not a plain CREATE TABLE statement")
    position += 1
    while position < len(upper) and upper[position] in ("IF", "NOT", "EXISTS"):
        position += 1
    # The (possibly schema-qualified) table name, then the column list.
    while position < len(upper) and upper[position] != "(":
        position += 1
    if position >= len(upper):
        raise SqliteUnsupported("a table definition has no column list")
    position += 1
    depth, current, definitions = 1, [], []
    while position < len(upper):
        token = upper[position]
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth == 0:
                break
        if token == "," and depth == 1:
            definitions.append(current)
            current = []
        else:
            current.append((tokens[position], token))
        position += 1
    if depth != 0:
        raise SqliteUnsupported("a table definition has unbalanced brackets")
    if current:
        definitions.append(current)
    tail = [token for token in upper[position + 1:] if token not in (";",)]
    if tail:
        # WITHOUT ROWID, STRICT and other table options. STRICT only restricts types, so it is accepted.
        if [token for token in tail if token not in ("STRICT", ",")]:
            raise SqliteUnsupported("a table option this reader does not support")
    columns: List[str] = []
    alias_index: Optional[int] = None
    for definition in definitions:
        if not definition:
            raise SqliteUnsupported("an empty column definition")
        first_raw, first = definition[0]
        if first in ("PRIMARY", "UNIQUE", "CHECK", "FOREIGN", "CONSTRAINT"):
            continue
        name = first_raw[1:] if first_raw.startswith("\x00") else first_raw
        words = [word for _, word in definition[1:]]
        columns.append(name)
        if len(columns) > CREATE_COLUMNS_LIMIT:
            raise SqliteUnsupported("a table declares too many columns")
        for at in range(len(words) - 2):
            if words[at:at + 3] == ["INTEGER", "PRIMARY", "KEY"]:
                rest = words[at + 3:at + 4]
                if rest != ["DESC"] and alias_index is None:
                    alias_index = len(columns) - 1
                break
    if not columns:
        raise SqliteUnsupported("a table declares no columns")
    return columns, alias_index


# ---------------------------------------------------------------------------------------------------------------
# The database
# ---------------------------------------------------------------------------------------------------------------

class SqliteDatabase:
    """A SQLite 3 file read through ``source``. ``size`` is the file's real size (the source may be a ranged read of
    an object); ``check`` is the caller's guard (deadline and memory), run every ``CHECK_EVERY_PAGES`` pages."""

    def __init__(self, source: PageSource, size: int, check: Optional[Callable[[], None]] = None):
        self._source = source
        self.size = size
        self._check = check
        self._pages_since_check = 0
        if size == 0:
            raise SqliteError(KIND_EMPTY, "the file is empty")
        if size < HEADER_BYTES:
            raise SqliteTruncated("the file is shorter than a SQLite header")
        header = source.read(0, HEADER_BYTES)
        if len(header) < HEADER_BYTES:
            raise SqliteTruncated("the file is shorter than a SQLite header")
        if header[:16] != SQLITE_MAGIC:
            raise SqliteUnreadable("the file is not a SQLite database")
        (page_size,) = struct.unpack_from(">H", header, 16)
        if page_size == 1:
            page_size = 65536
        if page_size < MIN_PAGE_SIZE or page_size > MAX_PAGE_SIZE or page_size & (page_size - 1):
            raise SqliteUnreadable("the page size is not valid")
        reserved = header[20]
        self.page_size = page_size
        self.usable = page_size - reserved
        if self.usable < MIN_USABLE:
            raise SqliteUnreadable("the reserved space leaves too little of a page")
        if header[21] != 64 or header[22] != 32 or header[23] != 32:
            raise SqliteUnreadable("the payload fractions are not those of the format")
        (change_counter,) = struct.unpack_from(">I", header, 24)
        (declared_pages,) = struct.unpack_from(">I", header, 28)
        (valid_for,) = struct.unpack_from(">I", header, 92)
        (encoding,) = struct.unpack_from(">I", header, 56)
        if encoding != 1:
            if encoding in (2, 3):
                raise SqliteUnsupported("the database text is UTF-16")
            raise SqliteUnreadable("the text encoding is not valid")
        if declared_pages and change_counter == valid_for:
            self.page_count = declared_pages
        else:
            self.page_count = size // page_size
        if self.page_count == 0:
            raise SqliteTruncated("the file holds no complete page")
        if self.page_count * page_size > size:
            raise SqliteTruncated()
        self.wal_mode = header[18] == 2 and header[19] == 2
        self._master: Optional[Dict[str, TableInfo]] = None

    # -- pages ------------------------------------------------------------------------------------------------

    def _claim(self, seen: bytearray, number: int):
        """Mark a page as read by the current walk: one bit per page, so a page reached twice (a cycle, or a page two
        parents share) refuses the file, whatever its size."""
        if number < 1 or number > self.page_count:
            raise SqliteUnreadable("a page number is out of range")
        bit = 1 << (number & 7)
        if seen[number >> 3] & bit:
            raise SqliteUnreadable("a page is reached twice")
        seen[number >> 3] |= bit

    def _page(self, number: int) -> bytes:
        if self._check is not None:
            self._pages_since_check += 1
            if self._pages_since_check >= CHECK_EVERY_PAGES:
                self._pages_since_check = 0
                self._check()
        data = self._source.read((number - 1) * self.page_size, self.page_size)
        if len(data) != self.page_size:
            raise SqliteTruncated()
        return data

    def _local_size(self, payload: int) -> int:
        usable = self.usable
        maximum = usable - 35
        if payload <= maximum:
            return payload
        minimum = ((usable - 12) * 32 // 255) - 23
        local = minimum + ((payload - minimum) % (usable - 4))
        return local if local <= maximum else minimum

    def _payload(self, seen: bytearray, page: bytes, position: int, payload_size: int, limit: int) -> bytes:
        """The whole payload of a cell whose payload size starts at ``position`` (after the size and rowid varints):
        the local part, then the overflow chain."""
        if payload_size > limit:
            raise SqliteLimit("a record is larger than its bound")
        local = self._local_size(payload_size)
        end = position + local
        if end > self.usable or end > len(page):
            raise SqliteUnreadable("a cell runs past its page")
        if local == payload_size:
            return page[position:end]
        if end + 4 > len(page):
            raise SqliteUnreadable("a cell runs past its page")
        (next_page,) = struct.unpack_from(">I", page, end)
        parts = [page[position:end]]
        left = payload_size - local
        chain = 0
        chain_limit = (left + self.usable - 5) // (self.usable - 4) + 1
        while left > 0:
            chain += 1
            if chain > chain_limit:
                raise SqliteUnreadable("an overflow chain is longer than its payload")
            self._claim(seen, next_page)
            overflow = self._page(next_page)
            (following,) = struct.unpack_from(">I", overflow, 0)
            take = min(left, self.usable - 4)
            parts.append(overflow[4:4 + take])
            left -= take
            next_page = following
        if next_page != 0:
            raise SqliteUnreadable("an overflow chain does not end with its payload")
        return b"".join(parts)

    def walk(self, root_page: int, payload_limit: int = DEFAULT_PAYLOAD_LIMIT
             ) -> Iterator[Tuple[int, bytes]]:
        """``(rowid, payload)`` of every cell of a table b-tree, in rowid order of the tree. The first page of the
        file holds the 100-byte header before its b-tree header."""
        seen = bytearray((self.page_count + 8) // 8)
        stack: List[Tuple[int, int]] = [(root_page, 1)]
        while stack:
            number, depth = stack.pop()
            if depth > BTREE_DEPTH_LIMIT:
                raise SqliteUnreadable("a b-tree is deeper than its bound")
            self._claim(seen, number)
            page = self._page(number)
            base = HEADER_BYTES if number == 1 else 0
            flag = page[base]
            (cells,) = struct.unpack_from(">H", page, base + 3)
            if flag == _BTREE_LEAF_TABLE:
                header_end = base + 8
            elif flag == _BTREE_INTERIOR_TABLE:
                header_end = base + 12
            elif flag in (0x02, 0x0A):
                raise SqliteUnsupported("a table b-tree reaches an index page")
            else:
                raise SqliteUnreadable("a b-tree page has an unknown type")
            if header_end + 2 * cells > self.usable:
                raise SqliteUnreadable("a page holds more cells than it can")
            pointers = struct.unpack_from(">%dH" % cells, page, header_end) if cells else ()
            if flag == _BTREE_INTERIOR_TABLE:
                (right,) = struct.unpack_from(">I", page, base + 8)
                children = [right]
                for pointer in reversed(pointers):
                    if pointer < header_end or pointer + 4 > self.usable:
                        raise SqliteUnreadable("a cell pointer is out of bounds")
                    (child,) = struct.unpack_from(">I", page, pointer)
                    children.append(child)
                # ``children`` runs from the right-most child to the first; the stack pops the first child next.
                for child in children:
                    stack.append((child, depth + 1))
                continue
            for pointer in pointers:
                if pointer < header_end or pointer >= self.usable:
                    raise SqliteUnreadable("a cell pointer is out of bounds")
                size, position = read_varint(page, pointer, self.usable)
                rowid, position = read_varint(page, position, self.usable)
                yield rowid, self._payload(seen, page, position, size, payload_limit)

    # -- schema -----------------------------------------------------------------------------------------------

    def tables(self) -> Dict[str, TableInfo]:
        """The tables of ``sqlite_master`` by name. A table whose statement is not understood is left out of the
        result's usable set by raising only when the caller asks for it (``table``)."""
        if self._master is not None:
            return self._master
        found: Dict[str, Tuple[int, str]] = {}
        for count, (_rowid, payload) in enumerate(self.walk(1)):
            if count >= MASTER_ROWS_LIMIT:
                raise SqliteLimit("sqlite_master has more rows than its bound")
            values = decode_record(payload, None, None)
            if len(values) < 5:
                raise SqliteUnsupported("sqlite_master does not have its five columns")
            kind, name, _table, root, sql = values[:5]
            if kind != "table":
                continue
            if not isinstance(name, str) or not isinstance(root, int) or isinstance(root, bool):
                raise SqliteUnsupported("sqlite_master has an unexpected shape")
            found[name] = (root, sql if isinstance(sql, str) else "")
        infos: Dict[str, TableInfo] = {}
        for name, (root, sql) in found.items():
            if root < 2 or root > self.page_count:
                if root == 0:
                    continue  # a virtual table has no b-tree
                raise SqliteUnreadable("a table's root page is out of range")
            infos[name] = TableInfo(name, root, sql)
        self._master = infos
        return infos

    def table(self, name: str) -> Optional[TableInfo]:
        """The table ``name`` with its columns parsed, or ``None`` when the database has no such table."""
        info = self.tables().get(name)
        if info is None:
            return None
        if not info.columns:
            columns, alias = parse_create_table(info.sql)
            info.columns, info.alias_index = columns, alias
        return info

    def rows(self, info: TableInfo, payload_limit: int = DEFAULT_PAYLOAD_LIMIT
             ) -> Iterator[Tuple[int, List[Any]]]:
        """``(rowid, values)`` of every row of a table, in the order of its b-tree."""
        for rowid, payload in self.walk(info.root_page, payload_limit):
            values = decode_record(payload, rowid, info.alias_index)
            if len(values) < len(info.columns):
                values.extend([None] * (len(info.columns) - len(values)))
            yield rowid, values
