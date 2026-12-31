"""GR00T N1.7 policy evaluation wrapper.

Wraps upstream Isaac-GR00T's `gr00t/eval/open_loop_eval.py`, which replays a recorded LeRobot dataset against a
checkpoint and reports the mean squared error between predicted and recorded actions. It runs OFFLINE: no simulator
and no robot are involved, only a local checkpoint and a local dataset.

Three things the upstream script does not do, which this wrapper adds:
  - it logs MSE and writes NO result file, so a VAMS execution would be recorded as successful with zero outputs.
    The MSE is parsed out of its log and serialized to a metrics JSON (averageMse, perTrajectoryMse and
    trajectoryIds, plus modelVersion and the mean absolute error).
  - it loads any checkpoint it is given. An N1.5 checkpoint cannot be loaded by the N1.7 code, so the checkpoint's
    config.json is read first and anything that is not an N1.7 model is refused, naming what to do instead.
  - it evaluates against whatever dataset it is given. When that is the same dataset the checkpoint trained on, the
    number measures FIT, not generalization, so the emitted metrics are explicitly labelled as a sanity check.
  - its dataset loader requires meta/stats.json, which the fine-tune computes only in its own job's copy of the
    dataset. The statistics are computed in this job's copy (upstream's gr00t/data/stats.py) before the checkpoint
    download, and the relative-action statistics for the checkpoint's tag before the model load.

Its per-trajectory plots are written to /tmp/open_loop_eval/traj_{id}.jpeg (upstream's default when no single plot
path is given); they are copied into the run's output folder, which becomes asset files.
"""

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import n1_7_config
import n1_7_profile

logger = logging.getLogger(__name__)

GROOT_REPO_DIR = "/workspace"
EVAL_SCRIPT = "gr00t/eval/open_loop_eval.py"
# Upstream's plot location when --save-plot-path is not given: one file per trajectory.
UPSTREAM_PLOT_DIR = Path("/tmp/open_loop_eval")

# The model_type of a GR00T N1.7 checkpoint's config.json (nvidia/GR00T-N1.7-3B and every fine-tune of it).
N1_7_MODEL_TYPE = n1_7_config.N1_7_MODEL_TYPE
# The model_type of a GR00T N1.5 checkpoint, named in the refusal.
N1_5_MODEL_TYPE = "gr00t_n1_5"

# open_loop_eval.py logs, through the logging module, one line per trajectory and one summary:
#   MSE for trajectory 0: 0.0123, MAE: 0.0456
#   Average MSE across all trajs: 0.0119
_NUMBER = r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|nan|inf)"
_TRAJ_LINE = re.compile(r"MSE for trajectory (\d+): " + _NUMBER + r", MAE: " + _NUMBER)
_AVG_MSE = re.compile(r"Average MSE across all trajs: " + _NUMBER)
_AVG_MAE = re.compile(r"Average MAE across all trajs: " + _NUMBER)

# Emitted on every run regardless of outcome, so it crowds out the failure when tailing the log.
_NOISE = re.compile(
    r"Unable to register (cuDNN|cuFFT|cuBLAS) factory"
    r"|TF-TRT Warning"
    r"|tensorflow/core/platform/cpu_feature_guard"
    r"|To enable the following instructions"
    r"|A new version of Albumentations"
    r"|check_for_updates\(\)"
    r"|tyro/_parsers\.py.*UserWarning"
    r"|^\s*warnings\.warn\("
    r"|`use_fast` is set to `True`"
)


def _as_float(text: str) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_mse(stdout: str) -> Dict[str, Any]:
    """Pull the per-trajectory and average MSE (and MAE) out of open_loop_eval.py's log.

    Parsing the log is the only option: the upstream script reports its metric with logging and writes no
    machine-readable output. A parse miss is reported as null rather than guessed at, so a silent upstream format
    change surfaces as a missing metric instead of a plausible wrong number. Each trajectory is counted once, by
    its id, so a line logged twice is not a second value.
    """
    by_traj: Dict[int, tuple] = {}
    for traj_id, mse, mae in _TRAJ_LINE.findall(stdout or ""):
        by_traj.setdefault(int(traj_id), (_as_float(mse), _as_float(mae)))
    ids = sorted(by_traj)
    per_traj = [by_traj[i][0] for i in ids if by_traj[i][0] is not None]
    per_traj_mae = [by_traj[i][1] for i in ids if by_traj[i][1] is not None]
    avg = _AVG_MSE.search(stdout or "")
    average = _as_float(avg.group(1)) if avg else None
    if average is None and per_traj:
        # Fall back to computing it ourselves; the per-trajectory lines are the primary evidence.
        average = sum(per_traj) / len(per_traj)
    avg_mae = _AVG_MAE.search(stdout or "")
    average_mae = _as_float(avg_mae.group(1)) if avg_mae else (
        sum(per_traj_mae) / len(per_traj_mae) if per_traj_mae else None)
    return {
        "averageMse": average,
        "perTrajectoryMse": per_traj,
        "averageMae": average_mae,
        "perTrajectoryMae": per_traj_mae,
        "trajectoryIds": ids,
    }


