"""A fake upload session API and a fake S3 part endpoint for the upload session tests.

``FakeS3`` is a small aiohttp server on a thread of its own. ``FakeSessionApi`` has the methods of
``APIClient`` the uploader calls and answers like the real API (the shapes of
backend/backend/handlers/assets/uploadSessionService.py), including the 409 the API sends for missing
parts. Both keep a log so a test can check what was sent and what was not sent again.
"""

import asyncio
import base64
import hashlib
import threading
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from aiohttp import web

from vamscli.utils.exceptions import (
    UploadSessionConflictError, UploadSessionError, UploadSessionNotFoundError,
)

PART_SIZE = 1000


class FakeS3:
    """Accepts PUT /p/{fileId}/{part}?len=N, storing the body. ``fail_after`` makes every later PUT answer 500."""

    def __init__(self):
        self.parts: Dict[str, Dict[int, bytes]] = {}
        self.stored: Counter = Counter()
        self.attempts: List[tuple] = []
        self.headers_seen: List[Dict[str, str]] = []
        self.fail_after: Optional[int] = None
        self.expected: Dict[tuple, str] = {}        # (fileId, part) -> the checksum the URL was signed for
        self.algorithm = ""                          # "SHA-256" or "CRC32C" for a checksum session
        self.expire_first_n = 0
        self._success = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._runner: Optional[web.AppRunner] = None
        self._thread: Optional[threading.Thread] = None
        self.base = ""
        self._started = threading.Event()

    async def _put(self, request: web.Request) -> web.Response:
        file_id, number = request.match_info["file_id"], int(request.match_info["part"])
        expected = int(request.query["len"])
        body = await request.read()
        self.attempts.append((file_id, number))
        self.headers_seen.append(dict(request.headers))
        if self.expire_first_n > 0:
            self.expire_first_n -= 1
            return web.Response(status=403, text="<Error><Code>ExpiredToken</Code></Error>")
        if self.fail_after is not None and self._success >= self.fail_after:
            return web.Response(status=500, text="<Error><Code>InternalError</Code></Error>")
        if len(body) != expected:
            return web.Response(status=403, text="<Error><Code>SignatureDoesNotMatch</Code></Error>")
        wanted = self.expected.get((file_id, number))
        if wanted is not None:
            name = "x-amz-checksum-sha256" if self.algorithm == "SHA-256" else "x-amz-checksum-crc32c"
            sent = request.headers.get(name)
            if sent is None or "x-amz-sdk-checksum-algorithm" in request.headers:
                return web.Response(status=403, text="<Error><Code>SignatureDoesNotMatch</Code></Error>")
            if sent != wanted:
                return web.Response(status=403, text="<Error><Code>SignatureDoesNotMatch</Code></Error>")
            if self.algorithm == "SHA-256" and base64.b64encode(hashlib.sha256(body).digest()).decode() != sent:
                return web.Response(status=400, text="<Error><Code>BadDigest</Code></Error>")
        self.parts.setdefault(file_id, {})[number] = body
        self.stored[(file_id, number)] += 1
        self._success += 1
        return web.Response(status=200, headers={"ETag": '"abc"'})

    def start(self) -> None:
        def run():
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            app = web.Application(client_max_size=64 * 1024 * 1024)
            app.router.add_put("/p/{file_id}/{part}", self._put)
            self._runner = web.AppRunner(app)
            self._loop.run_until_complete(self._runner.setup())
            site = web.TCPSite(self._runner, "127.0.0.1", 0)
            self._loop.run_until_complete(site.start())
            port = site._server.sockets[0].getsockname()[1]
            self.base = f"http://127.0.0.1:{port}"
            self._started.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        assert self._started.wait(10)

    def stop(self) -> None:
        if self._loop:
            fut = asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self._loop)
            fut.result(10)
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(10)



