"""`export`: the plan as plain IAM JSON, for a team that reviews and applies without `cdk.out`, and the export directory as an input.

An export directory holds the plan files unchanged (`plan.json`, `plan.manifest.json`, `plan.mapping.json`, `plan.review.md`),
one plain IAM file per role under `roles/` and an `index.json` (role name, file, SHA-256, and the SHA-256 of the plan).
The per-role files are a derived, read-only view: they lose findings, pending narrowings and the mapping keys, so they are
never an import source. Every plan command accepts the directory (or the `plan.json` inside it) and refuses it when the
plan differs from its manifest, or when a per-role file or the index differs from what the plan derives.

Offline and deterministic: no clock, no path, no AWS call. A secret never gets written (the same scan as `plan`).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .apply import check_plan, guard_plan
from .applied import ROLES_APPLIED_FILE
from .errors import InputError, PolicyError, UsageError
from .manifest import file_sha256, verify_plan_file
from .plan import check_no_secrets, dumps, output_paths, read_plan, write_text

PLAN_FILE = "plan.json"
MANIFEST_FILE = "plan.manifest.json"
EXPORT_COPIES = (PLAN_FILE, MANIFEST_FILE, "plan.mapping.json", "plan.review.md")
INDEX_FILE = "index.json"
ROLES_DIR = "roles"
INDEX_SCHEMA_VERSION = 1


def role_document(plan: dict, role: dict) -> dict:
    """One role as plain IAM input: the names and shapes of the IAM API, nothing of the tool's own."""
    options = plan["options"]
    document: dict = {
        "RoleName": role["name"],
        "Path": options.get("rolePath") or "/",
        "AssumeRolePolicyDocument": role["trust"],
        "ManagedPolicyArns": sorted(role["managedPolicyArns"]),
        "InlinePolicies": {name: doc for name, doc in sorted((role.get("inline") or {}).items())},
        "CustomerManagedPolicies": {
            name: {"PolicyName": name, "Path": "/", "PolicyDocument": doc} for name, doc in sorted((role.get("customerPolicies") or {}).items())
        },
        "Tags": [{"Key": k, "Value": v} for k, v in sorted({**(options.get("tags") or {}), **(role.get("tags") or {})}.items())],
    }
    if options.get("permissionsBoundary"):
        document["PermissionsBoundary"] = options["permissionsBoundary"]
    return document


