#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The accepted form of each GR00T run configuration value that the training or evaluation script reads.

Each value comes from the run's template configuration, the asset's ``GROOT_*`` metadata or the asset's
own ``gr00t_config.json``. It becomes a command-line argument of the upstream evaluation script
(``scripts/eval_policy.py``) or an environment value the fine-tune script (``finetune_gr00t.py``) parses,
so a value is used only when it has its field's form here (input validation by allowlist: a name from a
fixed list, a whole number or a number within bounds, true or false, or a short list of plain names).
Any other value fails the run with a message that names the field and its accepted form, never the value.

The launch function checks the sources it can see before the job is queued; the container checks the
merged configuration again, because the asset's ``gr00t_config.json`` is merged over it there. The two are
separate deployables, so each carries this file: ``lambda/configChecks.py`` and
``container/config_checks.py`` are byte-identical, ``container/tests/test_gr00t_config_checks_twin.py``
holds them so, and an edit to one is copied to the other.

The named values are the ones Isaac-GR00T accepts at the commit the image is built from (the Dockerfile's
``STABLE_COMMIT``): ``DATA_CONFIG_MAP`` in ``gr00t/experiment/data_config.py``, ``EMBODIMENT_TAG_MAPPING``
in ``gr00t/data/embodiment_tags.py`` and the readers of ``gr00t/utils/video.py``, of which the evaluation
script accepts two. Moving the pin means reading those three again.
"""

import math
import re

MODE_FINETUNE = "finetune"
MODE_EVALUATE = "evaluate"

# The named data configurations. The upstream loader also imports a "module:ClassName" value as code, so
# only these names are accepted.
DATA_CONFIGS = (
    "so100_dualcam",
    "so100",
    "fourier_gr1_arms_only",
    "fourier_gr1_arms_waist",
    "fourier_gr1_full_upper_body",
    "bimanual_panda_gripper",
    "bimanual_panda_hand",
    "single_panda_gripper",
    "unitree_g1",
    "unitree_g1_full_body",
    "oxe_droid",
    "agibot_genie1",
)
EMBODIMENT_TAGS = ("new_embodiment", "gr1", "oxe_droid", "agibot_genie1")
VIDEO_BACKENDS = ("torchvision_av", "decord", "opencv")
EVALUATION_VIDEO_BACKENDS = ("torchvision_av", "decord")

# One action group name: what a LeRobot meta/modality.json names its action groups with. It cannot start
# with '-' or '.', and holds no '=', space, '/' or ','.
MODALITY_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.]{0,63}")
MAX_MODALITY_KEYS = 16

# Whole numbers: (lowest, highest), both included.
EVALUATION_WHOLE_NUMBERS = {
    "evalTrajectories": (1, 10_000),
    "evalSteps": (1, 100_000),
    "evalStartTrajectory": (0, 1_000_000),
}
FINETUNE_WHOLE_NUMBERS = {
    "maxSteps": (1, 1_000_000),
    "saveSteps": (1, 1_000_000),
    "batchSize": (1, 1_024),
    # One job reserves one GPU and sees only that one (GPUS_PER_JOB in vamsExecuteGr00tFinetunePipeline.py,
    # held to the Batch job definition), so a larger value is refused here rather than failing in training.
    "numGpus": (1, 1),
    "loraRank": (0, 1_024),
    "loraAlpha": (1, 4_096),
}
# Numbers: (lowest, highest, whether the lowest is included); the highest is included.
FINETUNE_NUMBERS = {
    "learningRate": (0.0, 1.0, False),
    "weightDecay": (0.0, 1.0, True),
    "warmupRatio": (0.0, 1.0, True),
    "loraDropout": (0.0, 1.0, True),
}
FINETUNE_FLAGS = ("tuneLlm", "tuneVisual", "tuneProjector", "tuneDiffusionModel")

_WHOLE_NUMBER_TEXT = re.compile(r"\s*[0-9]{1,9}\s*")
_NUMBER_TEXT = re.compile(r"\s*\+?(?:[0-9]{1,20}(?:\.[0-9]{0,20})?|\.[0-9]{1,20})(?:[eE][+-]?[0-9]{1,3})?\s*")


class ConfigurationError(ValueError):
    """A run configuration value does not have its field's form. The message names the field, not the value."""


def is_blank(value):
    """Whether a field is left unset: absent, None or only whitespace. The caller's default then applies."""
    return value is None or (isinstance(value, str) and not value.strip())


def named_value(field, value, allowed):
    """``value`` as one of ``allowed``, surrounding whitespace removed, or raise."""
    text = value.strip() if isinstance(value, str) else None
    if text not in allowed:
        raise ConfigurationError(f"Gr00t {field} must be one of {', '.join(allowed)}.")
    return text


