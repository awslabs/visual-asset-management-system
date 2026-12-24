# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The native CAD worker of the 3D Basic Conversion pipeline: one CAD file to OpenUSD with NVIDIA's
``usd-convert-cad``, in the ``batch-cad`` image only.

``native_cad_entry.py`` (that image's ENTRYPOINT) runs ``batch_entry.main`` with ``Implementation`` below,
so the AWS Batch task hardening, the stop-signal handling and the attempt deadline are the ones every
Batch run has. Nothing in ``lambda.py``, ``batch_entry.py`` or ``size_check.py`` imports this module.
It reuses what ``lambda.py`` already owns (the manifest and input-configuration readers, the S3 clients
for the bucket's Region, the download and the upload, the scrubbed worker environment, the stray-process
reaper, the run document) through ``conversion_service.load_implementation()``.

A run:

1. reads the input configuration and the manifest, and refuses a format the deployment does not accept
   (AutoCAD and Revit need ``ENABLE_AUTOCAD_REVIT_INPUT=true``) and a Revit file of 2 GiB or more, before
   any download;
2. checks the input's size against the task's memory (``cad_formats.check_size``);
3. downloads the input at its own path in the asset, and stages the files that sit beside it (an assembly
   names its components by relative path, and the converter finds them in the folder). This is a bounded
   listing of the input's own folder and the folders below it, never above, leaving out the files of
   assets nested in the asset's location (the manifest's ``assetNestedLocations``) and staging nothing
   when that list is unknown;
4. runs the converter as a subprocess with a fixed argument list, a time limit, an address-space limit, a
   file-size limit, a scrubbed environment and no shell; its output is captured, capped and redacted;
5. succeeds only when the converter exits 0, wrote a non-empty output and reported at least one mesh or
   curve (an assembly whose components were all missing exits 0 with an empty USD). The converter names no
   component it could not find, so ``unresolved`` in the result lists only files of the asset folder that
   could not be staged, never an assembly part absent from the asset;
6. uploads the whole output folder (the layer and its ``Textures/``) and writes ``native-cad-result.json``
   and ``conversion-run.json`` under the run's results folder.
"""

import json
import os
import posixpath
import re
import resource
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import cad_formats
import conversion_service
import referenced_files
import size_check

CONVERTER = "/opt/cad-venv/bin/usd-convert-cad"

# --- limits -----------------------------------------------------------------------------------------

# Files staged beside the input, and their bytes. The assembly's own components are what matters, and a
# folder with more than this is not one assembly.
STAGE_MAX_FILES = referenced_files.DEFAULT_MAX_FILES
STAGE_MAX_TOTAL_BYTES = 8 * 1024 ** 3
# Address space the converter may reserve above the task's memory. It maps its 1.7 GB of libraries and
# reserves large arenas up front: measured, a 3 KB file needs between 4 and 6 GiB of address space and
# crashes with a segmentation fault under 4 GiB, whatever its size.
ADDRESS_SPACE_OVERHEAD_BYTES = 8 * 1024 ** 3
# What of the converter's own output is read back: the first OUTPUT_HEAD_BYTES (a reader error is printed
# early) and the last OUTPUT_READ_BYTES - OUTPUT_HEAD_BYTES (the `Result:` block with the mesh and curve counts
# is printed last, after any number of reader warnings). The file itself is bounded by RLIMIT_FSIZE only.
OUTPUT_READ_BYTES = 4 * 1024 ** 2
OUTPUT_HEAD_BYTES = 1024 ** 2
OUTPUT_CUT_MARK = "\n[... converter output cut ...]\n"
OUTPUT_LOG_CHARS = 4000
# Files named in a result document and in a message.
MAX_RESULT_FILES = 200
MAX_MESSAGE_FILES = 5
MAX_CONVERTER_LINES = 20
RESULT_FILENAME = "native-cad-result.json"
RESULT_SCHEMA = "vams.conversion3dBasic.nativeCad/v1"
# The most the converter's output folder may hold, beyond the disk check: textures of a large assembly.
OUTPUT_MAX_FILES = 5000

PREVIEW_FILE_PATTERN = ".previewFile."


# --- the location rule of another asset's files -------------------------------------------------------
# Repeated from ``backend/backend/common/assetLocations.py``, as the other pipelines do;
# ``tests/test_3dbasic_cad_drift.py`` holds these functions to the core.

def normalize_location(key):
    """The location key in its stored S3 form: no leading ``/``; empty for no location."""
    return (key or "").lstrip("/")


def _is_preview_of(base_key, object_key):
    """Whether ``object_key`` is ``{base_key}.previewFile.{ext}``, a preview directly beside the base key."""
    stem = base_key + PREVIEW_FILE_PATTERN
    if not object_key.startswith(stem):
        return False
    extension = object_key[len(stem):]
    return bool(extension) and "/" not in extension


def contains(location, object_key):
    """Whether an S3 object key belongs to an asset location.

    A folder location contains every key that starts with it, the folder marker
    itself included. A single-file location contains its own key, every key under
    ``{file key}/`` and its own previews. An empty location contains nothing.
    """
    loc = normalize_location(location)
    if not loc or not object_key:
        return False
    if loc.endswith("/"):
        return object_key.startswith(loc)
    return object_key == loc or object_key.startswith(loc + "/") or _is_preview_of(loc, object_key)


def held_by_nested(nested_locations, object_key):
    """Whether a location nested in the asset's own holds ``object_key``."""
    return any(contains(location, object_key) for location in nested_locations or ())


