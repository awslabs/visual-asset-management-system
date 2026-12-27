#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The GR00T N1.7 image build's check of Isaac-GR00T's dependency list and flash-attn wheel against the record.

The Dockerfile runs ``containerN1.7/check_upstream_requirements.py`` after the clone, with the image's system
Python 3.12 (tomllib). It must pass on matching input and stop the build, with a one-line message per difference and
no traceback, on a changed or reordered entry, another flash-attn wheel, a missing or unparsable file, or a record
without its fields. The committed record is also held to the committed pyproject.toml's copied list.
"""

import json
import os
import re
import subprocess
import sys

import pytest

_CONTAINER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "genAi", "nvidia", "gr00t", "containerN1.7"
)
_SCRIPT = os.path.join(_CONTAINER, "check_upstream_requirements.py")
_RECORD = os.path.join(_CONTAINER, "upstream-requirements.json")
WHEEL_X86 = "https://example.invalid/v1/flash_attn-1-cp312-cp312-linux_x86_64.whl"
WHEEL_ARM = "https://example.invalid/v1/flash_attn-1-cp312-cp312-linux_aarch64.whl"

UPSTREAM = f"""[project]
name = "gr00t"
dependencies = [
    "a==1.0",
    # a comment
    "b>=2,<3; platform_machine == 'x86_64'",
]

[tool.uv.sources]
flash-attn = [
    {{ url = "{WHEEL_X86}", marker = "sys_platform == 'linux' and platform_machine == 'x86_64'" }},
    {{ url = "{WHEEL_ARM}", marker = "sys_platform == 'linux' and platform_machine == 'aarch64'" }},
]
"""
RECORD = {"commit": "0" * 40, "dependencies": ["a==1.0", "b>=2,<3; platform_machine == 'x86_64'"],
          "flashAttnWheel": WHEEL_X86}

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="the script needs tomllib (Python 3.11+)")


def run(tmp_path, upstream=UPSTREAM, record=RECORD, record_text=None):
    pyproject = tmp_path / "pyproject.toml"
    if upstream is not None:
        pyproject.write_text(upstream)
    recorded = tmp_path / "upstream-requirements.json"
    if record_text is not None:
        recorded.write_text(record_text)
    elif record is not None:
        recorded.write_text(json.dumps(record))
    return subprocess.run([sys.executable, _SCRIPT, str(pyproject), str(recorded)], capture_output=True, text=True)


def test_matching_input_passes(tmp_path):
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "match the locked copy" in result.stdout


def test_a_moved_pin_fails_naming_both_entries(tmp_path):
    result = run(tmp_path, upstream=UPSTREAM.replace('"a==1.0"', '"a==1.1"'))
    assert result.returncode == 1
    assert "upstream has 'a==1.1'" in result.stderr and "the copy has 'a==1.0'" in result.stderr
    assert "Traceback" not in result.stderr


def test_a_reordered_list_fails(tmp_path):
    record = dict(RECORD, dependencies=list(reversed(RECORD["dependencies"])))
    result = run(tmp_path, record=record)
    assert result.returncode == 1 and "different order" in result.stderr


def test_another_flash_attn_wheel_fails(tmp_path):
    result = run(tmp_path, record=dict(RECORD, flashAttnWheel=WHEEL_ARM))
    assert result.returncode == 1 and "flash-attn wheel" in result.stderr


@pytest.mark.parametrize("record_text", ["{", "[]", json.dumps({"commit": "x", "dependencies": ["a"]})])
def test_a_bad_record_stops_with_one_line(tmp_path, record_text):
    result = run(tmp_path, record_text=record_text)
    assert result.returncode != 0 and "Traceback" not in result.stderr


def test_a_missing_upstream_file_stops_with_one_line(tmp_path):
    result = run(tmp_path, upstream=None)
    assert result.returncode != 0 and "cannot read the upstream pyproject.toml" in result.stderr


def test_an_upstream_file_without_a_wheel_stops(tmp_path):
    result = run(tmp_path, upstream=UPSTREAM.split("[tool.uv.sources]")[0])
    assert result.returncode != 0 and "flash-attn wheel" in result.stderr


def test_the_committed_record_is_the_list_pyproject_toml_copies():
    """The committed record and the copied block at the top of pyproject.toml name the same entries in order, and
    the pyproject's flash-attn source is the recorded wheel."""
    with open(_RECORD, encoding="utf-8") as handle:
        record = json.load(handle)
    with open(os.path.join(_CONTAINER, "pyproject.toml"), encoding="utf-8") as handle:
        pyproject = handle.read()
    block = pyproject.split("# --- Isaac-GR00T `dependencies` at the commit ---", 1)[1].split("\n]\n", 1)[0]
    # The image's own requirements follow the copied list, after their own marker.
    block = block.split("# --- the image's own requirements ---", 1)[0]
    copied = re.findall(r'^\s+"((?:[^"\\]|\\.)*)",\s*$', block, re.MULTILINE)
    assert copied == record["dependencies"]
    assert f"# Isaac-GR00T commit: {record['commit']}" in pyproject
    assert record["flashAttnWheel"] in pyproject
    with open(os.path.join(_CONTAINER, "Dockerfile"), encoding="utf-8") as handle:
        assert f"ARG STABLE_COMMIT={record['commit']}" in handle.read()
