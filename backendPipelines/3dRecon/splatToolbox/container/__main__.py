# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import collections
import json
import os
import shutil
import sys
import subprocess
import boto3
from vams_utils import manifest_io
from vams_utils.aws import s3 as vams_s3
from botocore.config import Config

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

def resolve_output_env(bucket_name: str, object_dir: str, job_name: str) -> tuple:
    """The (S3_OUTPUT, UUID) pair for an output-files prefix, as `main.py` expects them.

    `main.py` writes every output to "{S3_OUTPUT}/{UUID}/..." and rejects an empty UUID, so the pair
    is split to recompose to exactly the given prefix: UUID takes its last segment and S3_OUTPUT
    everything above. Outputs then land at the prefix root, leaving the workflow's output path prefix
    as the only thing that nests them — an execution's output folder is the workflow's choice, not
    the container's. `main.py` interpolates the pair at ~15 sites and is upstream-synced and
    gitignored, so this is the only durable place to fix the layout. UUID is read nowhere else here:
    the DynamoDB metrics writes it keys are all gated on DDB_TABLE_NAME, which VAMS does not set.
    """
    trimmed = str(object_dir or "").strip("/")
    parent, _, leaf = trimmed.rpartition("/")
    return f"s3://{bucket_name}/{parent}", (leaf or job_name)


def output_listing_prefix(s3_output: str, job_uuid: str) -> tuple:
    """The (bucket, key prefix) an (S3_OUTPUT, UUID) pair addresses, as `main.py` joins them.

    Derived from the pair the run was actually given rather than recomputed from the pipeline
    definition, so it cannot name a different place than the one the outputs were written to.
    """
    without_scheme = s3_output[len("s3://"):] if s3_output.startswith("s3://") else s3_output
    bucket_name, _, parent = without_scheme.partition("/")
    key_prefix = "/".join(segment for segment in (parent.strip("/"), job_uuid.strip("/")) if segment)
    return bucket_name, f"{key_prefix}/" if key_prefix else ""


def missing_output_cause(bucket_name: str, key_prefix: str, s3_client):
    """The reason a run that exited 0 wrote nothing, or None when it wrote something or cannot be read.

    Asks for a single key, since the only question is whether the prefix is empty. `main.py` exits 0
    having uploaded nothing whenever its upload steps are skipped, and the workflow's process-output
    step finds no files and records the execution as complete, so exit status alone does not tell an
    operator whether a job that ran for hours produced anything. A listing that FAILS returns None
    rather than a cause: the job role holds `s3:ListBucket` on the asset buckets, so a failure here is
    something other than an empty result, and discarding a finished GPU run over it would cost more
    than the check saves.
    """
    try:
        response = s3_client.list_objects_v2(Bucket=bucket_name, Prefix=key_prefix, MaxKeys=1)
    except Exception as error:
        print(f"Could not list s3://{bucket_name}/{key_prefix} to confirm the run wrote output: "
              f"{error}")
        return None
    if response.get('Contents'):
        return None
    return f"Pipeline exited 0 but wrote no output under s3://{bucket_name}/{key_prefix}"


# Models baked into the image by `build_models_tar.py --bake`, and where the image holds them. The
# image's own MODEL_PATH is where upstream expects a model channel to be mounted; this launch
# sequence repoints MODEL_PATH at the volume it unpacks inputs on, so the baked files are linked
# across into it.
BAKED_MODEL_DIR = '/opt/ml/input/data/model'
BAKED_MODEL_FILES = ('sam2.1_hiera_large.pt',)


def stage_baked_models(model_path: str, baked_dir: str = BAKED_MODEL_DIR) -> list:
    """The baked model files made reachable under the run's MODEL_PATH, by name.

    `remove_background_sam2.py` composes its checkpoint path as `{MODEL_PATH}/sam2.1_hiera_large.pt`,
    which is the image's MODEL_PATH only when nothing has repointed it. The u2net weights need no
    step here: `backgroundremover` reads them from `U2NET_PATH`, which the image sets to where they
    are baked. Linking rather than copying keeps a several-hundred-megabyte checkpoint out of every
    job's startup; the two paths sit on different mounts, so a copy is the fallback for a filesystem
    that refuses the link. A model absent from the image is reported and skipped — only the options
    that consume it are affected, and the rest of the run is unrelated to them.
    """
    staged = []
    for name in BAKED_MODEL_FILES:
        source = os.path.join(baked_dir, name)
        target = os.path.join(model_path, name)
        if not os.path.exists(source):
            print(f"Baked model {name} is not in the image at {source}; the options that use it "
                  f"will fail if they are enabled")
            continue
        if os.path.exists(target):
            print(f"Baked model {name} is already present at {target}")
            staged.append(name)
            continue
        try:
            os.symlink(source, target)
        except OSError as error:
            print(f"Could not link {source} to {target} ({error}); copying instead")
            shutil.copyfile(source, target)
        print(f"Staged baked model {name} at {target}")
        staged.append(name)
    return staged


# Where this launch sequence and `main.py` put the job's input, models and outputs. The job definition
# mounts a volume of the job's own here (`enableWorkspaceVolume` in `batch-gpu-pipeline.ts`), so a
# job never starts with another job's files.
WORK_FOLDER = '/tmp'


