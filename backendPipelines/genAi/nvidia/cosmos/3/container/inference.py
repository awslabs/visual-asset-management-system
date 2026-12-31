"""
Cosmos 3 Inference Wrapper

Builds a cosmos-framework sample-argument JSON file and invokes the framework
inference entrypoint. A job that reserves one GPU runs `python -m
cosmos_framework.scripts.inference`; a job that reserves more runs it under `torchrun`.

Every Cosmos 3 checkpoint is served from the one cosmos-framework repo; the variant
is selected by --checkpoint-path and the task by the sample-arg `model_mode`.
"""

import json
import logging
import os
import collections
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# CWD must be the repo root so the framework can find internal modules
COSMOS_REPO_DIR = "/opt/cosmos-framework"
SAMPLE_PATH = "/tmp/cosmos3_sample.json"

# Map VAMS variant -> cosmos-framework checkpoint name + default model_mode
VARIANT_CHECKPOINT = {
    "nano": "Cosmos3-Nano",
    "super": "Cosmos3-Super",
    "super-text2image": "Cosmos3-Super-Text2Image",
    "super-image2video": "Cosmos3-Super-Image2Video",
    "edge": "Cosmos3-Edge",
    # The reasoning-first registrations run the same checkpoints as their tier's generator.
    "nano-reason": "Cosmos3-Nano",
    "edge-reason": "Cosmos3-Edge",
}
VARIANT_DEFAULT_MODE = {
    "nano": "text2video",
    "super": "text2video",
    "super-text2image": "text2image",
    "super-image2video": "image2video",
    "edge": "text2video",
    "nano-reason": "reasoner",
    "edge-reason": "reasoner",
}
# Parameter count the reasoning output names in `modelSize`, as the Cosmos Reason pipeline does.
VARIANT_MODEL_SIZE = {
    "nano": "16B",
    "nano-reason": "16B",
    "edge": "4B",
    "edge-reason": "4B",
    "super": "64B",
    "super-text2image": "64B",
    "super-image2video": "64B",
}

# Reasoning: video or image in, text out (the framework's `model_mode=reasoner`, written to
# `reasoner_text.txt`). Frames are sampled from a video at REASONER_VIDEO_FPS, the framework's
# documented default, set explicitly so a framework bump cannot change it. At 4 frames a second
# Cosmos3-Edge returned a few words instead of a caption for the default prompt; at 2 it returned a
# reasoning block and a full caption.
REASONER_MODE = "reasoner"
REASONER_VIDEO_FPS = 2.0
REASONER_TEXT_FILE = "reasoner_text.txt"
JOB_LOG_TAIL_FILE = "_job_log_tail.txt"
DEFAULT_VIDEO_REASONING_PROMPT = "Caption the video in detail."
DEFAULT_IMAGE_REASONING_PROMPT = "Describe the image in detail."

# Cosmos3-Edge generates 50 to 150 frames and defaults to 121 (model card); the framework rounds a
# frame count up to the next multiple of four plus one. No resolution is passed for Edge, so its
# checkpoint's own tier (480) applies and a 720p tier is never requested.
EDGE_VARIANTS = ("edge", "edge-reason")
EDGE_MIN_FRAMES = 50
EDGE_MAX_FRAMES = 150
EDGE_DEFAULT_FRAMES = 121
# The launch mode follows the RESERVED GPU count, not the variant. A variant name says nothing about
# how many GPUs the job was given, and pinning one to a single GPU capped it at a single device's
# memory: a 16B checkpoint in bf16 is roughly 32 GiB of weights, which leaves little of an L40S's
# 44.4 GiB usable capacity for activations, so a long enough sequence cannot fit however large the
# instance is. Sharding the parameters across the devices the job already holds is what makes the
# remaining capacity available.

# Only the general-purpose omni checkpoints can perform control-signal transfer.
# The task-specialized Super checkpoints (text2image, image2video) do not.
TRANSFER_CAPABLE_VARIANTS = {"nano", "super"}

# Control-signal transfer runs on the framework's video2video model_mode.
TRANSFER_MODEL_MODE = "video2video"
# Supported control-signal types (cosmos-framework transfer controls).
TRANSFER_CONTROL_TYPES = ("edge", "blur", "depth", "seg", "wsm")

