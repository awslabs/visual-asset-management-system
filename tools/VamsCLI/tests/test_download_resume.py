"""Resumable downloads (`assets download --resume`), the read timeout and the Windows path rules.

The origin is a real aiohttp server on the loopback interface that answers like a presigned Amazon S3
GET: it honours `Range` and `If-Match`, answers 206 with `Content-Range`, 412 when the ETag differs.
"""

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from vamscli.utils.download_manager import (
    DownloadFileInfo, DownloadManager, DownloadProgress, confined_local_path,
    read_resume_state, resume_state_path, temp_download_path, write_resume_state)

BODY = bytes(range(256)) * 400  # 102,400 bytes


class _Origin:
    def __init__(self, body=BODY, etag='"v1"', honour_range=True, cut_after=None):
        self.body, self.etag, self.honour_range, self.cut_after = body, etag, honour_range, cut_after
        self.requests = []
        app = web.Application()
        app.router.add_get("/obj", self._answer)
        self._server = TestServer(app, host="127.0.0.1", port=0)

    async def _answer(self, request):
        self.requests.append(dict(request.headers))
        headers = {"ETag": self.etag, "x-amz-version-id": "ver-" + self.etag.strip('"')}
        if_match = request.headers.get("If-Match")
        if if_match and if_match != self.etag:
            return web.Response(status=412)
        rng = request.headers.get("Range")
        if rng and self.honour_range:
            start = int(rng.split("=")[1].split("-")[0])
            chunk = self.body[start:]
            headers["Content-Range"] = f"bytes {start}-{len(self.body) - 1}/{len(self.body)}"
            return web.Response(status=206, body=chunk, headers=headers)
        if self.cut_after is not None:
            # Announce the whole body, send part of it, then drop the connection
            response = web.StreamResponse(status=200, headers={**headers, "Content-Length": str(len(self.body))})
            await response.prepare(request)
            await response.write(self.body[: self.cut_after])
            await asyncio.sleep(0.2)
            request.transport.close()
            return response
        return web.Response(body=self.body, headers=headers)

    def url(self):
        return str(self._server.make_url("/obj"))

    async def __aenter__(self):
        await self._server.start_server()
        return self

    async def __aexit__(self, *exc):
        await self._server.close()


async def _download(url, target, resume=True, retries=0):
    async with DownloadManager(api_client=None, max_retries=retries, resume=resume) as manager:
        info = DownloadFileInfo(relative_key="/obj", local_path=target, download_url=url, file_size=len(BODY))
        return await manager._download_single_file(info, DownloadProgress([info]))


def _partial(target, count, etag='"v1"', size=len(BODY)):
    temp_download_path(target).write_bytes(BODY[:count])
    write_resume_state(resume_state_path(target), etag, size, count, "ver-" + etag.strip('"'))