def remove_job_files(work_folder: str, entries_at_start) -> list:
    """Delete what the job added to its work folder, by top-level name; the names removed.

    The ECS agent deletes the job's volume only once it cleans up the stopped job, by default three
    hours later, so a job that leaves its inputs and outputs behind takes that disk from the next job
    on the instance. Only entries absent when the job started are removed, so nothing the job did not
    create is touched.
    """
    # shortcut: a job stopped by a timeout, a cancel or the out-of-memory killer never gets here, so
    # its folder waits for the ECS agent's cleanup; shorten ECS_ENGINE_TASK_CLEANUP_WAIT_DURATION on
    # the instances if back-to-back large captures ever run out of disk after such a stop.
    removed = []
    for name in sorted(set(os.listdir(work_folder)) - set(entries_at_start)):
        path = os.path.join(work_folder, name)
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
            removed.append(name)
        except OSError as error:
            print(f"Could not remove {path} from the work folder: {error}")
    return removed


METADATA_SCHEMA_VERSION_GROUPED = 2


def resolve_asset_metadata(metadata_obj: dict) -> dict:
    """The asset-level metadata of an input-metadata envelope, as a flat {key: value} config map.

    The envelope is grouped by asset (`{"schemaVersion": 2, "assets": [...]}`) and holds asset-level
    metadata as each group's `fileKey` "/" record, with database metadata in its own top-level
    section; the legacy `{"VAMS": {...}}` view carries the same values under `assetMetadata`. This
    mirrors `manifestHelper`'s projection rule: the asset scope resolves only from an envelope naming
    exactly ONE asset, since several assets leave no way to tell which one a setting belongs to.
    Anything the envelope cannot supply is reported rather than left to look like an empty asset.
    """
    if not isinstance(metadata_obj, dict):
        return {}

    if metadata_obj.get('schemaVersion') == METADATA_SCHEMA_VERSION_GROUPED and 'assets' in metadata_obj:
        assets = metadata_obj.get('assets') or []
        if len(assets) != 1:
            print(f"No asset metadata applied: the input metadata names {len(assets)} assets, "
                  f"so no single asset's settings can be selected")
            return {}
        for record in (assets[0] or {}).get('files') or []:
            if (record or {}).get('fileKey') == '/':
                return record.get('metadata') or {}
        print("No asset metadata applied: the input metadata carries no asset-level record")
        return {}

    if 'VAMS' in metadata_obj:
        return (metadata_obj.get('VAMS') or {}).get('assetMetadata') or {}

    return metadata_obj


# Ceilings on what a single input archive may extract to. The Batch instance this container runs on has
# one 200 GiB gp3 root volume, and the container's `/tmp` — where `main.py` unpacks every archive — is a
# volume of the job's own on that root volume, which it shares with the operating system, the container
# image and the run's own outputs. The byte ceiling is therefore the volume itself: an archive that
# expands past it cannot fit whatever this code does, so the ceiling refuses no input that could have
# finished, while a ceiling above the volume would bound nothing. Splat and photogrammetry inputs are
# image sets and videos in the tens to hundreds of gigabytes and are admitted up to what the volume
# holds — a capture larger than that needs a larger volume (the launch template block device in
# `batch-gpu-pipeline.ts`), not a larger ceiling. Entry count is a separate failure mode: inode and
# directory-metadata exhaustion, which an archive of millions of near-empty files reaches while
# occupying almost no space. A COLMAP bundle of the largest capture the volume holds — on the order of
# 6,000 frames with masks and per-image sparse records — stays well inside it.
MAX_ARCHIVE_EXTRACTED_BYTES = 200 * 1024 ** 3
MAX_ARCHIVE_ENTRY_COUNT = 1000000


def enforce_archive_extraction_limits(entries,
                                     max_entry_count=MAX_ARCHIVE_ENTRY_COUNT,
                                     max_declared_bytes=MAX_ARCHIVE_EXTRACTED_BYTES):
    """The (entry count, total declared bytes) of an archive, refusing one that exceeds a ceiling.

    Reads only the central-directory metadata `zipfile` has already parsed, so the decision costs no
    disk and no extraction. Entry count is enforced here and only here: an entry has to be listed to be
    extracted at all, and inode exhaustion is reached by entries that each declare almost nothing. The
    declared byte total is an ADVISORY early reject rather than the protection — the sizes are the
    archive's own account of itself — and the ceiling it is measured against is the one
    `ExtractionByteBudget` enforces on the bytes extraction actually produces. Both counters are tested
    as the entries are walked and raise on the entry that crosses a ceiling, so an archive declaring
    millions of entries is refused without the whole list being summed. A `ValueError` is the same
    failure shape as the surrounding zip-slip check.
    """
    total_declared_bytes = 0
    entry_count = 0
    for entry in entries:
        entry_count += 1
        if entry_count > max_entry_count:
            raise ValueError(
                f"Archive entry count exceeds the extraction limit of {max_entry_count} entries")
        total_declared_bytes += _declared_size(entry, 'file_size')
        if total_declared_bytes > max_declared_bytes:
            entry_name = getattr(entry, 'filename', '')
            raise ValueError(
                f"Archive declares more than the extraction limit of {max_declared_bytes} "
                f"bytes, reached at entry '{entry_name}'")
    return entry_count, total_declared_bytes


def _declared_size(entry, attribute: str) -> int:
    """The non-negative byte count an archive entry declares, treating anything unusable as zero."""
    try:
        return max(int(getattr(entry, attribute, 0) or 0), 0)
    except (TypeError, ValueError):
        return 0