def diagnostic_tail(text: Optional[str], limit: int = 120) -> List[str]:
    """The last `limit` genuinely-informative lines of a captured stream.

    Two things make a naive `splitlines()[-limit:]` useless here, and both were observed swallowing the
    real failure:

      - **Progress bars.** tqdm redraws with a carriage return, and `splitlines()` splits on `\\r` as
        well as `\\n`. One "Loading checkpoint shards" bar therefore becomes hundreds of "lines", which
        on its own overran the whole tail budget — the log ended mid-progress-bar with no traceback.
        Only the final state of each `\\r`-updated line carries information, so the rest is dropped.
      - **Import noise.** cuDNN/cuFFT/cuBLAS factory registration, TensorFlow CPU-feature notices,
        TF-TRT warnings and tyro field warnings are emitted on every run whether it succeeds or fails.

    The traceback is last, so the tail is the right window — it just has to be a tail of the lines that
    mean something.
    """
    if not text:
        return []
    lines = []
    # Split on NEWLINES only. str.splitlines() also breaks on \r, which would turn a single
    # carriage-return-redrawn progress bar into one "line" per redraw before it could be collapsed.
    for raw in text.split("\n"):
        # Keep only the last redraw of a \r-updated line: a progress bar's final state.
        line = raw.split("\r")[-1].rstrip()
        if not line:
            continue
        if _NOISE.search(line):
            continue
        lines.append(line)
    return lines[-limit:]


def require_n1_7_checkpoint(checkpoint_path: str) -> str:
    """The checkpoint's model_type when it is a GR00T N1.7 model; raises otherwise, naming the pipeline to use."""
    config_path = Path(checkpoint_path) / "config.json"
    try:
        model_type = json.loads(config_path.read_text(encoding="utf-8")).get("model_type")
    except (OSError, ValueError, AttributeError) as exc:
        raise RuntimeError(f"The checkpoint's config.json cannot be read ({exc}), so it cannot be evaluated.") from None
    if model_type == N1_7_MODEL_TYPE:
        return model_type
    if model_type == N1_5_MODEL_TYPE:
        raise RuntimeError(
            "The checkpoint is a GR00T N1.5 model, which the GR00T N1.7 pipeline cannot load (VAMS v2.8.0 replaced "
            "GR00T N1.5 with N1.7). Fine-tune GR00T N1.7 on the dataset again and evaluate that checkpoint.")
    raise RuntimeError(
        f"The checkpoint is not a GR00T N1.7 model (config.json model_type {model_type!r}, expected "
        f"{N1_7_MODEL_TYPE!r}).")


# Upstream's statistics generators, run with the image's environment. The dataset path (and the tag) are arguments,
# so nothing of the run's configuration is part of the code.
STATS_DATASET_FILE = "meta/stats.json"
_GENERATE_STATS = (
    "import sys\n"
    "from gr00t.data.stats import generate_stats\n"
    "generate_stats(sys.argv[1])\n"
)
_GENERATE_RELATIVE_STATS = (
    "import sys\n"
    "from gr00t.configs.data.embodiment_configs import MODALITY_CONFIGS\n"
    "from gr00t.data.embodiment_tags import EmbodimentTag\n"
    "from gr00t.data.stats import generate_rel_stats\n"
    "from gr00t.data.types import ActionRepresentation\n"
    "tag = EmbodimentTag(sys.argv[2])\n"
    "config = MODALITY_CONFIGS.get(tag.value)\n"
    "if config is None:\n"
    "    print('Relative statistics: no built-in modality configuration for ' + tag.value + '; not generated')\n"
    "    sys.exit(0)\n"
    "reps = [c.rep for c in (config['action'].action_configs or [])]\n"
    "if ActionRepresentation.RELATIVE not in reps:\n"
    "    print('Relative statistics: ' + tag.value + ' has no relative action; not needed')\n"
    "    sys.exit(0)\n"
    "generate_rel_stats(sys.argv[1], tag)\n"
)


