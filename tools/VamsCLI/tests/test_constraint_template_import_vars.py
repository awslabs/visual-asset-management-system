"""`role constraint template import`: --var / --role-name (issue #432) and the API's 400 message."""

import json
from unittest.mock import MagicMock

import pytest
import requests

from vamscli.main import cli
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import InvalidConstraintDataError

from tests.test_constraint import constraint_command_mocks  # noqa: F401 - fixture


def _template(variable_values=None):
    return {
        "metadata": {"name": "Database Admin"},
        "variableValues": variable_values if variable_values is not None else {"ROLE_NAME": "from-file", "A": "file"},
        "constraints": [{"name": "{{ROLE_NAME}}-c", "objectType": "web", "criteriaOr": [],
                         "groupPermissions": [{"action": "GET", "type": "allow"}]}],
    }


def _run(cli_runner, mocks, template, *extra):
    mocks['api_client'].import_constraints_template.return_value = {
        'success': True, 'message': 'ok', 'constraintsCreated': 1, 'constraintIds': ['u'], 'timestamp': 't'}
    result = cli_runner.invoke(cli, ['role', 'constraint', 'template', 'import', '-j', json.dumps(template), *extra])
    sent = (mocks['api_client'].import_constraints_template.call_args[0][0]
            if mocks['api_client'].import_constraints_template.called else None)
    return result, sent


def test_var_and_role_name_are_merged_into_variable_values(cli_runner, constraint_command_mocks):  # noqa: F811
    with constraint_command_mocks as mocks:
        result, sent = _run(cli_runner, mocks, _template({"X": "1"}),
                            '--var', 'A=1', '--var', 'B=2', '--role-name', 'R')
    assert result.exit_code == 0, result.output
    assert sent['variableValues'] == {"X": "1", "A": "1", "B": "2", "ROLE_NAME": "R"}


def test_flags_override_the_file(cli_runner, constraint_command_mocks):  # noqa: F811
    with constraint_command_mocks as mocks:
        result, sent = _run(cli_runner, mocks, _template(), '--var', 'A=flag', '--role-name', 'flag-role')
    assert result.exit_code == 0, result.output
    assert sent['variableValues']['A'] == 'flag'
    assert sent['variableValues']['ROLE_NAME'] == 'flag-role'


def test_role_name_flag_satisfies_the_role_name_check(cli_runner, constraint_command_mocks):  # noqa: F811
    with constraint_command_mocks as mocks:
        result, sent = _run(cli_runner, mocks, _template({}), '--role-name', 'R')
    assert result.exit_code == 0, result.output
    assert sent['variableValues'] == {"ROLE_NAME": "R"}


@pytest.mark.parametrize("pair", ["NOEQUALS", "=v", "bad key=1", "a-b=1"])
def test_a_malformed_pair_is_a_usage_error_and_sends_nothing(cli_runner, constraint_command_mocks, pair):  # noqa: F811
    with constraint_command_mocks as mocks:
        result, sent = _run(cli_runner, mocks, _template(), '--var', pair)
    assert result.exit_code == 2
    assert sent is None


def test_json_input_alone_is_unchanged(cli_runner, constraint_command_mocks):  # noqa: F811
    template = _template()
    with constraint_command_mocks as mocks:
        result, sent = _run(cli_runner, mocks, template)
    assert result.exit_code == 0, result.output
    assert sent['variableValues'] == template['variableValues']


def test_a_value_may_contain_an_equals_sign(cli_runner, constraint_command_mocks):  # noqa: F811
    with constraint_command_mocks as mocks:
        _result, sent = _run(cli_runner, mocks, _template(), '--var', 'Q=a=b')
    assert sent['variableValues']['Q'] == 'a=b'


# --- the API's 400 (a ROLE_NAME role that does not exist) reaches the user -------------------------

ROLE_MISSING = "Role 'ghost' does not exist. Create the role before importing a template for it."


def _client_answering_400():
    pm = MagicMock()
    pm.is_override_token.return_value = False
    pm.is_token_expired.return_value = False
    pm.load_auth_profile.return_value = {"access_token": "t"}
    client = APIClient("https://x.execute-api.us-east-1.amazonaws.com/api", profile_manager=pm)
    response = requests.Response()
    response.status_code = 400
    response.reason = "Bad Request"
    response.url = "https://x.execute-api.us-east-1.amazonaws.com/api/constraints/template/import"
    response._content = json.dumps({"message": ROLE_MISSING}).encode()
    response.headers["Content-Type"] = "application/json"
    client.session.request = lambda *a, **k: response
    return client


def test_the_client_maps_the_400_to_the_invalid_constraint_error_with_the_api_message():
    with pytest.raises(InvalidConstraintDataError) as excinfo:
        _client_answering_400().import_constraints_template(_template())
    assert ROLE_MISSING in str(excinfo.value)


def test_the_command_prints_the_apis_400_message_and_keeps_the_generic_error_type(
        cli_runner, constraint_command_mocks):  # noqa: F811
    with constraint_command_mocks as mocks:
        mocks['api_client'].import_constraints_template.side_effect = InvalidConstraintDataError(
            f"Invalid template data: {ROLE_MISSING}")
        result = cli_runner.invoke(cli, ['role', 'constraint', 'template', 'import',
                                         '-j', json.dumps(_template()), '--json-output'])
    assert result.exit_code != 0
    assert ROLE_MISSING in result.output
    assert '"error_type"' in result.output or 'Invalid Template Data' in result.output


# --- every shipped template imports through the command, with the usage metrics grants ----------------

import pathlib as _pathlib

_TEMPLATES = _pathlib.Path(__file__).resolve().parents[3] / "documentation" / "permissionsTemplates"
_WITH_FAVORITES = {"database-admin.json": 1, "database-user.json": 2, "database-readonly.json": 2,
                   "global-readonly.json": 2}


@pytest.mark.parametrize("template_name", sorted(p.name for p in _TEMPLATES.glob("*.json")))
def test_every_shipped_template_is_sent_whole(cli_runner, constraint_command_mocks, template_name):  # noqa: F811
    path = _TEMPLATES / template_name
    document = json.loads(path.read_text(encoding="utf-8"))
    with constraint_command_mocks as mocks:
        result, sent = _run(cli_runner, mocks, document, '--role-name', 'R', '--var', 'DATABASE_ID=db',
                            '--var', 'TAG_VALUE=t')
    assert result.exit_code == 0, result.output
    assert sent['constraints'] == document['constraints']
    favorites = [c['name'] for c in sent['constraints'] if c['name'].split('-api-routes-')[-1].startswith('favorite')]
    assert len(favorites) == _WITH_FAVORITES.get(template_name, 0)
