"""
GR00T N1.7 Fine-Tuning Wrapper

Runs upstream Isaac-GR00T's gr00t/experiment/launch_finetune.py as a child process of this container, with the
arguments built from the run's normalized configuration (n1_7_config.normalize). Upstream's command line is the
contract: the argument names below are the fields of gr00t/configs/finetune_config.py at the image's commit, which
tyro exposes as --kebab-case options and --flag / --no-flag pairs.
"""

import collections
import logging
import os
import subprocess
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

GROOT_REPO_DIR = "/workspace"
FINETUNE_SCRIPT = "gr00t/experiment/launch_finetune.py"

# Configuration field -> launch_finetune.py option, for the numeric fields passed when set.
_NUMERIC_OPTIONS = (
    ("maxSteps", "--max-steps"),
    ("batchSize", "--global-batch-size"),
    ("saveSteps", "--save-steps"),
    ("learningRate", "--learning-rate"),
    ("weightDecay", "--weight-decay"),
    ("warmupRatio", "--warmup-ratio"),
    ("stateDropoutProb", "--state-dropout-prob"),
    ("gradientAccumulationSteps", "--gradient-accumulation-steps"),
    ("dataloaderNumWorkers", "--dataloader-num-workers"),
    ("numShardsPerEpoch", "--num-shards-per-epoch"),
)
# Configuration field -> launch_finetune.py boolean option (--x / --no-x).
_FLAG_OPTIONS = (
    ("tuneLlm", "tune-llm"),
    ("tuneVisual", "tune-visual"),
    ("tuneProjector", "tune-projector"),
    ("tuneDiffusionModel", "tune-diffusion-model"),
)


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


def build_finetune_command(config: Dict, dataset_path: str, output_dir: str) -> List[str]:
    """The launch_finetune.py command line for ``config`` (already normalized: numbers parsed, the embodiment tag
    and modality configuration resolved). One GPU per job, so no torchrun."""
    cmd = [
        "python", "-u", FINETUNE_SCRIPT,
        "--base-model-path", str(config["baseModelPath"]),
        "--dataset-path", str(dataset_path),
        "--embodiment-tag", str(config["embodimentTag"]),
        "--num-gpus", "1",
        "--output-dir", str(output_dir),
    ]
    if config.get("modalityConfigPath"):
        cmd += ["--modality-config-path", str(config["modalityConfigPath"])]
    for field, option in _NUMERIC_OPTIONS:
        if config.get(field) is not None:
            cmd += [option, str(config[field])]
    for field, option in _FLAG_OPTIONS:
        if config.get(field) is not None:
            cmd.append(f"--{option}" if config[field] else f"--no-{option}")
    return cmd


def run_training(
    config: Dict,
    dataset_path: str,
    output_dir: str,
    hf_home: str,
    hf_token: Optional[str] = None,
) -> str:
    """
    Run GR00T N1.7 fine-tuning on one GPU.

    Args:
        config: Normalized training configuration dict
        dataset_path: Path to local dataset directory
        output_dir: Path to output checkpoint directory
        hf_home: HuggingFace cache directory
        hf_token: HuggingFace API token

    Returns:
        Path to output directory

    Raises:
        RuntimeError: If training fails
    """
    env = os.environ.copy()
    env["HF_HOME"] = hf_home
    env["PYTHONPATH"] = GROOT_REPO_DIR
    # Weights & Biases stays off (launch_finetune.py's use_wandb defaults to False); disabled here too, so nothing
    # the library does at import time reaches its service.
    env["WANDB_MODE"] = "disabled"
    if hf_token:
        env["HF_TOKEN"] = hf_token

    cmd = build_finetune_command(config, dataset_path, output_dir)

    logger.info("Running GR00T N1.7 fine-tuning:")
    logger.info(f"  Dataset: {dataset_path}")
    logger.info(f"  Output: {output_dir}")
    logger.info(f"  Model: {config['baseModelPath']}")
    logger.info(f"  Embodiment tag: {config['embodimentTag']}")
    logger.info(f"  Modality config: {config.get('modalityConfigPath') or 'registered by upstream for the tag'}")
    # The command holds no secret: the token reaches the child through its environment only.
    logger.info(f"  Command: {' '.join(cmd)}")

    returncode, output_tail = _run_streaming(cmd, env=env, cwd=GROOT_REPO_DIR)
    if returncode != 0:
        # The tail goes in the RAISED message, not only the log: this exception's text is
        # what the workflow records as the execution's error.
        logger.error(
            f"Training failed with exit code {returncode}. Last output:\n{output_tail}"
        )
        raise RuntimeError(
            f"Training failed with exit code {returncode}. Last output:\n{output_tail}"
        )

    logger.info("Training completed successfully")

    return output_dir