# The video types an input file may have: the video extensions the launch Lambda accepts
# (`ALLOWED_INPUT_FILEEXTENSIONS` in lambda/openPipeline.py and the cosmos3 construct) and the
# vamsSchema file filters allow. `tests/test_cosmos3_mov_input.py` holds them to those lists. A reasoning
# input of one of these types is a video, which frames are sampled from; any other input is an image.
INPUT_VIDEO_EXTENSIONS = (".mp4", ".mov")
# The video types the framework's sample check accepts (`VIDEO_EXTENSIONS` in
# cosmos_framework/inference/common/args.py at the pinned commit). It refuses any other video with
# "Invalid vision extension", so every other input video is converted to .mp4 before the sample
# names it. A pre-computed control video is read by the framework's media reader, which takes .mov,
# so control paths are passed as they are.
FRAMEWORK_VIDEO_EXTENSIONS = (".mp4",)
# The ffmpeg demuxer each convertible input type is read with. Naming the demuxer stops ffmpeg from
# probing the file's contents for another format, such as a playlist or a concat list that would make
# it open other files or URLs.
CONVERTIBLE_VIDEO_DEMUXERS = {".mov": "mov"}
# Where a converted input is written, outside the output directory, every video in which is uploaded as
# a run artifact. None: a new private folder in the system temporary directory for each conversion.
VISION_WORK_DIR: Optional[str] = None
# Time limit for each ffmpeg attempt. A stream copy takes seconds; the re-encode is the long one.
CONVERT_TIMEOUT_SECONDS = 900
# The conversion attempts, in order: copy the video stream into an MP4 container, then re-encode it to
# H.264 when the MP4 muxer cannot hold that stream (ProRes, for example). Only the video stream is
# kept: the framework reads sound from its own `sound_path`, never from the vision input, and an audio
# codec MP4 cannot hold would otherwise fail the copy. The scale filter rounds an odd width or height
# down to an even one, which H.264 in yuv420p requires.
CONVERT_ATTEMPTS = (
    ("stream copy", ["-an", "-sn", "-dn", "-c", "copy", "-movflags", "+faststart"]),
    ("H.264 re-encode", ["-an", "-sn", "-dn", "-c:v", "libx264", "-preset", "veryfast",
                         "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                         "-movflags", "+faststart"]),
)


def is_reasoner_video(input_file_path: Optional[str]) -> bool:
    """Whether a reasoning input is a video (frames are sampled from it) rather than an image."""
    return Path(input_file_path or "").suffix.lower() in INPUT_VIDEO_EXTENSIONS


def default_reasoning_prompt(input_file_path: Optional[str]) -> str:
    """The prompt a reasoning run uses when none was supplied, by input kind (as Cosmos Reason does)."""
    if is_reasoner_video(input_file_path):
        return DEFAULT_VIDEO_REASONING_PROMPT
    return DEFAULT_IMAGE_REASONING_PROMPT


def build_reasoner_sample(prompt: str, seed: int, input_file_path: str,
                          vision_path: Optional[str] = None) -> dict:
    """The sample for `model_mode=reasoner`: the prompt and the image or video it conditions on.

    `vision_path` is the file the framework reads (the `mp4_vision_path` conversion of a `.mov` input),
    the input itself when not given. The generation fields (frames, guidance, negative prompt) are not
    reasoner inputs and are left out; `video_fps` is set only when the input is a video, decided by the
    input's own type, since the framework reads an image as one frame.
    """
    sample = {
        "model_mode": REASONER_MODE,
        "prompt": prompt,
        "seed": seed,
        "vision_path": vision_path or input_file_path,
    }
    if is_reasoner_video(input_file_path):
        sample["video_fps"] = REASONER_VIDEO_FPS
    return sample


def edge_frame_count_error(num_frames) -> Optional[str]:
    """The reason a Cosmos3-Edge video frame count cannot be used, or None."""
    if num_frames is None:
        return None
    if num_frames < EDGE_MIN_FRAMES or num_frames > EDGE_MAX_FRAMES:
        return (
            f"COSMOS3_NUM_FRAMES must be between {EDGE_MIN_FRAMES} and {EDGE_MAX_FRAMES} on "
            f"Cosmos3-Edge (default {EDGE_DEFAULT_FRAMES}), but {num_frames} was supplied")
    return None


def build_sample(
    model_mode: str,
    prompt: Optional[str],
    negative_prompt: str,
    num_frames: int,
    guidance: Optional[float],
    seed: int,
    input_file_path: Optional[str],
    control_blocks: Optional[dict] = None,
    control_guidance: Optional[float] = None,
) -> dict:
    """Build the cosmos-framework sample-argument dict.

    control_blocks, when provided, is a mapping of control type ->
    {"weight": float[, "control_path": str]} for control-signal transfer
    (one entry = single control, multiple = multi-control blend).
    """
    sample = {
        "model_mode": model_mode,
        "prompt": prompt or "",
        "num_frames": num_frames,
        "seed": seed,
    }
    if negative_prompt:
        sample["negative_prompt"] = negative_prompt
    if guidance is not None:
        sample["guidance"] = guidance
    # Modes that consume an input image/video
    if input_file_path and model_mode in ("image2video", "video2video"):
        sample["vision_path"] = input_file_path
    # Control-signal transfer: attach one block per control type. A block with
    # a control_path uses a pre-computed control video; without one the
    # framework auto-computes the signal from vision_path.
    if control_blocks:
        for control_type, block in control_blocks.items():
            sample[control_type] = block
        if control_guidance is not None:
            sample["control_guidance"] = control_guidance
    return sample


# Enough lines to carry a Python traceback plus the output that preceded it. Bounded because a job that
# prints a progress line per step would otherwise grow this process's memory for the whole run, and the
# failure message needs the END of the output, not all of it.
_TAIL_LINES = 80
# A single line can be arbitrarily long (a full command echo, a serialized tensor shape), so the line
# bound above is only a real memory bound with a per-line one beside it.
_TAIL_LINE_CHARS = 2000


def _run_streaming(cmd, env=None, cwd=None, tail_lines=_TAIL_LINES):
    """Run `cmd`, streaming its output onward while keeping a bounded copy of the tail.

    Returns `(returncode, tail_text)`.

    `subprocess.run(check=True)` with no capture leaves the child writing straight to the inherited
    stdout, so its output reaches CloudWatch but this process never sees it -- and the exception raised
    on failure can then only report the exit code. That message is what lands in the VAMS execution
    record, so an operator reading the record was told "exit code 1" for a cause the child had already
    printed in full.

    `capture_output=True` would hand this process the text, but only once the child has exited: `run()`
    returns nothing before then, so a multi-hour job would log NOTHING while it ran and a hang would be
    undiagnosable. It does NOT deadlock -- `run()` drains through `communicate()`, which reads both pipes
    concurrently; measured at 1.2 MB with no stall. What deadlocks is `Popen(stdout=PIPE)` followed by
    `wait()` with no reader, which is why the loop below reads before it waits.

    So: one pipe, drained incrementally as the child writes, which keeps the live log and still leaves
    this process holding the tail. stderr is merged into stdout because with two pipes and a single
    reader the unread pipe is exactly the one that fills.
    """
    tail = collections.deque(maxlen=tail_lines)
    proc = subprocess.Popen(  # nosemgrep: dangerous-subprocess-use-audit
        cmd, env=env, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )  # nosemgrep: dangerous-subprocess-use-audit
    try:
        for raw in iter(lambda: proc.stdout.readline(), b""):
            # errors="replace": container output can carry non-UTF-8 bytes, and a decode error must not
            # abort a run whose real work already succeeded.
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            # Forwarded to this process's stdout so CloudWatch still receives the child's output
            # unchanged -- the whole point is to ADD an in-process copy, not to reroute the log.
            print(line, flush=True)
            if line.strip():
                tail.append(line[:_TAIL_LINE_CHARS])
    finally:
        if proc.stdout:
            proc.stdout.close()
        proc.wait()
    return proc.returncode, "\n".join(tail)


class InputFileError(RuntimeError):
    """A run failed because of its input file. The message is written for the user: it names the file's
    type, not its path, and becomes the workflow execution's error."""


# Decoding one frame takes well under a second; the limit only stops a probe that hangs.
PROBE_TIMEOUT_SECONDS = 60
# The formats of the input types the templates accept, so a probe opens nothing else (a playlist, say).
PROBE_FORMATS = "mov,jpeg_pipe,png_pipe,webp_pipe"


def unreadable_input_message(input_file_path: Optional[str]) -> Optional[str]:
    """Why a failed run's input file cannot be read, or None when ffmpeg decodes a frame of it.

    Called only after the framework failed, so a file ffmpeg cannot read but the framework can is never
    refused. None as well when the probe itself could not run, since that says nothing about the file.
    """
    if not input_file_path:
        return None
    source = os.path.abspath(input_file_path)
    is_video = is_reasoner_video(input_file_path)
    # An image is read from stdin: by name, ffmpeg takes a `%03d` in it for an image sequence and finds
    # no file. A video is read by name, because an .mp4 needs seeking.
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
           "-protocol_whitelist", "file" if is_video else "pipe", "-format_whitelist", PROBE_FORMATS,
           "-i", source if is_video else "pipe:0", "-map", "0:v:0", "-frames:v", "1", "-f", "framemd5", "-"]
    try:
        with open(os.devnull if is_video else source, "rb") as stdin:
            result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
                cmd, stdin=stdin, capture_output=True, text=True, errors="replace",
                timeout=PROBE_TIMEOUT_SECONDS, check=False,
            )  # nosemgrep: dangerous-subprocess-use-audit
    except (subprocess.TimeoutExpired, OSError) as err:
        logger.warning(f"The input file could not be probed ({type(err).__name__})")
        return None
    # framemd5 writes one line per decoded frame after its '#' header lines. The exit code alone is not
    # enough: some ffmpeg versions exit 0 when they decoded nothing.
    if any(line.strip() and not line.startswith("#") for line in result.stdout.splitlines()):
        return None
    logger.error(f"ffmpeg reads no frame of the input file: {(result.stderr or '').strip()[-_TAIL_LINE_CHARS:]}")
    extension = Path(input_file_path).suffix.lower()
    kind = "video" if is_video else "image"
    return (f"The {extension} input {kind} could not be read: the file is damaged or is not a valid "
            f"{extension} file. Check that it opens, and upload it again.")