class ExtractionByteBudget:
    """The bytes one extraction has actually produced, refusing to let it pass a ceiling.

    Bounds what an archive writes rather than what it says it will write: `metered` wraps the member
    handle the extraction copies from, so every byte counted is a byte on its way into a file on the
    volume, whatever the central directory declared for that entry. The total runs across the whole
    extraction, so a payload split over many entries reaches the same ceiling, and the refusal lands on
    the read that crosses it — part way through a member, with the rest still unwritten.
    """

    def __init__(self, max_bytes=MAX_ARCHIVE_EXTRACTED_BYTES):
        self.max_bytes = max_bytes
        self.extracted_bytes = 0

    def metered(self, member, name=''):
        """The member handle, charging every byte read out of it against this budget."""
        return _MeteredArchiveMember(member, self, name)

    def charge(self, byte_count, name=''):
        self.extracted_bytes += byte_count
        if self.extracted_bytes > self.max_bytes:
            raise ValueError(
                f"Archive extraction exceeds the extraction limit of {self.max_bytes} bytes, "
                f"reached while writing entry '{name}'")


class _MeteredArchiveMember:
    """An archive member handle that charges what it reads to an `ExtractionByteBudget`.

    Covers the read methods an extraction copies with (`read`, `read1`, `readinto`); everything else is
    the member's own.
    """

    def __init__(self, member, budget, name):
        self._member = member
        self._budget = budget
        self._name = name

    def read(self, *args, **kwargs):
        data = self._member.read(*args, **kwargs)
        self._budget.charge(len(data), self._name)
        return data

    def read1(self, *args, **kwargs):
        data = self._member.read1(*args, **kwargs)
        self._budget.charge(len(data), self._name)
        return data

    def readinto(self, buffer):
        byte_count = self._member.readinto(buffer)
        self._budget.charge(byte_count or 0, self._name)
        return byte_count

    def __enter__(self):
        self._member.__enter__()
        return self

    def __exit__(self, *exception):
        return self._member.__exit__(*exception)

    def __getattr__(self, attribute):
        return getattr(self._member, attribute)


_MEMBER_OPEN_UNSHADOWED = object()


def extract_within_limits(archive, extractall, *args, **kwargs):
    """One archive extraction, bounded by the entry ceiling and by the bytes it actually writes.

    The byte ceiling is charged against the member handles the extraction copies from, by shadowing
    `open` on the archive being extracted for the duration of the call: `zipfile` reads a member through
    it and writes what it reads to the target file, so the running total is the extraction's real
    footprint on the volume rather than the central directory's account of what that footprint will be.
    Shadowing the one archive rather than `ZipFile` leaves every other archive and every read that is
    not this extraction unmetered. Each extraction carries its own budget: `main.py` unpacks into a
    single temp directory under `DATASET_PATH`, so what the volume has to hold is the largest single
    extraction rather than the sum of them.
    """
    enforce_archive_extraction_limits(archive.infolist())
    budget = ExtractionByteBudget(MAX_ARCHIVE_EXTRACTED_BYTES)
    unmetered_open = archive.open
    shadowed_open = archive.__dict__.get('open', _MEMBER_OPEN_UNSHADOWED)

    def metered_open(name, *open_args, **open_kwargs):
        return budget.metered(unmetered_open(name, *open_args, **open_kwargs),
                              getattr(name, 'filename', name))

    archive.open = metered_open
    try:
        return extractall(*args, **kwargs)
    finally:
        if shadowed_open is _MEMBER_OPEN_UNSHADOWED:
            archive.__dict__.pop('open', None)
        else:
            archive.open = shadowed_open


FAILURE_CAUSE_MAX_LENGTH = 256


def failure_cause(error, gpu_out_of_memory=False) -> str:
    """The `SendTaskFailure` cause for a failed `main.py` run, within the length the peer pipelines use.

    Carries the exit status rather than the launched command: the command is the launcher source, which
    would fill the whole cause and leave the status out of it. A run whose output reported a GPU
    out-of-memory error says so, with the model and Gaussian cap it ran with. It names no stage:
    reconstruction, background removal and object erasure also run on the GPU before training does.
    """
    status = getattr(error, 'returncode', 'unknown')
    if gpu_out_of_memory:
        cause = (f"The GPU ran out of memory (exit status {status}, model "
                 f"{os.environ.get('MODEL', 'splatfacto')}, NUM_GAUSSIANS "
                 f"{os.environ.get('NUM_GAUSSIANS', 'unset')}). Lower NUM_GAUSSIANS (splatfacto-mcmc), "
                 f"use fewer or smaller images, or a GPU with more memory.")
    else:
        cause = f"Pipeline execution failed with exit status {status}"
    return cause[:FAILURE_CAUSE_MAX_LENGTH]


# What PyTorch and CUDA print when a GPU allocation fails. Every GPU stage runs under `main.py`, so its
# output reaches this process through `_run_streaming`.
GPU_OUT_OF_MEMORY_MARKERS = ("CUDA out of memory", "torch.OutOfMemoryError", "CUDA error: out of memory")

# Enough lines to carry a Python traceback plus the output that preceded it. Bounded because a job that
# prints a progress line per step would otherwise grow this process's memory for the whole run, and the
# failure message needs the END of the output, not all of it.
_TAIL_LINES = 80
# A single line can be arbitrarily long (a full command echo, a serialized tensor shape), so the line
# bound above is only a real memory bound with a per-line one beside it.
_TAIL_LINE_CHARS = 2000


