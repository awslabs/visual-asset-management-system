# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pipeline definition and the run options, loaded through allow-lists.

The definition arrives from the construct-pipeline Lambda and is trusted for locations. Its ``options``
come from the saved template, which an operator can edit, so only the keys in ``ALLOWED_OPTION_KEYS``
are read and each value is checked against its range again here. A key that names a weights file, a
path, a bucket or a key is never read from the options. The weights location, the opt-in and the input
size ceiling are the deployer's and are read only from the definition's own fields.
"""

import json
import os
import re
from dataclasses import dataclass, field, fields

from .errors import DefinitionError

ARCHITECTURES = ("fcaf3d_scannet",)
COORD_FRAMES = ("z-up", "y-up", "x-up", "ros")

DEFAULT_CONFIDENCE = 0.5
DEFAULT_VOXEL_M = 0.02
DEFAULT_MAX_POINTS = 20_000_000
MIN_MAX_POINTS = 1_000_000
MAX_POINTS_CEILING = 50_000_000
MIN_VOXEL_M = 0.01
MAX_VOXEL_M = 1.0

ALLOWED_OPTION_KEYS = frozenset({
    "definitionVersion",
    "architecture",
    "confidence",
    "coordFrame",
    "downsampleVoxelM",
    "maxPoints",
    "useColor",
    "useIntensity",
    "viewerTiles",
    "segmentation",
})

# A key naming a location or a weights file can never be an option, whatever the template says.
_RESERVED_KEY_PATTERN = re.compile(
    r"weight|checkpoint|path|dir|bucket|key|uri|url|s3|file|folder|token|secret|sha|version", re.IGNORECASE)

DEFAULT_MAX_INPUT_BYTES = 17179869184

_TRUE_TEXT = frozenset({"1", "true", "yes"})
_FALSE_TEXT = frozenset({"0", "false", "no", ""})


@dataclass
class RunOptions:
    architecture: str = ARCHITECTURES[0]
    confidence: float = DEFAULT_CONFIDENCE
    coord_frame: str = "z-up"
    downsample_voxel_m: float = DEFAULT_VOXEL_M
    max_points: int = DEFAULT_MAX_POINTS
    use_color: bool = True
    use_intensity: bool = False
    viewer_tiles: bool = True
    dropped_unknown: list = field(default_factory=list)
    dropped_reserved: list = field(default_factory=list)


@dataclass
class WeightsEntry:
    bucket: str
    key: str
    sha256: str
    version_id: str = ""


@dataclass
class Deployer:
    """Settings only the deployer sets: the weights map, the opt-in and the input size ceiling."""

    weights: dict = field(default_factory=dict)
    allow_noncommercial: bool = False
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES


@dataclass
class Definition:
    job_name: str = ""
    task_token: str = ""
    execution_id: str = ""
    asset_id: str = ""
    database_id: str = ""
    input_bucket: str = ""
    input_key: str = ""
    input_version_id: str = ""
    output_bucket: str = ""
    output_dir: str = ""
    metadata_bucket: str = ""
    metadata_dir: str = ""
    results_bucket: str = ""
    results_dir: str = ""
    bucket_regions: dict = field(default_factory=dict)
    relative_path: str = ""
    asset_root_bucket: str = ""
    asset_root_key: str = ""
    viewer_tiles_bucket: str = ""
    viewer_tiles_dir: str = ""
    options: RunOptions = field(default_factory=RunOptions)
    deployer: Deployer = field(default_factory=Deployer)

    def __repr__(self):
        return f"Definition(job_name={self.job_name!r}, input_key={self.input_key!r})"


def _as_bool(name, value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_TEXT:
            return True
        if text in _FALSE_TEXT:
            return False
    raise DefinitionError(f"The option {name} must be true or false.")


def _as_number(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise DefinitionError(f"The option {name} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DefinitionError(f"The option {name} must be a number.") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise DefinitionError(f"The option {name} must be a finite number.")
    return number


def parse_options(raw):
    """The run options in ``raw``, with every key outside the allow-list dropped and every value checked."""
    if raw is None or raw == "":
        raw = {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise DefinitionError("The run options are not valid JSON.") from None
    if not isinstance(raw, dict):
        raise DefinitionError("The run options must be a JSON object.")

    options = RunOptions()
    for name in raw:
        if name in ALLOWED_OPTION_KEYS:
            continue
        if _RESERVED_KEY_PATTERN.search(str(name)):
            options.dropped_reserved.append(str(name)[:64])
        else:
            options.dropped_unknown.append(str(name)[:64])

    if "definitionVersion" in raw and raw["definitionVersion"] != 1:
        raise DefinitionError("The run options carry an unsupported definitionVersion.")

    if "architecture" in raw:
        if raw["architecture"] not in ARCHITECTURES:
            raise DefinitionError(f"The option architecture must be one of {list(ARCHITECTURES)}.")
        options.architecture = raw["architecture"]

    if "confidence" in raw:
        value = _as_number("confidence", raw["confidence"])
        if not 0.0 <= value <= 1.0:
            raise DefinitionError("The option confidence must be between 0 and 1.")
        options.confidence = value

    if "coordFrame" in raw:
        if raw["coordFrame"] not in COORD_FRAMES:
            raise DefinitionError(f"The option coordFrame must be one of {list(COORD_FRAMES)}.")
        options.coord_frame = raw["coordFrame"]

    if "downsampleVoxelM" in raw:
        value = _as_number("downsampleVoxelM", raw["downsampleVoxelM"])
        if value != 0.0 and not MIN_VOXEL_M <= value <= MAX_VOXEL_M:
            raise DefinitionError(
                f"The option downsampleVoxelM must be 0 or between {MIN_VOXEL_M} and {MAX_VOXEL_M}.")
        options.downsample_voxel_m = value

    if "maxPoints" in raw:
        value = _as_number("maxPoints", raw["maxPoints"])
        if value != int(value) or not MIN_MAX_POINTS <= value <= MAX_POINTS_CEILING:
            raise DefinitionError(
                f"The option maxPoints must be a whole number between {MIN_MAX_POINTS} and {MAX_POINTS_CEILING}.")
        options.max_points = int(value)

    if "useColor" in raw:
        options.use_color = _as_bool("useColor", raw["useColor"])
    if "useIntensity" in raw:
        options.use_intensity = _as_bool("useIntensity", raw["useIntensity"])
    if "viewerTiles" in raw:
        options.viewer_tiles = _as_bool("viewerTiles", raw["viewerTiles"])
    # Per-point segmentation is not offered; the definition may state it off, never on.
    if "segmentation" in raw and _as_bool("segmentation", raw["segmentation"]):
        raise DefinitionError("The option segmentation is not supported.")
    return options


def _weights_entry(architecture, raw):
    if not isinstance(raw, dict):
        raise DefinitionError(f"The weights entry for {architecture} is not an object.")
    entry = WeightsEntry(
        bucket=str(raw.get("bucket") or ""),
        key=str(raw.get("key") or ""),
        sha256=str(raw.get("sha256") or "").lower(),
        version_id=str(raw.get("versionId") or ""),
    )
    if not entry.key and not entry.sha256:
        return None
    if not entry.bucket or not entry.key or not re.fullmatch(r"[0-9a-f]{64}", entry.sha256):
        raise DefinitionError(f"The weights entry for {architecture} needs a bucket, a key and a SHA-256.")
    if (entry.key.startswith("/") or "://" in entry.key or len(entry.key) > 1024
            or any(part == ".." for part in entry.key.split("/")) or re.search(r"[\x00-\x1f\x7f]", entry.key)):
        raise DefinitionError(f"The weights key for {architecture} is not a plain object key.")
    return entry


def parse_deployer(weights_json, allow_noncommercial, max_input_bytes):
    """The deployer settings: a weights map keyed by architecture, the opt-in and the input size ceiling."""
    weights = {}
    if weights_json not in (None, "", {}):
        try:
            parsed = json.loads(weights_json) if isinstance(weights_json, str) else weights_json
        except ValueError:
            raise DefinitionError("The deployer weights setting is not valid JSON.") from None
        if not isinstance(parsed, dict):
            raise DefinitionError("The deployer weights setting must be a JSON object.")
        for architecture, raw in parsed.items():
            if architecture not in ARCHITECTURES:
                raise DefinitionError(f"The deployer weights setting names an unknown architecture {str(architecture)[:64]!r}.")
            entry = _weights_entry(architecture, raw)
            if entry is not None:
                weights[architecture] = entry

    if isinstance(allow_noncommercial, str):
        allowed = allow_noncommercial.strip().lower() in _TRUE_TEXT
    else:
        allowed = bool(allow_noncommercial)

    limit = DEFAULT_MAX_INPUT_BYTES
    if max_input_bytes not in (None, ""):
        try:
            limit = int(max_input_bytes)
        except (TypeError, ValueError):
            raise DefinitionError("The deployer input size ceiling is not a whole number.") from None
        if limit <= 0:
            raise DefinitionError("The deployer input size ceiling must be positive.")
    return Deployer(weights=weights, allow_noncommercial=allowed, max_input_bytes=limit)


def _dir_with_slash(value):
    value = value or ""
    return value if not value or value.endswith("/") else value + "/"


def _read_definition_text(argument):
    argument = (argument or "").strip()
    if not argument:
        raise DefinitionError("No pipeline definition was provided.")
    if argument.startswith("/") and argument.endswith(".json"):
        try:
            with open(argument, "r", encoding="utf-8") as handle:
                return handle.read()
        except OSError as error:
            raise DefinitionError(f"The pipeline definition file could not be read ({type(error).__name__}).") from None
    return argument


@dataclass
class PipelineDefinition:
    """The definition the construct-pipeline Lambda hands to the container, as received.

    Keys it does not name are dropped when it is built from the launch parameters.
    """

    definitionVersion: object = None
    jobName: str = ""
    stages: list = field(default_factory=list)
    externalSfnTaskToken: str = ""
    executionId: str = ""
    workflowExecutionId: str = ""
    assetId: str = ""
    databaseId: str = ""
    bucketRegions: dict = field(default_factory=dict)
    inputAsset: dict = field(default_factory=dict)
    inputVersions: dict = field(default_factory=dict)
    viewerTiles: object = None
    options: object = None
    weights: object = None
    allowNonCommercial: object = None
    maxInputFileBytes: object = None

    def __repr__(self):
        return f"PipelineDefinition(jobName={self.jobName!r})"

    @classmethod
    def from_params(cls, params):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (params or {}).items() if k in names})


def params_from_argv(argv, environ=None):
    """The launch parameters: the definition document with the optional second argument's keys merged in."""
    environ = os.environ if environ is None else environ
    text = _read_definition_text(argv[1] if len(argv) > 1 else environ.get("PIPELINE_DEFINITION", ""))
    try:
        raw = json.loads(text)
    except ValueError:
        raise DefinitionError("The pipeline definition is not valid JSON.") from None
    if not isinstance(raw, dict):
        raise DefinitionError("The pipeline definition must be a JSON object.")
    if len(argv) > 2 and argv[2].strip():
        try:
            extras = json.loads(argv[2])
        except ValueError:
            raise DefinitionError("The second launch argument is not valid JSON.") from None
        if not isinstance(extras, dict):
            raise DefinitionError("The second launch argument must be a JSON object.")
        for name in ("inputVersions", "inputAsset"):
            if name in extras and name not in raw:
                raw[name] = extras[name]
    return raw


