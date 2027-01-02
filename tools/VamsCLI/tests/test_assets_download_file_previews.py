"""`assets download --file-previews` saves the preview the server names, beside its file (issue #1310).

VAMS stores a preview as `<file>.previewFile.<ext>`; the CLI asked for `<file>_preview`, found nothing and
swallowed the error, and in the single-file case would have saved a found preview over the file itself.
The server names the file's newest preview as `previewFile` (in `file info` and in each listing item).
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from vamscli.main import cli

from tests.test_assets import assets_command_mocks  # noqa: F401 - fixture


class _FakeManager:
    """Stands in for DownloadManager: records the files it was given and reports them as downloaded."""
    recorded = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def download_files(self, files):
        _FakeManager.recorded = list(files)
        return {
            'overall_success': True, 'total_files': len(files), 'successful_files': len(files),
            'failed_files': 0, 'total_size': 10, 'total_size_formatted': '10 B', 'download_duration': 0.1,
            'average_speed': 100, 'average_speed_formatted': '100 B/s',
            'successful_downloads': [], 'failed_downloads': []}


@pytest.fixture(autouse=True)
def _reset():
    _FakeManager.recorded = []
    with patch('vamscli.commands.assets.DownloadManager', _FakeManager):
        yield


def _download(cli_runner, mocks, tmp_path, *extra):
    return cli_runner.invoke(cli, ['assets', 'download', str(tmp_path), '-d', 'db', '-a', 'asset',
                                   '--json-output', *extra])


def _urls(mocks):
    mocks['api_client'].download_asset_file.side_effect = lambda db, asset, key, **kw: {
        'downloadUrl': f'https://s3.invalid/{key}'}


def test_single_file_preview_is_saved_beside_the_file_under_its_own_name(cli_runner, assets_command_mocks, tmp_path):  # noqa: F811
    with assets_command_mocks as mocks:
        mocks['api_client'].get_file_info.return_value = {'previewFile': '/dir/model.glb.previewFile.gif'}
        _urls(mocks)
        result = _download(cli_runner, mocks, tmp_path, '--file-key', '/dir/model.glb', '--file-previews')
    files = {f.relative_key: f for f in _FakeManager.recorded}
    assert set(files) == {'/dir/model.glb', '/dir/model.glb.previewFile.gif'}, result.output
    source = files['/dir/model.glb'].local_path
    preview = files['/dir/model.glb.previewFile.gif'].local_path
    assert preview != source
    assert preview.parent == source.parent and preview.name == 'model.glb.previewFile.gif'
    # The server's key was requested, never the "_preview" guess
    requested = [c.args[2] for c in mocks['api_client'].download_asset_file.call_args_list]
    assert '/dir/model.glb.previewFile.gif' in requested
    assert not any(k.endswith('_preview') for k in requested)


def test_only_the_preview_fetch_sends_the_preview_context(cli_runner, assets_command_mocks, tmp_path):  # noqa: F811
    """The preview file is fetched with downloadContext=preview (not counted); the file itself is a standard
    download and sends no context."""
    with assets_command_mocks as mocks:
        mocks['api_client'].get_file_info.return_value = {'previewFile': '/dir/model.glb.previewFile.gif'}
        _urls(mocks)
        _download(cli_runner, mocks, tmp_path, '--file-key', '/dir/model.glb', '--file-previews')
    by_key = {c.args[2]: c.kwargs for c in mocks['api_client'].download_asset_file.call_args_list}
    assert by_key['/dir/model.glb.previewFile.gif']['download_context'] == 'preview'
    assert 'download_context' not in by_key['/dir/model.glb']


def test_single_file_without_a_preview_is_skipped_and_reported(cli_runner, assets_command_mocks, tmp_path):  # noqa: F811
    with assets_command_mocks as mocks:
        mocks['api_client'].get_file_info.return_value = {'previewFile': ''}
        _urls(mocks)
        result = _download(cli_runner, mocks, tmp_path, '--file-key', '/model.glb', '--file-previews')
    assert [f.relative_key for f in _FakeManager.recorded] == ['/model.glb']
    document = json.loads(result.output[result.output.index('{'):])
    assert document['skipped_previews'] == [{'relative_key': '/model.glb', 'reason': 'no preview file'}]


def test_the_servers_choice_is_used_when_a_file_has_two_preview_formats(cli_runner, assets_command_mocks, tmp_path):  # noqa: F811
    with assets_command_mocks as mocks:
        # `file info` names one (the newest live one); the CLI does not pick between png and gif
        mocks['api_client'].get_file_info.return_value = {'previewFile': '/model.glb.previewFile.png'}
        _urls(mocks)
        _download(cli_runner, mocks, tmp_path, '--file-key', '/model.glb', '--file-previews')
    keys = [f.relative_key for f in _FakeManager.recorded]
    assert '/model.glb.previewFile.png' in keys and '/model.glb.previewFile.gif' not in keys


@pytest.mark.parametrize("flatten", [False, True])
def test_folder_download_saves_each_preview_beside_its_file(cli_runner, assets_command_mocks, tmp_path, flatten):  # noqa: F811
    listing = {'items': [
        {'relativePath': '/a/x.glb', 'isFolder': False, 'size': 1, 'previewFile': '/a/x.glb.previewFile.png'},
        {'relativePath': '/a/y.glb', 'isFolder': False, 'size': 1, 'previewFile': ''},
    ]}
    with assets_command_mocks as mocks:
        mocks['api_client'].list_asset_files.return_value = listing
        _urls(mocks)
        extra = ['--file-key', '/a/', '--recursive', '--file-previews'] + (['--flatten-download-tree'] if flatten else [])
        with patch('vamscli.commands.assets.generate_presigned_urls', return_value={
                '/a/x.glb': {'downloadUrl': 'https://s3.invalid/x'}, '/a/y.glb': {'downloadUrl': 'https://s3.invalid/y'}}):
            result = _download(cli_runner, mocks, tmp_path, *extra)
    files = {f.relative_key: f for f in _FakeManager.recorded}
    assert '/a/x.glb.previewFile.png' in files, result.output
    preview = files['/a/x.glb.previewFile.png'].local_path
    source = files['/a/x.glb'].local_path
    assert preview.parent == source.parent and preview.name == 'x.glb.previewFile.png' and preview != source
    document = json.loads(result.output[result.output.index('{'):])
    assert document['skipped_previews'] == [{'relative_key': '/a/y.glb', 'reason': 'no preview file'}]
    if flatten:
        assert source.parent == Path(tmp_path)


def test_a_preview_that_cannot_be_presigned_is_reported_not_swallowed(cli_runner, assets_command_mocks, tmp_path):  # noqa: F811
    with assets_command_mocks as mocks:
        mocks['api_client'].get_file_info.return_value = {'previewFile': '/model.glb.previewFile.png'}

        def download(db, asset, key, **kw):
            if key.endswith('.png'):
                raise RuntimeError('not distributable')
            return {'downloadUrl': 'https://s3.invalid/f'}

        mocks['api_client'].download_asset_file.side_effect = download
        result = _download(cli_runner, mocks, tmp_path, '--file-key', '/model.glb', '--file-previews')
    document = json.loads(result.output[result.output.index('{'):])
    assert document['skipped_previews'][0]['relative_key'] == '/model.glb'
    assert 'not distributable' in document['skipped_previews'][0]['reason']


@pytest.mark.parametrize("preview_path", ["/dir/", "/", "/dir/.."])
def test_a_preview_path_that_names_no_file_is_skipped_not_a_crash(cli_runner, assets_command_mocks, tmp_path, preview_path):  # noqa: F811
    with assets_command_mocks as mocks:
        mocks['api_client'].get_file_info.return_value = {'previewFile': preview_path}
        _urls(mocks)
        result = _download(cli_runner, mocks, tmp_path, '--file-key', '/model.glb', '--file-previews')
    assert [f.relative_key for f in _FakeManager.recorded] == ['/model.glb']
    document = json.loads(result.output[result.output.index('{'):])
    assert document['skipped_previews'] == [{'relative_key': '/model.glb', 'reason': 'the preview path names no file'}]
