# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The v2.6 to v2.7 migration wrappers accept every flag and step the script does (#2390).

``run_migration.sh`` and ``run_migration.ps1`` forward a fixed list of flags to the script. A flag added to the script
and not to a wrapper makes the wrapper exit `unknown flag` (or a PowerShell parameter error) for it. This test reads the
script's own parser and compares.
"""

import importlib.util
import pathlib
import re
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"
TOOLS_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "tools"


def _load_script():
    sys.path.insert(0, str(TOOLS_DIR))
    sys.path.insert(0, str(UPGRADE_DIR))
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in the migration tree
    try:
        spec = importlib.util.spec_from_file_location("migration_wrapper_flags", UPGRADE_DIR / "v2.6_to_v2.7_migration.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous
        sys.path.remove(str(UPGRADE_DIR))
        sys.path.remove(str(TOOLS_DIR))


SCRIPT = _load_script()
SH = (UPGRADE_DIR / "run_migration.sh").read_text(encoding="utf-8")
PS1 = (UPGRADE_DIR / "run_migration.ps1").read_text(encoding="utf-8")
# `--config` is the wrappers' positional config file; `--help` is the parser's own
FLAGS = sorted(option for action in SCRIPT.build_parser()._actions for option in action.option_strings
               if option.startswith("--") and option not in ("--config", "--help"))


def _parameter(flag):
    return "".join(part.capitalize() for part in flag[2:].split("-"))


@pytest.mark.unit
@pytest.mark.parametrize("flag", FLAGS)
def test_the_shell_wrapper_forwards_every_flag(flag):
    case_list = re.search(r"while \[ \$# -gt 0 \]; do(.*?)\ndone", SH, re.S).group(1)
    assert re.search(rf"(^|[|\s]){re.escape(flag)}(\)|\||\s)", case_list), f"run_migration.sh does not forward {flag}"


@pytest.mark.unit
@pytest.mark.parametrize("flag", FLAGS)
def test_the_powershell_wrapper_has_a_parameter_for_every_flag(flag):
    # `--execute` is the one that maps to -Execute; `--confirm-account` to -ConfirmAccount, and so on
    params = PS1[PS1.index("param("):PS1.index(")\n\n$ErrorActionPreference")]
    assert re.search(rf"\${_parameter(flag)}\b", params), f"run_migration.ps1 has no -{_parameter(flag)} for {flag}"
    assert f'"{flag}"' in PS1 or flag in ("--steps", "--limit", "--profile", "--region", "--log-level",
                                           "--confirm-account"), f"-{_parameter(flag)} is never forwarded as {flag}"


@pytest.mark.unit
def test_the_powershell_wrapper_lists_every_step():
    allowed = set(re.search(r"ValidateSet\(([^)]*)\)\]\s*\[string\]\$Steps", PS1).group(1).replace('"', "").replace(" ", "").split(","))
    assert allowed == set(SCRIPT.STEP_CHOICES)
