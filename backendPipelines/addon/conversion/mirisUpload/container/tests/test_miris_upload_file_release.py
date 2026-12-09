#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0
"""Before anything is packaged or reaches Miris, the container has VAMS release the files the upload
holds: the root and every file of its dependency tree, each at the version the run read, for the
user the run executes as. One refused file fails the whole run with EXIT_FILE_NOT_RELEASED, and a
release that cannot be checked fails it with EXIT_UNEXPECTED; in neither case is the Integration Key
read, a package built or a dependency manifest written."""
import json
import os

import pytest

from miris_upload_container_harness import AUX_BUCKET, ASSET_ID, definition, fake_usd, manifest_puts

pytestmark = pytest.mark.unit

ROOT = f"{ASSET_ID}/"
USER = "alice@example.com"


def _scene_with_texture(container, monkeypatch):
    """scene.usda naming dep.usda and textures/wood.png; dep.usda is a layer of its tree."""
    for rel in ("scene.usda", "dep.usda", "textures/wood.png", "notes/unrelated.txt"):
        container.s3.add("asset-bucket", f"{ROOT}{rel}", "x" * 10)
    fake_usd(container, monkeypatch, {"scene.usda": {"dep.usda"}})
    monkeypatch.setattr(
        container.main, "compute_dependencies",
        lambda path: ([path, os.path.join(os.path.dirname(path), "dep.usda")],
                      [os.path.join(os.path.dirname(path), "textures", "wood.png")], [], []))


def _log_entry(capsys, msg):
    return next(json.loads(line) for line in capsys.readouterr().out.splitlines()
                if f'"msg": "{msg}"' in line)


def _assert_nothing_sent(container):
    container.miris_cls.assert_not_called()
    container.miris.start_upload.assert_not_called()
    container.temp_s3.put_object.assert_not_called()
    assert manifest_puts(container) == []
    assert not os.path.exists(container.workdir / "scene.usdz")


def test_the_release_names_the_root_and_every_file_of_its_tree_at_the_version_read(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)

    container.run(definition(trigger_rel="scene.usda", executingUserName=USER,
                             workflowExecutionId="0123456789abcdef0123456789abcdef"))  # pragma: allowlist secret - test fixture, a made-up execution id (hex digits in order), not a secret

    request = container.release.requests[-1]
    assert request["lambdaCrossCall"] == {"userName": USER}
    body = request["body"]
    assert (body["databaseId"], body["assetId"], body["bucket"]) == ("db1", ASSET_ID, "asset-bucket")
    # The execution VAMS checks the run's user and asset against.
    assert body["workflowExecutionId"] == "0123456789abcdef0123456789abcdef"  # pragma: allowlist secret - test fixture, a made-up execution id (hex digits in order), not a secret
    # The tree only: a file of the asset the root does not name is not sent and not released.
    assert body["files"] == [
        {"key": f"{ROOT}dep.usda", "versionId": f"v-{ROOT}dep.usda"},
        {"key": f"{ROOT}scene.usda", "versionId": f"v-{ROOT}scene.usda"},
        {"key": f"{ROOT}textures/wood.png", "versionId": f"v-{ROOT}textures/wood.png"},
    ]
    # Released, so the upload goes ahead.
    container.miris.start_upload.assert_called_once()


def test_a_run_without_an_executing_user_is_released_as_the_system_identity(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)

    container.run(definition(trigger_rel="scene.usda"))

    # An empty cross call: the release function reads it as the system user.
    assert container.release.requests[-1]["lambdaCrossCall"] == {}


def test_a_blocked_referenced_file_fails_the_run_before_anything_reaches_miris(container, monkeypatch, capsys):
    _scene_with_texture(container, monkeypatch)
    container.release.answer = {
        "released": False, "message": "A file the upload holds did not pass the download checks.",
        "refusedCount": 1,
        "refused": [{"key": f"{ROOT}textures/wood.png",
                     "reason": "Unallowed file extension or content type in asset file"}]}

    with pytest.raises(SystemExit) as exited:
        container.run(definition(trigger_rel="scene.usda", executingUserName=USER))

    assert exited.value.code == container.main.EXIT_FILE_NOT_RELEASED == 20
    entry = _log_entry(capsys, "file_not_released")
    assert entry["reason"] == "file_not_released" and entry["count"] == 1
    assert entry["files"] == [{"file": "textures/wood.png",
                               "reason": "Unallowed file extension or content type in asset file"}]
    _assert_nothing_sent(container)


def test_a_blocked_usdz_root_fails_the_run_before_anything_reaches_miris(container):
    container.s3.add("asset-bucket", f"{ROOT}model.usdz", "x" * 10)
    container.release.answer = {"released": False, "refusedCount": 1,
                                "refused": [{"key": f"{ROOT}model.usdz", "reason": "blocked"}]}

    with pytest.raises(SystemExit) as exited:
        container.run(definition(trigger_rel="model.usdz"))

    assert exited.value.code == 20
    assert container.release.released_keys() == [f"{ROOT}model.usdz"]
    container.miris_cls.assert_not_called()
    container.temp_s3.put_object.assert_not_called()
    assert manifest_puts(container) == []


