# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exit codes and the named failures that carry them."""

import re

EXIT_OK = 0
EXIT_GENERIC = 1
EXIT_NO_WEIGHTS = 10
EXIT_WEIGHTS_NOT_PLAIN = 11
EXIT_GPU_RUNTIME = 12
EXIT_FORMAT_MISMATCH = 13
EXIT_INPUT_TOO_LARGE = 14
EXIT_OUT_OF_MEMORY = 15
EXIT_WEIGHTS_SHA_MISMATCH = 16
EXIT_CLASS_META = 17
EXIT_TILE_PLAN_TOO_LONG = 18
EXIT_SIGTERM = 143

# The text of the no-usable-weights failure. The task-token failure and the log carry this same text.
NO_WEIGHTS_MESSAGE = (
    "No usable detection weights are configured for this pipeline. The deployment administrator "
    "can supply weights by setting pipelines.usePointCloudLabeling.weights.models.<architecture>.key "
    "and .sha256 in the deployment configuration, or can turn on the non-commercial pretrained "
    "checkpoints by setting pipelines.usePointCloudLabeling.pretrainedCheckpoints.allowNonCommercial "
    "together with acceptNonCommercialLicenseTerms."
)

UPSTREAM_MESSAGE = (
    "The detector built into this deployment does not match the pipeline. Ask the deployment administrator "
    "to rebuild the pipeline image."
)

EXPORT_HINT = (
    "Export the trained weights as model.pth, the file the upstream trainer writes with only tensors "
    "and plain containers, not an epoch_*.pth training checkpoint."
)


class PclError(Exception):
    """A failure with a fixed exit code and a short error name for the task-token report."""

    exit_code = EXIT_GENERIC

    def __init__(self, message, error_name=None):
        super().__init__(message)
        self.message = str(message)
        self.error_name = error_name or type(self).__name__


class DefinitionError(PclError):
    """The pipeline definition or the run options are unusable."""


class InputConfinementError(PclError):
    """The input key is not inside the input asset's root."""


class OutputPathError(PclError):
    """The output location cannot be derived without guessing."""


class UpstreamContractError(PclError):
    """The upstream detector does not have a function or attribute this entry point replaces."""


class NoWeightsError(PclError):
    exit_code = EXIT_NO_WEIGHTS


class WeightsNotPlainError(PclError):
    exit_code = EXIT_WEIGHTS_NOT_PLAIN


class GpuRuntimeError(PclError):
    exit_code = EXIT_GPU_RUNTIME


class InputFormatError(PclError):
    exit_code = EXIT_FORMAT_MISMATCH


class InputTooLargeError(PclError):
    exit_code = EXIT_INPUT_TOO_LARGE


class OutOfMemoryFailure(PclError):
    exit_code = EXIT_OUT_OF_MEMORY


class WeightsShaMismatchError(PclError):
    exit_code = EXIT_WEIGHTS_SHA_MISMATCH


class ClassMetaError(PclError):
    exit_code = EXIT_CLASS_META


class TilePlanTooLongError(PclError):
    """The scan is planned as more tiles than the job's remaining time can process (exit 18)."""

    exit_code = EXIT_TILE_PLAN_TOO_LONG


FILE_NAME_LIMIT = 128
_FILE_NAME_UNSAFE = re.compile(r"[\x00-\x1f\x7f]")
_CODE_SAFE = re.compile(r"^[A-Za-z0-9_.]{1,64}$")


def display_file_name(key):
    """The file name of an object key for a message: the last segment, no control characters, bounded."""
    name = _FILE_NAME_UNSAFE.sub("", str(key or "").rsplit("/", 1)[-1])
    return name[:FILE_NAME_LIMIT] or "the input file"


def format_mismatch_message(input_name):
    return (f"The content of {display_file_name(input_name)} does not match its file extension. "
            "Check that the file is a valid point cloud of the type its extension names, then upload it again.")


def unsupported_format_message(input_name):
    return (f"The point cloud format of {display_file_name(input_name)} is not supported. "
            "Supported: .e57, .las, .laz, .ply.")


def input_too_large_message(input_name):
    return (f"{display_file_name(input_name)} is too large for the detector to load into memory, and its "
            "format cannot be processed in tiles. Convert it to LAS, LAZ or E57, which are processed in tiles, "
            "or use a smaller file.")


def tile_plan_too_long_message(input_name, planned_tiles, needed_seconds, available_seconds, at_least=False):
    """The refusal text for a scan whose tile plan cannot finish in the time the job has left."""
    needed = max(1, round(needed_seconds / 60))
    available = max(0, round(available_seconds / 60))
    qualifier = "at least " if at_least else ""
    return (f"{display_file_name(input_name)} covers too much area for one run. It is planned as "
            f"{planned_tiles} tiles, which needs {qualifier}about {needed} more minutes, and the job has "
            f"about {available} minutes left. Crop or split the scan into smaller parts, or lower its "
            "extent, then run the pipeline again.")


def classify_exception(exc, input_name=None):
    """The PclError an arbitrary exception stands for, or the exception itself when it is already one.

    An out-of-memory error from torch or the interpreter becomes exit 15, an import or shared-library
    failure becomes exit 12, an upstream format refusal becomes exit 13, and anything else is exit 1
    with the exception class name in the text. The text of an arbitrary exception is never copied into the
    message: it can carry container paths, bucket names, object keys or upstream internals, and the log
    keeps the traceback. ``input_name`` is the selected file's key or name, shown by its file name only.
    """
    if isinstance(exc, PclError):
        return exc
    name = type(exc).__name__
    text = str(exc)
    if isinstance(exc, MemoryError) or name == "OutOfMemoryError" or "out of memory" in text.lower():
        return OutOfMemoryFailure(f"The run ran out of memory ({name}). Use a smaller file.", error_name=name)
    if isinstance(exc, (ImportError, OSError)) and _looks_like_runtime_failure(exc):
        return GpuRuntimeError(
            f"The GPU runtime could not be loaded ({name}). Ask the deployment administrator to check the "
            "pipeline image and the GPU compute environment.", error_name=name)
    if name == "FormatMismatchError":
        return InputFormatError(format_mismatch_message(input_name), error_name=name)
    if name == "UnsupportedFormatError":
        return InputFormatError(unsupported_format_message(input_name), error_name=name)
    code = _client_error_code(exc)
    detail = f"{name}, {code}" if code else name
    return PclError(f"The run failed with an unexpected error ({detail}). The job log has the details.",
                    error_name=name)


def _client_error_code(exc):
    response = getattr(exc, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return code if isinstance(code, str) and _CODE_SAFE.match(code) else ""


def _looks_like_runtime_failure(exc):
    if isinstance(exc, ImportError):
        return True
    text = str(exc).lower()
    return bool(re.search(r"\.so(\.\d+)*\b", text)) or "cuda" in text or "libcu" in text
