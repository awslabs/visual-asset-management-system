"""
VAMS Cosmos Transfer 2.5 Container Wrapper

Orchestrates the full pipeline:
1. Load pipeline definition
2. Ensure models are cached (HF_HOME on EFS, with S3 backup)
3. Download source video from S3
4. Download control signal video from S3 (optional)
5. Run inference via cosmos-transfer2.5 examples/inference.py
6. Upload output video to S3

Container handles inference and S3 I/O only. SFN task callbacks are
handled by the pipelineEnd Lambda (triggered by the SFN state machine
after the Batch job completes). Container exits with code 0 on success
or non-zero on failure.
"""

import json
import logging
import os
import posixpath
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import manifest_io
from inference import run_inference
from model_manager import S3_HF_CACHE_PREFIX, ensure_models_cached

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

# No boto3 needed -- S3 operations use AWS CLI subprocess, SFN callbacks handled by pipelineEnd Lambda


# Directories
INPUT_DIR = Path("/tmp/input")
OUTPUT_DIR = Path("/tmp/output")
# One EFS filesystem is mounted at one path by ALL FOUR Cosmos pipelines, so a cache directory
# that does not name the pipeline is shared by all of them -- and the cache check asks only
# whether the directory holds any weights at all. The first pipeline to run would populate it
# and every other one would read a hit, skip its own S3 restore, and download its weights during
# inference instead, while the backup uploaded the combined directory to each pipeline's own
# prefix. This lay dormant only because the mount never worked -- an unmounted path is an empty
# local directory, so the check was correctly a miss -- so fixing the mount is what activates it.
# The segment comes from the S3 prefix that already identifies this pipeline, so the filesystem
# layout and the backup layout cannot drift apart.
HF_CACHE_BASE = f"/mnt/efs/cosmos-models/hf_cache/{S3_HF_CACHE_PREFIX.split('/')[0]}"


def describe_definition_source(definition_source: str) -> str:
    """How the pipeline definition was passed, for the job log: inline JSON or a file path, and its
    length. The text itself is not logged."""
    kind = "inline JSON" if definition_source.lstrip().startswith("{") else "file path"
    return f"{kind}, {len(definition_source)} characters"


def describe_definition(definition) -> str:
    """The parsed pipeline definition as the job log shows it: its top-level keys, not their values."""
    if isinstance(definition, dict):
        return f"keys {list(definition)}"
    return f"a JSON {type(definition).__name__}"


def load_pipeline_definition() -> Dict:
    """
    Load pipeline definition from command line argument or environment variable.

    Supports:
    - sys.argv[1]: JSON string or file path
    - PIPELINE_DEFINITION env var: JSON string or file path

    Returns:
        Pipeline definition dict

    Raises:
        ValueError: If definition cannot be loaded
    """
    definition_source = None

    # Try command line argument
    if len(sys.argv) > 1:
        definition_source = sys.argv[1]
    # Try environment variable
    elif "PIPELINE_DEFINITION" in os.environ:
        definition_source = os.environ["PIPELINE_DEFINITION"]
    else:
        raise ValueError("No pipeline definition provided via command line or PIPELINE_DEFINITION env var")

    logger.info(f"Loading pipeline definition: {describe_definition_source(definition_source)}")

    # Try parsing as JSON string first
    try:
        return json.loads(definition_source)
    except json.JSONDecodeError:
        pass

    # Try loading as file path
    try:
        definition_path = Path(definition_source)
        if definition_path.exists():
            with open(definition_path, "r") as f:
                return json.load(f)
    except OSError as e:
        # An OSError names the path it was given, which here can be the inline text.
        logger.warning(f"Failed to load as file: {e.strerror or type(e).__name__}")
    except Exception as e:
        logger.warning(f"Failed to load as file: {e}")

    raise ValueError(
        f"Could not parse pipeline definition as JSON or load from file "
        f"({describe_definition_source(definition_source)})")


def parse_s3_uri(s3_uri: str) -> Tuple[str, str]:
    """
    Parse S3 URI into bucket and key.

    Args:
        s3_uri: S3 URI (s3://bucket/key)

    Returns:
        Tuple of (bucket, key)
    """
    parsed = urlparse(s3_uri)
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    return bucket, key


