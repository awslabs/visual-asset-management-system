#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Run options, deployer weights and size limits of the point cloud labeling pipeline.

``vamsExecute`` validates a launch with these functions before any compute starts and ``constructPipeline``
validates the values it forwards again before it writes the container definition, so the container only
ever sees values checked here. Every function is pure: it reads the arguments (and, for the deployer
settings, the environment mapping it is given) and raises ``LaunchOptionsError`` with a message written
for the person who launched the run.

The options come from the template's rendered body. The allow-list is the control: a key outside it is
refused, never forwarded, so an edited template body cannot add a setting, a weights location or a path.
The weights come only from the deployer's environment (``PCL_WEIGHTS_JSON``), never from the template,
the manifest or the event.
"""

import json
import math
import re

DEFINITION_VERSION = 1

ARCHITECTURES = ("fcaf3d_scannet",)
COORD_FRAMES = ("z-up", "y-up", "x-up", "ros")

# Ranges. The template form has no minimum or maximum, so they are enforced here and again in the container.
CONFIDENCE_MIN, CONFIDENCE_MAX = 0.0, 1.0
VOXEL_MIN_M, VOXEL_MAX_M = 0.01, 1.0
MAX_POINTS_FLOOR = 1_000_000
MAX_POINTS_CEILING = 50_000_000

DEFAULTS = {
    "architecture": "fcaf3d_scannet",
    "confidence": 0.5,
    "coordFrame": "z-up",
    "downsampleVoxelM": 0.02,
    "maxPoints": 20_000_000,
    "useColor": True,
    "useIntensity": False,
    "viewerTiles": True,
}

# The keys a template body may carry. `definitionVersion` is the definition format; the rest are run options.
ALLOWED_KEYS = frozenset(("definitionVersion",) + tuple(DEFAULTS))

# Names that look like a way to point the run at a file or a model. They get a pointed message, and are
# refused like any other key outside the allow-list.
_RESERVED_KEY = re.compile(
    r"weight|checkpoint|model|bucket|key|path|uri|url|file|location|segment|device|mode|raw|normali",
    re.IGNORECASE)

MAX_INPUT_BYTES_DEFAULT = 17179869184  # 16 GiB, the configuration default
MAX_INPUT_BYTES_FLOOR = 1024 ** 3
MAX_INPUT_BYTES_CEILING = 100 * 1024 ** 3

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_WEIGHTS_KEY_MAX_CHARS = 1024

NO_WEIGHTS_MESSAGE = (
    "No detection weights are configured for architecture '{architecture}', so the run was not started. "
    "Ask your deployment administrator to do one of two things: set the weights file for '{architecture}' "
    "(its key and SHA-256) under app.pipelines.usePointCloudLabeling.weights.models, or turn on "
    "app.pipelines.usePointCloudLabeling.pretrainedCheckpoints.allowNonCommercial together with "
    "acceptNonCommercialLicenseTerms to use the published research checkpoints, which are licensed for "
    "non-commercial use only.")


class LaunchOptionsError(ValueError):
    """The launch is refused. The message is shown to the person who launched the run."""


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_run_options(configuration):
    """The run options of one launch, from the input configuration (the rendered template body).

    Returns a new dict holding every option, defaults filled in. A key outside the allow-list, a value of
    the wrong type or a value outside its range raises ``LaunchOptionsError`` naming the key. An empty or
    missing configuration yields the defaults. Segmentation is not an option; the container definition
    sets it off."""
    if configuration is None:
        configuration = {}
    if not isinstance(configuration, dict):
        raise LaunchOptionsError("The run options must be a JSON object.")

    for key in configuration:
        if key in ALLOWED_KEYS:
            continue
        shown = str(key)[:64]
        if _RESERVED_KEY.search(str(key)):
            raise LaunchOptionsError(
                f"The run option '{shown}' is not allowed. Weights, paths and locations are set by the "
                "deployment administrator, not by a run.")
        raise LaunchOptionsError(f"The run option '{shown}' is not recognized.")

    version = configuration.get("definitionVersion", DEFINITION_VERSION)
    if not _is_integer(version) or version != DEFINITION_VERSION:
        raise LaunchOptionsError(
            f"definitionVersion must be {DEFINITION_VERSION}, not {_short(version)}.")

    options = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in configuration:
            options[key] = configuration[key]

    if options["architecture"] not in ARCHITECTURES:
        raise LaunchOptionsError(
            f"architecture must be one of {list(ARCHITECTURES)}, not {_short(options['architecture'])}.")
    if options["coordFrame"] not in COORD_FRAMES:
        raise LaunchOptionsError(
            f"coordFrame must be one of {list(COORD_FRAMES)}, not {_short(options['coordFrame'])}.")

    confidence = options["confidence"]
    if not _is_number(confidence) or not CONFIDENCE_MIN <= confidence <= CONFIDENCE_MAX:
        raise LaunchOptionsError(
            f"confidence must be a number from {CONFIDENCE_MIN:g} to {CONFIDENCE_MAX:g}, not {_short(confidence)}.")
    options["confidence"] = float(confidence)

    voxel = options["downsampleVoxelM"]
    if not _is_number(voxel) or not (voxel == 0 or VOXEL_MIN_M <= voxel <= VOXEL_MAX_M):
        raise LaunchOptionsError(
            f"downsampleVoxelM must be 0 (off) or a number from {VOXEL_MIN_M:g} to {VOXEL_MAX_M:g} metres, "
            f"not {_short(voxel)}.")
    options["downsampleVoxelM"] = float(voxel)

    max_points = options["maxPoints"]
    if not _is_integer(max_points) or not MAX_POINTS_FLOOR <= max_points <= MAX_POINTS_CEILING:
        raise LaunchOptionsError(
            f"maxPoints must be a whole number from {MAX_POINTS_FLOOR:,} to {MAX_POINTS_CEILING:,}, "
            f"not {_short(max_points)}.")

    for key in ("useColor", "useIntensity", "viewerTiles"):
        if not isinstance(options[key], bool):
            raise LaunchOptionsError(f"{key} must be true or false, not {_short(options[key])}.")

    return options


def _short(value):
    text = json.dumps(value) if not isinstance(value, str) else repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


VIEWER_TILES_FOLDER = "PointCloudLabels"  # the web package declares the same folder name


def viewer_tiles_location(aux_preview_s3_path, database_id, input_key, input_bucket, asset_root_bucket):
    """The auxiliary-bucket folder the container writes viewer tiles to, as ``(bucket, objectDir)``, or ``None``.

    The folder must be this run's input file's own: ``{databaseId}/{input key}/preview/PointCloudLabels/``,
    where the input key is the input object's full key in its asset bucket (the manifest's
    ``aux_preview_file_prefix``). ``aux_preview_s3_path`` is the manifest's per-file preview location,
    ``s3://<bucket>/<key>``; its key ends in ``preview`` when the pipeline's ``auxPreviewPipelineSuffix`` is not
    registered yet and in ``preview/PointCloudLabels`` when it is. It is accepted only when it equals the folder
    derived from the database and the input key, so a manifest that names another file's folder, another
    database's folder or a folder whose name merely contains the input key gets no tiles.

    An input that is not an asset file gets none either: an earlier step's output sits in the run bucket, not in
    the asset's own bucket (``input_bucket`` differs from ``asset_root_bucket``), and its manifest entry keeps
    the original asset file's preview prefix. Any other shape, an empty value, a control character or a ``..``
    segment gives ``None``: the run writes no tiles and does not fail."""
    path = aux_preview_s3_path if isinstance(aux_preview_s3_path, str) else ""
    key_text = input_key if isinstance(input_key, str) else ""
    database = database_id.strip("/") if isinstance(database_id, str) else ""
    if (not path.startswith("s3://") or not database or not key_text.strip("/") or not input_bucket
            or input_bucket != asset_root_bucket or key_text.endswith("/")
            or _CONTROL_CHARACTER.search(path + database + key_text)):
        return None
    bucket, _, key = path[len("s3://"):].partition("/")
    key = key.rstrip("/")
    if not bucket or not key or any(part in ("", "..") for part in key.split("/")):
        return None
    if key.endswith("/preview"):
        key = f"{key}/{VIEWER_TILES_FOLDER}"
    expected = f"{database}/{key_text.lstrip('/')}/preview/{VIEWER_TILES_FOLDER}"
    if key != expected:
        return None
    return bucket, key + "/"


def deployer_flag(environ, name):
    """A boolean deployer setting: true only for the text 'true' or '1' (any case), so an absent or
    garbled value reads as off."""
    return str((environ or {}).get(name) or "").strip().lower() in ("true", "1")


def max_input_bytes(environ):
    """The input size limit in bytes from ``PCL_MAX_INPUT_BYTES``: the configuration default when unset,
    and a refusal when set to anything but a whole number in the configuration's own range, so a garbled
    value cannot silently lift the limit."""
    raw = str((environ or {}).get("PCL_MAX_INPUT_BYTES") or "").strip()
    if not raw:
        return MAX_INPUT_BYTES_DEFAULT
    if not raw.isdigit() or not MAX_INPUT_BYTES_FLOOR <= int(raw) <= MAX_INPUT_BYTES_CEILING:
        raise LaunchOptionsError(
            "The deployment's input size limit (maxInputFileBytes) is not valid. Ask your deployment "
            "administrator to correct it.")
    return int(raw)


def _valid_weights_key(key):
    return (isinstance(key, str) and 0 < len(key) <= _WEIGHTS_KEY_MAX_CHARS
            and not key.startswith("/") and ".." not in key.split("/") and "://" not in key
            and not _CONTROL_CHARACTER.search(key))


def resolve_weights(architecture, environ):
    """The deployer's weights entry for ``architecture`` from ``PCL_WEIGHTS_JSON``, or ``None`` when none
    is configured.

    The variable holds a JSON object keyed by architecture, ``{"<architecture>": {"bucket", "key",
    "sha256", "versionId"}}``, and ``{}`` when no model is configured. An entry with an empty key and an
    empty SHA-256 means none is configured. An entry that is set but malformed raises, because the run would
    otherwise start and fail after its GPU is provisioned. The result is
    ``{"bucket", "key", "sha256", "versionId"}``."""
    raw = str((environ or {}).get("PCL_WEIGHTS_JSON") or "").strip()
    if not raw:
        return None
    try:
        document = json.loads(raw)
    except ValueError:
        raise LaunchOptionsError(_weights_misconfigured())
    if not isinstance(document, dict):
        raise LaunchOptionsError(_weights_misconfigured())
    entry = document.get(architecture)
    if entry is None:
        return None
    if not isinstance(entry, dict):
        raise LaunchOptionsError(_weights_misconfigured())
    key, sha256 = entry.get("key") or "", entry.get("sha256") or ""
    if not key and not sha256:
        return None
    bucket = entry.get("bucket") or ""
    version_id = entry.get("versionId") or ""
    if (not _valid_weights_key(key) or not isinstance(sha256, str) or not _SHA256.match(sha256)
            or not isinstance(bucket, str) or not bucket or not isinstance(version_id, str)):
        raise LaunchOptionsError(_weights_misconfigured())
    return {"bucket": bucket, "key": key, "sha256": sha256, "versionId": version_id}


def _weights_misconfigured():
    return ("The deployment's detection weights setting is not valid (it needs a bucket, a key and a "
            "64-character lowercase hex SHA-256). Ask your deployment administrator to correct it.")


def require_weights_or_opt_in(architecture, environ):
    """Refuse a launch that has nothing to detect with: no weights entry for the architecture and the
    deployer's non-commercial opt-in off. The message names both remedies. Returns the weights entry, or
    ``None`` when the opt-in supplies the model."""
    weights = resolve_weights(architecture, environ)
    if weights is None and not deployer_flag(environ, "PCL_ALLOW_NONCOMMERCIAL"):
        raise LaunchOptionsError(NO_WEIGHTS_MESSAGE.format(architecture=architecture))
    return weights
