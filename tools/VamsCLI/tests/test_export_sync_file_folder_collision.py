"""`assets export --download-files` and `sync file pull` refuse a file and a folder of one name before writing.

An asset converted from a single file holds '/model.glb' and '/model.glb/...', and a folder asset can hold
'/a.txt' and '/a.txt/b.txt'. No local folder holds a file and a folder of one name. `vamscli assets download`
refuses such a download up front (#2070); these two commands wrote the other files and then failed one entry
with an OS error. They now refuse before any file is written (or, for a pull, deleted), with the same error
and a hint that fits the command. A download that writes no folders (an export with --flatten-downloads or
--organize-by-asset) has no such pair, and a pull leaves ignored files out of the check.
"""

import json
import shlex
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from vamscli.main import cli


@pytest.fixture
def assets_export_command_mocks(generic_command_mocks):
    return generic_command_mocks('assetsExport')


@pytest.fixture
def sync_command_mocks(generic_command_mocks):
    return generic_command_mocks


SUMMARY = {'overall_success': True, 'total_files': 0, 'successful_files': 0, 'failed_files': 0,
           'total_size': 0, 'total_size_formatted': '0B', 'download_duration': 0, 'average_speed': 0,
           'average_speed_formatted': '0B/s', 'successful_downloads': [], 'failed_downloads': []}


class FakeDownloadManager:
    """Stands in for DownloadManager: records what it was asked to write and writes nothing."""
    entered = 0
    files = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        type(self).entered += 1
        return self

    async def __aexit__(self, *exc):
        return False

    async def download_files(self, files):
        type(self).files = list(files)
        return dict(SUMMARY, total_files=len(files), successful_files=len(files))

    async def download_files_streamed(self, queue, progress):
        received = []
        while True:
            item = await queue.get()
            if item is None:
                break
            received.append(item)
        type(self).files = received
        return dict(SUMMARY, total_files=len(received), successful_files=len(received))


@contextmanager
def fake_downloads(module):
    FakeDownloadManager.entered = 0
    FakeDownloadManager.files = []
    with patch(f'vamscli.commands.{module}.DownloadManager', FakeDownloadManager):
        yield FakeDownloadManager


def export_file(path):
    return {'fileName': path.rsplit('/', 1)[-1], 'relativePath': path, 'isFolder': False, 'size': 1,
            'presignedFileDownloadUrl': f'https://example.invalid{path}'}


def export_result(paths):
    return {'assets': [{'assetid': 'asset-1', 'databaseid': 'test-db', 'assetname': 'A',
                        'files': [export_file(p) for p in paths]}],
            'relationships': [], 'NextToken': None, 'totalAssetsInTree': 1, 'assetsInThisPage': 1}


CONVERTED = ['/model.glb', '/model.glb/notes.txt', '/other.txt']

# A name and a local folder that a shell would split, unquote or run: a quote, a space and a command substitution
AWKWARD = "/it's a $(touch pwned).glb"
AWKWARD_FOLDER = "my dir's $(id)"


def hint_commands(message):
    """The commands the refusal names, one per line after its sentences, as a shell reads them."""
    return [shlex.split(line) for line in message.splitlines()[1:]]