class TestResume:
    def test_a_partial_file_continues_with_range_and_if_match(self, tmp_path):
        target = tmp_path / "big.bin"
        _partial(target, 40000)

        async def run():
            async with _Origin() as origin:
                return await _download(origin.url(), target), origin.requests

        result, requests = asyncio.run(run())
        assert target.read_bytes() == BODY
        assert requests[0]["Range"] == "bytes=40000-" and requests[0]["If-Match"] == '"v1"'
        assert result["resumed_from"] == 40000 and result["restarted_reason"] is None
        assert not temp_download_path(target).exists() and not resume_state_path(target).exists()

    def test_a_changed_object_restarts_the_file_and_says_so(self, tmp_path):
        target = tmp_path / "big.bin"
        _partial(target, 40000)  # saved against v1

        async def run():
            async with _Origin(etag='"v2"') as origin:
                return await _download(origin.url(), target), origin.requests

        result, requests = asyncio.run(run())
        assert target.read_bytes() == BODY
        assert "Range" in requests[0] and "Range" not in requests[1]
        assert result["resumed_from"] == 0 and "changed" in result["restarted_reason"]

    def test_a_server_that_ignores_range_is_taken_whole(self, tmp_path):
        target = tmp_path / "big.bin"
        _partial(target, 40000)

        async def run():
            async with _Origin(honour_range=False) as origin:
                return await _download(origin.url(), target)

        result = asyncio.run(run())
        assert target.read_bytes() == BODY and "range" in result["restarted_reason"]

    def test_an_interrupted_transfer_keeps_its_partial_and_the_retry_finishes_it(self, tmp_path):
        target = tmp_path / "big.bin"

        async def run():
            async with _Origin(cut_after=30000) as origin:
                with pytest.raises(Exception):
                    await _download(origin.url(), target)
                kept = temp_download_path(target).stat().st_size, read_resume_state(resume_state_path(target))
                origin.cut_after = None
                return kept, await _download(origin.url(), target)

        (kept_size, state), result = asyncio.run(run())
        assert 0 < kept_size < len(BODY) and state["etag"] == '"v1"' and state["bytesWritten"] == kept_size
        assert target.read_bytes() == BODY and result["resumed_from"] == kept_size

    def test_a_run_without_resume_says_it_discards_a_partial_file_from_an_earlier_run(self, tmp_path, capsys):
        target = tmp_path / "big.bin"
        _partial(target, 40000)

        async def run():
            async with _Origin() as origin:
                return await _download(origin.url(), target, resume=False)

        asyncio.run(run())
        assert target.read_bytes() == BODY
        err = capsys.readouterr().err
        assert "Add --resume to continue it" in err and err.count("--resume was not given") == 1

    def test_a_run_without_a_partial_file_prints_no_hint(self, tmp_path, capsys):
        target = tmp_path / "big.bin"

        async def run():
            async with _Origin() as origin:
                return await _download(origin.url(), target, resume=False)

        asyncio.run(run())
        assert capsys.readouterr().err == ""

    def test_the_sidecar_holds_no_url_or_signature(self, tmp_path):
        target = tmp_path / "big.bin"

        async def run():
            async with _Origin(cut_after=1000) as origin:
                with pytest.raises(Exception):
                    await _download(origin.url() + "?X-Amz-Signature=secret", target)

        asyncio.run(run())
        text = resume_state_path(target).read_text()
        assert "secret" not in text and "http" not in text
        assert set(json.loads(text)) == {"version", "versionId", "etag", "size", "bytesWritten"}

    def test_without_resume_a_failed_transfer_leaves_nothing(self, tmp_path):
        target = tmp_path / "big.bin"

        async def run():
            async with _Origin(cut_after=1000) as origin:
                with pytest.raises(Exception):
                    await _download(origin.url(), target, resume=False)

        asyncio.run(run())
        assert not temp_download_path(target).exists() and not resume_state_path(target).exists()

    def test_a_corrupt_sidecar_starts_over(self, tmp_path):
        target = tmp_path / "big.bin"
        temp_download_path(target).write_bytes(BODY[:500])
        resume_state_path(target).write_text("not json")

        async def run():
            async with _Origin() as origin:
                return await _download(origin.url(), target)

        asyncio.run(run())
        assert target.read_bytes() == BODY

    def test_a_long_file_name_gets_a_short_sidecar_name(self, tmp_path):
        name = "n" * 250 + ".bin"
        assert len(resume_state_path(tmp_path / name).name.encode()) <= 255

    def test_the_default_result_has_no_resume_fields(self, tmp_path):
        target = tmp_path / "plain.bin"

        async def run():
            async with _Origin() as origin:
                return await _download(origin.url(), target, resume=False)

        assert asyncio.run(run()) == {"size": len(BODY)}


class TestTimeouts:
    def test_there_is_no_total_limit_and_a_read_limit_applies(self):
        async def run():
            async with DownloadManager(api_client=None, timeout=77) as manager:
                return manager.session.timeout

        timeout = asyncio.run(run())
        assert timeout.total is None and timeout.sock_read == 77 and timeout.connect == 30

    def test_a_slow_but_steady_download_outlives_the_read_limit_and_a_stall_fails(self, tmp_path):
        async def serve(request):
            response = web.StreamResponse(headers={"Content-Length": "6", "ETag": '"s"'})
            await response.prepare(request)
            for _ in range(3):
                await response.write(b"ab")
                await asyncio.sleep(0.6)  # total 1.8 s, above the 1 s read limit, each gap below it
            return response

        async def stall(request):
            response = web.StreamResponse(headers={"Content-Length": "6"})
            await response.prepare(request)
            await response.write(b"ab")
            await asyncio.sleep(5)
            return response

        async def run():
            app = web.Application()
            app.router.add_get("/steady", serve)
            app.router.add_get("/stall", stall)
            server = TestServer(app, host="127.0.0.1", port=0)
            await server.start_server()
            try:
                async with DownloadManager(api_client=None, max_retries=0, timeout=1) as manager:
                    ok = DownloadFileInfo("/a", tmp_path / "a", str(server.make_url("/steady")), 6)
                    await manager._download_single_file(ok, DownloadProgress([ok]))
                    bad = DownloadFileInfo("/b", tmp_path / "b", str(server.make_url("/stall")), 6)
                    with pytest.raises(Exception):
                        await manager._download_single_file(bad, DownloadProgress([bad]))
            finally:
                await server.close()

        asyncio.run(run())
        assert (tmp_path / "a").read_bytes() == b"ababab" and not (tmp_path / "b").exists()


