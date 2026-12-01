"""Test file management functionality."""

import json
import pytest
import click
from unittest.mock import Mock, patch, mock_open
from click.testing import CliRunner

from vamscli.main import cli
from vamscli.utils.exceptions import (
    APIError, AuthenticationError, AssetNotFoundError, InvalidAssetDataError,
    FileNotFoundError, FileOperationError, InvalidPathError, FilePermissionError,
    FileAlreadyExistsError, FileArchivedError, InvalidVersionError
)
from tests.conftest import CoroutineClosingMock  # noqa: E402


# File-level fixtures for file-specific testing patterns
@pytest.fixture
def file_command_mocks(generic_command_mocks):
    """Provide file-specific command mocks.
    
    This fixture uses the global generic_command_mocks factory to create
    mocks specifically configured for file command testing.
    
    Returns:
        context manager: Context manager that yields mocks dictionary
    """
    return generic_command_mocks('file')


@pytest.fixture
def file_no_setup_mocks(no_setup_command_mocks):
    """Provide file command mocks for no-setup scenarios.
    
    Returns:
        context manager: Context manager that yields mocks dictionary
    """
    return no_setup_command_mocks('file')


class TestFileUploadCommand:
    """Test file upload command."""
    
    def test_upload_help(self, cli_runner):
        """Test upload command help."""
        result = cli_runner.invoke(cli, ['file', 'upload', '--help'])
        assert result.exit_code == 0
        assert 'Upload files to an asset' in result.output
        assert '-d, --database' in result.output
        assert '-a, --asset' in result.output
        assert '--directory' in result.output
        assert '--asset-preview' in result.output
        assert '--recursive' in result.output
    
    def test_upload_success(self, cli_runner, file_command_mocks):
        """Test successful file upload."""
        with file_command_mocks as mocks:
            # Mock database config (no restrictions)
            mocks['api_client'].get_database.return_value = {
                'databaseId': 'test-db',
                'restrictFileUploadsToExtensions': ''
            }
            
            # Use isolated filesystem to create actual test files
            with cli_runner.isolated_filesystem():
                # Create a test file
                with open('test_file.gltf', 'w') as f:
                    f.write('test content')
                
                # Mock the upload process
                with patch('vamscli.commands.file.collect_files_from_list') as mock_collect, \
                     patch('vamscli.commands.file.validate_file_for_upload') as mock_validate, \
                     patch('vamscli.commands.file.validate_preview_files_have_base_files') as mock_validate_preview, \
                     patch('vamscli.commands.file.create_upload_sequences') as mock_sequences, \
                     patch('vamscli.commands.file.get_upload_summary') as mock_summary, \
                     patch('vamscli.commands.file.asyncio.run', new_callable=CoroutineClosingMock) as mock_asyncio:
                    
                    # Setup mocks
                    mock_file_info = Mock()
                    mock_file_info.local_path = 'test_file.gltf'
                    mock_file_info.relative_key = '/test_file.gltf'
                    mock_collect.return_value = [mock_file_info]
                    mock_validate_preview.return_value = (True, [])
                    mock_sequences.return_value = [{'files': [mock_file_info]}]
                    mock_summary.return_value = {
                        'total_files': 1,
                        'regular_files': 1,
                        'preview_files': 0,
                        'total_size_formatted': '1.0 KB',
                        'total_sequences': 1,
                        'total_parts': 1
                    }
                    mock_asyncio.return_value = {
                        'overall_success': True,
                        'successful_files': 1,
                        'failed_files': 0,
                        'total_files': 1,
                        'total_size_formatted': '1.0 KB',
                        'upload_duration': 5.0,
                        'average_speed_formatted': '200 B/s',
                        'sequence_results': []
                    }
                    
                    result = cli_runner.invoke(cli, [
                        'file', 'upload',
                        '-d', 'test-db',
                        '-a', 'test-asset',
                        'test_file.gltf'
                    ])
                    
                    assert result.exit_code == 0
                    assert '✅ Upload completed successfully!' in result.output
                    assert 'Successful files: 1/1' in result.output
    
    def test_upload_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test upload without setup."""
        with file_no_setup_mocks as mocks:
            with cli_runner.isolated_filesystem():
                # Create a test file
                with open('test_file.gltf', 'w') as f:
                    f.write('test content')
                
                result = cli_runner.invoke(cli, [
                    'file', 'upload',
                    '-d', 'test-db',
                    '-a', 'test-asset',
                    'test_file.gltf'
                ])
                
                assert result.exit_code == 1
                # With new global exception handling, SetupRequiredError is raised
                # The exception message contains the setup requirement
                assert isinstance(result.exception, Exception)
                assert 'Setup required' in str(result.exception)
    
    def test_upload_missing_required_args(self, cli_runner, file_command_mocks):
        """Test upload command with missing required arguments."""
        # Test missing database ID - Click will handle this as parameter error (exit code 2)
        result = cli_runner.invoke(cli, [
            'file', 'upload',
            '-a', 'test-asset',
            '/test/file.gltf'
        ])
        assert result.exit_code == 2  # Click parameter error
        assert 'does not exist' in result.output or 'Missing option' in result.output or 'required' in result.output.lower()
        
        # Test missing asset ID - Click will handle this as parameter error (exit code 2)
        result = cli_runner.invoke(cli, [
            'file', 'upload',
            '-d', 'test-db',
            '/test/file.gltf'
        ])
        assert result.exit_code == 2  # Click parameter error
        assert 'does not exist' in result.output or 'Missing option' in result.output or 'required' in result.output.lower()
        
        # Test missing files - this will be handled by our validation logic
        with file_command_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'upload',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            assert result.exit_code == 1
            assert 'Must specify files or directory to upload' in result.output
    
    def test_upload_json_input(self, cli_runner, file_command_mocks):
        """Test upload with JSON input."""
        with file_command_mocks as mocks:
            # Mock database config (no restrictions)
            mocks['api_client'].get_database.return_value = {
                'databaseId': 'test-db',
                'restrictFileUploadsToExtensions': ''
            }
            
            with cli_runner.isolated_filesystem():
                # Create a test file
                with open('test_file.gltf', 'w') as f:
                    f.write('test content')
                
                with patch('vamscli.commands.file.collect_files_from_list') as mock_collect, \
                     patch('vamscli.commands.file.validate_file_for_upload') as mock_validate, \
                     patch('vamscli.commands.file.validate_preview_files_have_base_files') as mock_validate_preview, \
                     patch('vamscli.commands.file.create_upload_sequences') as mock_sequences, \
                     patch('vamscli.commands.file.get_upload_summary') as mock_summary, \
                     patch('vamscli.commands.file.asyncio.run', new_callable=CoroutineClosingMock) as mock_asyncio:
                    
                    # Setup mocks
                    mock_file_info = Mock()
                    mock_file_info.local_path = 'test_file.gltf'
                    mock_file_info.relative_key = '/test_file.gltf'
                    mock_collect.return_value = [mock_file_info]
                    mock_validate_preview.return_value = (True, [])
                    mock_sequences.return_value = [{'files': [mock_file_info]}]
                    mock_summary.return_value = {
                        'total_files': 1,
                        'regular_files': 1,
                        'preview_files': 0,
                        'total_size_formatted': '1.0 KB',
                        'total_sequences': 1,
                        'total_parts': 1
                    }
                    mock_asyncio.return_value = {
                        'overall_success': True,
                        'successful_files': 1,
                        'failed_files': 0,
                        'total_files': 1,
                        'total_size_formatted': '1.0 KB',
                        'upload_duration': 5.0,
                        'average_speed_formatted': '200 B/s',
                        'sequence_results': []
                    }
                    
                    json_input = json.dumps({
                        'database_id': 'test-db',
                        'asset_id': 'test-asset',
                        'files': ['test_file.gltf']
                    })
                    
                    # JSON input still requires CLI parameters due to Click's required validation
                    result = cli_runner.invoke(cli, [
                        'file', 'upload',
                        '-d', 'test-db',  # Required by Click
                        '-a', 'test-asset',  # Required by Click
                        '--json-input', json_input
                    ])
                    
                    assert result.exit_code == 0
                    assert '✅ Upload completed successfully!' in result.output


class TestFileCreateFolderCommand:
    """Test file create-folder command."""
    
    def test_create_folder_help(self, cli_runner):
        """Test create-folder command help."""
        result = cli_runner.invoke(cli, ['file', 'create-folder', '--help'])
        assert result.exit_code == 0
        assert 'Create a folder in an asset' in result.output
        assert '-d, --database' in result.output
        assert '-a, --asset' in result.output
        assert '-p, --path' in result.output
    
    def test_create_folder_success(self, cli_runner, file_command_mocks):
        """Test successful folder creation."""
        with file_command_mocks as mocks:
            mocks['api_client'].create_folder.return_value = {
                'message': 'Folder created successfully',
                'relativeKey': '/models/subfolder/'
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'create-folder',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/models/subfolder/'
            ])
            
            assert result.exit_code == 0
            assert '✓ Folder created successfully!' in result.output
            assert 'Path: /models/subfolder/' in result.output
            
            # Verify API call
            mocks['api_client'].create_folder.assert_called_once_with(
                'test-db', 'test-asset', {'relativeKey': '/models/subfolder/'}
            )
    
    def test_create_folder_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test create-folder without setup."""
        with file_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'create-folder',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/models/subfolder/'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, SetupRequiredError is raised
            assert isinstance(result.exception, Exception)
            assert 'Setup required' in str(result.exception)
    
    def test_create_folder_json_input(self, cli_runner, file_command_mocks):
        """Test folder creation with JSON input."""
        with file_command_mocks as mocks:
            mocks['api_client'].create_folder.return_value = {
                'message': 'Folder created successfully',
                'relativeKey': '/models/'
            }
            
            json_input = json.dumps({
                'database_id': 'test-db',
                'asset_id': 'test-asset',
                'folder_path': '/models/'
            })
            
            # JSON input still requires CLI parameters due to Click's required validation
            result = cli_runner.invoke(cli, [
                'file', 'create-folder',
                '-d', 'test-db',  # Required by Click
                '-a', 'test-asset',  # Required by Click
                '-p', '/models/',  # Required by Click
                '--json-input', json_input
            ])
            
            assert result.exit_code == 0
            assert '✓ Folder created successfully!' in result.output
            
            # Verify API call with JSON data (JSON overrides CLI values)
            mocks['api_client'].create_folder.assert_called_once_with(
                'test-db', 'test-asset', {'relativeKey': '/models/'}
            )
    
    def test_create_folder_asset_not_found(self, cli_runner, file_command_mocks):
        """Test create-folder with asset not found error."""
        with file_command_mocks as mocks:
            mocks['api_client'].create_folder.side_effect = AssetNotFoundError(
                "Asset 'nonexistent' not found in database 'test-db'"
            )
            
            result = cli_runner.invoke(cli, [
                'file', 'create-folder',
                '-d', 'test-db',
                '-a', 'nonexistent',
                '-p', '/models/'
            ])
            
            assert result.exit_code == 1
            assert 'Asset \'nonexistent\' not found' in result.output