class TestAssetsExportDownloadFiles:
    def _export(self, cli_runner, mocks, tmp_path, paths, *extra):
        mocks['api_client'].export_asset.return_value = export_result(paths)
        return cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'asset-1', '--download-files',
                                       '--local-path', str(tmp_path), '--json-output', *extra])

    def test_a_file_and_a_folder_of_one_name_are_refused_before_any_write(self, cli_runner,
                                                                          assets_export_command_mocks, tmp_path):
        with assets_export_command_mocks as mocks, fake_downloads('assetsExport') as manager:
            result = self._export(cli_runner, mocks, tmp_path, CONVERTED)
        assert result.exit_code == 1, result.output
        message = json.loads(result.output)['error']
        assert message.startswith("Asset 'asset-1': Cannot download both '/model.glb' and '/model.glb/notes.txt'")
        assert "--flatten-downloads or --organize-by-asset" in message
        # Complete commands, one per line: the folder the export gives the asset, -d and -a (#2070)
        download = ['vamscli', 'assets', 'download', str(tmp_path / 'asset-1'), '-d', 'test-db', '-a', 'asset-1',
                    '--file-key']
        assert hint_commands(message) == [download + ['/model.glb'], download + ['/model.glb/', '--recursive']]
        assert manager.entered == 0
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("option", ['--flatten-downloads', '--organize-by-asset'])
    def test_a_download_that_writes_no_folders_goes_ahead(self, cli_runner, assets_export_command_mocks, tmp_path,
                                                         option):
        with assets_export_command_mocks as mocks, fake_downloads('assetsExport') as manager:
            result = self._export(cli_runner, mocks, tmp_path, CONVERTED, option)
        assert 'is in a folder of the same name' not in result.output
        assert manager.entered == 1
        assert len(manager.files) == 3

    def test_files_without_such_a_pair_go_ahead(self, cli_runner, assets_export_command_mocks, tmp_path):
        with assets_export_command_mocks as mocks, fake_downloads('assetsExport') as manager:
            result = self._export(cli_runner, mocks, tmp_path, ['/model.glb', '/model.glbx/notes.txt'])
        assert result.exit_code == 0, result.output
        assert manager.entered == 1
        assert len(manager.files) == 2


def remote_item(path):
    return {'fileName': path.rsplit('/', 1)[-1], 'relativePath': path, 'isFolder': False, 'size': 1,
            'dateCreatedCurrentVersion': '2026-01-01T00:00:00+00:00', 'versionId': 'v1', 'etag': 'e1',
            'isArchived': False}


def setup_pull(api_client, paths):
    api_client.get_asset.return_value = {'assetId': 'asset1', 'databaseId': 'db1', 'isDistributable': True}
    api_client.list_asset_files.return_value = {'items': [remote_item(p) for p in paths], 'NextToken': None}


class TestSyncFilePull:
    def _pull(self, cli_runner, mocks, tmp_path, paths, *extra):
        setup_pull(mocks['api_client'], paths)
        with patch('vamscli.commands.sync.generate_presigned_urls',
                   side_effect=lambda client, db, asset, keys: {k: {'downloadUrl': 'https://example.invalid'}
                                                                 for k in keys}):
            return cli_runner.invoke(cli, ['sync', 'file', 'pull', str(tmp_path), '-d', 'db1', '-a', 'asset1',
                                           '--json-output', *extra])

    @pytest.mark.parametrize("extra", [[], ['--dryrun']], ids=["pull", "dry-run"])
    def test_a_file_and_a_folder_of_one_name_are_refused_before_any_write(self, cli_runner, sync_command_mocks,
                                                                          tmp_path, extra):
        with sync_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
            result = self._pull(cli_runner, mocks, tmp_path, CONVERTED, *extra)
        assert result.exit_code == 1, result.output
        message = json.loads(result.output)['error']
        assert message.startswith("Cannot download both '/model.glb' and '/model.glb/notes.txt'")
        assert ".vamsignore" in message.splitlines()[0]
        assert hint_commands(message) == [
            ['vamscli', 'sync', 'file', 'pull', str(tmp_path), '-d', 'db1', '-a', 'asset1', '--asset-location',
             '/model.glb/'],
            ['vamscli', 'assets', 'download', str(tmp_path), '-d', 'db1', '-a', 'asset1', '--file-key', '/model.glb'],
        ]
        assert manager.entered == 0
        assert list(tmp_path.iterdir()) == []

    def test_no_local_file_is_deleted_either(self, cli_runner, sync_command_mocks, tmp_path):
        local_only = tmp_path / 'local-only.txt'
        local_only.write_text('x')
        with sync_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
            result = self._pull(cli_runner, mocks, tmp_path, CONVERTED, '--allow-delete', '--confirm')
        assert result.exit_code == 1, result.output
        assert local_only.read_text() == 'x'
        assert manager.entered == 0

    def test_an_ignored_file_takes_no_part(self, cli_runner, sync_command_mocks, tmp_path):
        (tmp_path / '.vamsignore').write_text('model.glb\n')
        with sync_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
            result = self._pull(cli_runner, mocks, tmp_path, ['/model.glb', '/other.txt'], )
        assert 'is in a folder of the same name' not in result.output
        assert manager.entered == 1
        assert [f.relative_key for f in manager.files] == ['/other.txt']

    def test_the_folder_alone_still_pulls(self, cli_runner, sync_command_mocks, tmp_path):
        with sync_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
            result = self._pull(cli_runner, mocks, tmp_path, CONVERTED, '--asset-location', '/model.glb/')
        assert result.exit_code == 0, result.output
        assert [f.relative_key for f in manager.files] == ['/model.glb/notes.txt']


