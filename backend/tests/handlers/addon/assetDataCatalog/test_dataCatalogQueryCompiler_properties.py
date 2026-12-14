# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The compiler properties P1 to P9 (spec 8.7), run with hostile inputs. No test takes a pytest fixture, which
``@given`` refuses."""

import dataclasses
from unittest import mock

import pytest
from hypothesis import assume, given, settings, strategies as st

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq

from .dataCatalogDslStrategies import (
    FI, HEX, T, hostile_text, insertions, parse_rendered_literal, request_literals, requests, scopes)

pytestmark = pytest.mark.unit

PROFILE = settings(derandomize=True, deadline=None, max_examples=200)


@st.composite
def cases(draw):
    table = draw(st.sampled_from([T, FI]))
    request = draw(requests(table))
    scope = draw(scopes(allow_database=table is FI))
    if table is T:  # a per-asset table is named for its asset
        table = dataclasses.replace(table, glue_table=f"a_{scope.asset_key}_t")
    return table, request, scope


def compile_case(table, request, scope, age=5):
    return cq.compile_query(request, table, scope, reuse_max_age_minutes=age)


def keys_of(table, scope):
    return None


@PROFILE
@given(cases())
def test_p1_scope_is_first_and_never_widened(case):
    table, request, scope = case
    for chunk in compile_case(table, request, scope).chunks:
        tokens = cq.tokenize_sql(chunk.query_string)
        texts = [token.text for token in tokens]
        start = texts.index("WHERE")
        assert texts[start + 1] == "("
        depth = 0
        groups = []
        for index in range(start + 1, len(tokens)):
            token = tokens[index]
            if token.text == "(":
                depth += 1
                if depth == 1:
                    groups.append(index)
            elif token.text == ")":
                depth -= 1
            elif depth == 0:
                groups.append(token.text)
                if token.text in ("GROUP", "ORDER", "LIMIT"):
                    break
        assert groups[0] == start + 1 and groups[1] == "AND" and isinstance(groups[2], int)
        assert not any(isinstance(item, str) and item in ("OR",) for item in groups[:3])
        scope_end = next(i for i in range(start + 1, len(tokens)) if texts[i] == ")" and
                         texts[start + 1:i + 1].count("(") == texts[start + 1:i + 1].count(")"))
        scope_texts = texts[start + 2:scope_end]
        assert "OR" not in scope_texts and "NOT" not in scope_texts
        assert tokens[start + 2].text in ('"db_key"', "TRUE")


@PROFILE
@given(cases())
def test_p2_no_literal_in_query_string(case):
    table, request, scope = case
    compiled = compile_case(table, request, scope)
    chunk = compiled.chunks[0]
    tokens = cq.tokenize_sql(chunk.query_string)
    texts = [token.text for token in tokens]
    group = []
    if "GROUP" in texts:  # the select positions the compiler counted: integers, in range, never request text
        start = texts.index("GROUP") + 2
        end = next(i for i in range(start, len(texts)) if texts[i] in ("ORDER", "LIMIT"))
        group = [tokens[i] for i in range(start, end)]
        positions = [token.text for token in group if token.kind == "NUMBER"]
        assert all(1 <= int(text) <= len(request.select) for text in positions)
        # a position is written only for a select item that is a map key (round 5)
        assert all(request.select[int(text) - 1].ref is not None and request.select[int(text) - 1].ref.mapKey is not None
                   for text in positions)
        group_ids = {id(token) for token in group}
    numbers = {token.text for token in tokens if token.kind == "NUMBER" and id(token) not in
               ({id(t) for t in group} if group else set())}
    assert numbers <= {str(request.limit), "0", "1", "2049"} and str(request.limit) in numbers
    assert not any(token.kind == "TYPED" for token in tokens)
    # TRUE appears only as the scope of a per-asset table and as the placeholder of a request without ``where``
    assert "FALSE" not in [token.text for token in tokens]
    assert [token.text for token in tokens].count("TRUE") == (table is not FI) + (request.where is None)
    for token in tokens:
        if token.kind == "STRING":
            content = token.text[1:-1]
            assert cq.HEX32.fullmatch(content) or content in ("", "\\") or content == str(scope.generation)
    expected = request_literals(request, table)
    assert len(expected) == len(chunk.parameters)
    parsed = [parse_rendered_literal(parameter, kind) for parameter, (_value, kind) in zip(chunk.parameters, expected)]
    assert parsed == [value for value, _kind in expected]


@PROFILE
@given(cases())
def test_p3_identifiers_quoted_and_allowed_and_markers_match(case):
    table, request, scope = case
    compiled = compile_case(table, request, scope)
    allowed = {segment for path in table.columns for segment in path.split(".")}
    allowed.update(compiled.aliases)
    allowed.update((table.glue_database, table.glue_table, "db_key", "asset_key", "$path"))
    for chunk in compiled.chunks:
        tokens = cq.tokenize_sql(chunk.query_string)
        assert all(token.text[1:-1] in allowed for token in tokens if token.kind == "QIDENT")
        assert all(token.text in cq._ALLOWED_WORDS for token in tokens if token.kind == "WORD")
        assert sum(token.kind == "PARAM" for token in tokens) == len(chunk.parameters)
        assert '"' not in chunk.query_string.replace('"', "", 0) or chunk.query_string.count('"') % 2 == 0


@PROFILE
@given(st.text(min_size=0, max_size=64), st.sampled_from(["asset", "database"]))
def test_p4_non_hex_scope_raises(text, kind):
    assume(cq.HEX32.fullmatch(text) is None)
    with pytest.raises(ValueError):
        if kind == "asset":
            cq.CompileScope("asset", "a" * 32, asset_key=text)
        else:
            cq.CompileScope("database", "a" * 32, asset_keys=("b" * 32, text))
    with pytest.raises(ValueError):
        cq.CompileScope("database", text)


@PROFILE
@given(st.text(alphabet=HEX + "'\"; \n-", min_size=32, max_size=33).filter(lambda t: len(t) == 33 or "\n" in t))
def test_p4_near_hex_scope_raises(text):
    assume(cq.HEX32.fullmatch(text) is None)
    with pytest.raises(ValueError):
        cq.CompileScope("asset", "a" * 32, asset_key=text)


@PROFILE
@given(cases())
def test_p5_no_db_key_in_and_no_or_on_db_key(case):
    table, request, scope = case
    for chunk in compile_case(table, request, scope).chunks:
        tokens = cq.tokenize_sql(chunk.query_string)
        texts = [token.text for token in tokens]
        for index, text in enumerate(texts):
            if text == '"db_key"':
                assert texts[index + 1] == "=" and texts[index - 1] == "("
                assert texts[index - 2] == "WHERE"
        assert texts.count('"db_key"') <= 1


@PROFILE
@given(cases())
def test_p6_every_chunk_is_within_the_byte_budget(case):
    table, request, scope = case
    compiled = compile_case(table, request, scope)
    assert all(len(chunk.query_string.encode("utf-8")) <= cq.MAX_STATEMENT_BYTES for chunk in compiled.chunks)


@PROFILE
@given(requests(FI).filter(lambda request: request.mode != "aggregate"),
       st.lists(st.text(alphabet=HEX, min_size=32, max_size=32), min_size=1, max_size=20, unique=True),
       st.text(alphabet=HEX, min_size=32, max_size=32))
def test_p6_the_boundary_and_one_key_over(request, keys, db_key):
    scope = cq.CompileScope("database", db_key, asset_keys=tuple(keys))
    size = len(cq.compile_query(request, FI, scope, reuse_max_age_minutes=5).chunks[0].query_string.encode("utf-8"))
    extra = "f" * 32
    assume(extra not in keys)
    bigger = cq.CompileScope("database", db_key, asset_keys=tuple(keys) + (extra,))
    with mock.patch.object(cq, "MAX_STATEMENT_BYTES", size):
        cq.compile_query(request, FI, scope, reuse_max_age_minutes=5)
        with pytest.raises(cq.DataCatalogScopeTooLarge):
            cq.compile_query(request, FI, bigger, reuse_max_age_minutes=5)


def test_p6_one_key_over_the_key_cap_splits():
    keys = tuple(f"{i:032x}" for i in range(5001))
    from models.addon.assetDataCatalog import parse_query_body
    import json
    request, _ = parse_query_body(json.dumps({"table": "file_index", "select": [
        {"kind": "column", "ref": {"column": "size_bytes"}}]}))
    compiled = cq.compile_query(request, FI, cq.CompileScope("database", "a" * 32, asset_keys=keys),
                                reuse_max_age_minutes=0)
    assert [chunk.query_string.count("'0") for chunk in compiled.chunks] == [5000, 1]


@PROFILE
@given(cases())
def test_p7_deterministic(case):
    table, request, scope = case
    first = compile_case(table, request, scope)
    second = compile_case(table, request, scope)
    assert first == second and first.sql_sha256 == second.sql_sha256


@PROFILE
@given(cases(), insertions(), st.data())
def test_p8_any_insertion_is_rejected(case, insertion, data):
    table, request, scope = case
    compiled = compile_case(table, request, scope)
    chunk = compiled.chunks[0]
    offsets = [0] + [end for _token, _start, end in cq.tokenize_sql_spans(chunk.query_string)]
    offset = data.draw(st.sampled_from(offsets))
    text = chunk.query_string[:offset] + f" {insertion} " + chunk.query_string[offset:]
    mutated = dataclasses.replace(compiled, chunks=(dataclasses.replace(chunk, query_string=text),) + compiled.chunks[1:])
    kinds = list(cq.expected_parameters(request, table, scope))
    expected = [cq.expected_chunk_tokens(request, table, scope, keys, reuse_eligible=compiled.reuse_eligible)
                for keys in cq._chunk_keys(scope)]
    cq.verify_compiled(compiled, table, scope, expected, kinds)
    with pytest.raises(cq.DataCatalogCompilerSelfCheckError):
        cq.verify_compiled(mutated, table, scope, expected, kinds)


@PROFILE
@given(cases())
def test_p9_parameters_short_and_round_trip(case):
    table, request, scope = case
    chunk = compile_case(table, request, scope).chunks[0]
    assert all(len(parameter) <= cq.MAX_PARAMETER_CHARS for parameter in chunk.parameters)
    for parameter, (value, kind) in zip(chunk.parameters, request_literals(request, table)):
        assert parse_rendered_literal(parameter, kind) == value


@PROFILE
@given(hostile_text(), st.sampled_from(["eq", "ne", "lt"]))
def test_hostile_string_literal_is_one_parameter_and_never_in_the_text(text, op):
    from .dataCatalogDslStrategies import make_request, ASSET_SCOPE
    request = make_request(where={"kind": "cmp", "ref": {"column": "s"}, "op": op, "literal": text})
    compiled = cq.compile_query(request, T, ASSET_SCOPE, reuse_max_age_minutes=0)
    assert compiled.chunks[0].parameters == ("'" + text.replace("'", "''") + "'",)
    assert "'" + text.replace("'", "''") + "'" not in compiled.chunks[0].query_string
    assert compiled.chunks[0].query_string.count("?") == 1
    assert len(cq.tokenize_sql(compiled.chunks[0].parameters[0])) == 1
