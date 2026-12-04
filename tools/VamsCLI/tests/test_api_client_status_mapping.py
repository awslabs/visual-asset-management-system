"""Status mapping of the API client methods (issue #372) and the 403 reading of the user list (issue #884).

`_make_request` turns every non-2xx into a generic `APIError` unless the caller passes
`raise_http_errors=True`. A method that maps 400, 404 or 409 onto its own typed error in
`except requests.exceptions.HTTPError` therefore has to pass it, or the mapping is never reached.
Tests that make `client.get()` raise an `HTTPError` skip `_make_request` and so cannot see that gap; the
tests here replace only `session.request`, the way `tools/VamsCLI/CLAUDE.md` asks.
"""

import ast
import inspect
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from vamscli.utils import api_client as api_client_module
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import (
    APIError,
    AssetAlreadyArchivedError,
    AssetNotArchivedError,
    AssetNotFoundError,
    AuthenticationError,
    DatabaseNotFoundError,
    PermissionDeniedError,
    TagTypeAlreadyExistsError,
    InvalidDatabaseDataError,
    AssetVersionNotFoundError,
)

BASE = "https://x.execute-api.us-east-1.amazonaws.com/api"
VERBS = {"get", "post", "put", "delete", "patch", "_make_request"}
# Methods whose 401/403 handling is their own and deliberate (the sign-in validation clears the saved
# credentials), so they keep the plain verb call.
EXEMPT = {"_make_request", "call_login_profile"}


def _client():
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "token"}
    return APIClient(BASE, profile_manager=profile_manager)


def _response(status, body, url=BASE + "/x"):
    response = requests.Response()
    response.status_code = status
    response.reason = {400: "Bad Request", 404: "Not Found", 409: "Conflict", 500: "Server Error"}.get(status, "Error")
    response.url = url
    response._content = json.dumps(body).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    return response


class _Wire:
    def __init__(self, monkeypatch, client, response):
        self.sends = 0

        def request(method, url, **kwargs):
            self.sends += 1
            return response

        monkeypatch.setattr(client.session, "request", request)
        monkeypatch.setattr(client, "_try_refresh_token", lambda token_before=None: False)


# --- 1. The ratchet -----------------------------------------------------------------------------

