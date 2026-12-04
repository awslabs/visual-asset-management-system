# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file-and-folder refusal names a remote file or an asset whose name holds a control character on one line
(#2070).

`assets download`, `assets export --download-files` and `sync file pull` refuse a download that holds a file
and a folder of one name, and print commands that download each on its own, one per line. A name can hold a
line break, a tab or an escape character (an Amazon S3 key is any UTF-8 text). Such a name is printed in the
ANSI-C form `$'...'` with the character escaped, in the commands and in the sentence that names both paths, so
every command stays on its own line, no line of the output is a command the name forged, and no terminal
sequence reaches the screen. The commands are read back here as a shell reads them: the `$'...'` words with the
escapes bash and zsh apply, every other word with shlex.
"""

import json
import os
import re
import shlex
from unittest.mock import patch

import pytest

from vamscli.main import cli
from tests.conftest import CoroutineClosingMock
from tests.test_export_sync_file_folder_collision import export_file, export_result, fake_downloads, setup_pull

# A command a name could forge on a line of its own after a line break
FORGED = "vamscli database delete -d test-db --confirm"
NAMES = {
    "line-break": f"/report.txt\n{FORGED}",
    "tab": "/scan\t01.e57",
    "escape": "/model\x1b[2J\x1b[31m.glb",
}

ANSI_C_WORD = re.compile(r"(?<!\S)\$'((?:[^'\\]|\\.)*)'")
SIMPLE_ESCAPES = {'n': b'\n', 't': b'\t', 'r': b'\r', "'": b"'", '\\': b'\\'}


def decode_ansi_c(body):
    """The value of a `$'...'` word's body: `\\xHH` is one byte, the other escapes their character."""
    out, i = bytearray(), 0
    while i < len(body):
        if body[i] == '\\':
            if body[i + 1] == 'x':
                out.append(int(body[i + 2:i + 4], 16))
                i += 4
            else:
                out += SIMPLE_ESCAPES[body[i + 1]]
                i += 2
        else:
            out += body[i].encode('utf-8')
            i += 1
    return out.decode('utf-8')


def shell_words(line):
    """The words a shell reads from one printed line."""
    values = []

    def stash(match):
        values.append(decode_ansi_c(match.group(1)))
        return f"ANSICWORD{len(values) - 1}"

    words = shlex.split(ANSI_C_WORD.sub(stash, line))
    return [values[int(word[len("ANSICWORD"):])] if re.fullmatch(r"ANSICWORD\d+", word) else word
            for word in words]


def is_control(char):
    return ord(char) < 0x20 or 0x7f <= ord(char) <= 0x9f


def assert_one_command_per_line(text, expected, starts=('vamscli', '--file-key')):
    """Every line of ``text`` that starts like a command is one of the ``expected`` commands, read back
    exactly, and each of them is printed; ``text`` holds no control character but its line breaks."""
    assert not [char for char in text if is_control(char) and char != '\n'], repr(text)
    commands = [line.strip() for line in text.split('\n') if line.strip().startswith(starts)]
    assert commands, repr(text)
    assert all(shell_words(line) in expected for line in commands), repr(text)
    assert all(words in [shell_words(line) for line in commands] for words in expected), repr(text)
    assert not [line for line in text.split('\n') if line.strip().startswith(FORGED)]


class TestShellQuote:
    @pytest.mark.parametrize("value", list(NAMES.values()) + ["/q'\\\n", "/d\x7f", "/c\u0085.glb", "/\u00e9\n"],
                             ids=list(NAMES) + ["quote-and-backslash", "del", "c1", "non-ascii"])
    def test_a_value_with_a_control_character_is_one_escaped_word(self, value):
        from vamscli.utils.download_manager import shell_quote
        quoted = shell_quote(value)
        assert quoted.startswith("$'") and not any(is_control(char) for char in quoted)
        assert shell_words(f"--file-key {quoted} --recursive") == ['--file-key', value, '--recursive']

    def test_the_escapes(self):
        from vamscli.utils.download_manager import shell_quote
        assert shell_quote("/a\nb\tc\x1bd'e\\f") == "$'/a\\nb\\tc\\x1bd\\'e\\\\f'"

    @pytest.mark.parametrize("value", ["/a.txt", "/it's a $(touch pwned).glb", "/caf\u00e9 x"])
    def test_any_other_value_is_shlex_quoted(self, value):
        from vamscli.utils.download_manager import shell_quote
        assert shell_quote(value) == shlex.quote(value)


@pytest.mark.parametrize("name", list(NAMES.values()), ids=list(NAMES))
class TestTheRefusalsPrintEachCommandOnOneLine:
    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_assets_download(self, mock_urls, mock_run, name, cli_runner, generic_command_mocks, tmp_path):
        expected = [['--file-key', name], ['--file-key', f"{name}/", '--recursive']]
        for json_output in (['--json-output'], []):
            with generic_command_mocks('assets') as mocks:
                mocks['api_client'].list_asset_files.return_value = {'items': [
                    {'relativePath': name, 'isFolder': False, 'size': 1},
                    {'relativePath': f"{name}/notes.txt", 'isFolder': False, 'size': 1},
                ]}
                result = cli_runner.invoke(cli, ['assets', 'download', str(tmp_path), '-d', 'db1', '-a', 'asset1',
                                                 '--recursive', *json_output])
            assert result.exit_code == 1, result.output
            text = json.loads(result.output)['error'] if json_output else result.output
            assert_one_command_per_line(text, expected)
            if json_output:
                # The sentence and the two options, nothing else
                assert len(text.split('\n')) == 3, repr(text)
        mock_run.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    def test_assets_export(self, name, cli_runner, generic_command_mocks, tmp_path):
        download = ['vamscli', 'assets', 'download', str(tmp_path / 'asset-1'), '-d', 'test-db', '-a', 'asset-1',
                    '--file-key']
        expected = [download + [name], download + [f"{name}/", '--recursive']]
        for json_output in (['--json-output'], []):
            with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
                mocks['api_client'].export_asset.return_value = export_result([name, f"{name}/notes.txt"])
                result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'asset-1',
                                                 '--download-files', '--local-path', str(tmp_path), *json_output])
            assert result.exit_code == 1, result.output
            text = json.loads(result.output)['error'] if json_output else result.output
            assert_one_command_per_line(text, expected)
            if json_output:
                assert len(text.split('\n')) == 3, repr(text)
            assert manager.entered == 0

    @pytest.mark.parametrize("extra", [[], ['--dryrun']], ids=["pull", "dry-run"])
    def test_sync_file_pull(self, name, extra, cli_runner, generic_command_mocks, tmp_path):
        target = [str(tmp_path), '-d', 'db1', '-a', 'asset1']
        expected = [['vamscli', 'sync', 'file', 'pull', *target, '--asset-location', f"{name}/"],
                    ['vamscli', 'assets', 'download', *target, '--file-key', name]]
        for json_output in (['--json-output'], []):
            with generic_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
                setup_pull(mocks['api_client'], [name, f"{name}/notes.txt"])
                result = cli_runner.invoke(cli, ['sync', 'file', 'pull', *target, *json_output, *extra])
            assert result.exit_code == 1, result.output
            text = json.loads(result.output)['error'] if json_output else result.output
            assert_one_command_per_line(text, expected)
            if json_output:
                assert len(text.split('\n')) == 3, repr(text)
            assert manager.entered == 0
            assert list(tmp_path.iterdir()) == []


