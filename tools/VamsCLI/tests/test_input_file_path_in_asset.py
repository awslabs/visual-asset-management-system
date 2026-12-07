"""An execution input file's path in its asset, read from the full bucket key the API returns (#2353).

`inputAssetFileKey` is the file's full key in the asset bucket, so `/{assetId}/x` only on an `{assetId}`
registration at the bucket root. `stored_key_path_in_asset` reads it against the asset's stored location,
the rule of the web's `storedKeyPathInAsset` and the backend's `relative_path_in`, and
`workflow list-executions` prints that path beside the key.
"""

import json

import pytest

from vamscli.main import cli
from vamscli.utils.asset_paths import stored_key_path_in_asset
from vamscli.utils.exceptions import AssetNotFoundError


@pytest.mark.parametrize("stored_key, location, expected", [
    # Folder locations: the registration's layouts and an existing bucket folder.
    ("/a1/models/x.obj", "a1/", "/models/x.obj"),
    ("/team1/a1/models/x.obj", "team1/a1/", "/models/x.obj"),
    ("/db1/a1/x.glb", "db1/a1/", "/x.glb"),
    ("projects/site/scan.e57", "projects/site/", "/scan.e57"),
    # The asset's folder itself, with or without its trailing "/".
    ("/db1/a1/", "db1/a1/", "/"),
    ("/db1/a1", "db1/a1/", "/"),
    # A key the location does not hold (a run that wrote to this asset read another asset's file).
    ("/db1/a2/x.glb", "db1/a1/", None),
    # A location key may carry a leading "/".
    ("/db1/a1/x.glb", "/db1/a1/", "/x.glb"),
    # No location: never a path guessed from the asset id.
    ("/a1/x.glb", None, None),
    ("/a1/x.glb", "", None),
])
def test_folder_locations(stored_key, location, expected):
    assert stored_key_path_in_asset(stored_key, location) == expected


@pytest.mark.parametrize("stored_key, expected", [
    # A single-file location: the file, its previews, its companion chain and other keys under it.
    ("/db1/a.glb", "/a.glb"),
    ("/db1/a.glb.previewFile.png", "/a.glb.previewFile.png"),
    ("/db1/a.glb/a.glb", "/a.glb/a.glb"),
    ("/db1/a.glb/a.glb.previewFile.png", "/a.glb/a.glb.previewFile.png"),
    ("/db1/a.glb/tex/a.png", "/tex/a.png"),
    ("/db1/a.glb/", "/"),
    ("/db1/b.glb", None),
])
def test_single_file_location(stored_key, expected):
    assert stored_key_path_in_asset(stored_key, "db1/a.glb") == expected


def _executions(*keys):
    return {"message": {"Items": [
        {"workflowExecutionId": f"e{i}", "executionStatus": "SUCCEEDED", "inputAssetFileKey": key}
        for i, key in enumerate(keys)]}}


class TestListExecutionsPathInAsset:
    def test_prints_the_path_in_the_asset_beside_the_key(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("workflow") as mocks:
            mocks["api_client"].list_workflow_executions.return_value = _executions(
                "/db1/a1/models/x.obj", "/db1/a2/y.obj")
            mocks["api_client"].get_asset.return_value = {"assetLocation": {"Key": "db1/a1/"}}
            result = cli_runner.invoke(cli, ["workflow", "list-executions", "-d", "db1", "-a", "a1"])
        assert result.exit_code == 0, result.output
        assert "Input File: /db1/a1/models/x.obj" in result.output
        assert "Path in Asset: /models/x.obj" in result.output
        # Another asset's file has no path in this asset; its key is shown as stored, alone.
        assert "Input File: /db1/a2/y.obj" in result.output
        assert result.output.count("Path in Asset:") == 1
        # One read of the asset for the whole page.
        mocks["api_client"].get_asset.assert_called_once_with("db1", "a1")

    def test_a_failed_asset_read_leaves_the_keys_as_stored(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("workflow") as mocks:
            mocks["api_client"].list_workflow_executions.return_value = _executions("/db1/a1/x.obj")
            mocks["api_client"].get_asset.side_effect = AssetNotFoundError("gone")
            result = cli_runner.invoke(cli, ["workflow", "list-executions", "-d", "db1", "-a", "a1"])
        assert result.exit_code == 0, result.output
        assert "Input File: /db1/a1/x.obj" in result.output
        assert "Path in Asset:" not in result.output

    def test_no_asset_read_without_an_input_file(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("workflow") as mocks:
            mocks["api_client"].list_workflow_executions.return_value = {
                "message": {"Items": [{"workflowExecutionId": "e1", "executionStatus": "SUCCEEDED"}]}}
            result = cli_runner.invoke(cli, ["workflow", "list-executions", "-d", "db1", "-a", "a1"])
        assert result.exit_code == 0, result.output
        mocks["api_client"].get_asset.assert_not_called()

    def test_json_output_is_unchanged(self, cli_runner, generic_command_mocks):
        with generic_command_mocks("workflow") as mocks:
            mocks["api_client"].list_workflow_executions.return_value = _executions("/db1/a1/x.obj")
            result = cli_runner.invoke(
                cli, ["workflow", "list-executions", "-d", "db1", "-a", "a1", "--json-output"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["Items"][0]["inputAssetFileKey"] == "/db1/a1/x.obj"
        mocks["api_client"].get_asset.assert_not_called()
