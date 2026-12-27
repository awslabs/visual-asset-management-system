#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
VAMS NVIDIA FoundationFlow container

1. Load the pipeline definition and check the run options
2. Download the input (a pair or sequence bundle, or five pair files) at the run's version, check it
   and extract what the run reads
3. Fetch the pinned checkpoint (EFS cache, S3 backup, or Hugging Face) and verify its SHA-256
4. Run FoundationFlow on each frame pair, within the GPU's memory budget
5. Write the outputs beside the input (scene flow arrays, visualization, point cloud, sequence video),
   one attribute document per output and the run report, then upload them
6. Back the model cache up to S3

S3 transfers use the AWS CLI. The pipelineEnd Lambda reports the result to the workflow: this process
exits non-zero on failure, and nothing is written to the asset unless every pair succeeded.
"""

import json
import logging
import os
import shutil
import subprocess  # nosec B404 - the AWS CLI, with argument lists only
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import urlparse

import manifest_io
import sceneflow_rules
from model_manager import (CHECKPOINT_FILENAME, PINNED_REVISION, REPO_ID, S3_HF_CACHE_PREFIX,
                           backup_cache_to_s3, fetch_checkpoint)

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")

INPUT_DIR = Path("/tmp/input")  # nosec B108 - the job's own scratch folder in its container
EXTRACT_DIR = Path("/tmp/extracted")  # nosec B108
OUTPUT_DIR = Path("/tmp/output")  # nosec B108
# The shared EFS file system is mounted at one path by every pipeline of the Cosmos nested stack, so the
# cache directory names this pipeline, from its S3 prefix.
HF_CACHE_BASE = f"/mnt/efs/cosmos-models/hf_cache/{S3_HF_CACHE_PREFIX.split('/')[0]}"
UPSTREAM_COMMIT_FILE = Path("/opt/foundationflow/VAMS_UPSTREAM_COMMIT")
_MISSING_VERSION_MARKERS = ("NoSuchVersion", "NoSuchKey", "(404)", "(405)", "MethodNotAllowed")


class RunError(RuntimeError):
    """A run that cannot complete; the message is the run's failure reason."""


def describe_definition_source(definition_source: str) -> str:
    kind = "inline JSON" if definition_source.lstrip().startswith("{") else "file path"
    return f"{kind}, {len(definition_source)} characters"


def load_pipeline_definition() -> Dict:
    """The pipeline definition from the command line (inline JSON or a file path) or PIPELINE_DEFINITION."""
    if len(sys.argv) > 1:
        source = sys.argv[1]
    elif "PIPELINE_DEFINITION" in os.environ:
        source = os.environ["PIPELINE_DEFINITION"]
    else:
        raise ValueError("No pipeline definition provided via command line or PIPELINE_DEFINITION env var")
    logger.info(f"Loading pipeline definition: {describe_definition_source(source)}")
    try:
        return json.loads(source)
    except json.JSONDecodeError:
        pass
    path = Path(source)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    raise ValueError(f"Could not parse the pipeline definition ({describe_definition_source(source)})")


def parse_s3_uri(s3_uri: str) -> Tuple[str, str]:
    parsed = urlparse(s3_uri)
    return parsed.netloc, parsed.path.lstrip("/")


def compute_relative_subdir(input_s3_path: str, asset_id: str, relative_path: str = "") -> str:
    """The input's subdirectory within its asset: the folder of its manifest ``relativePath`` when the
    definition names one (only its first '/' removed, so '//x' keeps its empty-named folder), else the key
    segments between the asset ID and the file name."""
    relative = str(relative_path or "")
    relative = (relative[1:] if relative.startswith("/") else relative).rstrip("/")
    if relative:
        return relative.rsplit("/", 1)[0] + "/" if "/" in relative else ""
    _, key = parse_s3_uri(input_s3_path)
    parts = key.split("/")
    try:
        index = parts.index(asset_id)
    except ValueError:
        logger.warning(f"Asset ID {asset_id} not found in S3 path {input_s3_path}")
        return ""
    sub = parts[index + 1:-1]
    return "/".join(sub) + "/" if sub else ""