# An asset id a refusal names in its prefix (`Asset '<id>': ...`): a tab, and a line break before a forged command
ASSET_IDS = {
    "tab": "asset\t1",
    "line-break": f"asset-1\n{FORGED}",
}


def assert_the_prefix_is_escaped(text, asset_id, json_output):
    """The refusal names the asset id in `$'...'` form, on the first line, and prints no raw control
    character but its own line breaks, so no line is a command the id forged."""
    assert not [char for char in text if is_control(char) and char != '\n'], repr(text)
    first = next(line for line in text.split('\n') if 'Cannot download both' in line)
    match = re.search(r"Asset (\$'(?:[^'\\]|\\.)*'): Cannot download both", first)
    assert match, repr(text)
    assert shell_words(match.group(1)) == [asset_id]
    assert not [line for line in text.split('\n') if line.strip().startswith(FORGED)], repr(text)
    if json_output:
        # The sentences only: no command can name such an asset (TestNoHintNamesAnAssetTheCliCannotRequest)
        assert len(text.split('\n')) == 1, repr(text)


@pytest.mark.parametrize("asset_id", list(ASSET_IDS.values()), ids=list(ASSET_IDS))
class TestTheAssetIdPrefixIsEscaped:
    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_assets_download_of_an_asset_tree(self, mock_urls, mock_run, asset_id, cli_runner,
                                              generic_command_mocks, tmp_path):
        # The tree traversal answers one linked asset whose id holds the control character
        mock_run.return_value = [{'databaseId': 'db1', 'assetId': asset_id, 'depth': 1}]
        for json_output in (['--json-output'], []):
            with generic_command_mocks('assets') as mocks:
                mocks['api_client'].list_asset_files.return_value = {'items': [
                    {'relativePath': '/model.glb', 'isFolder': False, 'size': 1},
                    {'relativePath': '/model.glb/notes.txt', 'isFolder': False, 'size': 1},
                ]}
                result = cli_runner.invoke(cli, ['assets', 'download', str(tmp_path), '-d', 'db1', '-a', 'asset1',
                                                 '--asset-link-children-tree-depth', '1', *json_output])
            assert result.exit_code == 1, result.output
            text = json.loads(result.output)['error'] if json_output else result.output
            assert_the_prefix_is_escaped(text, asset_id, bool(json_output))
        mock_urls.assert_not_called()
        # One traversal per invocation, and no download run after the refusal
        assert mock_run.call_count == 2
        assert list(tmp_path.iterdir()) == []

    def test_assets_export(self, asset_id, cli_runner, generic_command_mocks, tmp_path):
        result_assets = export_result(['/model.glb', '/model.glb/notes.txt'])
        result_assets['assets'][0]['assetid'] = asset_id
        for json_output in (['--json-output'], []):
            with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
                mocks['api_client'].export_asset.return_value = result_assets
                result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'asset-1',
                                                 '--download-files', '--local-path', str(tmp_path), *json_output])
            assert result.exit_code == 1, result.output
            text = json.loads(result.output)['error'] if json_output else result.output
            assert_the_prefix_is_escaped(text, asset_id, bool(json_output))
            assert manager.entered == 0


