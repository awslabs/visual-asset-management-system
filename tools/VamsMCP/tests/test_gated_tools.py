"""The write and destructive tool BODIES, executed.

S6-TOOLS-006. The mutating half of this server — the half that can damage a deployment — was covered
only by regex/AST assertions over its own source. The tools are defined inside
`if CONFIG.enable_writes:` / `if CONFIG.enable_destructive:` blocks and `CONFIG = Config.from_env()`
runs once at import, so at collection time those 28 functions did not exist: `_docstring_of()` and
`_source_of()` in `test_server_tools.py` parse the file with `ast` because there is nothing to call.
Payload key names, defaults, and the confirmation flags were therefore unverified. A backend rename of
`relativeKey`, or a `metadataValueType` that became a required enum, would keep every test green and
surface as a 400 against a live deployment.

The other half of the gap was directional. `test_write_tools_gated_off_by_default` and
`test_destructive_tools_gated_off_by_default` assert only ABSENCE, so a write tool accidentally placed
under `if CONFIG.enable_destructive:` — or a misspelled env var — left the tool unreachable with
writes on, and nothing failed. `test_every_gated_tool_is_registered_with_both_gates_on` below is the
positive control for a tool that no gate registers, and
`test_writes_alone_register_every_write_tool_and_no_destructive_tool` for one under the other gate.

The reload is the only way in: the gate decision happens at import, before any fixture runs. The
fixture manages `os.environ` directly rather than through `monkeypatch`, because monkeypatch's undo
runs AFTER the fixture body finishes and the restoring reload has to see the cleared environment.
`tests/conftest.py` clears those variables for the session, and its autouse fixture is the backstop
against a leak from here.
"""

import importlib
import os
from unittest.mock import MagicMock

import pytest

from vams_mcp import server as server_module

# The contract, stated here rather than derived from the source: a test that reads the same file it is
# checking cannot notice a tool that moved between the two blocks.
WRITE_TOOLS = (
    "create_database",
    "create_asset",
    "update_asset",
    "set_asset_metadata",
    "set_file_metadata",
    "set_primary_file",
    "revert_file_version",
    "create_folder",
    "create_asset_version",
    "move_file",
    "copy_file",
    "create_asset_link",
    "create_tag",
    "update_tag",
    "create_tag_type",
    "update_tag_type",
    "create_pipeline",
    "update_pipeline",
    "create_pipeline_template",
    "update_pipeline_template",
    "set_pipeline_template_tag_schema",
    "create_workflow",
    "update_workflow",
    "set_workflow_trigger",
    "execute_workflow",
    "rerun_execution",
    "abort_execution",
    "add_comment",
    "update_comment",
    "create_subscription",
    "update_subscription",
    "create_metadata_schema",
    "update_metadata_schema",
    "create_api_key",
    "create_user_api_key",
    "update_api_key",
    "update_user_api_key",
    "create_zip_download",
    "get_zip_download_url",
    "create_compliance_schema",
    "update_compliance_schema",
    "bind_compliance_schema",
    "unbind_compliance_schema",
    "evaluate_asset_compliance",
    "sweep_compliance_schema",
    "evaluate_database_compliance",
    "release_quarantine",
    "grant_quarantine_exception",
    "create_compliance_cascade",
    "approve_compliance_cascade",
    "reject_compliance_cascade",
)

DESTRUCTIVE_TOOLS = (
    "archive_asset",
    "unarchive_asset",
    "delete_asset",
    "delete_database",
    "register_bucket",
    "update_bucket",
    "validate_bucket",
    "delete_bucket",
    "archive_file",
    "unarchive_file",
    "delete_file",
    "delete_asset_link",
    "delete_asset_metadata",
    "delete_tag",
    "delete_tag_type",
    "archive_pipeline",
    "unarchive_pipeline",
    "archive_workflow",
    "unarchive_workflow",
    "delete_pipeline_template",
    "delete_workflow_trigger",
    "permanent_delete_execution",
    "delete_comment",
    "delete_subscription",
    "unsubscribe",
    "delete_metadata_schema",
    "delete_api_key",
    "delete_user_api_key",
    "cancel_zip_download",
    "delete_zip_download",
    "delete_compliance_schema",
)

GATE_VARS = ("VAMS_ENABLE_WRITES", "VAMS_ENABLE_DESTRUCTIVE")


@pytest.fixture
def enabled_server():
    """Reimport `vams_mcp.server` with both gates on, then restore the default-gate module."""
    for name in GATE_VARS:
        os.environ[name] = "true"
    importlib.reload(server_module)
    try:
        # Control for every test in this file: if the reload did not take, the tools below would be
        # AttributeErrors and the reader would be left guessing why.
        assert server_module.CONFIG.enable_writes is True
        assert server_module.CONFIG.enable_destructive is True
        yield server_module
    finally:
        for name in GATE_VARS:
            os.environ.pop(name, None)
        importlib.reload(server_module)


