# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ROS 2 bags stored as SQLite (``.db3``, the rosbag2 ``sqlite3`` storage) for the catalog pipeline.

A bag file holds the tables ``topics`` (id, name, type, serialization_format), ``messages`` (id, topic_id, timestamp,
data) and, in schema version 4 and later, ``message_definitions``; ``schema`` names the schema version and, in newer
files, the ROS distro. This module reads them with ``catalogSqlite`` (a bounded reader that never runs SQL) and
decides which message definition each topic gets, in this order:

1. the bag's own ``message_definitions`` row with encoding ``ros2msg``;
2. the producer's sidecar definitions file beside the bag (``ros2-message-definitions.txt``), when the caller passes
   its text (slice 2);
3. the definitions shipped with the pipeline (``ros2Definitions/<distro>.json``): the bag's ``ros_distro`` picks the
   file when it names a shipped distro, and a type whose text is identical in every shipped distro resolves without
   a hint;
4. none: the topic gets an envelope-only table (its ``payload_bytes`` and time columns), as an MCAP topic whose
   definition does not parse.

A topic whose ``serialization_format`` is not ``cdr``, or whose in-file definition is not ``ros2msg`` text, is
envelope-only. Per-message zstd compression (``--compression-mode message``) is detected by the zstd frame magic of
each message: plain CDR starts with a zero byte, so the two cannot be mistaken for each other.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import catalogSqlite as sqlite

# Topic rows and definition rows read from one file, and the bytes of one definition and of all of them. Equal to the
# MCAP bounds of catalogInference.
TOPIC_ROWS_LIMIT = 4096
DEFINITION_ROWS_LIMIT = 4096
DEFINITION_BYTES_LIMIT = 1024 * 1024
DEFINITION_TOTAL_LIMIT = 8 * 1024 * 1024
# A message and its decompressed form (equal to the MCAP record bound).
MESSAGE_BYTES_LIMIT = 64 * 1024 * 1024
# A topic name, type name and the text of the schema table are text from the file: bounded before use.
TEXT_LIMIT = 4096

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
DEFINITIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ros2Definitions")
SHIPPED_DISTROS = ("humble", "jazzy")
SIDECAR_NAME = "ros2-message-definitions.txt"


class Db3Unsupported(sqlite.SqliteUnsupported):
    """A SQLite file that is not a rosbag2 bag this reader supports (a table or column is missing)."""


@dataclass
class Db3Topic:
    id: int
    name: str
    type: str
    serialization_format: str


def _text(value, limit: int = TEXT_LIMIT) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise sqlite.SqliteUnreadable("a text value is not a bounded string")
    return value