# What the refusal says instead of a command that names an asset whose id no CLI request can carry
CANNOT_REQUEST = "This asset's id holds a control character and cannot be used in a CLI request"


def refusal_text(result, json_output):
    assert result.exit_code == 1, result.output
    return json.loads(result.output)['error'] if json_output else result.output


def assert_no_command_names_the_asset(text, asset_id, json_output):
    """The refusal names the asset (escaped, D26) and says why no command is offered, and offers none that
    downloads one asset: every such command names the id, which the CLI refuses in a request path."""
    assert_the_prefix_is_escaped(text, asset_id, json_output=False)
    assert CANNOT_REQUEST in text, repr(text)
    lines = [line.strip() for line in text.split('\n')]
    assert not [line for line in lines if line.startswith(('vamscli', '--file-key'))], repr(text)
    assert 'assets download' not in text and '--file-key' not in text, repr(text)
    if json_output:
        # One line: the sentences, with no command lines after them
        assert len(text.split('\n')) == 1, repr(text)


def tree_download(cli_runner, generic_command_mocks, tmp_path, mock_run, asset_id, json_output):
    # The tree traversal answers one linked asset, whose files hold a file and a folder of one name
    mock_run.return_value = [{'databaseId': 'db1', 'assetId': asset_id, 'depth': 1}]
    with generic_command_mocks('assets') as mocks:
        mocks['api_client'].list_asset_files.return_value = {'items': [
            {'relativePath': '/model.glb', 'isFolder': False, 'size': 1},
            {'relativePath': '/model.glb/notes.txt', 'isFolder': False, 'size': 1},
        ]}
        return cli_runner.invoke(cli, ['assets', 'download', str(tmp_path), '-d', 'db1', '-a', 'asset1',
                                       '--asset-link-children-tree-depth', '1', *json_output])


def export_download(cli_runner, generic_command_mocks, tmp_path, asset_id, json_output):
    result_assets = export_result(['/model.glb', '/model.glb/notes.txt'])
    result_assets['assets'][0]['assetid'] = asset_id
    with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
        mocks['api_client'].export_asset.return_value = result_assets
        result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'asset-1', '--download-files',
                                         '--local-path', str(tmp_path), *json_output])
    assert manager.entered == 0
    return result


@pytest.mark.parametrize("json_output", [['--json-output'], []], ids=["json", "text"])
@pytest.mark.parametrize("asset_id", list(ASSET_IDS.values()), ids=list(ASSET_IDS))
class TestNoHintNamesAnAssetTheCliCannotRequest:
    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_assets_download_of_an_asset_tree(self, mock_urls, mock_run, asset_id, json_output, cli_runner,
                                              generic_command_mocks, tmp_path):
        result = tree_download(cli_runner, generic_command_mocks, tmp_path, mock_run, asset_id, json_output)
        assert_no_command_names_the_asset(refusal_text(result, json_output), asset_id, bool(json_output))
        mock_urls.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    def test_assets_export(self, asset_id, json_output, cli_runner, generic_command_mocks, tmp_path):
        text = refusal_text(export_download(cli_runner, generic_command_mocks, tmp_path, asset_id, json_output),
                            json_output)
        assert_no_command_names_the_asset(text, asset_id, bool(json_output))
        # The export options need no command that names the asset, so they are still offered
        assert '--flatten-downloads' in text and '--organize-by-asset' in text, repr(text)

    def test_under_another_command(self, asset_id, json_output, cli_runner, generic_command_mocks, tmp_path):
        result_assets = export_result(['/model.glb', '/model.glb/notes.txt'])
        result_assets['assets'][0]['assetid'] = asset_id
        with generic_command_mocks('industry.spatial.glb'), generic_command_mocks('assetsExport') as mocks, \
                fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = result_assets
            result = cli_runner.invoke(cli, ['industry', 'spatial', 'glbassetcombine', '-d', 'test-db', '-a',
                                             'asset-1', '--local-path', str(tmp_path), *json_output])
        text = refusal_text(result, json_output)
        assert_no_command_names_the_asset(text, asset_id, bool(json_output))
        assert '--flatten-downloads' not in text and '--organize-by-asset' not in text, repr(text)
        assert manager.entered == 0