def _groot_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = GROOT_REPO_DIR
    env["WANDB_MODE"] = "disabled"
    return env


def ensure_dataset_statistics(dataset_path: str) -> None:
    """Compute meta/stats.json in this job's copy of the dataset; raise when it cannot be computed.

    open_loop_eval.py's loader (LeRobotEpisodeLoader) requires the file and does not compute it. Upstream's
    generate_stats keeps the features of a valid stats.json and computes the missing or stale ones, as the fine-tune
    does in its own copy. Called before the checkpoint download, so a dataset it cannot read fails the run before
    the large download and the model load."""
    cmd = ["python", "-u", "-c", _GENERATE_STATS, str(dataset_path)]
    logger.info(f"Computing the dataset statistics ({STATS_DATASET_FILE}) in the job's copy of the dataset")
    returncode, text = _run_streaming(cmd, _groot_env())
    if returncode != 0 or not (Path(dataset_path) / STATS_DATASET_FILE).is_file():
        for line in diagnostic_tail(text):
            logger.error(f"  out: {line}")
        raise RuntimeError(
            f"The dataset statistics ({STATS_DATASET_FILE}) the evaluation needs could not be computed from the "
            f"dataset (exit code {returncode}). Check that meta/info.json lists the dataset's features and that the "
            "data/ parquet files are present; the job log has the details.")


def ensure_relative_statistics(dataset_path: str, embodiment_tag: str) -> None:
    """Compute meta/relative_stats.json for ``embodiment_tag`` when upstream registers a modality configuration for
    the tag with a relative action; raise when that fails. A new_embodiment checkpoint's configuration is not
    registered in a fresh process, and open_loop_eval.py reads only meta/stats.json, so nothing is generated for
    it. Called before the model load."""
    if n1_7_profile.resolve_embodiment_tag(embodiment_tag) != embodiment_tag:
        raise RuntimeError("The embodiment tag to evaluate with is not a GR00T N1.7 embodiment tag.")
    cmd = ["python", "-u", "-c", _GENERATE_RELATIVE_STATS, str(dataset_path), embodiment_tag]
    returncode, text = _run_streaming(cmd, _groot_env())
    if returncode != 0:
        for line in diagnostic_tail(text):
            logger.error(f"  out: {line}")
        raise RuntimeError(
            f"The dataset's relative-action statistics for embodimentTag {embodiment_tag} could not be computed "
            f"(exit code {returncode}); the job log has the details.")


def checkpoint_embodiment_tags(checkpoint_path: str):
    """(supported, fine_tuned) embodiment tag values of a checkpoint.

    ``supported`` are the tags its processor holds a modality configuration for (the base model's own tags plus
    the fine-tuned ones): the keys of ``processor_kwargs.modality_configs`` in processor_config.json, read from
    the folder upstream's Gr00tPolicy reads (``processor/`` at a run's root, the folder itself in a
    ``checkpoint-N``). None when that file cannot be read. ``fine_tuned`` are the tags the fine-tune trained on:
    the keys of ``experiment_cfg/dataset_statistics.json``, which launch_finetune.py writes per dataset tag;
    empty when the file is absent, as in a checkpoint placed on the asset by hand."""
    root = Path(checkpoint_path)
    processor_dir = (root / "processor"
                     if (root / "processor").is_dir() and not (root / "processor_config.json").exists() else root)
    supported = None
    try:
        processor = json.loads((processor_dir / "processor_config.json").read_text(encoding="utf-8"))
        configs = processor.get("processor_kwargs", {}).get("modality_configs")
        if isinstance(configs, dict):
            supported = sorted(str(tag) for tag in configs)
    except (OSError, ValueError, AttributeError):
        supported = None
    fine_tuned = []
    try:
        statistics = json.loads((root / "experiment_cfg" / "dataset_statistics.json").read_text(encoding="utf-8"))
        if isinstance(statistics, dict):
            fine_tuned = sorted(str(tag) for tag in statistics)
    except (OSError, ValueError):
        fine_tuned = []
    return supported, fine_tuned


