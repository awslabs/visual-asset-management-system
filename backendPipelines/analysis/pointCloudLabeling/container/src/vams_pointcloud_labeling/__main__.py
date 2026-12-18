# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Entry point of the point cloud labeling container: ``python -m vams_pointcloud_labeling <definition>``.

The upstream detector, torch and the sidecar builders are imported inside the functions that use them, so
importing this module needs only the standard library and boto3.
"""

import importlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback

from . import ingest, preflight, tiles, viewer_tiles, weights as weights_module
from .definition import PipelineDefinition, build_definition, params_from_argv
from .errors import (EXIT_OK, UPSTREAM_MESSAGE, DefinitionError, PclError, UpstreamContractError,
                     classify_exception)
from .report import Reporter, scrub
from .s3io import S3Access

logger = logging.getLogger("vams_pointcloud_labeling")

WORK_ROOT = "/tmp"

__all__ = ["PipelineDefinition", "run", "main", "self_check"]


def run(params, work_root=WORK_ROOT, environ=None, s3=None, reporter=None, clock=time.monotonic):
    """Run one labeling job from the launch parameters and return the process exit code.

    The parameters are the definition document. The job name is logged at entry; the definition itself and
    its task token are never logged.
    """
    environ = os.environ if environ is None else environ
    started_at = clock()
    definition = PipelineDefinition.from_params(params)
    logger.info(f"Point cloud labeling job: {definition.jobName}")
    stage = definition.stages.pop(0) if definition.stages else None

    work_dir = None
    input_name = None
    token = definition.externalSfnTaskToken
    try:
        if s3 is None:
            s3 = S3Access(bucket_regions=definition.bucketRegions if isinstance(definition.bucketRegions, dict) else {})
        launch = build_definition(definition, stage)
        input_name = launch.input_key
        if reporter is None:
            reporter = Reporter(token, s3, launch.results_bucket, launch.results_dir)
        reporter.install_sigterm_handler()
        work_dir = tempfile.mkdtemp(prefix="pcl-", dir=work_root)
        _execute(launch, work_dir, s3, reporter, environ, clock, started_at)
        reporter.success()
        return EXIT_OK
    except Exception as exc:
        failure = classify_exception(exc, input_name)
        if not isinstance(exc, PclError):
            logger.error("Unexpected failure: %s", scrub(traceback.format_exc(), (token,)))
        if reporter is None:
            reporter = Reporter(token, s3)
        reporter.failure(failure.exit_code, failure.error_name, failure.message)
        return failure.exit_code
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


def _execute(launch, work_dir, s3, reporter, environ, clock, started_at):
    options = launch.options
    if options.dropped_reserved or options.dropped_unknown:
        logger.warning("Run option keys dropped: reserved %s, unknown %s",
                       options.dropped_reserved, options.dropped_unknown)

    preflight.harden_environment(work_dir, launch.deployer.allow_noncommercial, environ)
    origin, entry = weights_module.resolve_weights_source(launch.deployer, options.architecture)
    preflight.run_preflight()

    extension = ingest.input_extension(launch.input_key)
    ingest.confine_input_key(launch.input_bucket, launch.input_key, launch.asset_root_bucket, launch.asset_root_key)
    head = s3.head(launch.input_bucket, launch.input_key, launch.input_version_id)
    ingest.check_size_and_disk(int(head["ContentLength"]), launch.deployer.max_input_bytes, work_dir)
    version_id = launch.input_version_id or head.get("VersionId") or ""

    # Imported here: the upstream detector and the builders that depend on it load after the pre-flight.
    from . import attributes, sidecar
    from .backend import BACKENDS, BackendHolder, installed_factory, make_factory
    pipeline_module = importlib.import_module("pointcloud_detect.pipeline")
    config_module = importlib.import_module("pointcloud_detect.config")
    mmdet3d_module = importlib.import_module("pointcloud_detect.backends.mmdet3d")

    if origin == weights_module.ORIGIN_OPERATOR:
        weights = weights_module.prepare_operator_weights(s3, entry, work_dir)
        weights_path = weights.path
    else:
        weights = weights_module.optin_weights_info(mmdet3d_module.SCANNET_CLASSES)
        weights_path = "pretrained"

    input_path = os.path.join(work_dir, ingest.stage_name(extension))
    downloaded = s3.download(launch.input_bucket, launch.input_key, input_path, version_id)
    output_dir = os.path.join(work_dir, "out")
    os.makedirs(output_dir, exist_ok=True)

    planning_config = ingest.build_config(config_module.PipelineConfig, options, weights_path, output_dir, None)
    route = ingest.plan_route(pipeline_module, planning_config, input_path, launch.input_key)
    if route == ingest.ROUTE_WHOLE:
        config = ingest.build_config(
            config_module.PipelineConfig, options, weights_path, output_dir, options.max_points)
    else:
        config = planning_config
        logger.info("Tiled route: the point cap is not passed to the detector.")
    header_count = ingest.header_point_count(input_path)

    guard = None
    if route == ingest.ROUTE_STREAMING:
        guard = tiles.TileGuard(tiles.parse_limit_seconds(environ), launch.input_key, clock=clock,
                                started_at=started_at)
    holder = BackendHolder()
    factory = make_factory(weights, holder=holder, guard=guard, min_confidence=options.confidence)
    with installed_factory(pipeline_module, factory), ingest.CountingHooks(pipeline_module) as hooks:
        if guard is None:
            result = pipeline_module.run_pipeline(input_path, config)
        else:
            streaming_module = importlib.import_module("pointcloud_detect.streaming")
            with tiles.PlanHook(streaming_module, guard):
                result = pipeline_module.run_pipeline(input_path, config)
    if result.segmentation is not None:
        raise PclError("The detector returned a segmentation although segmentation is off.",
                       error_name="SegmentationProduced")
    ingest.assert_no_segmentation_output(output_dir)

    name = sidecar.source_name_of(launch.input_key)
    subdir = ingest.relative_subdir(launch.relative_path, launch.input_key, launch.asset_id)
    completed_at = sidecar.utc_timestamp()
    common = BACKENDS["mmdetection3d"].detect_to_common(result)
    document = sidecar.build_sidecar({
        "source": {
            "path": ingest.source_asset_path(launch.relative_path, subdir, name),
            "versionId": downloaded["versionId"],
            "size": downloaded["size"],
            "sha256": downloaded["sha256"],
            "format": extension.lstrip("."),
            "pointCount": header_count if header_count is not None else hooks.points_read,
        },
        "weights": weights,
        "architecture": options.architecture,
        "options": options,
        "route": route,
        "header_count": header_count,
        "points_read": hooks.points_read,
        "points_after_voxel": hooks.points_after_voxel,
        "bounds_min": result.scene_bounds_min,
        "bounds_max": result.scene_bounds_max,
        "detections": common,
        "execution_id": launch.execution_id,
        "completed_at": completed_at,
    })
    # The input stays on disk only while the viewer tile step may read it, which runs after the sidecar and
    # the attributes are written. With no tile step it is deleted before the first upload.
    tiles_wanted = _viewer_tiles_wanted(launch, options)
    if not tiles_wanted:
        os.remove(input_path)

    sidecar_key = launch.output_dir + subdir + sidecar.sidecar_name(name)
    s3.put_json(launch.output_bucket, sidecar_key, sidecar.to_json_bytes(document))
    logger.info("Sidecar written with %d detections.", len(document["detections"]))

    if launch.metadata_bucket and launch.metadata_dir:
        attribute_document = attributes.build_attributes(
            document["detections"], options.architecture, weights.sha256, downloaded["versionId"],
            completed_at, options.confidence)
        attribute_key = launch.metadata_dir + subdir + sidecar.attribute_name(name)
        try:
            s3.put_json(launch.metadata_bucket, attribute_key, attributes.to_json_bytes(attribute_document))
        except Exception as error:
            cause = f"The detections sidecar was written, but the file attributes could not be ({type(error).__name__})."
            logger.error(cause)
            reporter.write_status_file("AttributeWriteFailed", cause)

    if tiles_wanted:
        try:
            _write_viewer_tiles(launch, options, input_path, header_count, downloaded, s3, reporter, environ,
                                clock, started_at)
        finally:
            os.remove(input_path)


def _viewer_tiles_wanted(launch, options):
    """True when this run writes viewer tiles: the option is on and the launch names a tile folder."""
    if not options.viewer_tiles:
        logger.info("Viewer tiles are turned off for this run.")
        return False
    if not launch.viewer_tiles_bucket or not viewer_tiles.is_tile_folder(launch.viewer_tiles_dir):
        logger.info("The launch names no viewer tile location, so no viewer tiles are written.")
        return False
    # The folder is bound to this run's input: the job role may write to any file's tile folder in the
    # auxiliary bucket, so the code allows only the input's own, and only for a file of its own asset.
    own = viewer_tiles.input_tile_folder(launch.database_id, launch.input_key)
    if (own is None or launch.viewer_tiles_dir != own or not launch.asset_root_bucket
            or launch.input_bucket != launch.asset_root_bucket):
        logger.warning("The viewer tile location is not this input file's own folder, so no viewer tiles are written.")
        return False
    return True


def _write_viewer_tiles(launch, options, input_path, header_count, downloaded, s3, reporter, environ, clock,
                        started_at):
    """The viewer tiles step, after the sidecar and the attributes are safe. It never fails the run."""
    viewer_tiles.write_viewer_tiles_best_effort(
        lambda: viewer_tiles.read_chunks(input_path, options.max_points),
        s3, reporter, launch.viewer_tiles_bucket, launch.viewer_tiles_dir,
        execution_id=launch.execution_id,
        source_version_id=downloaded["versionId"],
        total_hint=header_count,
        limit_seconds=tiles.parse_limit_seconds(environ),
        elapsed_seconds=clock() - started_at,
        clock=clock)


def self_check(work_root=WORK_ROOT):
    """Check the runtime without S3 or a job: environment, pre-flight, upstream names, backend class.

    Prints a JSON report and returns 0, or the exit code of the first failure.
    """
    work_dir = tempfile.mkdtemp(prefix="pcl-selfcheck-", dir=work_root)
    try:
        preflight.harden_environment(work_dir, False)
        report = preflight.run_preflight()
        from .backend import VamsDetectionBackend
        from .definition import RunOptions

        pipeline_module = importlib.import_module("pointcloud_detect.pipeline")
        config_module = importlib.import_module("pointcloud_detect.config")
        mmdet3d_module = importlib.import_module("pointcloud_detect.backends.mmdet3d")
        streaming_module = importlib.import_module("pointcloud_detect.streaming")
        for module, attribute in ((pipeline_module, "create_detection_backend"), (pipeline_module, "_plan_ingest"),
                                  (pipeline_module, "run_pipeline"), (streaming_module, "plan_tile_extents"),
                                  (mmdet3d_module, "MMDet3DDetectionBackend"),
                                  (mmdet3d_module, "_find_mmdet3d_configs_dir"),
                                  (config_module, "PipelineConfig")):
            if not hasattr(module, attribute):
                logger.error("The upstream detector has no %s.%s.", module.__name__, attribute)
                raise UpstreamContractError(UPSTREAM_MESSAGE)
        if not issubclass(VamsDetectionBackend, mmdet3d_module.MMDet3DDetectionBackend):
            raise UpstreamContractError(UPSTREAM_MESSAGE)
        ingest.build_config(config_module.PipelineConfig, RunOptions(), "pretrained", work_dir, None)
        report["upstreamNames"] = "ok"
        report["weightsOnly"] = os.environ.get(preflight.WEIGHTS_ONLY_ENV)
        print(json.dumps({"selfCheck": "ok", **report}))
        return EXIT_OK
    except Exception as exc:
        failure = classify_exception(exc)
        print(json.dumps({"selfCheck": "failed", "exitCode": failure.exit_code, "error": failure.error_name,
                          "message": failure.message}))
        return failure.exit_code
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s %(message)s")
    if "--self-check" in argv[1:]:
        return self_check()
    try:
        params = params_from_argv(argv)
    except DefinitionError as error:
        logger.error("%s", error.message)
        return error.exit_code
    return run(params)


if __name__ == "__main__":
    sys.exit(main())
