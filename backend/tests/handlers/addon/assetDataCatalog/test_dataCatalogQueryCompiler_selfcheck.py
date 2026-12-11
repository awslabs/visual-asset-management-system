# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""C13: the tokenizer, the independent expected tokens and the mutation corpus."""

import dataclasses
import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from models.addon.assetDataCatalog import parse_query_body

from .dataCatalogDslStrategies import ASSET_SCOPE, CMP_I_EQ_5, GOLDEN_CASES, T, make_request

pytestmark = pytest.mark.unit

MUTATIONS = ["'", "''", "--", ";", "/*", "OR", "UNION", "SELECT", '"x"', "?", ")"]


def parsed(case):
    request, _ = parse_query_body(json.dumps(case.request))
    return request


def compiled_case(case):
    return cq.compile_query(parsed(case), case.table, case.scope, reuse_max_age_minutes=case.reuse_max_age_minutes)


def expected_for(case, compiled):
    reuse = compiled.reuse_eligible
    return [cq.expected_chunk_tokens(parsed(case), case.table, case.scope, None, reuse_eligible=reuse)]


def kinds_for(compiled, case=None):
    return list(cq.expected_parameters(parsed(case), case.table, case.scope))


def verify(compiled, case, chunk=None):
    candidate = compiled if chunk is None else dataclasses.replace(compiled, chunks=(chunk,))
    cq.verify_compiled(candidate, case.table, case.scope, expected_for(case, compiled), kinds_for(compiled, case))


@pytest.mark.parametrize("case", GOLDEN_CASES, ids=[case.id for case in GOLDEN_CASES])
def test_tokenizer_accepts_every_golden_output(case):
    compiled = compiled_case(case)
    cq.tokenize_sql(compiled.chunks[0].query_string)
    for parameter in compiled.chunks[0].parameters:
        assert len(cq.tokenize_sql(parameter)) == 1
    verify(compiled, case)


def test_tokenizer_star_only_inside_count():
    assert [token.text for token in cq.tokenize_sql("count(*)")] == ["count", "(", "*", ")"]
    for bad in ("a * b", "count(* )", "( * )x", "*", "/*", "*/", "count(a*)", "(*"):
        with pytest.raises(cq.SqlTokenError):
            cq.tokenize_sql(bad)


@pytest.mark.parametrize("text", ["--", "a -- b", "/* x */", "x */", ";", "a; b", "'a' --", "1;", "\u2028", "@", "\\", "`"])
def test_tokenizer_refuses_comments_and_terminators(text):
    with pytest.raises(cq.SqlTokenError):
        cq.tokenize_sql(text)
    case = GOLDEN_CASES[1]
    compiled = compiled_case(case)
    mutated = dataclasses.replace(compiled.chunks[0], parameters=(text,))
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        verify(compiled, case, mutated)


def test_tokenizer_keeps_data_inside_a_string_as_one_token():
    for body in ("a--b", "a;b", "a/*b", "a\u2028b", "x''y", "SELECT 1", "\\", "?"):
        token, = cq.tokenize_sql("'" + body + "'")
        assert token.kind == "STRING"


def test_tokenizer_reads_only_ascii_digits():
    with pytest.raises(cq.SqlTokenError):
        cq.tokenize_sql("\u0663")
    assert cq.tokenize_sql("-12.5")[0].kind == "NUMBER"
    assert [token.kind for token in cq.tokenize_sql("DOUBLE '5.0'")] == ["TYPED"]
    assert [token.kind for token in cq.tokenize_sql("AS DOUBLE )")] == ["WORD", "WORD", "PUNCT"]