def mp4_vision_path(input_file_path: str, work_dir: Optional[str] = None) -> str:
    """The path the framework reads an input file from: the input itself, or an .mp4 conversion of a
    video type the framework refuses (a .mov).

    An image, an .mp4 and any type not in CONVERTIBLE_VIDEO_DEMUXERS are returned unchanged. The
    conversion runs ffmpeg as an argument list on absolute local paths, with the demuxer named and only
    local files readable, under a time limit per attempt, and writes `<input stem>.mp4` in `work_dir`
    (VISION_WORK_DIR when not given, else a new private temporary folder). A conversion that fails
    raises InputFileError naming the input's type, not its path; ffmpeg's own error is in the job log.
    """
    extension = Path(input_file_path).suffix.lower()
    demuxer = CONVERTIBLE_VIDEO_DEMUXERS.get(extension)
    if demuxer is None:
        return input_file_path
    source = os.path.abspath(input_file_path)
    folder = Path(os.path.abspath(work_dir or VISION_WORK_DIR or tempfile.mkdtemp(prefix="cosmos3-vision-")))
    folder.mkdir(parents=True, exist_ok=True)
    target = str(folder / f"{Path(source).stem}.mp4")
    failure = (f"The {extension} input video could not be converted to MP4, the only video type the "
               f"Cosmos 3 framework reads")
    for label, codec_args in CONVERT_ATTEMPTS:
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-protocol_whitelist", "file", "-f", demuxer, "-i", source,
               *codec_args, "-f", "mp4", target]
        try:
            result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                timeout=CONVERT_TIMEOUT_SECONDS, check=False,
            )  # nosemgrep: dangerous-subprocess-use-audit
        except subprocess.TimeoutExpired:
            logger.warning(f"ffmpeg {label} of the {extension} input stopped at the "
                           f"{CONVERT_TIMEOUT_SECONDS} s limit")
            continue
        except OSError as err:
            raise RuntimeError(f"{failure}: ffmpeg could not be started ({err.strerror}).") from None
        if result.returncode == 0 and os.path.isfile(target) and os.path.getsize(target) > 0:
            logger.info(f"Converted the {extension} input to MP4 by {label}: {target}")
            return target
        error_tail = (result.stderr or "").strip()[-_TAIL_LINE_CHARS:]
        logger.warning(f"ffmpeg {label} of the {extension} input failed with exit code "
                       f"{result.returncode}: {error_tail}")
    raise InputFileError(f"{failure}. ffmpeg's error is in the job log; upload the video as .mp4 to run it.")


