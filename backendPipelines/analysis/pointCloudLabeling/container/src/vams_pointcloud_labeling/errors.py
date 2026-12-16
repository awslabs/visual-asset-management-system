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
EXIT_SIGTERM = 143

# The text of the no-usable-weights failure. The task-token failure and the log carry this same text.
NO_WEIGHTS_MESSAGE = (
    "No usable detection weights are configured for this pipeline. The deployment administrator "
    "can supply weights by setting pipelines.usePointCloudLabeling.weights.models.<architecture>.key "
    "and .sha256 in the deployment configuration, or can turn on the non-commercial pretrained "
    "checkpoints by setting pipelines.usePointCloudLabeling.pretrainedCheckpoints.allowNonCommercial "
    "together with acceptNonCommercialLicenseTerms."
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


def classify_exception(exc):
    """The PclError an arbitrary exception stands for, or the exception itself when it is already one.

    An out-of-memory error from torch or the interpreter becomes exit 15, an import or shared-library
    failure becomes exit 12, an upstream format refusal becomes exit 13, and anything else is exit 1
    with the exception class name in the text.
    """
    if isinstance(exc, PclError):
        return exc
    name = type(exc).__name__
    text = str(exc)
    if isinstance(exc, MemoryError) or name == "OutOfMemoryError" or "out of memory" in text.lower():
        return OutOfMemoryFailure(f"The run ran out of memory ({name}).", error_name=name)
    if isinstance(exc, (ImportError, OSError)) and _looks_like_runtime_failure(exc):
        return GpuRuntimeError(f"The GPU runtime could not be loaded ({name}: {text[:300]}).", error_name=name)
    if name in ("FormatMismatchError", "UnsupportedFormatError"):
        return InputFormatError(text[:500], error_name=name)
    return PclError(f"{name}: {text[:500]}", error_name=name)


def _looks_like_runtime_failure(exc):
    if isinstance(exc, ImportError):
        return True
    text = str(exc).lower()
    return bool(re.search(r"\.so(\.\d+)*\b", text)) or "cuda" in text or "libcu" in text