def _aws(command: List[str], what: str) -> subprocess.CompletedProcess:
    result = subprocess.run(command, capture_output=True, text=True)  # nosemgrep: dangerous-subprocess-use-audit
    if result.returncode != 0:
        raise RunError(f"{what} failed: {(result.stderr or '').strip()[-400:]}")
    return result


def input_download_command(s3_uri: str, local_path: Path, version_id: str = "") -> list:
    """The AWS CLI command that downloads an input file, at ``version_id`` when given."""
    if not version_id:
        return ["aws", "s3", "cp", s3_uri, str(local_path), *manifest_io.s3_region_args(s3_uri)]
    bucket, _, key = s3_uri[len("s3://"):].partition("/")
    return ["aws", "s3api", "get-object", "--bucket", bucket, "--key", key, "--version-id", version_id,
            str(local_path), *manifest_io.s3_region_args(s3_uri)]


def object_size(s3_uri: str, version_id: str = "") -> int:
    bucket, _, key = s3_uri[len("s3://"):].partition("/")
    command = ["aws", "s3api", "head-object", "--bucket", bucket, "--key", key, "--output", "json",
               *manifest_io.s3_region_args(s3_uri)]
    if version_id:
        command += ["--version-id", version_id]
    return int(json.loads(_aws(command, f"Reading the size of {s3_uri}").stdout)["ContentLength"])


def download_input(s3_uri: str, local_path: Path, version_id: str = "") -> None:
    local_path.parent.mkdir(parents=True, exist_ok=True)
    size = object_size(s3_uri, version_id)
    free = shutil.disk_usage(str(local_path.parent)).free
    if size * 2 > free:
        raise RunError(f"{local_path.name} is {size} bytes; the job has {free} bytes of free disk for it and its "
                       "extracted contents")
    logger.info(f"Downloading {s3_uri} ({size} bytes)" + (f" at version {version_id}" if version_id else ""))
    result = subprocess.run(input_download_command(s3_uri, local_path, version_id),  # nosemgrep: dangerous-subprocess-use-audit
                            capture_output=True, text=True)
    if result.returncode != 0:
        if version_id and any(marker in (result.stderr or "") for marker in _MISSING_VERSION_MARKERS):
            raise RunError(f"The input file {s3_uri} at version {version_id} no longer exists; it was deleted "
                           "after the run started.")
        raise RunError(f"Downloading {s3_uri} failed: {(result.stderr or '').strip()[-400:]}")


def upload_tree(local_dir: Path, s3_prefix_uri: str) -> int:
    """Uploads every file under ``local_dir`` to ``s3_prefix_uri`` + its relative path. Returns the count."""
    files = [p for p in local_dir.rglob("*") if p.is_file()]
    if not files:
        return 0
    _aws(["aws", "s3", "cp", str(local_dir), s3_prefix_uri, "--recursive", "--only-show-errors",
          *manifest_io.s3_region_args(s3_prefix_uri)], f"Uploading to {s3_prefix_uri}")
    return len(files)


def upload_text(text: str, s3_uri: str) -> None:
    local = OUTPUT_DIR / "results-staging" / Path(parse_s3_uri(s3_uri)[1]).name
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(text, encoding="utf-8")
    _aws(["aws", "s3", "cp", str(local), s3_uri, "--content-type", "application/json", "--only-show-errors",
          *manifest_io.s3_region_args(s3_uri)], f"Uploading {s3_uri}")


def prefix_uri(path_uri: str, relative_subdir: str) -> str:
    """``s3://bucket/<path>/`` + the relative subfolder, kept exactly (empty segments included)."""
    bucket, base = parse_s3_uri(path_uri)
    base = base.rstrip("/") + "/"
    return f"s3://{bucket}/{base}{relative_subdir}"