def resolve_eval_embodiment_tag(checkpoint_path: str, requested: str) -> str:
    """The embodiment tag to evaluate the checkpoint with.

    The run's own tag when the checkpoint holds a configuration for it. Otherwise, for a checkpoint fine-tuned on
    one tag, that tag, with a log line: the evaluate template sets no tag, so the default ``new_embodiment``
    would otherwise reach a checkpoint fine-tuned with a tag upstream registers, and Gr00tPolicy would refuse it
    only after the model load. A checkpoint whose processor configuration cannot be read is left to upstream's
    own check. Raises, naming the tags to choose from, when neither applies."""
    supported, fine_tuned = checkpoint_embodiment_tags(checkpoint_path)
    if supported is None or requested in supported:
        return requested
    # The checkpoint's files name the tags; only GR00T N1.7 tags may become the evaluation's argument.
    usable = [tag for tag in fine_tuned if tag in supported and n1_7_profile.resolve_embodiment_tag(tag) == tag]
    if len(usable) == 1:
        logger.info(f"The checkpoint was fine-tuned for embodimentTag {usable[0]} and holds no configuration for "
                    f"{requested}; evaluating with {usable[0]}.")
        return usable[0]
    choices = usable or [tag for tag in supported if n1_7_profile.resolve_embodiment_tag(tag) == tag]
    raise RuntimeError(
        f"The checkpoint holds no configuration for embodimentTag '{requested}'. Set embodimentTag (the "
        f"GROOT_EMBODIMENT_TAG asset metadata key or gr00t_config.json) to the tag it was fine-tuned for: one "
        f"of {', '.join(choices) or 'none'}.")


def log_hardware_context() -> Dict[str, Any]:
    """Log (and return) the GPU/RAM the run actually got, before anything large is loaded.

    A container killed by the kernel or the GPU driver leaves NO Python-level error: the process is
    gone, so neither a traceback nor this module's own failure handler ever runs. The log then ends
    mid-model-load with an exit code and nothing that says why — which is exactly the state the
    evaluation reached, and it is unresolvable after the fact because the evidence was never written.

    The fix is to record the constraints BEFORE the load. This matters here specifically because the
    compute environment offers instance types with very different GPU memory (an L40S has 48 GB, an
    A10G 24 GB) and the job asks only for "1 GPU", so placement — not configuration — decides whether
    a given model fits. Knowing which one ran turns a silent kill into a one-line diagnosis.

    Best-effort and never raises: this is diagnostics, and failing to collect them must not fail a run.
    """
    ctx: Dict[str, Any] = {}
    try:
        out = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
            ["nvidia-smi",
             "--query-gpu=name,memory.total,memory.used,driver_version",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=30,
        )  # nosemgrep: dangerous-subprocess-use-audit
        gpus = [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()]
        ctx["gpus"] = gpus
        for gpu in gpus:
            logger.info(f"GPU: {gpu}")
        if not gpus and out.stderr:
            logger.warning(f"nvidia-smi reported no GPUs: {out.stderr.strip()[:200]}")
    except Exception as e:
        logger.warning(f"Could not read GPU info (non-fatal): {e}")

    try:
        # MemAvailable is the number that matters for an OOM kill; MemTotal alone hides pressure from
        # everything already resident (the checkpoint download, the dataset, page cache).
        meminfo = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                meminfo[key] = int(parts[0]) // 1024  # kB -> MiB
        ctx["hostMemTotalMiB"] = meminfo.get("MemTotal")
        ctx["hostMemAvailableMiB"] = meminfo.get("MemAvailable")
        logger.info(f"Host RAM: total={ctx['hostMemTotalMiB']} MiB "
                    f"available={ctx['hostMemAvailableMiB']} MiB")
    except Exception as e:
        logger.warning(f"Could not read host memory info (non-fatal): {e}")

    try:
        ctx["cpuCount"] = os.cpu_count()
        logger.info(f"vCPUs visible: {ctx['cpuCount']}")
    except Exception:
        pass
    return ctx


