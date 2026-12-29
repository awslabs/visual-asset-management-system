"""Ties a plan file to the manifest that was written beside it, so a plan edited after review is not applied.

`plan`, `finalize`, `narrow` and `diff --removal-plan` write the SHA-256 of the plan file into `<plan>.manifest.json`.
`apply` refuses a plan whose bytes do not match the manifest, or the `--plan-sha256` the operator passes. After a
deliberate edit, `validate --approve` runs the checks again and, when they pass, records the new hash.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

from .errors import PolicyError
from .plan import dumps, output_paths, parse_plan, write_text


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_verified_plan(path: str | Path, explicit_sha: str | None) -> dict:
    """Read the plan file once, check that exact content against the manifest or `--plan-sha256`, and parse the same bytes.

    The manifest sits beside the plan, so it only catches an accidental edit: whoever can write the directory can
    rewrite both. `--plan-sha256` with the digest a reviewer reported separately is the check that holds against that.
    """
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        from .errors import InputError

        raise InputError(f"plan is not readable JSON: {Path(path).name}: {exc.__class__.__name__}") from None
    verify_plan_file(path, explicit_sha, data)
    return parse_plan(data, Path(path).name)


def verify_plan_file(path: str | Path, explicit_sha: str | None, data: bytes | None = None) -> None:
    actual = hashlib.sha256(data).hexdigest() if data is not None else file_sha256(path)
    if explicit_sha:
        if explicit_sha.lower() != actual:
            raise PolicyError("the plan file does not match --plan-sha256; it was edited after it was reviewed")
        return
    manifest_path = output_paths(Path(path))["manifest"]
    try:
        recorded = json.loads(manifest_path.read_text(encoding="utf-8")).get("planSha256")
    except (OSError, ValueError):
        recorded = None
    if recorded != actual:
        reason = "has no manifest beside it" if recorded is None else "differs from its manifest"
        raise PolicyError(
            f"the plan file {reason}, so it may have been edited after it was written. Run `validate {Path(path).name} --approve` to check it and "
            "record it, or pass --plan-sha256 with the hash you reviewed"
        )


def approve(path: str | Path, tool_version: str, allowed_managed: list | None = None) -> Path:
    manifest_path = output_paths(Path(path))["manifest"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {"toolVersion": tool_version, "files": [Path(path).name]}
    manifest["planSha256"] = file_sha256(path)
    if allowed_managed:
        manifest["allowedManagedPolicies"] = sorted(allowed_managed)  # also in the plan file, which planSha256 covers
    else:
        manifest.pop("allowedManagedPolicies", None)
    manifest["validatedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_text(manifest_path, dumps(manifest))
    return manifest_path