class TestFileListCommand:
    """Test file list command."""
    
    def test_list_help(self, cli_runner):
        """Test list command help."""
        result = cli_runner.invoke(cli, ['file', 'list', '--help'])
        assert result.exit_code == 0
        assert 'List files in an asset' in result.output
        assert '--prefix' in result.output
        assert '--include-archived' in result.output
        assert '--basic' in result.output
        assert '--max-items' in result.output
        assert '--auto-paginate' in result.output
        assert '--asset-version-id' in result.output
    
    def test_list_success(self, cli_runner, file_command_mocks):
        """Test successful file listing."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False,
                        'primaryType': 'primary'
                    },
                    {
                        'fileName': 'textures',
                        'relativePath': '/textures/',
                        'isFolder': True,
                        'isArchived': False
                    }
                ]
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 0
            assert 'Found 2 file(s):' in result.output
            assert '📄 /model.gltf (1024 bytes) [primary]' in result.output
            assert '📁 /textures/' in result.output
            
            # Verify API call - no params when not specified (uses API defaults)
            expected_params = {}
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )

    def test_list_shows_change_source(self, cli_runner, file_command_mocks):
        """Test file list shows change source and user."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False,
                        'primaryType': 'primary',
                        'changeSource': 'upload',
                        'changeUserId': 'alice'
                    },
                    {
                        'fileName': 'generated.png',
                        'relativePath': '/generated.png',
                        'isFolder': False,
                        'size': 2048,
                        'isArchived': False,
                        'changeSource': 'workflowExecution',
                        'changeUserId': 'SYSTEM_USER',
                        'changeWorkflowId': 'wf-1',
                        'changeWorkflowExecutionId': 'exec-1'
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])

            assert result.exit_code == 0
            assert 'upload' in result.output
            assert 'alice' in result.output
            assert 'workflowExecution' in result.output
            assert 'SYSTEM_USER' in result.output
            assert 'Change Workflow: wf-1' in result.output
            assert 'Change Execution: exec-1' in result.output
            # The upload row carries no workflow ids, so the sub-lines appear exactly once.
            assert result.output.count('Change Execution:') == 1

    def test_list_shows_relocation_mark(self, cli_runner, file_command_mocks):
        """Test file list keeps a moved version's change source and adds its relocation mark."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False,
                        'changeSource': 'direct',
                        'relocatedBy': 'fileRelocate'
                    },
                    {
                        'fileName': 'notes.txt',
                        'relativePath': '/notes.txt',
                        'isFolder': False,
                        'size': 10,
                        'isArchived': False,
                        'changeSource': 'fileRelocate',
                        'changeUserId': 'SYSTEM_USER',
                        'relocatedBy': 'fileRelocate'
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])

            assert result.exit_code == 0
            assert '[direct, relocated by fileRelocate]' in result.output
            # A row the relocation wrote itself names the relocation once, not twice.
            assert '[fileRelocate by SYSTEM_USER]' in result.output
            assert result.output.count('relocated by') == 1

    def test_list_shows_file_detail_fields(self, cli_runner, file_command_mocks):
        """Test file list shows detail sub-lines for fields returned by the API."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False,
                        'dateCreatedCurrentVersion': '2023-01-01T00:00:00Z',
                        'versionId': 'version-123',
                        'etag': 'd41d8cd98f00b204e9800998ecf8427e',  # pragma: allowlist secret
                        'storageClass': 'STANDARD',
                        'previewFile': '/model.previewFile.png'
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])

            assert result.exit_code == 0
            assert 'Created (current version): 2023-01-01T00:00:00Z' in result.output
            assert 'Version ID: version-123' in result.output
            assert 'ETag: d41d8cd98f00b204e9800998ecf8427e' in result.output
            assert 'Storage Class: STANDARD' in result.output
            assert 'Preview File: /model.previewFile.png' in result.output

    def test_list_shows_version_mismatch_and_deleted_flags(self, cli_runner, file_command_mocks):
        """Test file list surfaces version mismatch and permanently-deleted flags."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False,
                        'dateCreatedCurrentVersion': '2023-01-01T00:00:00Z',
                        'currentAssetVersionFileVersionMismatch': True,
                        'isPermanentlyDeleted': True
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])

            assert result.exit_code == 0
            assert 'Version Mismatch' in result.output
            assert 'Permanently Deleted' in result.output

    def test_list_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test list without setup."""
        with file_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, SetupRequiredError is raised
            assert isinstance(result.exception, Exception)
            assert 'Setup required' in str(result.exception)
    
    def test_list_with_filters(self, cli_runner, file_command_mocks):
        """Test file listing with filters."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/models/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': True
                    }
                ]
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--prefix', 'models/',
                '--include-archived',
                '--page-size', '50'
            ])
            
            assert result.exit_code == 0
            assert 'Found 1 file(s):' in result.output
            assert '(archived)' in result.output
            
            # Verify API call with filters (pageSize passed, maxItems NOT passed)
            expected_params = {
                'pageSize': 50,
                'prefix': 'models/',
                'includeArchived': 'true'
            }
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )
    
    def test_list_with_basic_mode(self, cli_runner, file_command_mocks):
        """Test file listing with basic mode."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False
                    }
                ]
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--basic'
            ])
            
            assert result.exit_code == 0
            assert 'Found 1 file(s):' in result.output
            
            # Verify API call includes basic flag
            expected_params = {
                'basic': 'true'
            }
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )
    
    def test_list_with_auto_paginate(self, cli_runner, file_command_mocks):
        """Test file listing with auto-pagination."""
        with file_command_mocks as mocks:
            # Mock multiple pages
            mocks['api_client'].list_asset_files.side_effect = [
                {
                    'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False, 'size': 1024} for i in range(100)],
                    'NextToken': 'token1'
                },
                {
                    'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False, 'size': 1024} for i in range(100, 200)],
                    'NextToken': 'token2'
                },
                {
                    'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False, 'size': 1024} for i in range(200, 250)],
                    'NextToken': None
                }
            ]
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--auto-paginate'
            ])
            
            assert result.exit_code == 0
            assert 'Auto-paginated: Retrieved 250 items in 3 page(s)' in result.output
            assert 'Found 250 file(s):' in result.output
            
            # Verify API was called 3 times
            assert mocks['api_client'].list_asset_files.call_count == 3
    
    def test_list_auto_paginate_with_basic(self, cli_runner, file_command_mocks):
        """Test auto-pagination with basic mode."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False} for i in range(150)],
                'NextToken': None
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--auto-paginate',
                '--basic'
            ])
            
            assert result.exit_code == 0
            assert 'Auto-paginated: Retrieved 150 items in 1 page(s)' in result.output
            
            # Verify API call includes basic flag but NOT maxItems
            call_args = mocks['api_client'].list_asset_files.call_args
            assert call_args[0][2]['basic'] == 'true'
            assert 'maxItems' not in call_args[0][2]  # maxItems NOT passed to API
    
    def test_list_auto_paginate_conflict(self, cli_runner, file_command_mocks):
        """Test that auto-paginate conflicts with starting-token."""
        with file_command_mocks as mocks:
            # --max-items with --auto-paginate is now ALLOWED (controls total limit)
            # Only --starting-token conflicts with --auto-paginate
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--auto-paginate',
                '--starting-token', 'token123'
            ])
            
            assert result.exit_code == 1
            assert 'Cannot use --auto-paginate with --starting-token' in result.output
    
    def test_list_manual_pagination(self, cli_runner, file_command_mocks):
        """Test manual pagination with starting token and page size."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [{'fileName': 'file.gltf', 'relativePath': '/file.gltf', 'isFolder': False, 'size': 1024}],
                'NextToken': 'next-token-456'
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--page-size', '100',
                '--starting-token', 'token-123'
            ])
            
            assert result.exit_code == 0
            assert 'Next token: next-token-456' in result.output
            assert 'Use --starting-token to get the next page' in result.output
            
            # Verify API call includes pageSize and startingToken (NOT maxItems)
            expected_params = {
                'pageSize': 100,
                'startingToken': 'token-123'
            }
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )
    
    def test_list_auto_paginate_with_max_items(self, cli_runner, file_command_mocks):
        """Test auto-pagination with custom max-items limit."""
        with file_command_mocks as mocks:
            # Mock two pages
            mocks['api_client'].list_asset_files.side_effect = [
                {
                    'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False} for i in range(100)],
                    'NextToken': 'token1'
                },
                {
                    'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False} for i in range(100, 150)],
                    'NextToken': 'token2'
                }
            ]
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--auto-paginate',
                '--max-items', '150'
            ])
            
            assert result.exit_code == 0
            assert 'Auto-paginated: Retrieved 150 items in 2 page(s)' in result.output
            
            # Verify API was called twice and maxItems was NOT passed
            assert mocks['api_client'].list_asset_files.call_count == 2
            for call in mocks['api_client'].list_asset_files.call_args_list:
                assert 'maxItems' not in call[0][2]  # maxItems NOT passed to API
    
    def test_list_auto_paginate_with_page_size(self, cli_runner, file_command_mocks):
        """Test auto-pagination with custom page size."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [{'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False} for i in range(50)],
                'NextToken': None
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--auto-paginate',
                '--page-size', '50'
            ])
            
            assert result.exit_code == 0
            assert 'Auto-paginated: Retrieved 50 items in 1 page(s)' in result.output
            
            # Verify API call includes pageSize but NOT maxItems
            call_args = mocks['api_client'].list_asset_files.call_args
            assert call_args[0][2]['pageSize'] == 50
            assert 'maxItems' not in call_args[0][2]
    
    def test_list_max_items_without_auto_paginate_warning(self, cli_runner, file_command_mocks):
        """Test that max-items without auto-paginate shows warning and is ignored."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [{'fileName': 'file.gltf', 'relativePath': '/file.gltf', 'isFolder': False}]
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--max-items', '100'
            ])
            
            assert result.exit_code == 0
            assert 'Warning: --max-items only applies with --auto-paginate' in result.output
            
            # Verify maxItems was NOT passed to API
            call_args = mocks['api_client'].list_asset_files.call_args
            assert 'maxItems' not in call_args[0][2]
    
    def test_list_json_output(self, cli_runner, file_command_mocks):
        """Test file listing with JSON output."""
        with file_command_mocks as mocks:
            api_response = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024
                    }
                ]
            }
            mocks['api_client'].list_asset_files.return_value = api_response
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--json-output'
            ])
            
            assert result.exit_code == 0
            # Should output raw JSON
            output_json = json.loads(result.output.strip())
            assert output_json == api_response

    def test_list_with_asset_version_id(self, cli_runner, file_command_mocks):
        """Test file listing filtered by asset version ID."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024,
                        'isArchived': False
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--asset-version-id', 'ver-123'
            ])

            assert result.exit_code == 0
            assert 'Found 1 file(s):' in result.output

            # Verify API call includes assetVersionId
            expected_params = {'assetVersionId': 'ver-123'}
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )

    def test_list_with_asset_version_id_and_basic(self, cli_runner, file_command_mocks):
        """Test file listing with asset version ID and basic mode."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 512,
                        'isArchived': False
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--asset-version-id', 'ver-123',
                '--basic'
            ])

            assert result.exit_code == 0

            # Verify API call includes both assetVersionId and basic
            expected_params = {'basic': 'true', 'assetVersionId': 'ver-123'}
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )

    def test_list_with_asset_version_id_auto_paginate(self, cli_runner, file_command_mocks):
        """Test file listing with asset version ID and auto-pagination."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {'fileName': f'file{i}.gltf', 'relativePath': f'/file{i}.gltf', 'isFolder': False, 'size': 100}
                    for i in range(50)
                ],
                'NextToken': None
            }

            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--asset-version-id', 'ver-123',
                '--auto-paginate'
            ])

            assert result.exit_code == 0

            # Verify API call includes assetVersionId
            call_args = mocks['api_client'].list_asset_files.call_args
            assert call_args[0][2]['assetVersionId'] == 'ver-123'

    def test_list_with_asset_version_id_json_input(self, cli_runner, file_command_mocks):
        """Test file listing with asset version ID from JSON input."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {
                        'fileName': 'model.gltf',
                        'relativePath': '/model.gltf',
                        'isFolder': False,
                        'size': 1024
                    }
                ]
            }

            json_input = json.dumps({'asset_version_id': 'ver-from-json'})
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--json-input', json_input
            ])

            assert result.exit_code == 0

            # Verify API call includes assetVersionId from JSON input
            expected_params = {'assetVersionId': 'ver-from-json'}
            mocks['api_client'].list_asset_files.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )


