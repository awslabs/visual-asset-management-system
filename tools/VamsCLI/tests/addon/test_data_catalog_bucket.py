# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""`vamscli data-catalog query start --bucket/--agg`: the time-bucket projection shorthand (#3182)."""

import ast
import json
import re
from pathlib import Path

import click
import pytest

from vamscli import addon_constants
from vamscli.commands.addon.data_catalog import BUCKET_ALIAS, build_bucket_query
from vamscli.main import cli

GROUP = "data-catalog"
MOCK_TARGET = "addon.data_catalog"
MODEL = Path(__file__).resolve().parents[4] / "backend/backend/models/addon/assetDataCatalog.py"
COMPILER = (Path(__file__).resolve().parents[4]
            / "backend/backend/handlers/addon/assetDataCatalog/dataCatalogQueryCompiler.py")
STARTED = {"queryId": "q1", "status": "QUEUED", "warnings": []}


def _start(cli_runner, generic_command_mocks, *argv, database_only=False):
    with generic_command_mocks(MOCK_TARGET) as mocks:
        api = mocks["api_client"]
        api.query_asset_data_catalog.return_value = dict(STARTED)
        api.query_database_data_catalog.return_value = dict(STARTED)
        base = [GROUP, "query", "start", "-d", "db1"] + ([] if database_only else ["-a", "a1"])
        result = cli_runner.invoke(cli, [*base, *argv])
        return result, api


class TestBucketShorthand:
    def test_integer_column_width_series_and_aggregates(self, cli_runner, generic_command_mocks):
        result, api = _start(cli_runner, generic_command_mocks, "--table", "imu", "--select", "topic",
                             "--bucket", "log_time_ns:1000000000", "--agg", "avg:ax", "--agg", "max:ax",
                             "--where", "log_time_ns >= 1700000000000000000", "--limit", "5000",
                             "--json-output")
        assert result.exit_code == 0, result.output
        sent = api.query_asset_data_catalog.call_args.args[2]
        assert sent == {
            "table": "imu", "mode": "aggregate", "limit": 5000,
            "where": {"kind": "cmp", "ref": {"column": "log_time_ns"}, "op": "ge", "literal": 1700000000000000000},
            "select": [
                {"kind": "column", "ref": {"column": "topic"}},
                {"kind": "bucket", "ref": {"column": "log_time_ns"}, "width": 1000000000, "as": BUCKET_ALIAS},
                {"kind": "aggregate", "fn": "avg", "ref": {"column": "ax"}, "as": "avg_ax"},
                {"kind": "aggregate", "fn": "max", "ref": {"column": "ax"}, "as": "max_ax"},
            ],
            "groupBy": [{"column": "topic"}],
            "orderBy": [{"alias": BUCKET_ALIAS, "direction": "asc"}],
        }
        # The bucket groups itself: it is never in groupBy.
        assert {"column": BUCKET_ALIAS} not in sent["groupBy"]

    def test_timestamp_column_unit_and_no_series(self, cli_runner, generic_command_mocks):
        result, api = _start(cli_runner, generic_command_mocks, "--table", "events", "--bucket", "ts:hour",
                             "--agg", "count:*", "--agg", "countDistinct:user_id", database_only=True)
        assert result.exit_code == 0, result.output
        sent = api.query_database_data_catalog.call_args.args[1]
        assert sent["select"][0] == {"kind": "bucket", "ref": {"column": "ts"}, "unit": "hour", "as": BUCKET_ALIAS}
        assert sent["select"][1] == {"kind": "aggregate", "fn": "count", "as": "count_rows"}
        assert sent["select"][2]["as"] == "count_distinct_user_id"
        assert "groupBy" not in sent

    def test_mode_aggregate_is_accepted(self, cli_runner, generic_command_mocks):
        result, _ = _start(cli_runner, generic_command_mocks, "--table", "imu", "--bucket", "t:10",
                           "--agg", "avg:x", "--mode", "aggregate")
        assert result.exit_code == 0, result.output

    def test_other_modes_are_refused(self, cli_runner, generic_command_mocks):
        result, api = _start(cli_runner, generic_command_mocks, "--table", "imu", "--bucket", "t:10",
                             "--agg", "avg:x", "--mode", "rows")
        assert result.exit_code != 0
        assert "--bucket makes an aggregate query" in result.output
        assert api.method_calls == []

    @pytest.mark.parametrize("argv, text", [
        (["--bucket", "t:10"], "--bucket needs at least one --agg"),
        (["--agg", "avg:x"], "--agg goes with --bucket"),
        (["--bucket", "t:0", "--agg", "avg:x"], "whole number from 1"),
        (["--bucket", "t:1.5", "--agg", "avg:x"], "whole number from 1"),
        (["--bucket", f"t:{2 ** 53 + 1}", "--agg", "avg:x"], "whole number from 1"),
        (["--bucket", "t:week", "--agg", "avg:x"], "whole number from 1"),
        (["--bucket", "T:10", "--agg", "avg:x"], "--bucket takes"),
        (["--bucket", "t", "--agg", "avg:x"], "--bucket takes"),
        (["--bucket", "t:10", "--agg", "median:x"], "--agg takes"),
        (["--bucket", "t:10", "--agg", "avg:*"], "Only count takes *"),
        (["--bucket", "t:10", "--agg", "avg:x", "--agg", "avg:x"], "same result name"),
        (["--bucket", "t:10", "--agg", "avg:" + "c" * 62], "too long for a result name"),
    ])
    def test_bad_input_is_refused_before_any_call(self, cli_runner, generic_command_mocks, argv, text):
        result, api = _start(cli_runner, generic_command_mocks, "--table", "imu", *argv)
        assert result.exit_code != 0
        assert text in " ".join(result.output.split())
        assert api.method_calls == []

    def test_json_input_and_bucket_are_not_combined(self, cli_runner, generic_command_mocks):
        result, api = _start(cli_runner, generic_command_mocks, "--json-input", "{}", "--bucket", "t:1",
                             "--agg", "avg:x")
        assert result.exit_code != 0
        assert api.method_calls == []

    def test_width_one_is_sent(self):
        query = build_bucket_query("imu", "t:1", ["min:x"], None, [], None)
        assert query["select"][0]["width"] == 1

    def test_a_width_above_two_to_the_53_minus_one_keeps_its_digits(self):
        query = build_bucket_query("imu", f"t:{2 ** 53}", ["min:x"], None, [], None)
        assert query["select"][0]["width"] == 2 ** 53
        assert json.dumps(query).count(str(2 ** 53)) == 1


