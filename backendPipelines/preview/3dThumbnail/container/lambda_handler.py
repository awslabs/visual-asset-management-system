# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lambda entry point of the 3D render image: the RENDER3D branch of the SYSTEM GenAI metadata pipeline.

Downloads one input file, extracts ``sys_*`` attributes and renders still frames with the thumbnail
pipeline's format handlers, uploads the frames beside the analysis manifest, merges attributes, facts,
warnings and render keys into the manifest constructPipeline pre-wrote, and returns the state with the
manifest location. The parent task token is never touched here; PipelineEndTask reports it.

Event (the state object, or ``{"body": state}``):
    analysisManifestS3Location    s3://aux-bucket/{auxTempPrefix}analysis.json            required
    inputS3AssetFilePath          s3://asset-bucket/{key}                                  required
    inputConfigurationS3Location  the rendered template configBody; its ``renderViews``
                                  (template tag RENDER_VIEWS, 1..8) sets the still count,
                                  default 4 when the key or the file is absent; its
                                  ``resolveDependencies`` (template tag RESOLVE_DEPENDENCIES,
                                  default true) turns the referenced-file walk off           optional
    fileClass                     classifier value, copied into the manifest                optional
    fileExt                       ".stp", dotted lower-case; derived from the key if absent optional
    assetId, relativePath,        the input's asset, its asset-relative path and the
    assetRootS3Key                manifest's asset root: they confine the files the input
                                  references (dependencies.confinement_root)                optional
    renderViews, resolveDependencies
                                  constructPipeline's copies (renderViews defaults to its
                                  DEFAULT_RENDER_VIEWS, 8, as on the Blender branch); a key
                                  the state carries decides over the configuration file      optional

The files the input references are fetched by ``dependencies.resolve`` from the input's own asset, at
the versions their HeadObject returned, within a byte budget (about 6 GiB in Lambda, 50 GiB on AWS
Batch) and a deadline that keeps time back for the render. Its report goes into the manifest under
``dependencyReport`` with short warnings; a resolver fault is a warning and the input still renders.

