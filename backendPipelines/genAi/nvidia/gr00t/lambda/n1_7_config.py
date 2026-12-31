# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""A GR00T N1.7 run's configuration: defaults, what the merged values may be, and the dataset layout it reads.

The merged configuration (the asset's gr00t_config.json over the template's configuration body over GROOT_* asset
metadata over DEFAULTS, see __main__.resolve_config) is untrusted: anyone who can edit the asset sets it. Every
value that becomes an argument of upstream's launch_finetune.py or open_loop_eval.py is parsed and bounded here,
and the arguments are passed as a list, never through a shell. The launch lambda carries a byte-identical copy of
this file (../lambda/n1_7_config.py, held so by backendPipelines/tests/test_gr00t_n1_7_profile_twins.py) and holds
the values it can see to the same forms with check_values before an AWS Batch job is queued; normalize is the check
at the point of use, because the asset's gr00t_config.json is read only here.

The values that reach an argument, and where each is held to the contract:

- ``embodimentTag``: one of n1_7_profile's tags (resolve_embodiment_tag), passed as its value.
- ``modalityConfig``: one of n1_7_profile's built-in configurations, passed as the clone's file path.
- The whole-number, decimal and true/false fields (INT_FIELDS, FLOAT_FIELDS, BOOL_FIELDS): parsed and bounded,
  passed as the parsed number or as a fixed flag.