class TestAnAssetIdTheCliCanRequestKeepsItsCommands:
    """A C1 control character (here NEL, U+0085) is escaped in print but is not one a request path refuses, so
    the commands that name the asset are still offered, and they read back as the exact id."""

    ASSET_ID = "asset\u00851"

    def test_assets_export(self, cli_runner, generic_command_mocks, tmp_path):
        text = refusal_text(export_download(cli_runner, generic_command_mocks, tmp_path, self.ASSET_ID,
                                            ['--json-output']), ['--json-output'])
        download = ['vamscli', 'assets', 'download', str(tmp_path / self.ASSET_ID), '-d', 'test-db', '-a', self.ASSET_ID,
                    '--file-key']
        assert_one_command_per_line(text, [download + ['/model.glb'], download + ['/model.glb/', '--recursive']])
        assert CANNOT_REQUEST not in text


class TestTheTreeDownloadHintNamesTheLinkedAsset:
    """A tree download takes no --file-key (the tree is downloaded whatever else is given), so the refusal's way
    out is a download of the linked asset alone, into the folder the tree gives it."""

    @pytest.mark.parametrize("asset_id", ["child-1", "it's a $(id)"], ids=["plain", "quote-and-substitution"])
    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_the_commands_download_the_linked_asset(self, mock_urls, mock_run, asset_id, cli_runner,
                                                    generic_command_mocks, tmp_path):
        result = tree_download(cli_runner, generic_command_mocks, tmp_path, mock_run, asset_id, ['--json-output'])
        text = refusal_text(result, ['--json-output'])
        download = ['vamscli', 'assets', 'download', str(tmp_path / asset_id), '-d', 'db1', '-a', asset_id,
                    '--file-key']
        assert_one_command_per_line(text, [download + ['/model.glb'], download + ['/model.glb/', '--recursive']])
        assert 'with the same command' not in text
        assert len(text.split('\n')) == 3, repr(text)
        mock_urls.assert_not_called()


def click_params(words):
    """The parameters click gives a printed `vamscli ...` command, as a run of it would get them."""
    import click
    assert words[0] == 'vamscli', words
    command, args = cli, list(words[1:])
    while isinstance(command, click.Group):
        name, args = args[0], args[1:]
        command = command.get_command(click.Context(command), name)
    return command.make_context(name, args).params, command


def printed_commands(text):
    return [shell_words(line.strip()) for line in text.split('\n') if line.strip().startswith('vamscli')]


def assert_each_command_names_the_local_path(text, expected_local_path):
    """Every printed command parses, and its positional local path is ``expected_local_path``: one that starts
    with `-` is printed with `./` in front, so it is never read as an option."""
    import click
    commands = printed_commands(text)
    assert len(commands) == 2, repr(text)
    for words in commands:
        params, command = click_params(words)
        argument = next(p.name for p in command.params if isinstance(p, click.Argument))
        assert not str(params[argument]).startswith('-'), words
        assert os.path.normpath(str(params[argument])) == os.path.normpath(expected_local_path), words


class TestALocalPathThatStartsWithADash:
    """A printed command's positional local path never starts with `-` (#2070): a tree download into `.` names a
    linked asset's folder after its id, which can start with `-`, and a user can give `-- -x` as the path."""

    @pytest.mark.parametrize("local", [".", "./"], ids=["dot", "dot-slash"])
    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_a_tree_download_into_the_current_folder(self, mock_urls, mock_run, local, cli_runner,
                                                     generic_command_mocks, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        mock_run.return_value = [{'databaseId': 'db2', 'assetId': '-old', 'depth': 1}]
        with generic_command_mocks('assets') as mocks:
            mocks['api_client'].list_asset_files.return_value = {'items': [
                {'relativePath': '/model.glb', 'isFolder': False, 'size': 1},
                {'relativePath': '/model.glb/notes.txt', 'isFolder': False, 'size': 1},
            ]}
            result = cli_runner.invoke(cli, ['assets', 'download', local, '-d', 'db1', '-a', 'asset1',
                                             '--asset-link-children-tree-depth', '1', '--json-output'])
        text = refusal_text(result, ['--json-output'])
        assert_each_command_names_the_local_path(text, '-old')
        for words in printed_commands(text):
            params, _ = click_params(words)
            assert (params['database'], params['asset']) == ('db2', '-old')
        assert os.listdir(tmp_path) == []

    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_a_tree_download_into_a_path_that_starts_with_a_dash(self, mock_urls, mock_run, cli_runner,
                                                                 generic_command_mocks, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        mock_run.return_value = [{'databaseId': 'db2', 'assetId': 'child-1', 'depth': 1}]
        with generic_command_mocks('assets') as mocks:
            mocks['api_client'].list_asset_files.return_value = {'items': [
                {'relativePath': '/model.glb', 'isFolder': False, 'size': 1},
                {'relativePath': '/model.glb/notes.txt', 'isFolder': False, 'size': 1},
            ]}
            result = cli_runner.invoke(cli, ['assets', 'download', '-d', 'db1', '-a', 'asset1',
                                             '--asset-link-children-tree-depth', '1', '--json-output', '--', '-x'])
        assert_each_command_names_the_local_path(refusal_text(result, ['--json-output']), '-x/child-1')

    def test_an_export_into_a_path_that_starts_with_a_dash(self, cli_runner, generic_command_mocks, tmp_path,
                                                           monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / '-x').mkdir()
        with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_result(['/model.glb', '/model.glb/notes.txt'])
            result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'asset-1', '--download-files',
                                             '--local-path=-x', '--json-output'])
        assert_each_command_names_the_local_path(refusal_text(result, ['--json-output']), '-x/asset-1')
        assert manager.entered == 0

    def test_a_pull_into_a_path_that_starts_with_a_dash(self, cli_runner, generic_command_mocks, tmp_path,
                                                        monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / '-x').mkdir()
        with generic_command_mocks('sync') as mocks, fake_downloads('sync') as manager:
            setup_pull(mocks['api_client'], ['/model.glb', '/model.glb/notes.txt'])
            result = cli_runner.invoke(cli, ['sync', 'file', 'pull', '-d', 'db1', '-a', 'asset1', '--json-output',
                                             '--', '-x'])
        assert_each_command_names_the_local_path(refusal_text(result, ['--json-output']), '-x')
        assert manager.entered == 0
        assert os.listdir(tmp_path / '-x') == []