class TestFileInfoCommand:
    """Test file info command."""
    
    def test_info_help(self, cli_runner):
        """Test info command help."""
        result = cli_runner.invoke(cli, ['file', 'info', '--help'])
        assert result.exit_code == 0
        assert 'Get detailed information about a specific file' in result.output
        assert '--include-versions' in result.output
        assert '-p, --path' in result.output
    
    def test_info_success(self, cli_runner, file_command_mocks):
        """Test successful file info retrieval."""
        with file_command_mocks as mocks:
            mocks['api_client'].get_file_info.return_value = {
                'fileName': 'model.gltf',
                'relativePath': '/model.gltf',
                'isFolder': False,
                'size': 1024,
                'contentType': 'model/gltf+json',
                'lastModified': '2023-01-01T00:00:00Z',
                'etag': 'd41d8cd98f00b204e9800998ecf8427e',  # pragma: allowlist secret
                'storageClass': 'STANDARD',
                'isArchived': False,
                'primaryType': 'primary',
                'previewFile': '/model.previewFile.png'
            }

            result = cli_runner.invoke(cli, [
                'file', 'info',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/model.gltf'
            ])

            assert result.exit_code == 0
            assert '✓ File information retrieved' in result.output
            assert 'File: model.gltf' in result.output
            assert 'Size: 1024 bytes' in result.output
            assert 'Primary Type: primary' in result.output
            assert 'ETag: d41d8cd98f00b204e9800998ecf8427e' in result.output
            
            # Verify API call
            expected_params = {
                'filePath': '/model.gltf',
                'includeVersions': 'false'
            }
            mocks['api_client'].get_file_info.assert_called_once_with(
                'test-db', 'test-asset', expected_params
            )
    
    def test_info_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test info without setup."""
        with file_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'info',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/model.gltf'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, SetupRequiredError is raised
            assert isinstance(result.exception, Exception)
            assert 'Setup required' in str(result.exception)
    
    def test_info_with_versions(self, cli_runner, file_command_mocks):
        """Test file info with version history."""
        with file_command_mocks as mocks:
            mocks['api_client'].get_file_info.return_value = {
                'fileName': 'model.gltf',
                'relativePath': '/model.gltf',
                'isFolder': False,
                'size': 1024,
                'versions': [
                    {
                        'versionId': 'version-123',
                        'isLatest': True,
                        'lastModified': '2023-01-01T00:00:00Z',
                        'size': 1024,
                        'isArchived': False
                    },
                    {
                        'versionId': 'version-122',
                        'isLatest': False,
                        'lastModified': '2022-12-31T00:00:00Z',
                        'size': 1000,
                        'isArchived': False
                    }
                ]
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'info',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/model.gltf',
                '--include-versions'
            ])
            
            assert result.exit_code == 0
            assert 'Versions (2):' in result.output
            assert 'version-123 - Current' in result.output
            assert 'version-122 - Previous' in result.output

    def test_info_versions_show_change_provenance(self, cli_runner, file_command_mocks):
        """Test file info versions show change provenance fields."""
        with file_command_mocks as mocks:
            mocks['api_client'].get_file_info.return_value = {
                'fileName': 'model.gltf',
                'relativePath': '/model.gltf',
                'isFolder': False,
                'size': 1024,
                'changeSource': 'workflowExecution',
                'changeUserId': 'SYSTEM_USER',
                'changeWorkflowId': 'wf-1',
                'changeWorkflowExecutionId': 'exec-1',
                'versions': [
                    {
                        'versionId': 'v1',
                        'isLatest': True,
                        'lastModified': '2023-01-01T00:00:00Z',
                        'size': 1024,
                        'changeSource': 'workflowExecution',
                        'changeUserId': 'SYSTEM_USER',
                        'changeWorkflowId': 'wf-1',
                        'changeWorkflowExecutionId': 'exec-1'
                    },
                    {
                        'versionId': 'v2',
                        'isLatest': False,
                        'lastModified': '2022-12-31T00:00:00Z',
                        'size': 1000,
                        'changeSource': 'copy',
                        'changeUserId': 'alice',
                        'changeAssetFilePathFrom': '/source/file.gltf',
                        'changeDatabaseIdFrom': 'db-source',
                        'changeAssetIdFrom': 'asset-source',
                        'changeAssetFileVersionFrom': 'srcver-9'
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'info',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/model.gltf',
                '--include-versions'
            ])

            assert result.exit_code == 0
            # Once for the file's current version, once for the matching version row.
            assert result.output.count('Change Workflow: wf-1') == 2
            assert result.output.count('Change Execution: exec-1') == 2
            assert 'Change Source: workflowExecution' in result.output
            assert 'Changed By: SYSTEM' in result.output
            assert 'Change Source: copy' in result.output
            assert 'Changed By: alice' in result.output
            # The path already starts with "/", so only the asset id is followed by a separator.
            assert 'Changed From: db-source/asset-source/source/file.gltf' in result.output
            assert 'Changed From Version: srcver-9' in result.output

    @pytest.mark.parametrize('path, expected', [
        ('/source/file.gltf', 'db-source/asset-source/source/file.gltf'),
        # A path that really starts with an empty segment keeps it: only the separator
        # that the join adds is removed, so "///x" is never printed and "//x" is not lost.
        ('//x', 'db-source/asset-source//x'),
        # A path with no leading separator is joined as it is.
        ('source/file.gltf', 'db-source/asset-source/source/file.gltf'),
    ])
    def test_info_changed_from_joins_path_once(
        self, path, expected, cli_runner, file_command_mocks
    ):
        """Test file info prints the Changed From path with a single join separator."""
        with file_command_mocks as mocks:
            mocks['api_client'].get_file_info.return_value = {
                'fileName': 'model.gltf',
                'relativePath': '/model.gltf',
                'isFolder': False,
                'size': 1024,
                'versions': [
                    {
                        'versionId': 'v2',
                        'isLatest': True,
                        'lastModified': '2022-12-31T00:00:00Z',
                        'size': 1000,
                        'changeSource': 'copy',
                        'changeUserId': 'alice',
                        'changeAssetFilePathFrom': path,
                        'changeDatabaseIdFrom': 'db-source',
                        'changeAssetIdFrom': 'asset-source',
                        'changeAssetFileVersionFrom': 'srcver-9'
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'info',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/model.gltf',
                '--include-versions'
            ])

            assert result.exit_code == 0
            assert f'Changed From: {expected}' in result.output

    def test_info_shows_relocation_mark(self, cli_runner, file_command_mocks):
        """Test file info prints the relocation mark next to the original change source."""
        with file_command_mocks as mocks:
            mocks['api_client'].get_file_info.return_value = {
                'fileName': 'model.gltf',
                'relativePath': '/model.gltf',
                'isFolder': False,
                'size': 1024,
                'changeSource': 'direct',
                'relocatedBy': 'fileRelocate',
                'versions': [
                    {
                        'versionId': 'v2',
                        'isLatest': True,
                        'lastModified': '2023-01-01T00:00:00Z',
                        'size': 1024,
                        'changeSource': 'direct',
                        'relocatedBy': 'fileRelocate'
                    },
                    {
                        'versionId': 'v1',
                        'isLatest': False,
                        'lastModified': '2022-12-31T00:00:00Z',
                        'size': 1000,
                        'changeSource': 'upload',
                        'changeUserId': 'alice'
                    }
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'info',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/model.gltf',
                '--include-versions'
            ])

            assert result.exit_code == 0
            assert 'Change Source: direct' in result.output
            # Once for the file's current version, once for the moved version row.
            assert result.output.count('Relocated By: fileRelocate') == 2
            assert 'Change Source: upload' in result.output

    def test_info_prints_the_source_of_every_version_and_delete_marker(self, cli_runner, file_command_mocks):
        """Test file info prints a change source for an archived file, its marker and each version (#2151)."""
        with file_command_mocks as mocks:
            mocks['api_client'].get_file_info.return_value = {
                'fileName': 'scan.e57',
                'relativePath': '/scan.e57',
                'isFolder': False,
                'isArchived': True,
                'changeSource': 'direct',
                'versions': [
                    {'versionId': 'dm1', 'isLatest': True, 'isArchived': True, 'lastModified': '2026-11-30T10:03:00Z',
                     'size': 0, 'changeSource': 'direct'},
                    {'versionId': 'v2', 'isLatest': False, 'lastModified': '2026-11-30T10:02:00Z', 'size': 20,
                     'changeSource': 'direct'},
                    {'versionId': 'v1', 'isLatest': False, 'lastModified': '2026-11-30T10:01:00Z', 'size': 10,
                     'changeSource': 'upload', 'changeUserId': 'alice'},
                ]
            }

            result = cli_runner.invoke(cli, [
                'file', 'info', '-d', 'test-db', '-a', 'test-asset', '-p', '/scan.e57', '--include-versions'
            ])

            assert result.exit_code == 0
            # The file's current version (its marker), the marker's row and the direct overwrite
            assert result.output.count('Change Source: direct') == 3
            assert 'Change Source: upload' in result.output

    def test_list_prints_direct_for_a_direct_write_and_an_archived_file(self, cli_runner, file_command_mocks):
        """Test file list prints the direct change source of a direct write and of a direct delete (#2151)."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': [
                    {'fileName': 'a.bin', 'relativePath': '/a.bin', 'isFolder': False, 'size': 3,
                     'isArchived': False, 'changeSource': 'direct'},
                    {'fileName': 'b.bin', 'relativePath': '/b.bin', 'isFolder': False, 'size': 3,
                     'isArchived': True, 'changeSource': 'direct'},
                ]
            }

            result = cli_runner.invoke(cli, ['file', 'list', '-d', 'test-db', '-a', 'test-asset',
                                             '--include-archived'])

            assert result.exit_code == 0
            assert '/a.bin (3 bytes) [direct]' in result.output
            assert '/b.bin (3 bytes) [direct] (archived)' in result.output


class TestFileOperationCommands:
    """Test file operation commands (move, copy, archive, delete, etc.)."""
    
    def test_move_help(self, cli_runner):
        """Test move command help."""
        result = cli_runner.invoke(cli, ['file', 'move', '--help'])
        assert result.exit_code == 0
        assert 'Move a file within an asset' in result.output
        assert '--source' in result.output
        assert '--dest' in result.output
    
    def test_move_success(self, cli_runner, file_command_mocks):
        """Test successful file move."""
        with file_command_mocks as mocks:
            mocks['api_client'].move_file.return_value = {
                'success': True,
                'message': 'File moved successfully',
                'affectedFiles': ['/old/path.gltf', '/new/path.gltf']
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'move',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--source', '/old/path.gltf',
                '--dest', '/new/path.gltf'
            ])
            
            assert result.exit_code == 0
            assert '✓ File moved successfully!' in result.output
            assert 'From: /old/path.gltf' in result.output
            assert 'To: /new/path.gltf' in result.output
    
    def test_copy_help(self, cli_runner):
        """Test copy command help."""
        result = cli_runner.invoke(cli, ['file', 'copy', '--help'])
        assert result.exit_code == 0
        assert 'Copy a file within an asset' in result.output
        assert '--dest-asset' in result.output
        assert '--dest-database' in result.output

    def test_copy_cross_asset(self, cli_runner, file_command_mocks):
        """Test successful cross-asset file copy."""
        with file_command_mocks as mocks:
            mocks['api_client'].copy_file.return_value = {
                'success': True,
                'message': 'File copied successfully',
                'affectedFiles': ['/file.gltf', '/file.previewFile.png']
            }

            result = cli_runner.invoke(cli, [
                'file', 'copy',
                '-d', 'test-db',
                '-a', 'source-asset',
                '--source', '/file.gltf',
                '--dest', '/file.gltf',
                '--dest-asset', 'dest-asset'
            ])

            assert result.exit_code == 0
            assert '✓ File copied successfully!' in result.output
            assert 'Destination Asset: dest-asset' in result.output
            assert 'Additional files copied: 1' in result.output

            # Verify destinationDatabaseId is NOT in the request body
            call_args = mocks['api_client'].copy_file.call_args
            copy_data = call_args[0][2]
            assert 'destinationDatabaseId' not in copy_data

    def test_copy_cross_database(self, cli_runner, file_command_mocks):
        """Test successful cross-database file copy."""
        with file_command_mocks as mocks:
            mocks['api_client'].copy_file.return_value = {
                'success': True,
                'message': 'File copied successfully',
                'affectedFiles': ['/file.gltf']
            }

            result = cli_runner.invoke(cli, [
                'file', 'copy',
                '-d', 'source-db',
                '-a', 'source-asset',
                '--source', '/file.gltf',
                '--dest', '/file.gltf',
                '--dest-asset', 'dest-asset',
                '--dest-database', 'dest-db'
            ])

            assert result.exit_code == 0
            assert '✓ File copied successfully!' in result.output
            assert 'Destination Asset: dest-asset' in result.output
            assert 'Destination Database: dest-db' in result.output

            # Verify the API was called with destinationDatabaseId in request body
            call_args = mocks['api_client'].copy_file.call_args
            copy_data = call_args[0][2]
            assert copy_data['destinationDatabaseId'] == 'dest-db'
            assert copy_data['destinationAssetId'] == 'dest-asset'
            assert copy_data['sourcePath'] == '/file.gltf'
            assert copy_data['destinationPath'] == '/file.gltf'

    def test_copy_without_dest_database_backward_compat(self, cli_runner, file_command_mocks):
        """Test that copy without --dest-database does not include destinationDatabaseId (backward compatibility)."""
        with file_command_mocks as mocks:
            mocks['api_client'].copy_file.return_value = {
                'success': True,
                'message': 'File copied successfully',
                'affectedFiles': ['/file.gltf']
            }

            result = cli_runner.invoke(cli, [
                'file', 'copy',
                '-d', 'my-db',
                '-a', 'my-asset',
                '--source', '/file.gltf',
                '--dest', '/copy.gltf'
            ])

            assert result.exit_code == 0

            # Verify destinationDatabaseId is NOT in the request body
            call_args = mocks['api_client'].copy_file.call_args
            copy_data = call_args[0][2]
            assert 'destinationDatabaseId' not in copy_data
            assert 'destinationAssetId' not in copy_data
            assert copy_data['sourcePath'] == '/file.gltf'
            assert copy_data['destinationPath'] == '/copy.gltf'

    def test_copy_cross_database_json_output(self, cli_runner, file_command_mocks):
        """Test cross-database copy with JSON output."""
        with file_command_mocks as mocks:
            api_response = {
                'success': True,
                'message': 'File copied successfully',
                'affectedFiles': ['/file.gltf']
            }
            mocks['api_client'].copy_file.return_value = api_response

            result = cli_runner.invoke(cli, [
                'file', 'copy',
                '-d', 'source-db',
                '-a', 'source-asset',
                '--source', '/file.gltf',
                '--dest', '/file.gltf',
                '--dest-asset', 'dest-asset',
                '--dest-database', 'dest-db',
                '--json-output'
            ])

            assert result.exit_code == 0
            output_json = json.loads(result.output.strip())
            assert output_json['success'] is True
    
    def test_archive_help(self, cli_runner):
        """Test archive command help."""
        result = cli_runner.invoke(cli, ['file', 'archive', '--help'])
        assert result.exit_code == 0
        assert 'Archive a file or every file in a folder (soft delete)' in result.output
        assert '--prefix' in result.output
        assert 'Treat the path as a folder' in result.output
    
    def test_archive_prefix(self, cli_runner, file_command_mocks):
        """Test archiving files under a prefix."""
        with file_command_mocks as mocks:
            mocks['api_client'].archive_file.return_value = {
                'success': True,
                'message': 'Files archived successfully',
                'affectedFiles': ['/folder/file1.gltf', '/folder/file2.obj']
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'archive',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/folder/',
                '--prefix'
            ])
            
            assert result.exit_code == 0
            assert '✓ File(s) archived successfully!' in result.output
            assert 'Operation: Archive all files under prefix' in result.output
            assert 'Files archived: 2' in result.output
    
    def test_delete_help(self, cli_runner):
        """Test delete command help."""
        result = cli_runner.invoke(cli, ['file', 'delete', '--help'])
        assert result.exit_code == 0
        assert 'Permanently delete a file or every file in a folder' in result.output
        assert '--confirm' in result.output
        assert 'Treat the path as a folder' in result.output
    
    def test_delete_requires_confirmation(self, cli_runner, file_command_mocks):
        """Test that delete requires confirmation."""
        with file_command_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'delete',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf'
            ])
            
            assert result.exit_code == 1
            assert 'Permanent deletion requires confirmation' in result.output
    
    def test_delete_success(self, cli_runner, file_command_mocks):
        """Test successful file deletion."""
        with file_command_mocks as mocks:
            mocks['api_client'].delete_file.return_value = {
                'success': True,
                'message': 'File deleted successfully',
                'affectedFiles': ['/file.gltf']
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'delete',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '--confirm'
            ])
            
            assert result.exit_code == 0
            assert '✓ File(s) deleted permanently!' in result.output
            assert 'Files deleted: 1' in result.output


class TestFileVersionCommands:
    """Test file version management commands."""
    
    def test_revert_help(self, cli_runner):
        """Test revert command help."""
        result = cli_runner.invoke(cli, ['file', 'revert', '--help'])
        assert result.exit_code == 0
        assert 'Revert a file to a previous version' in result.output
        assert '-v, --version' in result.output
    
    def test_revert_success(self, cli_runner, file_command_mocks):
        """Test successful file revert."""
        with file_command_mocks as mocks:
            mocks['api_client'].revert_file_version.return_value = {
                'success': True,
                'message': 'File reverted successfully',
                'filePath': '/file.gltf',
                'revertedFromVersionId': 'version-123',
                'newVersionId': 'version-456'
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'revert',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '-v', 'version-123'
            ])
            
            assert result.exit_code == 0
            assert '✓ File reverted successfully!' in result.output
            assert 'Reverted from version: version-123' in result.output
            assert 'New version ID: version-456' in result.output
    
    def test_revert_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test revert without setup."""
        with file_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'revert',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '-v', 'version-123'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, SetupRequiredError is raised
            assert isinstance(result.exception, Exception)
            assert 'Setup required' in str(result.exception)


class TestFilePrimaryTypeCommands:
    """Test file primary type management commands."""
    
    def test_set_primary_help(self, cli_runner):
        """Test set-primary command help."""
        result = cli_runner.invoke(cli, ['file', 'set-primary', '--help'])
        assert result.exit_code == 0
        assert 'Set or remove primary type metadata for a file' in result.output
        assert '--type' in result.output
        assert '--type-other' in result.output
    
    def test_set_primary_success(self, cli_runner, file_command_mocks):
        """Test successful primary type setting."""
        with file_command_mocks as mocks:
            mocks['api_client'].set_primary_file.return_value = {
                'success': True,
                'message': 'Primary type set successfully',
                'filePath': '/file.gltf',
                'primaryType': 'primary'
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'set-primary',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '--type', 'primary'
            ])
            
            assert result.exit_code == 0
            assert '✓ Primary type set successfully!' in result.output
            assert 'Type: primary' in result.output
    
    def test_set_primary_other_type(self, cli_runner, file_command_mocks):
        """Test setting custom primary type."""
        with file_command_mocks as mocks:
            mocks['api_client'].set_primary_file.return_value = {
                'success': True,
                'message': 'Primary type set successfully',
                'filePath': '/file.gltf',
                'primaryType': 'custom-type'
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'set-primary',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '--type', 'other',
                '--type-other', 'custom-type'
            ])
            
            assert result.exit_code == 0
            assert '✓ Primary type set successfully!' in result.output
            assert 'Type: custom-type' in result.output
    
    def test_set_primary_other_requires_type_other(self, cli_runner, file_command_mocks):
        """Test that 'other' type requires --type-other."""
        with file_command_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'set-primary',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '--type', 'other'
            ])
            
            assert result.exit_code == 1
            assert 'Custom type is required when using --type other' in result.output
    
    def test_set_primary_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test set-primary without setup."""
        with file_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'set-primary',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf',
                '--type', 'primary'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, SetupRequiredError is raised
            assert isinstance(result.exception, Exception)
            assert 'Setup required' in str(result.exception)


class TestFilePreviewCommands:
    """Test file preview management commands."""
    
    def test_delete_preview_help(self, cli_runner):
        """Test delete-preview command help."""
        result = cli_runner.invoke(cli, ['file', 'delete-preview', '--help'])
        assert result.exit_code == 0
        assert 'Delete the asset preview file' in result.output
        assert '-d, --database' in result.output
        assert '-a, --asset' in result.output
    
    def test_delete_preview_success(self, cli_runner, file_command_mocks):
        """Test successful asset preview deletion."""
        with file_command_mocks as mocks:
            mocks['api_client'].delete_asset_preview.return_value = {
                'success': True,
                'message': 'Asset preview deleted successfully',
                'assetId': 'test-asset'
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'delete-preview',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 0
            assert '✓ Asset preview deleted successfully!' in result.output
            assert 'Asset: test-asset' in result.output
    
    def test_delete_preview_no_setup(self, cli_runner, file_no_setup_mocks):
        """Test delete-preview without setup."""
        with file_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                'file', 'delete-preview',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, SetupRequiredError is raised
            assert isinstance(result.exception, Exception)
            assert 'Setup required' in str(result.exception)
    
    def test_delete_auxiliary_help(self, cli_runner):
        """Test delete-auxiliary command help."""
        result = cli_runner.invoke(cli, ['file', 'delete-auxiliary', '--help'])
        assert result.exit_code == 0
        assert 'Delete auxiliary preview asset files' in result.output
        assert '-p, --path' in result.output
    
    def test_delete_auxiliary_success(self, cli_runner, file_command_mocks):
        """Test successful auxiliary files deletion."""
        with file_command_mocks as mocks:
            mocks['api_client'].delete_auxiliary_preview_files.return_value = {
                'success': True,
                'message': 'Auxiliary files deleted successfully',
                'filePath': '/file.gltf',
                'deletedCount': 3
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'delete-auxiliary',
                '-d', 'test-db',
                '-a', 'test-asset',
                '-p', '/file.gltf'
            ])
            
            assert result.exit_code == 0
            assert '✓ Auxiliary preview files deleted successfully!' in result.output
            assert 'Files deleted: 3' in result.output


class TestFileCommandsIntegration:
    """Test integration scenarios for file commands."""
    
    def test_authentication_error_handling(self, cli_runner, file_command_mocks):
        """Test authentication error handling."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.side_effect = AuthenticationError("Authentication failed")
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, AuthenticationError is raised
            assert isinstance(result.exception, Exception)
            assert 'Authentication failed' in str(result.exception)
    
    def test_api_error_handling(self, cli_runner, file_command_mocks):
        """Test general API error handling."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.side_effect = APIError("API request failed")
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 1
            # With new global exception handling, APIError is raised
            assert isinstance(result.exception, Exception)
            assert 'API request failed' in str(result.exception)
    
    def test_asset_not_found_error_handling(self, cli_runner, file_command_mocks):
        """Test asset not found error handling."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.side_effect = AssetNotFoundError(
                "Asset 'nonexistent' not found in database 'test-db'"
            )
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'nonexistent'
            ])
            
            assert result.exit_code == 1
            assert 'Asset \'nonexistent\' not found' in result.output


