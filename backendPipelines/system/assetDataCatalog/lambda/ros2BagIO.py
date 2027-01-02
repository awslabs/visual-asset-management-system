# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Whole-bag reading and MCAP writing for the ROS 2 batch job (conversion, split and merge).

``iter_bag`` walks an MCAP file or a ROS 2 ``.db3`` bag already in the work directory and yields every message
with its topic's facts (``Topic``: name, type, schema encoding and bytes, message encoding), through the catalog's
bounded readers: record, chunk, channel, schema and topic limits, and the SQLite reader that never runs SQL. A bag
that cannot be read raises ``BagUnreadable`` with the catalog's reason code. Nothing here parses a message.

``McapSink`` writes an MCAP file with the ``mcap`` writer: one schema and one channel per distinct topic fact,
messages with their log and publish times, in the order given. The bytes are a function of the messages (no clock),
so a rerun writes the same file. The sink counts every byte it writes against a shared budget and stops with
``OutputBudgetExceeded`` when it is spent, so a hostile bag cannot fill the disk.

``MessageDigest`` is an order-independent fingerprint of a set of messages (count, and a sum of per-message hashes
of topic, log time and data); equal digests of the input selection and of the re-read output prove that every
message and timestamp arrived.
"""

import hashlib
import struct
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import catalogExtract
import ros2Job

MASK = (1 << 64) - 1
SCHEMA_DATA_LIMIT = 1024 * 1024
CHECK_EVERY = 256


class BagUnreadable(ros2Job.JobRefused):
    """The bag cannot be read. ``reason`` is one of the catalog's reason codes (``truncatedContainer``,
    ``unreadableFile``, ``unsupportedVariant``, ``extractLimitExceeded``, ``emptyFile``).

    It is a ``JobRefused``, so the job frame records the code as the result's ``reason``, as it does for every kind
    that reads a bag (the point-cloud reader maps the same catalog codes the same way), and never as ``handlerError``."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class OutputBudgetExceeded(Exception):
    """The files being written passed their byte budget."""


@dataclass(frozen=True)
class Topic:
    name: str
    type: str
    schema_encoding: str
    schema_data: bytes
    message_encoding: str

    def identity(self) -> Tuple[str, str, str, str, str]:
        """What must be equal for two topics of one name to be the same topic."""
        return (self.name, self.type, self.schema_encoding, hashlib.sha256(self.schema_data).hexdigest(),
                self.message_encoding)


Message = Tuple[Topic, int, int, bytes]       # topic, log time ns, publish time ns, data


def iter_bag(path: str, size: int, kind: str, deadline: Any) -> Iterator[Message]:
    """Every message of the bag, in file order. ``deadline`` has ``check()`` and ``charge(n)``."""
    try:
        if kind == "mcap":
            yield from _mcap(path, size, deadline)
        elif kind == "db3":
            yield from _db3(path, size, deadline)
        else:
            raise BagUnreadable(catalogExtract.REASON_UNSUPPORTED_VARIANT)
    except catalogExtract._Skip as skip:
        raise BagUnreadable(skip.reason) from skip
    except (struct.error, ValueError, MemoryError, OverflowError) as error:
        raise BagUnreadable(catalogExtract.REASON_UNREADABLE) from error


def _mcap(path: str, size: int, deadline: Any) -> Iterator[Message]:
    skip = catalogExtract._Skip
    string = catalogExtract._mcap_string
    if size < 2 * len(catalogExtract.MCAP_MAGIC):
        raise skip(catalogExtract.REASON_TRUNCATED)
    schemas: Dict[int, Tuple[str, str, bytes]] = {}
    channels: Dict[int, Topic] = {}
    schema_bytes = 0
    for count, (opcode, body) in enumerate(catalogExtract._McapFile(path, size).records(deadline)):
        if count % CHECK_EVERY == 0:
            deadline.check()
        if opcode == catalogExtract._MCAP_SCHEMA:
            if len(body) < 2:
                raise skip(catalogExtract.REASON_TRUNCATED)
            (schema_id,) = struct.unpack_from("<H", body, 0)
            name, position = string(body, 2)
            encoding, position = string(body, position)
            if position + 4 > len(body):
                raise skip(catalogExtract.REASON_TRUNCATED)
            (data_length,) = struct.unpack_from("<I", body, position)
            if schema_id in schemas:
                continue
            if data_length > SCHEMA_DATA_LIMIT or position + 4 + data_length > len(body):
                raise skip(catalogExtract.REASON_UNREADABLE)
            schema_bytes += data_length
            if len(schemas) >= catalogExtract.MCAP_SCHEMA_COUNT_LIMIT \
                    or schema_bytes > catalogExtract.MCAP_SCHEMA_TOTAL_BYTES_LIMIT:
                raise skip(catalogExtract.REASON_UNREADABLE)
            schemas[schema_id] = (name, encoding, bytes(body[position + 4:position + 4 + data_length]))
        elif opcode == catalogExtract._MCAP_CHANNEL:
            if len(body) < 4:
                raise skip(catalogExtract.REASON_TRUNCATED)
            channel_id, schema_id = struct.unpack_from("<HH", body, 0)
            topic, position = string(body, 4)
            message_encoding, _ = string(body, position)
            if channel_id not in channels:
                if len(channels) >= catalogExtract.MCAP_CHANNEL_LIMIT:
                    raise skip(catalogExtract.REASON_UNREADABLE)
                name, encoding, data = schemas.get(schema_id, ("", "", b"")) if schema_id else ("", "", b"")
                channels[channel_id] = Topic(topic, name, encoding, data, message_encoding)
        elif opcode == catalogExtract._MCAP_MESSAGE:
            if len(body) < 22:
                raise skip(catalogExtract.REASON_TRUNCATED)
            channel_id, _sequence, log_time, publish_time = struct.unpack_from("<HIQQ", body, 0)
            channel = channels.get(channel_id)
            if channel is None:
                raise skip(catalogExtract.REASON_UNREADABLE)
            data = bytes(body[22:])
            deadline.charge(len(data))
            yield channel, log_time, publish_time, data


