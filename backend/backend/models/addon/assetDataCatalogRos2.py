# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pydantic v1 models of the Asset Data Catalog ROS 2 job routes (start, list, status, cancel, promote).

The module follows the add-on model lane (``assetDataCatalog.py``): ``BaseModel`` from
``aws_lambda_powertools.utilities.parser``, every list bounded, every pattern ends in ``\\Z``, and no error message
echoes a value the caller sent. A request is validated here for its shape and bounds; the batch job validates its own
request again (``backendPipelines/system/assetDataCatalog/lambda/ros2Job.py``), so these models are the first of two
gates, never the only one.

Request bodies:

* start: ``{"kind", "relativeFileKey", "versionId"?, "caps"?, "params"?}``. ``kind`` is ``camera``, ``pointCloud`` or
  ``conversion``. ``params`` is the kind's own options (the shapes below mirror the job handlers); ``caps`` may only
  lower the deployment caps of the kind.
* promote: ``{"destinationFolder"?, "keys"?}``. ``destinationFolder`` is a folder of the asset (default: a folder
  beside the bag named ``<bag stem>-<kind>-<job id prefix>``); ``keys`` limits the copy to some of the job's outputs.
"""

from typing import Any, ClassVar, Dict, List, Optional

from aws_lambda_powertools.utilities.parser import BaseModel
from pydantic import StrictInt, StrictStr, conint, conlist, constr

try:  # pragma: no cover - runtime dependent: powertools 2.36 re-exports it, 3.x does not
    from aws_lambda_powertools.utilities.parser import root_validator, validator
except ImportError:  # pragma: no cover
    from pydantic import root_validator, validator  # type: ignore[assignment]

from models.assetsV3 import validate_asset_file_path

try:
    from typing import Literal
except ImportError:  # pragma: no cover
    from typing_extensions import Literal  # type: ignore[assignment]

# The kinds a caller may start, and the configuration sub-switch of each. ``rangeRead`` has no handler yet.
ROS2_JOB_KINDS = ("camera", "pointCloud", "conversion")
ROS2_KIND_SWITCH = {"camera": "cameraExtraction", "pointCloud": "pointCloudExtraction", "conversion": "conversion"}

# The caps each kind takes (the job's CAP_ENVIRONMENT), and the deployment variable this API reads each from.
ROS2_KIND_CAPS: Dict[str, Dict[str, str]] = {
    "camera": {
        "maxFramesPerRun": "CATALOG_ROS2_CAMERA_MAX_FRAMES",
        "maxPixelsPerFrame": "CATALOG_ROS2_CAMERA_MAX_PIXELS",
        "maxBytesPerRun": "CATALOG_ROS2_CAMERA_MAX_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_CAMERA_MAX_SECONDS",
    },
    "pointCloud": {
        "maxPointsPerCloud": "CATALOG_ROS2_POINTCLOUD_MAX_POINTS",
        "maxCloudsPerRun": "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS",
        "maxBytesPerRun": "CATALOG_ROS2_POINTCLOUD_MAX_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS",
    },
    "conversion": {
        "maxBytesPerRun": "CATALOG_ROS2_CONVERSION_MAX_BYTES",
        "maxSecondsPerRun": "CATALOG_ROS2_CONVERSION_MAX_SECONDS",
    },
}

# Job states. ``submitted`` and ``running`` are active; the rest are terminal.
STATE_SUBMITTED = "submitted"
STATE_RUNNING = "running"
STATE_SUCCEEDED = "succeeded"
STATE_CAPPED = "capped"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"
ACTIVE_STATES = (STATE_SUBMITTED, STATE_RUNNING)
TERMINAL_STATES = (STATE_SUCCEEDED, STATE_CAPPED, STATE_FAILED, STATE_CANCELLED)
# The states whose outputs can be promoted: a capped job keeps what it wrote.
PROMOTABLE_STATES = (STATE_SUCCEEDED, STATE_CAPPED)

BAG_SUFFIXES = (".mcap", ".db3", ".db3.zstd")
TOPIC_LIMIT = 512
MAX_TOPICS = 64
MAX_MERGE_INPUTS = 15
MAX_PROMOTE_KEYS = 1000
JOB_ID_PATTERN = r"^[0-9a-f]{32}\Z"
VERSION_PATTERN = r"^[A-Za-z0-9._\-]{1,1024}\Z"
_TOPIC = constr(strict=True, min_length=1, max_length=TOPIC_LIMIT)
_Version = constr(strict=True, regex=VERSION_PATTERN)

# Error codes the ROS 2 job routes return in the body "code" field. VamsCLI mirrors them
# (tools/VamsCLI/tests/addon/test_data_catalog_drift.py checks the two match).
ERROR_CODE_ROS2_KIND_NOT_ENABLED = "ROS2_KIND_NOT_ENABLED"
ERROR_CODE_ROS2_ACTIVE_JOB_LIMIT = "ROS2_ACTIVE_JOB_LIMIT"

MESSAGE_KIND_NOT_ENABLED = "This kind of ROS 2 job is not enabled in this deployment."
MESSAGE_NOT_A_BAG = "The file is not an MCAP or ROS 2 bag (.mcap, .db3 or .db3.zstd)."
MESSAGE_FILE_NOT_FOUND = "File not found"
MESSAGE_JOB_NOT_FOUND = "Job not found"
MESSAGE_TOO_MANY_ACTIVE = "This asset has the most ROS 2 jobs that may run at once. Wait for one to end, then try again."
MESSAGE_CAP_ABOVE_DEPLOYMENT = "A requested cap is above this deployment's cap for the kind."
MESSAGE_NOT_PROMOTABLE = "Only a succeeded or capped job's outputs can be promoted."
MESSAGE_NOT_CANCELLABLE = "The job has already ended."
MESSAGE_DESTINATION_EXISTS = "A file already exists at the destination. Choose another folder."
MESSAGE_DESTINATION_INVALID = "The destination folder is not a writable folder of this asset."
MESSAGE_PROMOTE_KEY_UNKNOWN = "A key to promote is not one of the job's outputs."


def is_bag_path(path: str) -> bool:
    return path.lower().endswith(BAG_SUFFIXES)


def _bag_path_rules(name: str, value: str) -> str:
    """The rules a bag path keeps beyond ``validate_asset_file_path``, which each validator calls itself (a READ
    path: the bag already exists, so ``new_object`` is False)."""
    if not value.startswith("/") or "//" in value:
        raise ValueError(f"{name} must be a path in the asset that starts with / and has no empty segment")
    if value.lower().startswith("/.vams-catalog/"):
        raise ValueError(f"{name} must not be under the asset's .vams-catalog/ folder")
    return value


class CameraParamsModel(BaseModel, extra="forbid"):
    topics: Optional[conlist(_TOPIC, min_items=1, max_items=MAX_TOPICS)] = None


class PointCloudParamsModel(BaseModel, extra="forbid"):
    topics: Optional[conlist(_TOPIC, min_items=1, max_items=MAX_TOPICS)] = None
    intervalSeconds: Optional[conint(strict=True, ge=0, le=3600)] = None


class MergeInputModel(BaseModel, extra="forbid"):
    relativeFileKey: StrictStr
    versionId: Optional[_Version] = None

    @validator("relativeFileKey")
    def _path(cls, value):
        validate_asset_file_path("mergeWith.relativeFileKey", value, new_object=False, file_only=True)
        return _bag_path_rules("mergeWith.relativeFileKey", value)


class ConversionParamsModel(BaseModel, extra="forbid"):
    operation: Literal["convert", "split", "merge"]
    topics: Optional[conlist(_TOPIC, min_items=1, max_items=MAX_TOPICS)] = None
    startNs: Optional[conint(strict=True, ge=0, le=2 ** 63 - 1)] = None
    endNs: Optional[conint(strict=True, ge=0, le=2 ** 63 - 1)] = None
    segmentSeconds: Optional[conint(strict=True, ge=1, le=86400)] = None
    mergeWith: Optional[conlist(MergeInputModel, min_items=1, max_items=MAX_MERGE_INPUTS)] = None

    @root_validator(skip_on_failure=True)
    def _by_operation(cls, values):
        operation = values.get("operation")
        split_fields = ("topics", "startNs", "endNs", "segmentSeconds")
        if operation != "merge" and values.get("mergeWith") is not None:
            raise ValueError("mergeWith is only for the merge operation")
        if operation == "merge" and values.get("mergeWith") is None:
            raise ValueError("the merge operation needs mergeWith")
        if operation != "split" and any(values.get(name) is not None for name in split_fields):
            raise ValueError("topics, startNs, endNs and segmentSeconds are only for the split operation")
        start, end = values.get("startNs"), values.get("endNs")
        if start is not None and end is not None and end <= start:
            raise ValueError("endNs must be after startNs")
        return values


_PARAMS_MODELS = {"camera": CameraParamsModel, "pointCloud": PointCloudParamsModel,
                  "conversion": ConversionParamsModel}


class Ros2JobStartRequestModel(BaseModel, extra="forbid"):
    kind: Literal["camera", "pointCloud", "conversion"]
    relativeFileKey: StrictStr
    versionId: Optional[_Version] = None
    caps: Optional[Dict[StrictStr, StrictInt]] = None
    params: Optional[Dict[StrictStr, Any]] = None

    @validator("relativeFileKey")
    def _path(cls, value):
        validate_asset_file_path("relativeFileKey", value, new_object=False, file_only=True)
        _bag_path_rules("relativeFileKey", value)
        if not is_bag_path(value):
            raise ValueError(MESSAGE_NOT_A_BAG)
        return value

    @root_validator(skip_on_failure=True)
    def _kind_fields(cls, values):
        return _check_kind_fields(values["kind"], values)


def _check_kind_fields(kind: str, values: Dict[str, Any]) -> Dict[str, Any]:
    """The caps and params rules of one kind, shared by the start model and the job-kind params models."""
    caps = values.get("caps")
    if caps is not None:
        if len(caps) > 8 or any(name not in ROS2_KIND_CAPS[kind] for name in caps):
            raise ValueError("caps names a cap the kind does not take")
        if any(isinstance(value, bool) or value < 1 for value in caps.values()):
            raise ValueError("a cap must be a whole number of at least 1")
    params = values.get("params")
    if kind == "conversion" and params is None:
        raise ValueError("a conversion needs params.operation")
    if params is not None:
        values["params"] = _PARAMS_MODELS[kind].parse_obj(params).dict(exclude_none=True)
    return values


class _Ros2JobKindParamsModel(BaseModel, extra="forbid"):
    """The ``params`` of a ``POST /jobs`` for one ROS 2 job kind (``addon.assetDataCatalog.ros2.<kind>``): the
    asset, the bag and the kind's caps and parameters. Each subclass fixes ``ros2_kind``; the kind itself is the
    job kind, so it is not a field."""

    ros2_kind: ClassVar[str] = ""
    databaseId: constr(strict=True, min_length=1, max_length=256)
    assetId: constr(strict=True, min_length=1, max_length=256)
    relativeFileKey: StrictStr
    versionId: Optional[_Version] = None
    caps: Optional[Dict[StrictStr, StrictInt]] = None
    params: Optional[Dict[StrictStr, Any]] = None

    @validator("databaseId")
    def _database(cls, value):
        return _checked_id("databaseId", value, "ID")

    @validator("assetId")
    def _asset(cls, value):
        return _checked_id("assetId", value, "ASSET_ID")

    @validator("relativeFileKey")
    def _path(cls, value):
        validate_asset_file_path("relativeFileKey", value, new_object=False, file_only=True)
        _bag_path_rules("relativeFileKey", value)
        if not is_bag_path(value):
            raise ValueError(MESSAGE_NOT_A_BAG)
        return value

    @root_validator(skip_on_failure=True)
    def _kind_fields(cls, values):
        return _check_kind_fields(cls.ros2_kind, values)

    def start_request(self) -> "Ros2JobStartRequestModel":
        """The same request as the add-on's start model, which the launcher validates again."""
        return Ros2JobStartRequestModel(kind=self.ros2_kind, relativeFileKey=self.relativeFileKey,
                                        versionId=self.versionId, caps=self.caps, params=self.params)


