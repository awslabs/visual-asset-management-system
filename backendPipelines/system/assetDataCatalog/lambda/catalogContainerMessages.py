# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The raw messages of selected topics of an MCAP or ROS 2 ``.db3`` bag, with the catalog extractor's bounds.

``iter_camera_messages`` walks a bag already in the work directory and yields ``(topic, camera type, log time ns,
message bytes)`` for each message of a topic whose type is a ROS 2 camera message (``catalogCameraCdr``). It reuses
the catalog's bounded readers (record, chunk, channel, schema and topic limits, the SQLite reader that never runs
SQL), so a hostile bag ends in the same reason codes as in the catalog: ``ContainerUnreadable.reason`` is one of the
catalog's ``truncatedContainer``, ``unreadableFile``, ``unsupportedVariant``, ``extractLimitExceeded``. The deadline
object (``check()``, ``charge(n)``) is the catalog's ``_Deadline``; its ``_Timeout`` is not caught here.
"""

import struct
from typing import Any, Dict, Iterator, Tuple

import catalogCameraCdr as cdr
import catalogExtract

CHECK_EVERY_MESSAGES = 256


class ContainerUnreadable(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def iter_camera_messages(path: str, size: int, kind: str, deadline: Any) -> Iterator[Tuple[str, str, int, bytes]]:
    try:
        if kind == "mcap":
            yield from _mcap(path, size, deadline)
        elif kind == "db3":
            yield from _db3(path, size, deadline)
        else:
            raise ContainerUnreadable(catalogExtract.REASON_UNSUPPORTED_VARIANT)
    except catalogExtract._Skip as skip:
        raise ContainerUnreadable(skip.reason) from skip
    except (struct.error, ValueError, MemoryError, OverflowError) as exc:
        raise ContainerUnreadable(catalogExtract.REASON_UNREADABLE) from exc


def _mcap(path: str, size: int, deadline: Any) -> Iterator[Tuple[str, str, int, bytes]]:
    skip = catalogExtract._Skip
    if size < 2 * len(catalogExtract.MCAP_MAGIC):
        raise skip(catalogExtract.REASON_TRUNCATED)
    schemas: Dict[int, str] = {}
    channels: Dict[int, Tuple[str, str]] = {}
    schema_bytes = 0
    for count, (opcode, body) in enumerate(catalogExtract._McapFile(path, size).records(deadline)):
        if count % CHECK_EVERY_MESSAGES == 0:
            deadline.check()
        if opcode == catalogExtract._MCAP_SCHEMA:
            if len(body) < 2:
                raise skip(catalogExtract.REASON_TRUNCATED)
            (schema_id,) = struct.unpack_from("<H", body, 0)
            name, position = catalogExtract._mcap_string(body, 2)
            _encoding, position = catalogExtract._mcap_string(body, position)
            if position + 4 > len(body):
                raise skip(catalogExtract.REASON_TRUNCATED)
            (data_length,) = struct.unpack_from("<I", body, position)
            if schema_id in schemas:
                continue
            schema_bytes += data_length
            if len(schemas) >= catalogExtract.MCAP_SCHEMA_COUNT_LIMIT \
                    or schema_bytes > catalogExtract.MCAP_SCHEMA_TOTAL_BYTES_LIMIT:
                raise skip(catalogExtract.REASON_UNREADABLE)
            schemas[schema_id] = name
        elif opcode == catalogExtract._MCAP_CHANNEL:
            if len(body) < 4:
                raise skip(catalogExtract.REASON_TRUNCATED)
            channel_id, schema_id = struct.unpack_from("<HH", body, 0)
            topic, _ = catalogExtract._mcap_string(body, 4)
            if channel_id not in channels:
                if len(channels) >= catalogExtract.MCAP_CHANNEL_LIMIT:
                    raise skip(catalogExtract.REASON_UNREADABLE)
                channels[channel_id] = (topic, cdr.camera_type(schemas.get(schema_id, "")))
        elif opcode == catalogExtract._MCAP_MESSAGE:
            if len(body) < 22:
                raise skip(catalogExtract.REASON_TRUNCATED)
            channel_id, _sequence, log_time, _publish = struct.unpack_from("<HIQQ", body, 0)
            channel = channels.get(channel_id)
            if channel is None:
                raise skip(catalogExtract.REASON_UNREADABLE)
            if channel[1]:
                data = body[22:]
                deadline.charge(len(data))
                yield channel[0], channel[1], log_time, data


def _db3(path: str, size: int, deadline: Any) -> Iterator[Tuple[str, str, int, bytes]]:
    import catalogRosDb3
    import catalogSqlite
    try:
        with catalogSqlite.FilePageSource(path) as source:
            bag = catalogRosDb3.Db3Bag(source, size, deadline.check)
            wanted: Dict[int, Tuple[str, str]] = {}
            for topic in bag.topics:
                kind = cdr.camera_type(topic.type)
                if kind and topic.serialization_format == "cdr":
                    wanted[topic.id] = (topic.name, kind)
            if not wanted:
                return
            for count, (topic_id, timestamp, data) in enumerate(bag.messages(catalogRosDb3.MESSAGE_BYTES_LIMIT)):
                if count % CHECK_EVERY_MESSAGES == 0:
                    deadline.check()
                found = wanted.get(topic_id)
                if found is not None:
                    deadline.charge(len(data))
                    yield found[0], found[1], timestamp, data
    except catalogSqlite.SqliteError as exc:
        raise catalogExtract._db3_skip(exc) from exc
