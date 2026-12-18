# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Hive type parser for the Asset Data Catalog (spec 5.2, 8.3 C2). Pure: standard library only, so the catalog
pipeline vendors this file byte for byte (``backendPipelines/system/assetDataCatalog/lambda/
dataCatalogGlueTypes.py``) and a parity test keeps the two equal.

The grammar is the ``type`` pattern of ``schema.json`` v1: ``boolean tinyint smallint int bigint float double
string binary date timestamp``, ``decimal(p,s)`` with ``1 <= p <= 38`` and ``0 <= s <= p``, ``array<T>``,
``map<K,V>`` (a scalar key) and ``struct<name:T,...>``. Whitespace is not allowed anywhere, the text is lower
case, and the nesting depth is at most ``MAX_NESTING_DEPTH``. A scalar has depth 0 and each ``array``, ``map``
or ``struct`` adds 1.
"""

import re
from dataclasses import dataclass
from typing import Optional, Tuple

MAX_NESTING_DEPTH = 4
MAX_TYPE_CHARS = 2048
MAX_STRUCT_FIELDS = 512

SCALAR_TYPES = frozenset(
    ("boolean", "tinyint", "smallint", "int", "bigint", "float", "double", "string", "binary", "date",
     "timestamp"))

_FIELD_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,127}\Z")
_DECIMAL = re.compile(r"decimal\(([1-9][0-9]?),([0-9]{1,2})\)")


class HiveTypeError(ValueError):
    """The text is not a Hive type this catalog accepts. The message never echoes the text."""


@dataclass(frozen=True)
class HiveType:
    """``kind`` is a scalar name, ``decimal``, ``array``, ``map`` or ``struct``. ``params`` holds a decimal's
    ``(precision, scale)``. ``children`` holds the element type, the key and value types, or the field types.
    ``field_names`` holds a struct's field names in order. ``depth`` is the nesting depth."""

    kind: str
    params: Tuple[int, ...] = ()
    children: Tuple["HiveType", ...] = ()
    depth: int = 0
    field_names: Tuple[str, ...] = ()


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0

    def _fail(self, reason: str):
        raise HiveTypeError(f"invalid Hive type: {reason}")

    def _peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def _expect(self, character: str):
        if self._peek() != character:
            self._fail(f"expected '{character}'")
        self.pos += 1

    def _word(self) -> str:
        start = self.pos
        while self.pos < len(self.text) and (self.text[self.pos].isascii()
                                             and (self.text[self.pos].islower() or self.text[self.pos].isdigit()
                                                  or self.text[self.pos] == "_")):
            self.pos += 1
        return self.text[start:self.pos]

    def parse_type(self, level: int) -> HiveType:
        if self.text.startswith("decimal(", self.pos):
            match = _DECIMAL.match(self.text, self.pos)
            if match is None:
                self._fail("malformed decimal")
            precision, scale = int(match.group(1)), int(match.group(2))
            if precision > 38 or scale > precision:
                self._fail("decimal precision or scale out of range")
            self.pos = match.end()
            return HiveType("decimal", (precision, scale), (), 0)
        word = self._word()
        if word in SCALAR_TYPES:
            return HiveType(word)
        if word == "array":
            self._enter(level)
            self._expect("<")
            element = self.parse_type(level + 1)
            self._expect(">")
            return HiveType("array", (), (element,), element.depth + 1)
        if word == "map":
            self._enter(level)
            self._expect("<")
            key = self.parse_type(level + 1)
            if key.kind not in SCALAR_TYPES:
                self._fail("a map key must be a scalar type")
            self._expect(",")
            value = self.parse_type(level + 1)
            self._expect(">")
            return HiveType("map", (), (key, value), max(key.depth, value.depth) + 1)
        if word == "struct":
            self._enter(level)
            self._expect("<")
            names = []
            children = []
            while True:
                name = self._word()
                if not _FIELD_NAME.match(name):
                    self._fail("bad struct field name")
                self._expect(":")
                names.append(name)
                children.append(self.parse_type(level + 1))
                if len(children) > MAX_STRUCT_FIELDS:
                    self._fail("too many struct fields")
                if self._peek() == ",":
                    self.pos += 1
                    continue
                break
            self._expect(">")
            if len(set(names)) != len(names):
                self._fail("duplicate struct field name")
            return HiveType("struct", (), tuple(children), max(child.depth for child in children) + 1,
                            tuple(names))
        self._fail("unknown type")

    def _enter(self, level: int):
        # A container opened at ``level`` makes the type at least ``level + 1`` deep: refuse early, so a long run
        # of ``array<`` never recurses past the limit.
        if level + 1 > MAX_NESTING_DEPTH:
            self._fail("nesting is too deep")


def parse_hive_type(text: str) -> HiveType:
    """Parse ``text``. Raises ``HiveTypeError`` for anything the grammar does not accept, including a type
    nested deeper than ``MAX_NESTING_DEPTH``."""
    if not isinstance(text, str) or not text or len(text) > MAX_TYPE_CHARS:
        raise HiveTypeError("invalid Hive type: empty or too long")
    parser = _Parser(text)
    result = parser.parse_type(0)
    if parser.pos != len(text):
        raise HiveTypeError("invalid Hive type: trailing text")
    if result.depth > MAX_NESTING_DEPTH:
        raise HiveTypeError("invalid Hive type: nesting is too deep")
    return result


def try_parse_hive_type(text: str) -> Optional[HiveType]:
    """``parse_hive_type`` that returns ``None`` instead of raising."""
    try:
        return parse_hive_type(text)
    except HiveTypeError:
        return None