def _db3(path: str, size: int, deadline: Any) -> Iterator[Message]:
    import catalogRosDb3
    import catalogSqlite
    try:
        with catalogSqlite.FilePageSource(path) as source:
            bag = catalogRosDb3.Db3Bag(source, size, deadline.check)
            topics: Dict[int, Topic] = {}
            for entry in bag.topics:
                encoding, definition = catalogRosDb3.topic_definition(bag, entry, None, deadline.check)
                topics[entry.id] = Topic(entry.name, entry.type, encoding, definition, entry.serialization_format)
            for count, (topic_id, timestamp, data) in enumerate(bag.messages(catalogRosDb3.MESSAGE_BYTES_LIMIT)):
                if count % CHECK_EVERY == 0:
                    deadline.check()
                topic = topics.get(topic_id)
                if topic is None:
                    raise catalogExtract._Skip(catalogExtract.REASON_UNREADABLE)
                deadline.charge(len(data))
                yield topic, timestamp, timestamp, data
    except catalogSqlite.SqliteError as error:
        raise catalogExtract._db3_skip(error) from error


class MessageDigest:
    """Count and an order-independent hash sum of the messages added; per-topic counts as well."""

    def __init__(self) -> None:
        self.count = 0
        self.total = 0
        self.per_topic: Dict[str, int] = {}

    def add(self, topic_name: str, log_time: int, data: bytes) -> None:
        digest = hashlib.sha256(topic_name.encode("utf-8", "surrogatepass") + b"\x00" + struct.pack("<Q", log_time)
                                + hashlib.sha256(data).digest()).digest()
        self.count += 1
        self.total = (self.total + int.from_bytes(digest[:8], "little")) & MASK
        self.per_topic[topic_name] = self.per_topic.get(topic_name, 0) + 1

    def same_as(self, other: "MessageDigest") -> bool:
        return self.count == other.count and self.total == other.total and self.per_topic == other.per_topic


class Budget:
    """Bytes the sinks of one run may write in all."""

    def __init__(self, limit: int):
        self.left = limit

    def spend(self, size: int) -> None:
        self.left -= size
        if self.left < 0:
            raise OutputBudgetExceeded()


class _CountedFile:
    """A file object that charges every write to a budget and a per-file size."""

    def __init__(self, path: str, budget: Budget):
        self.handle = open(path, "wb")
        self.budget = budget
        self.size = 0

    def write(self, data: bytes) -> int:
        self.budget.spend(len(data))
        self.size += len(data)
        return self.handle.write(data)

    def tell(self) -> int:
        return self.handle.tell()

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.handle.seek(offset, whence)

    def flush(self) -> None:
        self.handle.flush()

    def close(self) -> None:
        self.handle.close()


class McapSink:
    """One MCAP file being written."""

    def __init__(self, path: str, budget: Budget):
        from mcap.writer import Writer
        self.path = path
        self._file = _CountedFile(path, budget)
        self._writer = Writer(self._file)
        self._writer.start(profile="ros2", library="vams-asset-data-catalog")
        self._channels: Dict[Tuple[str, str, str, str, str], Tuple[int, List[int]]] = {}
        self._schemas: Dict[Tuple[str, str, str], int] = {}
        self.messages = 0

    def add(self, topic: Topic, log_time: int, publish_time: int, data: bytes) -> None:
        key = topic.identity()
        entry = self._channels.get(key)
        if entry is None:
            schema_id = 0
            if topic.type or topic.schema_encoding or topic.schema_data:
                schema_key = (topic.type, topic.schema_encoding, hashlib.sha256(topic.schema_data).hexdigest())
                schema_id = self._schemas.get(schema_key)
                if schema_id is None:
                    schema_id = self._writer.register_schema(name=topic.type, encoding=topic.schema_encoding,
                                                             data=topic.schema_data)
                    self._schemas[schema_key] = schema_id
            channel_id = self._writer.register_channel(topic=topic.name, message_encoding=topic.message_encoding,
                                                       schema_id=schema_id)
            entry = self._channels[key] = (channel_id, [0])
        channel_id, sequence = entry
        self._writer.add_message(channel_id=channel_id, log_time=log_time, data=data, publish_time=publish_time,
                                 sequence=sequence[0])
        sequence[0] += 1
        self.messages += 1

    def close(self) -> int:
        """Finishes the file and returns its size."""
        self._writer.finish()
        self._file.close()
        return self._file.size

    def abort(self) -> None:
        try:
            self._file.close()
        except OSError:
            pass


def read_digest(path: str, size: int, kind: str, deadline: Any,
                keep: Optional[Callable[[Topic, int], bool]] = None) -> MessageDigest:
    """The digest of the messages of a bag that ``keep`` accepts (all when None)."""
    digest = MessageDigest()
    for topic, log_time, _publish, data in iter_bag(path, size, kind, deadline):
        if keep is None or keep(topic, log_time):
            digest.add(topic.name, log_time, data)
    return digest