class Db3Bag:
    """One ``.db3`` file. ``topics`` and ``definitions`` are read when the bag is opened; ``messages`` streams."""

    def __init__(self, source: sqlite.PageSource, size: int, check: Optional[Callable[[], None]] = None):
        self.database = sqlite.SqliteDatabase(source, size, check)
        self.wal_mode = self.database.wal_mode
        topics = self.database.table("topics")
        messages = self.database.table("messages")
        if topics is None or messages is None:
            raise Db3Unsupported("the database has no topics or messages table")
        self._messages_info = messages
        self._message_columns = [messages.index(name) for name in ("topic_id", "timestamp", "data")]
        if None in self._message_columns:
            raise Db3Unsupported("the messages table does not have its columns")
        columns = [topics.index(name) for name in ("id", "name", "type", "serialization_format")]
        if None in columns:
            raise Db3Unsupported("the topics table does not have its columns")
        self.topics: List[Db3Topic] = []
        for count, (rowid, values) in enumerate(self.database.rows(topics, TEXT_LIMIT * 8)):
            if count >= TOPIC_ROWS_LIMIT:
                raise sqlite.SqliteLimit("the bag has more topics than its bound")
            identifier = values[columns[0]]
            identifier = rowid if identifier is None else identifier
            if not isinstance(identifier, int):
                raise sqlite.SqliteUnreadable("a topic id is not an integer")
            self.topics.append(Db3Topic(identifier, _text(values[columns[1]]), _text(values[columns[2]]),
                                        _text(values[columns[3]])))
        self.schema_version, self.ros_distro = self._schema()
        self.definitions: Dict[str, Tuple[str, bytes]] = self._definitions()

    def _schema(self) -> Tuple[Optional[int], Optional[str]]:
        info = self.database.table("schema")
        if info is None:
            return None, None
        version_at, distro_at = info.index("schema_version"), info.index("ros_distro")
        for _rowid, values in self.database.rows(info, TEXT_LIMIT * 4):
            version = values[version_at] if version_at is not None else None
            distro = values[distro_at] if distro_at is not None else None
            return (version if isinstance(version, int) else None,
                    distro if isinstance(distro, str) and len(distro) <= 64 else None)
        return None, None

    def _definitions(self) -> Dict[str, Tuple[str, bytes]]:
        """``{type: (encoding, definition bytes)}`` of the bag's ``message_definitions`` table; the first row of a
        type stands. An absent table (schema version below 4) gives none."""
        info = self.database.table("message_definitions")
        if info is None:
            return {}
        columns = [info.index(name) for name in ("topic_type", "encoding", "encoded_message_definition")]
        if None in columns:
            return {}
        found: Dict[str, Tuple[str, bytes]] = {}
        total = 0
        for count, (_rowid, values) in enumerate(self.database.rows(info, DEFINITION_BYTES_LIMIT + 2 * TEXT_LIMIT)):
            if count >= DEFINITION_ROWS_LIMIT:
                raise sqlite.SqliteLimit("the bag has more definitions than its bound")
            name = _text(values[columns[0]])
            encoding = _text(values[columns[1]], 64)
            body = values[columns[2]]
            if isinstance(body, str):
                body = body.encode("utf-8")
            if not isinstance(body, bytes):
                body = b""
            if name in found:
                continue
            total += len(body)
            if len(body) > DEFINITION_BYTES_LIMIT or total > DEFINITION_TOTAL_LIMIT:
                raise sqlite.SqliteLimit("the bag's definitions pass their bound")
            found[name] = (encoding, body)
        return found

    def messages(self, payload_limit: int = MESSAGE_BYTES_LIMIT) -> Iterator[Tuple[int, int, bytes]]:
        """``(topic id, timestamp ns, data)`` of every message in file order. The data of a message-compressed bag is
        returned decompressed, within ``payload_limit``."""
        topic_at, time_at, data_at = self._message_columns
        for _rowid, values in self.database.rows(self._messages_info, payload_limit + 4096):
            topic_id, timestamp, data = values[topic_at], values[time_at], values[data_at]
            if not isinstance(topic_id, int) or not isinstance(timestamp, int):
                raise sqlite.SqliteUnreadable("a message row has no topic id or timestamp")
            if isinstance(data, str):
                data = data.encode("utf-8")
            if not isinstance(data, bytes):
                data = b""
            yield topic_id, timestamp, decompress_message(data, payload_limit)


def decompress_message(data: bytes, limit: int = MESSAGE_BYTES_LIMIT) -> bytes:
    """The message bytes: a zstd frame (per-message compression) is decompressed within ``limit``; anything else is
    returned as it is. A frame that declares or reaches more than ``limit`` bytes is refused."""
    if len(data) > limit:
        raise sqlite.SqliteLimit("a message is larger than its bound")
    if data[:4] != ZSTD_MAGIC:
        return data
    import zstandard
    try:
        declared = zstandard.frame_content_size(data)
        if declared > limit:
            raise sqlite.SqliteLimit("a message declares more bytes than its bound")
        out = zstandard.ZstdDecompressor().decompress(data, max_output_size=limit + 1)
    except sqlite.SqliteError:
        raise
    except (zstandard.ZstdError, ValueError) as exc:
        # A frame that does not state its size and passes the output cap fails the same way a damaged frame does:
        # a bounded streamed read of the first ``limit + 1`` bytes tells the two apart.
        try:
            import io
            reader = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data))
            if len(reader.read(limit + 1)) > limit:
                raise sqlite.SqliteLimit("a message decompresses past its bound") from exc
        except (zstandard.ZstdError, ValueError):
            pass
        raise sqlite.SqliteUnreadable("a compressed message does not decompress") from exc
    if len(out) > limit:
        raise sqlite.SqliteLimit("a message decompresses past its bound")
    return out