def gather_inputs(definition: dict, input_form: str, options: dict):
    """(Bundle, primary input relative path, output stem) after downloading and checking the input."""
    import inputs  # noqa: PLC0415 - numpy and Pillow load only once the definition is valid

    if input_form == sceneflow_rules.INPUT_FORM_PAIR_FILES:
        files = definition.get("inputFiles") or []
        roles = sceneflow_rules.pair_file_roles([entry.get("uri", "") for entry in files])
        by_uri = {entry.get("uri", ""): entry for entry in files}
        local = {}
        for role, uri in roles.items():
            entry = by_uri[uri]
            extension = Path(parse_s3_uri(uri)[1]).suffix.lower()
            path = INPUT_DIR / f"{role}{extension}"
            download_input(uri, path, entry.get("versionId") or "")
            local[role] = path
        rgb1 = by_uri[roles["rgb1"]]
        bundle = inputs.Bundle(pairs=[inputs.PairFiles(name="pair", **local)])
        return bundle, rgb1.get("relativePath") or "", inputs.stem_of(parse_s3_uri(rgb1["uri"])[1]), \
            rgb1["uri"], rgb1.get("versionId") or ""
    input_uri = definition.get("inputS3AssetFilePath") or ""
    if not input_uri:
        raise RunError("inputS3AssetFilePath is required")
    name = Path(parse_s3_uri(input_uri)[1]).name
    zip_path = INPUT_DIR / name
    version_id = definition.get("inputVersionId") or ""
    download_input(input_uri, zip_path, version_id)
    bundle = inputs.open_bundle(zip_path, EXTRACT_DIR, input_form, options)
    return bundle, definition.get("inputRelativePath") or "", inputs.stem_of(name), input_uri, version_id