class TestATreeDownloadOfALinkedAssetTheCliCannotRequest:
    """With a real API client, a linked asset whose id holds a C0 control character stops a tree download at its
    file listing: the request path refuses the id before anything is sent, so the file-and-folder check is not
    reached (the same as before #2070)."""

    @pytest.mark.parametrize("asset_id", list(ASSET_IDS.values()), ids=list(ASSET_IDS))
    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    def test_the_download_stops_and_sends_nothing(self, mock_run, asset_id, cli_runner, generic_command_mocks,
                                                  tmp_path):
        from unittest.mock import MagicMock
        from vamscli.utils.api_client import APIClient
        client = APIClient('https://vams.example.invalid/api', bearer_token='test-token')
        client.session = MagicMock()
        mock_run.return_value = [{'databaseId': 'db2', 'assetId': asset_id, 'depth': 1}]
        with generic_command_mocks('assets') as mocks:
            mocks['patches']['cmd_api'].return_value = client
            mocks['patches']['dec_api'].return_value = client
            result = cli_runner.invoke(cli, ['assets', 'download', str(tmp_path), '-d', 'db1', '-a', 'asset1',
                                             '--asset-link-children-tree-depth', '1', '--json-output'])
        assert result.exit_code == 1, result.output
        error = json.loads(result.output)['error']
        assert 'A request path may not contain a control character' in error, error
        assert 'Cannot download both' not in error and CANNOT_REQUEST not in error
        assert client.session.method_calls == [] and not client.session.called
        assert list(tmp_path.iterdir()) == []


def export_of(*assets):
    """An export result holding ``assets``, each an (asset id, [paths]) pair, in one database."""
    return {'assets': [{'assetid': asset_id, 'databaseid': 'test-db', 'assetname': asset_id,
                        'files': [export_file(p) for p in paths]} for asset_id, paths in assets],
            'relationships': [], 'NextToken': None, 'totalAssetsInTree': len(assets),
            'assetsInThisPage': len(assets)}


PAIR = ['/model.glb', '/model.glb/notes.txt']
# A pair whose file names no other test asset uses, so a flattened download still gives every file its own path
OTHER_PAIR = ['/scan.e57', '/scan.e57/meta.txt']


def asset_blocks(text):
    """The refusal's part for each asset it names, by asset id in order: the `Asset <id>: ...` line and the
    command lines after it (the id read back as a shell reads it)."""
    blocks, current = {}, None
    for line in text.split('\n'):
        match = re.match(r"(?:✗ Download Error: |Error: )?Asset ('(?:[^']*)'|\$'(?:[^'\\]|\\.)*'): ", line)
        if match:
            word = match.group(1)
            current = word[1:-1] if word.startswith("'") else shell_words(word)[0]
            if current in blocks:
                # The plain output prints the error twice; the first copy is read
                current = None
                continue
            blocks[current] = line
        elif current is not None and line.startswith('  '):
            blocks[current] += '\n' + line
        else:
            current = None
    return blocks


