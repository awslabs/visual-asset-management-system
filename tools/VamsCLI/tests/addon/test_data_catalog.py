# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""`vamscli data-catalog` commands: feature guard, shorthand, waiting, exit codes, errors and result output."""

import ast
import json
from itertools import islice
from pathlib import Path
from unittest.mock import Mock, patch

import click
import pytest

from vamscli.addon_constants import (
    DATA_CATALOG_ADDON_DISABLED_MESSAGE,
    DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE,
    DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE,
)
from vamscli.commands.addon import ADDON_COMMANDS, data_catalog
from vamscli.commands.addon.data_catalog import (
    _cell_text, _poll_delays, _wait_for_query, build_shorthand_query, compile_where,
)
from vamscli.main import cli
from vamscli.utils.addon.data_catalog_exceptions import (
    DATA_CATALOG_ERROR_CLASSES,
    DataCatalogBytesBudgetExceededError,
    DataCatalogConcurrencyLimitError,
)
from vamscli.utils.exceptions import error_type_name

MODULE = Path(data_catalog.__file__)
CLIENT_MODULE = MODULE.parents[2] / "utils/addon/data_catalog_api_client.py"
MODULE_NAME = "vamscli.commands.addon.data_catalog"
GROUP = "data-catalog"
MOCK_TARGET = "addon.data_catalog"

LEAVES = [
    [GROUP, "status", "-d", "db1", "-a", "a1"],
    [GROUP, "schema", "-d", "db1"],
    [GROUP, "reprocess", "-d", "db1", "-a", "a1"],
    [GROUP, "query", "start", "-d", "db1", "--table", "imu"],
    [GROUP, "query", "status", "q1"],
    [GROUP, "query", "cancel", "q1"],
    [GROUP, "query", "results", "q1"],
    [GROUP, "query", "resolve", "q1"],
]


def _cmp(column, op, literal):
    return {"kind": "cmp", "ref": {"column": column}, "op": op, "literal": literal}


def _type_name_reads(source):
    return [n for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.Attribute) and n.attr == "__name__"
            and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", None) == "type"]


def _float_uses(source):
    return [n for n in ast.walk(ast.parse(source))
            if (isinstance(n, ast.Call) and getattr(n.func, "id", None) == "float")
            or (isinstance(n, ast.keyword) and n.arg == "parse_float")]


class TestDataCatalogCommands:
    def test_data_catalog_is_an_addon_command(self):
        assert data_catalog.data_catalog in ADDON_COMMANDS
        assert cli.commands[GROUP] is data_catalog.data_catalog

    def test_help_lists_every_command(self, cli_runner):
        out = cli_runner.invoke(cli, [GROUP, "--help"]).output
        for name in ("status", "schema", "reprocess", "query"):
            assert name in out
        out = " ".join(cli_runner.invoke(cli, [GROUP, "query", "start", "--help"]).output.split())
        for text in ("billed for the data it scans", "--wait", "--timeout", "--where"):
            assert text in out

    @pytest.mark.parametrize("argv", LEAVES)
    def test_every_command_refuses_without_the_feature(self, cli_runner, generic_command_mocks, argv):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["profile_manager"].has_feature_switch.return_value = False
            result = cli_runner.invoke(cli, argv)
            assert result.exit_code != 0
            assert DATA_CATALOG_ADDON_DISABLED_MESSAGE in " ".join(result.output.split())
            mocks["profile_manager"].has_feature_switch.assert_called_with("ASSET_DATA_CATALOG_ADDON")
            assert mocks["api_client"].method_calls == []

    def test_query_start_sends_dsl_and_never_sql(self, cli_runner, generic_command_mocks):
        expected = {"table": "imu",
                    "select": [{"kind": "column", "ref": {"column": "t"}},
                               {"kind": "column", "ref": {"column": "x"}}],
                    "where": _cmp("x", "gt", 1)}
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.query_asset_data_catalog.return_value = {"queryId": "q1", "status": "QUEUED", "warnings": []}
            api.query_database_data_catalog.return_value = {"queryId": "q2", "status": "QUEUED", "warnings": []}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu",
                                             "--select", "t,x", "--where", "x > 1", "--json-output"])
            assert result.exit_code == 0, result.output
            api.query_asset_data_catalog.assert_called_once_with("db1", "a1", expected)
            assert "sql" not in json.dumps(api.query_asset_data_catalog.call_args.args).lower()
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu",
                                             "--json-output"])
            assert result.exit_code == 0, result.output
            api.query_database_data_catalog.assert_called_once_with("db1", {"table": "imu"})

    @pytest.mark.parametrize("extra", [["--json-input", "{}", "--table", "imu"], []])
    def test_query_start_needs_exactly_one_query_source(self, cli_runner, generic_command_mocks, extra):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", *extra])
            assert result.exit_code != 0
            assert mocks["api_client"].method_calls == []

    def test_json_input_is_sent_as_given(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.query_database_data_catalog.return_value = {"queryId": "q1", "status": "QUEUED"}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--json-input",
                                             '{"table": "imu", "mode": "files"}', "--json-output"])
            assert result.exit_code == 0, result.output
            api.query_database_data_catalog.assert_called_once_with("db1", {"table": "imu", "mode": "files"})

    def test_status_names_root_data_files_that_formed_no_table(self, cli_runner, generic_command_mocks):
        body = {"catalogStatus": "ready", "tables": [{"table": "file_index", "source": "extract"}],
                "noTableReason": "dataFilesAtAssetRoot", "rootDataFileCount": 2}
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_asset_data_catalog_status.return_value = body
            result = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1"])
            assert result.exit_code == 0, result.output
            assert "2 data file(s) sit directly at the asset root" in result.output
            assert "sub-folder" in result.output
            body = {**body, "noTableReason": None, "rootDataFileCount": None}
            mocks["api_client"].get_asset_data_catalog_status.return_value = body
            assert "sub-folder" not in cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1"]).output
            json_result = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1", "--json-output"])
            assert '"noTableReason": null' in json_result.output

    def test_status_shows_the_failure_detail_as_plain_text(self, cli_runner, generic_command_mocks):
        detail = "3 objects in the asset's .vams-catalog/ folder are not catalog files.\x1b[31m Remove them."
        body = {"catalogStatus": "failed", "failureReason": "DataCatalogFolderConflict", "failureDetail": detail,
                "tables": []}
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_asset_data_catalog_status.return_value = body
            result = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1"])
            assert result.exit_code == 0, result.output
            assert "Failure detail: 3 objects in the asset's .vams-catalog/ folder are not catalog files.?[31m Remove them." in result.output
            assert "\x1b" not in result.output
            as_json = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1", "--json-output"])
            assert "failureDetail" in as_json.output

    def test_status_says_why_folder_data_files_formed_no_table(self, cli_runner, generic_command_mocks):
        body = {"catalogStatus": "ready", "tables": [{"table": "file_index", "source": "extract"}],
                "lastCatalogExecutionId": "e1", "noTableReason": "dataFilesSkipped", "folderDataFileCount": 3}
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_asset_data_catalog_status.return_value = body
            result = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1"])
            assert result.exit_code == 0, result.output
            assert "3 data file(s) in the asset's folders were skipped" in result.output
            assert "catalog report of execution e1" in result.output

    def test_status_says_when_the_asset_has_no_live_files(self, cli_runner, generic_command_mocks):
        body = {"catalogStatus": "ready", "tables": [{"table": "file_index", "source": "extract"}],
                "noTableReason": "noLiveFiles"}
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_asset_data_catalog_status.return_value = body
            result = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1", "-a", "a1"])
            assert result.exit_code == 0, result.output
            assert "no live file outside .vams-catalog/" in result.output

    def test_database_schema_says_at_least_when_the_count_was_cut(self, cli_runner, generic_command_mocks):
        T = {"table": "file_index", "columns": [{"name": "asset_id", "type": "string"}]}
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.get_database_data_catalog_schema.return_value = {
                "tables": [T], "catalogedAssetCount": 5000, "catalogedAssetCountTruncated": True}
            result = cli_runner.invoke(cli, [GROUP, "schema", "-d", "db1"])
            assert "Cataloged assets: at least 5000" in result.output
            api.get_database_data_catalog_schema.return_value = {"tables": [T], "catalogedAssetCount": 3}
            assert "Cataloged assets: 3" in cli_runner.invoke(cli, [GROUP, "schema", "-d", "db1"]).output
            api.get_database_data_catalog_schema.return_value = {
                "tables": [T], "catalogedAssetCount": 5000, "catalogedAssetCountTruncated": True}
            as_json = cli_runner.invoke(cli, [GROUP, "schema", "-d", "db1", "--json-output"])
            assert '"catalogedAssetCountTruncated": true' in as_json.output

    def test_schema_dispatches_on_asset_id(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.get_asset_data_catalog_schema.return_value = {"tables": []}
            api.get_database_data_catalog_schema.return_value = {"tables": []}
            assert cli_runner.invoke(cli, [GROUP, "schema", "-d", "db1", "-a", "a1"]).exit_code == 0
            api.get_asset_data_catalog_schema.assert_called_once_with("db1", "a1")
            api.get_database_data_catalog_schema.assert_not_called()
            api.reset_mock()
            assert cli_runner.invoke(cli, [GROUP, "schema", "-d", "db1"]).exit_code == 0
            api.get_database_data_catalog_schema.assert_called_once_with("db1")
            api.get_asset_data_catalog_schema.assert_not_called()
            api.reset_mock()
            result = cli_runner.invoke(cli, [GROUP, "status", "-d", "db1"])
            assert result.exit_code == 2
            assert api.method_calls == []

    def test_wait_polls_with_backoff_and_reports_the_final_status(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks, patch(f"{MODULE_NAME}.time.sleep") as slept:
            api = mocks["api_client"]
            api.query_asset_data_catalog.return_value = {
                "queryId": "q1", "status": "QUEUED", "warnings": ["w-start", "w-both"]}
            api.get_data_catalog_query.side_effect = (
                [{"queryId": "q1", "status": "RUNNING"}] * 3
                + [{"queryId": "q1", "status": "SUCCEEDED", "warnings": ["w-both", "w-end"]}])
            argv = [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu", "--wait"]
            result = cli_runner.invoke(cli, argv + ["--json-output"])
            assert result.exit_code == 0, result.output
            assert [c.args[0] for c in slept.call_args_list] == [1, 2, 4, 8]
            assert json.loads(result.output) == {"queryId": "q1", "status": "SUCCEEDED",
                                                 "warnings": ["w-start", "w-both", "w-end"]}
            api.get_data_catalog_query.side_effect = [
                {"queryId": "q1", "status": "SUCCEEDED", "warnings": ["w-both", "w-end"]}]
            result = cli_runner.invoke(cli, argv)
            assert result.exit_code == 0, result.output
            text = result.output
            assert text.index("w-start") < text.index("w-both") < text.index("w-end")
        assert list(islice(_poll_delays(), 7)) == [1, 2, 4, 8, 10, 10, 10]

    def test_wait_timeout_leaves_the_query_running(self):
        api = Mock()
        api.get_data_catalog_query.return_value = {"queryId": "q1", "status": "RUNNING"}
        body, timed_out = _wait_for_query(api, "q1", 5, sleep=Mock(), clock=iter([0, 0, 3, 6]).__next__)
        assert timed_out is True
        assert body["status"] == "RUNNING"
        assert api.get_data_catalog_query.call_count == 2
        api.cancel_data_catalog_query.assert_not_called()

    def test_wait_timeout_exits_one_and_names_the_status_command(self, cli_runner, generic_command_mocks):
        running = ({"queryId": "q1", "status": "RUNNING"}, True)
        with generic_command_mocks(MOCK_TARGET) as mocks, patch(f"{MODULE_NAME}._wait_for_query",
                                                               return_value=running):
            mocks["api_client"].query_database_data_catalog.return_value = {"queryId": "q1", "status": "QUEUED"}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu", "--wait"])
            assert result.exit_code == 1
            assert "vamscli data-catalog query status q1" in result.output
            mocks["api_client"].cancel_data_catalog_query.assert_not_called()

    @pytest.mark.parametrize("body,exit_code,text", [
        ({"queryId": "q1", "status": "CANCELLED", "message": "The query exceeded the maximum runtime."}, 1,
         "The query exceeded the maximum runtime."),
        ({"queryId": "q1", "status": "FAILED", "code": "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED",
          "message": "The query exceeded the bytes-scanned limit."}, 1,
         "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED"),
        ({"queryId": "q1", "status": "SUCCEEDED"}, 0, "SUCCEEDED"),
        ({"queryId": "q1", "status": "RUNNING"}, 0, "RUNNING"),
    ])
    def test_status_exit_codes(self, cli_runner, generic_command_mocks, body, exit_code, text):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_data_catalog_query.return_value = body
            result = cli_runner.invoke(cli, [GROUP, "query", "status", "q1"])
            assert result.exit_code == exit_code
            assert text in result.output
            result = cli_runner.invoke(cli, [GROUP, "query", "status", "q1", "--json-output"])
            assert result.exit_code == exit_code
            assert json.loads(result.output) == body

    def test_reprocess_already_queued_exits_zero(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.reprocess_asset_data_catalog.return_value = {
                "runId": "r-1", "executionGroupId": "g-1", "status": "alreadyQueued"}
            result = cli_runner.invoke(cli, [GROUP, "reprocess", "-d", "db1", "-a", "a1"])
            assert result.exit_code == 0
            assert result.output.strip() == "A reprocess is already queued for this asset (run r-1)."
            api.reprocess_asset_data_catalog.assert_called_with("db1", "a1", None)
            api.reprocess_asset_data_catalog.return_value = {
                "runId": "r-2", "executionGroupId": "g-2", "status": "queued"}
            result = cli_runner.invoke(cli, [GROUP, "reprocess", "-d", "db1", "-a", "a1", "--file", "/runs/a.csv"])
            assert "Reprocess queued for asset a1 (run r-2, execution group g-2)." in result.output
            assert api.reprocess_asset_data_catalog.call_args.args == ("db1", "a1", "/runs/a.csv")

    @pytest.mark.parametrize("error_class", list(DATA_CATALOG_ERROR_CLASSES.values()))
    def test_errors_carry_their_fields_in_json_output(self, cli_runner, generic_command_mocks, error_class):
        is_429 = error_class in (DataCatalogConcurrencyLimitError, DataCatalogBytesBudgetExceededError)
        error = error_class("the message", retry_after_seconds=1234 if is_429 else None)
        expected = {"error": "the message", "error_type": error_type_name(error), "code": error_class.error_code}
        if is_429:
            expected["retryAfterSeconds"] = 1234
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_data_catalog_query.side_effect = error
            result = cli_runner.invoke(cli, [GROUP, "query", "status", "q1", "--json-output"])
            assert result.exit_code == 1
            assert json.loads(result.output) == expected
            assert expected["error_type"] == error_class.__name__

    def test_a_429_error_in_text_mode_names_the_wait(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].query_database_data_catalog.side_effect = DataCatalogConcurrencyLimitError(
                DATA_CATALOG_CONCURRENCY_LIMIT_API_MESSAGE, retry_after_seconds=5)
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu"])
            assert result.exit_code == 1
            assert "Retry after 5 seconds." in result.output
            assert DATA_CATALOG_BYTES_BUDGET_EXCEEDED_API_MESSAGE not in result.output

    def test_results_and_resolve_pass_paging_options(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.get_data_catalog_query_results.return_value = {"columns": [], "rows": []}
            api.resolve_data_catalog_query_files.return_value = {
                "files": [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/a.csv", "versionId": "v1"}],
                "NextToken": "n2"}
            cli_runner.invoke(cli, [GROUP, "query", "results", "q1", "--starting-token", "t", "--page-size", "50"])
            api.get_data_catalog_query_results.assert_called_once_with("q1", "t", 50)
            result = cli_runner.invoke(cli, [GROUP, "query", "resolve", "q1", "--page-size", "10"])
            api.resolve_data_catalog_query_files.assert_called_once_with("q1", None, 10)
            assert "/a.csv" in result.output and "n2" in result.output

    def test_the_module_never_reads_a_type_name_itself(self):
        assert not _type_name_reads(MODULE.read_text(encoding="utf-8"))
        assert _type_name_reads("type(e).__name__")


class TestWhereShorthand:
    def test_clauses_compile_to_and(self):
        assert compile_where(["speed >= 2.5", 'name = "a b"', "ok != true"]) == {
            "kind": "and", "args": [_cmp("speed", "ge", 2.5), _cmp("name", "eq", "a b"), _cmp("ok", "ne", True)]}

    def test_a_single_clause_is_the_bare_cmp(self):
        assert compile_where(["x < 3"]) == _cmp("x", "lt", 3)

    def test_a_large_integer_keeps_every_digit(self):
        assert compile_where(["ts = 1730000000123456789"])["literal"] == 1730000000123456789

    def test_shorthand_query(self):
        assert build_shorthand_query("imu", "t,x", ["x > 1"]) == {
            "table": "imu",
            "select": [{"kind": "column", "ref": {"column": "t"}}, {"kind": "column", "ref": {"column": "x"}}],
            "where": _cmp("x", "gt", 1)}

    @pytest.mark.parametrize("clause", [
        "x = abc", "x = null", "x = [1]", 'x = {"a": 1}', "x = NaN", "x = Infinity", "x = -Infinity",
        "X = 1", "x ~ 1", "x == 1"])
    def test_bad_clauses_are_refused(self, clause):
        with pytest.raises(click.BadParameter):
            compile_where([clause])

    def test_twenty_one_clauses_are_refused(self):
        assert compile_where([f"x > {i}" for i in range(20)])["kind"] == "and"
        with pytest.raises(click.BadParameter):
            compile_where([f"x > {i}" for i in range(21)])

    def test_a_bad_table_or_select_is_refused(self):
        with pytest.raises(click.BadParameter):
            build_shorthand_query("Imu", None, [])
        with pytest.raises(click.BadParameter):
            build_shorthand_query("imu", "t,,x", [])


class TestResultsOutput:
    BODY = {"columns": [{"name": "ts", "type": "bigint"}, {"name": "big", "type": "bigint"},
                        {"name": "v", "type": "double"}],
            "rows": [["1730000000123456789", 9007199254740993, 0.1]], "NextToken": None, "truncated": False,
            "warnings": []}

    def test_json_output_keeps_every_digit(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_data_catalog_query_results.return_value = self.BODY
            result = cli_runner.invoke(cli, [GROUP, "query", "results", "q1", "--json-output"])
            assert json.loads(result.output) == self.BODY
            assert "1730000000123456789" in result.output and "9007199254740993" in result.output

    def test_table_output_keeps_every_digit(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_data_catalog_query_results.return_value = self.BODY
            result = cli_runner.invoke(cli, [GROUP, "query", "results", "q1"])
            assert "1730000000123456789" in result.output and "9007199254740993" in result.output
            for header in ("ts", "big", "v"):
                assert header in result.output

    def test_cell_text(self):
        assert _cell_text(None) == ""
        assert _cell_text(True) == "true"
        assert _cell_text(9007199254740993) == "9007199254740993"
        assert _cell_text(0.1) == "0.1"
        assert _cell_text(["a", 1]) == '["a", 1]'
        assert _cell_text({"k": 1}) == '{"k": 1}'

    def test_the_results_path_never_calls_float(self):
        for path in (MODULE, CLIENT_MODULE):
            assert not _float_uses(path.read_text(encoding="utf-8"))
        assert len(_float_uses("float(x); json.loads(s, parse_float=float)")) == 2


class TestLogicalTableAcrossAssets:
    """A database query over one table across assets (#3181): the start answer's asset counts are shown."""

    STARTED = {"queryId": "q1", "status": "QUEUED", "warnings": ["excluded:schemaMismatch"],
               "assetsIncluded": 2, "assetsReadable": 4,
               "assetsExcluded": {"schemaMismatch": 1, "outOfTimeRange": 0, "noSuchTable": 5}}

    def test_start_shows_included_and_left_out_assets(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].query_database_data_catalog.return_value = dict(self.STARTED)
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu"])
            assert result.exit_code == 0, result.output
            assert "Assets: 2 of 4 read (left out: 1 schemaMismatch)" in result.output
            assert "noSuchTable" not in result.output
            assert "Warning: excluded:schemaMismatch" in result.output

    def test_wait_keeps_the_counts_of_the_start_answer(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.query_database_data_catalog.return_value = dict(self.STARTED)
            api.get_data_catalog_query.return_value = {"queryId": "q1", "status": "SUCCEEDED"}
            with patch(f"{MODULE_NAME}._poll_delays", return_value=iter([0])), \
                    patch(f"{MODULE_NAME}.time.sleep", return_value=None, create=True):
                result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu", "--wait",
                                                 "--json-output"])
            assert result.exit_code == 0, result.output
            body = json.loads(result.output[result.output.index("{"):])
            assert body["assetsIncluded"] == 2 and body["assetsReadable"] == 4
            assert body["assetsExcluded"] == {"schemaMismatch": 1, "outOfTimeRange": 0, "noSuchTable": 5}

    def test_an_asset_query_shows_no_asset_line(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].query_asset_data_catalog.return_value = {"queryId": "q1", "status": "QUEUED"}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu"])
            assert result.exit_code == 0, result.output
            assert "Assets:" not in result.output

    def test_help_says_a_table_reads_across_assets(self, cli_runner):
        out = " ".join(cli_runner.invoke(cli, [GROUP, "query", "start", "--help"]).output.split())
        assert "across every readable asset that holds it" in out


def test_assets_line_without_assets_readable_counts_holders_only():
    from vamscli.commands.addon.data_catalog import _assets_line
    line = _assets_line({"assetsIncluded": 2, "assetsExcluded": {"schemaMismatch": 1, "noSuchTable": 9}})
    assert line.startswith("Assets: 2 of 3 read")



class TestReviewQ1Q2Q9:
    """Review Q1: the database schema lists logical tables with their holder counts. Q2/Q9: readable assets that
    never held the table are never shown as left out, in the main path and in the older-API path alike."""

    def test_never_shows_assets_that_do_not_hold_the_table(self):
        from vamscli.commands.addon.data_catalog import _assets_line
        line = _assets_line({"assetsIncluded": 3, "assetsReadable": 3, "assetsExcluded": {"noSuchTable": 9997}})
        assert line == "Assets: 3 of 3 read"

    def test_older_api_path_skips_them_too(self):
        from vamscli.commands.addon.data_catalog import _assets_line
        line = _assets_line({"assetsIncluded": 3, "assetsExcluded": {"noSuchTable": 9997, "schemaMismatch": 1}})
        assert line == "Assets: 3 of 4 read (left out: 1 schemaMismatch)"

    def test_shows_a_table_glue_no_longer_holds(self):
        from vamscli.commands.addon.data_catalog import _assets_line
        line = _assets_line({"assetsIncluded": 1, "assetsReadable": 2, "assetsExcluded": {"tableNotRegistered": 1}})
        assert line == "Assets: 1 of 2 read (left out: 1 tableNotRegistered)"

    def test_assets_left_out_for_reading_in_place_get_the_hint(self):
        # Deploy smoke L1: say why, and what to do instead.
        from vamscli.commands.addon.data_catalog import _assets_line
        line = _assets_line({"assetsIncluded": 1, "assetsReadable": 2, "assetsExcluded": {"unsupportedSource": 1}})
        assert line == ("Assets: 1 of 2 read (left out: 1 unsupportedSource)\n"
                        "Tables that read files in place are not queried across assets: query them with --asset-id.")

    def test_no_hint_without_in_place_assets(self):
        from vamscli.commands.addon.data_catalog import _assets_line
        line = _assets_line({"assetsIncluded": 2, "assetsReadable": 2, "assetsExcluded": {"unsupportedSource": 0}})
        assert line == "Assets: 2 of 2 read"

    def test_schema_shows_logical_tables_with_holder_counts(self):
        from vamscli.commands.addon.data_catalog import _format_schema
        text = _format_schema({"tables": [
            {"table": "file_index", "columns": [{"name": "asset_id", "type": "string"}]},
            {"table": "imu", "assetCount": 42, "columns": [{"name": "ax", "type": "double"}]},
            {"table": "gps", "assetCount": 1, "assetCountTruncated": True, "columns": []}],
            "catalogedAssetCount": 50, "logicalTablesTruncated": True})
        assert "imu (held by 42 assets)" in text and "gps (held by at least 1 asset)" in text
        assert "file_index\n" in text and "More tables may exist" in text