class TestWindowsPathRules:
    @pytest.mark.parametrize("relative", [
        "/C:/x.txt", "/C:x.txt", "/a/c:/x", "/CON", "/a/nul.txt", "/COM1", "/a/LPT9.log", "/x/aux .txt",
        "/file.txt:stream", "/CONIN$",
    ])
    def test_windows_refuses_drives_devices_and_streams(self, tmp_path, relative):
        assert confined_local_path(tmp_path, relative, windows=True) is None

    @pytest.mark.parametrize("relative", ["/console.txt", "/a/communication", "/COM10", "/null/x", "/c/x.txt"])
    def test_windows_accepts_look_alike_names(self, tmp_path, relative):
        assert confined_local_path(tmp_path, relative, windows=True) is not None

    @pytest.mark.parametrize("relative", ["/../x", "/a/../../x", "/a/..\\..\\x", "..", "/", ""])
    @pytest.mark.parametrize("windows", [True, False])
    def test_traversal_and_empty_paths_are_refused_everywhere(self, tmp_path, relative, windows):
        assert confined_local_path(tmp_path, relative, windows=windows) is None

    @pytest.mark.parametrize("relative", ["//etc/passwd", "///abs/x"])
    def test_a_leading_slash_never_makes_a_path_absolute(self, tmp_path, relative):
        assert confined_local_path(tmp_path, relative, windows=False) == tmp_path / relative.lstrip("/")

    def test_posix_keeps_names_that_are_only_special_on_windows(self, tmp_path):
        assert confined_local_path(tmp_path, "/CON", windows=False) == tmp_path / "CON"


class TestJsonOutputOnlyGainsFields:
    OLD_KEYS = {
        "overall_success", "total_files", "successful_files", "failed_files", "total_size",
        "total_size_formatted", "download_duration", "average_speed", "average_speed_formatted",
        "successful_downloads", "failed_downloads",
    }

    def _result(self, tmp_path, resume):
        async def run():
            async with _Origin() as origin:
                async with DownloadManager(api_client=None, max_retries=0, resume=resume) as manager:
                    info = DownloadFileInfo("/obj", tmp_path / "f.bin", origin.url(), len(BODY))
                    return await manager.download_files([info])

        return asyncio.run(run())

    def test_without_resume_the_result_is_the_old_keys_plus_bytes_downloaded(self, tmp_path):
        result = self._result(tmp_path, False)
        assert set(result) == self.OLD_KEYS | {"bytes_downloaded"}
        assert set(result["successful_downloads"][0]) == {"relative_key", "local_path", "size", "bytes_downloaded"}
        assert result["total_size"] == len(BODY) == result["bytes_downloaded"]

    def test_bytes_downloaded_counts_only_this_run_and_size_keeps_its_meaning(self, tmp_path):
        _partial(tmp_path / "f.bin", 40000)
        result = self._result(tmp_path, True)
        entry = result["successful_downloads"][0]
        assert entry["size"] == len(BODY) and entry["resumed_from"] == 40000
        assert entry["bytes_downloaded"] == len(BODY) - 40000
        assert result["total_size"] == len(BODY) and result["bytes_downloaded"] == len(BODY) - 40000

    def test_with_resume_every_old_key_stays_and_new_ones_are_added(self, tmp_path):
        result = self._result(tmp_path, True)
        assert self.OLD_KEYS <= set(result) and {"resumed_files", "restarted_files"} <= set(result)
        assert {"relative_key", "local_path", "size"} <= set(result["successful_downloads"][0])


