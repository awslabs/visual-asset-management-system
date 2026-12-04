# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A keyword query of several words finds a record by its metadata (#1273).

The general query's analyzed text fields take one query_string: query_string splits its text at unescaped
whitespace into terms and, with default_operator OR, a value matches when any term does. A metadata or
attribute value (the flat-object ``_value`` subfield) and every ``.keyword`` subfield are keyword-typed:
the whole value, a sentence included, is one term, and a wildcard term must match all of it. Wrapping the
whole query (``*maintenance log*``) therefore asked for a value ending in ``maintenance`` or starting with
``log``. Each word is wrapped on its own in the query_string, and each term gets its own case-insensitive
wildcard clause on the keyword-typed fields (#1302). The model below applies those rules to keyword values;
the values are the ones a test deployment's pipeline wrote on a file that each word alone found and the
phrase did not.
"""

import re

import pytest

from backend.tests.handlers.authz.search_authz_harness import load_search_module

KEYWORDS = ("operator notes, night shift, maintenance log, conveyor belt, gearbox, robot gripper, pump, "
            "industrial equipment, shift log, equipment monitoring, maintenance record, facility operations")
TITLE = "Operator Notes - Night Shift 2026-10-29"


@pytest.fixture(scope="module")
def search_module():
    return load_search_module("search_under_test_multi_word")


def _terms(text):
    """query_string's terms: the text split at whitespace that is not escaped."""
    terms, current, i = [], "", 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            current += text[i:i + 2]
            i += 2
            continue
        if ch.isspace():
            if current:
                terms.append(current)
            current = ""
        else:
            current += ch
        i += 1
    if current:
        terms.append(current)
    return terms


def _wildcard(term, lower=False):
    out, i = [], 0
    while i < len(term):
        ch = term[i]
        if ch == "\\" and i + 1 < len(term):
            out.append(re.escape(term[i + 1].lower() if lower else term[i + 1]))
            i += 2
            continue
        out.append("(?s:.*)" if ch == "*" else "(?s:.)" if ch == "?" else re.escape(ch.lower() if lower else ch))
        i += 1
    return re.compile("".join(out))


def _general(module, query, index_type="file", simple=False):
    if simple:
        builder = module.SimpleSearchQueryBuilder(module.DatabaseAccessManager())
        request = module.SimpleSearchRequestModel(query=query)
        return builder._build_simple_query_clause(request, ["db1"], index_type)["bool"]["must"][0]
    builder = module.DualIndexQueryBuilder(module.DatabaseAccessManager())
    return builder._build_general_search_query(query, True, index_type)


def _matches_keyword_value(general, value):
    """Whether the wildcard clauses of a general query on the `.keyword` fields (``case_insensitive``) and on
    the lower-cased value copies (a plain keyword, the term lower-cased) match one whole keyword value."""
    clauses = [c["wildcard"] for c in general["bool"]["should"] if "wildcard" in c]
    assert clauses
    for clause in clauses:
        (field, spec), = clause.items()
        assert spec.get("case_insensitive", False) is (not field.startswith("txt_"))
    return any(_wildcard(spec["value"], lower=True).fullmatch(value.lower())
               for clause in clauses for spec in clause.values())


@pytest.mark.unit
class TestAPhraseFindsTheValueItsWordsFind:
    @pytest.mark.parametrize("simple", [False, True])
    @pytest.mark.parametrize("query,value", [
        ("maintenance log", KEYWORDS),
        ("Operator Notes", TITLE),
        ("night conveyor", KEYWORDS),
    ])
    def test_the_phrase_matches(self, search_module, simple, query, value):
        # each word alone matches, so the phrase must too
        for word in query.split():
            assert _matches_keyword_value(_general(search_module, word, simple=simple), value)
        assert _matches_keyword_value(_general(search_module, query, simple=simple), value)

    @pytest.mark.parametrize("simple", [False, True])
    def test_a_record_matching_any_one_word_is_found(self, search_module, simple):
        """The words are alternatives: one matching word is enough."""
        assert _matches_keyword_value(_general(search_module, "zzz-not-there gearbox", simple=simple), KEYWORDS)
        assert not _matches_keyword_value(_general(search_module, "zzz qqq"), KEYWORDS)

    def test_each_word_is_wrapped_on_its_own(self, search_module):
        for simple in (False, True):
            for index_type in ("asset", "file"):
                general = _general(search_module, "maintenance  log", index_type, simple=simple)
                text = general["bool"]["should"][0]["query_string"]
                assert text["query"] == "*maintenance* *log*"
                assert text["default_operator"] == "OR"
                values = {c["wildcard"]["str_assetname.keyword"]["value"] for c in general["bool"]["should"]
                          if "wildcard" in c and "str_assetname.keyword" in c["wildcard"]}
                assert values == {"*maintenance*", "*log*"}


@pytest.mark.unit
class TestTheWordsStayLiteral:
    def _terms_of(self, search_module, query):
        general = _general(search_module, query)
        return (general["bool"]["should"][0]["query_string"]["query"],
                [c["wildcard"]["str_assetname.keyword"]["value"] for c in general["bool"]["should"]
                 if "wildcard" in c and "str_assetname.keyword" in c["wildcard"]])

    def test_a_single_word_is_unchanged(self, search_module):
        assert self._terms_of(search_module, "pump") == ("*pump*", ["*pump*"])

    def test_wildcards_and_operators_are_literal(self, search_module):
        text, wildcards = self._terms_of(search_module, "a*b c? (x) AND")
        assert text == "*a\\*b* *c\\?* *\\(x\\)* *AND*"
        assert wildcards == ["*a\\*b*", "*c\\?*", "*(x)*", "*AND*"]
        assert not _wildcard(wildcards[0]).fullmatch("aXXb")
        assert _wildcard(wildcards[0]).fullmatch("xa*by")

    def test_a_repeated_word_is_asked_once(self, search_module):
        assert self._terms_of(search_module, "log log  pump log") == ("*log* *pump*", ["*log*", "*pump*"])

    def test_a_blank_query_matches_any_value_as_before(self, search_module):
        assert _general(search_module, "   ")["query_string"]["query"] == "*"
