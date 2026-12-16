#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Pipeline code reads the Region from AWS_REGION with no fallback.

A fallback to ``us-east-1`` names a commercial Region that does not exist in AWS GovCloud (US) or the
AWS European Sovereign Cloud, so a missing variable would send calls to the wrong partition instead of
failing where it is read. Lambda always sets AWS_REGION, and the pipelines' job definitions pass it
to their containers. Every Python file below ``backendPipelines/`` is held to that, except the paths in
``EXCLUDED`` and the directories in ``EXCLUDED_DIR_NAMES``, each listed with its reason.
"""

import os
import re

import pytest

PIPELINES_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Paths below backendPipelines/ (a file, or a directory and everything below it) left out, with why.
EXCLUDED = {
    "3dRecon/splatToolbox/container/src": (
        "Upstream source the CDK sync copies from the pinned splat repository at synth (gitignored, never edited "
        "here). Its two AWS_DEFAULT_REGION reads with a us-east-1 default run only when a DynamoDB table name is "
        "set, which VAMS never configures."
    ),
    "analysis/pointCloudLabeling/container/src/pointcloud_detect": (
        "Upstream source the CDK sync copies from the pinned point cloud detection repository at synth "
        "(gitignored, never edited here). The VAMS package beside it stays scanned."
    ),
    "genAi/cadStepAgent/evaluation/run_offline.py": (
        "Offline evaluation harness run from a workstation, never deployed: the corpus names its Region, and "
        "us-east-1 is the harness's documented default when neither the shell nor the corpus sets one."
    ),
    "genAi/imageTo3d/benchmark/run_matrix.py": (
        "Offline benchmark command run from a workstation, never deployed: --region defaults to the shell's "
        "AWS_REGION and names a Region only when the shell sets none."
    ),
    "genAi/imageTo3d/benchmark/cost.py": (
        "The Price List API client of the offline benchmark: the API is served from a few commercial Regions "
        "whatever Region is priced, so the client names one."
    ),
}

# Directory names skipped wherever they appear, with why.
EXCLUDED_DIR_NAMES = {
    "tests": "Test suites set and assert Region values on purpose.",
    "__pycache__": "Compiled bytecode, not source.",
    "node_modules": "Local build output, not pipeline source.",
    ".venv": "A local virtual environment, not pipeline source.",
    "venv": "A local virtual environment, not pipeline source.",
    "build": "Local build output, not pipeline source.",
    "cdk.out": "Local synth output, not pipeline source.",
}

_REGION = r"""['"](?:us|eu|ap)-[a-z]+-\d['"]"""
# AWS_REGION or AWS_DEFAULT_REGION read with a literal default, a value `or` a literal Region, and a
# client given a literal Region.
FALLBACK = re.compile(
    rf"""AWS_(?:DEFAULT_)?REGION['"]\s*,\s*{_REGION}"""
    rf"""|\bor\s+{_REGION}"""
    rf"""|region_name\s*=\s*{_REGION}"""
)


def _excluded(relative_path):
    return any(relative_path == entry or relative_path.startswith(entry + "/") for entry in EXCLUDED)


def _sources():
    for root, dirs, files in os.walk(PIPELINES_DIR):
        relative_root = os.path.relpath(root, PIPELINES_DIR).replace(os.sep, "/")
        relative_root = "" if relative_root == "." else relative_root + "/"
        dirs[:] = sorted(
            d for d in dirs if d not in EXCLUDED_DIR_NAMES and not _excluded(relative_root + d)
        )
        for name in sorted(files):
            if name.endswith(".py") and not _excluded(relative_root + name):
                yield os.path.join(root, name)


def _offenders(paths):
    found = []
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if FALLBACK.search(line):
                    found.append(f"{os.path.relpath(path, PIPELINES_DIR)}:{number}")
    return found


@pytest.mark.unit
def test_pipeline_code_reads_aws_region_without_a_fallback():
    offenders = _offenders(_sources())
    assert offenders == [], f"Region read with a literal Region fallback or pin: {offenders}"


@pytest.mark.unit
def test_the_walk_reaches_every_pipeline_and_skips_tests_and_exclusions():
    relative = {os.path.relpath(path, PIPELINES_DIR).replace(os.sep, "/") for path in _sources()}
    # Directories outside the earlier hand-kept list are walked too.
    for expected in (
        "ci/pipeline_tests.py",
        "common/compliance_output.py",
        "genAi/imageTo3d/lambda/vamsExecuteImageTo3dPipeline.py",
        "multi/rapidPipelineEKS/lambda/kubernetes_utils.py",
    ):
        assert expected in relative, expected
    assert not [path for path in relative if "/tests/" in "/" + path]
    assert not [path for path in relative if _excluded(path)]


@pytest.mark.unit
@pytest.mark.parametrize("entry", sorted(EXCLUDED))
def test_every_exclusion_is_needed_and_says_why(entry):
    assert EXCLUDED[entry].strip()
    path = os.path.join(PIPELINES_DIR, entry)
    if not os.path.exists(path):
        # Only upstream source the CDK sync copies in at synth may be absent from a checkout.
        # The ignore file sits in the entry's folder or in an ancestor below backendPipelines/; it names
        # the entry (or the folder holding it) as `/<name>/*`, relative to that file's folder.
        folder = os.path.dirname(path)
        while folder.startswith(PIPELINES_DIR) and folder != PIPELINES_DIR:
            gitignore = os.path.join(folder, ".gitignore")
            patterns = open(gitignore, encoding="utf-8").read() if os.path.isfile(gitignore) else ""
            relative = os.path.relpath(path, folder).replace(os.sep, "/")
            if any(f"/{relative.rsplit('/', 1)[0] if depth else relative}/*" in patterns
                   for depth in (0, 1) if depth == 0 or "/" in relative):
                return
            folder = os.path.dirname(folder)
        raise AssertionError(f"{entry} does not exist and is not synced upstream source")
    files = [path] if os.path.isfile(path) else [
        os.path.join(root, name) for root, _, names in os.walk(path) for name in names if name.endswith(".py")
    ]
    assert _offenders(files), f"{entry} holds no Region fallback, so it need not be excluded"


@pytest.mark.unit
@pytest.mark.parametrize("line", [
    "region_name=os.environ.get('AWS_REGION', 'us-east-1')",
    'os.getenv("AWS_REGION", "us-east-1")',
    'os.environ.get("AWS_DEFAULT_REGION", "us-east-1")',
    "region = session.region_name or 'us-west-2'",
    'return environ.setdefault("AWS_REGION", globals_.get("region") or "us-east-1")',
    'client = boto3.client("pricing", region_name="us-east-1", config=retry_config)',
])
def test_control_the_pattern_finds_every_spelling(line):
    assert FALLBACK.search(line)


@pytest.mark.unit
@pytest.mark.parametrize("line", [
    "region = os.environ['AWS_REGION']",
    "region = session.region_name",
    "# The regional us-east-1 endpoint rather than the global s3.amazonaws.com: inside a VPC a bucket in",
    "client = boto3.client('sts', region_name=region, config=endpoint_config)",
])
def test_control_the_pattern_leaves_reads_without_a_fallback(line):
    assert not FALLBACK.search(line)
