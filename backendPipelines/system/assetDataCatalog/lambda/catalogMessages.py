# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Message decoding for the catalog extractor: ROS 2 (CDR), ROS 1, protobuf and JSON messages of MCAP and bag
files. Message bytes and definitions are untrusted: definitions are parsed as text (ROS) or with the
protobuf descriptor parser, payloads with fixed-layout readers that check every length against the bytes left, and
nothing is evaluated or generated as code. A payload that does not decode raises ``MessageDecodeError``; the caller
keeps the message's envelope columns and leaves the decoded columns null.

Every decode is bounded before it allocates: one element budget per message (``MESSAGE_ELEMENTS_LIMIT``) is charged
for every array before its elements are built, so an array of an empty message type (zero bytes per element) or a
nest of large fixed arrays fails at its first count, whatever the nesting; a byte sequence counts by its length.
The caller's ``check`` (the item's deadline and memory guard) runs every ``CHECK_EVERY_ELEMENTS`` elements.

``ChannelDecoder`` gives one channel's top-level columns in the order and with the names schema inference gave the
topic table (``catalogInference``), so the decoded values land in the declared columns.
"""

import json
import struct
from typing import Any, Callable, Dict, List, Optional, Tuple

from catalogInference import (BYTES_FIELD_LIMIT, EXTRACTOR_COLUMNS, ENVELOPE_COLUMNS, MAX_COLUMNS,
                              MCAP_SCHEMA_BYTES_LIMIT, NAME_LIMIT, _MsgDefs)
import catalogTransforms
from dataCatalogGlueTypes import MAX_NESTING_DEPTH

# The elements one message may decode into, across all its arrays (a byte sequence counts by its length / 64).
MESSAGE_ELEMENTS_LIMIT = 2 * 1024 * 1024
# The deepest struct nesting decoded; deeper values fail the message.
DECODE_DEPTH_LIMIT = MAX_NESTING_DEPTH + 2
# The caller's guard runs this often (elements).
CHECK_EVERY_ELEMENTS = 65536
# Files of one protobuf descriptor set, and the bytes of one schema definition, decoded.
PROTOBUF_FILES_LIMIT = 256
SCHEMA_BYTES_LIMIT = MCAP_SCHEMA_BYTES_LIMIT
# One JSON message parsed (its objects take about ten times its bytes).
JSON_MESSAGE_BYTES_LIMIT = 8 * 1024 * 1024
BYTES_PER_ELEMENT_CHARGE = 64

_ROS_BYTE_TYPES = ("uint8", "byte", "char", "octet")
_FORMATS = {"bool": ("?", 1), "int8": ("b", 1), "uint8": ("B", 1), "byte": ("B", 1), "char": ("B", 1),
            "octet": ("B", 1), "int16": ("h", 2), "uint16": ("H", 2), "int32": ("i", 4), "uint32": ("I", 4),
            "int64": ("q", 8), "uint64": ("Q", 8), "float32": ("f", 4), "float64": ("d", 8)}
BYTES_SUFFIX = "__bytes"


class MessageDecodeError(Exception):
    """A payload or definition does not decode. The message never holds payload bytes."""


def sanitise_name_linear(raw: str, taken: set, position: int, counters: Optional[Dict[str, int]] = None) -> str:
    """``catalogInference.sanitise_column_name`` without copying ``taken`` per call (that copy made a header of
    n columns cost n squared). Same result; ``taken`` is not changed. ``counters`` (one dict per name list) keeps
    the next suffix to try per base name, so n copies of one name cost n, not n squared: the names a base's suffix
    loop passed are all taken, so starting there finds the same smallest free suffix."""
    import re as _re
    text = _re.sub(r"[^a-z0-9_]", "_", str(raw).lower())
    if not text:
        text = f"col_{position}"
    elif text[0].isdigit():
        text = "c_" + text
    base = text[:NAME_LIMIT]
    if base not in taken:
        return base
    number = counters.get(base, 2) if counters is not None else 2
    while True:
        suffix = f"_{number}"
        candidate = base[:NAME_LIMIT - len(suffix)] + suffix
        if candidate not in taken:
            if counters is not None:
                counters[base] = number + 1
            return candidate
        number += 1


class ElementBudget:
    """The elements one message may still decode, and the caller's guard every ``CHECK_EVERY_ELEMENTS``."""

    def __init__(self, limit: int = MESSAGE_ELEMENTS_LIMIT, check: Optional[Callable[[], None]] = None):
        self.left = limit
        self.used = 0
        self._check = check
        self._next_check = CHECK_EVERY_ELEMENTS

    def charge(self, count: int):
        if count < 0 or count > self.left:
            raise MessageDecodeError("message holds more elements than the decode budget")
        self.left -= count
        self.used += count
        if self._check is not None and self.used >= self._next_check:
            self._next_check = self.used + CHECK_EVERY_ELEMENTS
            self._check()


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
        if value > len(self.data) - self.pos + 1 and value > MESSAGE_ELEMENTS_LIMIT:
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

    def _element(self, reader: _Reader, base: str, context: str, depth: int, budget: ElementBudget):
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
        return self.struct(reader, target, depth + 1, budget)

    def _field(self, reader: _Reader, base: str, spec, context: str, depth: int, budget: ElementBudget):
        if spec is None:
            return self._element(reader, base, context, depth, budget)
        dynamic, size = spec
        count = reader.count() if dynamic or size is None else size
        if base in _ROS_BYTE_TYPES:
            budget.charge(1 + count // BYTES_PER_ELEMENT_CHARGE)
            return bytes(reader.raw(count))
        # Charged before any element is built: an array of an empty type costs its count, not its bytes.
        budget.charge(count)
        return [self._element(reader, base, context, depth, budget) for _ in range(count)]

    def struct(self, reader: _Reader, type_name: str, depth: int, budget: ElementBudget) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for base, spec, name in self.definitions.sections.get(type_name, []):
            if depth == 0 and self._is_transform_list(type_name, base, spec, name):
                out[name] = self._transform_prefix(reader, base, type_name, depth, budget)
                break      # nothing else follows the list in a transform message, and the rest of it is not read
            out[name] = self._field(reader, base, spec, type_name, depth, budget)
        return out

    def _is_transform_list(self, type_name: str, base: str, spec, name: str) -> bool:
        """The one dynamic ``transforms`` array of a transform message (``tf2_msgs/TFMessage``, ``tf/tfMessage``):
        its only field, a sequence of ``TransformStamped``."""
        return (name == catalogTransforms.TRANSFORMS_COLUMN and spec is not None and spec[0]
                and base.rsplit("/", 1)[-1] == "TransformStamped"
                and len(self.definitions.sections.get(type_name, [])) == 1)

    def _transform_prefix(self, reader: _Reader, base: str, type_name: str, depth: int, budget: ElementBudget):
        """At most ``TRANSFORMS_PER_MESSAGE_LIMIT + 1`` transforms are read (the one over the limit is how the
        extractor sees that the message was cut); the rest of a long list is never decoded, so a hostile message
        costs the work of the prefix only."""
        count = reader.count()
        keep = min(count, catalogTransforms.TRANSFORMS_PER_MESSAGE_LIMIT + 1)
        budget.charge(keep)
        return [self._element(reader, base, type_name, depth, budget) for _ in range(keep)]

    def decode(self, data: bytes, budget: ElementBudget) -> Dict[str, Any]:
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
            return self.struct(reader, self.root, 0, budget)
        except (struct.error, UnicodeError, RecursionError, OverflowError) as exc:
            raise MessageDecodeError("message does not decode") from exc


def _add_files_in_order(pool, files) -> None:
    """Add every file after its dependencies, in one pass (each file once; a cycle or a missing dependency
    raises)."""
    by_name = {item.name: item for item in files}
    done: set = set()
    for start in files:
        if start.name in done:
            continue
        stack: List[Tuple[Any, int]] = [(start, 0)]
        on_path = {start.name}
        while stack:
            item, index = stack[-1]
            dependencies = [d for d in item.dependency if d not in done]
            if index < len(dependencies):
                stack[-1] = (item, index + 1)
                name = dependencies[index]
                if name in on_path or name not in by_name:
                    raise MessageDecodeError("descriptor set does not resolve")
                on_path.add(name)
                stack.append((by_name[name], 0))
                continue
            stack.pop()
            on_path.discard(item.name)
            if item.name not in done:
                pool.Add(item)
                done.add(item.name)


class _ProtobufDecoder:
    def __init__(self, data: bytes, full_name: str):
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
        try:
            descriptor_set = descriptor_pb2.FileDescriptorSet.FromString(data)
            if len(descriptor_set.file) > PROTOBUF_FILES_LIMIT:
                raise MessageDecodeError("descriptor set holds too many files")
            pool = descriptor_pool.DescriptorPool()
            _add_files_in_order(pool, list(descriptor_set.file))
            self.descriptor = pool.FindMessageTypeByName(full_name)
            self.message_class = message_factory.GetMessageClass(self.descriptor)
        except MessageDecodeError:
            raise
        except Exception as exc:  # noqa: BLE001 - protobuf raises several error classes for a bad descriptor
            raise MessageDecodeError("descriptor set does not parse") from exc

    def fields(self):
        return list(self.descriptor.fields)

    def _value(self, field, value, depth: int, budget: ElementBudget):
        if field.type == field.TYPE_MESSAGE:
            if field.message_type.GetOptions().map_entry:
                value_field = field.message_type.fields_by_name["value"]
                budget.charge(len(value))
                return {key: self._value(value_field, item, depth, budget) for key, item in value.items()}
            if depth > DECODE_DEPTH_LIMIT:
                raise MessageDecodeError("message nests too deep")
            return self.to_dict(value, depth + 1, budget)
        if field.type == field.TYPE_BYTES:
            budget.charge(1 + len(value) // BYTES_PER_ELEMENT_CHARGE)
            return bytes(value)
        return value

    def _field_value(self, field, message, depth: int, budget: ElementBudget):
        value = getattr(message, field.name)
        is_map = field.type == field.TYPE_MESSAGE and field.message_type.GetOptions().map_entry
        repeated = getattr(field, "is_repeated", None)
        if repeated is None:
            repeated = field.label == field.LABEL_REPEATED
        if repeated and not is_map:
            # The parsed message holds a repeated field compactly; its length is charged before the list is built.
            budget.charge(len(value))
            return [self._value(field, item, depth, budget) for item in value]
        return self._value(field, value, depth, budget)

    def to_dict(self, message, depth: int, budget: ElementBudget) -> Dict[str, Any]:
        return {field.name: self._field_value(field, message, depth, budget)
                for field in message.DESCRIPTOR.fields}

    def decode(self, data: bytes, budget: ElementBudget) -> Dict[str, Any]:
        message = self.message_class()
        try:
            message.ParseFromString(data)
        except Exception as exc:  # noqa: BLE001 - google.protobuf.message.DecodeError and recursion failures
            raise MessageDecodeError("message does not decode") from exc
        return self.to_dict(message, 0, budget)


def _refuse_constant(_name):
    raise ValueError("non-finite number")


class ChannelDecoder:
    """One channel: ``columns`` lists ``(column name, raw field name, as_length)`` in the inferred order, and
    ``decode(data, budget)`` returns ``{column name: value}`` (``as_length`` columns hold the byte length)."""

    def __init__(self, schema_name: str, encoding: str, data: bytes):
        self.columns: List[Tuple[str, str, bool]] = []
        self._decode: Optional[Callable[[bytes, ElementBudget], Dict[str, Any]]] = None
        taken = set(EXTRACTOR_COLUMNS) | {name for name, _ in ENVELOPE_COLUMNS}
        self._counters: Dict[str, int] = {}
        if len(data) > SCHEMA_BYTES_LIMIT:
            return  # inference declares such a topic with its envelope only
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
        name = sanitise_name_linear(raw_name + BYTES_SUFFIX if as_length else raw_name, taken, position,
                                    self._counters)
        taken.add(name)
        self.columns.append((name, raw_name, as_length))

    @staticmethod
    def _decode_json(data: bytes, budget: ElementBudget) -> Dict[str, Any]:
        if len(data) > JSON_MESSAGE_BYTES_LIMIT:
            raise MessageDecodeError("JSON message is larger than its bound")
        budget.charge(1 + len(data) // BYTES_PER_ELEMENT_CHARGE)
        try:
            value = json.loads(data.decode("utf-8"), parse_constant=_refuse_constant)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise MessageDecodeError("message is not JSON") from exc
        if not isinstance(value, dict):
            raise MessageDecodeError("message is not a JSON object")
        return value

    def decode(self, data: bytes, budget: Optional[ElementBudget] = None) -> Dict[str, Any]:
        if self._decode is None or not self.columns:
            return {}
        decoded = self._decode(data, budget or ElementBudget())
        row: Dict[str, Any] = {}
        for name, raw_name, as_length in self.columns:
            value = decoded.get(raw_name)
            if as_length:
                row[name] = len(value) if isinstance(value, (bytes, bytearray, str, list)) else None
            else:
                row[name] = value
        return row
