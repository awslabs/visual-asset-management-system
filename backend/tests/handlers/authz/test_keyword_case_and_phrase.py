# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A keyword search ignores letter case on every field kind (#1302), reads a double-quoted span as a phrase
(#1309), and answers 400 above 64 distinct terms (#2206).

The `.keyword` subfields and the flat_object `._value` fields hold whole values as case-sensitive terms, so
the builders send a case-insensitive ``wildcard`` clause per term on them. Each case runs the real
builders and reads the clauses with the in-memory model of both engines (``query_string_oracle``), over
records whose values differ from the typed text only in case. The ``regexp`` form (the fallback that
``common.searchTerms.KEYWORD_CASE_FORM`` selects) must find the same records.
"""

import sys

import pytest

from backend.tests.handlers.authz import query_string_oracle as oracle
from backend.tests.handlers.authz.search_authz_harness import load_search_module

PUMP = {
    "str_key": "/Notes/plan.txt",
    "str_assetname": "Gearbox-V2",
    "str_description": "Pump station overview",
    "MD_": {"Remark": "Operator Notes", "log": "Daily maintenance log"},
    "AB_": {"Shift": "Night NOTES"},
}
OTHER = {"str_key": "/readme.md", "str_assetname": "Valve", "MD_": {"Remark": "meeting notes"}, "AB_": {}}
NOTHING = {"str_key": "/x.bin", "str_assetname": "Other", "MD_": {"Remark": "unrelated"}, "AB_": {}}
RECORDS = {"pump": PUMP, "other": OTHER, "nothing": NOTHING}


@pytest.fixture(scope="module")
def search_module():
    return load_search_module("search_under_test_keyword_case")


@pytest.fixture(params=oracle.ENGINES)
def engine(request, search_module, monkeypatch):
    monkeypatch.setattr(search_module, "opensearch_type", request.param)
    return request.param


@pytest.fixture(params=["wildcard", "regexp"])
def form(request, monkeypatch):
    monkeypatch.setattr(sys.modules["common.searchTerms"], "KEYWORD_CASE_FORM", request.param)
    return request.param


def _general(module, query, index_type="file", simple=False, include_metadata=True):
    if simple:
        builder = module.SimpleSearchQueryBuilder(module.DatabaseAccessManager())
        request = module.SimpleSearchRequestModel(query=query)
        return builder._build_simple_query_clause(request, ["db1"], index_type)["bool"]["must"][0]
    builder = module.DualIndexQueryBuilder(module.DatabaseAccessManager())
    return builder._build_general_search_query(query, include_metadata, index_type)


def _found(clause, engine):
    return {name for name, doc in RECORDS.items() if oracle.clause_matches(clause, doc, engine)}


def _flat_and_keyword_clauses(clause):
    return [c for c in clause["bool"]["should"] if "wildcard" in c or "regexp" in c]


@pytest.mark.unit
class TestCaseIsIgnored:
    @pytest.mark.parametrize("simple", [False, True])
    @pytest.mark.parametrize("text", ["notes", "Notes", "NOTES", "nOtEs"])
    def test_every_case_finds_the_same_records(self, search_module, engine, form, simple, text):
        assert _found(_general(search_module, text, simple=simple), engine) == {"pump", "other"}

    @pytest.mark.parametrize("text", ["gearbox-v2", "GEARBOX-V2", "arbox-v"])
    def test_a_hyphenated_keyword_substring_ignores_case(self, search_module, engine, form, text):
        assert _found(_general(search_module, text), engine) == {"pump"}

    def test_attribute_values_ignore_case_on_files_only(self, search_module, engine, form):
        assert _found(_general(search_module, "night shift"), engine) == {"pump"}
        # an asset has no AB_ field, so only the metadata values answer
        clauses = _flat_and_keyword_clauses(_general(search_module, "night", "asset"))
        assert not any("AB_._value" in str(c) for c in clauses)

    def test_without_metadata_the_values_are_not_searched(self, search_module, engine, form):
        clause = _general(search_module, "maintenance", include_metadata=False)
        assert not any("._value" in str(c) for c in clause["bool"]["should"])
        assert _found(clause, engine) == set()


@pytest.mark.unit
class TestTheClauseShape:
    def test_a_word_gets_a_case_insensitive_wildcard_on_every_keyword_typed_field(self, search_module):
        clause = _general(search_module, "Notes")
        wildcards = {next(iter(c["wildcard"])): c["wildcard"] for c in _flat_and_keyword_clauses(clause)}
        assert set(wildcards) >= {"str_key.keyword", "str_assetname.keyword", "list_tags.keyword",
                                  "MD_._value", "AB_._value"}
        for field, body in wildcards.items():
            assert body[field] == {"value": "*Notes*", "case_insensitive": True}

    def test_no_query_string_reads_a_keyword_or_flat_field(self, search_module):
        for simple in (False, True):
            clause = _general(search_module, "Notes \"maintenance log\"", simple=simple)
            for entry in clause["bool"]["should"]:
                if "query_string" in entry:
                    fields = entry["query_string"]["fields"]
                    assert not any(f.endswith(".keyword") or f.endswith("._value") for f in fields)

    def test_the_regexp_fallback_uses_letter_classes(self, search_module, form):
        if form != "regexp":
            pytest.skip("regexp form only")
        clause = _general(search_module, "Note-1")
        regexps = [c["regexp"]["MD_._value"]["value"] for c in clause["bool"]["should"]
                   if "regexp" in c and "MD_._value" in c["regexp"]]
        assert regexps == [".*[nN][oO][tT][eE]-1.*"]


@pytest.mark.unit
class TestPhrases:
    @pytest.mark.parametrize("simple", [False, True])
    def test_a_quoted_phrase_is_found_where_its_words_are_adjacent(self, search_module, engine, form, simple):
        clause = _general(search_module, '"maintenance log"', simple=simple)
        assert _found(clause, engine) == {"pump"}

    def test_the_phrase_has_no_escaped_quotes_and_one_phrase_query_on_the_text_fields(self, search_module):
        clause = _general(search_module, '"maintenance log"')
        text = clause["bool"]["should"][0]["query_string"]
        assert text["query"] == '"maintenance log"'
        assert '\\"' not in text["query"]
        values = [c["wildcard"]["MD_._value"]["value"] for c in clause["bool"]["should"]
                  if "wildcard" in c and "MD_._value" in c["wildcard"]]
        assert values == ["*maintenance log*"]

    def test_a_phrase_with_other_words_combines_by_or(self, search_module, engine, form):
        # owner decision 44: `"maintenance log" valve` matches the phrase or the word
        assert _found(_general(search_module, '"maintenance log" valve'), engine) == {"pump", "other"}

    def test_a_phrase_does_not_match_words_that_are_not_adjacent(self, search_module, engine, form):
        assert _found(_general(search_module, '"log maintenance"'), engine) == set()

    def test_two_phrases_and_a_word_are_three_terms(self, search_module):
        clause = _general(search_module, '"a b" c "d e"')
        assert clause["bool"]["should"][0]["query_string"]["query"] == '"a b" *c* "d e"'

    @pytest.mark.parametrize("text, literal", [
        ('"abc', '*\\"abc*'),         # unbalanced: a literal quote
        ('""', '*\\"\\"*'),           # empty quotes: literal
        ('a"b c', '*a\\"b* *c*'),     # a quote inside a word: literal
        ('"abc"d', '*\\"abc\\"d*'),   # the closing quote must end the token
    ])
    def test_unbalanced_empty_and_inner_quotes_stay_literal(self, search_module, text, literal):
        clause = _general(search_module, text)
        assert clause["bool"]["should"][0]["query_string"]["query"] == literal

    def test_star_and_question_mark_in_a_phrase_are_literal(self, search_module, engine, form):
        clause = _general(search_module, '"a*b"')
        assert clause["bool"]["should"][0]["query_string"]["query"] == '"a\\*b"'
        values = [c["wildcard"]["MD_._value"]["value"] for c in clause["bool"]["should"]
                  if "wildcard" in c and "MD_._value" in c["wildcard"]]
        assert values == ["*a\\*b*"] or form == "regexp"
        assert _found(clause, engine) == set()

    def test_operator_words_stay_literal(self, search_module):
        clause = _general(search_module, 'AND "NOT OR"')
        assert clause["bool"]["should"][0]["query_string"]["query"] == '*AND* "NOT OR"'

    def test_inner_whitespace_of_a_phrase_collapses(self, search_module, engine, form):
        assert _found(_general(search_module, '"maintenance   log"'), engine) == {"pump"}


@pytest.mark.unit
class TestMetadataContainsIgnoresCase:
    """NF1: the metadata "contains" filters ignore case; `=` style and quoted values stay exact."""

    def _metadata(self, module, value, mode="value", index_type="file"):
        builder = module.DualIndexQueryBuilder(module.DatabaseAccessManager())
        return builder._build_metadata_search_query(value, mode, index_type)

    def _simple_value(self, module, value, index_type="file"):
        builder = module.SimpleSearchQueryBuilder(module.DatabaseAccessManager())
        request = module.SimpleSearchRequestModel(metadataValue=value)
        (clause,) = builder._build_simple_query_clause(request, ["db1"], index_type)["bool"]["must"]
        return clause

    @pytest.mark.parametrize("text", ["notes", "NOTES", "operator NOTES"])
    def test_value_mode_ignores_case(self, search_module, engine, form, text):
        expected = {"pump"} if " " in text else {"pump", "other"}
        assert _found(self._metadata(search_module, text), engine) == expected

    @pytest.mark.parametrize("text", ["operator notes", "OPERATOR", "night notes"])
    def test_the_simple_metadata_value_contains_form_ignores_case(self, search_module, engine, form, text):
        assert "pump" in _found(self._simple_value(search_module, text), engine)

    def test_every_word_is_still_required(self, search_module, engine, form):
        assert _found(self._simple_value(search_module, "operator zzz"), engine) == set()

    def test_a_quoted_value_stays_exact(self, search_module, engine):
        clause = self._simple_value(search_module, '"operator notes"')
        assert "query_string" in clause
        assert _found(clause, engine) == set()
        assert _found(self._simple_value(search_module, '"Operator Notes"'), engine) == {"pump"}

    def test_a_wildcard_value_stays_exact_case(self, search_module, engine):
        assert _found(self._simple_value(search_module, "Operator*"), engine) == {"pump"}
        assert _found(self._simple_value(search_module, "operator*"), engine) == set()

    def test_both_mode_exact_value_stays_exact(self, search_module, engine):
        clause = self._metadata(search_module, "Operator Notes", "both")
        assert "query_string" in clause
        assert _found(clause, engine) == {"pump"}
        assert _found(self._metadata(search_module, "operator notes", "both"), engine) == set()


@pytest.mark.unit
class TestTermCap:
    def _words(self, count):
        return " ".join(f"w{i}" for i in range(count))

    def test_64_distinct_words_are_accepted(self, search_module):
        request = search_module.SimpleSearchRequestModel(query=self._words(64))
        clause = _general(search_module, request.query)
        assert clause["bool"]["should"]

    def test_65_distinct_words_are_refused_on_both_routes(self, search_module):
        for model in (search_module.SimpleSearchRequestModel, search_module.SearchRequestModel):
            with pytest.raises(Exception) as raised:
                model(query=self._words(65))
            assert "more than 64 distinct words" in str(raised.value)

    def test_repeated_words_count_once(self, search_module):
        text = " ".join(["same"] * 200)
        assert search_module.SimpleSearchRequestModel(query=text).query == text

    def test_a_phrase_counts_as_one_term(self, search_module):
        text = '"' + self._words(100) + '" ' + self._words(63)
        assert search_module.SimpleSearchRequestModel(query=text).query == text

    def test_the_contains_form_refuses_over_the_cap_with_a_400(self, search_module):
        builder = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        with pytest.raises(search_module.VAMSGeneralErrorResponse) as raised:
            builder._build_metadata_search_query(self._words(65), "value", "asset")
        assert "more than 64 distinct words" in str(raised.value)
        assert raised.value.status_code == 400
        simple = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        request = search_module.SimpleSearchRequestModel(metadataValue=self._words(65))
        with pytest.raises(search_module.VAMSGeneralErrorResponse):
            simple._build_simple_query_clause(request, ["db1"], "asset")

    def test_the_clause_fan_out_per_term_is_bounded(self, search_module):
        """Each term adds one wildcard per keyword-typed field and one text-field expansion per text field
        (about 22 on the file index). MAX_SEARCH_TERMS x that fan-out is what OpenSearch's max_clause_count
        (1,024 by default) limits; the live check in the plan sends 64 words (planning DEV-HANDOFF, S1)."""
        clause = _general(search_module, "word")
        keyword_typed = len([c for c in clause["bool"]["should"] if "wildcard" in c])
        text_fields = len(clause["bool"]["should"][0]["query_string"]["fields"])
        assert keyword_typed + text_fields <= 24