class TestOverLimitWarning:
    def test_the_warning_gets_a_hint(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].query_asset_data_catalog.return_value = {
                **STARTED, "warnings": [addon_constants.DATA_CATALOG_BUCKETS_OVER_LIMIT_WARNING]}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu",
                                             "--bucket", "t:1", "--agg", "avg:x"])
        assert result.exit_code == 0, result.output
        assert "Warning: buckets:overLimit" in result.output
        assert "Choose a wider --bucket" in result.output

    def test_json_output_keeps_the_warning_as_the_api_sent_it(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].query_asset_data_catalog.return_value = {
                **STARTED, "warnings": ["buckets:overLimit"]}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu",
                                             "--bucket", "t:1", "--agg", "avg:x", "--json-output"])
        assert result.exit_code == 0, result.output
        body = json.loads(result.output[result.output.index("{"):result.output.rindex("}") + 1])
        assert body["warnings"] == ["buckets:overLimit"]
        assert "Choose a wider" not in result.output


class TestConstantsMatchTheBackend:
    SOURCE = MODEL.read_text(encoding="utf-8")

    def test_width_units_and_functions(self):
        assert re.search(r"^MAX_BUCKET_WIDTH = 2 \*\* 53$", self.SOURCE, re.M)
        assert addon_constants.DATA_CATALOG_MAX_BUCKET_WIDTH == 2 ** 53
        units = re.search(r"^BUCKET_UNITS = (\(.*\))$", self.SOURCE, re.M).group(1)
        assert ast.literal_eval(units) == addon_constants.DATA_CATALOG_BUCKET_UNITS
        functions = re.search(r'fn: Literal\[(.*?)\]', self.SOURCE).group(1)
        assert tuple(ast.literal_eval(f"[{functions}]")) == addon_constants.DATA_CATALOG_AGGREGATE_FUNCTIONS

    def test_alias_pattern_and_warning(self):
        compiler = COMPILER.read_text(encoding="utf-8")
        assert f'BUCKETS_OVER_LIMIT_WARNING = "{addon_constants.DATA_CATALOG_BUCKETS_OVER_LIMIT_WARNING}"' in compiler
        alias = re.search(r'^_DSL_ALIAS = r"(.*)"$', self.SOURCE, re.M).group(1)
        assert alias.replace("\\Z", "$") == addon_constants.DATA_CATALOG_ALIAS_PATTERN


class TestHelp:
    def test_help_names_both_options(self, cli_runner):
        out = " ".join(cli_runner.invoke(cli, [GROUP, "query", "start", "--help"]).output.split())
        assert "--bucket" in out and "--agg" in out
        assert "log_time_ns:1000000000" in out