class TestUnderAnotherCommand:
    """`industry spatial glbassetcombine` runs the export in the default layout and has no layout options, so the
    refusal names only the `assets download` commands."""

    def test_the_refusal_names_no_option_the_calling_command_lacks(self, cli_runner, generic_command_mocks,
                                                                     tmp_path):
        with generic_command_mocks('industry.spatial.glb'), generic_command_mocks('assetsExport') as mocks, \
                fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_result(['/model.glb', '/model.glb/model.glb'])
            result = cli_runner.invoke(cli, ['industry', 'spatial', 'glbassetcombine', '-d', 'test-db', '-a',
                                             'asset-1', '--local-path', str(tmp_path), '--json-output'])
        assert result.exit_code == 1, result.output
        message = json.loads(result.output)['error']
        assert "Cannot download both '/model.glb' and '/model.glb/model.glb'" in message
        assert '--flatten-downloads' not in message and '--organize-by-asset' not in message
        # The download goes to the folder of the asset id in the current directory, not to the combine's own
        # working folder
        download = ['vamscli', 'assets', 'download', './asset-1', '-d', 'test-db', '-a', 'asset-1', '--file-key']
        assert hint_commands(message) == [download + ['/model.glb'], download + ['/model.glb/', '--recursive']]
        assert str(tmp_path) not in message
        assert manager.entered == 0


class TestTheHintsAreShellQuoted:
    """Every value a hint's command carries (the remote file and folder, the local path, the ids) is quoted for
    the shell, so pasting a command gives each value as one argument and runs nothing it holds."""

    def test_the_export_commands(self, cli_runner, assets_export_command_mocks, tmp_path):
        local = tmp_path / AWKWARD_FOLDER
        local.mkdir()
        with assets_export_command_mocks as mocks, fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_result([AWKWARD, f"{AWKWARD}/notes.txt"])
            result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'asset-1', '--download-files',
                                             '--local-path', str(local), '--json-output'])
        assert result.exit_code == 1, result.output
        download = ['vamscli', 'assets', 'download', str(local / 'asset-1'), '-d', 'test-db', '-a', 'asset-1',
                    '--file-key']
        assert hint_commands(json.loads(result.output)['error']) == [
            download + [AWKWARD], download + [f"{AWKWARD}/", '--recursive']]
        assert manager.entered == 0

    @pytest.mark.parametrize("extra", [[], ['--dryrun']], ids=["pull", "dry-run"])
    def test_the_pull_commands(self, cli_runner, sync_command_mocks, tmp_path, extra):
        local = tmp_path / AWKWARD_FOLDER
        local.mkdir()
        with sync_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
            setup_pull(mocks['api_client'], [AWKWARD, f"{AWKWARD}/notes.txt"])
            result = cli_runner.invoke(cli, ['sync', 'file', 'pull', str(local), '-d', 'db1', '-a', 'asset1',
                                             '--json-output', *extra])
        assert result.exit_code == 1, result.output
        target = [str(local), '-d', 'db1', '-a', 'asset1']
        assert hint_commands(json.loads(result.output)['error']) == [
            ['vamscli', 'sync', 'file', 'pull', *target, '--asset-location', f"{AWKWARD}/"],
            ['vamscli', 'assets', 'download', *target, '--file-key', AWKWARD],
        ]
        assert manager.entered == 0
        assert list(local.iterdir()) == []