def run(definition: dict) -> dict:
    """Processes one run; returns the report. Raises RunError or RuleError with the failure reason."""
    import inference  # noqa: PLC0415
    import inputs  # noqa: PLC0415
    import outputs  # noqa: PLC0415

    started = time.time()
    manifest_io.register_bucket_regions(definition.get("bucketRegions"))
    input_form = definition.get("inputForm") or sceneflow_rules.INPUT_FORM_PAIR_BUNDLE
    if input_form not in sceneflow_rules.INPUT_FORMS:
        raise RunError(f"Unknown input form {input_form!r}")
    options = sceneflow_rules.parse_options(definition.get("options") or {})
    asset_id = definition.get("assetId") or ""
    files_path = definition.get("outputS3AssetFilesPath") or ""
    metadata_path = definition.get("outputS3AssetMetadataPath") or ""
    results_path = definition.get("outputS3AssetResultsPath") or ""
    s3_model_bucket = os.environ.get("S3_MODEL_BUCKET", "")
    if not asset_id:
        raise RunError("assetId is required in the pipeline definition")
    if not files_path:
        raise RunError("outputS3AssetFilesPath is required in the pipeline definition")
    if not s3_model_bucket:
        raise RunError("S3_MODEL_BUCKET environment variable is required")

    upstream_commit = UPSTREAM_COMMIT_FILE.read_text().strip() if UPSTREAM_COMMIT_FILE.exists() else "unknown"
    logger.info(f"FoundationFlow commit {upstream_commit}; input form {input_form}; options {options}")

    # Step 1: input
    bundle, relative_path, stem, primary_uri, version_id = gather_inputs(definition, input_form, options)
    if bundle.overrides:
        merged = dict(options)
        merged.update(bundle.overrides)
        options = sceneflow_rules.parse_options(merged)
        logger.info(f"sceneflow.json overrides: {bundle.overrides}")
    relative_subdir = compute_relative_subdir(primary_uri, asset_id, relative_path)
    logger.info(f"{len(bundle.pairs)} frame pair(s); outputs at '{relative_subdir}{stem}.sceneflow.*'")

    # Step 2: checkpoint
    hf_home = HF_CACHE_BASE
    os.environ["HF_HOME"] = hf_home
    checkpoint, checkpoint_source = fetch_checkpoint(hf_home, s3_model_bucket, os.environ.get("HF_TOKEN", ""))

    # Step 3: model and budget
    model = inference.load_model(checkpoint, options["PRECISION"])
    precision = inference.precision_in_use(model)
    correlation = inference.correlation_backend()
    gpu = inference.gpu_description()
    budget = inputs.pixel_budget(inference.free_gpu_bytes(), precision)
    logger.info(f"GPU {gpu}; precision {precision}; budget about {budget} pixels per frame")

    files_dir = OUTPUT_DIR / "files"
    metadata_dir = OUTPUT_DIR / "metadata"
    video_frames = OUTPUT_DIR / "video-frames"
    for folder in (files_dir, metadata_dir, video_frames):
        folder.mkdir(parents=True, exist_ok=True)

    is_sequence = input_form == sceneflow_rules.INPUT_FORM_SEQUENCE_BUNDLE
    pair_rows = []
    written: List[str] = []
    attributes_base = {
        "sceneflow_model": REPO_ID,
        "sceneflow_checkpoint_revision": PINNED_REVISION,
        "sceneflow_upstream_commit": upstream_commit,
        "sceneflow_licence": outputs.LICENCE,
        "sceneflow_depth_scale": f"{options['DEPTH_SCALE']:g}",
        "sceneflow_depth_units": f"PNG {options['DEPTH_PNG_UNITS_PER_METER']:g} units per metre; .npy float in metres",
        "sceneflow_precision": precision,
        "sceneflow_correlation": correlation,
        "sceneflow_gpu": gpu,
        "sceneflow_input_version_id": version_id,
        "sceneflow_axes": outputs.AXES,
    }
    first_attributes = {}
    for index, pair in enumerate(bundle.pairs):
        frames = inputs.load_frames(pair, options, budget)
        flow, seconds, peak = inference.predict(model, frames, options["DEPTH_SCALE"], options["CAMERA_MOTION_FUSION"])
        valid = inputs.valid_depth_mask(frames.depth1, frames.depth2)
        stats = outputs.flow_statistics(flow, valid)
        height, width = frames.depth1.shape
        row = {
            "pair": pair.name, "seconds": round(seconds, 3), "peakGpuMemoryBytes": peak,
            "resolution": f"{width}x{height}", "downscaleFactor": round(frames.downscale_factor, 4),
            "validDepthFraction": round(frames.valid_fraction, 4),
            "meanFlow2dPx": round(stats["mean_flow2d_px"], 3), "meanFlow3dMm": round(stats["mean_flow3d_mm"], 3),
        }
        pair_rows.append(row)
        logger.info(f"Pair {index + 1}/{len(bundle.pairs)} {pair.name}: {row}")
        pair_attributes = dict(attributes_base, **{
            "sceneflow_resolution": row["resolution"],
            "sceneflow_downscale_factor": f"{frames.downscale_factor:g}",
            "sceneflow_runtime_seconds": f"{seconds:.3f}",
            "sceneflow_mean_flow2d_px": f"{stats['mean_flow2d_px']:.3f}",
            "sceneflow_mean_flow3d_mm": f"{stats['mean_flow3d_mm']:.3f}",
            "sceneflow_valid_depth_fraction": f"{frames.valid_fraction:.4f}",
        })
        panel = outputs.visualization(frames.rgb1, frames.rgb2, flow)
        if is_sequence:
            npz_name = f"{stem}/{pair.name}.sceneflow.npz"
            (files_dir / stem).mkdir(parents=True, exist_ok=True)
            outputs.write_npz(files_dir / npz_name, flow, frames.intrinsics, valid, options["DEPTH_SCALE"])
            written.append(npz_name)
            (metadata_dir / stem).mkdir(parents=True, exist_ok=True)
            (metadata_dir / f"{npz_name}.attribute.json").write_text(
                outputs.attribute_document(dict(pair_attributes, sceneflow_pair=pair.name)))
            outputs.write_png(video_frames / f"frame_{index:06d}.png", panel)
        if index == 0:
            first_attributes = pair_attributes
            outputs.write_png(files_dir / f"{stem}.sceneflow.png", panel)
            written.append(f"{stem}.sceneflow.png")
            if not is_sequence:
                outputs.write_npz(files_dir / f"{stem}.sceneflow.npz", flow, frames.intrinsics, valid,
                                  options["DEPTH_SCALE"])
                written.append(f"{stem}.sceneflow.npz")
            if options["WRITE_POINT_CLOUD"]:
                xyz, point_flow, rgb = outputs.point_cloud(frames.depth1, frames.intrinsics, flow.flow3d, valid,
                                                           options["POINT_CLOUD_MAX_POINTS"])
                points = outputs.write_ply(files_dir / f"{stem}.sceneflow.ply", xyz, point_flow, rgb)
                first_attributes = dict(first_attributes, sceneflow_point_count=str(points))
                written.append(f"{stem}.sceneflow.ply")

    if is_sequence and options["WRITE_VIDEO"]:
        outputs.encode_video(sorted(video_frames.glob("frame_*.png")), files_dir / f"{stem}.sceneflow.mp4")
        written.append(f"{stem}.sceneflow.mp4")

    # One attribute document per top-level output, at its final asset-relative path.
    for name in written:
        if "/" in name:
            continue
        values = dict(first_attributes)
        if is_sequence:
            values["sceneflow_pairs"] = str(len(pair_rows))
        (metadata_dir / f"{name}.attribute.json").write_text(outputs.attribute_document(values))

    report = {
        "pipeline": "nvidia-foundationflow-v1",
        "model": REPO_ID,
        "checkpoint": {"file": CHECKPOINT_FILENAME, "revision": PINNED_REVISION, "source": checkpoint_source},
        "upstreamCommit": upstream_commit,
        "inputForm": input_form,
        "options": options,
        "gpu": gpu,
        "precision": precision,
        "correlation": correlation,
        "pixelBudget": budget,
        "pairsProcessed": len(pair_rows),
        "outputs": [f"{relative_subdir}{name}" for name in written],
        "licence": outputs.LICENCE,
        "finishedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elapsedSeconds": round(time.time() - started, 1),
        "pairs": pair_rows,
    }

    # Step 5: upload, only after every pair succeeded
    count = upload_tree(files_dir, prefix_uri(files_path, relative_subdir))
    logger.info(f"Uploaded {count} output file(s)")
    if metadata_path:
        upload_tree(metadata_dir, prefix_uri(metadata_path, relative_subdir))
    else:
        logger.warning("No metadata output path; the outputs' attributes are not written")
    if results_path:
        bucket, base = parse_s3_uri(results_path)
        upload_text(outputs.report_text(report), f"s3://{bucket}/{base.rstrip('/')}/sceneflow-report.json")

    # Step 6: cache backup (non-fatal)
    try:
        backup_cache_to_s3(hf_home=hf_home, s3_bucket=s3_model_bucket)
    except Exception as error:  # nosec B110 - the backup never fails a finished run
        logger.warning(f"Model cache backup failed (non-fatal): {error}")
    return report