# ---------------------------------------------------------------------------------------------------------------
# Shipped definitions
# ---------------------------------------------------------------------------------------------------------------

_SHIPPED: Dict[str, Dict[str, str]] = {}


def shipped_types(distro: str) -> Dict[str, str]:
    """The shipped ``{type: definition text}`` of one shipped distro (cached)."""
    if distro not in SHIPPED_DISTROS:
        return {}
    loaded = _SHIPPED.get(distro)
    if loaded is None:
        with open(os.path.join(DEFINITIONS_DIR, distro + ".json"), encoding="utf-8") as handle:
            document = json.load(handle)
        loaded = _SHIPPED[distro] = {name: text for name, text in document["types"].items()}
    return loaded


def shipped_definition(type_name: str, distro: Optional[str]) -> Optional[bytes]:
    """The shipped definition of ``type_name``. With a ``distro`` that is shipped, that distro's text (absent when
    the distro does not have the type). Without one (or an unknown one), the text every shipped distro agrees on."""
    hint = distro.lower() if isinstance(distro, str) else None
    if hint in SHIPPED_DISTROS:
        text = shipped_types(hint).get(type_name)
        return text.encode("utf-8") if text is not None else None
    texts = [shipped_types(name).get(type_name) for name in SHIPPED_DISTROS]
    if texts and all(text is not None and text == texts[0] for text in texts):
        return texts[0].encode("utf-8")
    return None


def resolve_definition(type_name: str, in_file: Dict[str, Tuple[str, bytes]], sidecar: Any,
                       distro: Optional[str], check: Optional[Callable[[], None]] = None) -> bytes:
    """The ``ros2msg`` text for ``type_name``, or ``b""`` when none applies (the topic is envelope-only)."""
    found = in_file.get(type_name)
    if found is not None:
        encoding, body = found
        return body if encoding == "ros2msg" else b""
    if sidecar and type_name in sidecar:
        return sidecar.get(type_name, None, check) or b""   # a refused definition is envelope-only
    return shipped_definition(type_name, distro) or b""


def topic_definition(bag: Db3Bag, topic: Db3Topic, sidecar: Optional[Any] = None,
                     check: Optional[Callable[[], None]] = None) -> Tuple[str, bytes]:
    """``(encoding, definition)`` for a topic: ``("ros2msg", text)`` or ``("", b"")`` for an envelope-only topic."""
    if topic.serialization_format != "cdr":
        return "", b""
    body = resolve_definition(topic.type, bag.definitions, sidecar, bag.ros_distro, check)
    return ("ros2msg", body) if body else ("", b"")


def topic_entries(bag: Db3Bag, sidecar: Optional[Any] = None,
                  check: Optional[Callable[[], None]] = None) -> List[Tuple[str, str, str, bytes]]:
    """The topics of a bag as ``(topic, type, encoding, definition)`` entries in topic id order, as the MCAP reader
    of schema inference gives its channels."""
    entries = []
    for topic in sorted(bag.topics, key=lambda item: (item.id, item.name)):
        if check is not None:
            check()
        encoding, body = topic_definition(bag, topic, sidecar, check)
        entries.append((topic.name, topic.type, encoding, body))
    return entries


# ---------------------------------------------------------------------------------------------------------------
# The producer's sidecar definitions file
# ---------------------------------------------------------------------------------------------------------------