def run_inference(
    variant: str,
    task_mode: str,
    prompt: Optional[str],
    negative_prompt: str,
    num_frames: int,
    guidance: Optional[float],
    seed: int,
    input_file_path: Optional[str],
    output_dir: str,
    hf_home: str,
    hf_token: Optional[str],
    num_gpus: int,
    disable_guardrails: bool = True,
    control_blocks: Optional[dict] = None,
    control_guidance: Optional[float] = None,
) -> str:
    """Run Cosmos 3 inference for the given variant/task.

    When task_mode == "transfer", control_blocks carries the control-signal
    conditioning (single or multi-control) and inference runs on the
    video2video model_mode.
    """
    checkpoint = VARIANT_CHECKPOINT.get(variant)
    if not checkpoint:
        raise ValueError(f"Unknown Cosmos 3 variant: {variant}")

    is_transfer = task_mode == "transfer"
    if is_transfer:
        model_mode = TRANSFER_MODEL_MODE
    else:
        model_mode = task_mode or VARIANT_DEFAULT_MODE.get(variant, "text2video")
    is_reasoner = model_mode == REASONER_MODE

    # Validate inputs by mode
    if model_mode in ("text2image", "text2video") and (not prompt or not prompt.strip()):
        raise ValueError(f"{model_mode} requires a non-empty prompt")
    if model_mode in ("image2video", "video2video", REASONER_MODE) and not input_file_path:
        raise ValueError(f"{model_mode} requires an input file")
    if is_transfer and not control_blocks:
        raise ValueError("transfer requires at least one control block")
    if variant in EDGE_VARIANTS and model_mode in ("text2video", "image2video"):
        frame_error = edge_frame_count_error(num_frames)
        if frame_error:
            raise ValueError(frame_error)
    # For input-file modes without a prompt, use a generic continuation prompt
    effective_prompt = prompt
    if model_mode in ("image2video", "video2video") and (not prompt or not prompt.strip()):
        effective_prompt = "Continue the scene from the input"
    # The framework reads only .mp4 video, so an input video of another type (transfer included, which
    # runs on video2video, and reasoning) is converted before the sample names it; images and .mp4 pass
    # as they are.
    vision_input = input_file_path
    if input_file_path and model_mode in ("image2video", "video2video", REASONER_MODE):
        vision_input = mp4_vision_path(input_file_path)

    if is_reasoner:
        if not prompt or not prompt.strip():
            effective_prompt = default_reasoning_prompt(input_file_path)
        sample = build_reasoner_sample(effective_prompt, seed, input_file_path, vision_path=vision_input)
    else:
        sample = build_sample(
            model_mode=model_mode,
            prompt=effective_prompt,
            negative_prompt=negative_prompt,
            # A still image is one frame. Edge is a general omni checkpoint, so a video frame count
            # passed with text2image would make it write a video.
            num_frames=1 if (variant in EDGE_VARIANTS and model_mode == "text2image") else num_frames,
            guidance=guidance,
            seed=seed,
            input_file_path=vision_input,
            control_blocks=control_blocks if is_transfer else None,
            control_guidance=control_guidance if is_transfer else None,
        )

    sample_path = Path(SAMPLE_PATH)
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    with open(sample_path, "w") as f:
        json.dump(sample, f, indent=2)

    logger.info(f"Cosmos 3 sample written to {sample_path}:")
    logger.info(json.dumps(sample, indent=2))

    Path(output_dir).mkdir(parents=True, exist_ok=True)

    is_single_gpu = num_gpus <= 1

    if is_single_gpu:
        cmd = [
            "python", "-u", "-m", "cosmos_framework.scripts.inference",
            "--parallelism-preset=latency",
            "-i", str(sample_path),
            "-o", output_dir,
            "--checkpoint-path", checkpoint,
            "--seed", str(seed),
        ]
    else:
        cmd = [
            "torchrun", f"--nproc-per-node={num_gpus}",
            "-m", "cosmos_framework.scripts.inference",
            "--parallelism-preset=throughput",
            f"--dp-shard-size={num_gpus}",
            "--dp-replicate-size=1",
            "--cp-size=1",
            "--cfgp-size=1",
            "-i", str(sample_path),
            "-o", output_dir,
            "--checkpoint-path", checkpoint,
            "--seed", str(seed),
        ]

    if disable_guardrails:
        cmd.append("--no-guardrails")
        logger.info("Guardrails DISABLED (--no-guardrails)")

    env = os.environ.copy()
    env["HF_HOME"] = hf_home
    env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
    if hf_token:
        env["HF_TOKEN"] = hf_token
    # Control-signal transfer partitions the sequence into control ranges whose
    # lengths become unbacked symints under torch.compile; on Ada (L40S / sm_89)
    # NATTEN's cutlass-fmha backend cannot resolve the resulting data-dependent
    # shape guard and aborts. Running the transfer path eagerly sidesteps the
    # torch._dynamo guard. This is applied on ALL GPUs (not just Ada) so transfer
    # works regardless of the instance type the operator selects: eager execution
    # is always correct, and on H100/H200 it only forgoes a compile optimization
    # the FNA backend would otherwise use.
    if is_transfer:
        env["TORCH_COMPILE_DISABLE"] = "1"
        env["TORCHDYNAMO_DISABLE"] = "1"
        logger.info("Transfer mode: torch.compile disabled (eager) for cross-GPU compatibility (avoids the NATTEN cutlass symint guard on Ada GPUs)")

    logger.info("Running Cosmos 3 inference:")
    logger.info(f"  Variant: {variant} (checkpoint={checkpoint}, mode={model_mode})")
    if is_reasoner:
        logger.info(f"  Reasoning input: {Path(input_file_path).name} (video={is_reasoner_video(input_file_path)})")
    if is_transfer:
        logger.info(f"  Transfer controls: {list(control_blocks.keys())}")
    logger.info(f"  Single-GPU: {is_single_gpu} (num_gpus={num_gpus})")
    logger.info(f"  Command: {' '.join(cmd)}")

    returncode, output_tail = _run_streaming(cmd, env=env, cwd=COSMOS_REPO_DIR)
    if is_reasoner:
        # The reasoning output records the end of the framework's log as `jobLogs`, as Cosmos
        # Reason does; the leading underscore keeps it out of the reasoner text lookup.
        (Path(output_dir) / JOB_LOG_TAIL_FILE).write_text(output_tail, encoding="utf-8")
    if returncode != 0:
        # The tail goes in the RAISED message, not only the log: this exception's text is
        # what the workflow records as the execution's error, and that record was
        # previously the one place the cause did not appear.
        logger.error(
            f"Inference failed with exit code {returncode}. Last output:\n{output_tail}"
        )
        input_problem = unreadable_input_message(input_file_path)
        if input_problem:
            raise InputFileError(input_problem)
        raise RuntimeError(
            f"Inference failed with exit code {returncode}. Last output:\n{output_tail}"
        )
    logger.info("Inference completed successfully")
    return output_dir