class TestTheExportHintDownloadsIntoTheFolderTheExportGivesTheAsset:
    """The default layout writes an asset's files under `<local path>/<asset id>/`, so the refusal's commands
    download into that folder, and the two assets of one export never share one (#2070)."""

    def _export(self, cli_runner, generic_command_mocks, local, *assets, extra=()):
        with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_of(*assets)
            result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', assets[0][0],
                                             '--download-files', '--local-path', str(local), '--json-output',
                                             *extra])
        return result, list(manager.files)

    def _run(self, cli_runner, generic_command_mocks, words, paths):
        """Run a printed `vamscli assets download` command against a mocked API and return the local paths it
        would write."""
        assert words[:3] == ['vamscli', 'assets', 'download'], words
        with generic_command_mocks('assets') as mocks, fake_downloads('assets') as manager, \
                patch('vamscli.commands.assets.generate_presigned_urls',
                      side_effect=lambda client, db, asset, keys, **kw: {
                          k: {'downloadUrl': 'https://example.invalid'} for k in keys}):
            mocks['api_client'].list_asset_files.return_value = {'items': [
                {'relativePath': p, 'fileName': p.rsplit('/', 1)[-1], 'isFolder': False, 'size': 1} for p in paths]}
            mocks['api_client'].download_asset_file.return_value = {'downloadUrl': 'https://example.invalid'}
            result = cli_runner.invoke(cli, words[1:] + ['--json-output'])
        assert result.exit_code == 0, result.output
        return sorted(str(f.local_path) for f in manager.files)

    @pytest.mark.parametrize("order", [("asset-a", "asset-b"), ("asset-b", "asset-a")], ids=["a-first", "b-first"])
    def test_the_commands_name_the_refused_asset_s_folder(self, order, cli_runner, generic_command_mocks, tmp_path):
        result, _ = self._export(cli_runner, generic_command_mocks, tmp_path, *[(a, PAIR) for a in order])
        blocks = asset_blocks(refusal_text(result, ['--json-output']))
        assert list(blocks) == list(order)
        for asset_id, block in blocks.items():
            assert_each_command_names_the_local_path(block, str(tmp_path / asset_id))
            for words in printed_commands(block):
                params, _ = click_params(words)
                assert (params['database'], params['asset']) == ('test-db', asset_id)

    def test_running_a_command_writes_where_the_export_puts_the_file(self, cli_runner, generic_command_mocks,
                                                                     tmp_path):
        result, _ = self._export(cli_runner, generic_command_mocks, tmp_path, ('asset-a', PAIR), ('asset-b', PAIR))
        file_command, folder_command = printed_commands(asset_blocks(refusal_text(result, ['--json-output']))['asset-a'])
        # Where the default-layout export writes each file of the refused asset when the other is not there
        _, alone_file = self._export(cli_runner, generic_command_mocks, tmp_path, ('asset-a', ['/model.glb']))
        _, alone_folder = self._export(cli_runner, generic_command_mocks, tmp_path,
                                       ('asset-a', ['/model.glb/notes.txt']))
        assert [str(f.local_path) for f in alone_file] == [str(tmp_path / 'asset-a' / 'model.glb')]
        assert [str(f.local_path) for f in alone_folder] == [str(tmp_path / 'asset-a' / 'model.glb' / 'notes.txt')]
        assert self._run(cli_runner, generic_command_mocks, file_command, PAIR) == \
            [str(f.local_path) for f in alone_file]
        assert self._run(cli_runner, generic_command_mocks, folder_command, PAIR) == \
            [str(f.local_path) for f in alone_folder]

    def test_an_id_that_starts_with_a_dash(self, cli_runner, generic_command_mocks, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / 'out').mkdir()
        with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_of(('-old', PAIR))
            result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'root-1', '--download-files',
                                             '--local-path', 'out', '--json-output'])
        assert_each_command_names_the_local_path(refusal_text(result, ['--json-output']), 'out/-old')
        assert manager.entered == 0

    def test_under_another_command(self, cli_runner, generic_command_mocks, tmp_path):
        with generic_command_mocks('industry.spatial.glb'), generic_command_mocks('assetsExport') as mocks, \
                fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_of(('-old', PAIR))
            result = cli_runner.invoke(cli, ['industry', 'spatial', 'glbassetcombine', '-d', 'test-db', '-a',
                                             'root-1', '--local-path', str(tmp_path), '--json-output'])
        text = refusal_text(result, ['--json-output'])
        # glbassetcombine exports in the default layout into its own working folder, so the commands name the
        # folder of the id in the current directory
        assert_each_command_names_the_local_path(text, './-old')
        assert str(tmp_path) not in text
        assert manager.entered == 0

    @pytest.mark.parametrize("asset_id", ["..", "a/../.."], ids=["dot-dot", "dot-dot-segments"])
    def test_an_id_that_names_no_folder_inside_the_local_path(self, asset_id, cli_runner, generic_command_mocks,
                                                               tmp_path):
        result, files = self._export(cli_runner, generic_command_mocks, tmp_path, (asset_id, PAIR))
        text = refusal_text(result, ['--json-output'])
        assert "does not name a folder inside the download folder" in text, text
        assert printed_commands(text) == [] and '--file-key' not in text, text
        # --organize-by-asset would write under the folder of that id too, so only --flatten-downloads is offered
        assert "Export with --flatten-downloads. This asset's id" in text, text
        assert '--organize-by-asset' not in text, text
        assert files == []