@pytest.fixture
def gated(enabled_server, monkeypatch):
    """The reloaded server with a mocked client. Yields (module, client)."""
    client = MagicMock()
    # unwrap_message is a staticmethod on the real client and several tools route through it, so use
    # the real implementation rather than a mock that returns another mock.
    client.unwrap_message = enabled_server.VamsClient.unwrap_message
    client.config = enabled_server.CONFIG
    monkeypatch.setattr(enabled_server, "CLIENT", client)
    return enabled_server, client


# --- Registration -----------------------------------------------------------


@pytest.mark.asyncio
async def test_every_gated_tool_is_registered_with_both_gates_on(enabled_server):
    """The direction the gate-off tests cannot see.

    A `def` that landed after the `if __name__` entrypoint keeps all four registration tests in
    test_server_tools.py green while making the tool unreachable. A write tool that drifted one block
    down into the destructive section is still registered here; the next test catches it.
    """
    names = {tool.name for tool in await enabled_server.mcp.list_tools()}
    missing = sorted(set(WRITE_TOOLS + DESTRUCTIVE_TOOLS) - names)
    assert not missing, f"tools are not registered with both gates on: {missing}"


@pytest.mark.asyncio
async def test_writes_alone_register_every_write_tool_and_no_destructive_tool():
    """The split between the two tuples: a write tool filed under the destructive gate is absent here,
    and a destructive tool filed under the writes gate is present."""
    os.environ["VAMS_ENABLE_WRITES"] = "true"
    importlib.reload(server_module)
    try:
        assert server_module.CONFIG.enable_writes is True
        assert server_module.CONFIG.enable_destructive is False
        names = {tool.name for tool in await server_module.mcp.list_tools()}
    finally:
        os.environ.pop("VAMS_ENABLE_WRITES", None)
        importlib.reload(server_module)
    missing = sorted(set(WRITE_TOOLS) - names)
    leaked = sorted(set(DESTRUCTIVE_TOOLS) & names)
    assert not missing, f"write tools not registered with writes alone on: {missing}"
    assert not leaked, f"destructive tools registered with writes alone on: {leaked}"


@pytest.mark.asyncio
async def test_the_read_tools_survive_enabling_the_gates(enabled_server):
    """Control: the reload must produce a complete server, not just the gated half."""
    names = {tool.name for tool in await enabled_server.mcp.list_tools()}
    for expected in ("list_databases", "get_asset", "search_assets", "list_executions"):
        assert expected in names