def _methods_with_http_error_handler():
    source = Path(inspect.getsourcefile(api_client_module)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    found = []
    for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
        for fn in cls.body:
            if not isinstance(fn, ast.FunctionDef) or fn.name in EXEMPT:
                continue
            handlers = [n for n in ast.walk(fn) if isinstance(n, ast.ExceptHandler) and n.type is not None
                        and "HTTPError" in ast.unparse(n.type)]
            if not handlers:
                continue
            calls = [n for n in ast.walk(fn)
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in VERBS
                     and isinstance(n.func.value, ast.Name) and n.func.value.id == "self"]
            found.append((cls.name, fn, calls, handlers))
    return found


def test_every_method_that_maps_an_http_error_opts_in():
    """A method with an `except HTTPError` arm must pass `raise_http_errors=True` on every request it sends.

    Without it `_make_request` raises a generic `APIError` first and the arm is dead code. This test is the
    ratchet for a new method: copy the opt-in from a neighbour.
    """
    offenders = []
    for cls_name, fn, calls, _handlers in _methods_with_http_error_handler():
        for call in calls:
            keywords = {k.arg: k.value for k in call.keywords}
            value = keywords.get("raise_http_errors")
            if value is None or ast.unparse(value) != "True":
                offenders.append(f"{cls_name}.{fn.name} line {call.lineno}")
    assert offenders == [], "methods that map an HTTP error without raise_http_errors=True: " + ", ".join(offenders)


def test_no_status_arm_still_converts_a_401_or_403_the_request_layer_already_raised():
    """`_make_request` raises AuthenticationError (401) and PermissionDeniedError (403) before any arm runs."""
    dead = []
    for cls_name, fn, _calls, handlers in _methods_with_http_error_handler():
        for handler in handlers:
            for node in ast.walk(handler):
                if isinstance(node, ast.If):
                    test = ast.unparse(node.test)
                    if "401" in test and "400" not in test and "404" not in test:
                        dead.append(f"{cls_name}.{fn.name} line {node.lineno}")
    assert dead == [], "dead 401/403 arms: " + ", ".join(dead)


# --- 2. Each mapped status reaches its own typed error, through the real request layer ----------

CASES = [
    pytest.param(lambda c: c.unarchive_asset("db", "a1"), 400, {"message": "Asset is not archived"},
                 AssetNotArchivedError, id="unarchive-not-archived"),
    pytest.param(lambda c: c.unarchive_asset("db", "a1"), 404, {"message": "Asset not found"},
                 AssetNotFoundError, id="unarchive-missing"),
    pytest.param(lambda c: c.archive_asset("db", "a1"), 400, {"message": "Asset is already archived"},
                 AssetAlreadyArchivedError, id="archive-already"),
    pytest.param(lambda c: c.archive_asset("db", "a1"), 404, {"message": "Asset not found"},
                 AssetNotFoundError, id="archive-missing"),
    pytest.param(lambda c: c.get_database("db"), 404, {"message": "Database not found"},
                 DatabaseNotFoundError, id="database-get-missing"),
    pytest.param(lambda c: c.delete_database("db"), 404, {"message": "Database not found"},
                 DatabaseNotFoundError, id="database-delete-missing"),
    pytest.param(lambda c: c.create_tag_types({"tagTypeName": "t"}), 400, {"message": "Tag type already exists"},
                 TagTypeAlreadyExistsError, id="tag-type-exists"),
    pytest.param(lambda c: c.get_asset_version("db", "a1", "9"), 404, {"message": "Asset version not found"},
                 AssetVersionNotFoundError, id="asset-version-missing"),
    pytest.param(lambda c: c.get_asset("db", "a1"), 404, {"message": "Asset not found"},
                 AssetNotFoundError, id="asset-get-missing"),
]


@pytest.mark.parametrize("call,status,body,expected", CASES)
def test_a_mapped_status_reaches_its_typed_error(monkeypatch, call, status, body, expected):
    client = _client()
    _Wire(monkeypatch, client, _response(status, body))

    with pytest.raises(expected) as excinfo:
        call(client)

    assert type(excinfo.value) is expected
    assert "Resource not found (404)" not in str(excinfo.value)
    assert "Invalid request (400)" not in str(excinfo.value)


def test_a_database_list_400_or_404_is_mapped_by_the_method(monkeypatch):
    client = _client()
    _Wire(monkeypatch, client, _response(400, {"message": "bad filter"}))
    with pytest.raises(APIError) as excinfo:
        client.list_databases()
    assert "bad filter" in str(excinfo.value)


def test_a_database_create_400_is_a_typed_error(monkeypatch):
    client = _client()
    _Wire(monkeypatch, client, _response(400, {"message": "Invalid database data"}))
    with pytest.raises(InvalidDatabaseDataError):
        client.create_database({"databaseId": "d"})


# --- 3. A generic status keeps its text, with no URL ---------------------------------------------

def _dummy_arguments(method):
    values = []
    for name, parameter in inspect.signature(method).parameters.items():
        if parameter.default is not inspect.Parameter.empty or parameter.kind in (
                inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        lowered = name.lower()
        if any(word in lowered for word in ("data", "params", "payload", "body", "request", "config")):
            values.append({})
        else:
            values.append("x")
    return values


SWEPT = sorted({fn.name for _cls, fn, _calls, _handlers in _methods_with_http_error_handler()
                if not fn.name.startswith("_")
                and any(isinstance(n, ast.Name) and n.id == "_generic_api_error" for n in ast.walk(fn))})


@pytest.mark.parametrize("method_name", SWEPT)
def test_a_500_reads_as_the_generic_server_error_and_never_names_the_url(monkeypatch, method_name):
    client = _client()
    wire = _Wire(monkeypatch, client, _response(500, {"message": "boom"}))
    method = getattr(client, method_name)
    try:
        method(*_dummy_arguments(method))
    except Exception as error:
        if wire.sends == 0:
            pytest.skip("rejects the generic dummy arguments before sending a request")
        assert isinstance(error, APIError), type(error)
        text = str(error)
        assert "Server error (500): boom. The VAMS API is experiencing issues. Please try again later." in text
        assert "for url" not in text and "500 Server Error" not in text
    else:
        pytest.fail(f"{method_name} did not raise on a 500")


def test_the_generic_swept_methods_were_not_all_skipped():
    """The 500 driver skips a method it cannot build arguments for; most of them must still run."""
    assert len(SWEPT) > 80


def test_a_409_shows_the_servers_message_not_the_raw_client_error(monkeypatch):
    client = _client()
    _Wire(monkeypatch, client, _response(409, {"message": "Bucket is disconnected"}))
    with pytest.raises(APIError) as excinfo:
        client.get_asset("db", "a1")
    text = str(excinfo.value)
    assert "Bucket is disconnected" in text
    assert "409 Client Error" not in text and "for url" not in text


# --- 4. Issue #884: the user list reads a 403 as a permission refusal ------------------------------

HANDLER_403 = {"message": "Not Authorized"}


def test_user_list_handler_403_is_a_permission_refusal(monkeypatch):
    client = _client()
    _Wire(monkeypatch, client, _response(403, HANDLER_403))
    with pytest.raises(PermissionDeniedError):
        client.list_cognito_users()


def test_user_list_authorizer_403_is_a_permission_refusal(monkeypatch):
    client = _client()
    response = _response(403, {"Message": "User is not authorized to access this resource with an explicit deny"})
    _Wire(monkeypatch, client, response)
    with pytest.raises(PermissionDeniedError) as excinfo:
        client.list_cognito_users()
    assert not isinstance(excinfo.value, AuthenticationError)


def test_a_role_without_the_user_route_prints_permission_denied(monkeypatch):
    """What `vamscli user cognito list` prints for such a role: the handler's heading is Permission Denied."""
    from tests.test_api_403_classification import _handled

    client = _client()
    _Wire(monkeypatch, client, _response(403, HANDLER_403))

    def run():
        client.list_cognito_users()

    error = None
    try:
        run()
    except PermissionDeniedError as caught:
        error = caught
    assert error is not None
    message = _handled(monkeypatch, error, json_mode=True)
    document = json.loads(message)
    assert document["error"].startswith("Permission Denied:")
    assert document["error_type"] == "PermissionDeniedError"


# --- 5. Command audit: a command that calls a method must catch the typed errors it raises ----------

# Call sites inside a helper function (not a command): the commands that call the helper hold the except.
_HELPER_CALL_SITES = {
    ("commands/assets.py", "list_asset_files"),
    ("commands/assetsExport.py", "export_asset"),
    ("commands/execution.py", "get_execution_results"),
    ("commands/sync.py", "get_file_info"),
}


def _exception_ancestors():
    tree = ast.parse((Path(api_client_module.__file__).parent / "exceptions.py").read_text(encoding="utf-8"))
    parents = {n.name: [ast.unparse(b) for b in n.bases] for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}

    def ancestors(name):
        found = {name}
        for base in parents.get(name, []):
            found |= ancestors(base)
        return found

    return parents, ancestors


def test_every_command_catches_the_typed_errors_of_the_methods_it_calls():
    parents, ancestors = _exception_ancestors()
    raised = {}
    for _cls, fn, _calls, handlers in _methods_with_http_error_handler():
        for handler in handlers:
            for node in ast.walk(handler):
                if isinstance(node, ast.Raise) and node.exc is not None:
                    name = ast.unparse(node.exc).split("(")[0]
                    if name in parents and name != "APIError":
                        raised.setdefault(fn.name, set()).add(name)

    commands_dir = Path(api_client_module.__file__).parent.parent / "commands"
    uncovered = set()
    for path in sorted(commands_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = "commands/" + path.relative_to(commands_dir).as_posix()

        def visit(node, handlers):
            if isinstance(node, ast.Try):
                names = []
                for handler in node.handlers:
                    if handler.type is None:
                        names.append("BaseException")
                    elif isinstance(handler.type, ast.Tuple):
                        names += [ast.unparse(e).split(".")[-1] for e in handler.type.elts]
                    else:
                        names.append(ast.unparse(handler.type).split(".")[-1])
                for statement in node.body:
                    visit(statement, handlers + names)
                for handler in node.handlers:
                    for statement in handler.body:
                        visit(statement, handlers)
                for statement in node.orelse + node.finalbody:
                    visit(statement, handlers)
                return
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in raised:
                for name in raised[node.func.attr]:
                    if not any(h in ancestors(name) or h in ("Exception", "BaseException") for h in handlers):
                        uncovered.add((relative, node.func.attr))
            for child in ast.iter_child_nodes(node):
                visit(child, handlers)

        visit(tree, [])

    assert uncovered - _HELPER_CALL_SITES == set(), (
        "commands that call a method without an except for its typed errors: "
        + ", ".join(f"{f}:{m}" for f, m in sorted(uncovered - _HELPER_CALL_SITES)))