# The sentence an export refusal opens with when more than one asset holds a file and a folder of one name
SEVERAL = ("These assets each hold a file and a folder of the same name, which no local folder can hold both. "
           "Export with --flatten-downloads or --organize-by-asset, or download the file or the folder of each "
           "asset on its own:")


@pytest.mark.parametrize("json_output", [['--json-output'], []], ids=["json", "text"])
class TestTheRefusalNamesEveryAssetWithAPair:
    """An export or a tree download checks every asset before it refuses, so the refusal names each asset that
    holds a file and a folder of one name, each with its own commands, and nothing is downloaded (#2070)."""

    def _export(self, cli_runner, generic_command_mocks, local, assets, json_output):
        with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
            mocks['api_client'].export_asset.return_value = export_of(*assets)
            result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'root-1', '--download-files',
                                             '--local-path', str(local), *json_output])
        assert manager.entered == 0
        return refusal_text(result, json_output)

    def test_an_export_names_both_assets_and_the_flags_once(self, json_output, cli_runner, generic_command_mocks,
                                                           tmp_path):
        text = self._export(cli_runner, generic_command_mocks, tmp_path,
                            [('asset-a', PAIR), ('plain', ['/a.txt']), ('asset-b', OTHER_PAIR)], json_output)
        blocks = asset_blocks(text)
        assert list(blocks) == ['asset-a', 'asset-b'], text
        for asset_id, block in blocks.items():
            assert_each_command_names_the_local_path(block, str(tmp_path / asset_id))
            assert '--flatten-downloads' not in block, block
        copies = 1 if json_output else 2
        assert text.count(SEVERAL) == copies and text.count('--flatten-downloads') == copies, text
        # The opening sentence comes before the first asset's line
        assert text.index(SEVERAL) < text.index("Asset 'asset-a'"), text
        if json_output:
            # The opening sentence, then each asset's line and its two commands
            assert len(text.split('\n')) == 7, repr(text)
        assert list(tmp_path.iterdir()) == []

    def test_an_export_with_a_pair_and_an_id_the_cli_cannot_request(self, json_output, cli_runner,
                                                                    generic_command_mocks, tmp_path):
        text = self._export(cli_runner, generic_command_mocks, tmp_path,
                            [('asset-a', PAIR), ('asset\t1', OTHER_PAIR)], json_output)
        blocks = asset_blocks(text)
        assert list(blocks) == ['asset-a', 'asset\t1'], text
        assert_each_command_names_the_local_path(blocks['asset-a'], str(tmp_path / 'asset-a'))
        assert CANNOT_REQUEST in blocks['asset\t1'] and printed_commands(blocks['asset\t1']) == []
        assert text.count(SEVERAL) == (1 if json_output else 2), text
        assert not [char for char in text if is_control(char) and char != '\n'], repr(text)

    @patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
    @patch('vamscli.commands.assets.generate_presigned_urls')
    def test_a_tree_download_names_both_linked_assets(self, mock_urls, mock_run, json_output, cli_runner,
                                                      generic_command_mocks, tmp_path):
        mock_run.return_value = [{'databaseId': 'db2', 'assetId': 'child-a', 'depth': 1},
                                 {'databaseId': 'db2', 'assetId': 'plain', 'depth': 1},
                                 {'databaseId': 'db3', 'assetId': 'child-b', 'depth': 2}]
        listings = {'child-a': PAIR, 'plain': ['/a.txt'], 'child-b': PAIR}
        with generic_command_mocks('assets') as mocks:
            mocks['api_client'].list_asset_files.side_effect = lambda db, asset, params=None: {'items': [
                {'relativePath': p, 'isFolder': False, 'size': 1} for p in listings[asset]]}
            result = cli_runner.invoke(cli, ['assets', 'download', str(tmp_path), '-d', 'db1', '-a', 'root-1',
                                             '--asset-link-children-tree-depth', '2', *json_output])
            download_links = mocks['api_client'].download_asset_file.call_count
        text = refusal_text(result, json_output)
        blocks = asset_blocks(text)
        assert list(blocks) == ['child-a', 'child-b'], text
        for asset_id, database in (('child-a', 'db2'), ('child-b', 'db3')):
            assert_each_command_names_the_local_path(blocks[asset_id], str(tmp_path / asset_id))
            for words in printed_commands(blocks[asset_id]):
                params, _ = click_params(words)
                assert (params['database'], params['asset']) == (database, asset_id)
        if json_output:
            # Each asset's line and its two commands, nothing else
            assert len(text.split('\n')) == 6, repr(text)
        # Every linked asset is listed and checked before any download link is requested
        assert download_links == 0
        mock_urls.assert_not_called()
        assert list(tmp_path.iterdir()) == []