def _run_streaming(cmd, env=None, cwd=None, tail_lines=_TAIL_LINES):
    """Run `cmd`, streaming its output onward while keeping a bounded copy of the tail.

    Returns `(returncode, tail_text, gpu_out_of_memory)`.

    The helper the NVIDIA inference containers carry (`backendPipelines/CLAUDE.md`, "Capturing a Child
    Process's Output"), with one addition: `gpu_out_of_memory` is True when any line of the output
    carried one of GPU_OUT_OF_MEMORY_MARKERS. Every line is checked, because the error can be followed
    by more output than the tail holds.

    One pipe, drained incrementally as the child writes, which keeps the live log and still leaves this
    process holding the tail. Reading before waiting is what keeps a full pipe buffer from blocking the
    child. stderr is merged into stdout because with two pipes and a single reader the unread pipe is
    exactly the one that fills.
    """
    tail = collections.deque(maxlen=tail_lines)
    gpu_out_of_memory = False
    proc = subprocess.Popen(  # nosemgrep: dangerous-subprocess-use-audit
        cmd, env=env, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )  # nosemgrep: dangerous-subprocess-use-audit
    try:
        for raw in iter(lambda: proc.stdout.readline(), b""):
            # errors="replace": container output can carry non-UTF-8 bytes, and a decode error must not
            # abort a run whose real work already succeeded.
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            # Forwarded to this process's stdout so CloudWatch still receives the child's output.
            print(line, flush=True)
            if line.strip():
                tail.append(line[:_TAIL_LINE_CHARS])
            if not gpu_out_of_memory and any(marker in line for marker in GPU_OUT_OF_MEMORY_MARKERS):
                gpu_out_of_memory = True
    finally:
        if proc.stdout:
            proc.stdout.close()
        proc.wait()
    return proc.returncode, "\n".join(tail), gpu_out_of_memory


def gaussian_cap_cause(value):
    """Why a NUM_GAUSSIANS setting cannot cap training, or None when it can or is not set.

    `main.py` reads the value with `int()` only when training starts, after camera reconstruction, so a
    value it cannot read is refused before the run starts instead.
    """
    if value is None:
        return None
    text = str(value).strip()
    if text.isascii() and text.isdigit() and int(text) > 0:
        return None
    return f"NUM_GAUSSIANS must be a positive whole number of Gaussians, not {text[:40]!r}"


# What a plain capture holds: images or videos and nothing a run can resume or export from. Files an
# operating system adds to an archive are not counted either way.
CAPTURE_VIDEO_EXTENSIONS = ('.mov', '.mp4')
CAPTURE_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.tif', '.tiff', '.bmp', '.webp', '.heic')
_ARCHIVE_NOISE_NAMES = ('thumbs.db', 'desktop.ini')

# Bounds on reading an input archive's listing: the bytes fetched per request and the requests made.
ARCHIVE_LISTING_RANGE_BYTES = 1024 * 1024
ARCHIVE_LISTING_MAX_REQUESTS = 64


def switch_is_off(value) -> bool:
    """True when a RUN_RECON / RUN_TRAIN setting turns the step off, as `main.py` reads it."""
    return value is not None and str(value).strip().lower() == 'false'


def is_plain_capture(filename: str, archive_names=None) -> bool:
    """True only when the input is certainly a fresh capture: a video, or an archive of images and videos.

    `archive_names` is the listing of a `.zip` input, or None when it could not be read. Anything this
    cannot classify — an unreadable listing, an archive with any other file (a COLMAP reconstruction,
    a model archive) — is not a plain capture, so the run goes ahead as it would have.
    """
    name = (filename or '').lower()
    if name.endswith(CAPTURE_VIDEO_EXTENSIONS):
        return True
    if not name.endswith('.zip') or archive_names is None:
        return False
    capture_files = 0
    for entry in archive_names:
        entry = entry.replace('\\', '/')
        if entry.endswith('/'):
            continue
        segments = entry.lower().split('/')
        base = segments[-1]
        if '__macosx' in segments or base.startswith('.') or base in _ARCHIVE_NOISE_NAMES:
            continue
        if not base.endswith(CAPTURE_IMAGE_EXTENSIONS + CAPTURE_VIDEO_EXTENSIONS):
            return False
        capture_files += 1
    return capture_files > 0


def both_steps_off_cause(run_recon, run_train, filename: str, archive_names=None):
    """Why a run with camera reconstruction and splat training both off cannot run, or None when it can.

    With both off `main.py` only exports, from a COLMAP reconstruction or model archive in the input.
    On a plain capture it never ends: its component loop repeats `VideoToImages` without advancing.
    """
    if not (switch_is_off(run_recon) and switch_is_off(run_train)):
        return None
    if not is_plain_capture(filename, archive_names):
        return None
    return ("RUN_RECON and RUN_TRAIN are both off and the input holds only images or video, so there is "
            "nothing to export. Turn on at least one of them, or use an input with an earlier run's "
            "archive.")