def nested_locations_of_root(manifest, bucket, root_key):
    """The locations of the assets nested in the input's asset root, from the manifest's
    ``assetNestedLocations``: a list (empty when the root has no record, which VAMS writes only for a root
    with something nested), or None when they are not known (the field is absent, or the record's
    ``locations`` is null), in which case nothing beside the input is staged."""
    records = manifest.get("assetNestedLocations") if isinstance(manifest, dict) else None
    if not isinstance(records, list):
        return None
    root = normalize_location(root_key)
    for record in records:
        if not isinstance(record, dict):
            continue
        if record.get("bucket") == bucket and normalize_location(record.get("assetRootS3Key")) == root:
            locations = record.get("locations")
            if not isinstance(locations, list) or not all(isinstance(item, str) for item in locations):
                return None
            return list(locations)
    return []


# --- output redaction -------------------------------------------------------------------------------

_S3_URI = re.compile(r"s3://\S+", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def redact(text, work_dir=""):
    """The converter's output as the run's log and messages carry it: the working directory removed from
    paths, any S3 address replaced, control characters dropped, and the whole cut to ``OUTPUT_LOG_CHARS``."""
    text = text if isinstance(text, str) else ""
    for prefix in {work_dir, os.path.realpath(work_dir)} if work_dir else ():
        if prefix:
            text = text.replace(prefix.rstrip("/") + "/", "").replace(prefix, "")
    text = _S3_URI.sub("s3://<redacted>", text)
    # A line break from the converter would start a new log line that could read as one of ours.
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    text = _CONTROL.sub("", text)
    return text if len(text) <= OUTPUT_LOG_CHARS else text[:OUTPUT_LOG_CHARS] + "..."


_PROBLEM_LINE = re.compile(r"(error|fail|unable|cannot|can't|missing|not found|warning)", re.IGNORECASE)


def converter_problem_lines(text, work_dir=""):
    """At most ``MAX_CONVERTER_LINES`` lines of the converter's output that report a problem, redacted."""
    found = []
    for line in (text or "").splitlines():
        if "status*" in line and "[omni.converter.hoops_log]*status*" in line:
            continue
        if _PROBLEM_LINE.search(line):
            found.append(redact(line, work_dir)[:300])
            if len(found) >= MAX_CONVERTER_LINES:
                break
    return found


# --- staging ----------------------------------------------------------------------------------------

class StageReport:
    """What staging the files beside the input did."""

    def __init__(self):
        self.staged = []
        self.skipped = []  # {"path", "reason"}
        self.total_bytes = 0
        self.note = ""

    def skip(self, path, reason):
        if len(self.skipped) < referenced_files.MAX_RECORDED_SKIPPED:
            self.skipped.append({"path": path, "reason": reason})


def stage_siblings(client, bucket, root_key, input_key, input_relative_path, input_dir, nested_locations,
                   free_disk_bytes, input_bytes, logger=None, max_files=STAGE_MAX_FILES,
                   max_total_bytes=STAGE_MAX_TOTAL_BYTES):
    """Download the files of the input's folder and the folders below it into ``input_dir``, each at its
    own asset-relative path, so the components an assembly names by relative path are found. Returns a
    ``StageReport``.

    ``nested_locations`` is the list of locations of other assets nested in the asset (None when not
    known: then nothing is staged). A key one of them holds, a preview file, a folder marker and a path that
    would leave ``input_dir`` are left out. The files and bytes are bounded by ``max_files`` and
    ``max_total_bytes`` and by the free disk less what the output needs; a file over a bound is recorded as
    skipped, never fatal, and the run's result lists it."""
    report = StageReport()
    if nested_locations is None:
        report.note = ("The locations of other assets stored in this asset are not known, so no file beside "
                       "the input was staged.")
        return report
    directory = posixpath.dirname(input_relative_path)
    prefix = root_key + (directory + "/" if directory else "")
    disk_budget = max(free_disk_bytes - input_bytes * (cad_formats.OUTPUT_DISK_FACTOR + 1)
                      - cad_formats.DISK_HEADROOM_BYTES, 0)
    byte_budget = min(max_total_bytes, disk_budget)
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for entry in page.get("Contents") or []:
            key = entry.get("Key", "")
            relative = key[len(root_key):]
            if key == input_key or not key.startswith(root_key) or key.endswith("/"):
                continue
            if held_by_nested(nested_locations, key):
                continue
            if PREVIEW_FILE_PATTERN in posixpath.basename(key):
                continue
            size = int(entry.get("Size") or 0)
            local = referenced_files.local_path_for(input_dir, relative)
            if local is None:
                report.skip(relative, "its path cannot be staged locally")
                continue
            if len(report.staged) >= max_files:
                report.skip(relative, f"over the limit of {max_files} files staged beside the input")
                continue
            if report.total_bytes + size > byte_budget:
                report.skip(relative, "over the size limit of the files staged beside the input")
                continue
            try:
                os.makedirs(os.path.dirname(local), exist_ok=True)
                client.download_file(bucket, key, local)
            except Exception as e:  # noqa: BLE001 - a sibling that cannot be read is reported, not fatal
                report.skip(relative, f"it could not be read ({type(e).__name__})")
                if logger is not None:
                    logger.warning(f"Could not stage {relative}: {type(e).__name__}")
                try:
                    os.remove(local)
                except OSError:
                    pass
                continue
            report.staged.append(relative)
            report.total_bytes += size
    return report


# --- running the converter --------------------------------------------------------------------------

class ConverterResult:
    def __init__(self, returncode, output, timed_out=False, signal_number=None):
        self.returncode = returncode
        self.output = output
        self.timed_out = timed_out
        self.signal_number = signal_number


def _limits(address_space_bytes, file_size_bytes):
    def apply():  # runs in the child between fork and exec
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if address_space_bytes:
            resource.setrlimit(resource.RLIMIT_AS, (address_space_bytes, address_space_bytes))
        if file_size_bytes:
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_size_bytes, file_size_bytes))
    return apply


