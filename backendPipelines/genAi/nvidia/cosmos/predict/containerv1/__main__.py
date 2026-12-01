"""
VAMS Cosmos Predict Container Wrapper

Orchestrates the full pipeline:
1. Load pipeline definition
2. Ensure all models are available (diffusion + tokenizer + T5-11B)
3. Download input file (for video2world)
4. Run inference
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

from inference import generate_preview_gif, run_inference
from model_manager import ensure_model_available, get_required_models

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

# No boto3 needed -- S3 operations use AWS CLI subprocess, SFN callbacks handled by pipelineEnd Lambda


# Directories
INPUT_DIR = Path("/tmp/input")
OUTPUT_DIR = Path("/tmp/output")
EFS_BASE_PATH = "/mnt/efs/cosmos-models"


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


def download_from_s3(s3_uri: str, local_path: Path) -> None:
    """
    Download file from S3 using AWS CLI (more reliable than boto3 in this container).

    Args:
        s3_uri: S3 URI (s3://bucket/key)
        local_path: Local file path to save to
    """
    local_path.parent.mkdir(parents=True, exist_ok=True)

    logger.info(f"Downloading from S3: {s3_uri} -> {local_path}")
    result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["aws", "s3", "cp", s3_uri, str(local_path)],
        capture_output=True, text=True
    ) # nosemgrep: dangerous-subprocess-use-audit
    if result.returncode != 0:
        raise RuntimeError(f"S3 download failed: {result.stderr}")
    logger.info(f"Downloaded {local_path.stat().st_size} bytes from S3")


def upload_to_s3(local_path: Path, s3_uri: str) -> None:
    """
    Upload file to S3 using AWS CLI (more reliable after torchrun than boto3).

    Args:
        local_path: Local file path to upload
        s3_uri: S3 URI (s3://bucket/key)
    """
    logger.info(f"Uploading to S3: {local_path} -> {s3_uri}")
    result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["aws", "s3", "cp", str(local_path), s3_uri],
        capture_output=True, text=True
    )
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
        → "test/"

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
    Find output video file in output directory.

    Args:
        output_dir: Directory to search

    Returns:
        Path to first .mp4 file found, or None
    """
    for video_path in output_dir.glob("*.mp4"):
        logger.info(f"Found output video: {video_path}")
        return video_path

    logger.warning(f"No .mp4 files found in {output_dir}")
    return None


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
        logger.info("VAMS Cosmos Predict Pipeline Starting")
        logger.info("=" * 80)

        definition = load_pipeline_definition()
        logger.info(f"Pipeline definition loaded: {describe_definition(definition)}")

        # Extract required fields
        model_type = definition.get("modelType")  # "text2world" or "video2world"
        model_size = definition.get("modelSize", "7B")
        cosmos_prompt = definition.get("cosmosPrompt")
        input_parameters_prompt = definition.get("inputParametersPrompt")
        input_s3_asset_file_path = definition.get("inputS3AssetFilePath")
        output_s3_asset_files_path = definition.get("outputS3AssetFilesPath")
        asset_id = definition.get("assetId")

        # Get environment variables
        hf_token = os.environ.get("HF_TOKEN")
        s3_model_bucket = os.environ.get("S3_MODEL_BUCKET")

        # Check for optional flags from inputParameters
        # INVALIDATE_COSMOS_MODELS: "true" → clear EFS/S3 cache, re-download from HuggingFace
        # DISABLE_GUARDRAILS: "true" → skip safety guardrail checks (faster, no Llama-Guard needed)
        invalidate_models = False
        disable_guardrails = False
        generate_preview_gif_flag = False
        try:
            input_params = definition.get("inputParameters", "")
            if input_params:
                params = json.loads(input_params) if isinstance(input_params, str) else input_params
                invalidate_models = str(params.get("INVALIDATE_COSMOS_MODELS", "")).lower() == "true"
                disable_guardrails = str(params.get("DISABLE_GUARDRAILS", "")).lower() == "true"
                generate_preview_gif_flag = str(params.get("GENERATE_PREVIEW_GIF", "")).lower() == "true"
                if invalidate_models:
                    logger.info("INVALIDATE_COSMOS_MODELS=true: will clear EFS/S3 cache and re-download all models")
                if disable_guardrails:
                    logger.info("DISABLE_GUARDRAILS=true: safety guardrails will be disabled for this run")
                if generate_preview_gif_flag:
                    logger.info("GENERATE_PREVIEW_GIF=true: will generate preview GIF after inference")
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

        logger.info(f"Model: {model_type} ({model_size})")
        logger.info(f"Prompt: {prompt}")
        logger.info(f"Input file: {input_s3_asset_file_path}")
        logger.info(f"Output path: {output_s3_asset_files_path}")
        logger.info(f"Asset ID: {asset_id}")

        # Step 1: Ensure all models are available
        logger.info("=" * 80)
        logger.info("Step 1: Ensuring models are available")
        logger.info("=" * 80)

        required_models = get_required_models(model_type, model_size)
        logger.info(f"Required models: {required_models}")

        model_dirs = {}
        for hf_model_id in required_models:
            model_dir = ensure_model_available(
                hf_model_id=hf_model_id,
                efs_base_path=EFS_BASE_PATH,
                s3_bucket=s3_model_bucket,
                hf_token=hf_token,
                invalidate=invalidate_models
            )
            model_dirs[hf_model_id] = model_dir
            logger.info(f"✓ {hf_model_id} → {model_dir}")

        # Step 2: Download input file (for video2world)
        input_file_path = None

        if model_type == "video2world":
            if not input_s3_asset_file_path:
                raise ValueError("Video2World requires inputS3AssetFilePath")

            logger.info("=" * 80)
            logger.info("Step 2: Downloading input video")
            logger.info("=" * 80)

            # Extract filename from S3 path
            input_filename = Path(parse_s3_uri(input_s3_asset_file_path)[1]).name
            input_file_path = INPUT_DIR / input_filename

            download_from_s3(input_s3_asset_file_path, input_file_path)

        # Step 3: Run inference
        logger.info("=" * 80)
        logger.info("Step 3: Running inference")
        logger.info("=" * 80)

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        # Determine if we should disable prompt upsampler
        disable_prompt_upsampler = False
        if model_type == "video2world" and prompt and prompt.strip():
            disable_prompt_upsampler = True

        run_inference(
            model_type=model_type,
            model_size=model_size,
            prompt=prompt,
            input_file_path=str(input_file_path) if input_file_path else None,
            output_dir=str(OUTPUT_DIR),
            efs_model_dir=EFS_BASE_PATH,
            num_gpus=4,
            disable_prompt_upsampler=disable_prompt_upsampler,
            disable_guardrails=disable_guardrails
        )

        # Free GPU/CPU memory after inference before S3 upload
        import gc
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        gc.collect()
        logger.info("Freed GPU/CPU memory after inference")
        sys.stdout.flush()

        # Step 4: Find output video
        logger.info("=" * 80)
        logger.info("Step 4: Finding output video")
        logger.info("=" * 80)

        output_video = find_output_video(OUTPUT_DIR)
        if not output_video:
            raise RuntimeError("No output video generated")

        logger.info(f"Output video: {output_video}")

        # Step 5: Determine output S3 key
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
            # Output: {output_base}{relative_subdir}/{input_filename}_CosmosPredictVideo2World_{timestamp}.mp4
            relative_subdir = compute_relative_subdir(input_s3_asset_file_path, asset_id,
                                                      definition.get("inputRelativePath") or "")
            input_filename_stem = Path(parse_s3_uri(input_s3_asset_file_path)[1]).stem  # filename without extension

            output_filename = f"{input_filename_stem}_CosmosPredictVideo2World_{timestamp}.mp4"
            output_key = f"{output_base}{relative_subdir}{output_filename}"
            output_s3_uri = f"s3://{output_bucket}/{output_key}"

        else:  # text2world
            output_filename = f"cosmos-text2world-{timestamp}.mp4"
            output_key = f"{output_base}{output_filename}"
            output_s3_uri = f"s3://{output_bucket}/{output_key}"

        # Upload video
        logger.info(f"Uploading video to: {output_s3_uri}")
        logger.info(f"Video file size: {output_video.stat().st_size} bytes")
        sys.stdout.flush()
        try:
            upload_to_s3(output_video, output_s3_uri)
            logger.info(f"Video uploaded successfully")
            sys.stdout.flush()
        except Exception as upload_err:
            logger.error(f"Failed to upload video: {upload_err}")
            import traceback
            logger.error(traceback.format_exc())
            sys.stdout.flush()
            raise

        # Step 6: Generate and upload preview GIF (optional, controlled by GENERATE_PREVIEW_GIF param)
        # Default is false because after inference the system uses ~170GB RAM,
        # spawning ffmpeg can trigger OOM. Enable only if memory headroom is available.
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
