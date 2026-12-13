# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Message decoding for the catalog extractor: ROS 2 (CDR), ROS 1, protobuf and JSON messages of MCAP and bag
files (spec 5.4). Message bytes and definitions are untrusted: definitions are parsed as text (ROS) or with the
protobuf descriptor parser, payloads with fixed-layout readers that check every length against the bytes left, and
nothing is evaluated or generated as code. A payload that does not decode raises ``MessageDecodeError``; the caller
keeps the message's envelope columns and leaves the decoded columns null.

``ChannelDecoder`` gives one channel's top-level columns in the order and with the names schema inference gave the
topic table (``catalogInference``), so the decoded values land in the declared columns.
"""

import json
import struct
from typing import Any, Callable, Dict, List, Optional, Tuple

from catalogInference import (BYTES_FIELD_LIMIT, EXTRACTOR_COLUMNS, ENVELOPE_COLUMNS, MAX_COLUMNS, _MsgDefs,
                              sanitise_column_name)
from dataCatalogGlueTypes import MAX_NESTING_DEPTH

# The most elements one array of one message may declare (a count beyond the bytes left fails at once).
MESSAGE_ELEMENTS_LIMIT = 16 * 1024 * 1024
# The deepest struct nesting decoded; deeper values are left null (the inferred type is then ``string``).
DECODE_DEPTH_LIMIT = MAX_NESTING_DEPTH + 2
# One protobuf message's recursion bound (the library's own default is 100).
PROTOBUF_RECURSION_LIMIT = 64

_ROS_BYTE_TYPES = ("uint8", "byte", "char", "octet")
_FORMATS = {"bool": ("?", 1), "int8": ("b", 1), "uint8": ("B", 1), "byte": ("B", 1), "char": ("B", 1),
            "octet": ("B", 1), "int16": ("h", 2), "uint16": ("H", 2), "int32": ("i", 4), "uint32": ("I", 4),
            "int64": ("q", 8), "uint64": ("Q", 8), "float32": ("f", 4), "float64": ("d", 8)}
BYTES_SUFFIX = "__bytes"


class MessageDecodeError(Exception):
    """A payload or definition does not decode. The message never holds payload bytes."""


class _Reader:
    """A bounds-checked little- or big-endian reader with CDR alignment (``align`` 0 for ROS 1)."""

    def __init__(self, data: bytes, offset: int, little: bool, max_align: int):
        self.data, self.pos, self.base = data, offset, offset
        self.order = "<" if little else ">"
        self.max_align = max_align

    def _align(self, size: int):
        if self.max_align:
            size = min(size, self.max_align)
            remainder = (self.pos - self.base) % size
            if remainder:
                self.pos += size - remainder

    def scalar(self, kind: str):
        code, size = _FORMATS[kind]
        self._align(size)
        end = self.pos + size
        if end > len(self.data):
            raise MessageDecodeError("message ends inside a value")
        value = struct.unpack_from(self.order + code, self.data, self.pos)[0]
        self.pos = end
        return value

    def raw(self, count: int) -> bytes:
        end = self.pos + count
        if count < 0 or end > len(self.data):
            raise MessageDecodeError("message ends inside a sequence")
        value = self.data[self.pos:end]
        self.pos = end
        return value

    def count(self) -> int:
        value = self.scalar("uint32")
        if value > MESSAGE_ELEMENTS_LIMIT or value > len(self.data) - self.pos + 1:
            raise MessageDecodeError("sequence length exceeds the message")
        return value

    def string(self, cdr: bool) -> str:
        length = self.count()
        body = self.raw(length)
        if cdr and body.endswith(b"\x00"):
            body = body[:-1]
        return body.decode("utf-8", "replace")

    def wstring(self) -> str:
        length = self.count()
        return self.raw(length * 2).decode("utf-16-le" if self.order == "<" else "utf-16-be", "replace")


class _RosDecoder:
    """Decodes one ROS 1 or ROS 2 message type from its definition text."""

    def __init__(self, text: str, root_type: str, dialect: str):
        try:
            self.definitions = _MsgDefs(text, root_type)
        except Exception as exc:  # noqa: BLE001 - the definition parser raises its own skip class
            raise MessageDecodeError("message definition does not parse") from exc
        self.root = self.definitions.root_key or root_type
        self.dialect = dialect

    def fields(self) -> List[Tuple[str, Any, str]]:
        return self.definitions.sections.get(self.root, [])

    def _element(self, reader: _Reader, base: str, context: str, depth: int):
        cdr = self.dialect == "ros2msg"
        if base == "string":
            return reader.string(cdr)
        if base == "wstring":
            return reader.wstring()
        if base in ("time", "duration"):
            # ROS 1 time and duration: two 32-bit fields (inference declares sec and nanosec).
            seconds = reader.scalar("int32" if base == "duration" else "uint32")
            return {"sec": seconds, "nanosec": reader.scalar("int32" if base == "duration" else "uint32")}
        if base == "byte" and self.dialect == "ros1msg":
            return reader.scalar("int8")
        if base in _FORMATS:
            return reader.scalar(base)
        target = self.definitions.resolve(base, context)
        if target is None:
            raise MessageDecodeError("message refers to an undefined type")
        if depth > DECODE_DEPTH_LIMIT:
            raise MessageDecodeError("message nests too deep")
        return self.struct(reader, target, depth + 1)

    def _field(self, reader: _Reader, base: str, spec, context: str, depth: int):
        if spec is None:
            return self._element(reader, base, context, depth)
        dynamic, size = spec
        count = reader.count() if dynamic or size is None else size
        if count > MESSAGE_ELEMENTS_LIMIT:
            raise MessageDecodeError("array length exceeds the limit")
        if base in _ROS_BYTE_TYPES:
            return bytes(reader.raw(count))
        return [self._element(reader, base, context, depth) for _ in range(count)]

    def struct(self, reader: _Reader, type_name: str, depth: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for base, spec, name in self.definitions.sections.get(type_name, []):
            out[name] = self._field(reader, base, spec, type_name, depth)
        return out

    def decode(self, data: bytes) -> Dict[str, Any]:
        if self.dialect == "ros2msg":
            if len(data) < 4:
                raise MessageDecodeError("message has no CDR header")
            kind = data[1]
            if data[0] != 0 or kind not in (0, 1, 6, 7):
                raise MessageDecodeError("message is not plain CDR")
            little = kind in (1, 7)
            reader = _Reader(data, 4, little, 4 if kind in (6, 7) else 8)
        else:
            reader = _Reader(data, 0, True, 0)
        try:
            return self.struct(reader, self.root, 0)
        except (struct.error, UnicodeError, RecursionError, OverflowError) as exc:
            raise MessageDecodeError("message does not decode") from exc


class _ProtobufDecoder:
    def __init__(self, data: bytes, full_name: str):
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
        try:
            descriptor_set = descriptor_pb2.FileDescriptorSet.FromString(data)
            pool = descriptor_pool.DescriptorPool()
            pending = list(descriptor_set.file)
            # A file must follow its dependencies; a set out of order is retried until no file can be added.
            while pending:
                added = []
                for item in pending:
                    try:
                        pool.Add(item)
                        added.append(item)
                    except Exception:  # noqa: BLE001 - a missing dependency; retried after the others
                        continue
                if not added:
                    raise MessageDecodeError("descriptor set does not resolve")
                pending = [item for item in pending if item not in added]
            self.descriptor = pool.FindMessageTypeByName(full_name)
            self.message_class = message_factory.GetMessageClass(self.descriptor)
        except MessageDecodeError:
            raise
        except Exception as exc:  # noqa: BLE001 - protobuf raises several error classes for a bad descriptor
            raise MessageDecodeError("descriptor set does not parse") from exc

    def fields(self):
        return list(self.descriptor.fields)

    def _value(self, field, value, depth: int):
        if field.type == field.TYPE_MESSAGE:
            if field.message_type.GetOptions().map_entry:
                value_field = field.message_type.fields_by_name["value"]
                return {key: self._value(value_field, item, depth) for key, item in value.items()}
            if depth > DECODE_DEPTH_LIMIT:
                return None
            return self.to_dict(value, depth + 1)
        if field.type == field.TYPE_BYTES:
            return bytes(value)
        return value

    def _field_value(self, field, message, depth: int):
        value = getattr(message, field.name)
        is_map = field.type == field.TYPE_MESSAGE and field.message_type.GetOptions().map_entry
        repeated = getattr(field, "is_repeated", None)
        if repeated is None:
            repeated = field.label == field.LABEL_REPEATED
        if repeated and not is_map:
            return [self._value(field, item, depth) for item in value]
        return self._value(field, value, depth)

    def to_dict(self, message, depth: int) -> Dict[str, Any]:
        return {field.name: self._field_value(field, message, depth) for field in message.DESCRIPTOR.fields}

    def decode(self, data: bytes) -> Dict[str, Any]:
        message = self.message_class()
        try:
            message.ParseFromString(data)
        except Exception as exc:  # noqa: BLE001 - google.protobuf.message.DecodeError and recursion failures
            raise MessageDecodeError("message does not decode") from exc
        return self.to_dict(message, 0)


def _refuse_constant(_name):
    raise ValueError("non-finite number")


class ChannelDecoder:
    """One channel: ``columns`` lists ``(column name, raw field name, as_length)`` in the inferred order, and
    ``decode(data)`` returns ``{column name: value}`` (``as_length`` columns hold the byte length)."""

    def __init__(self, schema_name: str, encoding: str, data: bytes):
        self.columns: List[Tuple[str, str, bool]] = []
        self._decode: Optional[Callable[[bytes], Dict[str, Any]]] = None
        taken = set(EXTRACTOR_COLUMNS) | {name for name, _ in ENVELOPE_COLUMNS}
        try:
            if encoding in ("ros2msg", "ros1msg"):
                decoder = _RosDecoder(data.decode("utf-8"), schema_name, encoding)
                for position, (base, spec, raw_name) in enumerate(decoder.fields(), start=1):
                    as_length = (base in _ROS_BYTE_TYPES and spec is not None
                                 and (spec[0] or (spec[1] or 0) > BYTES_FIELD_LIMIT))
                    self._add(raw_name, as_length, taken, position)
                self._decode = decoder.decode
            elif encoding == "protobuf":
                decoder = _ProtobufDecoder(data, schema_name)
                for position, field in enumerate(decoder.fields(), start=1):
                    self._add(field.name, field.type == field.TYPE_BYTES, taken, position)
                self._decode = decoder.decode
            elif encoding == "jsonschema":
                document = json.loads(data.decode("utf-8"), parse_constant=_refuse_constant)
                properties = document.get("properties") if isinstance(document, dict) else None
                if isinstance(properties, dict):
                    for position, key in enumerate(properties, start=1):
                        self._add(key, False, taken, position)
                self._decode = self._decode_json
        except (MessageDecodeError, ValueError, UnicodeError, RecursionError, AttributeError):
            # A definition that does not parse keeps the envelope only, as inference declared it.
            self.columns, self._decode = [], None
        if len(self.columns) > MAX_COLUMNS:
            self.columns, self._decode = [], None

    def _add(self, raw_name: str, as_length: bool, taken: set, position: int):
        name = sanitise_column_name(raw_name + BYTES_SUFFIX if as_length else raw_name, taken, position)
        taken.add(name)
        self.columns.append((name, raw_name, as_length))

    @staticmethod
    def _decode_json(data: bytes) -> Dict[str, Any]:
        try:
            value = json.loads(data.decode("utf-8"), parse_constant=_refuse_constant)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise MessageDecodeError("message is not JSON") from exc
        if not isinstance(value, dict):
            raise MessageDecodeError("message is not a JSON object")
        return value

    def decode(self, data: bytes) -> Dict[str, Any]:
        if self._decode is None or not self.columns:
            return {}
        decoded = self._decode(data)
        row: Dict[str, Any] = {}
        for name, raw_name, as_length in self.columns:
            value = decoded.get(raw_name)
            if as_length:
                row[name] = len(value) if isinstance(value, (bytes, bytearray, str, list)) else None
            else:
                row[name] = value
        return row
