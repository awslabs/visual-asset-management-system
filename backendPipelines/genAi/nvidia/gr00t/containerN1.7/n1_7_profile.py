# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""What a GR00T N1.7 run may name: its embodiment tags and its built-in modality configurations.

Twin of ``N1_7_EMBODIMENT_TAGS`` and ``N1_7_MODALITY_CONFIGS`` in ../lambda/vamsExecuteGr00tFinetunePipeline.py, which
refuses a run that names anything else before an AWS Batch job is queued. The lambda cannot import this file (the
image carries only what its Dockerfile COPYs, and the lambda bundle is another directory), so the two copies are kept
equal by ``backendPipelines/tests/test_gr00t_n1_7_profile_twins.py``, and the image build holds this copy to the
pinned Isaac-GR00T clone with ``check_against_clone``.
"""

import sys
from pathlib import Path

# Isaac-GR00T's ``gr00t.data.embodiment_tags.EmbodimentTag`` at the image's STABLE_COMMIT: member name and value.
# ``EmbodimentTag.resolve`` accepts either, case-insensitively, and so does the launch lambda.
N1_7_EMBODIMENT_TAGS = (
    ("OXE_DROID_RELATIVE_EEF_RELATIVE_JOINT", "oxe_droid_relative_eef_relative_joint"),
    ("XDOF", "xdof_relative_eef_relative_joint"),
    ("XDOF_SUBTASK", "xdof_relative_eef_relative_joint_subtask"),
    ("REAL_G1", "real_g1_relative_eef_relative_joints"),
    ("REAL_R1_PRO_SHARPA", "real_r1_pro_sharpa_relative_eef"),
    ("REAL_R1_PRO_SHARPA_HUMAN", "real_r1_pro_sharpa_relative_eef_human"),
    ("REAL_R1_PRO_SHARPA_MAXINSIGHTS", "real_r1_pro_sharpa_relative_eef_maxinsights"),
    ("REAL_R1_PRO_SHARPA_MECKA", "real_r1_pro_sharpa_relative_eef_mecka"),
    ("UNITREE_G1", "unitree_g1_full_body_with_waist_height_nav_cmd"),
    ("UNITREE_G1_SONIC", "unitree_g1_sonic"),
    ("SIMPLER_ENV_GOOGLE", "simpler_env_google"),
    ("SIMPLER_ENV_WIDOWX", "simpler_env_widowx"),
    ("LIBERO_PANDA", "libero_sim"),
    ("NEW_EMBODIMENT", "new_embodiment"),
    ("ROBOCASA_GR1_TABLETOP", "robocasa_gr1_tabletop"),
    ("ROBOCASA_PANDA_OMRON", "robocasa_panda_omron"),
)

# The modality configurations a run may name (``modalityConfig``), each a file of the image's own Isaac-GR00T clone
# that registers the configuration for the NEW_EMBODIMENT tag. A run names one by this key; no Python file from the
# asset is ever imported, because upstream's launcher executes the file it is given.
N1_7_MODALITY_CONFIGS = {
    "so100": "examples/SO100/so100_config.py",
    "so101_mask": "examples/mask-guided-background-suppression/so101_config.py",
    "rebot_b601_dm": "examples/rebot-arm-dm/rebot_config.py",
}

# The tag a built-in modality configuration registers its configuration for.
MODALITY_CONFIG_EMBODIMENT = "new_embodiment"


def resolve_embodiment_tag(value):
    """The tag's value for ``value`` (a member name or value, any case), or None when N1.7 has no such tag."""
    text = str(value or "").strip().lower()
    for name, tag in N1_7_EMBODIMENT_TAGS:
        if text in (name.lower(), tag):
            return tag
    return None


def accepted_embodiment_tags():
    """The tag values, for a refusal message."""
    return [tag for _, tag in N1_7_EMBODIMENT_TAGS]


def check_against_clone(repo_dir):
    """0 when every tag above is a member of the clone's EmbodimentTag (name and value) and every modality
    configuration file exists in the clone; 1 with the differences printed otherwise. Run by the image build."""
    sys.path.insert(0, str(repo_dir))
    from gr00t.data.embodiment_tags import EmbodimentTag  # noqa: E402  (the clone is importable only in the image)

    upstream = {member.name: member.value for member in EmbodimentTag}
    problems = []
    for name, tag in N1_7_EMBODIMENT_TAGS:
        if upstream.get(name) != tag:
            problems.append(f"embodiment tag {name}={tag!r} is not in the clone (it has {upstream.get(name)!r})")
    for name in upstream:
        if name not in dict(N1_7_EMBODIMENT_TAGS):
            problems.append(f"the clone has embodiment tag {name}, which VAMS does not list")
    for key, relative in N1_7_MODALITY_CONFIGS.items():
        if not (Path(repo_dir) / relative).is_file():
            problems.append(f"modality configuration {key} ({relative}) is not in the clone")
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"{len(N1_7_EMBODIMENT_TAGS)} embodiment tags and {len(N1_7_MODALITY_CONFIGS)} modality "
              "configurations match the clone")
    return 1 if problems else 0