# The error text the AWS CLI prints when the requested version no longer exists: NoSuchVersion on a
# GET, 404/405 for a deleted key or a delete marker. Any other failure (a 400 such as a wrong Region
# or a 403) is reported with the CLI's own message.
_MISSING_VERSION_MARKERS = ("NoSuchVersion", "NoSuchKey", "(404)", "(405)", "MethodNotAllowed")


def input_download_command(s3_uri: str, local_path: Path, version_id: str = "") -> list:
    """The AWS CLI command that downloads the input file. With a version it reads that exact version
    (`aws s3 cp` cannot take one); without one it is the plain copy of the current object. The key is
    everything after the bucket, exactly as `aws s3 cp` reads it."""
    if not version_id:
        return ["aws", "s3", "cp", s3_uri, str(local_path), *manifest_io.s3_region_args(s3_uri)]
    bucket, _, key = s3_uri[len("s3://"):].partition("/")
    return ["aws", "s3api", "get-object", "--bucket", bucket, "--key", key, "--version-id", version_id,
            str(local_path), *manifest_io.s3_region_args(s3_uri)]


def download_from_s3(s3_uri: str, local_path: Path, version_id: str = "") -> None:
    """
    Download file from S3 using AWS CLI.

    Args:
        s3_uri: S3 URI (s3://bucket/key)
        local_path: Local file path to save to
    """
    local_path.parent.mkdir(parents=True, exist_ok=True)

    logger.info(f"Downloading from S3: {s3_uri} -> {local_path}")
    result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        input_download_command(s3_uri, local_path, version_id),
        capture_output=True, text=True
    )  # nosemgrep: dangerous-subprocess-use-audit
    if result.returncode != 0:
        if version_id and any(marker in (result.stderr or "") for marker in _MISSING_VERSION_MARKERS):
            raise RuntimeError(
                f"The input file {s3_uri} at version {version_id} no longer exists; it was deleted "
                f"after the run started.")
        raise RuntimeError(f"S3 download failed: {result.stderr}")
    logger.info(f"Downloaded {local_path.stat().st_size} bytes from S3")


def upload_to_s3(local_path: Path, s3_uri: str) -> None:
    """
    Upload file to S3 using AWS CLI.

    Args:
        local_path: Local file path to upload
        s3_uri: S3 URI (s3://bucket/key)
    """
    logger.info(f"Uploading to S3: {local_path} -> {s3_uri}")
    result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["aws", "s3", "cp", str(local_path), s3_uri, *manifest_io.s3_region_args(s3_uri)],
        capture_output=True, text=True
    )  # nosemgrep: dangerous-subprocess-use-audit
    if result.returncode != 0:
        raise RuntimeError(f"S3 upload failed: {result.stderr}")
    logger.info(f"Uploaded {local_path.stat().st_size} bytes to S3")


# The control input is a file of the run's asset, named relative to the asset root.
MAX_CONTROL_PATH_LENGTH = 1024
_CONTROL_PATH_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_PATH_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
CONTROL_PATH_RULE = (
    "The control path must name a file in the asset, relative to the asset root: no URI scheme, "
    f"backslash, control character, or '.', '..' or empty path segment, at most {MAX_CONTROL_PATH_LENGTH} "
    "characters")


NO_ASSET_ROOT_RULE = "A control path is not available on a step whose input file an earlier step produced."
NESTED_CONTROL_PATH_RULE = ("The control path must name a file of the run's asset, not of an asset stored "
                            "inside its folder.")
NESTED_LOCATIONS_UNKNOWN = ("A control path is not available: VAMS could not list the assets stored inside the "
                            "run's asset. The asset location index may not be ready (run the assetLocationIndex "
                            "migration step), the read failed (run again), or more than 2,000 are stored there.")


# The preview file marker, `{file}.previewFile.{ext}` (the backend's `s3PathPatterns`).
PREVIEW_FILE_PATTERN = ".previewFile."


# `normalize_location`, `_is_preview_of` and `contains` repeat the backend's location rule
# (`common/assetLocations.py`), because pipeline code cannot import `backend/`;
# `backendPipelines/tests/test_cosmos_control_location_rule_matches_core.py` holds them to it.
def normalize_location(key: Optional[str]) -> str:
    """The location key in its stored S3 form: no leading ``/``; empty for no location."""
    return (key or "").lstrip("/")


