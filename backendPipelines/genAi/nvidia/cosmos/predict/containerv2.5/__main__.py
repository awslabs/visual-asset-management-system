"""
VAMS Cosmos Predict 2.5 Container Wrapper

Orchestrates the full pipeline:
1. Load pipeline definition
2. Ensure models are cached (HF_HOME on EFS, with S3 backup)
3. Download input file (for video2world)
4. Run inference via cosmos-predict2.5 examples/inference.py
5. Upload output video and preview GIF to S3

Container handles inference and S3 I/O only. SFN task callbacks are
handled by the pipelineEnd Lambda (triggered by the SFN state machine
after the Batch job completes). Container exits with code 0 on success
or non-zero on failure.
"""

import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

from inference import INFERENCE_SAMPLE_NAME, generate_preview_gif, run_inference
import manifest_io
from manifest_io import fetch_input_configuration, InputConfigurationError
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
    ) # nosemgrep: dangerous-subprocess-use-audit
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
    ) # nosemgrep: dangerous-subprocess-use-audit
    if result.returncode != 0:
        raise RuntimeError(f"S3 upload failed: {result.stderr}")
    logger.info(f"Uploaded {local_path.stat().st_size} bytes to S3")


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

    Cosmos Predict 2.5 writes one video per inference sample, named after the sample, so the file
    this container is looking for is `{INFERENCE_SAMPLE_NAME}.mp4` -- identified by name rather than
    guessed at. The directory is still searched recursively, because the upstream repository is
    cloned at build time and a renamed or relocated artifact must not read as "no video generated";
    a candidate that is not the expected one is used, and said so in the log.

    Selection is by name and then by sorted order, never by `rglob`'s own. `rglob` yields directory
    order, which is filesystem-dependent rather than sorted, so taking its first hit makes the choice
    arbitrary whenever a second .mp4 is present -- and an unrelated file uploaded as the generated
    video is a run that reports success with the wrong result.

    Args:
        output_dir: Directory to search

    Returns:
        Path to the generated video, or None when the directory holds no .mp4 at all
    """
    expected_name = f"{INFERENCE_SAMPLE_NAME}.mp4"
    candidates = sorted((path for path in output_dir.rglob("*.mp4") if path.is_file()),
                        key=lambda path: str(path))

    if not candidates:
        logger.warning(f"No .mp4 files found in {output_dir}")
        return None

    if len(candidates) > 1:
        logger.warning(
            f"{len(candidates)} .mp4 files found in {output_dir} where one is expected: "
            f"{', '.join(str(path.relative_to(output_dir)) for path in candidates)}"
        )

    for candidate in candidates:
        if candidate.name == expected_name:
            logger.info(f"Found output video: {candidate}")
            return candidate

    # No file carries the expected name. Sorted order rather than directory order decides, so the
    # choice is at least reproducible, and the log says the expectation was not met -- which is how
    # an upstream rename shows up as a named condition instead of a silently different artifact.
    chosen = candidates[0]
    logger.warning(
        f"No {expected_name} was written; using {chosen.relative_to(output_dir)} instead"
    )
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
        logger.info("VAMS Cosmos Predict 2.5 Pipeline Starting")
        logger.info("=" * 80)

        definition = load_pipeline_definition()
        # Each asset bucket's Region, so every S3 command below addresses the bucket where it is.
        manifest_io.register_bucket_regions(definition.get("bucketRegions"))
        logger.info(f"Pipeline definition loaded: {describe_definition(definition)}")

        # Extract required fields
        model_type = definition.get("modelType")  # "text2world" or "video2world"
        # The model size is fixed per registered pipeline and supplied by the job definition's
        # MODEL_SIZE environment variable; a definition value overrides it.
        model_size = definition.get("modelSize") or os.environ.get("MODEL_SIZE", "2B")
        cosmos_prompt = definition.get("cosmosPrompt")
        input_parameters_prompt = definition.get("inputParametersPrompt")
        input_s3_asset_file_path = definition.get("inputS3AssetFilePath")
        # The S3 version the input file is read at, recorded at launch; "" reads the current object.
        input_version_id = definition.get("inputVersionId") or ""
        output_s3_asset_files_path = definition.get("outputS3AssetFilesPath")
        asset_id = definition.get("assetId")

        # Get environment variables
        hf_token = os.environ.get("HF_TOKEN")
        s3_model_bucket = os.environ.get("S3_MODEL_BUCKET")
        model_version = os.environ.get("MODEL_VERSION", "2.5")

        # Set HF_HOME for native HuggingFace cache on EFS
        hf_home = HF_CACHE_BASE
        os.environ["HF_HOME"] = hf_home

        if hf_token:
            os.environ["HF_TOKEN"] = hf_token

        # Check for optional flags from input configuration (read from S3 location)
        invalidate_models = False
        disable_guardrails = True
        generate_preview_gif_flag = False
        offload_text_encoder = True
        offload_tokenizer = True
        offload_diffusion_model = True
        try:
            params = fetch_input_configuration(definition.get("inputConfigurationS3Location", ""))
            if params:
                invalidate_models = str(params.get("INVALIDATE_COSMOS_MODELS", "")).lower() == "true"
                disable_guardrails = str(params.get("DISABLE_GUARDRAILS", "true")).lower() != "false"
                generate_preview_gif_flag = str(params.get("GENERATE_PREVIEW_GIF", "")).lower() == "true"
                offload_text_encoder = str(params.get("OFFLOAD_TEXT_ENCODER", "true")).lower() != "false"
                offload_tokenizer = str(params.get("OFFLOAD_TOKENIZER", "true")).lower() != "false"
                offload_diffusion_model = str(params.get("OFFLOAD_DIFFUSION_MODEL", "true")).lower() != "false"
                if invalidate_models:
                    logger.info("INVALIDATE_COSMOS_MODELS=true: will clear EFS/S3 cache")
                if not disable_guardrails:
                    logger.info("DISABLE_GUARDRAILS=false: guardrails will be enabled")
                if generate_preview_gif_flag:
                    logger.info("GENERATE_PREVIEW_GIF=true: will generate preview GIF")
                logger.info(f"Offloading: text_encoder={offload_text_encoder}, tokenizer={offload_tokenizer}, diffusion_model={offload_diffusion_model}")
        # A configuration that EXISTS but cannot be parsed is not something to tolerate: the
        # broad handler below would leave the run on its defaults and still report success,
        # with every caller-supplied parameter silently dropped. Placed ABOVE that handler --
        # below it this arm would be dead code.
        except InputConfigurationError:
            raise
        except Exception:
            pass

        if not s3_model_bucket:
            raise ValueError("S3_MODEL_BUCKET environment variable is required")

        if not model_type:
            raise ValueError("modelType is required in pipeline definition")

        if not asset_id:
            raise ValueError("assetId is required in pipeline definition")

        if not output_s3_asset_files_path:
            raise ValueError("outputS3AssetFilesPath is required in pipeline definition")

        # Determine prompt (cosmosPrompt takes precedence)
        prompt = cosmos_prompt if cosmos_prompt else input_parameters_prompt

        # Determine model subpath based on size
        # Valid: "2B/post-trained", "14B/post-trained", "2B/distilled"
        model_subpath_map = {
            "2B": "2B/post-trained",
            "14B": "14B/post-trained",
            "2B-distilled": "2B/distilled",
        }
        model_subpath = model_subpath_map.get(model_size, "2B/post-trained")

        logger.info(f"Model: {model_type} ({model_size}, subpath={model_subpath})")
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
        # A distilled variant ships inside its base size's repository under a subpath, so the
        # size's leading token is what names the repository.
        model_repo = f"nvidia/Cosmos-Predict2.5-{model_size.split('-')[0]}"
        ensure_models_cached(
            hf_home=hf_home,
            s3_bucket=s3_model_bucket,
            invalidate=invalidate_models,
            repos=(model_repo,)
        )

        # Step 2: Download input file (for video2world)
        input_file_path = None

        if model_type == "video2world":
            if not input_s3_asset_file_path:
                raise ValueError("Video2World requires inputS3AssetFilePath")

            logger.info("=" * 80)
            logger.info("Step 2: Downloading input video")
            logger.info("=" * 80)

            # The framework compares extensions case-sensitively. Keep the S3 key intact,
            # but use its lower-case extension on the local copy.
            input_filename = Path(parse_s3_uri(input_s3_asset_file_path)[1]).name
            local_filename = Path(input_filename)
            input_file_path = INPUT_DIR / local_filename.with_suffix(local_filename.suffix.lower())

            download_from_s3(input_s3_asset_file_path, input_file_path, input_version_id)

        # Step 3: Run inference
        logger.info("=" * 80)
        logger.info("Step 3: Running inference")
        logger.info("=" * 80)

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        run_inference(
            model_type=model_type,
            model_size=model_size,
            model_subpath=model_subpath,
            prompt=prompt,
            input_file_path=str(input_file_path) if input_file_path else None,
            output_dir=str(OUTPUT_DIR),
            hf_home=hf_home,
            hf_token=hf_token,
            disable_guardrails=disable_guardrails,
            offload_text_encoder=offload_text_encoder,
            offload_tokenizer=offload_tokenizer,
            offload_diffusion_model=offload_diffusion_model,
        )

        # Step 4: Find output video
        logger.info("=" * 80)
        logger.info("Step 4: Finding output video")
        logger.info("=" * 80)

        output_video = find_output_video(OUTPUT_DIR)
        if not output_video:
            raise RuntimeError("No output video generated")

        logger.info(f"Output video: {output_video}")

        # Step 5: Determine output S3 key and upload
        logger.info("=" * 80)
        logger.info("Step 5: Uploading output to S3")
        logger.info("=" * 80)

        # Compute output key based on model type
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output_bucket = parse_s3_uri(output_s3_asset_files_path)[0]

        # Get the base output path (strip s3://bucket/ prefix)
        _, output_base = parse_s3_uri(output_s3_asset_files_path)
        output_base = output_base.rstrip("/") + "/"

        if model_type == "video2world":
            # Preserve relative path and input filename from the input file
            relative_subdir = compute_relative_subdir(input_s3_asset_file_path, asset_id,
                                                      definition.get("inputRelativePath") or "")
            input_filename_stem = Path(parse_s3_uri(input_s3_asset_file_path)[1]).stem

            output_filename = f"{input_filename_stem}_CosmosPredictV2Video2World_{timestamp}.mp4"
            output_key = f"{output_base}{relative_subdir}{output_filename}"
            output_s3_uri = f"s3://{output_bucket}/{output_key}"

        else:  # text2world
            output_filename = f"cosmos-predict2-text2world-{timestamp}.mp4"
            output_key = f"{output_base}{output_filename}"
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

        # Step 6: Generate and upload preview GIF (optional)
        preview_s3_uri = ""
        if generate_preview_gif_flag:
            logger.info("=" * 80)
            logger.info("Step 6: Generating and uploading preview GIF")
            logger.info("=" * 80)
            sys.stdout.flush()
            try:
                preview_gif_path = OUTPUT_DIR / "preview.gif"
                generate_preview_gif(
                    video_path=str(output_video),
                    output_path=str(preview_gif_path)
                )
                # Name the GIF as {output_video_name}.previewFile.gif for VAMS ingestion
                preview_s3_uri = f"s3://{output_bucket}/{output_key}.previewFile.gif"
                upload_to_s3(preview_gif_path, preview_s3_uri)
                logger.info(f"Preview GIF uploaded: {preview_s3_uri}")
            except Exception as gif_err:
                logger.warning(f"Failed to generate/upload preview GIF (non-fatal): {gif_err}")
            sys.stdout.flush()
        else:
            logger.info("Step 6: Preview GIF generation skipped (GENERATE_PREVIEW_GIF not enabled)")
            sys.stdout.flush()

        # Step 7: Backup HF cache to S3 (non-fatal)
        logger.info("=" * 80)
        logger.info("Step 7: Backing up HF cache to S3")
        logger.info("=" * 80)
        try:
            from model_manager import backup_cache_to_s3
            backup_cache_to_s3(hf_home=hf_home, s3_bucket=s3_model_bucket, repos=(model_repo,))
        except Exception as backup_err:
            logger.warning(f"Failed to backup HF cache to S3 (non-fatal): {backup_err}")

        # Done -- container exits with code 0, SFN detects success via RUN_JOB pattern
        elapsed_time = time.time() - start_time

        logger.info("=" * 80)
        logger.info(f"Pipeline completed successfully in {elapsed_time:.1f}s")
        logger.info(f"Output video: {output_s3_uri}")
        logger.info(f"Preview GIF: {preview_s3_uri}")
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