class _S3RangeReader:
    """A read-only, seekable view of one S3 object that fetches bounded byte ranges on demand."""

    def __init__(self, s3_client, bucket_name, object_key, version_id=''):
        self._client = s3_client
        self._location = {'Bucket': bucket_name, 'Key': object_key}
        if version_id:
            self._location['VersionId'] = version_id
        self._size = int(s3_client.head_object(**self._location)['ContentLength'])
        self._position = 0
        self._buffer_start = 0
        self._buffer = b''
        self._requests = 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self._position

    def seek(self, offset, whence=os.SEEK_SET):
        if whence == os.SEEK_CUR:
            offset += self._position
        elif whence == os.SEEK_END:
            offset += self._size
        self._position = max(0, offset)
        return self._position

    def _fetch(self, start, end):
        if self._requests >= ARCHIVE_LISTING_MAX_REQUESTS:
            raise OSError("too many range requests while listing the input archive")
        self._requests += 1
        return self._client.get_object(Range=f"bytes={start}-{end - 1}", **self._location)['Body'].read()

    def read(self, size=-1):
        end = self._size if size is None or size < 0 else min(self._size, self._position + size)
        if end <= self._position:
            return b''
        buffered_end = self._buffer_start + len(self._buffer)
        if not (self._buffer_start <= self._position and end <= buffered_end):
            # A zip listing is read from its end, so a miss also fetches the bytes before the request.
            start = max(0, min(self._position, end - ARCHIVE_LISTING_RANGE_BYTES))
            self._buffer = self._fetch(start, max(end, min(self._size, start + ARCHIVE_LISTING_RANGE_BYTES)))
            self._buffer_start = start
        offset = self._position - self._buffer_start
        data = self._buffer[offset:offset + (end - self._position)]
        self._position += len(data)
        return data


def input_archive_names(bucket_name: str, object_key: str, version_id: str = '', s3_client=None):
    """The entry names of a `.zip` input, read from its central directory by range requests.

    None when the object is not a `.zip`, or its listing cannot be read; the caller then makes no
    decision from it.
    """
    if not (object_key or '').lower().endswith('.zip'):
        return None
    import zipfile
    try:
        reader = _S3RangeReader(s3_client or vams_s3.client_for_bucket(bucket_name),
                                bucket_name, object_key, version_id)
        with zipfile.ZipFile(reader) as archive:
            return archive.namelist()
    except Exception as e:
        print(f"Could not list the input archive ({type(e).__name__}); continuing without its listing")
        return None


# `main.py` extracts the input archive through `zipfile.ZipFile.extractall`, at more than one site and
# entirely inside the upstream-synced source tree. It runs as a child process, so the child installs
# the limits around that method before executing the script: the wrapper is what applies
# extract_within_limits to every extraction, wherever upstream performs it, so the entry ceiling and the
# running total of extracted bytes cover each one. `run_path` with `run_name='__main__'` reproduces
# `python main.py` — it sets `sys.argv[0]` and `__file__` to the script and puts its directory first on
# `sys.path`, which is what `main.py` resolves `config.json` and its sibling modules against. The entry
# module loads under its own name, so `main()` does not re-run.
# The definition's bucket name -> Region map, handed to main.py's process through its environment
# (the launcher runs it in a fresh interpreter, so the registration here does not carry over).
BUCKET_REGIONS_ENV = 'VAMS_BUCKET_REGIONS'
# The input object and the version the run reads it at ({"bucket", "key", "versionId"}), handed to
# main.py's process the same way.
INPUT_VERSION_ENV = 'VAMS_INPUT_VERSION'


def install_region_routing_s3_clients(bucket_regions_json: str, input_version_json: str = '') -> dict:
    """Route the upstream `main.py`'s bare `boto3.client('s3')` through vams_utils' per-bucket clients.

    `main.py` downloads S3_INPUT and uploads to S3_OUTPUT with `boto3.client('s3')` -- a client for
    the job's own Region. Either bucket may be in another Region (the pipeline definition's
    bucketRegions names which); a request for such a bucket signed for this Region succeeds only
    through botocore's redirect-on-error, one failed round trip per bucket per process. `main.py` is
    upstream-synced, so the fix lives here: the launcher calls this in main.py's process before it
    runs, and from then on a `boto3.client('s3')` call that pins neither a Region nor an endpoint
    returns a client whose every call runs on the client for the Region of the bucket it names. The
    same client reads the input at the version the run was launched on (``input_version_json``), so
    main.py's `download_file` of S3_INPUT reads that version. Any other client (another service, an
    explicit Region) is built exactly as asked. Returns the registered map."""
    bucket_regions = json.loads(bucket_regions_json) if bucket_regions_json else {}
    vams_s3.register_bucket_regions(bucket_regions)
    input_version = json.loads(input_version_json) if input_version_json else {}
    vams_s3.register_input_version(input_version.get('bucket'), input_version.get('key'),
                                   input_version.get('versionId'))
    if bucket_regions or input_version.get('versionId'):
        original_client = boto3.client

        def routing_client(service_name, *args, **kwargs):
            if (service_name == 's3' and not args
                    and not kwargs.get('region_name') and not kwargs.get('endpoint_url')):
                return vams_s3.region_routing_client()
            return original_client(service_name, *args, **kwargs)

        boto3.client = routing_client
        print(f"S3 requests signed per bucket Region: {bucket_regions}; "
              f"input version: {input_version.get('versionId') or 'current'}")
    return bucket_regions