def test_the_readme_documents_every_gated_tool(enabled_server):
    """The README tool list is the only place the parameter set is documented outside the docstring,
    so a tool absent from it is one an operator deciding what to enable never sees."""
    from pathlib import Path

    import vams_mcp

    readme = (Path(vams_mcp.__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert readme, "README.md was not read, so this assertion would be vacuous"
    missing = [name for name in WRITE_TOOLS + DESTRUCTIVE_TOOLS if f"`{name}`" not in readme]
    assert not missing, f"gated tools missing from the README tool list: {missing}"


# --- Write tool payloads ----------------------------------------------------


def test_create_asset_payload_keys(gated):
    server, client = gated
    server.create_asset("db1", "My Asset", "A description", is_distributable=True, tags=["t1"])
    payload = client.api.create_asset.call_args.args[0]
    assert payload == {
        "databaseId": "db1",
        "assetName": "My Asset",
        "description": "A description",
        "isDistributable": True,
        "tags": ["t1"],
    }


def test_create_asset_defaults_to_non_distributable_and_no_tags(gated):
    server, client = gated
    server.create_asset("db1", "My Asset", "A description")
    payload = client.api.create_asset.call_args.args[0]
    assert payload["isDistributable"] is False
    assert payload["tags"] == []


def test_create_folder_normalizes_a_missing_trailing_slash(gated):
    """The backend requires `relativeKey` to end in a slash; a folder path without one is a 400."""
    server, client = gated
    server.create_folder("db1", "a1", "sub/dir")
    assert client.api.create_folder.call_args.args[2] == {"relativeKey": "sub/dir/"}


def test_create_folder_leaves_an_existing_trailing_slash_alone(gated):
    server, client = gated
    server.create_folder("db1", "a1", "sub/dir/")
    assert client.api.create_folder.call_args.args[2] == {"relativeKey": "sub/dir/"}


def test_set_asset_metadata_builds_the_item_list(gated):
    server, client = gated
    server.set_asset_metadata("db1", "a1", {"k": 1, "s": "v"})
    args = client.api.update_asset_metadata_v2.call_args
    assert args.args[0] == "db1"
    assert args.args[1] == "a1"
    assert args.args[2] == [
        {"metadataKey": "k", "metadataValue": "1", "metadataValueType": "string"},
        {"metadataKey": "s", "metadataValue": "v", "metadataValueType": "string"},
    ]
    # An upsert, not a replace: `replace` would delete every key the caller did not list.
    assert args.kwargs["update_type"] == "update"


def test_create_asset_version_uses_the_latest_files(gated):
    server, client = gated
    server.create_asset_version("db1", "a1", "a comment")
    assert client.api.create_asset_version.call_args.args[2] == {
        "useLatestFiles": True,
        "comment": "a comment",
    }


def test_create_asset_version_omits_an_absent_alias(gated):
    """An empty `versionAlias` is a meaningful value (it clears the alias), so it must not be sent
    just because the parameter defaulted."""
    server, client = gated
    server.create_asset_version("db1", "a1", "a comment")
    assert "versionAlias" not in client.api.create_asset_version.call_args.args[2]

    server.create_asset_version("db1", "a1", "a comment", version_alias="v1.0")
    assert client.api.create_asset_version.call_args.args[2]["versionAlias"] == "v1.0"


def test_update_asset_forwards_the_updates_unchanged(gated):
    server, client = gated
    server.update_asset("db1", "a1", {"description": "new"})
    assert client.api.update_asset.call_args.args == ("db1", "a1", {"description": "new"})


def test_create_database_payload_keys(gated):
    server, client = gated
    server.create_database("db1", "desc", "bucket-1")
    assert client.api.create_database.call_args.args[0] == {
        "databaseId": "db1",
        "description": "desc",
        "defaultBucketId": "bucket-1",
    }


# --- abort_execution: write-tier, but an irreversible group fan-out ---------


def test_abort_execution_aborts_a_single_run(gated):
    server, client = gated
    client.api.abort_execution.return_value = {"message": "Execution aborted"}
    result = server.abort_execution("e1")
    assert result == {"message": "Execution aborted"}
    client.api.abort_execution.assert_called_once_with("e1", group_id=None)


def test_abort_execution_relays_the_not_running_message_of_a_finished_run(gated):
    """Issue #344: the handler says a finished run was not aborted. The tool returns that sentence
    unchanged, with its siblings, and adds no "aborted" claim of its own."""
    server, client = gated
    not_running = "Execution was not running (status SUCCEEDED), so it was not aborted."
    client.api.abort_execution.return_value = {"message": not_running, "warnings": ["w1"]}
    result = server.abort_execution("e1")
    assert result == {"message": not_running, "warnings": ["w1"]}


def test_abort_execution_forwards_warnings_and_not_abortable(gated):
    """D5 (Pattern 7). An abort that left a sub-process running answers `message` with two sibling
    arrays, `warnings` and `notAbortable`. A string `message` is not an envelope, so plain unwrapping
    returns the whole dict — and the agent sees what was left running. Pinned so a later switch to a
    projection that keeps only `message` cannot silently re-open the gap the CLI had."""
    server, client = gated
    not_abortable = [{"resourceType": "slurmJob", "label": "Mock Slurm job",
                      "stageName": "MockTrain", "locator": "slurm-00001"}]
    client.api.abort_execution.return_value = {
        "message": "Execution aborted",
        "warnings": ["Sub-process of type 'slurmJob' (slurm-00001) could not be aborted"],
        "notAbortable": not_abortable,
    }
    result = server.abort_execution("e1")
    assert result["message"] == "Execution aborted"
    assert result["notAbortable"] == not_abortable
    assert result["warnings"] == ["Sub-process of type 'slurmJob' (slurm-00001) could not be aborted"]


def test_abort_execution_docstring_tells_the_agent_what_not_abortable_means(gated):
    """Rule 8: the tool description is the only place an agent learns not to trust the ABORTED
    status when `notAbortable` is non-empty."""
    server, _client = gated
    doc = server.abort_execution.__doc__ or ""
    assert "notAbortable" in doc
    assert "still running" in doc


def test_a_group_abort_keeps_its_counts_and_the_description_says_what_is_listed(gated):
    """A group abort lists only the members that call aborted and counts the rest; the tool passes the
    counts through, and its description tells the agent the list is not the whole group."""
    server, client = gated
    client.api.abort_execution.return_value = {"message": {
        "groupId": "g1", "results": [{"executionId": "e9", "status": "aborted"}], "abortedThisCall": 1,
        "alreadyTerminalCount": 400, "moreRemaining": True, "remainingCount": 700}}
    result = server.abort_execution("e1", group_id="g1")
    assert result["alreadyTerminalCount"] == 400 and result["remainingCount"] == 700
    assert "only what this call aborted" in (server.abort_execution.__doc__ or "")


def test_abort_execution_forwards_the_group_id_by_keyword(gated):
    """The group form fans out across every active run in the group. `APIClient.abort_execution`
    takes `group_id` as a keyword; passing it positionally would land in the wrong parameter."""
    server, client = gated
    client.api.abort_execution.return_value = {"message": {"groupId": "grp-7", "results": []}}
    server.abort_execution("e1", group_id="grp-7")
    client.api.abort_execution.assert_called_once_with("e1", group_id="grp-7")


def test_abort_execution_forwards_group_warnings(gated):
    server, client = gated
    client.api.abort_execution.return_value = {
        "message": {"groupId": "grp-7", "results": [{"executionId": "e1", "status": "aborted"}]},
        "warnings": ["e1: Sub-process may still be running"],
    }
    assert server.abort_execution("e1", group_id="grp-7") == {
        "groupId": "grp-7", "results": [{"executionId": "e1", "status": "aborted"}],
        "warnings": ["e1: Sub-process may still be running"],
    }


def test_abort_execution_forwards_group_warnings_and_not_abortable(gated):
    """A group abort nests its results under `message` and reports BOTH arrays beside it, each
    attributed to its member; unwrapping must keep both or the agent reads a clean group abort."""
    server, client = gated
    not_abortable = [{"executionId": "e2", "resourceType": "slurmJob", "label": "Mock Slurm job",
                      "stageName": "MockTrain", "locator": "slurm-00001"}]
    results = [{"executionId": "e1", "status": "aborted"}, {"executionId": "e2", "status": "aborted"}]
    client.api.abort_execution.return_value = {
        "message": {"groupId": "grp-7", "results": results},
        "warnings": ["e1: Sub-process may still be running"],
        "notAbortable": not_abortable,
    }
    assert server.abort_execution("e1", group_id="grp-7") == {
        "groupId": "grp-7", "results": results,
        "warnings": ["e1: Sub-process may still be running"],
        "notAbortable": not_abortable,
    }


def test_abort_execution_docstring_describes_the_group_arrays(gated):
    server, _client = gated
    doc = server.abort_execution.__doc__ or ""
    assert "group abort" in doc and "`executionId`" in doc


def test_rerun_execution_forwards_the_group_id_by_keyword(gated):
    server, client = gated
    client.api.rerun_execution.return_value = {"message": {"executionId": "e2"}}
    server.rerun_execution("e1", execution_group_id="grp-1")
    assert client.api.rerun_execution.call_args.kwargs["execution_group_id"] == "grp-1"


# --- Destructive tool payloads ---------------------------------------------


def test_delete_asset_sends_the_required_confirmation_field(gated):
    """`confirmPermanentDelete` is a REQUIRED-TRUE field of the delete request, not a bypassable
    guard: `DeleteAssetRequestModel` declares an `always=True` validator that rejects any other
    value, and `assetService` rejects a false one, so `confirm=True` is the only way to perform the
    operation at all. The controls on this tool are the destructive gate, its name, and its docstring.
    """
    server, client = gated
    server.delete_asset("db1", "a1", reason="cleanup")
    args = client.api.delete_asset_permanent.call_args
    assert args.args == ("db1", "a1")
    assert args.kwargs == {"reason": "cleanup", "confirm": True}


def test_archive_asset_passes_none_for_an_empty_reason(gated):
    """An empty string is not "no reason": the APIClient omits the field only for None."""
    server, client = gated
    server.archive_asset("db1", "a1")
    assert client.api.archive_asset.call_args.kwargs["reason"] is None


def test_unarchive_asset_forwards_unarchive_files(gated):
    server, client = gated
    server.unarchive_asset("db1", "a1", unarchive_files=True)
    kwargs = client.api.unarchive_asset.call_args.kwargs
    assert kwargs["unarchive_files"] is True
    assert kwargs["reason"] is None


def test_unarchive_asset_leaves_files_archived_by_default(gated):
    server, client = gated
    server.unarchive_asset("db1", "a1")
    assert client.api.unarchive_asset.call_args.kwargs["unarchive_files"] is False


@pytest.mark.parametrize(
    "tool,api_method",
    [("unarchive_pipeline", "update_pipeline"), ("unarchive_workflow", "update_workflow")],
)
def test_unarchive_re_enables_the_row(gated, tool, api_method):
    """Archiving also DISABLES, so clearing only `archived` restores a row that lists normally and
    cannot be executed."""
    server, client = gated
    getattr(client.api, api_method).return_value = {"message": {}}
    getattr(server, tool)("db1", "x1")
    assert getattr(client.api, api_method).call_args.args[2] == {"archived": False, "enabled": True}


@pytest.mark.parametrize(
    "tool,api_method",
    [("unarchive_pipeline", "update_pipeline"), ("unarchive_workflow", "update_workflow")],
)
def test_unarchive_keep_disabled_restores_without_enabling(gated, tool, api_method):
    server, client = gated
    getattr(client.api, api_method).return_value = {"message": {}}
    getattr(server, tool)("db1", "x1", keep_disabled=True)
    assert getattr(client.api, api_method).call_args.args[2] == {"archived": False}


def test_permanent_delete_execution_unwraps_the_envelope(gated):
    server, client = gated
    client.api.permanent_delete_execution.return_value = {"message": {"deleted": True}}
    assert server.permanent_delete_execution("e1") == {"deleted": True}


def test_delete_database_forwards_the_id(gated):
    server, client = gated
    server.delete_database("db1")
    client.api.delete_database.assert_called_once_with("db1")


# --- Comment writes ---------------------------------------------------------


def test_add_comment_returns_the_id_the_api_generated(gated):
    """The API generates the comment id and returns it; the tool reports that id, so the comment can
    be addressed again, and sends none of its own."""
    server, client = gated
    client.api.add_comment.return_value = {"message": "Succeeded", "commentId": "c-from-api"}

    result = server.add_comment("db1", "a1", "v1", "some text")

    assert client.api.add_comment.call_args.args == ("db1", "a1", "v1", "some text")
    assert result["commentId"] == "c-from-api"
    assert result["message"] == "Succeeded"


def test_add_comment_wraps_a_non_dict_acknowledgement(gated):
    server, client = gated
    client.api.add_comment.return_value = "Succeeded"
    assert server.add_comment("db1", "a1", "v1", "some text") == {"response": "Succeeded"}


def test_add_comment_argument_order_puts_the_body_last(gated):
    """Four strings in a row: a transposition raises nothing and stores the body as the version."""
    server, client = gated
    client.api.add_comment.return_value = {"message": "Succeeded", "commentId": "c1"}
    server.add_comment("db1", "a1", "v1", "the body")
    args = client.api.add_comment.call_args.args
    assert args[2] == "v1" and args[3] == "the body"


def test_update_comment_forwards_all_four_values_in_order(gated):
    server, client = gated
    client.api.update_comment.return_value = {"message": "Succeeded"}
    server.update_comment("db1", "a1", "c1", "new text")
    assert client.api.update_comment.call_args.args == ("db1", "a1", "c1", "new text")


# --- Subscription writes ----------------------------------------------------
#
# Every subscription method takes (event_name, entity_name, database_id, entity_id, subscribers)
# while the tools take database_id and entity_id first so the two defaults can sit at the end. All
# five are strings or a list of them, so a transposition is accepted by the client, sent to the API,
# and rejected — or worse, accepted against the wrong entity. The positional assertions below are
# the whole guard.


def test_create_subscription_defaults_to_asset_version_change_on_asset(gated):
    server, client = gated
    client.api.create_subscription.return_value = {"message": "success"}
    server.create_subscription("db-1", "asset-1", ["user-a", "user-b"])
    assert client.api.create_subscription.call_args.args == (
        "Asset Version Change",
        "Asset",
        "db-1",
        "asset-1",
        ["user-a", "user-b"],
    )


def test_create_subscription_forwards_an_explicit_event_and_entity(gated):
    server, client = gated
    client.api.create_subscription.return_value = {"message": "success"}
    server.create_subscription(
        "db-1", "asset-1", ["user-a"], event_name="Some Event", entity_name="Other"
    )
    assert client.api.create_subscription.call_args.args == (
        "Some Event",
        "Other",
        "db-1",
        "asset-1",
        ["user-a"],
    )


def test_update_subscription_sends_the_list_as_given(gated):
    """The tool forwards the list as given and reads nothing first; the API decides the call."""
    server, client = gated
    client.api.update_subscription.return_value = {"message": "success"}
    server.update_subscription("db-1", "asset-1", ["only-user"])
    assert client.api.update_subscription.call_args.args == (
        "Asset Version Change",
        "Asset",
        "db-1",
        "asset-1",
        ["only-user"],
    )
    # No read-modify-write: nothing was listed in order to build that payload.
    assert not client.api.list_subscriptions.called


# --- Metadata-schema writes -------------------------------------------------


def test_create_metadata_schema_forwards_the_body_unchanged(gated):
    """`fields` is nested (`{"fields": [...]}`) and the tool must not flatten or rewrap it."""
    server, client = gated
    body = {
        "databaseId": "GLOBAL",
        "metadataSchemaEntityType": "assetMetadata",
        "schemaName": "s1",
        "fields": {"fields": [{"metadataKey": "k"}]},
    }
    client.api.create_metadata_schema.return_value = {"success": True, "metadataSchemaId": "ms-1"}

    result = server.create_metadata_schema(body)

    assert client.api.create_metadata_schema.call_args.args[0] == body
    # Unenveloped, unlike the pipeline/workflow methods: returned through, not unwrapped.
    assert result == {"success": True, "metadataSchemaId": "ms-1"}


def test_update_metadata_schema_passes_the_id_beside_the_body_not_inside_it(gated):
    """The endpoint identifies the schema from a metadataSchemaId in the BODY, and the APIClient
    injects it into a copy. The tool passes the id as its own argument; putting it in the dict here
    instead would leave the id absent whenever the caller's dict already had one."""
    server, client = gated
    client.api.update_metadata_schema.return_value = {"success": True}
    server.update_metadata_schema("ms-1", {"enabled": False})
    assert client.api.update_metadata_schema.call_args.args == ("ms-1", {"enabled": False})


# --- Comment / subscription / metadata-schema deletes -----------------------


def test_delete_comment_forwards_the_database_asset_and_comment(gated):
    server, client = gated
    client.api.delete_comment.return_value = {"message": "Comment deleted"}
    server.delete_comment("db1", "a1", "c1")
    assert client.api.delete_comment.call_args.args == ("db1", "a1", "c1")


def test_delete_subscription_removes_the_record_not_the_listed_users(gated):
    """`subscribers` is required by the endpoint and then ignored by it. The assertion is that the
    tool reaches the /subscriptions DELETE — the whole-record route — and not /unsubscribe."""
    server, client = gated
    client.api.delete_subscription.return_value = {"message": "success"}
    server.delete_subscription("db-1", "asset-1", ["user-a"])
    assert client.api.delete_subscription.call_args.args == (
        "Asset Version Change",
        "Asset",
        "db-1",
        "asset-1",
        ["user-a"],
    )
    assert not client.api.unsubscribe.called


def test_unsubscribe_is_a_different_route_and_takes_one_subscriber(gated):
    """Collapsing the two into one tool would make "remove this user" delete everyone's
    subscription. The endpoint also removes only the FIRST list entry while unsubscribing every
    entry from the topic, which is why this passes a single value rather than a list."""
    server, client = gated
    client.api.unsubscribe.return_value = {"message": "success"}
    server.unsubscribe("db-1", "asset-1", "user-a")
    assert client.api.unsubscribe.call_args.args == (
        "Asset Version Change",
        "Asset",
        "db-1",
        "asset-1",
        "user-a",
    )
    assert not client.api.delete_subscription.called


def test_delete_metadata_schema_takes_no_confirmation_parameter(gated):
    """`confirmDelete` is a REQUIRED-TRUE field of the request contract — the model's always=True
    validator rejects any other value — so `APIClient.delete_metadata_schema` always sends it and
    there is no interlock to surface. The controls are the destructive gate, the name, the docstring.
    """
    import inspect

    server, client = gated
    client.api.delete_metadata_schema.return_value = {"success": True, "operation": "delete"}
    server.delete_metadata_schema("db1", "ms-1")
    assert client.api.delete_metadata_schema.call_args.args == ("db1", "ms-1")
    assert client.api.delete_metadata_schema.call_args.kwargs == {}
    parameters = inspect.signature(server.delete_metadata_schema).parameters
    assert "confirm" not in parameters and "confirm_delete" not in parameters


# --- Error contract ---------------------------------------------------------


def test_a_gated_tool_returns_errors_as_data(gated):
    """`@tool_result` must wrap the gated tools too: a raised exception derails an agent session."""
    server, client = gated
    client.api.create_asset.side_effect = RuntimeError("boom")
    result = server.create_asset("db1", "name", "description")
    assert result == {"error": "boom", "error_type": "RuntimeError"}


# --- Restoration ------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_module_is_restored_to_the_default_gates_afterwards():
    """Ordered pair with the fixture above: without the restoring reload, every later test in the
    session would see a server with both gates on — including the gate-off assertions that are the
    security core of test_server_tools.py.

    This test takes no `enabled_server`, so it observes whatever state the previous test left.
    """
    assert server_module.CONFIG.enable_writes is False
    assert server_module.CONFIG.enable_destructive is False
    names = {tool.name for tool in await server_module.mcp.list_tools()}
    for gated_name in ("create_asset", "delete_asset", "abort_execution"):
        assert gated_name not in names


# --- API keys ---------------------------------------------------------------


def test_create_api_key_payload_keys_and_optional_expiry(gated):
    """The administrative create carries the acting userId; the expiry is sent only when given, so an
    omitted expiry reaches the handler as 'never expires' rather than as an empty string it rejects."""
    mod, client = gated
    mod.create_api_key("ci", "bot@example.com", "automation")
    client.api.create_api_key.assert_called_once_with(
        # pragma: allowlist nextline secret
        {"apiKeyName": "ci", "userId": "bot@example.com", "description": "automation"}
    )
    client.api.create_api_key.reset_mock()
    mod.create_api_key("ci", "bot@example.com", "automation", expires_at="2026-12-31T23:59:59Z")
    payload = client.api.create_api_key.call_args.args[0]
    assert payload["expiresAt"] == "2026-12-31T23:59:59Z"


def test_create_user_api_key_sends_the_required_expiry_and_no_user_id(gated):
    """The self-service create binds the key to the caller server-side: sending a userId would be
    ignored at best, so the payload must not carry one, and the expiry the model requires must."""
    mod, client = gated
    mod.create_user_api_key("ci", "automation", "2026-12-31T23:59:59Z")
    client.api.create_user_api_key.assert_called_once_with(
        # pragma: allowlist nextline secret
        {"apiKeyName": "ci", "description": "automation", "expiresAt": "2026-12-31T23:59:59Z"}
    )
    assert "userId" not in client.api.create_user_api_key.call_args.args[0]


def test_create_api_key_returns_the_one_time_key_unaltered(gated):
    """The value is shown once; the tool must not strip or rename it on the way through."""
    mod, client = gated
    # pragma: allowlist nextline secret
    client.api.create_api_key.return_value = {"apiKeyId": "k1", "apiKey": "vams_secret_once"}
    result = mod.create_api_key("ci", "bot@example.com", "automation")
    assert result["apiKey"] == "vams_secret_once"  # pragma: allowlist secret


@pytest.mark.parametrize("tool,method", [("update_api_key", "update_api_key"),
                                         ("update_user_api_key", "update_user_api_key")])
def test_update_api_key_maps_the_boolean_to_the_models_string_and_omits_unset_fields(gated, tool, method):
    """UpdateApiKeyRequestModel declares isActive as the string 'true'/'false'; a Python bool sent
    raw fails its regex. Unset arguments must be absent, not None, or the model rejects them."""
    mod, client = gated
    getattr(mod, tool)("k1", is_active=False)
    getattr(client.api, method).assert_called_once_with("k1", {"isActive": "false"})
    getattr(client.api, method).reset_mock()
    getattr(mod, tool)("k1", description="rotated", expires_at="2027-01-01T00:00:00Z", is_active=True)
    getattr(client.api, method).assert_called_once_with(
        "k1", {"description": "rotated", "expiresAt": "2027-01-01T00:00:00Z", "isActive": "true"}
    )


def test_update_api_key_forwards_an_empty_expiry_so_the_admin_scope_can_clear_it(gated):
    mod, client = gated
    mod.update_api_key("k1", expires_at="")
    client.api.update_api_key.assert_called_once_with("k1", {"expiresAt": ""})


@pytest.mark.parametrize("tool,method", [("delete_api_key", "delete_api_key"),
                                         ("delete_user_api_key", "delete_user_api_key")])
def test_delete_api_key_forwards_the_id_to_the_matching_scope(gated, tool, method):
    mod, client = gated
    client.api.__getattr__(method).return_value = {"message": "deleted"}
    assert getattr(mod, tool)("k1") == {"message": "deleted"}
    getattr(client.api, method).assert_called_once_with("k1")
    other = "delete_user_api_key" if method == "delete_api_key" else "delete_api_key"
    getattr(client.api, other).assert_not_called()


@pytest.mark.parametrize(
    "tool,fragment",
    [
        ("create_api_key", "only time"),
        ("create_api_key", "bearer credential"),
        ("create_api_key", "autoApprove"),
        ("create_user_api_key", "one time"),
        ("create_user_api_key", "autoApprove"),
        ("create_user_api_key", "365 days"),
        ("update_api_key", "is_active=False"),
        ("update_api_key", "REVERSIBLE"),
        ("update_user_api_key", "365 days"),
        ("delete_api_key", "Irreversible"),
        ("delete_api_key", "is_active=False"),
        ("delete_user_api_key", "Irreversible"),
    ],
)
def test_api_key_tool_docstrings_state_the_exposure_and_the_reversible_alternative(enabled_server, tool, fragment):
    """The agent reads the docstring as the contract: the one-time key value is a credential that
    lands in the transcript, and disabling is the reversible form of revoking."""
    docstring = getattr(enabled_server, tool).__doc__ or ""
    assert docstring, f"{tool} has no docstring, so this assertion would be vacuous"
    assert fragment in docstring, f"{tool} docstring does not say {fragment!r}"


# --- Asset bucket registration (#1735): the destructive tier ------------------------------------------

BUCKET_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"


def test_register_bucket_says_what_the_fallback_database_names(gated):
    """A new registration has no database, so the name is the base of the one bucket sync creates on it."""
    server, _ = gated
    assert "default_sync_database_id: base name of a new database <id>-<8 hex>" in " ".join(
        server.register_bucket.__doc__.split())


def test_register_bucket_sends_the_required_fields_and_only_the_options_given(gated):
    server, client = gated
    server.register_bucket("site-scans", "us-east-1", "scans")
    assert client.api.register_bucket.call_args.args[0] == {
        "bucketName": "site-scans", "bucketRegion": "us-east-1", "defaultSyncDatabaseId": "scans"}

    server.register_bucket("site-scans", "us-west-2", "scans", base_assets_prefix="p/",
                           bucket_kms_key_arn="arn:aws:kms:us-west-2:111122223333:key/k",
                           asset_layout="{assetId}", auto_create_assets=False, auto_create_databases=True,
                           tag_synced_objects=False, description="d")
    assert client.api.register_bucket.call_args.args[0] == {
        "bucketName": "site-scans", "bucketRegion": "us-west-2", "defaultSyncDatabaseId": "scans",
        "baseAssetsPrefix": "p/", "bucketKmsKeyArn": "arn:aws:kms:us-west-2:111122223333:key/k",
        "assetLayout": "{assetId}", "autoCreateAssets": False, "autoCreateDatabases": True,
        "tagSyncedObjects": False, "description": "d"}


def test_update_bucket_sends_the_status_and_settings_given(gated):
    server, client = gated
    server.update_bucket(BUCKET_ID, status="active")
    assert client.api.update_bucket.call_args.args == (BUCKET_ID, {"status": "active"})

    server.update_bucket(BUCKET_ID, default_sync_database_id="db2", auto_create_assets=True,
                         auto_create_databases=False, tag_synced_objects=True, description="n",
                         bucket_kms_key_arn="")
    assert client.api.update_bucket.call_args.args == (BUCKET_ID, {
        "defaultSyncDatabaseId": "db2", "autoCreateAssets": True, "autoCreateDatabases": False,
        "tagSyncedObjects": True, "description": "n", "bucketKmsKeyArn": ""})


def test_validate_and_delete_bucket_forward_the_id(gated):
    server, client = gated
    client.api.validate_bucket.return_value = {"message": "m", "bucketId": BUCKET_ID, "runId": "r1"}
    client.api.delete_bucket.return_value = {"message": "m", "bucketId": BUCKET_ID, "action": "removed"}
    assert server.validate_bucket(BUCKET_ID)["runId"] == "r1"
    assert server.delete_bucket(BUCKET_ID)["action"] == "removed"
    client.api.validate_bucket.assert_called_once_with(BUCKET_ID)
    client.api.delete_bucket.assert_called_once_with(BUCKET_ID)


def test_a_refused_bucket_change_is_returned_as_data_with_the_apis_reason(gated):
    from vamscli.utils.exceptions import BucketRegistrationConflictError

    server, client = gated
    error = BucketRegistrationConflictError("Bucket registration conflict: Disable this registration before deleting it")
    error.json_error_type = "APIError"
    client.api.delete_bucket.side_effect = error
    result = server.delete_bucket(BUCKET_ID)
    assert result == {"error": str(error), "error_type": "APIError"}


def test_each_bucket_change_is_checked_with_the_bucket_read(enabled_server):
    for name in ("update_bucket", "validate_bucket", "delete_bucket"):
        assert enabled_server.outcome_check_tool(name) == "get_bucket", name


def test_a_register_that_timed_out_is_checked_with_the_list(enabled_server):
    # Its bucket id was in the answer that was lost, so the check cannot be the bucket read; the list
    # is in every tool set that holds register_bucket.
    assert enabled_server.outcome_check_tool("register_bucket") == "list_buckets"


def test_an_update_with_no_setting_is_refused_before_any_request(gated):
    server, client = gated
    result = server.update_bucket(BUCKET_ID)
    assert result["error_type"] == "ValueError"
    assert "update_bucket needs at least one of status" in result["error"]
    client.api.update_bucket.assert_not_called()
    # Control: one setting is sent.
    server.update_bucket(BUCKET_ID, description="Site scans")
    client.api.update_bucket.assert_called_once_with(BUCKET_ID, {"description": "Site scans"})
