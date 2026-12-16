# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A keyword search ignores letter case on every field kind (#1302), reads a double-quoted span as a phrase
(#1309), and answers 400 above 40 distinct terms (#2206, #2310 S1).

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
        assert not any("AB_" in str(c) or "txt_ab_values" in str(c) for c in clauses)

    def test_without_metadata_the_values_are_not_searched(self, search_module, engine, form):
        clause = _general(search_module, "maintenance", include_metadata=False)
        assert not any("._value" in str(c) or "txt_" in str(c) for c in clause["bool"]["should"])
        assert _found(clause, engine) == set()


@pytest.mark.unit
class TestTheClauseShape:
    def test_a_word_gets_a_case_insensitive_wildcard_on_every_keyword_subfield(self, search_module):
        clause = _general(search_module, "Notes")
        wildcards = {next(iter(c["wildcard"])): c["wildcard"] for c in _flat_and_keyword_clauses(clause)}
        keyword_fields = {f for f in wildcards if f.endswith(".keyword")}
        assert keyword_fields >= {"str_key.keyword", "str_assetname.keyword", "list_tags.keyword"}
        for field in keyword_fields:
            assert wildcards[field][field] == {"value": "*Notes*", "case_insensitive": True}

    def test_metadata_and_attribute_values_match_the_lower_cased_copy_and_never_a_ci_wildcard_on_value(
            self, search_module):
        """A case-insensitive wildcard or regexp on a flat_object `_value` matches nothing on OpenSearch 3.x
        (#2310 S0), so the values are matched on the plain keyword copy with the lower-cased term, and on the
        case-sensitive `_value` query_string beside it, which keeps today's matches until the re-index."""
        clause = _general(search_module, "Notes")
        should = clause["bool"]["should"]
        copies = {next(iter(c["wildcard"])): c["wildcard"] for c in should
                  if "wildcard" in c and next(iter(c["wildcard"])).startswith("txt_")}
        assert copies == {"txt_md_values": {"txt_md_values": {"value": "*notes*"}},
                          "txt_ab_values": {"txt_ab_values": {"value": "*notes*"}}}
        flat = [c["query_string"] for c in should[1:] if "query_string" in c]
        assert [q["fields"] for q in flat] == [["MD_._value"], ["AB_._value"]]
        assert all(q["query"] == "*Notes*" for q in flat)
        for entry in should:
            for kind in ("wildcard", "regexp"):
                if kind in entry:
                    assert not next(iter(entry[kind])).endswith("._value")

    def test_no_query_string_reads_a_keyword_or_flat_field(self, search_module):
        for simple in (False, True):
            clause = _general(search_module, "Notes \"maintenance log\"", simple=simple)
            # the one query_string over the analyzed text fields names no keyword or flat field
            fields = clause["bool"]["should"][0]["query_string"]["fields"]
            assert not any(f.endswith(".keyword") or f.endswith("._value") for f in fields)

    def test_the_regexp_fallback_uses_letter_classes(self, search_module, form):
        if form != "regexp":
            pytest.skip("regexp form only")
        clause = _general(search_module, "Note-1")
        regexps = [c["regexp"]["str_assetname.keyword"]["value"] for c in clause["bool"]["should"]
                   if "regexp" in c and "str_assetname.keyword" in c["regexp"]]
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
        values = [c["wildcard"]["txt_md_values"]["value"] for c in clause["bool"]["should"]
                  if "wildcard" in c and "txt_md_values" in c["wildcard"]]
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
        values = [c["wildcard"]["txt_md_values"]["value"] for c in clause["bool"]["should"]
                  if "wildcard" in c and "txt_md_values" in c["wildcard"]]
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

    def test_40_distinct_words_are_accepted(self, search_module):
        request = search_module.SimpleSearchRequestModel(query=self._words(40))
        clause = _general(search_module, request.query)
        assert clause["bool"]["should"]

    def test_41_distinct_words_are_refused_on_both_routes(self, search_module):
        for model in (search_module.SimpleSearchRequestModel, search_module.SearchRequestModel):
            with pytest.raises(Exception) as raised:
                model(query=self._words(41))
            assert "more than 40 distinct words or phrases" in str(raised.value)

    def test_repeated_words_count_once(self, search_module):
        text = " ".join(["same"] * 200)
        assert search_module.SimpleSearchRequestModel(query=text).query == text

    def test_a_phrase_counts_as_one_term(self, search_module):
        text = '"' + self._words(100) + '" ' + self._words(39)
        assert search_module.SimpleSearchRequestModel(query=text).query == text

    def test_the_contains_form_refuses_over_the_cap_with_a_400(self, search_module):
        builder = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        with pytest.raises(search_module.VAMSGeneralErrorResponse) as raised:
            builder._build_metadata_search_query(self._words(41), "value", "asset")
        assert "more than 40 distinct words or phrases" in str(raised.value)
        assert raised.value.status_code == 400
        simple = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        request = search_module.SimpleSearchRequestModel(metadataValue=self._words(41))
        with pytest.raises(search_module.VAMSGeneralErrorResponse):
            simple._build_simple_query_clause(request, ["db1"], "asset")

    def test_the_clauses_of_40_terms_stay_under_the_engine_limit(self, search_module):
        """Counted as OpenSearch counts them: every leaf clause of the tree (a query_string counts one per field
        it expands to), 1,024 by default. Live, 46 words was the most the file index took with no filter, about 22
        clauses a term; 40 terms x 24 leaves 64 for the filters and the authorization clauses."""
        def leaves(node):
            if "bool" in node:
                return sum(leaves(c) for part in node["bool"].values() if isinstance(part, list) for c in part)
            if "query_string" in node:
                return len(node["query_string"]["fields"])
            return 1

        for index_type, per_term_max in (("file", 24), ("asset", 22)):
            one = leaves(_general(search_module, "word", index_type))
            assert one <= per_term_max, (index_type, one)
            assert one * 40 + 64 <= 1024, (index_type, one)


@pytest.mark.unit
class TestHighlightsAndExplanationsNameValueMatches:
    """D4 of the #2310 round 2 review: a metadata or attribute match is found on the lower-cased copy field, so
    the copy is highlighted and the explanation names it in plain words."""

    def test_both_highlight_configs_ask_for_the_copies(self, search_module):
        dual = search_module.DualIndexQueryBuilder(search_module.DatabaseAccessManager())
        simple = search_module.SimpleSearchQueryBuilder(search_module.DatabaseAccessManager())
        for build in (dual._build_highlight_config, simple._build_simple_highlight_config):
            assert "txt_md_values" in build("asset")["fields"]
            assert "txt_ab_values" not in build("asset")["fields"]
            assert {"txt_md_values", "txt_ab_values"} <= set(build("file")["fields"])

    def test_the_explanation_names_a_metadata_and_an_attribute_match(self, search_module):
        processor = search_module.DualIndexResponseProcessor(search_module.DatabaseAccessManager())
        hit = {"_index_type": "file", "_source": {}, "_score": 1.0,
               "highlight": {"txt_md_values": ["operator notes"], "txt_ab_values": ["night notes"],
                             "str_key": ["notes"]}}
        request = search_module.SearchRequestModel(query="notes", explainResults=True)
        explanation = processor._add_search_explanation(hit, request)["explanation"]
        assert explanation["matched_fields"] == ["metadata value", "attribute value", "str_key"]
        assert explanation["match_reasons"]["metadata value"] == "Matched a metadata value"
        assert explanation["match_reasons"]["attribute value"] == "Matched an attribute value"
        assert "txt_md_values" not in str(explanation) and "txt_ab_values" not in str(explanation)

    def test_a_core_field_match_is_explained_as_before(self, search_module):
        processor = search_module.DualIndexResponseProcessor.__new__(search_module.DualIndexResponseProcessor)
        processor.field_classifier = search_module.FieldClassifier()
        hit = {"_index_type": "file", "_source": {}, "highlight": {"str_key": ["notes"]}}
        explanation = processor._add_search_explanation(
            hit, search_module.SearchRequestModel(query="notes", explainResults=True))["explanation"]
        assert explanation["match_reasons"] == {"str_key": "Matched core file field 'str_key'"}


@pytest.mark.unit
class TestRequestClauseBudget:
    """The finished query of each index is held under the engine's clause limit, so a request that adds up
    over it is a 400 naming the fields sent, not an engine failure (#2362)."""

    CLAIMS = {"tokens": ["budget-user"], "roles": []}

    def _words(self, count, prefix="w"):
        return " ".join(f"{prefix}{i}" for i in range(count))

    def _manager(self):
        from unittest.mock import MagicMock
        manager = MagicMock()
        manager.get_accessible_databases.return_value = ["db1"]
        return manager

    def _simple(self, search_module, **fields):
        builder = search_module.SimpleSearchQueryBuilder(self._manager())
        return builder.build_simple_dual_index_queries(search_module.SimpleSearchRequestModel(**fields), self.CLAIMS)

    def _full(self, search_module, **fields):
        builder = search_module.DualIndexQueryBuilder(self._manager())
        return builder.build_dual_index_queries(search_module.SearchRequestModel(**fields), self.CLAIMS)

    def _refused(self, search_module, build, **fields):
        with pytest.raises(search_module.VAMSGeneralErrorResponse) as raised:
            build(search_module, **fields)
        assert raised.value.status_code == 400
        assert "too large for the search engine" in str(raised.value)
        return str(raised.value)

    def _largest(self, queries):
        from common.searchTerms import count_query_clauses
        return max(count_query_clauses(q["query"]) for q in queries)

    def test_40_words_and_40_value_words_are_a_400_naming_both_fields(self, search_module):
        message = self._refused(search_module, self._simple, query=self._words(40), metadataValue=self._words(40, "v"))
        assert "`query` and `metadataValue`" in message

    def test_each_field_alone_at_its_cap_is_accepted(self, search_module):
        assert self._largest(self._simple(search_module, query=self._words(40))) <= 1000
        self._simple(search_module, metadataValue=self._words(40, "v"))

    def test_40_words_with_one_metadata_filter_row_is_accepted(self, search_module):
        # The web Search page sends this; it worked before the budget (#2362 D1)
        self._simple(search_module, query=self._words(40), metadataKey="Plant", metadataValue="")
        self._simple(search_module, query=self._words(40), metadataValue="x")

    def test_the_boundary_is_the_clause_count_not_a_word_count(self, search_module):
        # 40 words use 962 clauses on the file index and a value word 4: 9 fit under 1,000, 10 do not
        queries = self._simple(search_module, query=self._words(40), metadataValue=self._words(9, "v"))
        assert 990 < self._largest(queries) <= 1000
        self._refused(search_module, self._simple, query=self._words(40), metadataValue=self._words(10, "v"))

    def test_tags_count_toward_the_budget(self, search_module):
        # Live on the base build: 40 words and 64 tags was an engine max_clause_count 500 (#2362 F2)
        tags = [f"t{i}" for i in range(64)]
        message = self._refused(search_module, self._simple, query=self._words(40), tags=tags)
        assert "`query` and `tags`" in message
        self._simple(search_module, query=self._words(40), tags=tags[:38])

    def test_field_filters_count_toward_the_budget(self, search_module):
        self._simple(search_module, query=self._words(40), assetName="pump", fileKey="a/b.txt")
        self._refused(search_module, self._simple, query=self._words(40), assetName="pump",
                      tags=[f"t{i}" for i in range(60)])

    def test_the_complex_route_prices_metadata_query_by_its_parsed_terms(self, search_module):
        # A field:value pair is about one clause: 250 AND pairs alone were refused by the first budget
        def pairs(count):
            return " AND ".join(f"key{i}:val{i}" for i in range(count))
        self._full(search_module, metadataQuery=pairs(250), metadataSearchMode="both")
        queries = self._full(search_module, query=self._words(40), metadataQuery=pairs(30), metadataSearchMode="both")
        assert self._largest(queries) <= 1000
        self._refused(search_module, self._full, query=self._words(40), metadataQuery=pairs(60),
                      metadataSearchMode="both")

    def test_the_complex_route_refuses_what_adds_up_over_the_budget(self, search_module):
        message = self._refused(search_module, self._full, query=self._words(40),
                                metadataQuery=self._words(40, "v"), metadataSearchMode="value")
        assert "`query` and `metadataQuery`" in message

    def test_a_message_names_only_the_fields_sent(self, search_module):
        message = self._refused(search_module, self._simple, tags=[f"t{i}" for i in range(2000)][:500],
                                metadataValue=self._words(40, "v"), query=self._words(40))
        assert "`query`, `metadataValue` and `tags`" in message

    def _phrases(self, count):
        return " ".join(f'"p{i} x{i}"' for i in range(count))

    def test_40_two_word_quoted_phrases_are_accepted(self, search_module):
        # A phrase is one term to the engine: its escaped space does not split it (#2362 D2)
        queries = self._simple(search_module, query=self._phrases(40))
        assert self._largest(queries) <= 1000
        self._full(search_module, query=self._phrases(40))

    def test_phrases_and_words_count_alike_at_the_boundary(self, search_module):
        words = self._largest(self._simple(search_module, query=self._words(40)))
        phrases = self._largest(self._simple(search_module, query=self._phrases(40)))
        assert abs(words - phrases) <= 10
        self._simple(search_module, query=self._phrases(38) + " " + self._words(2, "z"))


@pytest.mark.unit
class TestQueryStringTermCount:
    def test_escaped_whitespace_and_quoted_phrases_are_one_term(self):
        from common.searchTerms import count_query_string_terms
        assert count_query_string_terms(r"*p0\ x0* *p1\ x1*") == 2
        assert count_query_string_terms('"p0 x0" "p1 x1" w') == 3
        assert count_query_string_terms("a  b\tc") == 3
        assert count_query_string_terms("") == 0

    def test_a_single_field_message_reads_in_the_singular(self):
        from common.searchTerms import MAX_QUERY_CLAUSES, validate_query_clauses
        big = {"query": {"bool": {"must": [{"term": {"f": str(i)}} for i in range(MAX_QUERY_CLAUSES + 1)]}}}
        with pytest.raises(ValueError, match="`query` holds too many"):
            validate_query_clauses([big], "`query`")
        with pytest.raises(ValueError, match="`query` and `tags` together hold too many"):
            validate_query_clauses([big], "`query` and `tags`")