def _checked_id(name: str, value: str, validator_name: str) -> str:
    from common.validators import validate

    valid, message = validate({name: {"value": value, "validator": validator_name}})
    if not valid:
        raise ValueError(message)
    return value


class Ros2CameraJobParamsModel(_Ros2JobKindParamsModel):
    ros2_kind: ClassVar[str] = "camera"


class Ros2PointCloudJobParamsModel(_Ros2JobKindParamsModel):
    ros2_kind: ClassVar[str] = "pointCloud"


class Ros2ConversionJobParamsModel(_Ros2JobKindParamsModel):
    ros2_kind: ClassVar[str] = "conversion"


ROS2_JOB_PARAMS_MODELS = {"camera": Ros2CameraJobParamsModel, "pointCloud": Ros2PointCloudJobParamsModel,
                          "conversion": Ros2ConversionJobParamsModel}


class Ros2JobPromoteRequestModel(BaseModel, extra="forbid"):
    destinationFolder: Optional[constr(strict=True, min_length=1, max_length=1024)] = None
    keys: Optional[conlist(constr(strict=True, min_length=1, max_length=1024), min_items=1,
                           max_items=MAX_PROMOTE_KEYS)] = None
    overwrite: Literal[False] = False

    @validator("destinationFolder")
    def _folder(cls, value):
        if not value.startswith("/") or not value.endswith("/") or "//" in value:
            raise ValueError("destinationFolder must be a folder path that starts and ends with /")
        if any(part in (".", "..") for part in value.strip("/").split("/")):
            raise ValueError("destinationFolder must not have a . or .. segment")
        if value.lower().startswith("/.vams-catalog/"):
            raise ValueError("destinationFolder must not be under the asset's .vams-catalog/ folder")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("destinationFolder must not hold a control character")
        return value


class Ros2JobOutputModel(BaseModel, extra="ignore"):
    key: StrictStr
    bytes: StrictInt


class Ros2JobModel(BaseModel, extra="ignore"):
    """A job as the API answers it. ``key`` values of ``outputs`` are relative to the job's output folder."""
    jobId: StrictStr
    databaseId: StrictStr
    assetId: StrictStr
    kind: StrictStr
    state: StrictStr
    relativeFileKey: StrictStr
    versionId: StrictStr
    createdBy: StrictStr
    createdAt: StrictStr
    updatedAt: StrictStr
    reason: Optional[StrictStr] = None
    detail: Optional[Any] = None
    stats: Optional[Dict[StrictStr, Any]] = None
    outputs: Optional[List[Ros2JobOutputModel]] = None
    outputCount: Optional[StrictInt] = None
    outputBytes: Optional[StrictInt] = None
    outputsTruncated: Optional[bool] = None
    params: Optional[Dict[StrictStr, Any]] = None
    caps: Optional[Dict[StrictStr, StrictInt]] = None
    promotions: Optional[List[Dict[StrictStr, Any]]] = None
