"""Shared test helpers: golden bundle paths, an in-process CLI runner and a small synthetic bundle writer."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from vams_iam_roles.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = FIXTURES / "golden"
CELLS = ("commercial", "commercial-all-pipelines", "commercial-runtime-buckets", "govcloud", "eusovereign")
PARTITION = {"commercial": "aws", "commercial-all-pipelines": "aws", "commercial-runtime-buckets": "aws", "govcloud": "aws-us-gov", "eusovereign": "aws-eusc"}
ACCOUNT = "111111111111"


def run_cli(*args: str) -> tuple[int, str, str]:
    """Run the CLI in this process; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(list(args))
        except SystemExit as exit_:  # argparse exits for --version and usage errors
            code = exit_.code if isinstance(exit_.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def copy_golden(self, cell: str = "commercial", name: str | None = None) -> Path:
        target = self.tmp / (name or f"bundle-{cell}")
        shutil.copytree(GOLDEN / cell, target, ignore=shutil.ignore_patterns("expected"))
        return target


def lambda_trust() -> list:
    return [{"Action": "sts:AssumeRole", "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}}]


def role(path: str, statements: list | None = None, trust: list | None = None, name: str = "missing role", managed: list | None = None) -> dict:
    return {
        "roleConstructPath": path,
        "roleName": name,
        "assumeRolePolicy": trust if trust is not None else lambda_trust(),
        "managedPolicyArns": managed or [],
        "identityPolicyStatements": statements or [],
        "managedPolicyStatements": [],
    }


def write_bundle(
    directory: Path,
    roles: list,
    resources: dict | None = None,
    *,
    region: str = "us-east-1",
    account: str = ACCOUNT,
    stack: str = "vams-core-example-us-east-1",
    assembly: str = "55.0.0",
    cdk_lib: str = "2.278.0",
    description: str = "(version:2.7.0) test",
    nested_stacks: tuple | None = None,
    tree_nodes: dict | None = None,
) -> Path:
    """Write a minimal cdk.out. `resources` maps a construct path to {"Type", "Properties"?, "id"?}.

    The tree lists only the aws-cdk-lib version, unless `nested_stacks` is given: then it lists the stack and those
    nested stack construct paths, the way a real synth's tree does, plus `tree_nodes` (construct path -> extra keys of
    that node, e.g. another type name or a subtree `fileName`)."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "iam-policy-report.json").write_text(json.dumps({"roles": roles}))
    (directory / "manifest.json").write_text(
        json.dumps({"version": assembly, "artifacts": {stack: {"type": "aws:cloudformation:stack", "environment": f"aws://{account}/{region}"}}})
    )
    tree = {"id": "App", "path": "", "constructInfo": {"fqn": "aws-cdk-lib.App", "version": cdk_lib}}
    if nested_stacks is not None:
        children = {path: {"id": path.rsplit("/", 1)[-1], "path": path, "constructInfo": {"fqn": "aws-cdk-lib.NestedStack", "version": cdk_lib}} for path in nested_stacks}
        for path, extra in (tree_nodes or {}).items():
            children[path] = {"id": path.rsplit("/", 1)[-1], "path": path, **extra}
        tree["children"] = {stack: {"id": stack, "path": stack, "constructInfo": {"fqn": "aws-cdk-lib.Stack", "version": cdk_lib}, "children": children}}
    (directory / "tree.json").write_text(json.dumps({"version": "tree-0.1", "tree": tree}))
    body = {}
    for index, (path, spec) in enumerate(sorted((resources or {}).items())):
        body[spec.get("id", f"R{index}")] = {
            "Type": spec["Type"],
            "Properties": spec.get("Properties", {}),
            "Metadata": {"aws:cdk:path": path},
        }
    (directory / f"{stack}.template.json").write_text(json.dumps({"Description": description, "Resources": body}))
    return directory


def approve_plan(path: Path) -> Path:
    """Record a deliberately edited plan file in its manifest, as a reviewer's `validate --approve` would."""
    from vams_iam_roles import __version__
    from vams_iam_roles.manifest import approve

    approve(path, __version__)
    return path


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))