def run_converter(argv, work_dir, timeout_seconds, environ, address_space_bytes, file_size_bytes,
                  kill_group=None):
    """Run ``argv`` (a list, never a shell string) in ``work_dir`` with the scrubbed ``environ`` and the
    limits, in its own session; return a ``ConverterResult`` with its capped output. On a timeout the
    whole process group is killed."""
    output_path = os.path.join(work_dir, "converter.out")
    with open(output_path, "wb") as sink:
        # argv is built by cad_formats.build_argv from validated values, one word per element, no shell.
        # preexec_fn applies the resource limits between fork and exec; it is not thread-safe with other
        # threads of the parent, and none runs here (the S3 transfer threads have finished), as in lambda.py.
        process = subprocess.Popen(  # nosec B603
            argv, cwd=work_dir, env=environ, stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
            start_new_session=True, preexec_fn=_limits(address_space_bytes, file_size_bytes))  # nosec B602
        timed_out = False
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            (kill_group or _kill_group)(process)
    output = read_head_and_tail(output_path)
    code = process.returncode
    return ConverterResult(code, output, timed_out, -code if code is not None and code < 0 else None)


def converter_peak_memory_mib():
    """The most resident memory the largest child process of this worker has held, in MiB (None when the
    platform does not report it). The converter is the worker's only child, so after it has exited this is
    its peak. Linux reports kilobytes, macOS bytes."""
    try:
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    except (OSError, ValueError, AttributeError):
        return None
    if not peak:
        return None
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def read_head_and_tail(path, limit=OUTPUT_READ_BYTES, head=OUTPUT_HEAD_BYTES):
    """The converter's output file as text, at most ``limit`` bytes: the whole file when it fits, else its
    first ``head`` bytes and its last ``limit - head`` bytes with a mark between them. The mesh and curve
    counts come last, so a read of the start alone would miss them after a long run of warnings."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            if size <= limit:
                data = handle.read()
            else:
                first = handle.read(head)
                handle.seek(size - (limit - head))
                data = first + OUTPUT_CUT_MARK.encode() + handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def _kill_group(process):
    import signal
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def output_files(export_dir, max_files=OUTPUT_MAX_FILES):
    """Every regular file the converter wrote under ``export_dir`` (relative, sorted). A link, a special
    file or a hard-linked file stops the run, and so does an output of more than ``max_files`` files."""
    found = []
    for root, dir_names, file_names in os.walk(export_dir):
        for name in dir_names + file_names:
            path = os.path.join(root, name)
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode):
                continue
            relative = os.path.relpath(path, export_dir).replace(os.sep, "/")
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError(f"The converter wrote {relative}, which is not a regular file, so the "
                                   f"conversion was stopped.")
            found.append(relative)
            if len(found) > max_files:
                raise RuntimeError(f"The converter wrote more than {max_files} files, so the conversion was "
                                   f"stopped.")
    return sorted(found)


# --- placed references of the USD layers ------------------------------------------------------------

def place_usd_references(export_dir, exported, extension):
    """When the write-back adds a file-name prefix to every output file, the converter's layers still name
    their textures and sub-layers by the unprefixed names. Rewrite the asset paths of each USD layer of the
    export that name another file of the export, the way a loose USD output of the other conversions does.
    A no-op without an extension, without a companion file or without the USD library."""
    import placed_references
    from usd_io import NO_EXTENSION
    if not extension or extension == NO_EXTENSION:
        return 0
    layers = [name for name in exported if name.lower().endswith((".usd", ".usda", ".usdc"))]
    if not layers or len(exported) < 2:
        return 0
    try:
        from pxr import Sdf, UsdUtils
    except ImportError:
        return 0
    names = set(exported)
    changed = 0
    for layer_name in layers:
        layer = Sdf.Layer.FindOrOpen(os.path.join(export_dir, layer_name))
        if layer is None:
            continue
        directory = posixpath.dirname(layer_name)

        def relink(path, _layer_name=layer_name, _directory=directory):
            if not path or "://" in path or path.startswith(("/", "#")):
                return path
            target = posixpath.normpath(posixpath.join(_directory, path[2:] if path.startswith("./") else path))
            if target in names:
                placed = placed_references.placed_relative(_layer_name, target, extension)
                return placed if placed.startswith(("../", "./")) else "./" + placed
            return path

        UsdUtils.ModifyAssetPaths(layer, relink)
        layer.Save()
        changed += 1
    return changed


# --- the run -----------------------------------------------------------------------------------------

_CREO_VERSION_NAME = re.compile(r"\.(prt|asm)\.\d+$", re.IGNORECASE)


def output_stem(input_name):
    """The converted model's name without its extension: the input's name without its extension, and for a
    versioned Creo file (``upper1.prt.16``) without the part extension and the version as well."""
    versioned = _CREO_VERSION_NAME.sub("", input_name)
    return versioned if versioned != input_name else os.path.splitext(input_name)[0]


def _result_document(input_name, input_relative_path, extension, output_name, files, report, stage, stage_note,
                     options, peak_note=None):
    """``native-cad-result.json``: the converter's counts, the files written and the files not staged."""
    shown = files[:MAX_RESULT_FILES]
    document = {
        "schema": RESULT_SCHEMA,
        "input": input_relative_path[:512],
        "inputName": input_name[:256],
        "format": extension,
        "family": cad_formats.family(extension),
        "output": output_name,
        "outputFiles": shown,
        "outputFileCount": len(files),
        "outputFilesTruncated": len(files) > len(shown),
        "converter": {key: report.get(key) for key in ("meshes", "triangles", "curves")},
        "stagedFileCount": len(stage.staged),
        "unresolved": stage.skipped[:MAX_RESULT_FILES],
        "unresolvedCount": len(stage.skipped),
        "options": dict(options or {}),
    }
    if stage_note:
        document["note"] = stage_note
    return document