def _is_preview_of(base_key: str, object_key: str) -> bool:
    """Whether ``object_key`` is ``{base_key}.previewFile.{ext}``, a preview directly beside the base key."""
    stem = base_key + PREVIEW_FILE_PATTERN
    if not object_key.startswith(stem):
        return False
    extension = object_key[len(stem):]
    return bool(extension) and "/" not in extension


def contains(location: Optional[str], object_key: Optional[str]) -> bool:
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


def nested_locations_of_root(manifest, bucket, root):
    """The stored locations of other assets nested in the run asset's location (``root`` in ``bucket``),
    from the manifest's ``assetNestedLocations``, which VAMS writes when the execution starts: ``[]`` when
    none are. None when the manifest does not say (no such field, or a record VAMS could not complete), so
    a file of the asset named by a run setting cannot be shown to be the asset's own."""
    records = manifest.get("assetNestedLocations") if isinstance(manifest, dict) else None
    if not isinstance(records, list) or not bucket or not normalize_location(root):
        return None
    root = normalize_location(root)
    for record in records:
        if (isinstance(record, dict) and record.get("bucket") == bucket
                and normalize_location(record.get("assetRootS3Key")) == root):
            locations = record.get("locations")
            if not isinstance(locations, list) or not all(isinstance(loc, str) for loc in locations):
                return None
            return locations
    return []


def held_by_nested(nested_locations, object_key) -> bool:
    """Whether a location of another asset nested in the run asset's holds ``object_key``: the key is
    that asset's file."""
    return any(contains(location, object_key) for location in nested_locations or ())


def run_nested_locations(definition: Dict):
    """The stored locations of other assets nested in the run's asset root, from the step's manifest
    (``inputManifestS3Location``, an ``s3://`` location VAMS wrote): ``[]`` when none are, None when the
    manifest cannot be read or does not list them. Never read from the definition itself."""
    location = definition.get("inputManifestS3Location") or ""
    if not isinstance(location, str) or not location.startswith("s3://"):
        return None
    # The root's bucket as control_input_s3_uri takes it: the input's bucket when none is named.
    bucket = definition.get("inputAssetRootBucket") or parse_s3_uri(definition.get("inputS3AssetFilePath") or "")[0]
    return nested_locations_of_root(
        manifest_io._get_json(location), (bucket or "").strip(),
        (definition.get("inputAssetRootS3Key") or "").strip())