@pytest.mark.parametrize("failure", ["function_error", "raises", "not_an_object"])
def test_a_release_that_cannot_be_checked_fails_the_run_unsent(container, monkeypatch, failure):
    _scene_with_texture(container, monkeypatch)
    if failure == "function_error":
        container.release.function_error = "Unhandled"
    elif failure == "raises":
        container.release.error = RuntimeError("connection reset")
    else:
        container.release.answer = ["released"]

    with pytest.raises(SystemExit) as exited:
        container.run(definition(trigger_rel="scene.usda"))

    assert exited.value.code == container.main.EXIT_UNEXPECTED
    _assert_nothing_sent(container)


def test_a_run_without_the_release_function_fails_unsent(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)
    monkeypatch.delenv(container.main.FILE_RELEASE_FUNCTION_ENV)

    with pytest.raises(SystemExit) as exited:
        container.run(definition(trigger_rel="scene.usda"))

    assert exited.value.code == container.main.EXIT_UNEXPECTED
    assert container.release.requests == []
    _assert_nothing_sent(container)


def test_an_answer_that_does_not_say_released_is_a_refusal(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)
    container.release.answer = {"fileCount": 3}

    with pytest.raises(SystemExit) as exited:
        container.run(definition(trigger_rel="scene.usda"))

    assert exited.value.code == 20
    _assert_nothing_sent(container)


def test_the_release_runs_before_the_dependency_manifest_and_the_upload(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)
    order = []
    original_invoke = container.release.invoke

    def invoke(**kwargs):
        order.append("release")
        return original_invoke(**kwargs)

    container.release.invoke = invoke
    container.s3.put_object.side_effect = lambda **kw: order.append(
        "manifest" if kw["Bucket"] == AUX_BUCKET else "metadata")
    container.miris.start_upload.side_effect = lambda **kw: (
        order.append("miris"), container.miris.start_upload.return_value)[1]

    container.run(definition(trigger_rel="scene.usda"))

    assert order[:3] == ["release", "manifest", "miris"]


def _versions_sent(container):
    return {f["key"]: f["versionId"] for f in container.release.requests[-1]["body"]["files"]}


def test_a_null_launch_version_is_released_as_null(container, monkeypatch):
    """A manual run reads the selected file at its launch version; "null" is the object written before
    the bucket was versioned, so the release must check that version, not the current one."""
    _scene_with_texture(container, monkeypatch)
    trigger = {"bucketName": "asset-bucket", "objectKey": f"{ROOT}scene.usda", "fileExtension": ".usda",
               "versionId": "null"}

    container.run(definition(trigger_rel="scene.usda", manualRun=True, triggerInput=trigger))

    sent = _versions_sent(container)
    assert sent[f"{ROOT}scene.usda"] == "null"
    # The other files are released at the version their listing head named.
    assert sent[f"{ROOT}dep.usda"] == f"v-{ROOT}dep.usda"


def test_a_file_whose_current_object_has_the_null_version_is_released_as_null(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)
    container.s3.null_versioned.add(f"{ROOT}textures/wood.png")

    container.run(definition(trigger_rel="scene.usda"))

    assert _versions_sent(container)[f"{ROOT}textures/wood.png"] == "null"


def test_an_unversioned_file_is_released_without_a_version(container, monkeypatch):
    _scene_with_texture(container, monkeypatch)
    container.s3.unversioned.add(f"{ROOT}textures/wood.png")

    container.run(definition(trigger_rel="scene.usda"))

    assert _versions_sent(container)[f"{ROOT}textures/wood.png"] == ""


def test_a_file_with_no_recorded_version_is_released_without_one(container, capsys):
    """Every downloaded file has an entry; one without (none recorded) checks the current object."""
    container.main.release_files_or_exit(
        container.release, "vams-miris-upload-file-release", database_id="db1", asset_id=ASSET_ID,
        bucket="asset-bucket", keys={"a.usda": f"{ROOT}a.usda", "b.png": f"{ROOT}b.png"},
        versions={"a.usda": "v1"}, executing_user="")

    assert _versions_sent(container) == {f"{ROOT}a.usda": "v1", f"{ROOT}b.png": ""}


def test_the_release_is_called_once_with_a_read_timeout_above_the_function_timeout(container, monkeypatch):
    """A slow release is never sent a second time: each released invocation writes its audit records."""
    _scene_with_texture(container, monkeypatch)

    container.run(definition(trigger_rel="scene.usda"))

    lambda_clients = [c for c in container.boto3.client.call_args_list if c.args and c.args[0] == "lambda"]
    assert len(lambda_clients) == 1
    config = lambda_clients[0].kwargs["config"]
    assert config is container.main.release_client_config
    # The function's timeout is 5 minutes (buildMirisUploadFileReleaseFunction).
    assert config.read_timeout == container.main.RELEASE_READ_TIMEOUT_SECONDS > 300
    assert config.retries == {"total_max_attempts": 1}
    assert len(container.release.requests) == 1