- ``evalModalityKeys``: parse_eval_modality_keys (each key EVAL_MODALITY_KEY, at most MAX_EVAL_MODALITY_KEYS, no
  repeat), then check_eval_modality_keys (each an action key of the dataset's meta/modality.json).
- ``baseModelPath``: __main__.validate_base_model_path (allowlisted owner, plain segments), then
  check_n1_7_base_model for a fine-tune (a GR00T N1.7 model).
- ``datasetPath`` and ``checkpointFolder``: confined to the asset by __main__ (resolve_asset_relative_path,
  validate_checkpoint_folder); the arguments are the resolved local paths.
- The checkpoint's embodiment tag an evaluation falls back to: evaluation.resolve_eval_embodiment_tag, one of
  n1_7_profile's tags.

A refusal names the field, not the value it was given.
"""

import json
import re
from pathlib import Path

import n1_7_profile

DEFAULT_BASE_MODEL = "nvidia/GR00T-N1.7-3B"
# The VLM backbone launch_finetune.py loads (config.model.model_name), a gated Hugging Face repository.
BACKBONE_REPO = "nvidia/Cosmos-Reason2-2B"
# The GPUs one job reserves: the Batch job definition's GPU resource requirement (gr00tFinetune-construct.ts).
GPUS_PER_JOB = 1
# Where the image's Isaac-GR00T clone is (the Dockerfile's /workspace).
GROOT_REPO_DIR = "/workspace"
# The model_type of a GR00T N1.7 model's config.json (nvidia/GR00T-N1.7-3B and every fine-tune of it).
N1_7_MODEL_TYPE = "Gr00tN1d7"
# evalModalityKeys: the action keys open_loop_eval.py's --modality-keys takes, as meta/modality.json names them.
EVAL_MODALITY_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.]{0,63}")
MAX_EVAL_MODALITY_KEYS = 16
# The name part of a Hugging Face repository that names a GR00T release (GR00T-N1.5-3B, GR00T-N1-2B, GR00T-N1.7-3B),
# with the release number, read so a repository of another release is refused before it is downloaded.
_GR00T_RELEASE_NAME = re.compile(r"gr00t[-_]?n(\d+(?:[._d]\d+)?)", re.IGNORECASE)
_N1_7_RELEASE = "1.7"

DEFAULTS = {
    "datasetPath": "dataset",
    # No default robot description: a new_embodiment run names one (the shipped template names so100), and a
    # run on a tag upstream registers leaves it empty.
    "modalityConfig": "",
    "embodimentTag": "new_embodiment",
    "baseModelPath": DEFAULT_BASE_MODEL,
    "maxSteps": 2000,
    "batchSize": 32,
    "learningRate": "1e-4",
    "weightDecay": "1e-5",
    "warmupRatio": "0.05",
    "saveSteps": 1000,
    "numGpus": 1,
    "tuneLlm": "false",
    "tuneVisual": "false",
    "tuneProjector": "true",
    "tuneDiffusionModel": "true",
    "stateDropoutProb": "0.2",
    "gradientAccumulationSteps": 1,
    "dataloaderNumWorkers": 4,
    # Evaluation-only. checkpointFolder empty means "the newest gr00tOutput_* folder on the asset",
    # which is what makes an evaluation step usable straight after a training step.
    "checkpointFolder": "",
    "evalTrajectories": 5,
    "evalSteps": 200,
    "evalStartTrajectory": 0,
    "executionHorizon": 16,
}

# Whole-number fields and their inclusive bounds. numShardsPerEpoch has no default: unset leaves upstream's.
INT_FIELDS = {
    "maxSteps": (1, 10_000_000),
    "batchSize": (1, 4096),
    "saveSteps": (1, 10_000_000),
    "numGpus": (1, GPUS_PER_JOB),
    "gradientAccumulationSteps": (1, 1024),
    "dataloaderNumWorkers": (0, 64),
    "numShardsPerEpoch": (1, 1_000_000_000),
    "evalTrajectories": (1, 10_000),
    "evalSteps": (1, 1_000_000),
    "evalStartTrajectory": (0, 10_000_000),
    "executionHorizon": (1, 1024),
}
# Decimal fields and their inclusive bounds.
FLOAT_FIELDS = {
    "learningRate": (0.0, 1.0),
    "weightDecay": (0.0, 1.0),
    "warmupRatio": (0.0, 1.0),
    "stateDropoutProb": (0.0, 1.0),
}
BOOL_FIELDS = ("tuneLlm", "tuneVisual", "tuneProjector", "tuneDiffusionModel")

# Fields of the N1.5 pipeline that N1.7 has no counterpart for. An asset whose GROOT_* metadata serves N1.5 runs
# still runs on N1.7: each one present is dropped with a log line naming it.
IGNORED_N1_5_FIELDS = (
    "dataConfig",
    "videoBackend",
    "loraAlpha",
    "loraDropout",
    "balanceDatasetWeights",
    "balanceTrajectoryWeights",
    "dataloaderPrefetchFactor",
    "plots",
)

# LeRobot dataset versions N1.7's loader reads (GR00T LeRobot, built on LeRobot v2).
SUPPORTED_CODEBASE_MAJOR = "v2"
CONVERTER_HINT = (
    "Convert it with Isaac-GR00T's scripts/lerobot_conversion/convert_v3_to_v2.py, then upload the converted "
    "dataset."
)


class ConfigurationError(ValueError):
    """A merged configuration value that GR00T N1.7 cannot run with. The message names the field."""


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _parse_int(name, value):
    low, high = INT_FIELDS[name]
    text = str(value).strip()
    if isinstance(value, bool) or not text.lstrip("-").isdigit():
        raise ConfigurationError(f"{name} is not a whole number.")
    number = int(text)
    if not low <= number <= high:
        raise ConfigurationError(f"{name} {number} is outside {low} to {high}.")
    return number


def _parse_float(name, value):
    low, high = FLOAT_FIELDS[name]
    try:
        number = float(str(value).strip())
    except ValueError:
        raise ConfigurationError(f"{name} is not a number.") from None
    if number != number or not low <= number <= high:  # NaN compares unequal to itself
        raise ConfigurationError(f"{name} {number} is outside {low} to {high}.")
    return number


def _parse_bool(name, value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ConfigurationError(f"{name} is not true or false.")


def parse_eval_modality_keys(value):
    """``evalModalityKeys`` as a list of action keys, or None when the run names none.

    A comma-separated text or a list. Each key matches EVAL_MODALITY_KEY (letters, digits, '_' and '.', starting
    with a letter, digit or '_', at most 64 characters), at most MAX_EVAL_MODALITY_KEYS keys, none twice; empty
    items of a comma-separated text are skipped. Validated as the configuration contract requires: each key
    becomes one argument of open_loop_eval.py."""
    if _blank(value):
        return None
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ConfigurationError("evalModalityKeys must be a comma-separated text or a list of action keys.")
    keys = []
    for item in items:
        if not isinstance(item, str):
            raise ConfigurationError("evalModalityKeys must list the action keys as text.")
        key = item.strip()
        if not key:
            continue
        if not EVAL_MODALITY_KEY.fullmatch(key):
            raise ConfigurationError(
                "evalModalityKeys must list action keys made of letters, digits, '_' and '.', each starting with a "
                "letter, digit or '_' and at most 64 characters long.")
        if key in keys:
            raise ConfigurationError("evalModalityKeys names an action key more than once.")
        keys.append(key)
    if len(keys) > MAX_EVAL_MODALITY_KEYS:
        raise ConfigurationError(f"evalModalityKeys names more than {MAX_EVAL_MODALITY_KEYS} action keys.")
    return keys or None


def check_eval_modality_keys(dataset_dir, keys):
    """Raise unless every key of the normalized ``evalModalityKeys`` is an action key of the dataset's
    meta/modality.json (its ``action`` object), naming the dataset's own action keys. None passes."""
    if not keys:
        return
    try:
        modality = json.loads((Path(dataset_dir) / "meta" / "modality.json").read_text(encoding="utf-8"))
        action = modality.get("action")
    except (OSError, ValueError, AttributeError):
        action = None
    if not isinstance(action, dict):
        raise ConfigurationError(
            "evalModalityKeys cannot be checked: the dataset's meta/modality.json has no action object.")
    unknown = [key for key in keys if key not in action]
    if unknown:
        listed = ", ".join(sorted(str(k) for k in action if isinstance(k, str) and EVAL_MODALITY_KEY.fullmatch(k)))
        raise ConfigurationError(
            "evalModalityKeys names an action key the dataset's meta/modality.json does not define. Its action "
            f"keys: {listed or 'none'}.")


def check_n1_7_base_model(value):
    """Raise when a fine-tune's ``baseModelPath`` is not a GR00T N1.7 model, before anything is downloaded.

    A local folder (an absolute path, already confined by __main__.validate_base_model_path) is read: its
    config.json must name model_type N1_7_MODEL_TYPE. A Hugging Face repository whose name names a GR00T release
    other than N1.7 (nvidia/GR00T-N1.5-3B, for example) is refused; another repository name cannot be read before
    the download, and upstream's loader checks it."""
    text = "" if _blank(value) else str(value).strip()
    if not text:
        return
    if text.startswith("/"):
        try:
            model_type = json.loads((Path(text) / "config.json").read_text(encoding="utf-8")).get("model_type")
        except (OSError, ValueError, AttributeError):
            raise ConfigurationError(
                "baseModelPath names a local folder without a readable config.json, so it cannot be checked as a "
                "GR00T N1.7 model.") from None
        if model_type != N1_7_MODEL_TYPE:
            raise ConfigurationError(
                "baseModelPath names a local model that is not a GR00T N1.7 model (its config.json model_type). "
                "This pipeline fine-tunes GR00T N1.7 models only.")
        return
    match = _GR00T_RELEASE_NAME.match(text.split("/")[-1])
    if match and match.group(1).replace("_", ".").replace("d", ".") != _N1_7_RELEASE:
        raise ConfigurationError(
            "baseModelPath names a GR00T release other than N1.7. Fine-tune nvidia/GR00T-N1.7-3B or a GR00T N1.7 "
            "fine-tune; VAMS v2.8.0 replaced GR00T N1.5 with N1.7.")


def resolve_modality_config(name, embodiment_tag, required=True):
    """The absolute path of the built-in modality configuration ``name`` in the image's clone, or None when the run
    names none (a tag whose configuration upstream registers, or an evaluation, which reads the configuration the
    checkpoint was trained with). Raises for a name VAMS does not list, for a ``new_embodiment`` fine-tune with
    none (``required``), and for a built-in configuration named with another tag."""
    text = "" if _blank(name) else str(name).strip()
    if text.lower() == "none":
        text = ""
    accepted = ", ".join(sorted(n1_7_profile.N1_7_MODALITY_CONFIGS))
    if not text:
        if required and embodiment_tag == n1_7_profile.MODALITY_CONFIG_EMBODIMENT:
            raise ConfigurationError(
                f"embodimentTag {embodiment_tag} needs a modalityConfig that describes the robot: one of {accepted}.")
        return None
    relative = n1_7_profile.N1_7_MODALITY_CONFIGS.get(text.lower())
    if relative is None:
        raise ConfigurationError(f"modalityConfig is not one of: {accepted}.")
    if embodiment_tag != n1_7_profile.MODALITY_CONFIG_EMBODIMENT:
        raise ConfigurationError(
            f"modalityConfig '{text.lower()}' describes a new_embodiment robot; leave modalityConfig empty to "
            f"fine-tune embodimentTag {embodiment_tag}, whose configuration upstream registers.")
    return f"{GROOT_REPO_DIR}/{relative}"


def check_values(config, mode):
    """Hold each value present in ``config`` to its accepted form; raises ConfigurationError naming the field.

    The whole-number, decimal and true/false fields, ``evalModalityKeys`` and, for a fine-tune, the GR00T release a
    ``baseModelPath`` repository names. No default is applied and no rule that joins two fields (a tag and its
    modality configuration), because the asset's gr00t_config.json can still set or change either. The launch
    lambda calls it on the template configuration and the GROOT_* asset metadata before an AWS Batch job is queued;
    normalize applies every rule to the merged configuration in the container. A local ``baseModelPath`` is read by
    the container only, so it is not checked here."""
    for name in INT_FIELDS:
        if not _blank(config.get(name)):
            _parse_int(name, config[name])
    for name in FLOAT_FIELDS:
        if not _blank(config.get(name)):
            _parse_float(name, config[name])
    for name in BOOL_FIELDS:
        if not _blank(config.get(name)):
            _parse_bool(name, config[name])
    parse_eval_modality_keys(config.get("evalModalityKeys"))
    base_model = config.get("baseModelPath")
    if mode == "finetune" and not _blank(base_model) and not str(base_model).strip().startswith("/"):
        check_n1_7_base_model(base_model)


def normalize(config, logger, require_modality=True):
    """The merged configuration held to what GR00T N1.7 accepts, as a new dict; raises ConfigurationError.
    ``require_modality`` is False for an evaluation, whose robot description comes from the checkpoint; an
    evaluation loads no base model, so ``baseModelPath`` is checked for a fine-tune only."""
    out = dict(config)
    for name in IGNORED_N1_5_FIELDS:
        if name in out:
            value = out.pop(name)
            logger.info(f"Ignoring {name}: GR00T N1.7 has no counterpart for this N1.5 field (value {value!r})")

    lora_rank = out.pop("loraRank", None)
    if not _blank(lora_rank) and str(lora_rank).strip() not in ("0", "0.0"):
        raise ConfigurationError(
            "loraRank above 0: GR00T N1.7 fine-tuning has no LoRA option. Set loraRank to 0 or leave it empty.")

    tag = n1_7_profile.resolve_embodiment_tag(out.get("embodimentTag"))
    if tag is None:
        raise ConfigurationError(
            "embodimentTag is not a GR00T N1.7 embodiment tag. Accepted: "
            f"{', '.join(n1_7_profile.accepted_embodiment_tags())}.")
    out["embodimentTag"] = tag
    out["modalityConfigPath"] = resolve_modality_config(out.get("modalityConfig"), tag, require_modality)

    for name in INT_FIELDS:
        if name in out and not _blank(out[name]):
            out[name] = _parse_int(name, out[name])
        else:
            out.pop(name, None)
    for name in FLOAT_FIELDS:
        if name in out and not _blank(out[name]):
            out[name] = _parse_float(name, out[name])
        else:
            out.pop(name, None)
    for name in BOOL_FIELDS:
        if name in out and not _blank(out[name]):
            out[name] = _parse_bool(name, out[name])
        else:
            out.pop(name, None)
    if out.get("numGpus", GPUS_PER_JOB) != GPUS_PER_JOB:
        raise ConfigurationError(f"numGpus must be {GPUS_PER_JOB}: each fine-tune job uses {GPUS_PER_JOB} GPU.")

    keys = parse_eval_modality_keys(out.get("evalModalityKeys"))
    if keys:
        out["evalModalityKeys"] = keys
    else:
        out.pop("evalModalityKeys", None)
    if require_modality:
        check_n1_7_base_model(out.get("baseModelPath"))
    return out


def check_dataset_layout(dataset_dir):
    """Raise unless ``dataset_dir`` is a GR00T LeRobot v2.x dataset with meta/modality.json, naming what is wrong.

    N1.7's loader reads meta/info.json and meta/modality.json and writes meta/stats.json and
    meta/relative_stats.json into the run's local copy (never into the asset). A LeRobot v3 dataset (one
    meta/episodes/ table instead of meta/episodes.jsonl) is refused with the converter to use.
    """
    meta = Path(dataset_dir) / "meta"
    info_path = meta / "info.json"
    if not info_path.is_file():
        raise ValueError(
            "The dataset has no meta/info.json. GR00T N1.7 fine-tunes on a GR00T LeRobot v2 dataset "
            "(meta/info.json, meta/modality.json, data/ and videos/).")
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"The dataset's meta/info.json cannot be read as JSON: {exc}") from None
    version = str(info.get("codebase_version", "") if isinstance(info, dict) else "").strip()
    if version.startswith("v3"):
        raise ValueError(f"The dataset is LeRobot {version}; GR00T N1.7 reads LeRobot v2.x. {CONVERTER_HINT}")
    if not (version == SUPPORTED_CODEBASE_MAJOR or version.startswith(SUPPORTED_CODEBASE_MAJOR + ".")):
        raise ValueError(
            f"The dataset's meta/info.json names codebase_version '{version or 'none'}'; GR00T N1.7 reads "
            "LeRobot v2.x.")
    if not (meta / "modality.json").is_file():
        raise ValueError(
            "The dataset has no meta/modality.json, which maps its state, action, video and annotation columns "
            "for GR00T. Add it as Isaac-GR00T's getting_started/data_preparation.md describes.")