# The sidecar is untrusted text beside the bag: at most this many bytes (equal to the MCAP definition total).
SIDECAR_BYTES_LIMIT = 8 * 1024 * 1024
SIDECAR_SECTIONS_LIMIT = 4096
_SEPARATOR = "=" * 80
_PRIMITIVE_TYPES = frozenset(("bool", "byte", "char", "float32", "float64", "int8", "uint8", "int16", "uint16",
                              "int32", "uint32", "int64", "uint64", "string", "wstring", "time", "duration", "octet"))


# One built definition (a type and the sections it reaches), the sections one closure may hold, the bytes all the
# definitions built from one sidecar may add up to, and how often the caller's guard runs while a closure is walked.
SIDECAR_DEFINITION_BYTES_LIMIT = DEFINITION_BYTES_LIMIT
SIDECAR_CLOSURE_SECTIONS_LIMIT = 256
SIDECAR_BUILT_TOTAL_LIMIT = DEFINITION_TOTAL_LIMIT
SIDECAR_CHECK_EVERY_SECTIONS = 16
# Returned by ``Sidecar.get`` for a type whose definition passes a bound: the topic is envelope-only.
REFUSED = b""


class Sidecar:
    """The types of a sidecar file. ``get(type)`` gives the definition text of one type (its section followed by the
    sections it needs), built on first use, so a file of thousands of types costs only the types a bag uses.

    A sidecar is untrusted, and a few KiB of references can reach megabytes of definition, so three bounds hold: one
    definition is at most ``SIDECAR_DEFINITION_BYTES_LIMIT`` bytes and ``SIDECAR_CLOSURE_SECTIONS_LIMIT`` sections,
    and every definition built from one sidecar together at most ``SIDECAR_BUILT_TOTAL_LIMIT`` bytes (what is built is
    kept, so the memory is that bound). A type over a bound, or asked for after the total is spent, gets ``REFUSED``
    (an empty definition: the topic keeps its envelope columns; the shipped definitions do not take its place).
    ``digest`` is the SHA-256 of the file the sidecar was parsed from."""

    def __init__(self, bodies: Dict[str, str], digest: str = ""):
        self._bodies = bodies
        self.digest = digest
        self._built: Dict[str, bytes] = {}
        self._dependency_cache: Dict[str, List[str]] = {}
        self._built_bytes = 0
        self.refused = 0

    def __bool__(self):
        return bool(self._bodies)

    def __len__(self):
        return len(self._bodies)

    @staticmethod
    def _key(type_name: str) -> str:
        parts = type_name.split("/")
        return parts[0] + "/" + parts[2] if len(parts) == 3 and parts[1] == "msg" else type_name

    def __contains__(self, type_name):
        return isinstance(type_name, str) and self._key(type_name) in self._bodies

    def _dependencies(self, name: str) -> List[str]:
        cached = self._dependency_cache.get(name)
        if cached is not None:
            return cached
        package = name.split("/")[0]
        found: List[str] = []
        seen = set()
        for raw in self._bodies[name].splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            base = line.split(None, 1)[0].split("[", 1)[0].split("<=", 1)[0]
            if not base or base in _PRIMITIVE_TYPES:
                continue
            if "/" in base:
                parts = base.split("/")
                candidate = parts[0] + "/" + parts[-1]
            else:
                candidate = package + "/" + base
                if candidate not in self._bodies and "std_msgs/" + base in self._bodies:
                    candidate = "std_msgs/" + base
            if candidate in self._bodies and candidate not in seen:
                seen.add(candidate)
                found.append(candidate)
        self._dependency_cache[name] = found
        return found

    def get(self, type_name: str, default=None, check: Optional[Callable[[], None]] = None):
        """The definition bytes of ``type_name``; ``default`` for a type the sidecar does not have; ``REFUSED`` for one
        over a bound. ``check`` is the caller's deadline and memory guard, run while a closure is walked."""
        if type_name not in self:
            return default
        name = self._key(type_name)
        built = self._built.get(name)
        if built is not None:
            return built
        if self._built_bytes >= SIDECAR_BUILT_TOTAL_LIMIT:
            self.refused += 1
            return REFUSED
        order, seen, queue = [], {name}, [name]
        size = len(self._bodies[name])
        if size > SIDECAR_DEFINITION_BYTES_LIMIT:
            self.refused += 1
            self._built[name] = REFUSED
            return REFUSED
        steps = 0
        while queue:
            steps += 1
            if check is not None and steps % SIDECAR_CHECK_EVERY_SECTIONS == 0:
                check()
            for dependency in self._dependencies(queue.pop()):
                if dependency in seen:
                    continue
                seen.add(dependency)
                size += len(self._bodies[dependency]) + len(_SEPARATOR) + len(dependency) + 7
                if size > SIDECAR_DEFINITION_BYTES_LIMIT or len(seen) > SIDECAR_CLOSURE_SECTIONS_LIMIT:
                    self.refused += 1
                    self._built[name] = REFUSED
                    return REFUSED
                order.append(dependency)
                queue.append(dependency)
        if self._built_bytes + size > SIDECAR_BUILT_TOTAL_LIMIT:
            self.refused += 1
            return REFUSED
        built = (self._bodies[name] + "".join(_SEPARATOR + "\nMSG: " + dependency + "\n" + self._bodies[dependency]
                                              for dependency in order)).encode("utf-8")
        self._built[name] = built
        self._built_bytes += len(built)
        return built

    def __getitem__(self, type_name: str) -> bytes:
        found = self.get(type_name)
        if found is None:
            raise KeyError(type_name)
        return found