Returns the whole state merged with analysisManifestS3Location, renderBranch, fileClass, renderSkipped,
renderImageCount and warningCount (BRANCH_RESULT_KEYS). The Fargate analysis job
(preview_pipeline.analysis.batch_job) calls the same function, and there the manifest and the returned
state name the FARGATE branch; importing this module starts nothing — the X display and the work
directories are set up per invocation (the Fargate image's ENTRYPOINT already runs Xvfb, which is reused).

The size gate and the point cap are constructPipeline's; a file routed to this branch is rendered.
"""

import dataclasses
import logging
import os
import time
from typing import List, Optional, Tuple

from preview_pipeline import dependencies, renderer
from preview_pipeline.analysis import analysis, workdirs
from preview_pipeline.utils import image_utils, manifest_io
from preview_pipeline.utils import s3_utils as s3
from preview_pipeline.utils.logging import get_logger, set_log_level

logger = get_logger()
# The Lambda runtime installs its root handler before this module loads, so the package's
# logging.basicConfig(level=INFO) is a no-op here and the root level stays WARNING; set it explicitly.
set_log_level(logging.INFO)

RENDER_BRANCH = "RENDER3D"
# The branch a run records when this function runs inside the Fargate render job (AWS Batch), so the
# manifest and analysis-summary.json say which renderer produced the views, or failed to.
FARGATE_BRANCH = "FARGATE"
MANIFEST_SCHEMA_VERSION = 1
RENDER_IMAGE_SUBDIR = "render/"
RENDER_IMAGE_NAME = "render3d_{index:02d}.png"
# Template tag RENDER_VIEWS arrives under this key in the input configuration.
RENDER_VIEWS_KEY = "renderViews"
# Template tag RESOLVE_DEPENDENCIES arrives under this key; a configuration written before the tag
# existed carries INCLUDE_SIBLING_FILES' key, read when the new one is absent.
RESOLVE_DEPENDENCIES_KEY = "resolveDependencies"
LEGACY_RESOLVE_DEPENDENCIES_KEY = "includeSiblingFiles"
# The configuration keys that may lower the referenced-file limits (dependencies.limits_from_config).
DEPENDENCY_LIMITS_KEY = "dependencyLimits"
# The manifest key the referenced-file report is written under.
DEPENDENCY_REPORT_KEY = "dependencyReport"
# Seconds of the remaining invocation time kept back from the walk for loading, rendering and uploads;
# the walk always gets at least MIN_DEPENDENCY_SECONDS.
DEPENDENCY_RESERVE_SECONDS = 300
MIN_DEPENDENCY_SECONDS = 30
# The keys this branch merges into the returned state; the state machine passes the whole payload on.
BRANCH_RESULT_KEYS = ("analysisManifestS3Location", "renderBranch", "fileClass", "renderSkipped",
                      "renderImageCount", "warningCount")
# The run's ids, on every line this function logs. VAMS reads the function's log group, which every run
# shares, for the lines that contain both ids. The format handlers log through the root logger, whose
# Lambda runtime handler writes plain text, so the ids are appended to each line by a handler filter.
EXECUTION_ID_KEYS = ("workflowExecutionId", "pipelineExecutionId")
# The orchestration event prefix is <source>.execution.<executionId>.pipeline.<pipelineExecutionId>.
_PIPELINE_MARKER = ".pipeline."


class ExecutionIdFilter(logging.Filter):
    """Appends ``[workflowExecutionId=... pipelineExecutionId=...]`` to each record's message while ids are
    bound. A record is tagged once, however many root handlers carry the filter."""

    def __init__(self):
        super().__init__()
        self.suffix = ""

    def filter(self, record):
        if self.suffix and not getattr(record, "vamsExecutionIds", False):
            try:
                message = record.getMessage()
            except Exception:  # nosec B110 - a malformed record is left for the formatter to report
                return True
            record.msg = f"{message} {self.suffix}"
            record.args = ()
            record.vamsExecutionIds = True
        return True


EXECUTION_ID_FILTER = ExecutionIdFilter()


def execution_ids(state) -> dict:
    """The non-empty workflow and pipeline execution ids the state carries; the pipeline execution id
    falls back to the one orchestrationEventPrefix ends in."""
    if not isinstance(state, dict):
        return {}
    ids = {}
    workflow_execution_id = state.get("workflowExecutionId")
    if isinstance(workflow_execution_id, str) and workflow_execution_id:
        ids["workflowExecutionId"] = workflow_execution_id
    pipeline_execution_id = state.get("pipelineExecutionId")
    if not (isinstance(pipeline_execution_id, str) and pipeline_execution_id):
        prefix = state.get("orchestrationEventPrefix")
        index = prefix.rfind(_PIPELINE_MARKER) if isinstance(prefix, str) else -1
        pipeline_execution_id = prefix[index + len(_PIPELINE_MARKER):] if index >= 0 else ""
    if pipeline_execution_id:
        ids["pipelineExecutionId"] = pipeline_execution_id
    return ids


def bind_execution_ids(state) -> dict:
    """Replace the ids on this invocation's log lines with the ones the state carries. A reused execution
    environment keeps the filter, so a state without ids clears the previous run's."""
    ids = execution_ids(state)
    EXECUTION_ID_FILTER.suffix = ("[" + " ".join(f"{key}={ids[key]}" for key in EXECUTION_ID_KEYS if key in ids)
                                  + "]") if ids else ""
    for handler in logging.getLogger().handlers:
        if EXECUTION_ID_FILTER not in handler.filters:
            handler.addFilter(EXECUTION_ID_FILTER)
    return ids


@dataclasses.dataclass
class Render3dRequest:
    analysis_manifest_s3_location: str
    input_s3_asset_file_path: str
    input_configuration_s3_location: str
    file_class: str
    file_extension: str
    # The state's ``renderImages``: false when the pipeline's GenAI layer is off, so the file is loaded and
    # measured but no frame is rendered (frames exist only as analysis-model input).
    render_images: bool = True
    # The state's ``bucketRegions``: bucket name -> Region for the asset buckets outside the deployment
    # Region, registered with the S3 helper so the input file's reads are signed for its bucket's Region.
    bucket_regions: dict = dataclasses.field(default_factory=dict)
    # The state's ``assetId``, ``relativePath`` and ``assetRootS3Key``: the files the input references are
    # fetched only from under its asset root (dependencies.confinement_root; the input's own directory
    # when none applies).
    asset_id: str = ""
    relative_path: str = ""
    asset_root_s3_key: str = ""


def _state_flag(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
    return default


def parse_request(body) -> Render3dRequest:
    if not isinstance(body, dict):
        raise ValueError("The event body must be a JSON object")
    manifest_location = str(body.get("analysisManifestS3Location") or "")
    input_path = str(body.get("inputS3AssetFilePath") or "")
    if not manifest_location.startswith("s3://"):
        raise ValueError("analysisManifestS3Location must be an s3:// URI")
    if not input_path.startswith("s3://"):
        raise ValueError("inputS3AssetFilePath must be an s3:// URI")

    extension = body.get("fileExt") or os.path.splitext(input_path)[1]
    extension = ("." + str(extension).lower().lstrip(".")) if extension else ""
    if not extension:
        raise ValueError("The input file has no extension and fileExt was not supplied")

    return Render3dRequest(
        analysis_manifest_s3_location=manifest_location,
        input_s3_asset_file_path=input_path,
        input_configuration_s3_location=str(body.get("inputConfigurationS3Location") or ""),
        file_class=str(body.get("fileClass") or ""),
        file_extension=extension,
        render_images=_state_flag(body.get("renderImages"), _state_flag(body.get("genAiAnalysisEnabled"), True)),
        bucket_regions=body.get("bucketRegions") if isinstance(body.get("bucketRegions"), dict) else {},
        asset_id=str(body.get("assetId") or ""),
        relative_path=str(body.get("relativePath") or ""),
        asset_root_s3_key=str(body.get("assetRootS3Key") or ""),
    )


def load_render_options(config_location: str) -> Tuple[dict, List[str]]:
    """Render options from the template configuration: ``renderViews`` clamped to
    ``[1, renderer.MAX_STILL_VIEWS]``, ``renderer.DEFAULT_STILL_VIEWS`` when absent;
    ``resolveDependencies`` (true when absent); and the limit overrides ``dependencies.limits_from_config``
    reads. An unreadable or malformed configuration is a warning, not a fault: the render happens on the
    defaults."""
    options = {RENDER_VIEWS_KEY: renderer.DEFAULT_STILL_VIEWS, RESOLVE_DEPENDENCIES_KEY: True,
               DEPENDENCY_LIMITS_KEY: {}}
    warnings: List[str] = []
    try:
        body = manifest_io.fetch_input_configuration(config_location)
    except manifest_io.InputConfigurationError as exc:
        warnings.append(f"Input configuration unreadable; rendering with the defaults: {exc}")
        return options, warnings
    resolve_flag = body.get(RESOLVE_DEPENDENCIES_KEY, body.get(LEGACY_RESOLVE_DEPENDENCIES_KEY))
    options[RESOLVE_DEPENDENCIES_KEY] = _state_flag(resolve_flag, True)
    options[DEPENDENCY_LIMITS_KEY] = {key: body[key] for key in dependencies.LIMIT_OVERRIDE_KEYS if key in body}
    if RENDER_VIEWS_KEY in body:
        try:
            requested = int(body[RENDER_VIEWS_KEY])
        except (TypeError, ValueError):
            warnings.append(f"{RENDER_VIEWS_KEY} is not an integer; using the default")
            requested = renderer.DEFAULT_STILL_VIEWS
        options[RENDER_VIEWS_KEY] = max(1, min(requested, renderer.MAX_STILL_VIEWS))
    return options, warnings


def apply_state_render_views(options: dict, body) -> List[str]:
    """constructPipeline copies ``renderViews`` onto the state (the template's value, or its default of 8
    when the run has no template), so a SYSTEM GenAI metadata run renders as many views here as on the
    Blender branch. When the state carries it, it decides over the configuration file, clamped to
    ``[1, renderer.MAX_STILL_VIEWS]``; a value that is not an integer keeps the configuration's count and
    is a warning."""
    if not isinstance(body, dict) or RENDER_VIEWS_KEY not in body:
        return []
    try:
        requested = int(body[RENDER_VIEWS_KEY])
    except (TypeError, ValueError):
        return [f"state {RENDER_VIEWS_KEY} is not an integer; using {options[RENDER_VIEWS_KEY]}"]
    options[RENDER_VIEWS_KEY] = max(1, min(requested, renderer.MAX_STILL_VIEWS))
    return []


def empty_manifest(file_class: str) -> dict:
    return {"schemaVersion": MANIFEST_SCHEMA_VERSION, "fileClass": file_class, "renderBranch": branch_name(),
            "attributes": {}, "renderImages": [], "textExcerpt": None, "facts": {}, "warnings": [],
            "renderSkipped": None}


def merge_manifest(existing, result, request: Render3dRequest, render_keys: list, extra_warnings=(),
                   dependency_report: Optional[dict] = None) -> dict:
    """The pre-written manifest with this branch's results merged in: attributes and facts are added key
    by key (so ``sys_file`` from constructPipeline survives), warnings are appended (``extra_warnings``
    first, then the analysis warnings), render keys replace the list, and ``renderSkipped`` is the
    analysis outcome: ``None``, ``"unsupported"`` or ``"error"``. A referenced-file report replaces the
    manifest's ``dependencyReport`` (one the Blender branch wrote before it re-routed the run here)."""
    manifest = dict(existing) if isinstance(existing, dict) else {}
    for key, default in empty_manifest(request.file_class).items():
        if key not in manifest:
            manifest[key] = default
    manifest["schemaVersion"] = MANIFEST_SCHEMA_VERSION
    manifest["renderBranch"] = branch_name()
    if request.file_class:
        manifest["fileClass"] = request.file_class

    attributes = dict(manifest.get("attributes") or {})
    attributes.update(result.attributes)
    manifest["attributes"] = attributes
    facts = dict(manifest.get("facts") or {})
    facts.update(result.facts)
    manifest["facts"] = facts
    manifest["warnings"] = (list(manifest.get("warnings") or []) + list(extra_warnings)
                            + list(result.warnings))
    manifest["renderImages"] = list(render_keys)
    manifest["renderSkipped"] = result.render_skipped
    if dependency_report is not None:
        manifest[DEPENDENCY_REPORT_KEY] = dependency_report
    return manifest


def on_batch() -> bool:
    """True inside an AWS Batch job (the Fargate render branch), which sets AWS_BATCH_JOB_ID."""
    return bool(os.environ.get("AWS_BATCH_JOB_ID"))


def branch_name() -> str:
    """The branch this invocation renders for: FARGATE inside the AWS Batch render job, RENDER3D in Lambda."""
    return FARGATE_BRANCH if on_batch() else RENDER_BRANCH


def dependency_limits(dependency_overrides) -> "dependencies.FetchLimits":
    """The referenced-file limits for where this runs: the Lambda byte budget in Lambda, the full one on
    AWS Batch, each lowered by the configuration's overrides."""
    base = dependencies.FetchLimits() if on_batch() else \
        dependencies.FetchLimits(max_total_bytes=dependencies.LAMBDA_MAX_TOTAL_BYTES)
    return dependencies.limits_from_config(base, dependency_overrides)


def dependency_deadline(context) -> Optional[float]:
    """The ``time.monotonic()`` value the walk stops at: the remaining invocation time less
    DEPENDENCY_RESERVE_SECONDS, never under MIN_DEPENDENCY_SECONDS; None without a context."""
    getter = getattr(context, "get_remaining_time_in_millis", None)
    if getter is None:
        return None
    seconds = int(getter()) / 1000.0 - DEPENDENCY_RESERVE_SECONDS
    return time.monotonic() + max(MIN_DEPENDENCY_SECONDS, seconds)


def resolve_dependencies(request: Render3dRequest, options: dict, bucket: str, input_key: str, local_path: str,
                         local_root: str, root_key: str, context) -> Optional["dependencies.DependencyReport"]:
    """Fetch the files the input references beside it; the walk's report, or None when the walk is off,
    the format references nothing, or the walk faulted (a warning: the input still renders)."""
    if not options.get(RESOLVE_DEPENDENCIES_KEY, True):
        logger.info("render3d: referenced files are not fetched (resolveDependencies is false)")
        return None
    if not dependencies.has_scene_references(request.file_extension):
        return None
    try:
        store = dependencies.ClientStore(s3.client_for_bucket(bucket), bucket, s3.download_transfer_config())
        report = dependencies.resolve(store, root_key, input_key, local_path, local_root, request.file_extension,
                                      dependency_limits(options.get(DEPENDENCY_LIMITS_KEY)),
                                      deadline=dependency_deadline(context))
    except Exception as exc:  # the resolver never fails the render
        logger.warning(f"Failed to fetch some referenced files: {type(exc).__name__}: {exc}")
        return None
    return report


def render_prefix_for(manifest_key: str) -> str:
    """The bucket-relative prefix the still frames are written under: ``render/`` beside the manifest."""
    directory = manifest_key.rsplit("/", 1)[0] + "/" if "/" in manifest_key else ""
    return directory + RENDER_IMAGE_SUBDIR


def _upload_frames(frames, bucket: str, prefix: str, local_dir: str) -> list:
    keys = []
    if not frames:
        return keys
    os.makedirs(local_dir, exist_ok=True)
    for index, frame in enumerate(frames):
        name = RENDER_IMAGE_NAME.format(index=index)
        local_path = os.path.join(local_dir, name)
        image_utils.save_png(frame, local_path)
        keys.append(s3.put_file(bucket, prefix + name, local_path, "image/png"))
    return keys


def lambda_handler(event, context):
    body = event.get("body", event) if isinstance(event, dict) else event
    bind_execution_ids(body)
    request = parse_request(body)
    options, option_warnings = load_render_options(request.input_configuration_s3_location)
    # constructPipeline copies the template's resolveDependencies onto the state; when the state carries
    # it, it decides over the configuration file.
    if isinstance(body, dict) and RESOLVE_DEPENDENCIES_KEY in body:
        options[RESOLVE_DEPENDENCIES_KEY] = _state_flag(body[RESOLVE_DEPENDENCIES_KEY],
                                                        options[RESOLVE_DEPENDENCIES_KEY])
    option_warnings = option_warnings + apply_state_render_views(options, body)
    n_views = options[RENDER_VIEWS_KEY]
    logger.info(f"render3d: {request.input_s3_asset_file_path} -> {request.analysis_manifest_s3_location} "
                f"(views={n_views}, render={request.render_images})")

    workdirs.ensure_runtime_dirs()
    work_dir = workdirs.make_invocation_dir("render3d_")
    try:
        input_dir = os.path.join(work_dir, "input")
        os.makedirs(input_dir, exist_ok=True)
        # Sign each asset bucket's requests for its own Region before any S3 call (see utils s3 helper).
        s3.register_bucket_regions(request.bucket_regions)
        input_bucket, input_key = s3.parse_s3_uri(request.input_s3_asset_file_path)
        # The input lands at its path relative to its asset's root, so the files it references are fetched
        # beside it at their own relative paths and resolve locally as they do in the asset.
        root_key = dependencies.confinement_root(input_key, request.asset_id, request.relative_path,
                                                 request.asset_root_s3_key)
        local_root = os.path.join(input_dir, "asset")
        target = dependencies.local_path_for(local_root, dependencies.relative_to_root(input_key, root_key)) \
            or os.path.join(input_dir, os.path.basename(input_key))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        local_path = s3.download(input_bucket, input_key, target)
        if local_path is None or not os.path.isfile(local_path):
            raise RuntimeError(f"Unable to download {request.input_s3_asset_file_path}")
        # A rejected, missing or over-budget reference is reported and skipped; the input still renders.
        report = resolve_dependencies(request, options, input_bucket, input_key, local_path, local_root, root_key,
                                      context)

        result = analysis.analyze_local_file(local_path, request.file_extension, render=request.render_images,
                                             n_views=n_views, work_dir=work_dir)

        manifest_bucket, manifest_key = s3.parse_s3_uri(request.analysis_manifest_s3_location)
        render_keys = _upload_frames(result.frames, manifest_bucket, render_prefix_for(manifest_key),
                                     os.path.join(work_dir, "render"))
        manifest = merge_manifest(s3.get_json(manifest_bucket, manifest_key), result, request, render_keys,
                                  list(option_warnings) + (report.warnings() if report else []),
                                  dependency_report=report.to_dict() if report else None)
        s3.put_json_payload(manifest_bucket, manifest_key, manifest)
        logger.info(f"render3d: wrote {len(render_keys)} frames, attributes {sorted(result.attributes)}, "
                    f"renderSkipped={manifest['renderSkipped']}, warnings={len(manifest['warnings'])}")
        if manifest["renderSkipped"] == analysis.RENDER_SKIPPED_ERROR:
            # Render faults degrade by design: the run continues and succeeds without views. This line is
            # what the execution's log view shows for it, beside the traceback the analysis logged.
            logger.warning(f"render3d: the render failed on the {manifest['renderBranch']} branch, so the file is "
                           f"analysed without views: {getattr(result, 'render_error', None) or 'see the warnings'}")

        response = dict(body)
        response.update({
            "analysisManifestS3Location": request.analysis_manifest_s3_location,
            "renderBranch": manifest["renderBranch"],
            "fileClass": manifest["fileClass"],
            "renderSkipped": manifest["renderSkipped"],
            "renderImageCount": len(render_keys),
            "warningCount": len(manifest["warnings"]),
        })
        return response
    finally:
        workdirs.remove_dir(work_dir)