def whole_number(field, value, lowest, highest):
    """``value`` as an int from ``lowest`` to ``highest``: a JSON whole number or its decimal digits, or raise."""
    number = None
    if isinstance(value, bool):
        number = None
    elif isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and _WHOLE_NUMBER_TEXT.fullmatch(value):
        number = int(value)
    if number is None or not lowest <= number <= highest:
        accepted = f"{lowest:,}" if lowest == highest else f"a whole number from {lowest:,} to {highest:,}"
        raise ConfigurationError(f"Gr00t {field} must be {accepted}.")
    return number


def number(field, value, lowest, highest, lowest_included):
    """``value`` as a finite float within the bounds: a JSON number or its decimal text (``1e-4``), or raise."""
    parsed = None
    if not isinstance(value, bool) and (isinstance(value, (int, float))
                                        or (isinstance(value, str) and _NUMBER_TEXT.fullmatch(value))):
        try:
            parsed = float(value)
        except (OverflowError, ValueError):
            parsed = None
    above_lowest = parsed is not None and (parsed >= lowest if lowest_included else parsed > lowest)
    if parsed is None or not math.isfinite(parsed) or not above_lowest or parsed > highest:
        bounds = (f"from {lowest:g} to {highest:g}" if lowest_included
                  else f"greater than {lowest:g} and at most {highest:g}")
        raise ConfigurationError(f"Gr00t {field} must be a number {bounds}.")
    return parsed


def flag(field, value):
    """``value`` as a bool: a JSON true or false, or the text ``true`` or ``false`` in any case, or raise."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ConfigurationError(f"Gr00t {field} must be true or false.")


def modality_keys(field, value):
    """The action group names ``value`` lists, in order: a list of names or one comma-separated string.

    Empty entries are skipped and ``[]`` means none were given. Raises when an entry is not a name of the
    ``MODALITY_KEY`` form, is listed twice, or is past the ``MAX_MODALITY_KEYS``-th."""
    if is_blank(value):
        return []
    if isinstance(value, str):
        entries = value.split(",")
    elif isinstance(value, (list, tuple)):
        entries = value
    else:
        entries = None
    keys = []
    for entry in entries if entries is not None else (None,):
        if isinstance(entry, str) and not entry.strip():
            continue
        key = entry.strip() if isinstance(entry, str) else None
        if (key is None or not MODALITY_KEY.fullmatch(key) or key in keys
                or len(keys) == MAX_MODALITY_KEYS):
            raise ConfigurationError(
                f"Gr00t {field} must name at most {MAX_MODALITY_KEYS} different action groups, each 1 to 64 "
                "letters, digits, '_' or '.', not starting with '.'.")
        keys.append(key)
    return keys


def check_run_config(config, mode):
    """The values of ``config`` that ``mode``'s script reads, each in its parsed form, keyed by field.

    A blank or absent field is left out, so the caller's default applies. Raises ``ConfigurationError`` for
    a value that does not have its field's form, and for a mode other than finetune or evaluate."""
    if mode not in (MODE_FINETUNE, MODE_EVALUATE):
        raise ConfigurationError(f"Gr00t mode must be '{MODE_FINETUNE}' or '{MODE_EVALUATE}'.")
    config = config or {}
    checked = {}

    def present(field):
        return field in config and not is_blank(config[field])

    backends = EVALUATION_VIDEO_BACKENDS if mode == MODE_EVALUATE else VIDEO_BACKENDS
    for field, allowed in (("dataConfig", DATA_CONFIGS), ("embodimentTag", EMBODIMENT_TAGS),
                           ("videoBackend", backends)):
        if present(field):
            checked[field] = named_value(field, config[field], allowed)

    if mode == MODE_EVALUATE:
        for field, (lowest, highest) in EVALUATION_WHOLE_NUMBERS.items():
            if present(field):
                checked[field] = whole_number(field, config[field], lowest, highest)
        if present("evalModalityKeys"):
            keys = modality_keys("evalModalityKeys", config["evalModalityKeys"])
            if keys:
                checked["evalModalityKeys"] = keys
        return checked

    for field, (lowest, highest) in FINETUNE_WHOLE_NUMBERS.items():
        if present(field):
            checked[field] = whole_number(field, config[field], lowest, highest)
    for field, (lowest, highest, lowest_included) in FINETUNE_NUMBERS.items():
        if present(field):
            checked[field] = number(field, config[field], lowest, highest, lowest_included)
    for field in FINETUNE_FLAGS:
        if present(field):
            checked[field] = flag(field, config[field])
    return checked