_GUARDED_MAIN_LAUNCHER = """
import importlib.util
import os
import runpy
import zipfile

_spec = importlib.util.spec_from_file_location('vams_container_entry', {entry_path!r})
_entry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_entry)

_extractall = zipfile.ZipFile.extractall


def _limited_extractall(self, *args, **kwargs):
    return _entry.extract_within_limits(self, _extractall.__get__(self), *args, **kwargs)


zipfile.ZipFile.extractall = _limited_extractall
_entry.install_region_routing_s3_clients(os.environ.get(_entry.BUCKET_REGIONS_ENV, ''),
                                         os.environ.get(_entry.INPUT_VERSION_ENV, ''))
print('Archive extraction limits active: %d extracted bytes / %d entries'
      % (_entry.MAX_ARCHIVE_EXTRACTED_BYTES, _entry.MAX_ARCHIVE_ENTRY_COUNT))
runpy.run_path({script_path!r}, run_name='__main__')
"""


# Config keys this launch sequence owns. They are members of the runtime allowlist, but the values
# offered for them arrive from an asset's own metadata and from a template's config body, both of
# which an operator edits: `LOCAL_DEBUG` turns off the input download and every output upload while
# the run still exits 0, `CODE_PATH` moves the directory `main.py` resolves its scripts and
# checkpoints against, and `TASK_TOKEN` is the workflow callback. The input and output pair is set
# further down from the pipeline definition. A value offered for any of these is dropped rather than
# applied, so the allowlist being upstream-synced does not decide what an asset can reach.
RESERVED_CONFIG_KEYS = frozenset({
    'CODE_PATH',
    'DATASET_PATH',
    'MODEL_PATH',
    'LOCAL_DEBUG',
    'TASK_TOKEN',
    'S3_INPUT',
    'S3_OUTPUT',
    'UUID',
    'FILENAME',
})


class ConfigAllowlistError(RuntimeError):
    """The runtime allowlist `config.json` could not be read, so no config key can be exported."""


def set_config_parameters(params: dict, metadata: dict):
    """
    Set environment variables for valid config parameters.
    Metadata takes priority over parameters if both exist.
    """
    # The runtime allowlist decides which keys may be exported. Without it there is no way to tell a
    # legal setting from an arbitrary metadata key, so the launch stops here instead of running on
    # upstream defaults and reporting success.
    allowlist_path = os.path.abspath('config.json')
    try:
        with open(allowlist_path, 'r') as f:
            allowlist = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigAllowlistError(
            f"Could not load the config allowlist at {allowlist_path}: {e}") from e
    if not isinstance(allowlist, dict):
        raise ConfigAllowlistError(
            f"The config allowlist at {allowlist_path} is not a JSON object")
    config_keys = set(allowlist.keys())

    params = params if isinstance(params, dict) else {}
    metadata = metadata if isinstance(metadata, dict) else {}
    print(f"Input parameters: {params}")
    print(f"Input metadata: {metadata}")

    # Combine with metadata priority
    combined = {**params, **metadata}
    print(f"Combined parameters and metadata: {combined}")
    
    # Set environment variables for valid config keys only
    for key, value in combined.items():
        if key in RESERVED_CONFIG_KEYS:
            # The key without its value: one of these is the workflow callback token
            print(f"Skipping {key} (set by the container, not by an input)")
        elif key in config_keys:
            os.environ[key] = str(value)
            source = "metadata" if key in metadata else "parameters"
            print(f"Set config {key}={value} (from {source})")
        else:
            print(f"Skipping {key}={value} (not in config.json)")


# Environment variable prefixes the launch summary lists, and the variables under them whose values it
# prints. Every other listed variable is printed by name alone.
LAUNCH_ENV_PREFIXES = ('INPUT_', 'VAMS_', 'AWS_', 'TASK_')
LAUNCH_ENV_VALUES_PRINTED = frozenset({
    'AWS_REGION',
    'AWS_DEFAULT_REGION',
    'AWS_BATCH_JOB_ID',
    'AWS_BATCH_JOB_ATTEMPT',
})


def definition_argument_summary(argument: str) -> str:
    """How the pipeline definition argument was passed: a file path, or inline JSON and its top-level keys."""
    argument = argument.strip()
    if argument.startswith('/') and argument.endswith('.json'):
        return f"file path {argument}"
    try:
        parsed = json.loads(argument)
    except ValueError:
        return f"inline text of {len(argument)} characters that is not valid JSON"
    if isinstance(parsed, dict):
        return f"inline JSON with keys {list(parsed)}"
    return f"inline JSON {type(parsed).__name__}"


def print_launch_inputs(argv, environ):
    """Print the shape of the launch inputs rather than their contents.

    The argument count, how the pipeline definition argument was passed (an inline definition by its
    top-level keys), and the names of the environment variables under LAUNCH_ENV_PREFIXES, with a value
    only for the variables LAUNCH_ENV_VALUES_PRINTED names.
    """
    print(f"Command line arguments: {len(argv)}")
    if len(argv) >= 2 and argv[1].strip():
        print(f"Pipeline definition argument: {definition_argument_summary(argv[1])}")
    print("Environment variables:")
    for key in sorted(environ):
        if not key.startswith(LAUNCH_ENV_PREFIXES):
            continue
        if key in LAUNCH_ENV_VALUES_PRINTED:
            print(f"  {key}={environ[key]}")
        else:
            print(f"  {key}")