def build_definition(pipeline_definition, stage):
    """The Definition for a launch from the received PipelineDefinition and its first stage.

    The run options are the definition's ``options`` and the weights its single resolved ``weights``
    entry (absent or null when the deployer's opt-in supplies the model). Keys outside the allow-lists
    are dropped.
    """
    raw = pipeline_definition
    if raw.definitionVersion is not None and raw.definitionVersion != 1:
        raise DefinitionError("The pipeline definition carries an unsupported definitionVersion.")
    if not isinstance(stage, dict):
        raise DefinitionError("The pipeline definition has no stage.")
    input_file = stage.get("inputFile") or {}
    output_files = stage.get("outputFiles") or {}
    output_metadata = stage.get("outputMetadata") or {}
    output_results = stage.get("outputResults") or {}
    if not input_file.get("bucketName") or not input_file.get("objectKey"):
        raise DefinitionError("The pipeline definition names no input file.")
    if not output_files.get("bucketName") or not output_files.get("objectDir"):
        raise DefinitionError("The pipeline definition names no output files folder.")

    by_stage = raw.inputVersions if isinstance(raw.inputVersions, dict) else {}
    version_id = input_file.get("versionId") or by_stage.get(stage.get("type")) or ""
    asset = raw.inputAsset if isinstance(raw.inputAsset, dict) else {}

    options = parse_options(raw.options)
    weights_map = {} if raw.weights in (None, "", {}) else {options.architecture: raw.weights}
    deployer = parse_deployer(weights_map, raw.allowNonCommercial, raw.maxInputFileBytes)
    regions = raw.bucketRegions if isinstance(raw.bucketRegions, dict) else {}
    tiles_location = raw.viewerTiles if isinstance(raw.viewerTiles, dict) else {}
    return Definition(
        job_name=str(raw.jobName or ""),
        task_token=str(raw.externalSfnTaskToken or ""),
        execution_id=str(raw.executionId or raw.workflowExecutionId or ""),
        asset_id=str(raw.assetId or ""),
        database_id=str(raw.databaseId or ""),
        input_bucket=str(input_file["bucketName"]),
        input_key=str(input_file["objectKey"]),
        input_version_id=str(version_id),
        output_bucket=str(output_files["bucketName"]),
        output_dir=_dir_with_slash(str(output_files["objectDir"])),
        metadata_bucket=str(output_metadata.get("bucketName") or ""),
        metadata_dir=_dir_with_slash(str(output_metadata.get("objectDir") or "")),
        results_bucket=str(output_results.get("bucketName") or ""),
        results_dir=_dir_with_slash(str(output_results.get("objectDir") or "")),
        bucket_regions=dict(regions),
        relative_path=str(asset.get("relativePath") or ""),
        asset_root_bucket=str(asset.get("assetRootBucket") or ""),
        asset_root_key=str(asset.get("assetRootS3Key") or ""),
        viewer_tiles_bucket=str(tiles_location.get("bucketName") or ""),
        viewer_tiles_dir=_dir_with_slash(str(tiles_location.get("objectDir") or "")),
        options=options,
        deployer=deployer,
    )
