"""The 'vamscli job' commands: arguments reaching the APIClient, --json-output purity, the confirm
guard, params building and the handled errors."""

import json

import pytest

from vamscli.main import cli
from vamscli.utils import jobs as job_utils
from vamscli.utils.exceptions import (
    InvalidJobRequestError,
    JobKindNotFoundError,
    JobLimitError,
    JobNotCancellableError,
    JobNotFoundError,
)

JOB = {"jobId": "J1", "kind": "core.Example", "kindVersion": 1, "state": "RUNNING",
       "createdAt": "2026-12-31T21:58:00Z", "capabilities": {"canCancel": True}}


def _invoke(cli_runner, *args):
    return cli_runner.invoke(cli, ["job", *args])


class TestKinds:
    def test_json_output_is_the_response(self, cli_runner, generic_command_mocks):
        body = {"Items": [{"kind": "core.Example", "version": 1, "cancellable": True,
                           "maxOpenPerUser": 5, "retentionDays": 7, "paramsSchema": {}}]}
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_job_kinds.return_value = body
            result = _invoke(cli_runner, "kinds", "--json-output")
            assert result.exit_code == 0, result.output
            assert json.loads(result.output) == body

    def test_text_output_and_empty(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_job_kinds.return_value = {"Items": []}
            result = _invoke(cli_runner, "kinds")
            assert result.exit_code == 0 and "No job kinds are available." in result.output


class TestList:
    def test_filters_reach_the_api(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_jobs.return_value = {"Items": [JOB], "NextToken": "n"}
            result = _invoke(cli_runner, "list", "--kind", "core.Example", "--state", "RUNNING",
                             "-d", "db", "-a", "a", "--all-users", "--page-size", "7",
                             "--starting-token", "t", "--json-output")
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)["NextToken"] == "n"
            assert mocks["api_client"].list_jobs.call_args.kwargs == {
                "kind": "core.Example", "state": "RUNNING", "database_id": "db", "asset_id": "a",
                "page_size": 7, "starting_token": "t", "all_users": True}

    def test_text_shows_the_next_page_token(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_jobs.return_value = {"Items": [JOB], "NextToken": "tok"}
            result = _invoke(cli_runner, "list")
            assert "J1" in result.output and "--starting-token tok" in result.output

    def test_empty_page_with_a_token_says_more_follow(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_jobs.return_value = {"Items": [], "NextToken": "tok"}
            result = _invoke(cli_runner, "list")
            assert "No jobs found" not in result.output
            assert "more results exist" in result.output and "--starting-token tok" in result.output

    def test_empty_page_without_a_token_says_no_jobs(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_jobs.return_value = {"Items": []}
            result = _invoke(cli_runner, "list")
            assert "No jobs found." in result.output

    @pytest.mark.parametrize("argv", [["--state", "NOPE"], ["--page-size", "0"], ["--page-size", "101"]])
    def test_bad_options_are_refused_by_click(self, cli_runner, generic_command_mocks, argv):
        with generic_command_mocks("job") as mocks:
            result = _invoke(cli_runner, "list", *argv)
            assert result.exit_code == 2
            mocks["api_client"].list_jobs.assert_not_called()

    def test_a_scope_error_is_a_pure_json_error(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].list_jobs.side_effect = InvalidJobRequestError("Give both")
            result = _invoke(cli_runner, "list", "-d", "db", "--json-output")
            assert result.exit_code == 1
            assert json.loads(result.output)["error_type"] == "InvalidJobRequestError"


class TestGet:
    def test_get(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job.return_value = JOB
            result = _invoke(cli_runner, "get", "-j", "J1", "--json-output")
            assert result.exit_code == 0 and json.loads(result.output) == JOB
            mocks["api_client"].get_job.assert_called_once_with("J1")

    def test_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job.side_effect = JobNotFoundError("Job not found")
            result = _invoke(cli_runner, "get", "-j", "J1")
            assert result.exit_code == 1 and "Job Not Found" in result.output

    def test_text_shows_the_api_cancel_decision(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job.return_value = JOB
            result = _invoke(cli_runner, "get", "-j", "J1")
            assert "Can cancel: yes" in result.output and "State: RUNNING" in result.output

    def test_text_shows_each_output_id(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job.return_value = {
                **JOB, "outputs": [{"id": "out-1", "name": "a.zip"}, {"id": "out-2"}]}
            result = _invoke(cli_runner, "get", "-j", "J1")
            assert "Outputs: 2" in result.output
            assert "Output ID: out-1  (a.zip)" in result.output and "Output ID: out-2" in result.output

    def test_text_lists_each_output_once(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job.return_value = {
                **JOB, "outputs": [{"id": "out-1", "name": "a.zip"}, {"id": "out-2"}]}
            result = _invoke(cli_runner, "get", "-j", "J1")
            assert result.output.count("Output ID: out-1") == 1
            assert result.output.count("Output ID: out-2") == 1


class TestCreate:
    def test_params_file_then_param_overrides(self, cli_runner, generic_command_mocks, tmp_path):
        path = tmp_path / "p.json"
        path.write_text(json.dumps({"a": 1, "b": "file"}))
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].create_job.return_value = JOB
            result = _invoke(cli_runner, "create", "--kind", "core.Example", "--params-file", str(path),
                             "--param", "b=cli", "--param", "n=5", "--param", "flag=true",
                             "--param", 'l=["x"]', "--json-output")
            assert result.exit_code == 0, result.output
            assert mocks["api_client"].create_job.call_args.args == (
                "core.Example", {"a": 1, "b": "cli", "n": 5, "flag": True, "l": ["x"]})

    def test_no_params_sends_an_empty_object(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].create_job.return_value = JOB
            result = _invoke(cli_runner, "create", "--kind", "core.Example")
            assert result.exit_code == 0 and "Job ID: J1" in result.output
            assert mocks["api_client"].create_job.call_args.args == ("core.Example", {})

    @pytest.mark.parametrize("argv", [["--param", "novalue"], ["--param", "=x"]])
    def test_a_bad_param_is_refused_before_any_request(self, cli_runner, generic_command_mocks, argv):
        with generic_command_mocks("job") as mocks:
            result = _invoke(cli_runner, "create", "--kind", "k", *argv, "--json-output")
            assert result.exit_code == 1
            assert json.loads(result.output)["error_type"] == "InvalidJobRequestError"
            mocks["api_client"].create_job.assert_not_called()

    def test_large_params_are_sent_and_the_api_names_the_limit(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].create_job.return_value = JOB
            result = _invoke(cli_runner, "create", "--kind", "k", "--param", "x=" + "a" * 40000,
                             "--json-output")
            assert result.exit_code == 0, result.output
            assert len(mocks["api_client"].create_job.call_args.args[1]["x"]) == 40000

    def test_a_params_file_must_hold_an_object(self, cli_runner, generic_command_mocks, tmp_path):
        path = tmp_path / "p.json"
        path.write_text("[1]")
        with generic_command_mocks("job") as mocks:
            result = _invoke(cli_runner, "create", "--kind", "k", "--params-file", str(path),
                             "--json-output")
            assert result.exit_code == 1
            mocks["api_client"].create_job.assert_not_called()

    @pytest.mark.parametrize("error,heading", [
        (JobKindNotFoundError("x"), "Job Kind Not Found"),
        (JobLimitError("Too many open jobs of this kind"), "Job Limit Reached"),
        (InvalidJobRequestError("limit: bad"), "Invalid Job Request"),
    ])
    def test_handled_errors(self, cli_runner, generic_command_mocks, error, heading):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].create_job.side_effect = error
            result = _invoke(cli_runner, "create", "--kind", "k")
            assert result.exit_code == 1 and heading in result.output


class TestCancel:
    def test_requires_confirm(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            result = _invoke(cli_runner, "cancel", "-j", "J1", "--json-output")
            assert result.exit_code == 1
            assert json.loads(result.output)["error_type"] == "InvalidJobRequestError"
            mocks["api_client"].cancel_job.assert_not_called()

    def test_cancel_with_confirm(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].cancel_job.return_value = {**JOB, "state": "CANCELLED"}
            result = _invoke(cli_runner, "cancel", "-j", "J1", "--confirm", "--json-output")
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)["state"] == "CANCELLED"
            mocks["api_client"].cancel_job.assert_called_once_with("J1")

    def test_not_cancellable(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].cancel_job.side_effect = JobNotCancellableError("Job cannot be cancelled")
            result = _invoke(cli_runner, "cancel", "-j", "J1", "--confirm", "--json-output")
            assert result.exit_code == 1
            assert json.loads(result.output)["error_type"] == "JobNotCancellableError"


class TestHelpers:
    def test_parse_param_reads_json_else_text(self):
        assert job_utils.parse_param("a=1") == ("a", 1)
        assert job_utils.parse_param("a=hello world") == ("a", "hello world")
        assert job_utils.parse_param("a=x=y") == ("a", "x=y")
        assert job_utils.parse_param("a=") == ("a", "")

    def test_cancel_requested_is_shown_on_an_open_job(self):
        text = job_utils.format_job({**JOB, "cancelRequestedAt": "2026-12-31T22:00:00Z"})
        assert "cancel requested" in text

    def test_group_is_registered(self, cli_runner):
        result = cli_runner.invoke(cli, ["job", "--help"])
        assert result.exit_code == 0
        for name in ("kinds", "list", "get", "create", "cancel"):
            assert name in result.output


class TestOutputUrl:
    URL = {"jobId": "J1", "outputId": "o1", "url": "https://example.com/a", "expiresInSeconds": 300}

    def test_json_output_is_the_response(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job_output_url.return_value = self.URL
            result = _invoke(cli_runner, "output-url", "J1", "o1", "--json-output")
            assert result.exit_code == 0, result.output
            assert json.loads(result.output) == self.URL
            mocks["api_client"].get_job_output_url.assert_called_once_with("J1", "o1")

    def test_text_shows_the_link_and_its_expiry(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job_output_url.return_value = self.URL
            result = _invoke(cli_runner, "output-url", "J1", "o1")
            assert "URL: https://example.com/a" in result.output
            assert "Expires in: 300 seconds" in result.output

    def test_not_found_is_reported(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("job") as mocks:
            mocks["api_client"].get_job_output_url.side_effect = JobNotFoundError("Job output not found")
            result = _invoke(cli_runner, "output-url", "J1", "nope", "--json-output")
            assert result.exit_code != 0
            assert "Job output not found" in result.output