class TestOtherCommands:
    def test_export_download_resumes_a_partial_file(self, tmp_path):
        from vamscli.commands.assetsExport import download_export_files

        target = tmp_path / "A1" / "big.bin"
        target.parent.mkdir()
        _partial(target, 40000)

        async def run():
            async with _Origin() as origin:
                export = {"assets": [{"assetid": "A1", "files": [{
                    "relativePath": "/big.bin", "fileName": "big.bin", "size": len(BODY),
                    "presignedFileDownloadUrl": origin.url()}]}]}
                return await download_export_files(export, tmp_path, True, False, 1, 30, True, True, resume=True), origin.requests

        result, requests = asyncio.run(run())
        assert target.read_bytes() == BODY and requests[0]["Range"] == "bytes=40000-"
        assert result["resumed_files"] == 1

    @pytest.mark.parametrize("args", [["sync", "file", "pull"], ["assets", "export"]])
    def test_the_flag_is_listed_in_help(self, cli_runner, args):
        from vamscli.main import cli

        result = cli_runner.invoke(cli, [*args, "--help"])
        assert "--resume" in result.output


class TestExportRelativeKey3023:
    """#3023: `assets export --download-files` reported `<assetId>//path` because relativePath starts with '/'."""

    def _export(self, tmp_path, rel, url):
        from vamscli.commands.assetsExport import download_export_files

        export = {"assets": [{"assetid": "A1", "files": [{
            "relativePath": rel, "fileName": "x.bin", "size": 3, "presignedFileDownloadUrl": url}]}]}
        return asyncio.run(download_export_files(export, tmp_path, False, False, 1, 30, True, True))

    def test_a_failed_file_is_keyed_with_one_slash(self, tmp_path):
        result = self._export(tmp_path, "/models/x.bin", "http://127.0.0.1:9/none")
        assert [f["relative_key"] for f in result["failed_downloads"]] == ["A1/models/x.bin"]

    def test_a_refused_file_is_keyed_with_one_slash(self, tmp_path):
        result = self._export(tmp_path, "/../x.bin", "http://127.0.0.1:9/none")
        assert [f["relative_key"] for f in result["failed_downloads"]] == ["A1/../x.bin"]

    def test_a_successful_file_is_keyed_with_one_slash(self, tmp_path):
        async def run():
            from vamscli.commands.assetsExport import download_export_files

            async with _Origin() as origin:
                export = {"assets": [{"assetid": "A1", "files": [{
                    "relativePath": "/big.bin", "fileName": "big.bin", "size": len(BODY),
                    "presignedFileDownloadUrl": origin.url()}]}]}
                return await download_export_files(export, tmp_path, False, False, 1, 30, True, True)

        result = asyncio.run(run())
        assert [f["relative_key"] for f in result["successful_downloads"]] == ["A1/big.bin"]


class TestLinkedTreeDownloadKeys3023:
    """`assets download --asset-link-children-tree-depth` keyed files `<assetId>//path` (same root cause as #3023)."""

    def test_keys_have_one_slash_for_downloaded_and_refused_files(self, cli_runner, generic_command_mocks, tmp_path):
        import json
        from unittest.mock import patch

        from vamscli.main import cli

        seen = []

        class FakeManager:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def download_files(self, files):
                seen.extend(f.relative_key for f in files)
                return {"overall_success": True, "total_files": len(files), "successful_files": len(files),
                        "failed_files": 0, "failed_downloads": [], "successful_downloads": []}

        async def _tree(*args, **kwargs):
            return [{"databaseId": "db1", "assetId": "linked1", "depth": 1}]

        real_run = asyncio.run
        calls = []

        def run(coro):
            calls.append(1)
            return [{"databaseId": "db1", "assetId": "linked1", "depth": 1}] if len(calls) == 1 else real_run(coro)

        with generic_command_mocks("assets") as mocks, \
                patch("vamscli.commands.assets.asyncio.run", side_effect=run) as _, \
                patch("vamscli.commands.assets.DownloadManager", FakeManager):
            mocks["api_client"].list_asset_files.return_value = {"items": [
                {"relativePath": "/a.bin", "isFolder": False, "size": 1},
                {"relativePath": "/../x.bin", "isFolder": False, "size": 1},
            ]}
            mocks["api_client"].download_asset_file.return_value = {"downloadUrl": "http://127.0.0.1:9/a"}
            result = cli_runner.invoke(cli, [
                "assets", "download", str(tmp_path), "-d", "db1", "-a", "asset1",
                "--asset-link-children-tree-depth", "1", "--json-output"])

        assert seen == ["linked1/a.bin"], result.output
        failed = json.loads(result.output)["failed_downloads"]
        assert [f["relative_key"] for f in failed] == ["linked1/../x.bin"]
