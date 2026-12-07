# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Terms of a keyword search text, and the case-insensitive "contains" clauses built from them.

Used by the request models (the term cap, answered 400 before any query is built) and by the search
handler's query builders (``handlers/osSemanticSearch/search.py``).

A keyword search text is read as terms combined by OR (the any-word rule, #1273):

* a span wrapped in exactly one pair of double quotes, opened at the start of the text or after
  whitespace and closed before whitespace or the end, is a phrase (#1309);
* every other whitespace-separated token is a word. An unbalanced quote, empty quotes and a quote inside
  a word stay literal characters, the rule #1299 applies to metadata values.

The `.keyword` subfields and the flat_object `._value` fields hold whole values as case-sensitive keyword
terms, so a "contains" test on them needs a case-insensitive clause (#1302). There are two forms, and
``KEYWORD_CASE_FORM`` is the one place that picks which the query builders send:

* ``wildcard``: ``{"wildcard": {field: {"value": "*term*", "case_insensitive": true}}}``;
* ``regexp``: the same match as a ``regexp`` query with a character class per letter
  (``.*[nN][oO][tT][eE].*``), for an engine on which the wildcard form is refused or ignored.

Both forms are for the `.keyword` subfields, on which they work on every engine VAMS supports (measured in the
#2310 spike). Neither works on a flat_object ``<root>._value`` on OpenSearch 3.x, so a metadata or attribute value
is matched on the lower-cased copy fields the indexers write (``common/indexing/valueCopies.py``): a plain
case-sensitive ``wildcard`` on the copy field with the lower-cased term (``value_copy_contains_clause``).
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Tuple

# Distinct terms one search text may hold. Each term expands to about 24 clauses on the file index (10 text
# fields, 10 `.keyword` fields, 2 flat_object `_value` clauses and 2 lower-cased copy clauses), and OpenSearch
# refuses a query above its max_clause_count (1,024 by default): measured live, 46 words was the most the file
# index took with no other filter (#2310 S1). 40 words use about 960 clauses and leave room for the filters.
MAX_SEARCH_TERMS = 40

TOO_MANY_TERMS_MESSAGE = (
    f"The search text has more than {MAX_SEARCH_TERMS} distinct words or phrases; "
    f"use {MAX_SEARCH_TERMS} or fewer."
)

# OpenSearch counts the clauses of the whole query tree against max_clause_count (1,024 by default), so the
# per-field cap above is not enough on its own: a keyword text, a metadata value or metadata query, tags, field
# filters and the caller's permission filter add up (#2362). The finished query of each index is counted, and a
# request over the budget is a 400 before the engine sees it. The budget is the engine limit less a reserve for
# clauses the engine adds itself. 40 keyword terms alone (about 962 clauses on the file index) stay inside it.
MAX_QUERY_CLAUSES = 1000

TOO_MANY_CLAUSES_MESSAGE = (
    "The search is too large for the search engine: {fields} {verb} too many words, phrases, tags "
    "or filters. Use fewer of them, or search in separate requests."
)

# Leaf query types: one clause each
_LEAF_QUERY_TYPES = {
    "term", "terms", "wildcard", "regexp", "prefix", "exists", "match", "match_phrase", "range", "ids",
    "match_all", "match_none", "geo_bounding_box", "geo_shape", "geo_distance", "fuzzy",
}


def count_query_string_terms(text: str) -> int:
    """Terms of a query_string text, as the engine reads them: the text is split at whitespace that is not
    escaped with a backslash and not inside a double-quoted phrase, so ``*p0\\ x0*`` and ``"p0 x0"`` are one term
    each."""
    terms = 0
    in_term = False
    in_quotes = False
    escaped = False
    for char in text:
        if not escaped and not in_quotes and char.isspace():
            in_term = False
            continue
        if not in_term:
            terms += 1
            in_term = True
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            in_quotes = not in_quotes
    return terms


def count_query_clauses(node: Any) -> int:
    """Clauses OpenSearch counts for a query tree: one per leaf query, and one per field and term of a
    ``query_string`` (the engine expands the text over each field)."""
    if isinstance(node, list):
        return sum(count_query_clauses(item) for item in node)
    if not isinstance(node, dict):
        return 0
    total = 0
    for key, value in node.items():
        if key == "query_string" and isinstance(value, dict):
            fields = value.get("fields") or [None]
            terms = max(1, count_query_string_terms(str(value.get("query", ""))))
            total += len(fields) * terms
        elif key in _LEAF_QUERY_TYPES:
            total += 1
        else:
            total += count_query_clauses(value)
    return total


def request_fields_sent(request: Any, names: Iterable[str]) -> str:
    """The request fields that carry content, as a readable list for the message."""
    sent = [name for name in names if getattr(request, name, None)]
    if not sent:
        return "the request"
    return "`" + "`, `".join(sent) + "`" if len(sent) == 1 else "`" + "`, `".join(sent[:-1]) + "` and `" + sent[-1] + "`"


def validate_query_clauses(queries: Iterable[Dict[str, Any]], sent_fields: str = "the request") -> None:
    """Raise ValueError when any finished index query is over ``MAX_QUERY_CLAUSES``."""
    for query in queries:
        if count_query_clauses((query or {}).get("query")) > MAX_QUERY_CLAUSES:
            verb = "together hold" if sent_fields.count("`") > 2 else "holds"
            raise ValueError(TOO_MANY_CLAUSES_MESSAGE.format(fields=sent_fields, verb=verb))


KEYWORD_CASE_WILDCARD = "wildcard"
KEYWORD_CASE_REGEXP = "regexp"

# The form the query builders send. Change this line to switch every keyword-typed clause.
KEYWORD_CASE_FORM = KEYWORD_CASE_WILDCARD

# (text, is_phrase)
SearchTerm = Tuple[str, bool]


def parse_search_terms(text: str) -> List[SearchTerm]:
    """The distinct terms of ``text``, in order of first appearance, in one linear pass."""
    terms: List[SearchTerm] = []
    seen = set()

    def add(term: str, is_phrase: bool) -> None:
        key = (term, is_phrase)
        if key not in seen:
            seen.add(key)
            terms.append(key)

    length = len(text)
    index = 0
    while index < length:
        if text[index].isspace():
            index += 1
            continue
        if text[index] == '"':
            closing = text.find('"', index + 1)
            if closing != -1 and (closing + 1 == length or text[closing + 1].isspace()):
                inner = " ".join(text[index + 1:closing].split())
                if inner:
                    add(inner, True)
                    index = closing + 1
                    continue
        end = index
        while end < length and not text[end].isspace():
            end += 1
        add(text[index:end], False)
        index = end
    return terms


def count_search_terms(text: str) -> int:
    """Number of distinct terms in ``text``."""
    return len(parse_search_terms(text))


def distinct_words(text: str) -> List[str]:
    """The distinct whitespace-separated words of ``text`` (quotes are not read)."""
    return list(dict.fromkeys(text.split()))


def validate_term_count(count: int) -> None:
    """Raise ValueError (a 400 through the request models) when ``count`` exceeds the cap."""
    if count > MAX_SEARCH_TERMS:
        raise ValueError(TOO_MANY_TERMS_MESSAGE)


# --- keyword-typed clauses ------------------------------------------------------------------------

def escape_wildcard(term: str) -> str:
    """``term`` for a ``wildcard`` query value: `\\`, `*` and `?` stay literal."""
    return re.sub(r'([\\*?])', r'\\\1', term)


# Characters a Lucene regexp query reads as operators
_REGEXP_SPECIAL = set('.?+*|{}[]()"\\#@&<>~')


def regexp_contains(term: str) -> str:
    """``term`` as a Lucene regexp that matches any value containing it, ignoring case: each letter is a
    ``[xX]`` class and each operator character is escaped."""
    parts = [".*"]
    for char in term:
        if char in _REGEXP_SPECIAL:
            parts.append("\\" + char)
            continue
        lower, upper = char.lower(), char.upper()
        if len(lower) == 1 and len(upper) == 1 and lower != upper:
            parts.append(f"[{lower}{upper}]")
        else:
            parts.append(char)
    parts.append(".*")
    return "".join(parts)


def keyword_contains_clause(field: str, term: str, form: str = None) -> Dict[str, Any]:
    """One clause: ``field`` (a keyword-typed field) holds a value containing ``term``, ignoring case."""
    form = form or KEYWORD_CASE_FORM
    if form == KEYWORD_CASE_REGEXP:
        return {"regexp": {field: {"value": regexp_contains(term)}}}
    return {"wildcard": {field: {"value": f"*{escape_wildcard(term)}*", "case_insensitive": True}}}


def value_copy_contains_clause(copy_field: str, term: str) -> Dict[str, Any]:
    """One clause: the lower-cased value copy ``copy_field`` (``txt_md_values`` / ``txt_ab_values``) holds a value
    containing ``term``, ignoring case. A plain keyword field takes a case-sensitive wildcard on every engine; the
    term is lower-cased the way the indexers lower-case the copy (``str.lower``)."""
    return {"wildcard": {copy_field: {"value": f"*{escape_wildcard(term.lower())}*"}}}


def keyword_contains_clauses(fields: Iterable[str], term: str, form: str = None) -> List[Dict[str, Any]]:
    """``keyword_contains_clause`` for each of ``fields``."""
    return [keyword_contains_clause(field, term, form) for field in fields]