_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
THINK_OPEN = "<think>"
THINK_CLOSE = "</think>"


def find_reasoner_text(output_dir: str) -> Optional[Path]:
    """The `reasoner_text.txt` the framework wrote under its per-sample output folder, or None."""
    matches = sorted(Path(output_dir).rglob(REASONER_TEXT_FILE))
    return matches[0] if matches else None


def parse_reasoner_text(text: str) -> dict:
    """Split the reasoner's text into the Cosmos Reason output fields `result` and `reasoning`.

    Terminal escape sequences are removed. Text up to a closing `</think>` is the reasoning and what
    follows it is the answer. Cosmos3-Edge writes the closing tag with no opening one, so an opening
    `<think>` is optional. Without a closing tag the whole text is the answer.
    """
    clean = _ANSI_ESCAPE.sub("", text or "").strip()
    if THINK_CLOSE not in clean:
        return {"result": clean}
    head, _, answer = clean.rpartition(THINK_CLOSE)
    reasoning = head.split(THINK_OPEN, 1)[1] if THINK_OPEN in head else head
    reasoning, answer = reasoning.strip(), answer.strip()
    fields = {"result": answer or reasoning}
    if reasoning and answer:
        fields["reasoning"] = reasoning
    return fields


def read_job_log_tail(output_dir: str) -> str:
    """The end of the framework's log that a reasoning run kept, without terminal escapes."""
    path = Path(output_dir) / JOB_LOG_TAIL_FILE
    if not path.is_file():
        return ""
    return _ANSI_ESCAPE.sub("", path.read_text(encoding="utf-8", errors="replace")).strip()


def generate_preview_gif(video_path: str, output_path: str, duration: int = 2, fps: int = 10, width: int = 320) -> str:
    """Generate preview GIF from video using ffmpeg."""
    output_file = Path(output_path)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-i", video_path,
        "-t", str(duration),
        "-vf", f"fps={fps},scale={width}:-1",
        "-loop", "0",
        str(output_path),
    ]
    logger.info(f"Generating preview GIF: {video_path} -> {output_path}")
    result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        cmd, check=True, capture_output=True, text=True
    )
    logger.info("Preview GIF generated successfully")
    return str(output_path)