class TestFileJSONInputHandling:
    """Test JSON input handling functionality."""
    
    def test_parse_json_string_success(self, cli_runner, file_command_mocks):
        """Test parsing JSON string input."""
        with file_command_mocks as mocks:
            mocks['api_client'].create_folder.return_value = {
                'message': 'Folder created successfully',
                'relativeKey': '/models/'
            }
            
            json_input = json.dumps({
                'database_id': 'test-db',
                'asset_id': 'test-asset',
                'folder_path': '/models/'
            })
            
            # JSON input still requires CLI parameters due to Click's required validation
            result = cli_runner.invoke(cli, [
                'file', 'create-folder',
                '-d', 'test-db',  # Required by Click
                '-a', 'test-asset',  # Required by Click
                '-p', '/models/',  # Required by Click
                '--json-input', json_input
            ])
            
            assert result.exit_code == 0
            assert '✓ Folder created successfully!' in result.output
    
    def test_parse_json_file_input(self, cli_runner, file_command_mocks):
        """Test parsing JSON from file."""
        with file_command_mocks as mocks:
            mocks['api_client'].create_folder.return_value = {
                'message': 'Folder created successfully',
                'relativeKey': '/models/'
            }
            
            json_data = {
                'database_id': 'test-db',
                'asset_id': 'test-asset',
                'folder_path': '/models/'
            }
            
            with patch('builtins.open', mock_open(read_data=json.dumps(json_data))), \
                 patch('pathlib.Path.exists', return_value=True):
                
                # JSON input still requires CLI parameters due to Click's required validation
                result = cli_runner.invoke(cli, [
                    'file', 'create-folder',
                    '-d', 'test-db',  # Required by Click
                    '-a', 'test-asset',  # Required by Click
                    '-p', '/models/',  # Required by Click
                    '--json-input', '@test.json'
                ])
                
                assert result.exit_code == 0
                assert '✓ Folder created successfully!' in result.output
    
    def test_invalid_json_input(self, cli_runner, file_command_mocks):
        """Test error with invalid JSON input."""
        with file_command_mocks as mocks:
            # JSON input still requires CLI parameters due to Click's required validation
            result = cli_runner.invoke(cli, [
                'file', 'create-folder',
                '-d', 'test-db',  # Required by Click
                '-a', 'test-asset',  # Required by Click
                '-p', '/models/',  # Required by Click
                '--json-input', '{"invalid": json}'
            ])
            
            assert result.exit_code == 1
            # JSON parsing errors cause SystemExit via ClickException
            assert isinstance(result.exception, SystemExit)
            # Check the output for the error message
            assert 'Invalid JSON input' in result.output
    
    def test_json_file_not_found(self, cli_runner, file_command_mocks):
        """Test error when JSON input file doesn't exist."""
        with file_command_mocks as mocks:
            with patch('pathlib.Path.exists', return_value=False):
                # JSON input still requires CLI parameters due to Click's required validation
                result = cli_runner.invoke(cli, [
                    'file', 'create-folder',
                    '-d', 'test-db',  # Required by Click
                    '-a', 'test-asset',  # Required by Click
                    '-p', '/models/',  # Required by Click
                    '--json-input', '@nonexistent.json'
                ])
                
                assert result.exit_code == 1
                # File not found errors cause SystemExit via ClickException
                assert isinstance(result.exception, SystemExit)
                # Check the output for the error message
                assert 'JSON input file not found' in result.output