def test_expected_tokens_do_not_use_the_renderers(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a renderer was called")

    for name in [n for n in dir(cq) if n.startswith("_render_") or n == "render_literal"]:
        monkeypatch.setattr(cq, name, boom)
    for case in GOLDEN_CASES:
        compiled_text = case.text
        reuse = case.id.startswith("reuse:")
        tokens = cq.expected_chunk_tokens(parsed(case), case.table, case.scope, None, reuse_eligible=reuse)
        assert list(tokens) == cq.tokenize_sql(compiled_text), case.id


def _boundaries(text):
    return [0] + [end for _token, _start, end in cq.tokenize_sql_spans(text)]


@pytest.mark.parametrize("case_id", ["skeleton:fi-asset", "cmp:string-quote", "text:starts-with", "map:string"])
def test_mutation_corpus_rejected_in_the_text(case_id):
    case = next(item for item in GOLDEN_CASES if item.id == case_id)
    compiled = compiled_case(case)
    text = compiled.chunks[0].query_string
    verify(compiled, case)
    count = 0
    for offset in _boundaries(text):
        for insertion in MUTATIONS:
            mutated_text = text[:offset] + f" {insertion} " + text[offset:]
            mutated = dataclasses.replace(compiled.chunks[0], query_string=mutated_text)
            with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
                verify(compiled, case, mutated)
            count += 1
    assert count > 100


@pytest.mark.parametrize("case_id", ["cmp:string-quote", "text:starts-with", "cmp:timestamp", "map:string"])
def test_mutation_corpus_rejected_around_each_parameter(case_id):
    case = next(item for item in GOLDEN_CASES if item.id == case_id)
    compiled = compiled_case(case)
    parameters = list(compiled.chunks[0].parameters)
    for index, parameter in enumerate(parameters):
        for insertion in MUTATIONS:
            for mutated_parameter in (f"{insertion} {parameter}", f"{parameter} {insertion}"):
                changed = parameters[:index] + [mutated_parameter] + parameters[index + 1:]
                mutated = dataclasses.replace(compiled.chunks[0], parameters=tuple(changed))
                with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
                    verify(compiled, case, mutated)


@pytest.mark.parametrize("parameter,kind", [
    ("'a' OR 'b'", "STRING"), ("1; DROP", "NUMBER"), ("DATE '2020-01-01' + 1", "TYPED"), ("'a'||'b'", "STRING"),
    ("(SELECT 1)", "STRING"), ("TRUE", "STRING"), ("'a'", "NUMBER"), ("5", "STRING"), ("", "STRING"),
    ("TRUE OR TRUE", "WORD"), ("NULL", "WORD"), ("DATE 'x' 'y'", "TYPED"), ("5 5", "NUMBER"),
])
def test_parameter_must_be_one_literal_of_the_expected_kind(parameter, kind):
    case = GOLDEN_CASES[1]
    compiled = compiled_case(case)
    mutated = dataclasses.replace(compiled.chunks[0], parameters=(parameter,))
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        cq.verify_compiled(compiled, case.table, case.scope, expected_for(case, compiled), [kind])
        cq.verify_compiled(dataclasses.replace(compiled, chunks=(mutated,)), case.table, case.scope,
                           expected_for(case, compiled), [kind])


def test_a_foreign_identifier_word_or_string_is_refused():
    case = GOLDEN_CASES[0]
    compiled = compiled_case(case)
    text = compiled.chunks[0].query_string
    for mutated_text in (text.replace('"relative_key"', '"secret_col"', 1), text.replace("substr", "pg_sleep", 1),
                         text.replace(case.scope.asset_key, "not hex", 1)):
        mutated = dataclasses.replace(compiled.chunks[0], query_string=mutated_text)
        with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
            verify(compiled, case, mutated)


def test_the_parameter_count_must_match_the_markers():
    case = next(item for item in GOLDEN_CASES if item.id == "inbetween:in")
    compiled = compiled_case(case)
    short = dataclasses.replace(compiled.chunks[0], parameters=compiled.chunks[0].parameters[:-1])
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        verify(compiled, case, short)


def test_compile_query_runs_the_self_check(monkeypatch):
    monkeypatch.setattr(cq, "_render_cmp", lambda *a, **k: '"i" = ? OR TRUE')
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        cq.compile_query(make_request(where=CMP_I_EQ_5), T, ASSET_SCOPE, reuse_max_age_minutes=0)


def test_compile_query_catches_a_renderer_that_widens_a_literal(monkeypatch):
    monkeypatch.setattr(cq, "_render_string", lambda value: "'" + value + "' OR '1'='1'")
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        cq.compile_query(make_request(where={"kind": "cmp", "ref": {"column": "s"}, "op": "eq", "literal": "x"}), T,
                         ASSET_SCOPE, reuse_max_age_minutes=0)