def run_export(cli_runner, generic_command_mocks, local, assets, *extra):
    """`assets export --download-files` of ``assets`` (asset id, [paths]) into ``local``; the result and the files
    the download was asked to write."""
    with generic_command_mocks('assetsExport') as mocks, fake_downloads('assetsExport') as manager:
        mocks['api_client'].export_asset.return_value = export_of(*assets)
        result = cli_runner.invoke(cli, ['assets', 'export', '-d', 'test-db', '-a', 'root-1', '--download-files',
                                         '--local-path', str(local), *extra])
    return result, list(manager.files)


# The way out the refusal gives when neither layout places every file (#2161); it names both flags to say neither works
REST_SENTENCE = ("Neither --flatten-downloads nor --organize-by-asset gives every file its own local path. "
                 "Download the other assets with `vamscli assets download`, and this asset's other folders "
                 "with `--file-key <folder>/ --recursive`.")


def offered_flags(text):
    text = text.replace(REST_SENTENCE, '')
    return [flag for flag in ('--flatten-downloads', '--organize-by-asset') if flag in text]


@pytest.mark.parametrize("json_output", [['--json-output'], []], ids=["json", "text"])
class TestTheExportOffersOnlyTheLayoutsThatPlaceEveryFile:
    """The export's file-and-folder refusal offers --flatten-downloads or --organize-by-asset only when that layout
    gives every file of the export a local path of its own, so the export it offers downloads every file (#2070)."""

    def _refuse_then_follow(self, cli_runner, generic_command_mocks, tmp_path, assets, json_output):
        result, files = run_export(cli_runner, generic_command_mocks, tmp_path, assets, *json_output)
        text = refusal_text(result, json_output)
        assert files == [] and list(tmp_path.iterdir()) == []
        expected = sum(len(paths) for _, paths in assets)
        for flag in offered_flags(text):
            followed, written = run_export(cli_runner, generic_command_mocks, tmp_path, assets, flag, '--json-output')
            assert followed.exit_code == 0, (flag, followed.output)
            assert len({str(f.local_path) for f in written}) == len(written) == expected, (flag, written)
        return text

    def test_two_assets_whose_files_share_names(self, json_output, cli_runner, generic_command_mocks, tmp_path):
        text = self._refuse_then_follow(cli_runner, generic_command_mocks, tmp_path,
                                        [('asset-a', PAIR), ('asset-b', PAIR)], json_output)
        assert offered_flags(text) == ['--organize-by-asset'], text
        assert REST_SENTENCE not in text, text
        assert ("hold both. Export with --organize-by-asset, or download the file or the folder of each asset on "
                "its own:") in text, text
        assert list(asset_blocks(text)) == ['asset-a', 'asset-b'], text

    def test_an_id_whose_folder_is_outside_the_local_path(self, json_output, cli_runner, generic_command_mocks,
                                                          tmp_path):
        text = self._refuse_then_follow(cli_runner, generic_command_mocks, tmp_path, [('..', PAIR)], json_output)
        assert offered_flags(text) == ['--flatten-downloads'], text

    def test_neither_layout_places_every_file(self, json_output, cli_runner, generic_command_mocks, tmp_path):
        text = self._refuse_then_follow(cli_runner, generic_command_mocks, tmp_path,
                                        [('asset-1', ['/a/x.txt', '/b/x.txt'] + PAIR)], json_output)
        assert offered_flags(text) == [], text
        assert "Download the file or the folder on its own:" in text, text
        # The refusal also says how to download the rest of the asset and the other assets (#2161)
        assert REST_SENTENCE in text, text
        # The commands that download the file and the folder on their own are still offered
        assert_each_command_names_the_local_path(asset_blocks(text)['asset-1'], str(tmp_path / 'asset-1'))

    def test_neither_layout_places_every_file_of_several_assets(self, json_output, cli_runner,
                                                                 generic_command_mocks, tmp_path):
        text = self._refuse_then_follow(cli_runner, generic_command_mocks, tmp_path,
                                        [('asset-a', ['/a/x.txt', '/b/x.txt'] + PAIR), ('asset-b', OTHER_PAIR)],
                                        json_output)
        assert offered_flags(text) == [], text
        assert ("hold both. " + REST_SENTENCE + " Download the file or the folder of each asset on its own:") in text, text
        assert list(asset_blocks(text)) == ['asset-a', 'asset-b'], text

    def test_both_layouts_place_every_file(self, json_output, cli_runner, generic_command_mocks, tmp_path):
        text = self._refuse_then_follow(cli_runner, generic_command_mocks, tmp_path,
                                        [('asset-a', PAIR), ('asset-b', OTHER_PAIR)], json_output)
        assert offered_flags(text) == ['--flatten-downloads', '--organize-by-asset'], text
        assert SEVERAL in text, text
