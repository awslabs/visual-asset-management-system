# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The zipArchive job: resolve, check, then stream the archive straight into S3.

Two modes, chosen by constructPipeline from the run manifest:

- ``zipDownload`` (a Download as Zip job, launched by VAMS under the system trigger): the request
  manifest in the auxiliary bucket is the authority for what is archived; the archive goes to the
  job's ``vams.preparedDownloads/`` key and the job row gets the status and progress.
- ``archiveRun`` (an ordinary workflow run of the system pipeline): the run's input files are
  archived into its standard outputs files prefix, so the output step ingests the archive into the
  asset as a new file version.

Nothing is staged on disk: members stream from S3 (ranged GETs of pinned versions) through the
archive writer into a bounded multipart upload.
"""

import json
import os
import re
import signal
import threading
import time
import uuid

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config

from .engine.reader import PrefetchReader
from .engine.sink import MultipartSink, StopRequested, part_size_bytes
from .engine.tarstream import TarStreamWriter
from .engine.zipstream import ZipStreamWriter
from .resolve import check_members, enforce_limits, expand_selection, filter_patterns, list_current
from .rules import CORE_BLOCKED_CONTENT_TYPES, CORE_BLOCKED_EXTENSIONS, Refusal, include_preview_files
from .status import StatusWriter

RETRY_CONFIG = Config(retries={"max_attempts": 8, "mode": "adaptive"}, max_pool_connections=64)
REASON_PREFIX = "ZIPDOWNLOAD: "
GENERIC_FAILURE = "The archive job failed"
STOPPED = "The archive job was stopped"
# Mirrors backend common/zipDownloads.ARCHIVE_UPLOAD_TOKEN_METADATA, which is the upload token key
# the large object copy engine also uses (common/s3MetadataKeys.VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY);
# this image cannot import the backend, so the tests pin the two equal.
ARCHIVE_UPLOAD_TOKEN_METADATA = "vams-copyuploadtoken"
CONTENT_TYPES = {"zip": "application/zip", "tar": "application/x-tar", "tar.gz": "application/gzip"}
EXTENSIONS = {"zip": ".zip", "tar": ".tar", "tar.gz": ".tar.gz"}
PROGRESS_EVERY_BYTES = 64 * 1024 * 1024
PROGRESS_EVERY_FILES = 100
PROGRESS_EVERY_SECONDS = 30
# Heartbeat interval of both task tokens: the VAMS workflow's (externalSfnTaskToken) and the zipArchive
# state machine's own (TASK_TOKEN). The ZipArchiveBatchJob state's heartbeat timeout
# (infra zipArchive-construct.ts ZIP_ARCHIVE_BATCH_HEARTBEAT) is several intervals longer, so a
# container killed without a SIGTERM (out of memory, host loss) ends its run within that timeout
# instead of holding the job until the 11-hour task timeout (#1125 D26). Step Functions records the
# expiry as States.Timeout; the zipArchive pipelineEnd reports it as ZipArchiveHeartbeatLost.
HEARTBEAT_SECONDS = 120
# The error the container answers its own task token with when it is stopped (SIGTERM) and no VAMS
# stopper recorded the stop: a Batch terminate outside VAMS. The run then ends FAILED and the API's
# read-time reconcile finalizes the job (backend common/zipDownloads.decide_finalization, #1125 D26).
STOPPED_ERROR = "ZipArchiveContainerStopped"
_NAME_ALLOWED = re.compile(r"[^A-Za-z0-9 ._()\-]")
# The largest object Amazon S3 stores (CompleteMultipartUpload refuses a larger one).
S3_MAX_OBJECT_BYTES = 5 * 1024 ** 4
TOO_LARGE_REFUSAL = ("The archive would be larger than 5 TiB, the largest file Amazon S3 can store. "
                     "Select fewer or smaller files")


class ArchiveFailure(Exception):
    """A failure with the user-safe reason to report."""

    def __init__(self, reason, refusal=False):
        super().__init__(reason)
        self.reason = reason
        self.refusal = refusal


class Clients:
    """S3 clients per Region (an asset bucket may live in another Region than the deployment)."""

    def __init__(self, bucket_regions=None, factory=None):
        self._regions = dict(bucket_regions or {})
        self._factory = factory or (lambda region: boto3.client(
            "s3", region_name=region or os.environ.get("AWS_REGION"), config=RETRY_CONFIG))
        self._cache = {}

    def for_bucket(self, bucket):
        region = self._regions.get(bucket, "")
        if region not in self._cache:
            self._cache[region] = self._factory(region)
        return self._cache[region]


def estimate_archive_bytes(members, empty_dirs):
    """Upper bound of the archive's size for the part-size choice: data, deflate's worst-case growth,
    and per-entry headers, descriptors and directory records."""
    data = sum(int(m["size"]) for m in members)
    names = sum(len(m["relativePath"].encode("utf-8")) for m in members)
    return int(data * 1.01) + names * 3 + (len(members) + len(empty_dirs)) * 1024 + 1024 * 1024


def archive_upper_bound(members, empty_dirs, archive_format, compression):
    """Upper bound of the finished archive's size, to refuse a selection whose archive S3 could not
    store BEFORE any byte is streamed, rather than at CompleteMultipartUpload hours later.

    Data plus, per entry, at most 2 KiB of headers, ZIP64 extra fields, data descriptors, central
    directory records, tar headers, PAX long-name records and tar block padding, plus three copies of
    the name; deflate (zip deflate, tar.gz) adds at most 0.1% of the data and 64 bytes per entry (zlib's
    worst case is 5 bytes per 16 KiB stored block); and 1 MiB of end records."""
    data = sum(int(m["size"]) for m in members)
    names = sum(len(m["relativePath"].encode("utf-8")) for m in members)
    names += sum(len(d.encode("utf-8")) for d in empty_dirs)
    entries = len(members) + len(empty_dirs)
    compressed = archive_format == "tar.gz" or (archive_format == "zip" and compression == "deflate")
    growth = (data // 1000 + entries * 64) if compressed else 0
    return data + growth + names * 3 + entries * 2048 + 1024 * 1024


def check_archive_fits(members, empty_dirs, archive_format, compression):
    """Refuse (Refusal) a selection whose archive could exceed S3_MAX_OBJECT_BYTES."""
    if archive_upper_bound(members, empty_dirs, archive_format, compression) > S3_MAX_OBJECT_BYTES:
        raise Refusal(TOO_LARGE_REFUSAL)


def safe_output_name(name, archive_format):
    extension = EXTENSIONS[archive_format]
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    for ext in sorted(EXTENSIONS.values(), key=len, reverse=True):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
            break
    name = _NAME_ALLOWED.sub("_", name).lstrip(". ") or "archive"
    return name[:200 - len(extension)] + extension


def write_archive(clients, members, empty_dirs, sink, archive_format, compression, on_progress=None,
                  clock=time.monotonic):
    """Stream every member into ``sink``. Returns (archive size, files, bytes)."""
    if archive_format == "zip":
        writer = ZipStreamWriter(sink, compression=compression)
    elif archive_format in ("tar", "tar.gz"):
        writer = TarStreamWriter(sink, gzip=archive_format == "tar.gz")
    else:
        raise ArchiveFailure(f"Unsupported archive format {archive_format}")
    reader = PrefetchReader(clients.for_bucket, members)
    progress = ProgressReporter(on_progress, clock)
    files_done = bytes_done = 0
    try:
        for rel in empty_dirs:
            writer.add_directory(rel.lstrip("/"))
        for index, member in enumerate(members):
            writer.add_file(member["relativePath"].lstrip("/"),
                            progress.track(reader.chunks(index), files_done, bytes_done),
                            member["size"], member.get("mtime") or 0)
            files_done += 1
            bytes_done += int(member["size"])
            progress.member_done(files_done, bytes_done)
        size = writer.close()
    finally:
        reader.close()
    return size, files_done, bytes_done


class ProgressReporter:
    """Progress reports while the archive streams: after every PROGRESS_EVERY_FILES members, and
    every PROGRESS_EVERY_BYTES bytes or PROGRESS_EVERY_SECONDS seconds, whichever comes first, counted
    INSIDE a member as well as across members. A large member therefore moves bytesDone while it
    streams (a 1 TiB member reported 0% for its whole 89 minutes before, #1125 D11). filesDone counts
    finished members only. The status writer throttles the row writes further (StatusWriter)."""

    def __init__(self, on_progress, clock=time.monotonic):
        self._on_progress = on_progress
        self._clock = clock
        self._last_bytes = 0
        self._last_files = 0
        self._last_time = clock()

    def _report(self, files, size):
        self._on_progress(files, size)
        self._last_bytes, self._last_files, self._last_time = size, files, self._clock()

    def _due_by_bytes_or_time(self, size):
        return (size - self._last_bytes >= PROGRESS_EVERY_BYTES
                or self._clock() - self._last_time >= PROGRESS_EVERY_SECONDS)

    def track(self, chunks, files_done, bytes_before):
        """Yield a member's chunks, reporting the bytes streamed so far within it."""
        if not self._on_progress:
            yield from chunks
            return
        streamed = bytes_before
        for chunk in chunks:
            yield chunk
            streamed += len(chunk)
            if self._due_by_bytes_or_time(streamed):
                self._report(files_done, streamed)

    def member_done(self, files_done, bytes_done):
        if self._on_progress and (files_done - self._last_files >= PROGRESS_EVERY_FILES
                                  or self._due_by_bytes_or_time(bytes_done)):
            self._report(files_done, bytes_done)


class Heartbeat:
    """Heartbeats task tokens while a long zipArchive job runs: the VAMS workflow's token and the
    zipArchive state machine's own (whose ZipArchiveBatchJob state times out without them, #1125
    D26). ``tokens`` is one token or a list; empty ones are skipped."""

    def __init__(self, sfn_client, tokens, interval=HEARTBEAT_SECONDS):
        if isinstance(tokens, str):
            tokens = [tokens]
        self._sfn, self._interval = sfn_client, interval
        self._tokens = [t for t in (tokens or []) if t]
        self._stop = threading.Event()
        self._thread = None

    def __enter__(self):
        if self._tokens:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def beat(self):
        """One heartbeat of every token. A failed one is retried on the next interval."""
        for token in self._tokens:
            try:
                self._sfn.send_task_heartbeat(taskToken=token)
            except Exception:  # nosec B110 - a missed heartbeat is retried on the next interval
                pass

    def _run(self):
        while not self._stop.wait(self._interval):
            self.beat()

    def __exit__(self, *exc):
        self._stop.set()


def input_asset_root(entry, asset_id, database_id=""):
    """The asset root (ending in ``/``) a run manifest input entry's key lies under, or None.

    The entry's ``assetRootS3Key`` names it when the entry is read from that root's bucket
    (``assetRootBucket``, else the entry's own) and its key is the root or lies under it, which holds
    for an asset created on an existing bucket folder, whose keys need not contain the asset ID. A
    single-file asset's root is the object's own key (no trailing ``/``): its root is the folder that
    holds the file, so the entry reads as that one file in it and never lists its siblings (#1854). An
    entry without a root takes the key up to its asset ID segment. Any other entry (another asset's
    file, or an earlier step's output read from the run bucket) is None. On a bucket whose layout is
    ``{databaseId}/{assetId}`` the root is that pair of folders: the database's own folder is never the
    root, even when the database and the asset share an ID."""
    key = entry.get("key") or ""
    root = (entry.get("assetRootS3Key") or "").lstrip("/")
    if root:
        root_bucket = entry.get("assetRootBucket") or entry.get("bucket") or ""
        if root_bucket != entry.get("bucket"):
            return None
        if key and key == root.rstrip("/") and not root.endswith("/"):
            return key[:key.rfind("/") + 1]
        root = root if root.endswith("/") else root + "/"
        return root if key.startswith(root) else None
    parts = key.split("/")
    if not asset_id or asset_id not in parts:
        return None
    index = parts.index(asset_id)
    if database_id:
        for i in range(len(parts) - 1):
            if parts[i] == database_id and parts[i + 1] == asset_id:
                index = i + 1
                break
    return "/".join(parts[:index + 1]) + "/"


def input_asset_identity(entry, base):
    """What tells a run's entries apart by asset: the entry's ``assetRootS3Key`` (a folder root with its
    trailing ``/``), else ``base``, the root read from the key.

    A single-file asset's entries have two bases: its own file is archived relative to the folder that
    holds the object, and a file under its companion folder ``{key}/`` relative to that folder. Both
    carry the object's key as their root, so they are entries of one asset (#2291); for every other
    entry the identity is the base itself."""
    return (entry.get("assetRootS3Key") or "").lstrip("/") or base


def shadowed_original(entry):
    """``(bucket, base, key)`` of the asset original a run manifest entry stands for when an earlier
    workflow step's output shadows it, else None (#1850).

    The resolved manifest of a later step keeps a shadowed input's asset identity and root
    (``assetRootS3Key`` in ``assetRootBucket``, the asset's bucket) but points its ``bucket``, ``key``
    and ``versionId`` at the earlier step's output. The archive covers the asset's own files, so the
    entry is read as the original: the root plus the entry's ``relativePath``, at its current version
    (the entry's pinned version is the output's). ``base`` is the folder prefix the path is relative
    to: the root, or for a single-file asset (root without a trailing ``/``) the folder holding it."""
    root = (entry.get("assetRootS3Key") or "").lstrip("/")
    rel = entry.get("relativePath") or ""
    bucket = entry.get("assetRootBucket") or entry.get("bucket") or ""
    parts = [p for p in rel.split("/") if p]
    if not root or not bucket or not parts or ".." in parts:
        return None
    if root.endswith("/"):
        return bucket, root, root + rel[1:] if rel.startswith("/") else root + rel
    base = root[:root.rfind("/") + 1]
    name = root[len(base):]
    return bucket, base, root if all(p == name for p in parts) else root + "/" + "/".join(parts)


class Job:
    """One zipArchive job. ``stop()`` (the SIGTERM handler) aborts the upload and records the stop.

    Mode 1 follows the job row's monotonic rule (backend common/zipDownloads.py): a landed archive
    wins with one outcome. Once the upload completed, no path writes FAILED (the API's read-time
    reconcile finds the archive and records SUCCEEDED if this job could not); a failure or stop that cannot
    tell whether the upload completed checks the archive object first, whatever the abort answered;
    a stop that arrives while the Complete is in flight lets it finish (S3 does not refuse an abort
    sent then); and an archive that landed
    after another writer finalized the job without it is deleted, so the row's outcome is the only
    one."""

    def __init__(self, definition, clients, dynamodb=None, logger=print):
        self.definition = definition
        self.clients = clients
        self.dynamodb = dynamodb
        self.log = logger
        self.sink = None
        self.status = None
        self._stopped = False
        self._landed = None   # (archive size, files, bytes) once the archive upload completed
        self._upload_token = None   # recorded on the row and stamped on the upload (mode 1)

    def stop(self):
        """Record the stop. Returns True when the caller (the SIGTERM handler) should exit now.

        While the archive's CompleteMultipartUpload is in flight it neither aborts nor writes, and
        returns False: S3 answers 204 to an abort sent then and the Complete can still land (#1123
        D1), so a FAILED written here could sit over this job's landed archive. The Complete returns
        instead, and its own path decides: the SUCCEEDED write while the job is open, else the
        late-archive delete. If the container is killed first, the API's read-time reconcile decides by
        the archive's upload token."""
        self._stopped = True
        if self._landed is not None:
            return True
        if self.sink is not None and getattr(self.sink, "completing", False):
            self.log("Stop received while the archive upload completes; letting it finish")
            return False
        if self.sink is not None:
            self.sink.abort()
        self._record_stop()
        return True

    def stop_recorded_by_vams(self):
        """Whether a VAMS stopper recorded this stop (#1125 D26). Mode 1 only: the job row carries a
        stopper's ``stopRequestedAt`` (the user's cancel, the read-time reconcile, a delete), or the job
        already ended, is gone, or belongs to another run (StatusWriter.must_stop). Then the stopper
        decides the outcome and the container leaves its token unanswered, as before (#1125 D24). A
        read error answers True (keep that behaviour). Mode 2 has no job row: False."""
        if self.status is None:
            return False
        try:
            return bool(self.status.must_stop())
        except Exception as e:
            self.log(f"Could not read the job on stop: {e!r}")
            return True

    def _is_own_archive(self, head):
        """Whether a HEAD describes the object THIS upload created: its version id when S3 returned
        one, else the upload token stamped on CreateMultipartUpload. Never presence or size, since an
        earlier object of the same size can sit at the key."""
        if not head or not self._upload_token:
            return False
        if self.sink.version_id:
            return head.get("VersionId") == self.sink.version_id
        return (head.get("Metadata") or {}).get(ARCHIVE_UPLOAD_TOKEN_METADATA) == self._upload_token

    def _archive_landed(self):
        """Whether this job's own archive is the key's current object, decided by its identity whatever
        the abort answered (S3 answers 204 to an abort during or after a Complete that succeeds).
        Asked only after the upload was aborted with no Complete in flight (stop() waits for one) or
        after the Complete call returned with an error, so the answer cannot change afterwards. An
        error answers True: skipping
        the FAILED write is always safe, because the API's read-time reconcile finalizes the job from
        the object's identity."""
        if self.sink is None:
            return False
        try:
            return self._is_own_archive(self.sink.head())
        except Exception:
            return True

    def _sink_logger(self):
        """The sink logs warnings (an abort it could not make); this job logs through ``self.log``."""
        log = self.log

        class _Warn:
            def warning(self, message):
                log(message)
        return _Warn()

    def _record_stop(self):
        """A SIGTERM stop: record the reason on the open job, never its outcome (#1125 D24). The run's
        own status (ABORTED, TIMED_OUT, FAILED) and a recorded user cancel decide it in the API's
        read-time reconcile, which also cleans the job's working objects. Best-effort:
        the container is about to exit either way."""
        if self.status is None:
            return
        try:
            self.status.stopped(STOPPED)
        except Exception as e:  # nosec B110 - the finalizers decide without the recorded reason
            self.log(f"Could not record the stop of the job: {e!r}")

    def _record_failure(self, reason):
        if self.status is None:
            return
        if self._landed is not None or self._archive_landed():
            self.log("The archive landed; leaving its outcome to the success write or the read-time reconcile")
            return
        self.status.failed(reason)

    def _discard_unrecorded_archive(self):
        """The SUCCEEDED write lost: another writer finalized the job. Keep the archive only when the
        job is SUCCEEDED; otherwise it landed after the job ended without it, and is deleted (this
        upload's version only) so the job has one outcome."""
        row = self.status.read()
        if row and row.get("status") == "SUCCEEDED":
            return
        try:
            version_id = self.sink.version_id
            if not version_id:
                # No version id from S3: delete the current object only when it is provably ours.
                head = self.sink.head()
                if not self._is_own_archive(head):
                    return
                version_id = head.get("VersionId") or "null"
            self.sink.delete_version(version_id)
            self.log("The job ended before its archive landed; the archive was deleted")
        except Exception as e:  # nosec B110 - the prepared-downloads retention rule is the backstop
            self.log(f"Could not delete an archive that landed after its job ended: {e!r}")

    # ---- mode 1 -------------------------------------------------------------------------------
    def run_zip_download(self):
        spec = self.definition["zipDownload"]
        aux = self.clients.for_bucket(spec["manifestBucket"])
        manifest = json.loads(aux.get_object(Bucket=spec["manifestBucket"],
                                             Key=spec["manifestKey"])["Body"].read())
        for field in ("requestId", "userId", "databaseId", "assetId"):
            if manifest.get(field) != spec.get(field):
                raise ArchiveFailure(GENERIC_FAILURE)
        if manifest.get("archiveBucket") != spec["manifestBucket"]:
            raise ArchiveFailure(GENERIC_FAILURE)
        table = self.dynamodb.Table(os.environ["ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE_NAME"])
        self.status = StatusWriter(table, manifest["userId"], manifest["requestId"],
                                   self.definition.get("workflowExecutionId", ""))
        bucket, base_key = manifest["assetBucket"], manifest["assetBaseKey"]
        try:
            # The request manifest records the value the API chose when the job was created.
            members, empty_dirs = expand_selection(self.clients.for_bucket(bucket), bucket, base_key,
                                                   manifest.get("entries"), manifest.get("pinnedFiles"),
                                                   include_preview_files(manifest),
                                                   exclude_locations=manifest.get("excludeLocations"))
            check_members(self.clients.for_bucket, members,
                          tuple(manifest.get("blockedExtensions") or CORE_BLOCKED_EXTENSIONS),
                          tuple(manifest.get("blockedContentTypes") or CORE_BLOCKED_CONTENT_TYPES),
                          empty_dirs)
            limits = manifest.get("limits") or {}
            total = enforce_limits(members, limits.get("maxFiles"), limits.get("maxTotalBytes"))
            check_archive_fits(members, empty_dirs, manifest["archiveFormat"],
                               manifest.get("compression", "store"))
        except Refusal as r:
            raise ArchiveFailure(str(r), refusal=True)
        resolved = "\n".join(json.dumps({"relativePath": m["relativePath"], "versionId": m["versionId"],
                                         "size": m["size"]}) for m in members) + "\n"
        aux.put_object(Bucket=manifest["archiveBucket"], Key=manifest["resolvedManifestKey"],
                       Body=resolved.encode("utf-8"), ContentType="application/x-ndjson")
        token = uuid.uuid4().hex
        if not self.status.running(len(members), total, manifest["resolvedManifestKey"], token):
            self.log("The job was cancelled or finalized before the archive started; stopping")
            return {"status": "stopped"}
        self._upload_token = token
        self.sink = MultipartSink(aux, manifest["archiveBucket"], manifest["archiveKey"],
                                  part_size_bytes(estimate_archive_bytes(members, empty_dirs)),
                                  content_type=CONTENT_TYPES[manifest["archiveFormat"]],
                                  extra_args={"Metadata": {ARCHIVE_UPLOAD_TOKEN_METADATA: token}},
                                  logger=self._sink_logger(),
                                  should_stop=lambda: self._stopped or self.status.must_stop(),
                                  on_created=self.status.record_upload)

        def on_progress(files, size):
            if not self.status.progress(files, size):
                if self.status.lost:
                    raise ArchiveFailure(STOPPED)

        try:
            archive_size, files, size = write_archive(
                self.clients, members, empty_dirs, self.sink, manifest["archiveFormat"],
                manifest.get("compression", "store"), on_progress)
            if self._stopped:
                raise ArchiveFailure(STOPPED)
            self.sink.close()
        except StopRequested:
            # The job was cancelled or finalized (or a stopper recorded its stop) while the archive
            # streamed. The stopper decides the outcome, so nothing is written here.
            self.sink.abort()
            self.log("The job was stopped while the archive streamed; its upload was aborted")
            return {"status": "stopped"}
        except BaseException:
            self.sink.abort()
            raise
        self._landed = (archive_size, files, size)
        if not self.status.succeeded(archive_size, files, size):
            self._discard_unrecorded_archive()
            return {"status": "stopped"}
        return {"status": "succeeded", "archiveSizeBytes": archive_size, "files": files}

    # ---- mode 2 -------------------------------------------------------------------------------
    def _pinned_members(self, run, asset_version_id, base_key=None, inputs=None):
        """The files of an asset version the run's inputs select; with ``base_key`` and ``inputs``, the
        ones those inputs select under that base (a single-file asset's inputs have two, #2291)."""
        table = self.dynamodb.Table(os.environ["ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME"])
        pk = f"{run['databaseId']}:{run['assetId']}:{asset_version_id}"
        items, kwargs = [], {"KeyConditionExpression": Key("databaseId:assetId:assetVersionId").eq(pk)}
        while True:
            response = table.query(**kwargs)
            items.extend(response.get("Items", []))
            if "LastEvaluatedKey" not in response:
                break
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        if not items:
            raise Refusal("The requested asset version has no files")
        prefixes = [entry["relativePrefix"] for entry in (run["inputs"] if inputs is None else inputs)]
        base_key = run["assetBaseKey"] if base_key is None else base_key
        pinned = []
        for item in items:
            # The entry's path in the asset by the one-slash rule (backend assetVersions.version_entry_key):
            # exactly one leading '/' is the marker, so a stored 'x' or legacy '/x' is '/x' ('{base}x') and a
            # stored '//x' is '//x' ('{base}/x', the key with an empty segment after the location, #1977)
            file_key = item.get("fileKey") or ""
            rel = "/" + (file_key[1:] if file_key.startswith("/") else file_key)
            # A prefix ending in '/' selects a folder (or, as '/', the whole asset); any other selects
            # that one file.
            if not item.get("versionId") or not any(rel == p or (p.endswith("/") and rel.startswith(p))
                                                    for p in prefixes):
                continue
            pinned.append({"key": base_key + rel[1:], "versionId": item["versionId"],
                           "size": int(item.get("size") or 0)})
        return pinned

    def _run_inputs(self, spec):
        """The run's input files from its manifest (it is read here rather than passed in the job
        command, whose size AWS Batch bounds): one asset, one bucket, each entry as an asset-relative
        path ('/folder/' for a folder or '/' for the whole asset) with its pinned version."""
        location = spec["runManifest"]
        client = self.clients.for_bucket(location["bucket"])
        manifest = json.loads(client.get_object(Bucket=location["bucket"], Key=location["key"])["Body"].read())
        asset_id = spec.get("assetId", "")
        database_id = spec.get("databaseId", "")
        bucket, base_key, identity, inputs, exclude, left_out = None, None, None, [], set(), []
        for entry in manifest.get("inputFiles") or []:
            # An entry that names an asset or database other than the run's is not read, whichever root it carries
            for field, expected in (("assetId", asset_id), ("databaseId", database_id)):
                named = entry.get(field)
                if expected and isinstance(named, str) and named and named != expected:
                    raise Refusal("An input file is outside the run's asset")
            # Locations of other assets nested in a folder input: their keys are those assets' files
            exclude.update(loc for loc in entry.get("excludeLocations") or [] if isinstance(loc, str) and loc)
            key = entry.get("key", "")
            entry_bucket, entry_base = entry.get("bucket", ""), input_asset_root(entry, asset_id, database_id)
            version = entry.get("versionId") if isinstance(entry.get("versionId"), str) else ""
            if entry_base is None:
                shadowed = shadowed_original(entry)
                if shadowed is not None:
                    # An earlier step's output shadows an asset file: archive the asset's own file.
                    entry_bucket, entry_base, key = shadowed
                    version = ""
                elif entry.get("assetId") == "" and not entry.get("assetRootS3Key"):
                    # A new file an earlier step produced: it belongs to no asset, so it is not archived.
                    left_out.append(entry.get("relativePath") or key)
                    continue
                else:
                    raise Refusal("An input file is outside the run's asset")
            # A single-file asset's own file and its companion folders have different bases and one root:
            # they are one asset's files (#2291), so the asset is compared and each input keeps its base
            entry_identity = input_asset_identity(entry, entry_base)
            if bucket is None:
                bucket, base_key, identity = entry_bucket, entry_base, entry_identity
            elif entry_bucket != bucket or (entry_base != base_key and entry_identity != identity):
                raise Refusal("A zipArchive run archives files of one asset")
            inputs.append({"relativePrefix": "/" + key[len(entry_base):], "versionId": version or None,
                           "baseKey": entry_base})
        if left_out:
            self.log("Left out of the archive (files an earlier step produced, not part of the asset): "
                     + ", ".join(sorted(left_out)))
        if not inputs:
            raise Refusal("The run has no input files from the asset" if left_out else "The run has no input files")
        return {"assetBucket": bucket, "assetBaseKey": base_key, "inputs": inputs,
                "assetId": asset_id, "databaseId": spec.get("databaseId", ""),
                "excludeLocations": sorted(exclude)}

    def run_archive(self):
        spec = self.definition["archiveRun"]
        config = spec.get("config") or {}
        try:
            run = self._run_inputs(spec)
        except Refusal as r:
            raise ArchiveFailure(str(r), refusal=True)
        run.update(outputBucket=spec["outputBucket"], outputDir=spec["outputDir"])
        archive_format = config.get("format") or "zip"
        if archive_format == "tgz":
            archive_format = "tar.gz"
        if archive_format not in EXTENSIONS:
            raise ArchiveFailure(f"Unsupported archive format {archive_format}", refusal=True)
        compression = config.get("compression") or "store"
        if compression not in ("store", "deflate") or (compression == "deflate" and archive_format != "zip"):
            raise ArchiveFailure("compression must be store, or deflate for zip", refusal=True)
        bucket = run["assetBucket"]
        client = self.clients.for_bucket(bucket)
        # The inputs by the folder each is archived relative to: one group, except for a single-file
        # asset's own file selected with its companion folders (#2291)
        groups = {}
        for entry in run["inputs"]:
            groups.setdefault(entry.get("baseKey", run["assetBaseKey"]), []).append(entry)
        try:
            include_previews = include_preview_files(config)
            members, empty_dirs = [], []
            for base_key, group in groups.items():
                if config.get("assetVersionId"):
                    pinned = self._pinned_members(run, str(config["assetVersionId"]), base_key, group)
                    found, empty = expand_selection(client, bucket, base_key, [], pinned, include_previews,
                                                    exclude_locations=run.get("excludeLocations"))
                else:
                    entries = []
                    for entry in group:
                        # Exactly one leading '/' is the marker (as for a pinned version, #1977): '//x' is
                        # the key '{base}/x', the one with an empty segment after the location (#2197)
                        key = base_key + entry["relativePrefix"][1:]
                        if entry["relativePrefix"].endswith("/"):
                            entries.append({"type": "folder", "key": key})
                        else:
                            entries.append({"type": "file", "key": key, "versionId": entry.get("versionId")})
                    found, empty = expand_selection(client, bucket, base_key, entries,
                                                    include_preview_files=include_previews,
                                                    exclude_locations=run.get("excludeLocations"))
                held = {m["key"] for m in members}
                members.extend(m for m in found if m["key"] not in held)
                empty_dirs.extend(d for d in empty if d not in empty_dirs)
            members.sort(key=lambda m: m["relativePath"])
            members = filter_patterns(members, config.get("includePatterns"), config.get("excludePatterns"))
            check_members(self.clients.for_bucket, members, CORE_BLOCKED_EXTENSIONS,
                          CORE_BLOCKED_CONTENT_TYPES, empty_dirs)
            enforce_limits(members, None, S3_MAX_OBJECT_BYTES)
            check_archive_fits(members, empty_dirs, archive_format, compression)
        except Refusal as r:
            raise ArchiveFailure(str(r), refusal=True)
        out_bucket, out_dir = run["outputBucket"], run["outputDir"].rstrip("/") + "/"
        name = safe_output_name(config.get("outputFileName") or f"{run.get('assetId', 'asset')}-archive",
                                archive_format)
        self.sink = MultipartSink(self.clients.for_bucket(out_bucket), out_bucket, out_dir + name,
                                  part_size_bytes(estimate_archive_bytes(members, empty_dirs)),
                                  content_type=CONTENT_TYPES[archive_format],
                                  logger=self._sink_logger(), should_stop=lambda: self._stopped)
        try:
            archive_size, files, _ = write_archive(self.clients, members, empty_dirs, self.sink,
                                                   archive_format, compression)
            if self._stopped:
                raise ArchiveFailure(STOPPED)
            self.sink.close()
        except StopRequested:
            self.sink.abort()
            raise ArchiveFailure(STOPPED)
        except BaseException:
            self.sink.abort()
            raise
        return {"status": "succeeded", "archiveKey": out_dir + name, "archiveSizeBytes": archive_size,
                "files": files}

    def run(self):
        mode = self.definition.get("mode")
        try:
            if mode == "zipDownload":
                return self.run_zip_download()
            if mode == "archiveRun":
                return self.run_archive()
            raise ArchiveFailure(GENERIC_FAILURE)
        except ArchiveFailure as f:
            self._record_end(f.reason)
            raise
        except Exception as e:
            self.log(f"zipArchive job failed: {e!r}")
            self._record_end(GENERIC_FAILURE)
            raise ArchiveFailure(GENERIC_FAILURE) from e

    def _record_end(self, reason):
        """A failure of the run. After a SIGTERM (``_stopped``) every failure is the stop's
        consequence (an aborted upload's Complete refused, a part refused): the container records the
        stop and leaves the outcome to the finalizers (#1125 D24); otherwise it records FAILED."""
        if self._stopped:
            self._record_stop()
        else:
            self._record_failure(reason)


def answer_stop(job, sfn_client, task_token, logger=print):
    """After a SIGTERM stop: answer the zipArchive state machine's own token with STOPPED_ERROR
    unless a VAMS stopper recorded the stop (#1125 D26). A Batch terminate outside VAMS otherwise
    leaves the run waiting on the token until its 11-hour timeout, and the job Preparing. The stop
    reason is already recorded (job.stop), so the read-time reconcile shows it. When a VAMS stopper
    recorded the stop, nothing is sent: that stopper ends the run and decides the job (#1125 D24).
    Best-effort: the container is about to exit."""
    if not task_token or job.stop_recorded_by_vams():
        return False
    try:
        sfn_client.send_task_failure(taskToken=task_token, error=STOPPED_ERROR,
                                     cause=(REASON_PREFIX + STOPPED)[:256])
        return True
    except Exception as e:  # nosec B110 - the heartbeat timeout ends the run instead
        logger(f"Could not report the stop on the task token: {e!r}")
        return False


def sigterm_handler(job, on_stop=None):
    """The SIGTERM handler for ``job``. job.stop() answers False while the archive's Complete is in
    flight: the handler then returns, the interrupted call resumes, and the Complete's own path
    decides the outcome. Otherwise it calls ``on_stop`` (answer_stop) and exits 143."""
    def handler(signum, frame):
        if job.stop():
            if on_stop is not None:
                on_stop()
            raise SystemExit(143)
    return handler


def install_sigterm(job, on_stop=None):
    """AWS Batch sends SIGTERM before SIGKILL on terminate (cancel, abort, timeout)."""
    signal.signal(signal.SIGTERM, sigterm_handler(job, on_stop))


def main(argv, environ=os.environ):
    definition = json.loads(argv[1])
    region = environ.get("AWS_REGION")
    sfn = boto3.client("stepfunctions", region_name=region, config=RETRY_CONFIG)
    dynamodb = boto3.resource("dynamodb", region_name=region, config=RETRY_CONFIG)
    job = Job(definition, Clients(definition.get("bucketRegions")), dynamodb)
    task_token = environ.get("TASK_TOKEN", "")
    install_sigterm(job, lambda: answer_stop(job, sfn, task_token))
    started = time.time()
    try:
        with Heartbeat(sfn, [definition.get("externalSfnTaskToken", ""), task_token]):
            result = job.run()
        print(json.dumps({"archive": result, "seconds": round(time.time() - started, 1)}))
        if task_token:
            sfn.send_task_success(taskToken=task_token, output=json.dumps({"status": "Pipeline Success",
                                                                            "archive": result}))
        return 0
    except ArchiveFailure as f:
        print(json.dumps({"archiveFailed": f.reason, "refusal": f.refusal}))
        if task_token:
            sfn.send_task_failure(taskToken=task_token, error="ZipArchivePipelineError",
                                  cause=(REASON_PREFIX + f.reason)[:256])
        return 1