def parse_sidecar(data: bytes) -> Sidecar:
    """The definitions of a sidecar file (``ros2-message-definitions.txt`` beside the bag). The text is the MCAP
    ``ros2msg`` form with several types: sections that start with a ``MSG: <package>/<Type>`` line (a
    ``<package>/msg/<Type>`` name is accepted), separated by lines of ``=``. Each section is the definition of one
    type. A file that is over ``SIDECAR_BYTES_LIMIT``, is not UTF-8, has more than ``SIDECAR_SECTIONS_LIMIT``
    sections or has none gives an empty result: the topics fall back to the shipped definitions. The result carries
    the SHA-256 of ``data`` (``digest``)."""
    digest = hashlib.sha256(data).hexdigest()
    if len(data) > SIDECAR_BYTES_LIMIT:
        return Sidecar({}, digest)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return Sidecar({}, digest)
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for line in text.splitlines():
        if line.startswith("=") and not line.strip("="):
            current = None
            continue
        if line.startswith("MSG:"):
            name = line[4:].strip()
            parts = name.split("/")
            if len(parts) == 3 and parts[1] == "msg":
                name = parts[0] + "/" + parts[2]
                parts = name.split("/")
            if len(parts) != 2 or not all(parts):
                current = None
                continue
            current = name
            sections.setdefault(current, [])
            if len(sections) > SIDECAR_SECTIONS_LIMIT:
                return Sidecar({}, digest)
            continue
        if current is not None:
            sections[current].append(line)
    return Sidecar({name: "\n".join(lines).strip("\n") + "\n" for name, lines in sections.items()},
                   digest)


# ---------------------------------------------------------------------------------------------------------------
# File compression (``--compression-mode file``): ``<name>.db3.zstd``
# ---------------------------------------------------------------------------------------------------------------

# The largest zstd window a frame may ask the decompressor to hold (the default rosbag2 level uses at most 8 MiB).
ZSTD_WINDOW_LIMIT = 1 << 27
ZSTD_SLICE_BYTES = 4096
ZSTD_CHECK_EVERY_SLICES = 256


class _Prefixed:
    """A reader that returns ``head`` first (the bytes peeked to read the frame header), then ``source``."""

    def __init__(self, head: bytes, source):
        self._head, self._source = head, source

    def read(self, size: int = -1) -> bytes:
        if self._head:
            if size is None or size < 0 or size >= len(self._head):
                out, self._head = self._head, b""
                return out
            out, self._head = self._head[:size], self._head[size:]
            return out
        return self._source.read(size)