def report_refusal(definition: dict, error: Exception) -> bool:
    """Records an input refusal as the run's outcome through the results channel
    (``execution.status.json``, status FAILED, the refusal as its cause) so the execution shows which file
    broke which rule. Nothing has been written to the asset at this point. Returns False when the run has
    no results folder, and the caller fails the job instead."""
    results_path = (definition or {}).get("outputS3AssetResultsPath") or ""
    if not results_path:
        return False
    bucket, base = parse_s3_uri(results_path)
    body = {"status": "FAILED", "error": "FoundationFlowInputRefused", "cause": str(error)[:1024]}
    upload_text(json.dumps(body), f"s3://{bucket}/{base.rstrip('/')}/execution.status.json")
    return True


def main():
    start = time.time()
    definition = {}
    try:
        logger.info("VAMS NVIDIA FoundationFlow pipeline starting")
        definition = load_pipeline_definition()
        report = run(definition)
        logger.info(f"Pipeline completed in {time.time() - start:.1f}s: {report['pairsProcessed']} pair(s), "
                    f"outputs {report['outputs']}")
    except sceneflow_rules.RuleError as refusal:
        logger.error(f"Input refused: {refusal}")
        if report_refusal(definition, refusal):
            logger.info("The refusal is recorded as the execution's outcome; nothing was written to the asset")
            return
        raise
    except Exception as error:
        logger.error(f"Pipeline failed: {error}")
        sys.stdout.flush()
        sys.stderr.flush()
        raise


if __name__ == "__main__":
    main()
