# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Operator weights: resolve, download, verify, inspect without unpickling, read the class names.

The weights file is the deployer's. It is fetched from a key the deployer configured, checked against the
SHA-256 the deployer configured, inspected for anything beyond tensors and plain containers, and only then
loaded with weights-only unpickling on the CPU.
"""

import importlib
import os
import re
from dataclasses import dataclass, field

from .errors import (EXPORT_HINT, NO_WEIGHTS_MESSAGE, ClassMetaError, NoWeightsError, WeightsNotPlainError,
                     WeightsShaMismatchError)

ORIGIN_OPERATOR = "operator"
ORIGIN_OPTIN = "pretrained-optin"
CLASS_SOURCE_META = "weights-meta"
CLASS_SOURCE_BUILTIN = "builtin:scannet18"

MAX_CLASSES = 1000
MAX_CLASS_NAME_CHARS = 256


@dataclass
class WeightsInfo:
    """The weights a run uses. ``state_dict`` is held in memory only for an operator file."""

    origin: str
    path: str = ""
    sha256: str = ""
    version_id: str = ""
    size: int = 0
    classes: list = field(default_factory=list)
    class_source: str = CLASS_SOURCE_META
    state_dict: dict = field(default=None, repr=False)

    @property
    def is_optin(self):
        return self.origin == ORIGIN_OPTIN


def resolve_weights_source(deployer, architecture):
    """Where the weights come from: ``(ORIGIN_OPERATOR, entry)`` or ``(ORIGIN_OPTIN, None)``.

    No entry and no opt-in raises NoWeightsError (exit 10) with the two-remedy text.
    """
    entry = deployer.weights.get(architecture)
    if entry is not None:
        return ORIGIN_OPERATOR, entry
    if deployer.allow_noncommercial:
        return ORIGIN_OPTIN, None
    raise NoWeightsError(NO_WEIGHTS_MESSAGE)


def optin_weights_info(builtin_classes):
    """The record for the opt-in path: upstream fetches and verifies the checkpoint inside its own loader."""
    return WeightsInfo(origin=ORIGIN_OPTIN, classes=list(builtin_classes), class_source=CLASS_SOURCE_BUILTIN)


def fetch_operator_weights(s3, entry, destination):
    """Download the deployer's weights file, verify its SHA-256, and return the download record.

    A digest that differs from the configured one deletes the file and raises WeightsShaMismatchError.
    """
    record = s3.download(entry.bucket, entry.key, destination, entry.version_id)
    if record["sha256"] != entry.sha256:
        _remove(destination)
        raise WeightsShaMismatchError(
            "The weights file does not match the SHA-256 the deployer configured. "
            "Check the configured key, version and SHA-256, then run again.")
    return record


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def validate_class_names(classes):
    """The class names as a list of unique, non-empty strings, or ClassMetaError (exit 17)."""
    if not isinstance(classes, (list, tuple)) or not classes:
        raise ClassMetaError("The weights file carries no class names (meta.dataset_meta.classes).")
    if len(classes) > MAX_CLASSES:
        raise ClassMetaError("The weights file carries too many class names.")
    names = []
    for item in classes:
        if not isinstance(item, str) or not item.strip() or len(item) > MAX_CLASS_NAME_CHARS:
            raise ClassMetaError("The weights file carries a class name that is not a bounded, non-empty string.")
        names.append(item)
    if len(set(names)) != len(names):
        raise ClassMetaError("The weights file carries a class name more than once.")
    return names


def inspect_and_load(path, torch_module=None):
    """Inspect the file without unpickling, then load it weights-only on the CPU.

    Returns ``(state_dict, classes)``. A file that needs more than tensors and plain containers raises
    WeightsNotPlainError (exit 11) with the export instruction. A file without a state dict or class names
    raises ClassMetaError (exit 17).
    """
    torch_module = torch_module or importlib.import_module("torch")
    try:
        unsafe = torch_module.serialization.get_unsafe_globals_in_checkpoint(path)
    except Exception as error:
        raise WeightsNotPlainError(
            f"The weights file could not be inspected as plain weights ({type(error).__name__}). {EXPORT_HINT}"
        ) from error
    if unsafe:
        names = ", ".join(sorted(str(item) for item in unsafe)[:5])
        raise WeightsNotPlainError(
            f"The weights file needs more than tensors and plain containers to load ({names}). {EXPORT_HINT}")
    try:
        checkpoint = torch_module.load(path, map_location="cpu", weights_only=True)
    except Exception as error:
        raise WeightsNotPlainError(
            f"The weights file could not be loaded as plain weights ({type(error).__name__}). {EXPORT_HINT}"
        ) from error
    if not isinstance(checkpoint, dict):
        raise ClassMetaError("The weights file is not a checkpoint dictionary.")
    state_dict = checkpoint.get("state_dict")
    if not isinstance(state_dict, dict) or not state_dict:
        raise ClassMetaError("The weights file has no state_dict.")
    meta = checkpoint.get("meta")
    dataset_meta = meta.get("dataset_meta") if isinstance(meta, dict) else None
    classes = dataset_meta.get("classes") if isinstance(dataset_meta, dict) else None
    return state_dict, validate_class_names(classes)


def prepare_operator_weights(s3, entry, work_dir, torch_module=None):
    """Download, verify, inspect and load the operator's weights; the WeightsInfo for the run."""
    destination = os.path.join(work_dir, "model.pth")
    record = fetch_operator_weights(s3, entry, destination)
    state_dict, classes = inspect_and_load(destination, torch_module)
    return WeightsInfo(
        origin=ORIGIN_OPERATOR,
        path=destination,
        sha256=record["sha256"],
        version_id=record["versionId"] or entry.version_id,
        size=record["size"],
        classes=classes,
        class_source=CLASS_SOURCE_META,
        state_dict=state_dict,
    )


def has_url_scheme(value):
    """Whether a weights location carries a URL scheme, which the loader would fetch."""
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*://", value or "")) or "://" in (value or "")