def derive_files(plan: dict, plan_sha256: str) -> dict[str, str]:
    files: dict[str, str] = {}
    entries = []
    for role in sorted(plan["roles"], key=lambda r: r["name"]):
        text = dumps(role_document(plan, role))
        relative = f"{ROLES_DIR}/{role['name']}.json"
        files[relative] = text
        entries.append({"name": role["name"], "file": relative, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    files[INDEX_FILE] = dumps({"schemaVersion": INDEX_SCHEMA_VERSION, "planSha256": plan_sha256, "roles": entries})
    return files


def run_export(plan_arg: str, out_dir: str) -> dict:
    plan_path = Path(resolve_plan_path(plan_arg))
    verify_plan_file(plan_path, None)  # the plan must be the one its manifest recorded
    plan = read_plan(plan_path)
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    check_plan(plan, account, partition)  # everything that can be checked offline, before the first file is written
    guard_plan(plan, account, partition, tuple(plan.get("knownAudiences") or ()))
    plan_sha = file_sha256(plan_path)
    files = derive_files(plan, plan_sha)
    copies: dict[str, bytes] = {}
    for name, source in zip(EXPORT_COPIES, _siblings(plan_path)):
        if source.exists():
            copies[name] = source.read_bytes()
    for label, text in files.items():
        check_no_secrets(text, label)
    out = Path(out_dir)
    if out.exists() and not out.is_dir():
        raise InputError(f"--out is not a directory: {out.name}")
    _refuse_other_export(out)
    previous = _previous_role_files(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in copies.items():
        (out / name).write_bytes(data)
    for relative, text in files.items():
        write_text(out / relative, text)
    for relative in previous - set(files):  # a role the plan no longer holds: re-running replaces the view
        stale = out / relative
        if stale.is_file():
            stale.unlink()
    return {
        "ok": True,
        "command": "export",
        "exitCode": 0,
        "planSha256": plan_sha,
        "roles": len(plan["roles"]),
        "files": sorted(list(copies) + list(files)),
        "out": str(out),
    }


def render_export(result: dict) -> str:
    return (
        f"exported {result['roles']} role(s) to {result['out']} (plan SHA-256 {result['planSha256']})\n"
        f"files: {', '.join(result['files'])}\n"
    )


def _siblings(plan_path: Path) -> list[Path]:
    paths = output_paths(plan_path)
    return [paths["plan"], paths["manifest"], paths["mapping"], paths["review"]]


def _previous_role_files(out: Path) -> set[str]:
    try:
        index = json.loads((out / INDEX_FILE).read_text(encoding="utf-8"))
        return {r["file"] for r in index["roles"] if isinstance(r.get("file"), str) and r["file"].startswith(ROLES_DIR + "/") and ".." not in r["file"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def _refuse_other_export(out: Path) -> None:
    """Re-running over the same plan is idempotent; a directory with other content is not overwritten."""
    if not out.is_dir():
        return
    present = {p.name for p in out.iterdir()}
    if not present:
        return
    allowed = set(EXPORT_COPIES) | {INDEX_FILE, ROLES_DIR, ROLES_APPLIED_FILE}
    if not present <= allowed or not (out / INDEX_FILE).exists():
        raise UsageError(f"--out {out.name} is not empty and not an export directory; choose an empty or new directory")


def is_export_dir(path: Path) -> bool:
    return path.is_dir() and (path / INDEX_FILE).is_file()


def resolve_plan_path(arg: str | Path) -> str:
    """A plan file, or an export directory (its plan.json). Returns the plan file path; does not verify."""
    path = Path(arg)
    if path.is_dir():
        if not (path / INDEX_FILE).is_file() or not (path / PLAN_FILE).is_file():
            raise InputError(f"{path.name} is a directory without {PLAN_FILE} and {INDEX_FILE}: not an export directory")
        return str(path / PLAN_FILE)
    return str(path)


def plan_input(arg: str | Path) -> tuple[str, bool]:
    """(plan file path, came from an export directory). An export input is verified in full before it is read."""
    plan_file = Path(resolve_plan_path(arg))
    exported = is_export_dir(plan_file.parent) and plan_file.name == PLAN_FILE
    if exported:
        verify_export(plan_file.parent)
    return str(plan_file), exported


def verify_export(directory: Path) -> None:
    """Refuse an export directory whose plan, index or per-role files differ from what was written."""
    plan_file = directory / PLAN_FILE
    verify_plan_file(plan_file, None)  # plan.json against plan.manifest.json
    try:
        index = json.loads((directory / INDEX_FILE).read_text(encoding="utf-8"))
        indexed_plan_sha = index["planSha256"]
    except (OSError, ValueError, KeyError, TypeError):
        raise PolicyError("the export directory has no readable index.json") from None
    actual = file_sha256(plan_file)
    if indexed_plan_sha != actual:
        raise PolicyError("plan.json differs from the plan the export was made from (index.json); export again from the reviewed plan")
    plan = read_plan(plan_file)
    expected = derive_files(plan, actual)
    for relative, text in expected.items():
        path = directory / relative
        try:
            on_disk = path.read_bytes()
        except OSError:
            raise PolicyError(f"the export directory lacks {relative}") from None
        if on_disk != text.encode("utf-8"):
            raise PolicyError(f"{relative} differs from what the plan derives: the export was edited after it was written; export again from the reviewed plan")
    roles_dir = directory / ROLES_DIR
    extra = sorted(p.name for p in roles_dir.iterdir()) if roles_dir.is_dir() else []
    unexpected = [name for name in extra if f"{ROLES_DIR}/{name}" not in expected]
    if unexpected:
        raise PolicyError(f"the export directory holds a role file the plan does not derive: {unexpected[0]}")


def refuse_edit_of_export(exported: bool, what: str) -> None:
    if exported:
        raise UsageError(f"{what} changes the plan, so it cannot run on an export directory; do it on the plan file and export again")
