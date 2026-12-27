"""Exit code of the upgrade-time reindex utility (infra/deploymentDataMigration/tools/reindex_utility.py).

The reindexer answers a direct invocation with status 200 and lists what did not complete in the
body's 'failures' array. The utility must exit non-zero then, so an upgrade script does not go on
after a partial reindex (#1296).
"""
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_SCRIPT = (Path(__file__).resolve().parents[3]
           / "infra" / "deploymentDataMigration" / "tools" / "reindex_utility.py")


@pytest.fixture(scope="module")
def reindex_utility():
    spec = importlib.util.spec_from_file_location("reindex_utility_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_main(module, result):
    argv = ["reindex_utility.py", "--function-name", "vams-reindexer", "--operation", "both"]
    with patch.object(sys, "argv", argv), \
         patch.object(module, "invoke_reindexer_lambda", return_value=result):
        return module.main()


def _ok(body):
    return {"statusCode": 200, "body": json.dumps(body)}


@pytest.mark.unit
class TestReindexUtilityExitCode:

    def test_reported_failures_exit_non_zero(self, reindex_utility):
        result = _ok({"message": "Reindexing completed with failures",
                      "failures": ["asset db1/a1: index write failed"]})
        assert _run_main(reindex_utility, result) == 1

    def test_function_error_payload_exits_non_zero(self, reindex_utility):
        result = {"errorType": "Runtime.ExitError", "errorMessage": "Task timed out after 900.00 seconds"}
        assert _run_main(reindex_utility, result) == 1

    def test_error_status_in_the_payload_exits_non_zero(self, reindex_utility):
        result = {"statusCode": 500, "body": json.dumps({"error": "boom"})}
        assert _run_main(reindex_utility, result) == 1

    def test_clean_run_exits_zero(self, reindex_utility):
        assert _run_main(reindex_utility, _ok({"message": "done", "failures": []})) == 0

    def test_run_without_failures_key_exits_zero(self, reindex_utility):
        assert _run_main(reindex_utility, _ok({"message": "done"})) == 0

    def test_invocation_error_exits_non_zero(self, reindex_utility):
        assert _run_main(reindex_utility, {"statusCode": 403, "error": "denied"}) == 1

    def test_timeout_still_exits_zero(self, reindex_utility):
        # Unchanged on 2.6: the Lambda function keeps processing in the background.
        assert _run_main(reindex_utility, {"timeout": True, "warning": "read timeout"}) == 0