class FakeSessionApi:
    """The upload session methods of APIClient, backed by memory."""

    def __init__(self, s3: FakeS3, part_size: int = PART_SIZE, checksum: str = ""):
        self.s3 = s3
        self.part_size = part_size
        self.session_id = str(uuid.uuid4())
        self.status = "OPEN"
        self.checksum = checksum
        self.files: Dict[str, Dict[str, Any]] = {}
        self.calls: List[str] = []
        self.create_args: Dict[str, Any] = {}
        self.limits = {"maxFilesPerRegisterCall": 100, "maxUrlsPerCall": 500, "maxFilesPerBatchComplete": 100,
                       "fileListMaxPageSize": 500, "clientRequestsPerSecond": 1000, "minPartSizeBytes": 5 * 1024 * 1024,
                       "maxPartsPerFile": 10000}
        self.raise_on: Dict[str, Exception] = {}
        self.selections: List[Dict[str, Any]] = []
        self.creates = 0
        self.known_ids = set()
        self.cancelled_reason = None
        # Files over this size are queued on complete (202) like the real API's files over
        # syncFileCompleteMaxBytes; the fake finaliser then completes them when every part is stored and
        # otherwise leaves them PENDING, as the real finaliser does on its 409. 0 = never queued.
        self.sync_max_bytes = 0
        # Files that another client's completion stores (state DONE) the moment the next several-files part
        # request arrives: the race of a killed run's last file complete landing after a resume listed files.
        self.stored_by_other_run: set = set()

    def _call(self, name: str):
        self.calls.append(name)
        if name in self.raise_on:
            raise self.raise_on[name]

    def _part_count(self, size: int) -> int:
        return 0 if size == 0 else -(-size // self.part_size)

    def _length(self, f, n: int) -> int:
        return min(self.part_size, f["sizeBytes"] - (n - 1) * self.part_size)

    def _url_rows(self, file_id: str, numbers: List[int]):
        f = self.files[file_id]
        return [{"partNumber": n, "url": f"{self.s3.base}/p/{file_id}/{n}?len={self._length(f, n)}",
                 "contentLength": self._length(f, n)} for n in numbers]

    # -- API methods ------------------------------------------------------------------------------

    def create_upload_session(self, database_id, asset_id, completion_mode=None, part_size_bytes=None,
                              checksum_algorithm=None, group_id=None, client_request_id=None):
        self._call("create")
        self.create_args = {"part_size_bytes": part_size_bytes, "checksum_algorithm": checksum_algorithm}
        self.creates += 1
        if self.creates > 1:
            self.session_id = str(uuid.uuid4())
        self.known_ids.add(self.session_id)
        if checksum_algorithm:
            self.checksum = checksum_algorithm
        self.s3.algorithm = self.checksum
        return {"sessionId": self.session_id, "expiresAt": "2099-01-01T00:00:00Z", "partSizeBytes": self.part_size,
                "completionMode": "autoMove", "checksumAlgorithm": self.checksum or "none",
                "limits": dict(self.limits), "canResume": True, "canAbort": True}

    def register_upload_session_files(self, session_id, files):
        self._call("register")
        out = []
        for entry in files:
            key = entry["relativeKey"]
            file_id = "F" + uuid.uuid5(uuid.NAMESPACE_URL, key).hex[:25].upper()
            if file_id in self.files and self.files[file_id]["sizeBytes"] != entry["sizeBytes"]:
                del self.files[file_id]            # another session's file of the same key
                self.s3.parts.pop(file_id, None)
            if file_id in self.files:
                status = "exists"
            else:
                status = "registered"
                self.files[file_id] = {"fileId": file_id, "relativeKey": key, "sizeBytes": entry["sizeBytes"],
                                       "partCount": self._part_count(entry["sizeBytes"]),
                                       "partSizeBytes": self.part_size, "state": "PENDING"}
            f = self.files[file_id]
            row = {"relativeKey": key, "fileId": file_id, "status": status, "partCount": f["partCount"],
                   "partSizeBytes": f["partSizeBytes"], "state": f["state"]}
            out.append(row)
        return {"files": out, "registered": len(out)}

    def _check_checksums(self, file_id, numbers, supplied):
        """The checksum session contract: a valid checksum for every requested part, else 400."""
        want = 44 if self.checksum == "SHA-256" else 8
        for n in numbers:
            value = (supplied or {}).get(str(n))
            if value is None:
                raise UploadSessionError("A checksum is needed for each part", status_code=400,
                                         code="PART_CHECKSUM_REQUIRED", body={"code": "PART_CHECKSUM_REQUIRED"})
            if len(value) != want:
                raise UploadSessionError("The checksum is not valid", status_code=400,
                                         code="PART_CHECKSUM_INVALID", body={"code": "PART_CHECKSUM_INVALID"})
        for n in numbers:
            self.s3.expected[(file_id, n)] = supplied[str(n)]

    def _refuse_if_not_pending(self, file_id):
        state = self.files[file_id]["state"]
        if state != "PENDING":
            raise UploadSessionConflictError("The file is not in a state that allows this", status_code=409,
                                             body={"message": "The file is not in a state that allows this",
                                                   "state": state})

    def get_upload_session_part_urls(self, session_id, file_id, selection):
        self._call("urls")
        self.selections.append(dict(selection))
        self._refuse_if_not_pending(file_id)
        f = self.files[file_id]
        if "partNumbers" in selection:
            numbers = selection["partNumbers"]
        elif "fromPart" in selection:
            numbers = list(range(selection["fromPart"], min(f["partCount"], selection["fromPart"] + selection["count"] - 1) + 1))
        else:
            have = self.s3.parts.get(file_id, {})
            numbers = [n for n in range(1, f["partCount"] + 1) if n not in have][: selection.get("count", 500)]
            if self.checksum:
                supplied = selection.get("partChecksums") or {}
                needed = [n for n in numbers if str(n) not in supplied]
                numbers = [n for n in numbers if str(n) in supplied]
                self._check_checksums(file_id, numbers, supplied)
                response = {"fileId": file_id, "urls": self._url_rows(file_id, numbers), "partCount": f["partCount"],
                            "partSizeBytes": f["partSizeBytes"], "checksumAlgorithm": self.checksum}
                if needed:
                    response["checksumNeeded"] = needed
                return response
        if self.checksum:
            self._check_checksums(file_id, numbers, selection.get("partChecksums"))
        response = {"fileId": file_id, "urls": self._url_rows(file_id, numbers), "partCount": f["partCount"],
                    "partSizeBytes": f["partSizeBytes"]}
        if self.checksum:
            response["checksumAlgorithm"] = self.checksum
        return response

    MULTI_MISSING_PARTS_PER_FILE = 25

    def get_upload_session_files_part_urls(self, session_id, files):
        self._call("urls-many")
        self.selections.append({"files": [dict(e) for e in files]})
        for file_id in list(self.stored_by_other_run):
            self.files[file_id]["state"] = "DONE"
            self.stored_by_other_run.discard(file_id)
        out = []
        for e in files:
            file_id = e["fileId"]
            assert bool(e.get("partNumbers")) != bool(e.get("missing")), "exactly one of partNumbers or missing"
            f = self.files[file_id]
            if f["state"] != "PENDING":
                out.append({"fileId": file_id, "error": "state"})   # as the API answers a file not PENDING
                continue
            if e.get("missing"):
                have = self.s3.parts.get(file_id, {})
                start = int(e["nextToken"]) if e.get("nextToken") else 0
                absent = [n for n in range(1, f["partCount"] + 1) if n not in have and n > start]
                numbers = absent[: self.MULTI_MISSING_PARTS_PER_FILE]
                row = {"fileId": file_id, "partCount": f["partCount"], "partSizeBytes": self.part_size,
                       "partsPresent": len(have)}
                if len(absent) > len(numbers):
                    row["nextToken"] = str(numbers[-1])
                if self.checksum:
                    supplied = e.get("partChecksums") or {}
                    row["checksumNeeded"] = [n for n in numbers if str(n) not in supplied]
                    numbers = [n for n in numbers if str(n) in supplied]
                    self._check_checksums(file_id, numbers, supplied)
                row["urls"] = self._url_rows(file_id, numbers)
                out.append(row)
                continue
            if self.checksum:
                self._check_checksums(file_id, e["partNumbers"], e.get("partChecksums"))
            out.append({"fileId": file_id, "urls": self._url_rows(file_id, e["partNumbers"]),
                        "partSizeBytes": self.part_size})
        return {"files": out, "pending": []}

    def _complete(self, file_id):
        f = self.files[file_id]
        have = self.s3.parts.get(file_id, {})
        missing = [n for n in range(1, f["partCount"] + 1) if n not in have]
        if f["state"] in ("UPLOADED", "MOVING", "DONE"):
            return {"fileId": file_id, "state": f["state"], "status": "completed"}
        if self.sync_max_bytes and f["sizeBytes"] > self.sync_max_bytes:
            self.calls.append("queued-complete")
            if not missing:
                f["state"] = "UPLOADED"
            return {"fileId": file_id, "state": "PENDING", "status": "queued", "httpStatus": 202}
        if missing:
            raise UploadSessionConflictError("incomplete", status_code=409,
                                             body={"fileId": file_id, "status": "incomplete", "missingParts": len(missing)})
        f["state"] = "UPLOADED"
        return {"fileId": file_id, "state": "UPLOADED", "status": "completed"}

    def complete_upload_session_file(self, session_id, file_id):
        self._call("complete-file")
        return self._complete(file_id)

    def complete_upload_session_files(self, session_id, file_ids):
        self._call("complete-files")
        out = []
        for file_id in file_ids:
            try:
                out.append({**self._complete(file_id), "httpStatus": 200})
            except UploadSessionConflictError as error:
                out.append({**error.body, "httpStatus": 409})
        return {"files": out}

    def complete_upload_session(self, session_id, skip_failed=False):
        self._call("complete")
        pending = [f for f in self.files.values() if f["state"] in ("PENDING", "FAILED")]
        if pending and not skip_failed:
            raise UploadSessionConflictError("not ready", status_code=409, code="FILES_NOT_READY",
                                             body={"code": "FILES_NOT_READY", "counts": {"pending": len(pending)}})
        self.status = "COMPLETED"
        return {"uploadId": session_id, "status": "COMPLETING"}

    def get_upload_session(self, session_id):
        self._call("get")
        if session_id not in self.known_ids:
            raise UploadSessionNotFoundError("Upload session not found", status_code=404)
        head = {"uploadId": session_id, "status": self.status, "databaseId": "db1", "assetId": "a1",
                "checksumAlgorithm": self.checksum or "none", "canResume": self.status == "OPEN",
                "canAbort": self.status in ("OPEN", "COMPLETING")}
        if self.cancelled_reason:
            head["cancelledReason"] = self.cancelled_reason
        return head

    def list_upload_session_files(self, session_id, state=None, page_size=None, next_token=None):
        self._call("list-files")
        rows = [dict(f) for f in self.files.values() if not state or f["state"] == state]
        return {"files": rows}

    def cancel_upload_session(self, session_id):
        self._call("cancel")
        self.status = "CANCELLED"
        return {"uploadId": session_id, "status": "CANCELLED"}

    def skip_upload_session_file(self, session_id, file_id):
        self._call("skip")
        self.files[file_id]["state"] = "SKIPPED"
        return {"fileId": file_id, "state": "SKIPPED"}

    def assembled(self, relative_key: str) -> bytes:
        for file_id, f in self.files.items():
            if f["relativeKey"] == relative_key:
                parts = self.s3.parts.get(file_id, {})
                return b"".join(parts[n] for n in sorted(parts))
        raise KeyError(relative_key)


class FakeProfileManager:
    """The parts of ProfileManager the uploader reads."""

    def __init__(self, directory: Path, name: str = "default", user: str = "user-1"):
        self.profile_name = name
        self.profile_dir = Path(directory)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._user = user
        self.limits: Optional[Dict[str, Any]] = None

    def load_config(self):
        return {"api_gateway_url": "https://api.example.test/prod"}

    def load_auth_profile(self):
        return {"user_id": self._user}

    def get_feature_switches(self):
        return ["UPLOADSESSIONS"]

    def get_upload_session_limits(self):
        return self.limits