def normalize_control_path(value) -> str:
    """The control input path as a file path relative to the asset root (a leading ``/`` names the
    asset root), or ``""`` when the definition names none. Any other value raises ``ValueError``."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if not isinstance(value, str):
        raise ValueError(CONTROL_PATH_RULE)
    path = value.strip()
    if (len(path) > MAX_CONTROL_PATH_LENGTH or _CONTROL_PATH_CONTROL_CHARACTERS.search(path)
            or "\\" in path or _CONTROL_PATH_SCHEME.match(path)):
        raise ValueError(CONTROL_PATH_RULE)
    segments = path.lstrip("/").split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise ValueError(CONTROL_PATH_RULE)
    return "/".join(segments)


def control_input_s3_uri(control_path: str, definition: Dict, input_s3_path: str, asset_id: str,
                         nested_locations=None) -> str:
    """The ``s3://`` URI of the control input: ``control_path`` under the asset root.

    The asset root is the manifest's ``inputAssetRootS3Key`` in ``inputAssetRootBucket`` (the input's
    bucket when the definition names no root bucket). A definition that names no asset root has no control
    input available and raises ``ValueError``, as does a path that is not a file within the root, or one
    that a location of another asset stored inside the root holds (``nested_locations``, from the step's
    manifest; None when the run does not list them, and then no control input is available)."""
    relative = normalize_control_path(control_path)
    if not relative:
        raise ValueError(CONTROL_PATH_RULE)
    input_bucket, input_key = parse_s3_uri(input_s3_path)
    root = (definition.get("inputAssetRootS3Key") or "").lstrip("/")
    bucket = definition.get("inputAssetRootBucket") or input_bucket
    if not root.strip("/"):
        raise ValueError(NO_ASSET_ROOT_RULE)
    root = root if root.endswith("/") else root + "/"
    key = posixpath.normpath(root + relative)
    if not key.startswith(root) or key == root.rstrip("/"):
        raise ValueError(CONTROL_PATH_RULE)
    if nested_locations is None:
        raise ValueError(NESTED_LOCATIONS_UNKNOWN)
    if held_by_nested(nested_locations, key):
        raise ValueError(NESTED_CONTROL_PATH_RULE)
    return f"s3://{bucket}/{key}"


def compute_relative_subdir(input_s3_path: str, asset_id: str, relative_path: str = "") -> str:
    """
    The input's subdirectory within its asset: the folder of its manifest ``relativePath`` when the
    definition names one, else the key segments between the asset ID and the filename.

    Example:
        relative_path: /test/pump.mp4 -> "test/"
    Example (no relative_path):
        input_s3_path: s3://bucket/xd130a6d6.../test/pump.mp4
        asset_id: xd130a6d6...
        -> "test/"

    Args:
        input_s3_path: Full S3 URI of input file
        asset_id: Asset ID
        relative_path: The input's manifest relativePath ("" when the definition names none)

    Returns:
        Relative subdirectory path (with trailing slash, or empty string)
    """
    # Only the first '/' is removed: '//clip.mp4' is its own file in the empty-named folder ('/').
    relative = str(relative_path or "")
    relative = (relative[1:] if relative.startswith("/") else relative).rstrip("/")
    if relative:
        return relative.rsplit("/", 1)[0] + "/" if "/" in relative else ""
    _, key = parse_s3_uri(input_s3_path)
    parts = key.split("/")

    # Find asset_id in path
    try:
        asset_id_idx = parts.index(asset_id)
    except ValueError:
        logger.warning(f"Asset ID {asset_id} not found in S3 path {input_s3_path}")
        return ""

    # Extract subdirectory between asset_id and filename
    subdir_parts = parts[asset_id_idx + 1:-1]

    if subdir_parts:
        return "/".join(subdir_parts) + "/"
    return ""


def find_output_video(output_dir: Path) -> Optional[Path]:
    """
    Find the generated video in the output directory.

    Cosmos Transfer 2.5 writes output to a subdirectory structure under the output dir, so the search
    is recursive.

    Selection is by sorted order, never by `rglob`'s own. `rglob` yields directory order, which is
    filesystem-dependent rather than sorted, so taking its first hit makes the choice arbitrary
    whenever a second .mp4 is present -- and an unrelated file uploaded as the generated video is a run
    that reports success with the wrong result. Exactly one object is uploaded from this result, so the
    choice is the result.

    Unlike Cosmos Predict 2.5, this pipeline has no expected output NAME to key on: nothing in the
    transfer inference path names the artifact it writes. So the name-matching half of that fix does
    not apply here, and reproducible ordering plus a named warning is the whole of it -- a run with
    more than one candidate says so in the log rather than choosing in silence.

    Args:
        output_dir: Directory to search

    Returns:
        Path to the selected video, or None when the directory holds no .mp4 at all
    """
    candidates = sorted((path for path in output_dir.rglob("*.mp4") if path.is_file()),
                        key=lambda path: str(path))

    if not candidates:
        logger.warning(f"No .mp4 files found in {output_dir}")
        return None

    if len(candidates) > 1:
        logger.warning(
            f"{len(candidates)} .mp4 files found in {output_dir} where one is expected; "
            f"selecting the first in sorted order: "
            f"{', '.join(str(path.relative_to(output_dir)) for path in candidates)}"
        )

    chosen = candidates[0]
    logger.info(f"Found output video: {chosen}")
    return chosen


def main():
    """Main pipeline execution.

    Container handles inference and S3 I/O only. SFN task callbacks are
    handled by the pipelineEnd Lambda (triggered by the SFN state machine
    after the Batch job completes). Container exits with code 0 on success
    or non-zero on failure.
    """
    start_time = time.time()

    try:
        # Load pipeline definition
        logger.info("=" * 80)
        logger.info("VAMS Cosmos Transfer 2.5 Pipeline Starting")
        logger.info("=" * 80)

        definition = load_pipeline_definition()
        # Each asset bucket's Region, so every S3 command below addresses the bucket where it is.
        manifest_io.register_bucket_regions(definition.get("bucketRegions"))
        logger.info(f"Pipeline definition loaded: {describe_definition(definition)}")

        # Extract required fields
        model_type = definition.get("modelType", "transfer")
        cosmos_prompt = definition.get("cosmosPrompt", "")
        input_parameters_prompt = definition.get("inputParametersPrompt")
        input_s3_asset_file_path = definition.get("inputS3AssetFilePath")
        # The S3 version the input file is read at, recorded at launch; "" reads the current object.
        input_version_id = definition.get("inputVersionId") or ""
        output_s3_asset_files_path = definition.get("outputS3AssetFilesPath")
        asset_id = definition.get("assetId")
        control_type = definition.get("controlType", "edge")
        control_path = definition.get("controlPath", "")

        # Get environment variables
        hf_token = os.environ.get("HF_TOKEN")
        s3_model_bucket = os.environ.get("S3_MODEL_BUCKET")

        # Set HF_HOME for native HuggingFace cache on EFS
        hf_home = HF_CACHE_BASE
        os.environ["HF_HOME"] = hf_home

        if hf_token:
            os.environ["HF_TOKEN"] = hf_token

        # Check for optional flags from the input configuration read from S3
        disable_guardrails = True
        control_weight = 1.0
        try:
            params = manifest_io.fetch_input_configuration(
                definition.get("inputConfigurationS3Location", ""))
            if params:
                disable_guardrails = str(params.get("DISABLE_GUARDRAILS", "true")).lower() != "false"
                control_weight = float(params.get("CONTROL_WEIGHT", "1.0"))
                if not disable_guardrails:
                    logger.info("DISABLE_GUARDRAILS=false: guardrails will be enabled")
                logger.info(f"Control weight: {control_weight}")
        # A configuration that EXISTS but cannot be parsed is not something to tolerate: the
        # broad handler below would leave the run on its defaults and still report success,
        # with every caller-supplied parameter silently dropped. Placed ABOVE that handler --
        # below it this arm would be dead code.
        except manifest_io.InputConfigurationError:
            raise
        except Exception:
            pass

        if not s3_model_bucket:
            raise ValueError("S3_MODEL_BUCKET environment variable is required")

        if not asset_id:
            raise ValueError("assetId is required in pipeline definition")

        if not output_s3_asset_files_path:
            raise ValueError("outputS3AssetFilesPath is required in pipeline definition")

        if not input_s3_asset_file_path:
            raise ValueError("inputS3AssetFilePath is required for transfer pipeline")

        # A control input the run names is located, and its path checked, before any model or file
        # is fetched.
        control_s3_uri = (control_input_s3_uri(control_path, definition, input_s3_asset_file_path, asset_id,
                                               run_nested_locations(definition))
                          if normalize_control_path(control_path) else "")

        # Determine prompt (cosmosPrompt takes precedence)
        prompt = cosmos_prompt if cosmos_prompt else (input_parameters_prompt or "Transform the video")

        logger.info(f"Model type: {model_type}")
        logger.info(f"Control type: {control_type}")
        logger.info(f"Control path: {control_path or '(on-the-fly computation)'}")
        logger.info(f"Prompt: {prompt}")
        logger.info(f"Input file: {input_s3_asset_file_path}")
        logger.info(f"Output path: {output_s3_asset_files_path}")
        logger.info(f"Asset ID: {asset_id}")
        logger.info(f"HF_HOME: {hf_home}")

        # Step 1: Ensure models are cached
        logger.info("=" * 80)
        logger.info("Step 1: Ensuring models are cached")
        logger.info("=" * 80)

        # The repository this run needs, so the cache check can tell a warm cache for THIS variant
        # from a warm cache for another one. Serving several variants from a single cache directory,
        # a check that only asks whether any weights are present reports a hit on the wrong variant,
        # skips the restore from S3, and downloads the right weights during inference instead.
        ensure_models_cached(
            hf_home=hf_home,
            s3_bucket=s3_model_bucket,
            invalidate=False,
            repos=("nvidia/Cosmos-Transfer2.5-2B",)
        )

        # Step 2: Download source video
        logger.info("=" * 80)
        logger.info("Step 2: Downloading source video")
        logger.info("=" * 80)

        input_filename = Path(parse_s3_uri(input_s3_asset_file_path)[1]).name
        source_video_path = INPUT_DIR / "source.mp4"
        download_from_s3(input_s3_asset_file_path, source_video_path, input_version_id)

        # Step 3: Download control signal (optional)
        control_video_path = None
        if control_s3_uri:
            logger.info("=" * 80)
            logger.info("Step 3: Downloading control signal video")
            logger.info("=" * 80)

            # control_path names a file of the run's asset, relative to the asset root the manifest
            # recorded (assetRootS3Key, in the bucket assetRootBucket)
            control_video_path = INPUT_DIR / "control.mp4"
            download_from_s3(control_s3_uri, control_video_path)
        else:
            logger.info("Step 3: No control signal provided, will be computed on-the-fly from source video")

        # Step 4: Run inference
        logger.info("=" * 80)
        logger.info("Step 4: Running inference")
        logger.info("=" * 80)

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        run_inference(
            control_type=control_type,
            prompt=prompt,
            source_video_path=str(source_video_path),
            control_video_path=str(control_video_path) if control_video_path else None,
            control_weight=control_weight,
            output_dir=str(OUTPUT_DIR),
            hf_home=hf_home,
            hf_token=hf_token,
            disable_guardrails=disable_guardrails,
        )

        # Step 5: Find output video
        logger.info("=" * 80)
        logger.info("Step 5: Finding output video")
        logger.info("=" * 80)

        output_video = find_output_video(OUTPUT_DIR)
        if not output_video:
            raise RuntimeError("No output video generated")

        logger.info(f"Output video: {output_video}")

        # Step 6: Determine output S3 key and upload
        logger.info("=" * 80)
        logger.info("Step 6: Uploading output to S3")
        logger.info("=" * 80)

        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output_bucket = parse_s3_uri(output_s3_asset_files_path)[0]

        # Get the base output path (strip s3://bucket/ prefix)
        _, output_base = parse_s3_uri(output_s3_asset_files_path)
        output_base = output_base.rstrip("/") + "/"

        # Preserve relative path and input filename from the input file
        relative_subdir = compute_relative_subdir(input_s3_asset_file_path, asset_id,
                                                  definition.get("inputRelativePath") or "")
        input_filename_stem = Path(parse_s3_uri(input_s3_asset_file_path)[1]).stem

        output_filename = f"{input_filename_stem}_CosmosTransfer_{control_type}_{timestamp}.mp4"
        output_key = f"{output_base}{relative_subdir}{output_filename}"
        output_s3_uri = f"s3://{output_bucket}/{output_key}"

        # Upload video
        logger.info(f"Uploading video to: {output_s3_uri}")
        logger.info(f"Video file size: {output_video.stat().st_size} bytes")
        sys.stdout.flush()
        try:
            upload_to_s3(output_video, output_s3_uri)
            logger.info("Video uploaded successfully")
            sys.stdout.flush()
        except Exception as upload_err:
            logger.error(f"Failed to upload video: {upload_err}")
            import traceback
            logger.error(traceback.format_exc())
            sys.stdout.flush()
            raise

        # Step 7: Backup HF cache to S3 (non-fatal)
        logger.info("=" * 80)
        logger.info("Step 7: Backing up HF cache to S3")
        logger.info("=" * 80)
        try:
            from model_manager import backup_cache_to_s3
            backup_cache_to_s3(hf_home=hf_home, s3_bucket=s3_model_bucket,
                               repos=("nvidia/Cosmos-Transfer2.5-2B",))
        except Exception as backup_err:
            logger.warning(f"Failed to backup HF cache to S3 (non-fatal): {backup_err}")

        # Done -- container exits with code 0, SFN detects success via RUN_JOB pattern
        elapsed_time = time.time() - start_time

        logger.info("=" * 80)
        logger.info(f"Pipeline completed successfully in {elapsed_time:.1f}s")
        logger.info(f"Output video: {output_s3_uri}")
        logger.info("=" * 80)

    except Exception as e:
        logger.error("=" * 80)
        logger.error("Pipeline failed with error:")
        logger.error(str(e))
        logger.error("=" * 80)
        import traceback
        logger.error(traceback.format_exc())
        sys.stdout.flush()
        sys.stderr.flush()

        # Re-raise to signal container failure (exit code non-zero)
        # SFN RUN_JOB catches this and routes to pipelineEnd Lambda for task failure callback
        raise


if __name__ == "__main__":
    main()