def main():
    print_launch_inputs(sys.argv, os.environ)

    # Try to get pipeline definition from command line or environment
    pipeline_json = None
    if len(sys.argv) >= 2 and sys.argv[1].strip():
        arg = sys.argv[1].strip()
        # Check if it's a file path
        if arg.startswith('/') and arg.endswith('.json'):
            print(f"Reading pipeline definition from file: {arg}")
            try:
                with open(arg, 'r') as f:
                    pipeline_json = f.read()
                print(f"Successfully read pipeline definition from file")
            except Exception as e:
                print(f"Error reading pipeline file {arg}: {e}")
                sys.exit(1)
        else:
            pipeline_json = arg
            print(f"Using pipeline definition from command line argument")
    elif os.environ.get('PIPELINE_DEFINITION'):
        pipeline_json = os.environ['PIPELINE_DEFINITION']
        print(f"Using pipeline definition from PIPELINE_DEFINITION environment variable")
    
    if not pipeline_json:
        print("Error: No pipeline definition provided in arguments or environment")
        sys.exit(1)
    
    # Parse the VAMS pipeline JSON
    try:
        pipeline_def = json.loads(pipeline_json)
        print(f"Successfully parsed pipeline definition")
    except json.JSONDecodeError as e:
        print(f"Failed to parse pipeline definition as JSON: {e}")
        print(f"Pipeline definition length: {len(pipeline_json)} characters")
        sys.exit(1)
    
    # The pipeline definition carries the metadata + input-configuration S3 locations; read each from S3
    input_metadata_s3_location = pipeline_def.get('inputMetadataS3Location', '')
    input_configuration_s3_location = pipeline_def.get('inputConfigurationS3Location', '')
    print(f"Input metadata S3 location: {input_metadata_s3_location}")
    print(f"Input configuration S3 location: {input_configuration_s3_location}")

    metadata_obj = manifest_io.fetch_metadata(input_metadata_s3_location)
    input_parameters_obj = manifest_io.fetch_input_configuration(input_configuration_s3_location)

    # Config settings come from the envelope's asset-level metadata (see resolve_asset_metadata).
    metadata_config = resolve_asset_metadata(metadata_obj)
    print(f"Asset metadata settings: {metadata_config}")

    # Store for main.py access
    if metadata_obj:
        os.environ['VAMS_INPUT_METADATA'] = json.dumps(metadata_obj)
    if input_parameters_obj:
        os.environ['VAMS_INPUT_PARAMETERS'] = json.dumps(input_parameters_obj)

    # Set config parameters from metadata and parameters (metadata takes priority)
    set_config_parameters(input_parameters_obj, metadata_config)

    # A Gaussian cap main.py cannot read would otherwise fail the run only after camera reconstruction.
    gaussian_cap_failure = gaussian_cap_cause(os.environ.get('NUM_GAUSSIANS'))
    if gaussian_cap_failure:
        print(gaussian_cap_failure)
        if pipeline_def.get('externalSfnTaskToken'):
            sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'],
                                      config=retry_config)
            sfn_client.send_task_failure(taskToken=pipeline_def['externalSfnTaskToken'],
                                         error='Pipeline Failure',
                                         cause=gaussian_cap_failure[:FAILURE_CAUSE_MAX_LENGTH])
        sys.exit(1)
    
    # Extract the input file information from the first stage
    if not pipeline_def.get('stages') or len(pipeline_def['stages']) == 0:
        print("Error: No stages found in pipeline definition")
        sys.exit(1)
    
    stage = pipeline_def['stages'][0]
    input_file = stage.get('inputFile', {})
    output_files = stage.get('outputFiles', {})

    # Regions of the asset buckets this job reads and writes (empty for the deployment Region): this
    # process signs its own S3 calls per bucket, and main.py's process installs the same map.
    bucket_regions = pipeline_def.get('bucketRegions') or {}
    vams_s3.register_bucket_regions(bucket_regions)
    os.environ[BUCKET_REGIONS_ENV] = json.dumps(bucket_regions)
    
    if not input_file or not output_files:
        print("Error: Missing inputFile or outputFiles in stage")
        sys.exit(1)
    
    # The input is read at the version the run was launched on. A version deleted since fails the run
    # here, naming it, rather than inside main.py with a generic startup error.
    input_version_id = input_file.get('versionId') or ''
    os.environ[INPUT_VERSION_ENV] = json.dumps({'bucket': input_file['bucketName'], 'key': input_file['objectKey'],
                                                'versionId': input_version_id})
    missing_version_cause = vams_s3.input_version_missing_cause(
        input_file['bucketName'], input_file['objectKey'], input_version_id)
    if missing_version_cause:
        print(missing_version_cause)
        if pipeline_def.get('externalSfnTaskToken'):
            sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'],
                                      config=retry_config)
            sfn_client.send_task_failure(taskToken=pipeline_def['externalSfnTaskToken'],
                                         error='Pipeline Failure',
                                         cause=missing_version_cause[:FAILURE_CAUSE_MAX_LENGTH])
        sys.exit(1)

    # With both steps off main.py only exports; on a plain capture it would loop until the job timeout.
    if switch_is_off(os.environ.get('RUN_RECON')) and switch_is_off(os.environ.get('RUN_TRAIN')):
        steps_off_failure = both_steps_off_cause(
            os.environ.get('RUN_RECON'), os.environ.get('RUN_TRAIN'), input_file['objectKey'],
            input_archive_names(input_file['bucketName'], input_file['objectKey'], input_version_id))
        if steps_off_failure:
            print(steps_off_failure)
            if pipeline_def.get('externalSfnTaskToken'):
                sfn_client = boto3.client('stepfunctions', region_name=os.environ['AWS_REGION'],
                                          config=retry_config)
                sfn_client.send_task_failure(taskToken=pipeline_def['externalSfnTaskToken'],
                                             error='Pipeline Failure',
                                             cause=steps_off_failure[:FAILURE_CAUSE_MAX_LENGTH])
            sys.exit(1)

    # Set environment variables that main.py expects
    os.environ['S3_INPUT'] = f"s3://{input_file['bucketName']}/{input_file['objectKey']}"
    os.environ['FILENAME'] = input_file['objectKey'].split('/')[-1]

    # S3_OUTPUT + UUID recompose to the output-files prefix (see resolve_output_env), so outputs land
    # at its root and only the workflow's output path prefix nests them.
    os.environ['S3_OUTPUT'], os.environ['UUID'] = resolve_output_env(
        output_files['bucketName'], output_files['objectDir'],
        pipeline_def.get('jobName', 'pipeline-job'))

    # Force the correct paths for Batch environment
    os.environ['AWS_BATCH_JOB_ID'] = 'vams-batch-job'
    os.environ['DATASET_PATH'] = '/tmp/input/train'
    os.environ['MODEL_PATH'] = '/tmp/input/model'
    
    # Don't set MODEL_INPUT - this will skip model download in main.py
    # The container has pre-built models that should work

    # Create required directories
    os.makedirs('/tmp/input/train', exist_ok=True)
    os.makedirs('/tmp/input/model', exist_ok=True)

    # Make the models baked into the image reachable under this run's MODEL_PATH
    stage_baked_models(os.environ['MODEL_PATH'])

    # Create empty models.tar.gz so untar_gz doesn't fail
    import tarfile
    models_path = '/tmp/input/model/models.tar.gz'
    # Check if the file already exists to avoid creating it twice
    if not os.path.exists(models_path):
        with tarfile.open(models_path, 'w:gz') as tar:
            pass  # Create empty tar.gz file
        print(f"Created empty models.tar.gz at {models_path}")
    else:
        print(f"models.tar.gz already exists at {models_path}, skipping creation")
    
    print(f"Starting Splat Toolbox pipeline for: {os.environ['FILENAME']}")
    print(f"Model path: {os.environ['MODEL_PATH']}")
    print(f"Dataset path: {os.environ['DATASET_PATH']}")
    print(f"S3_INPUT: {os.environ['S3_INPUT']}")
    print(f"S3_OUTPUT: {os.environ['S3_OUTPUT']}")
    print(f"UUID: {os.environ['UUID']}")
    
    # Get task token for callback
    task_token = pipeline_def.get('externalSfnTaskToken', '')
    
    # Add the code path to Python path so main.py can import pipeline
    env = os.environ.copy()
    env['PYTHONPATH'] = '/opt/ml/code'
    
    # Call the existing main.py from the directory, under the archive extraction limits
    gpu_out_of_memory = False
    try:
        print("Starting main.py with real-time output...")
        launcher = _GUARDED_MAIN_LAUNCHER.format(
            entry_path=os.path.abspath(__file__), script_path='main.py')
        returncode, _, gpu_out_of_memory = _run_streaming([sys.executable, '-c', launcher],
                                                          env=env, cwd='/opt/ml/code')
        if returncode != 0:
            raise subprocess.CalledProcessError(returncode, 'main.py')
        print("Pipeline completed successfully")

        # A zero exit status does not mean the run uploaded anything (see missing_output_cause)
        region = os.environ['AWS_REGION']
        output_bucket, output_prefix = output_listing_prefix(
            os.environ['S3_OUTPUT'], os.environ['UUID'])
        no_output_cause = missing_output_cause(
            output_bucket, output_prefix, vams_s3.client_for_bucket(output_bucket))
        if no_output_cause:
            print(no_output_cause)
            if task_token:
                print("Sending failure callback with task token")
                sfn_client = boto3.client('stepfunctions', region_name=region, config=retry_config)
                sfn_client.send_task_failure(
                    taskToken=task_token,
                    error='Pipeline Failure',
                    cause=no_output_cause[:FAILURE_CAUSE_MAX_LENGTH]
                )
                print("Failure callback sent")
            sys.exit(1)

        # Send success callback if task token exists
        if task_token:
            print(f"Sending success callback with task token")
            sfn_client = boto3.client('stepfunctions', region_name=region, config=retry_config)
            sfn_client.send_task_success(
                taskToken=task_token,
                output=json.dumps({'status': 'Pipeline Success'})
            )
            print("Success callback sent")
        
        sys.exit(0)
    except subprocess.CalledProcessError as e:
        print(f"Pipeline failed: {e}")
        
        # Send failure callback if task token exists
        if task_token:
            print(f"Sending failure callback with task token")
            region = os.environ['AWS_REGION']
            sfn_client = boto3.client('stepfunctions', region_name=region, config=retry_config)
            sfn_client.send_task_failure(
                taskToken=task_token,
                error='Pipeline Failure',
                cause=failure_cause(e, gpu_out_of_memory)
            )
            print("Failure callback sent")
        
        sys.exit(1)


def run(work_folder: str = WORK_FOLDER):
    """Run the job, then delete what it added to its work folder, whether it succeeded or not."""
    entries_at_start = os.listdir(work_folder)
    print(f"Work folder {work_folder} at job start: {len(entries_at_start)} entries "
          f"{sorted(entries_at_start)[:20]}")
    try:
        main()
    finally:
        removed = remove_job_files(work_folder, entries_at_start)
        print(f"Removed {len(removed)} entries this job added to {work_folder}")


if __name__ == "__main__":
    run()