def _last_redraw(line: str) -> str:
    """The final state of a carriage-return-redrawn line, with its terminator removed.

    The trailing CR of a CRLF terminator has to come off FIRST: splitting on \\r before stripping it
    would discard the entire line on any platform that ends lines with \\r\\n, leaving an empty string.
    After that, the segment following the last remaining \\r is the newest redraw of a progress bar.
    """
    return line.rstrip("\r\n").split("\r")[-1].rstrip()


def _run_streaming(cmd, env, cwd=GROOT_REPO_DIR, echo=None):
    """Run `cmd`, streaming its output to the log while accumulating it. Returns (returncode, text).

    Deliberately NOT `subprocess.run(capture_output=True)`, though not because it deadlocks — it does
    not. `run()` drains through `communicate()`, which reads both pipes concurrently; measured at 1.2 MB
    from a child that exited 1, with no stall. What it does is yield nothing until the child exits, so a
    multi-hour evaluation would log NOTHING while it ran and a hang would be undiagnosable. Reading
    incrementally means the job log fills in as the evaluation proceeds, so a run that hangs can be
    diagnosed while it is still hanging.

    What genuinely deadlocks is `Popen(stdout=PIPE)` followed by `wait()` with no reader, which is why
    the loop below reads before it waits. Both measurements are pinned in
    `backendPipelines/genAi/nvidia/tests/test_inference_output_capture.py`.

    stderr is merged into stdout so one read loop drains both — with two pipes and one reader, the
    unread pipe is exactly the one that fills. Merging costs interleaving fidelity, which does not
    matter here: the metric is parsed by line pattern, not by stream.
    """
    emit = echo or (lambda line: logger.info(f"  {line}"))
    # The NORMALIZED lines — the same text that was logged, one entry per real line. Returning these
    # rather than the raw bytes means what gets parsed is what the operator sees in CloudWatch, and it
    # also recovers a metric printed as the final redraw of a progress line: in the raw stream that
    # value sits after a \r and a line-anchored regex never sees it.
    lines: List[str] = []
    # Read BYTES, not text. In text mode Python's universal newlines translate a lone \r into \n
    # before the reader sees it, so a tqdm bar arrives as one indistinguishable "line" per redraw and
    # no amount of post-processing can collapse it — the information needed to tell a redraw from a
    # finished line has already been destroyed. Decoding here keeps \r intact.
    proc = subprocess.Popen(  # nosemgrep: dangerous-subprocess-use-audit
        cmd, env=env, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )  # nosemgrep: dangerous-subprocess-use-audit
    try:
        buffer = ""
        for raw in iter(lambda: proc.stdout.readline(), b""):
            # errors="replace": container output can carry non-UTF-8 bytes, and a decode error must
            # not abort a run whose real work already succeeded.
            text = raw.decode("utf-8", "replace")
            buffer += text
            # A \n terminates a real line; everything before the last \r WITHIN it is redraw history.
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                out = _last_redraw(line)
                if not out:
                    continue
                # Kept even when it is noise: the returned text has to be complete enough to parse
                # and to tail, and only the LOG is filtered.
                lines.append(out)
                if not _NOISE.search(out):
                    emit(out)
        # Trailing output with no final newline (a bar the child exited on).
        tail = _last_redraw(buffer)
        if tail:
            lines.append(tail)
            if not _NOISE.search(tail):
                emit(tail)
    finally:
        if proc.stdout:
            proc.stdout.close()
        proc.wait()
    return proc.returncode, "\n".join(lines)


def build_eval_command(config: Dict[str, Any], checkpoint_path: str, dataset_path: str) -> List[str]:
    """The open_loop_eval.py command line for a normalized ``config``. With --model-path the script loads the
    policy itself; without it, it would expect an inference server on --host/--port."""
    start = int(config.get("evalStartTrajectory", 0))
    count = int(config.get("evalTrajectories", 5))
    cmd = [
        "python", "-u", EVAL_SCRIPT,
        "--model-path", str(checkpoint_path),
        "--dataset-path", str(dataset_path),
        "--embodiment-tag", str(config.get("embodimentTag", "new_embodiment")),
        "--steps", str(int(config.get("evalSteps", 200))),
        "--execution-horizon", str(int(config.get("executionHorizon", 16))),
        "--traj-ids", *[str(i) for i in range(start, start + count)],
    ]
    # Normalized already (n1_7_config.normalize); parsed again here so no key reaches the command line unchecked.
    keys = n1_7_config.parse_eval_modality_keys(config.get("evalModalityKeys"))
    if keys:
        cmd += ["--modality-keys", *keys]
    return cmd