def zstd_to_file(source, target_path: str, output_limit: int, check: Optional[Callable[[], None]] = None) -> int:
    """Stream the zstd frame read from ``source`` (a binary reader) into ``target_path`` and return its size. The
    frame is refused before any output when its header declares a content size over ``output_limit`` or a window
    over ``ZSTD_WINDOW_LIMIT``, and while writing as soon as the output passes ``output_limit``; ``check`` (the
    caller's deadline and memory guard) runs every ``ZSTD_CHECK_EVERY_SLICES`` slices of input. A damaged, dictionary-using or truncated stream is
    ``SqliteUnreadable`` (a truncated one is also seen by the table reader as a short file)."""
    import zstandard
    head = source.read(18)
    if len(head) < 6 or head[:4] != ZSTD_MAGIC:
        raise sqlite.SqliteUnreadable("the file is not a zstd frame")
    try:
        parameters = zstandard.get_frame_parameters(head)
    except zstandard.ZstdError as exc:
        raise sqlite.SqliteUnreadable("the zstd frame header is not valid") from exc
    if parameters.content_size != zstandard.CONTENTSIZE_UNKNOWN and parameters.content_size > output_limit:
        raise sqlite.SqliteLimit("the zstd frame declares more bytes than its bound")
    if parameters.window_size > ZSTD_WINDOW_LIMIT:
        raise sqlite.SqliteLimit("the zstd frame asks for a window over its bound")
    total = 0
    try:
        # The input goes in small slices so that one call cannot expand without a check (zstd expands a few input
        # bytes into a 128 KiB block at most); ``eof`` tells a complete frame from a truncated one.
        decompressor = zstandard.ZstdDecompressor(max_window_size=ZSTD_WINDOW_LIMIT).decompressobj()
        source = _Prefixed(head, source)
        slices = 0
        with open(target_path, "wb") as handle:
            while not decompressor.eof:
                piece = source.read(ZSTD_SLICE_BYTES)
                if not piece:
                    raise sqlite.SqliteTruncated("the zstd stream ends before its frame does")
                slices += 1
                if check is not None and slices % ZSTD_CHECK_EVERY_SLICES == 0:
                    check()
                chunk = decompressor.decompress(piece)
                total += len(chunk)
                if total > output_limit:
                    raise sqlite.SqliteLimit("the file decompresses past its bound")
                handle.write(chunk)
    except (zstandard.ZstdError, ValueError) as exc:
        raise sqlite.SqliteUnreadable("the zstd stream does not decompress") from exc
    return total


def work_directory_prefix(prefix: str) -> str:
    """``<prefix><pid>-``: the name a work directory starts with, so a later sweep can tell whose it is."""
    return "%s%d-" % (prefix, os.getpid())


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True      # the process exists but is not ours to signal
    return True


def remove_stale_directories(root: str, prefix: str) -> int:
    """Remove the work directories (``work_directory_prefix(prefix)`` names) of ``root`` that no running invocation
    owns: what an invocation stopped at its time limit left in the ``/tmp`` of a warm execution environment (up to a
    decompressed bag). A directory is stale when the process that created it is gone, or is this process (one
    invocation runs at a time in a process, and the callers run this before they create their own directory). A
    directory of another running process is left alone, so tests that share a ``/tmp`` do not remove each other's.
    Symbolic links and files are left alone; errors are ignored. Returns how many were removed."""
    import shutil
    removed = 0
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(prefix):
            continue
        digits = name[len(prefix):].split("-", 1)[0]
        path = os.path.join(root, name)
        if not digits.isdigit() or "-" not in name[len(prefix):] or os.path.islink(path) or not os.path.isdir(path):
            continue
        pid = int(digits)
        if pid == os.getpid() or not _process_alive(pid):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed
