# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The CLI's copies of the API's limits and codes match the backend, and a few edge cases of the commands."""

import ast
import json
import re
from pathlib import Path

import click
import pytest

from vamscli import addon_constants
from vamscli.commands.addon import data_catalog
from vamscli.commands.addon.data_catalog import compile_where
from vamscli.main import cli
from vamscli.utils.addon.data_catalog_exceptions import DATA_CATALOG_ERROR_CLASSES
from vamscli.utils.exceptions import APIError

MODEL = Path(__file__).resolve().parents[4] / "backend/backend/models/addon/assetDataCatalog.py"
SOURCE = MODEL.read_text(encoding="utf-8")
ROS2_MODEL = MODEL.with_name("assetDataCatalogRos2.py")
GROUP = "data-catalog"
MOCK_TARGET = "addon.data_catalog"


def _module_values(source=SOURCE):
    values = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return values


VALUES = _module_values()
ROS2_VALUES = _module_values(ROS2_MODEL.read_text(encoding="utf-8"))


class TestLimitsMatchTheBackend:
    def test_numeric_limits(self):
        assert addon_constants.DATA_CATALOG_MAX_QUERY_LIMIT == VALUES["MAX_QUERY_LIMIT"]
        assert addon_constants.DATA_CATALOG_MAX_PAGE_SIZE == VALUES["MAX_RESULTS_PAGE_SIZE"]

    def test_clause_and_column_counts(self):
        args = re.search(r'kind: Literal\["and", "or"\]\s+args: List\[Any\] = Field\(\.\.\., min_items=2, '
                         r'max_items=(\d+)\)', SOURCE)
        select = re.search(r"select: Optional\[List\[Any\]\] = Field\(None, min_items=1, max_items=(\d+)\)", SOURCE)
        assert int(args.group(1)) == addon_constants.DATA_CATALOG_MAX_WHERE_ARGS
        assert int(select.group(1)) == addon_constants.DATA_CATALOG_MAX_SELECT_COLUMNS

    def test_identifier_patterns(self):
        assert VALUES["_DSL_IDENT"].replace("\\Z", "$") == addon_constants.DATA_CATALOG_IDENT_PATTERN
        assert VALUES["_DSL_TABLE"].replace("\\Z", "$") == addon_constants.DATA_CATALOG_TABLE_PATTERN

    def test_the_command_module_uses_the_constants(self):
        assert data_catalog.MAX_WHERE_CLAUSES == addon_constants.DATA_CATALOG_MAX_WHERE_ARGS
        assert data_catalog.MAX_SELECT_COLUMNS == addon_constants.DATA_CATALOG_MAX_SELECT_COLUMNS
        assert data_catalog.MAX_QUERY_LIMIT == addon_constants.DATA_CATALOG_MAX_QUERY_LIMIT
        assert data_catalog.MAX_PAGE_SIZE == addon_constants.DATA_CATALOG_MAX_PAGE_SIZE


class TestErrorCodesMatchTheBackend:
    def test_the_http_error_codes_are_the_models(self):
        backend = {value for name, value in VALUES.items() if name.startswith("ERROR_CODE_DATA_CATALOG_")}
        # The eighth code is a query-status code, shown verbatim, never an HTTP error class.
        backend.discard(VALUES["ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED"])
        # The ROS 2 job routes add their own codes in their own model.
        backend |= {value for name, value in ROS2_VALUES.items() if name.startswith("ERROR_CODE_ROS2_")}
        assert set(DATA_CATALOG_ERROR_CLASSES) == backend

    def test_each_class_names_its_own_code(self):
        for code, error_class in DATA_CATALOG_ERROR_CLASSES.items():
            assert error_class.error_code == code


class TestFailureCodeDocs:
    def test_every_catalog_code_is_in_the_troubleshooting_page(self):
        root = Path(__file__).resolve().parents[4]
        constants = root / "backendPipelines/system/assetDataCatalog/lambda/catalogConstants.py"
        codes = [node.value.value for node in ast.parse(constants.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id.startswith("ERROR_") and isinstance(node.value, ast.Constant)]
        page = (root / "documentation/docusaurus-site/docs/developer/addon/asset-data-catalog/cli-troubleshooting.md"
                ).read_text(encoding="utf-8")
        assert len(codes) == 14
        for code in codes:
            assert f"`{code}`" in page, code


class TestNonFiniteValues:
    @pytest.mark.parametrize("clause", ["x = 1e400", "x = -1e400", "x = 1E999"])
    def test_an_out_of_range_number_is_refused(self, clause):
        with pytest.raises(click.BadParameter, match="outside the range"):
            compile_where([clause])

    def test_a_large_but_finite_number_and_a_big_integer_pass(self):
        assert compile_where(["x = 1e300"])["literal"] == 1e300
        assert compile_where(["x = 123456789012345678901234567890"])["literal"] == 123456789012345678901234567890


class TestEdgeCases:
    def test_a_files_mode_limit_above_the_api_cap_is_sent_as_given(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.query_database_data_catalog.return_value = {"queryId": "q1", "status": "QUEUED"}
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu", "--mode",
                                             "files", "--limit", "2000", "--json-output"])
            assert result.exit_code == 0, result.output
            sent = api.query_database_data_catalog.call_args.args[1]
            assert sent["mode"] == "files" and sent["limit"] == 2000

    def test_a_503_while_waiting_is_an_error_not_a_silent_retry(self, cli_runner, generic_command_mocks):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            api = mocks["api_client"]
            api.query_database_data_catalog.return_value = {"queryId": "q1", "status": "QUEUED"}
            api.get_data_catalog_query.side_effect = APIError("Service unavailable")
            from unittest.mock import patch
            with patch("vamscli.commands.addon.data_catalog.time.sleep"):
                result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "--table", "imu", "--wait",
                                                 "--json-output"])
            assert result.exit_code == 1
            assert json.loads(result.output)["error"] == "Service unavailable"
            assert api.get_data_catalog_query.call_count == 1

    def test_the_quarantine_400_without_a_code_reaches_the_user(self, cli_runner, generic_command_mocks):
        message = "Asset is quarantined and cannot be queried"
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].query_asset_data_catalog.side_effect = APIError(message)
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu"])
            assert result.exit_code == 1
            assert message in result.output
            result = cli_runner.invoke(cli, [GROUP, "query", "start", "-d", "db1", "-a", "a1", "--table", "imu",
                                             "--json-output"])
            assert json.loads(result.output) == {"error": message, "error_type": "APIError"}


class TestTruncationHints:
    """`truncated` is the query limit; only a NextToken means a next page exists."""

    @staticmethod
    def _run(cli_runner, generic_command_mocks, body, *flags):
        with generic_command_mocks(MOCK_TARGET) as mocks:
            mocks["api_client"].get_data_catalog_query_results.return_value = body
            return cli_runner.invoke(cli, [GROUP, "query", "results", "q1", *flags])

    @staticmethod
    def _body(**extra):
        return {"columns": [{"name": "t", "type": "bigint"}], "rows": [[1]], "NextToken": None,
                "truncated": False, "warnings": [], **extra}

    def test_the_limit_cut_without_a_next_page_names_no_next_page(self, cli_runner, generic_command_mocks):
        result = self._run(cli_runner, generic_command_mocks, self._body(truncated=True))
        assert result.exit_code == 0
        assert "--limit" in result.output and "--where" in result.output
        assert "Next page" not in result.output
        assert "next page" not in result.output.lower()

    def test_a_next_token_without_a_limit_cut_names_only_the_next_page(self, cli_runner, generic_command_mocks):
        result = self._run(cli_runner, generic_command_mocks, self._body(NextToken="tok2"))
        assert "Next page: --starting-token tok2" in result.output
        assert "limit" not in result.output.lower()

    def test_both_signals_print_both_messages(self, cli_runner, generic_command_mocks):
        result = self._run(cli_runner, generic_command_mocks, self._body(truncated=True, NextToken="tok2"))
        assert "--starting-token tok2" in result.output and "higher --limit" in result.output

    @pytest.mark.parametrize("extra", [{"truncated": True}, {"NextToken": "tok2"}, {}])
    def test_json_output_has_the_fields_and_no_hint_text(self, cli_runner, generic_command_mocks, extra):
        body = self._body(**extra)
        result = self._run(cli_runner, generic_command_mocks, body, "--json-output")
        assert json.loads(result.output) == body
        assert "--limit" not in result.output and "Next page" not in result.output