def collect_plots(output_dir: str, plot_dir: Path = UPSTREAM_PLOT_DIR) -> List[str]:
    """Copy upstream's per-trajectory plots into ``output_dir``/plots and return their names."""
    names = []
    if not plot_dir.is_dir():
        return names
    target = Path(output_dir) / "plots"
    for plot in sorted(plot_dir.glob("traj_*.jpeg")):
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(plot, target / plot.name)
        names.append(plot.name)
    return names


def run_evaluation(
    config: Dict[str, Any],
    checkpoint_path: str,
    dataset_path: str,
    output_dir: str,
    hf_home: str,
    hf_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate a checkpoint against a dataset. Returns the metrics dict that is also written to disk.

    Raises RuntimeError when the checkpoint is not an N1.7 model or the eval script fails, so the Batch job exits
    non-zero and the VAMS execution is recorded as FAILED rather than as a success with no metrics.
    """
    require_n1_7_checkpoint(checkpoint_path)
    config = dict(config)
    config["embodimentTag"] = resolve_eval_embodiment_tag(
        checkpoint_path, str(config.get("embodimentTag") or "new_embodiment"))
    ensure_relative_statistics(dataset_path, config["embodimentTag"])

    env = _groot_env()
    env["HF_HOME"] = hf_home
    if hf_token:
        env["HF_TOKEN"] = hf_token

    cmd = build_eval_command(config, checkpoint_path, dataset_path)
    # A plot left from an earlier run in this container must not be uploaded as this run's.
    shutil.rmtree(UPSTREAM_PLOT_DIR, ignore_errors=True)

    # Recorded BEFORE the child loads the model: a kernel/driver kill leaves no traceback, so this is
    # the only place the run's actual GPU and RAM can be captured.
    log_hardware_context()

    logger.info("Running GR00T N1.7 evaluation:")
    logger.info(f"  Checkpoint: {checkpoint_path}")
    logger.info(f"  Dataset: {dataset_path}")
    logger.info(f"  Command: {' '.join(cmd)}")

    returncode, stdout_text = _run_streaming(cmd, env)
    if returncode != 0:
        # Echo the child's output before failing; otherwise the reason is invisible in CloudWatch.
        logger.error(f"Evaluation failed with exit code {returncode}")
        for line in diagnostic_tail(stdout_text):
            logger.error(f"  out: {line}")
        raise RuntimeError(f"Evaluation failed with exit code {returncode}")

    metrics = parse_mse(stdout_text)
    if metrics["averageMse"] is None:
        raise RuntimeError(
            "Evaluation produced no MSE metric. No trajectory id was in the dataset, or the upstream "
            "open_loop_eval.py output format changed; check the job log for its output.")
    plots = collect_plots(output_dir)

    metrics.update({
        "metric": "mse",
        "metricDescription": "Mean squared error between predicted and recorded actions.",
        "modelVersion": "N1.7",
        "checkpointPath": checkpoint_path,
        "datasetPath": dataset_path,
        "trajectoriesEvaluated": len(metrics["perTrajectoryMse"]),
        "stepsPerTrajectory": int(config.get("evalSteps", 200)),
        "executionHorizon": int(config.get("executionHorizon", 16)),
        "embodimentTag": config.get("embodimentTag", "new_embodiment"),
        "modalityConfig": config.get("modalityConfig") or None,
        "plots": [f"plots/{name}" for name in plots],
        # Load-bearing: when the eval dataset is the training dataset, this number reflects fit and
        # will look optimistically low. Recording the caveat next to the value keeps it from being
        # read as a generalization score later.
        "evaluationKind": config.get("evaluationKind", "sanity-check-on-training-data"),
        "caveat": (
            "Evaluated against the dataset the checkpoint was trained on unless a separate held-out "
            "dataset was supplied. Treat the MSE as a sanity check that the policy learned the "
            "demonstrated actions, not as a measure of generalization."
        ),
    })

    metrics_path = Path(output_dir) / "gr00tEvalMetrics.json"
    metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    logger.info(f"Wrote metrics to {metrics_path}: averageMse={metrics['averageMse']}")
    return metrics