class TestFileCommandsEdgeCases:
    """Test edge cases for file commands."""
    
    def test_empty_file_list(self, cli_runner, file_command_mocks):
        """Test file listing with no files."""
        with file_command_mocks as mocks:
            mocks['api_client'].list_asset_files.return_value = {
                'items': []
            }
            
            result = cli_runner.invoke(cli, [
                'file', 'list',
                '-d', 'test-db',
                '-a', 'test-asset'
            ])
            
            assert result.exit_code == 0
            assert 'No files found.' in result.output
    
    def test_file_operation_with_invalid_path(self, cli_runner, file_command_mocks):
        """Test file operation with invalid path."""
        with file_command_mocks as mocks:
            mocks['api_client'].move_file.side_effect = InvalidPathError("Invalid file path")
            
            result = cli_runner.invoke(cli, [
                'file', 'move',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--source', '/invalid/path',
                '--dest', '/new/path'
            ])
            
            assert result.exit_code == 1
            # InvalidPathError is a business logic exception, handled by command
            assert 'Invalid file path' in result.output
    
    def test_file_already_exists_error(self, cli_runner, file_command_mocks):
        """Test file operation when file already exists."""
        with file_command_mocks as mocks:
            mocks['api_client'].copy_file.side_effect = FileAlreadyExistsError("File already exists")
            
            result = cli_runner.invoke(cli, [
                'file', 'copy',
                '-d', 'test-db',
                '-a', 'test-asset',
                '--source', '/file.gltf',
                '--dest', '/existing.gltf'
            ])
            
            assert result.exit_code == 1
            # FileAlreadyExistsError is a business logic exception, handled by command
            assert 'File already exists' in result.output


if __name__ == '__main__':
    pytest.main([__file__])