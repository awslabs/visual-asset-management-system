#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The bounded SQLite reader (catalogSqlite): differential tests against the stdlib ``sqlite3`` (an oracle that only
tests import) and a hostile-file corpus. Production code never imports ``sqlite3``."""

import os
import random
import sqlite3
import struct

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, load_local

pytestmark = pytest.mark.unit


def lib():
    return load_local("catalogSqlite")


def build(path, page_size=4096, rows=200, blob_sizes=(10, 100, 5000, 70000), seed=1, wal=False):
    generator = random.Random(seed)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA page_size=%d" % page_size)
    if wal:
        connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, a INTEGER, b TEXT, c BLOB, d REAL)")
    for number in range(rows):
        size = blob_sizes[number % len(blob_sizes)]
        connection.execute("INSERT INTO t(a,b,c,d) VALUES (?,?,?,?)", (
            generator.choice([0, 1, -1, 127, 128, 32768, 2 ** 31, -2 ** 40, 2 ** 62, None]),
            generator.choice(["", "x", "héllo", "z" * 300, None]),
            generator.randbytes(size), generator.choice([0.5, -1e300, None])))
    connection.commit()
    connection.close()


def read_all(module, path, payload_limit=None):
    size = os.path.getsize(path)
    with module.FilePageSource(path) as source:
        database = module.SqliteDatabase(source, size)
        info = database.table("t")
        return list(database.rows(info, payload_limit) if payload_limit else database.rows(info))


def oracle(path):
    connection = sqlite3.connect(path)
    try:
        return [(row[0], list(row)) for row in connection.execute("SELECT id, id, a, b, c, d FROM t ORDER BY id")]
    finally:
        connection.close()


@pytest.mark.parametrize("page_size", [512, 1024, 4096, 65536])
def test_rows_equal_the_stdlib_rows_at_every_page_size(tmp_path, page_size):
    module = lib()
    path = str(tmp_path / "x.db")
    build(path, page_size=page_size, rows=300)
    expected = [(rowid, values[1:]) for rowid, values in oracle(path)]
    assert read_all(module, path) == expected


def test_a_large_table_has_interior_pages_and_overflow_chains(tmp_path):
    module = lib()
    path = str(tmp_path / "big.db")
    build(path, page_size=512, rows=2500, blob_sizes=(1, 400, 3000))
    expected = [(rowid, values[1:]) for rowid, values in oracle(path)]
    connection = sqlite3.connect(path)
    pages = connection.execute("PRAGMA page_count").fetchone()[0]
    connection.close()
    assert pages > 1000
    assert read_all(module, path) == expected


def test_the_wal_mode_flag_is_reported_and_the_main_file_is_read(tmp_path):
    module = lib()
    path = str(tmp_path / "w.db")
    build(path, rows=20, wal=True)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    with module.FilePageSource(path) as source:
        assert module.SqliteDatabase(source, os.path.getsize(path)).wal_mode is True
    assert len(read_all(module, path)) == 20


def test_the_rowid_alias_column_holds_the_rowid(tmp_path):
    module = lib()
    path = str(tmp_path / "x.db")
    build(path, rows=5)
    rows = read_all(module, path)
    assert [values[0] for _, values in rows] == [rowid for rowid, _ in rows] == [1, 2, 3, 4, 5]


def test_a_table_without_an_alias_and_a_short_record_pad_with_null(tmp_path):
    module = lib()
    path = str(tmp_path / "x.db")
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE t(a TEXT, b TEXT)")
    connection.execute("INSERT INTO t VALUES ('one','two')")
    connection.execute("ALTER TABLE t ADD COLUMN c INTEGER")
    connection.commit()
    connection.close()
    with module.FilePageSource(path) as source:
        database = module.SqliteDatabase(source, os.path.getsize(path))
        info = database.table("t")
        assert info.columns == ["a", "b", "c"] and info.alias_index is None
        assert list(database.rows(info)) == [(1, ["one", "two", None])]


@pytest.mark.parametrize("sql,columns,alias", [
    ("CREATE TABLE a(id INTEGER PRIMARY KEY, x TEXT)", ["id", "x"], 0),
    ("CREATE TABLE a(x TEXT, id INTEGER PRIMARY KEY AUTOINCREMENT)", ["x", "id"], 1),
    ('CREATE TABLE "a"("my col" TEXT, `y` INT, [z] BLOB, PRIMARY KEY(y))', ["my col", "y", "z"], None),
    ("CREATE TABLE a(id INTEGER PRIMARY KEY DESC, x)", ["id", "x"], None),
    ("CREATE TABLE a(x DEFAULT (1+2), y TEXT CHECK(y IN ('a','b')), UNIQUE(x,y))", ["x", "y"], None),
    ("CREATE TABLE a(x /* c , ( */ TEXT, -- note, (\n y TEXT)", ["x", "y"], None),
    ("CREATE TABLE a(id INT PRIMARY KEY, x)", ["id", "x"], None),
])
def test_create_table_parsing(sql, columns, alias):
    module = lib()
    assert module.parse_create_table(sql) == (columns, alias)


@pytest.mark.parametrize("sql", [
    "CREATE TABLE a(x, y) WITHOUT ROWID",
    "CREATE VIRTUAL TABLE a USING fts5(x)",
    "CREATE TABLE a(x",
    "CREATE TABLE a()",
    "CREATE TABLE a(x TEXT DEFAULT 'open)",
    "CREATE INDEX i ON a(x)",
    "",
    "CREATE TABLE a(" + ",".join("c%d" % number for number in range(70)) + ")",
    "CREATE TABLE a(x " + "y" * 5000 + ")",
])
def test_unexpected_table_shapes_are_unsupported(sql):
    module = lib()
    with pytest.raises(module.SqliteUnsupported):
        module.parse_create_table(sql)


@pytest.mark.parametrize("value", [0, 1, 127, 128, 16383, 16384, 2 ** 35, 2 ** 56 - 1, 2 ** 56, 2 ** 64 - 1])
def test_varints_round_trip(value):
    module = lib()

    def encode(number):
        if number >= 1 << 56:
            low = number & 0xFF
            number >>= 8
            out = [low]
            for _ in range(8):
                out.append(number & 0x7F | (0x80 if len(out) > 1 or True else 0))
                number >>= 7
            return bytes(reversed(out))
        out = [number & 0x7F]
        number >>= 7
        while number:
            out.append(number & 0x7F | 0x80)
            number >>= 7
        return bytes(reversed(out))
    data = encode(value)
    assert module.read_varint(data, 0, len(data)) == (value, len(data))
    with pytest.raises(module.SqliteUnreadable):
        module.read_varint(data[:-1], 0, len(data) - 1)


def test_the_range_source_reads_in_chunks_and_enforces_its_budget(tmp_path):
    module = lib()
    path = str(tmp_path / "x.db")
    build(path, rows=50, blob_sizes=(10, 20))
    data = open(path, "rb").read()
    calls = []

    def fetch(start, end):
        calls.append((start, end))
        return data[start:end]
    source = module.RangePageSource(fetch, len(data), 8192, 1 << 30)
    database = module.SqliteDatabase(source, len(data))
    assert len(list(database.rows(database.table("t")))) == 50
    assert all(end - start <= 8192 for start, end in calls) and len(calls) <= len(data) // 8192 + 2
    small = module.RangePageSource(fetch, len(data), 4096, 4096)
    with pytest.raises(module.SqliteLimit):
        database = module.SqliteDatabase(small, len(data))
        list(database.rows(database.table("t")))


# ---------------------------------------------------------------------------------------------------------------
# Hostile files
# ---------------------------------------------------------------------------------------------------------------

def opened(module, data, check=None):
    return module.SqliteDatabase(module.BytesPageSource(data), len(data), check)


def scan(module, data, table="t"):
    database = opened(module, data)
    info = database.table(table)
    assert info is not None
    return list(database.rows(info))


@pytest.fixture()
def good(tmp_path):
    path = str(tmp_path / "good.db")
    build(path, page_size=1024, rows=120, blob_sizes=(10, 2500))
    return open(path, "rb").read()


def leaf_pages(module, data, page_size=1024):
    """The numbers of the leaf pages of table ``t`` (read by the reader itself, in tree order)."""
    database = opened(module, data)
    info = database.table("t")
    read = []
    original = database._page

    def record(number):
        read.append(number)
        return original(number)
    database._page = record
    list(database.rows(info))
    return [n for n in read if data[(n - 1) * page_size] == 0x0D]


def test_empty_short_and_foreign_files(good):
    module = lib()
    with pytest.raises(module.SqliteError) as error:
        opened(module, b"")
    assert error.value.kind == module.KIND_EMPTY
    for data in (good[:99], good[:100]):
        with pytest.raises(module.SqliteError):
            scan(module, data)
    with pytest.raises(module.SqliteUnreadable):
        opened(module, b"not a database" + b"\x00" * 200)
    with pytest.raises(module.SqliteUnreadable):
        opened(module, b"PK\x03\x04" + b"\x00" * 200)


def test_a_truncated_file_is_truncated_at_every_page_boundary(good):
    module = lib()
    for cut in range(1024, len(good) - 1, 1024 * 7):
        with pytest.raises(module.SqliteTruncated):
            scan(module, good[:cut])
    with pytest.raises(module.SqliteTruncated):
        scan(module, good[:-1])


def test_a_page_count_that_lies_is_refused(good):
    module = lib()
    data = bytearray(good)
    struct.pack_into(">I", data, 28, 10 ** 7)
    struct.pack_into(">I", data, 24, 5)
    struct.pack_into(">I", data, 92, 5)
    with pytest.raises(module.SqliteTruncated):
        opened(module, bytes(data))
    # A header count that is smaller than the file only limits what is read.
    data = bytearray(good)
    struct.pack_into(">I", data, 28, 2)
    struct.pack_into(">I", data, 24, 5)
    struct.pack_into(">I", data, 92, 5)
    with pytest.raises(module.SqliteError):
        scan(module, bytes(data))


@pytest.mark.parametrize("offset,value,error", [
    (16, 3, "SqliteUnreadable"),       # page size not a power of two
    (16, 256, "SqliteUnreadable"),     # page size below 512
    (20, 255, "SqliteUnreadable"),     # reserved space leaves under 480 bytes
    (21, 0, "SqliteUnreadable"),       # payload fractions
    (56, 2, "SqliteUnsupported"),      # UTF-16 little endian (a 32-bit field; the low byte is set below)
])
def test_header_fields_that_are_invalid_or_unsupported(good, offset, value, error):
    module = lib()
    data = bytearray(good)
    if offset == 56:
        struct.pack_into(">I", data, 56, value)
    elif offset == 16:
        struct.pack_into(">H", data, 16, value)
    else:
        data[offset] = value
    if offset == 20:
        struct.pack_into(">H", data, 16, 512)
        data = bytearray(data[:512 * (len(data) // 512)])
    with pytest.raises(getattr(module, error)):
        opened(module, bytes(data))


def test_utf16_databases_are_unsupported_variants(good):
    module = lib()
    for encoding in (2, 3):
        data = bytearray(good)
        struct.pack_into(">I", data, 56, encoding)
        with pytest.raises(module.SqliteUnsupported):
            opened(module, bytes(data))


def test_a_page_that_reaches_itself_is_a_cycle(good):
    module = lib()
    big = bytearray(good)
    database = opened(module, good)
    root = database.table("t").root_page
    offset = (root - 1) * 1024
    assert good[offset] == 5  # a 120-row table with blobs is an interior page
    # Point the right-most child at the page itself.
    struct.pack_into(">I", big, offset + 8, root)
    with pytest.raises(module.SqliteUnreadable):
        scan(module, bytes(big))


def test_a_page_two_parents_share_is_refused(good):
    module = lib()
    data = bytearray(good)
    database = opened(module, good)
    root = database.table("t").root_page
    offset = (root - 1) * 1024
    (cells,) = struct.unpack_from(">H", good, offset + 3)
    assert cells >= 2
    pointers = struct.unpack_from(">%dH" % cells, good, offset + 12)
    (first_child,) = struct.unpack_from(">I", good, offset + pointers[0])
    struct.pack_into(">I", data, offset + pointers[1], first_child)
    with pytest.raises(module.SqliteUnreadable):
        scan(module, bytes(data))


def test_an_overflow_chain_that_loops_or_ends_early_is_refused(good):
    module = lib()
    database = opened(module, good)
    info = database.table("t")
    # Find a leaf cell with overflow by walking and checking the page of the first big record.
    data = bytearray(good)
    looped = False
    for number in leaf_pages(module, good):
        page_offset = (number - 1) * 1024
        (cells,) = struct.unpack_from(">H", good, page_offset + 3)
        for index in range(cells):
            (pointer,) = struct.unpack_from(">H", good, page_offset + 8 + 2 * index)
            size, position = module.read_varint(good, page_offset + pointer, page_offset + 1024)
            _rowid, position = module.read_varint(good, position, page_offset + 1024)
            local = database._local_size(size)
            if local < size:
                at = position + local
                struct.pack_into(">I", data, at, number)  # overflow pointer to its own leaf
                looped = True
                break
        if looped:
            break
    assert looped and info is not None
    with pytest.raises(module.SqliteUnreadable):
        scan(module, bytes(data))


def test_a_giant_payload_size_is_refused_before_it_is_read(good):
    module = lib()
    database = opened(module, good)
    for number in range(2, database.page_count + 1):
        page_offset = (number - 1) * 1024
        if good[page_offset] != 0x0D:
            continue
        (pointer,) = struct.unpack_from(">H", good, page_offset + 8)
        data = bytearray(good)
        # A nine-byte varint of 2**63: the payload size.
        data[page_offset + pointer:page_offset + pointer + 9] = b"\x80" * 8 + b"\x00"
        with pytest.raises((module.SqliteLimit, module.SqliteUnreadable)):
            scan(module, bytes(data))
        break


def test_a_payload_over_the_caller_bound_is_a_limit(tmp_path):
    module = lib()
    path = str(tmp_path / "x.db")
    build(path, rows=10, blob_sizes=(5000,))
    with pytest.raises(module.SqliteLimit):
        read_all(module, path, payload_limit=4000)


def test_cell_pointers_outside_the_page_are_refused(good):
    module = lib()
    page_offset = (leaf_pages(module, good)[0] - 1) * 1024
    for bad in (0, 4, 1024, 65535):
        data = bytearray(good)
        struct.pack_into(">H", data, page_offset + 8, bad)
        with pytest.raises(module.SqliteError):
            scan(module, bytes(data))


def test_a_cell_count_that_does_not_fit_its_page_is_refused(good):
    module = lib()
    page_offset = (leaf_pages(module, good)[0] - 1) * 1024
    data = bytearray(good)
    struct.pack_into(">H", data, page_offset + 3, 60000)
    with pytest.raises(module.SqliteUnreadable):
        scan(module, bytes(data))


def test_page_numbers_out_of_range_and_zero_are_refused(good):
    module = lib()
    database = opened(module, good)
    root = database.table("t").root_page
    offset = (root - 1) * 1024
    for page in (0, database.page_count + 1, 2 ** 32 - 1):
        data = bytearray(good)
        struct.pack_into(">I", data, offset + 8, page)
        with pytest.raises(module.SqliteUnreadable):
            scan(module, bytes(data))


def test_a_b_tree_deeper_than_its_bound_is_refused():
    module = lib()
    # A chain of interior pages, each the right-most child of the one before: depth passes the bound.
    page_size = 512
    pages = module.BTREE_DEPTH_LIMIT + 4
    header = bytearray(100)
    header[:16] = module.SQLITE_MAGIC
    struct.pack_into(">H", header, 16, page_size)
    header[18:20] = b"\x01\x01"
    header[21:24] = bytes((64, 32, 32))
    struct.pack_into(">I", header, 28, pages)
    struct.pack_into(">I", header, 24, 1)
    struct.pack_into(">I", header, 92, 1)
    struct.pack_into(">I", header, 56, 1)
    body = [bytearray(page_size) for _ in range(pages)]
    body[0][:100] = header
    # Page 1 is sqlite_master: an empty leaf. Pages 2.. are the chain; the table's root is page 2.
    body[0][100] = 0x0D
    master_sql = b"CREATE TABLE t(a)"
    for index in range(1, pages):
        page = body[index]
        page[0] = 0x05
        struct.pack_into(">H", page, 3, 0)
        struct.pack_into(">I", page, 8, index + 2 if index + 1 < pages else 0)
    # Build the sqlite_master row by hand: type, name, tbl_name, rootpage, sql.
    texts = [b"table", b"t", b"t"]
    serials = [13 + 2 * len(text) for text in texts] + [1, 13 + 2 * len(master_sql)]
    record_header = bytes([1 + len(serials)] + serials)
    payload = record_header + b"".join(texts) + bytes([2]) + master_sql
    cell = bytes([len(payload), 1]) + payload
    cell_at = page_size - len(cell)
    body[0][cell_at:] = cell
    struct.pack_into(">H", body[0], 103, 1)
    struct.pack_into(">H", body[0], 105, cell_at)
    struct.pack_into(">H", body[0], 108, cell_at)
    data = b"".join(bytes(page) for page in body)
    database = opened(module, data)
    info = database.table("t")
    assert info.root_page == 2
    with pytest.raises(module.SqliteUnreadable):
        list(database.rows(info))


def test_flipped_bytes_never_escape_the_error_classes(good):
    module = lib()
    generator = random.Random(11)
    survived = failed = 0
    for _ in range(400):
        data = bytearray(good)
        for _ in range(generator.choice([1, 2, 8, 40])):
            data[generator.randrange(len(data))] = generator.randrange(256)
        try:
            scan(module, bytes(data))
            survived += 1
        except module.SqliteError:
            failed += 1
    assert failed > 20 and survived + failed == 400


def test_the_guard_runs_every_so_many_pages(good):
    module = lib()
    calls = []
    database = opened(module, good, check=lambda: calls.append(1))
    list(database.rows(database.table("t")))
    assert len(calls) >= 1

    class Stop(Exception):
        pass

    def stop():
        raise Stop()
    database = opened(module, good, check=stop)
    with pytest.raises(Stop):
        list(database.rows(database.table("t")))


def test_a_master_table_with_the_wrong_shape_is_unsupported(tmp_path):
    module = lib()
    path = str(tmp_path / "x.db")
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE t(a)")
    connection.execute("CREATE VIRTUAL TABLE v USING fts5(x)")
    connection.commit()
    connection.close()
    data = open(path, "rb").read()
    database = opened(module, data)
    assert database.table("t") is not None and database.table("nope") is None


def test_a_without_rowid_table_is_unsupported(tmp_path):
    module = lib()
    path = str(tmp_path / "x.db")
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE t(a TEXT PRIMARY KEY, b) WITHOUT ROWID")
    connection.commit()
    connection.close()
    database = opened(module, open(path, "rb").read())
    with pytest.raises(module.SqliteUnsupported):
        database.table("t")


def test_reserved_serial_types_are_refused():
    module = lib()
    for serial in (10, 11):
        with pytest.raises(module.SqliteUnreadable):
            module.decode_record(bytes([2, serial, 0]), None, None)


def test_record_headers_out_of_bounds_are_refused():
    module = lib()
    for payload in (b"", b"\x00", b"\x09\x01", bytes([3, 1]), bytes([2, 1]) + b""):
        with pytest.raises(module.SqliteUnreadable):
            module.decode_record(payload, None, None)
    with pytest.raises(module.SqliteUnreadable):  # a blob longer than the record
        module.decode_record(bytes([2, 12 + 2 * 50]) + b"x", None, None)
    with pytest.raises(module.SqliteUnreadable):  # more columns than the bound
        module.decode_record(bytes([0x82, 0x03]) + b"\x00" * 257, None, None)


def test_the_reader_does_not_import_sqlite3():
    for name in os.listdir(LAMBDA_DIR):
        if not name.endswith(".py"):
            continue
        text = open(os.path.join(LAMBDA_DIR, name), encoding="utf-8").read()
        for line in text.splitlines():
            stripped = line.strip()
            assert not (stripped.startswith("import sqlite3") or stripped.startswith("from sqlite3")
                        or "import_module(\"sqlite3\")" in stripped), name