def _write_result(impl, document):
    location = getattr(impl, "_results_location", None)
    if not location:
        impl.logger.info("No results location for this run; the native CAD result is in the log only")
        return
    bucket, prefix = location
    try:
        impl._s3_client_for_bucket(bucket).put_object(
            Bucket=bucket, Key=prefix + RESULT_FILENAME, Body=json.dumps(document, indent=2).encode("utf-8"),
            ContentType="application/json")
    except Exception as e:  # noqa: BLE001 - the conversion's outcome stands
        impl.logger.warning(f"Could not write {RESULT_FILENAME} ({type(e).__name__})")


def _stage_message(stage):
    count = len(stage.skipped)
    if not count:
        return None
    shown = "; ".join(f"{item['path']} ({item['reason']})" for item in stage.skipped[:MAX_MESSAGE_FILES])
    more = f"; and {count - MAX_MESSAGE_FILES} more" if count > MAX_MESSAGE_FILES else ""
    return f"{count} files of the asset folder were not staged next to the input: {shown}{more}."


def convert_native_cad(data, impl=None, converter=CONVERTER, runner=None, environ=None):
    """Convert the one CAD input a request names to USD and upload the output folder. Returns
    ``{'statusCode': 200, 'body': message or 'Success'}``; raises ``ValueError`` (the run's error, for a
    format, size, option, converter or geometry failure) or ``RuntimeError``. ``impl`` is the module of
    ``lambda.py`` (a fake in tests); ``runner`` replaces ``run_converter`` in tests."""
    impl = impl or conversion_service.load_implementation()
    runner = runner or run_converter
    environ = os.environ if environ is None else environ
    logger = impl.logger
    for key in ("workflowExecutionId", "pipelineExecutionId"):
        value = data.get(key)
        if isinstance(value, str) and value:
            logger.append_keys(**{key: value})
    logger.info("Native CAD conversion request received")

    timer = conversion_service.PhaseTimer()
    peak_memory = None
    timer.phase("head")
    configuration = impl.fetch_input_configuration(data.get("inputConfigurationS3Location", ""))
    output_filetype = (configuration or {}).get("outputType") or data.get("outputType") or ".usdc"
    if isinstance(output_filetype, str) and not output_filetype.startswith("."):
        output_filetype = "." + output_filetype
    output_filetype = str(output_filetype).lower()
    options = cad_formats.CadOptions.from_config(configuration, output_filetype)

    impl._input_asset_root = None
    input_path, output_path, relative_subdir, version_id = impl.resolve_inputs_from_manifest(data)
    manifest = impl.fetch_manifest(data.get("inputManifestS3Location", ""))
    input_bucket, input_key = input_path.replace("s3://", "").split("/", 1)
    output_bucket, output_key = output_path.replace("s3://", "").split("/", 1)
    if input_key.endswith("/"):
        raise ValueError("Input S3 URI cannot be a folder")
    input_name = posixpath.basename(input_key)
    extension = cad_formats.cad_extension(input_key)
    # The format and the switch are checked before anything is downloaded.
    cad_formats.check_format(input_name, extension, environ)
    memory = size_check.memory_limit_bytes()
    if not size_check.task_memory_bytes():
        raise RuntimeError("Native CAD conversion runs on an AWS Batch task only.")

    input_size, input_etag = impl.head_input(input_bucket, input_key, version_id)
    cad_formats.check_size(input_name, extension, input_size, memory, impl._task_vcpu())

    work_dir = tempfile.mkdtemp()
    try:
        timer.phase("download")
        input_dir = os.path.join(work_dir, "input")
        export_dir = os.path.join(work_dir, "export")
        os.makedirs(input_dir)
        os.makedirs(export_dir)
        root_bucket, root_hint = impl._input_asset_root or ("", "")
        root_key, input_relative_path = referenced_files.confinement_root(
            input_key, relative_subdir, root_hint if root_bucket == input_bucket else "")
        local_input = referenced_files.local_path_for(input_dir, input_relative_path)
        if local_input is None:
            raise ValueError(f"Input S3 key {input_key} cannot be staged locally")
        os.makedirs(os.path.dirname(local_input), exist_ok=True)
        impl.download(input_bucket, input_key, local_input,
                      **({"version_id": version_id} if version_id else {}),
                      **({"etag": input_etag} if input_etag and not version_id else {}),
                      expected_size=input_size)

        timer.phase("references")
        nested = None
        if impl._input_asset_root and root_bucket == input_bucket:
            nested = nested_locations_of_root(manifest, root_bucket, impl._input_asset_root[1])
        stage = stage_siblings(
            impl._s3_client_for_bucket(input_bucket), input_bucket, root_key, input_key, input_relative_path,
            input_dir, nested, size_check.free_disk_bytes(work_dir), input_size, logger=logger)
        if stage.skipped:
            logger.warning(f"{len(stage.skipped)} files beside the input were not staged")

        timer.phase("convert")
        output_name = output_stem(input_name) + output_filetype
        argv = cad_formats.build_argv(converter, local_input, os.path.join(export_dir, output_name), options,
                                      extension)
        timeout = max(int(impl.worker_timeout_seconds()), 1)
        result = runner(
            argv, work_dir, timeout, impl.worker_environment(work_dir=work_dir),
            (memory or 0) + ADDRESS_SPACE_OVERHEAD_BYTES,
            size_check.file_size_limit_bytes(size_check.free_disk_bytes(work_dir)))
        peak_memory = converter_peak_memory_mib()
        output_text = result.output or ""
        safe_output = redact(output_text, work_dir)
        report = cad_formats.parse_output(output_text)
        if result.timed_out:
            logger.error(f"The converter was stopped after {timeout} seconds")
            raise conversion_service.WorkerOutOfTime(
                f"The conversion of {input_name} did not finish within {timeout} seconds and was stopped. "
                f"Reduce the model's size and run the conversion again.")
        if result.signal_number == 9:
            raise conversion_service.WorkerKilledForMemory(
                f"The conversion of {input_name} stopped unexpectedly: the converter was killed, which is "
                f"how a task that runs out of memory loses a process. A model larger than the job's memory "
                f"is the usual cause.")
        if result.returncode != 0:
            logger.error(f"The converter exited with status {result.returncode}: {safe_output}")
            if result.signal_number:
                raise RuntimeError(cad_formats.signal_message(input_name, result.signal_number))
            raise ValueError(cad_formats.failure_message(input_name, report, output_text, result.returncode))

        timer.phase("upload")
        exported = output_files(export_dir)
        output_file = os.path.join(export_dir, output_name)
        if output_name not in exported or os.path.getsize(output_file) == 0:
            raise RuntimeError(f"The converter wrote no output for {input_name}.")
        if not cad_formats.has_geometry(report):
            # Exit 0 with an empty USD: an assembly without its components, or a drawing with its curves
            # off. Report it with the files that could not be staged, never as a success.
            problem = converter_problem_lines(output_text, work_dir)
            if problem:
                logger.warning("Converter messages: " + " | ".join(problem))
            document = _result_document(input_name, input_relative_path, extension, output_name, [], report,
                                        stage, stage.note, options)
            document["failed"] = "no geometry"
            _write_result(impl, document)
            raise ValueError(cad_formats.no_geometry_message(input_name, extension, len(stage.skipped), options)
                             + ((" " + stage.note) if stage.note else ""))

        place_usd_references(export_dir, exported, getattr(impl, "_output_path_extension", None))
        output_subdir = impl.output_relative_subdir(relative_subdir, extension, output_filetype)
        if not output_key.endswith("/"):
            output_key += "/"
        output_key = f"{output_key}{output_subdir}"
        # An output with textures is placed in a folder of its own, named after the model, as the other
        # conversions place a multi-file export, so two conversions in one asset folder never share
        # a Textures folder.
        if len(exported) > 1:
            output_key = f"{output_key}{os.path.splitext(output_name)[0]}/"
        for relative_name in exported:
            impl.uploadV2(output_bucket, f"{output_key}{relative_name}", os.path.join(export_dir, relative_name))
        timer.stop()
        document = _result_document(input_name, input_relative_path, extension, output_name, exported, report,
                                    stage, stage.note, options)
        _write_result(impl, document)
        message = _stage_message(stage)
    except Exception as error:  # noqa: BLE001 - recorded, then raised unchanged
        timer.stop()
        impl.write_run_document(conversion_service.run_document(
            size_check.TIER_BATCH, (memory // size_check.MB) if memory else None, impl._task_vcpu(),
            timer.seconds, message=f"{type(error).__name__}: {error}", failed=True,
            peak_memory_mib=peak_memory))
        raise
    finally:
        impl.reap_stray_processes()
        impl.remove_work_dir(work_dir)

    logger.info("Native CAD conversion complete")
    impl.write_run_document({**conversion_service.run_document(
        size_check.TIER_BATCH, (memory // size_check.MB) if memory else None, impl._task_vcpu(), timer.seconds,
        message=message, peak_memory_mib=peak_memory), "nativeCad": {"format": extension, "meshes": report.get("meshes"),
                                         "curves": report.get("curves"), "outputFiles": len(exported)}})
    if message:
        logger.warning(message)
    return {"statusCode": 200, "body": message or "Success"}


class Implementation:
    """What ``batch_entry.main`` calls: the attempt deadline of ``lambda.py`` and this module's ``convert``."""

    def __init__(self, impl=None):
        self._impl = impl

    @property
    def impl(self):
        if self._impl is None:
            self._impl = conversion_service.load_implementation()
        return self._impl

    def remember_attempt_deadline_epoch(self, epoch_seconds):
        self.impl.remember_attempt_deadline_epoch(epoch_seconds)

    def convert(self, data):
        return convert_native_cad(data, self.impl)
