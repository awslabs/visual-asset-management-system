"""Tests for DownloadManager file writing behavior."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from vamscli.constants import MAX_DOWNLOAD_KEYS_PER_REQUEST
from vamscli.utils.download_manager import (
    DownloadFileInfo, DownloadManager, DownloadProgress, StreamingDownloadProgress, parse_remote_timestamp,
    generate_presigned_urls, temp_download_path, file_name_length
)
from vamscli.utils.exceptions import APIError, DownloadError


class FakeStreamResponse:
    """Minimal aiohttp response stand-in for _download_single_file."""

    def __init__(self, status=200, chunks=None, content_length=None, body='error body'):
        self.status = status
        self._body = body
        self.headers = {}
        if content_length is not None:
            self.headers['Content-Length'] = str(content_length)
        self.content = MagicMock()
        self.content.iter_chunked = self._iter_chunked
        self._chunks = chunks or []

    def _iter_chunked(self, size):
        async def _gen():
            for chunk in self._chunks:
                yield chunk
        return _gen()

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return False


def make_manager(response):
    manager = DownloadManager(api_client=None)
    manager.session = MagicMock()
    manager.session.get = MagicMock(return_value=response)
    return manager


def run_download(manager, file_info):
    progress = DownloadProgress([file_info])
    return asyncio.run(manager._download_single_file(file_info, progress))


class TestParseRemoteTimestamp:
    def test_parses_iso_with_offset(self):
        assert parse_remote_timestamp('2026-01-01T00:00:00+00:00') == 1767225600.0

    def test_parses_z_suffix(self):
        assert parse_remote_timestamp('2026-01-01T00:00:00Z') == 1767225600.0

    def test_none_and_invalid(self):
        assert parse_remote_timestamp(None) is None
        assert parse_remote_timestamp('') is None
        assert parse_remote_timestamp('not-a-date') is None


class TestDownloadSingleFile:
    def test_writes_file_and_sets_mtime(self, tmp_path):
        target = tmp_path / 'sub' / 'file.txt'
        mtime = 1767225600.0
        file_info = DownloadFileInfo(
            relative_key='/file.txt', local_path=target,
            download_url='https://example.com/x', file_size=9,
            last_modified=mtime
        )
        manager = make_manager(FakeStreamResponse(chunks=[b'chunk', b'data'], content_length=9))

        result = run_download(manager, file_info)

        assert result['size'] == 9
        assert target.read_bytes() == b'chunkdata'
        assert abs(target.stat().st_mtime - mtime) < 1

    def test_no_mtime_leaves_write_time(self, tmp_path):
        target = tmp_path / 'file.txt'
        file_info = DownloadFileInfo(
            relative_key='/file.txt', local_path=target,
            download_url='https://example.com/x', file_size=4
        )
        manager = make_manager(FakeStreamResponse(chunks=[b'data'], content_length=4))
        run_download(manager, file_info)
        assert target.exists()

    def test_size_mismatch_raises_and_cleans_up(self, tmp_path):
        target = tmp_path / 'file.txt'
        file_info = DownloadFileInfo(
            relative_key='/file.txt', local_path=target,
            download_url='https://example.com/x', file_size=100
        )
        manager = make_manager(FakeStreamResponse(chunks=[b'short'], content_length=100))

        with pytest.raises(DownloadError, match='Size mismatch'):
            run_download(manager, file_info)

        assert not target.exists()
        assert not (tmp_path / 'file.txt.vamsdownload').exists()

    def test_failed_download_does_not_touch_existing_file(self, tmp_path):
        target = tmp_path / 'file.txt'
        target.write_text('original content')
        file_info = DownloadFileInfo(
            relative_key='/file.txt', local_path=target,
            download_url='https://example.com/x'
        )
        manager = make_manager(FakeStreamResponse(status=500))

        with pytest.raises(DownloadError):
            run_download(manager, file_info)

        assert target.read_text() == 'original content'
        assert not (tmp_path / 'file.txt.vamsdownload').exists()

    def test_falls_back_to_file_info_size_without_content_length(self, tmp_path):
        target = tmp_path / 'file.txt'
        file_info = DownloadFileInfo(
            relative_key='/file.txt', local_path=target,
            download_url='https://example.com/x', file_size=4
        )
        manager = make_manager(FakeStreamResponse(chunks=[b'data']))
        result = run_download(manager, file_info)
        assert result['size'] == 4
        assert target.read_bytes() == b'data'

    def test_no_expected_size_accepts_any_length(self, tmp_path):
        target = tmp_path / 'file.txt'
        file_info = DownloadFileInfo(
            relative_key='/file.txt', local_path=target,
            download_url='https://example.com/x'
        )
        manager = make_manager(FakeStreamResponse(chunks=[b'whatever']))
        result = run_download(manager, file_info)
        assert result['size'] == 8


# Made-up values only: none of these is a real key, signature or session value.
MADE_UP_SESSION_VALUE = "MADEUPSESSIONVALUE0123456789"
MADE_UP_SIGNATURE = "madeupsignature0123456789abcdef"
MADE_UP_KEY_ID = "FAKEKEYIDNOTREAL"
MADE_UP_URL = (
    "https://bucket.example.invalid/db/asset/file.txt?X-Amz-Algorithm=AWS4-HMAC-SHA256"
    f"&X-Amz-Credential={MADE_UP_KEY_ID}%2F20261220%2Fus-east-1%2Fs3%2Faws4_request"
    f"&X-Amz-Security-Token={MADE_UP_SESSION_VALUE}&X-Amz-Signature={MADE_UP_SIGNATURE}"
)
EXPIRED_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?><Error><Code>ExpiredToken</Code>'
    '<Message>The provided token has expired.</Message>'
    f'<Token-0>{MADE_UP_SESSION_VALUE}</Token-0><RequestId>EXAMPLE0REQUEST1</RequestId></Error>'
)
SIGNATURE_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?><Error><Code>SignatureDoesNotMatch</Code>'
    f'<AWSAccessKeyId>{MADE_UP_KEY_ID}</AWSAccessKeyId><StringToSign>AWS4-HMAC-SHA256</StringToSign>'
    f'<SignatureProvided>{MADE_UP_SIGNATURE}</SignatureProvided><CanonicalRequest>GET /db/asset/file.txt '
    f'X-Amz-Security-Token={MADE_UP_SESSION_VALUE}&amp;X-Amz-Signature={MADE_UP_SIGNATURE}</CanonicalRequest>'
    '<RequestId>EXAMPLE0REQUEST2</RequestId></Error>'
)
NOT_IN_ANY_REASON = (MADE_UP_SESSION_VALUE, MADE_UP_SIGNATURE, MADE_UP_KEY_ID, "X-Amz-", "Token-0",
                     "CanonicalRequest", "<Error>", "?")


def _assert_reason_is_clean(text):
    for part in NOT_IN_ANY_REASON:
        assert part not in text, text


class TestRefusedDownloadReason:
    """A refused or failed download is reported by its status, its Amazon S3 error code and its file,
    never by the S3 error response or the presigned URL."""

    def _file_info(self, tmp_path, name='file.txt'):
        return DownloadFileInfo(relative_key=f'/{name}', local_path=tmp_path / name,
                                download_url=MADE_UP_URL)

    @pytest.mark.parametrize("status, body, code", [
        (400, EXPIRED_BODY, "ExpiredToken"),
        (403, SIGNATURE_BODY, "SignatureDoesNotMatch"),
    ])
    def test_the_s3_error_response_is_reduced_to_status_and_code(self, tmp_path, status, body, code):
        manager = make_manager(FakeStreamResponse(status=status, body=body))

        with pytest.raises(DownloadError) as raised:
            run_download(manager, self._file_info(tmp_path))

        assert str(raised.value) == f"Download of /file.txt failed: Amazon S3 answered HTTP {status} ({code})"
        _assert_reason_is_clean(str(raised.value))

    def test_a_body_with_no_code_gives_the_status_alone(self, tmp_path):
        manager = make_manager(FakeStreamResponse(status=500, body='<html>internal error</html>'))

        with pytest.raises(DownloadError) as raised:
            run_download(manager, self._file_info(tmp_path))

        assert str(raised.value) == "Download of /file.txt failed: Amazon S3 answered HTTP 500"

    def test_the_debug_log_keeps_code_and_request_id_only(self, tmp_path):
        manager = make_manager(FakeStreamResponse(status=403, body=SIGNATURE_BODY))

        with patch("vamscli.utils.download_manager.log_debug") as log_debug:
            with pytest.raises(DownloadError):
                run_download(manager, self._file_info(tmp_path))

        logged = " ".join(str(c.args[0]) for c in log_debug.call_args_list)
        assert "HTTP 403 (SignatureDoesNotMatch)" in logged and "EXAMPLE0REQUEST2" in logged
        _assert_reason_is_clean(logged)

    def test_failed_downloads_carry_the_short_reason(self, tmp_path):
        manager = make_manager(FakeStreamResponse(status=400, body=EXPIRED_BODY))
        manager.max_retries = 0
        file_info = self._file_info(tmp_path)

        result = asyncio.run(manager.download_files([file_info]))

        assert result["failed_downloads"] == [{
            "relative_key": "/file.txt", "local_path": str(file_info.local_path),
            "error": "Download of /file.txt failed: Amazon S3 answered HTTP 400 (ExpiredToken)"}]

    def test_a_connection_error_naming_the_url_keeps_no_query_string(self, tmp_path):
        manager = DownloadManager(api_client=None, max_retries=0)
        manager.session = MagicMock()
        manager.session.get = MagicMock(side_effect=aiohttp.ConnectionTimeoutError(
            f"Connection timeout to host {MADE_UP_URL}"))
        file_info = self._file_info(tmp_path)

        result = asyncio.run(manager.download_files([file_info]))

        reason = result["failed_downloads"][0]["error"]
        assert reason == "Connection timeout to host https://bucket.example.invalid/db/asset/file.txt"
        _assert_reason_is_clean(reason)

    def test_a_timeout_with_no_text_is_named_by_its_class(self, tmp_path):
        manager = DownloadManager(api_client=None, max_retries=0)
        manager.session = MagicMock()
        manager.session.get = MagicMock(side_effect=asyncio.TimeoutError())

        result = asyncio.run(manager.download_files([self._file_info(tmp_path)]))

        assert result["failed_downloads"][0]["error"] == "TimeoutError"

    @pytest.mark.parametrize("raised, reason", [
        (aiohttp.ConnectionTimeoutError(f"Connection timeout to host {MADE_UP_URL}"),
         "Connection timeout to host https://bucket.example.invalid/db/asset/file.txt"),
        (asyncio.TimeoutError(), "TimeoutError"),
    ], ids=["url-in-text", "no-text"])
    def test_the_streamed_download_reports_the_same_reason(self, tmp_path, raised, reason):
        """`assets download` and `sync file pull` take the streamed path; its final failure gives the
        same reason as `download_files`."""
        manager = DownloadManager(api_client=None, max_retries=0)
        manager.session = MagicMock()
        manager.session.get = MagicMock(side_effect=raised)
        file_info = self._file_info(tmp_path)

        async def _run():
            queue: asyncio.Queue = asyncio.Queue()
            await queue.put(file_info)
            await queue.put(None)
            return await manager.download_files_streamed(queue, StreamingDownloadProgress())

        result = asyncio.run(_run())

        _assert_reason_is_clean(result["failed_downloads"][0]["error"])
        assert result["failed_downloads"] == [{
            "relative_key": "/file.txt", "local_path": str(file_info.local_path), "error": reason}]


class TestGeneratePresignedUrls:
    def _bulk_response(self, keys, fail_keys=()):
        return {
            'downloadUrl': 'https://example.com/first',
            'files': [
                {'key': k, 'downloadUrl': None if k in fail_keys else f'https://example.com{k}',
                 'versionId': 'v1', 'success': k not in fail_keys,
                 'error': 'File not found in S3' if k in fail_keys else None}
                for k in keys
            ]
        }

    def test_bulk_urls_returned_per_key(self):
        api = MagicMock()
        api.download_asset_files_bulk.return_value = self._bulk_response(['/a.txt', '/b.txt'])

        result = generate_presigned_urls(api, 'db1', 'asset1', ['/a.txt', '/b.txt'])

        assert result['/a.txt']['downloadUrl'] == 'https://example.com/a.txt'
        assert result['/b.txt']['versionId'] == 'v1'
        api.download_asset_files_bulk.assert_called_once()
        api.download_asset_file.assert_not_called()

    def test_failed_keys_carry_error(self):
        api = MagicMock()
        api.download_asset_files_bulk.return_value = self._bulk_response(
            ['/good.txt', '/bad.txt'], fail_keys={'/bad.txt'})

        result = generate_presigned_urls(api, 'db1', 'asset1', ['/good.txt', '/bad.txt'])

        assert 'downloadUrl' in result['/good.txt']
        assert result['/bad.txt'] == {'error': 'File not found in S3'}

    def test_chunks_at_backend_limit(self):
        api = MagicMock()
        keys = [f'/f{i}.txt' for i in range(MAX_DOWNLOAD_KEYS_PER_REQUEST + 10)]
        api.download_asset_files_bulk.side_effect = lambda db, a, chunk, **kw: \
            self._bulk_response(chunk)

        result = generate_presigned_urls(api, 'db1', 'asset1', keys)

        assert api.download_asset_files_bulk.call_count == 2
        first_chunk = api.download_asset_files_bulk.call_args_list[0].args[2]
        second_chunk = api.download_asset_files_bulk.call_args_list[1].args[2]
        assert len(first_chunk) == MAX_DOWNLOAD_KEYS_PER_REQUEST
        assert len(second_chunk) == 10
        assert len(result) == len(keys)

    def test_bulk_request_failure_marks_chunk_failed(self):
        # Request-level failure marks every key of that chunk failed
        api = MagicMock()
        api.download_asset_files_bulk.side_effect = APIError('Invalid download request')

        result = generate_presigned_urls(api, 'db1', 'asset1', ['/a.txt', '/b.txt'])

        assert 'error' in result['/a.txt']
        assert 'error' in result['/b.txt']
        api.download_asset_file.assert_not_called()

    def test_keys_missing_from_response_marked_failed(self):
        # A response that omits a requested key still yields an entry for it
        api = MagicMock()
        api.download_asset_files_bulk.return_value = self._bulk_response(['/a.txt'])

        result = generate_presigned_urls(api, 'db1', 'asset1', ['/a.txt', '/b.txt'])

        assert 'downloadUrl' in result['/a.txt']
        assert result['/b.txt'] == {'error': 'URL generation failed'}

    def test_empty_keys_returns_empty(self):
        api = MagicMock()
        assert generate_presigned_urls(api, 'db1', 'asset1', []) == {}
        api.download_asset_files_bulk.assert_not_called()

    def test_asset_version_params_forwarded(self):
        api = MagicMock()
        api.download_asset_files_bulk.return_value = self._bulk_response(['/a.txt'])

        generate_presigned_urls(api, 'db1', 'asset1', ['/a.txt'],
                                asset_version_id='2')

        kwargs = api.download_asset_files_bulk.call_args.kwargs
        assert kwargs['asset_version_id'] == '2'

    def test_per_file_version_entries_passed_through(self):
        # Object entries {key, versionId} flow to the bulk API; result keyed by path
        api = MagicMock()
        api.download_asset_files_bulk.return_value = {
            'downloadUrl': 'https://example.com/a',
            'files': [
                {'key': '/a.txt', 'success': True, 'downloadUrl': 'https://example.com/a',
                 'versionId': 'ver-a'},
                {'key': '/b.txt', 'success': True, 'downloadUrl': 'https://example.com/b',
                 'versionId': None},
            ]
        }
        keys = [{'key': '/a.txt', 'versionId': 'ver-a'}, '/b.txt']

        result = generate_presigned_urls(api, 'db1', 'asset1', keys)

        sent = api.download_asset_files_bulk.call_args.args[2]
        assert sent == keys  # entries forwarded verbatim
        assert result['/a.txt'] == {'downloadUrl': 'https://example.com/a', 'versionId': 'ver-a'}
        assert result['/b.txt']['downloadUrl'] == 'https://example.com/b'

    def test_per_file_version_chunk_failure_keyed_by_path(self):
        # On chunk failure, error map is keyed by the entry's path (dict or str)
        api = MagicMock()
        api.download_asset_files_bulk.side_effect = APIError('bad request')

        result = generate_presigned_urls(api, 'db1', 'asset1',
                                         [{'key': '/a.txt', 'versionId': 'v'}, '/b.txt'])

        assert 'error' in result['/a.txt']
        assert 'error' in result['/b.txt']


class TestDownloadFileInfoCompatibility:
    def test_positional_construction_without_last_modified(self):
        info = DownloadFileInfo('/key', Path('/tmp/x'), 'https://url', 10, 'v1')
        assert info.last_modified is None

    def test_full_construction(self):
        info = DownloadFileInfo('/key', Path('/tmp/x'), 'https://url', 10, 'v1', 123.0)
        assert info.last_modified == 123.0


class TestTempDownloadPath:
    def test_short_name_keeps_suffix_beside_destination(self, tmp_path):
        assert temp_download_path(tmp_path / 'file.txt') == tmp_path / 'file.txt.vamsdownload'

    def test_name_of_250_bytes_downloads_without_file_name_too_long(self, tmp_path):
        name = 'a' * 246 + '.txt'
        assert len(name.encode()) == 250
        info = DownloadFileInfo(f'/{name}', tmp_path / name, 'http://x/a', 3)
        manager = make_manager(FakeStreamResponse(chunks=[b'abc'], content_length=3))
        result = run_download(manager, info)
        assert result['size'] == 3
        assert (tmp_path / name).read_bytes() == b'abc'
        assert [p.name for p in tmp_path.iterdir()] == [name]

    def test_name_over_255_bytes_is_refused_before_any_request(self, tmp_path):
        name = 'a' * 252 + '.txt'
        info = DownloadFileInfo(f'/{name}', tmp_path / name, 'http://x/a', 3)
        manager = make_manager(FakeStreamResponse(chunks=[b'abc'], content_length=3))
        with pytest.raises(DownloadError, match='File name too long'):
            run_download(manager, info)
        manager.session.get.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    def test_multibyte_name_is_measured_in_bytes(self, tmp_path):
        name = '\u6587' * 80 + '.txt'  # 80 characters, 244 bytes
        assert len(name) < 255 < len(name.encode()) + len('.vamsdownload')
        temp = temp_download_path(tmp_path / name)
        assert temp.parent == tmp_path
        assert len(temp.name.encode()) <= 255
        assert temp.name.endswith('.vamsdownload')

    def test_file_name_length_counts_utf16_units_on_windows_and_bytes_elsewhere(self):
        name = '\u6587' * 90  # 90 characters: 270 bytes in UTF-8, 90 UTF-16 units
        assert file_name_length(name, windows=True) == 90
        assert file_name_length(name, windows=False) == 270
        assert file_name_length('\U0001F600', windows=True) == 2  # a surrogate pair counts twice

    def test_two_long_names_get_different_temp_names(self, tmp_path):
        a = temp_download_path(tmp_path / ('a' * 250))
        b = temp_download_path(tmp_path / ('b' * 250))
        assert a != b
