"""Reads a `cdk.out` directory: the IAM policy report, manifest, tree and templates.

Only documented keys of the report are read. A report or cloud assembly the tool does not know is
refused (exit 2) instead of guessed at: adding a supported version is one entry in SUPPORTED_ASSEMBLY
plus a golden bundle under tests/fixtures.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import InputError, UsageError

REPORT_FILE = "iam-policy-report.json"
MISSING_ROLE_NAME = "missing role"
SERVICE_LINKED_PREFIX = "AWSServiceRole"

# Cloud assembly schema versions (manifest.json `version`) whose report format the tool has a recorded
# golden bundle for, keyed by the major number. aws-cdk-lib must be a 2.x release: its construct tree
# writes the `aws-cdk-lib.*` fqn the tool reads the library version from.
SUPPORTED_ASSEMBLY = {"55": "tests/fixtures/golden/commercial"}
SUPPORTED_CDK_LIB_MAJOR = "2"

REQUIRED_ROLE_KEYS = (
    "roleConstructPath",
    "roleName",
    "assumeRolePolicy",
    "managedPolicyArns",
    "identityPolicyStatements",
    "managedPolicyStatements",
)

ROLE_TO_CREATE = "create"
ROLE_SERVICE_LINKED = "service-linked"
ROLE_NAMED = "named"

PARTITION_BY_REGION_PREFIX = (("us-gov-", "aws-us-gov"), ("eusc-", "aws-eusc"), ("cn-", "aws-cn"))
PARTITIONS = ("aws", "aws-us-gov", "aws-eusc", "aws-cn")


_COMMERCIAL_REGION = re.compile(r"^(us|eu|ap|sa|ca|me|af|il|mx)-[a-z]+-\d+$")
# A CloudFormation stack name: a letter, then letters, digits and hyphens, at most 128 characters. The manifest key of a
# stack artifact is its stack name, and the resolver builds name patterns from it, so a key that is not one is refused.
STACK_NAME_RE = re.compile(r"[A-Za-z][-A-Za-z0-9]{0,127}", re.ASCII)
# The tags a pre-created role can be given from the sidecar: what a run-time bucket's policy matches (#1735).
ROLE_TAG_KEYS = ("vams:assetBucketsRead", "vams:assetBucketsWrite", "vams:stackname")
ROLE_TAG_VALUE_RE = re.compile(r"[A-Za-z0-9-]{1,128}", re.ASCII)
# An add-on's contribution to the access of run-time buckets (#3315, infra/common/addonRuntimeBucketAccess.ts) has a
# principal tag key of its own: vams:assetBuckets<Name>. The synth lists it in the sidecar like the core keys.
ADDON_ROLE_TAG_KEY_RE = re.compile(r"vams:assetBuckets[A-Z][A-Za-z0-9]{1,40}", re.ASCII)


def is_role_tag_key(key: object) -> bool:
    """Whether the tool may set the tag on a pre-created role: a core run-time bucket tag or an add-on's."""
    return isinstance(key, str) and (key in ROLE_TAG_KEYS or ADDON_ROLE_TAG_KEY_RE.fullmatch(key) is not None)


def partition_for_region(region: str, override: str | None = None) -> str:
    """The partition of a Region, or of the override when it agrees with the Region.

    A Region the tool does not know (for example the isolated partitions) is an error unless the caller
    names a partition; a named partition must match a Region the tool does know.
    """
    known = None
    for prefix, partition in PARTITION_BY_REGION_PREFIX:
        if region.startswith(prefix):
            known = partition
    if known is None and _COMMERCIAL_REGION.match(region):
        known = "aws"
    if override:
        if override not in PARTITIONS:
            raise UsageError(f"--partition must be one of {', '.join(PARTITIONS)}")
        if known is not None and override != known:
            raise UsageError(f"--partition {override} does not match Region {region}, which is in partition {known}")
        return override
    if known is None:
        raise InputError(f"Region {region!r} is in no partition this tool knows ({', '.join(PARTITIONS)}); name one with --partition")
    return known


@dataclass
class StackInfo:
    name: str
    account: str
    region: str


@dataclass
class ReportRole:
    path: str
    name: str
    kind: str
    trust: list
    managed_policy_arns: list
    identity_statements: list
    managed_statements: list

    @property
    def stack(self) -> str:
        return self.path.split("/", 1)[0]


@dataclass
class TemplateResource:
    logical_id: str
    type: str
    properties: dict
    stack_file: str


@dataclass
class Bundle:
    path: Path
    assembly_version: str
    cdk_lib_version: str
    stacks: dict[str, StackInfo]
    roles: list[ReportRole]
    resources: dict[str, TemplateResource] = field(default_factory=dict)  # by aws:cdk:path
    iam_roles_in_templates: int = 0
    token_count: int = 0
    vams_version: str = ""
    # (passing role path, statement index in its identityPolicyStatements) -> construct path of the passed role, from the
    # `vams-iam-role-bundle.json` sidecar of the same synth (VAMS 2.8.0 and later); empty when the sidecar is absent or not usable.
    passed_roles: dict = field(default_factory=dict)
    sidecar: str = "absent"  # absent | used | ignored: <reason>
    # Construct path of a role whose trust names another VAMS role -> the construct path of that trusted role, from the
    # sidecar's `trustedRoles` (VAMS 2.8.0 and later: the bucket validation canary trusts the validation function's role).
    # Read only from a complete sidecar of this synth, like `passed_roles`.
    trusted_roles: dict = field(default_factory=dict)
    # Construct path of a role -> the tags the sidecar says the pre-created role must carry (VAMS 2.8.0 and later: the
    # run-time bucket access tags and vams:stackname). Read whenever the sidecar is of this synth, complete or not.
    role_tags: dict = field(default_factory=dict)
    # Construct paths of the stacks and nested stacks the construct tree lists (a reduced tree may list none), and
    # whether the tree is split into subtree files that this tool does not read.
    tree_stacks: set = field(default_factory=set)
    nested_stacks: set = field(default_factory=set)
    tree_fragmented: bool = False

    @property
    def account(self) -> str:
        return sorted({s.account for s in self.stacks.values()})[0]

    def stack_for(self, construct_path: str) -> StackInfo:
        first = construct_path.split("/", 1)[0]
        if first in self.stacks:
            return self.stacks[first]
        return self.primary_stack

    def holding_stack(self, construct_path: str) -> str | None:
        """Whether a construct is in its top-level stack ("top") or in a nested stack of it ("nested"); None when
        that is not certain.

        Two sources, which must agree when both answer: the template file that holds the construct's own resources
        (the top-level stack's template or a nested one), and a nested stack node above it in the construct tree.
        The tree only proves "nested": an aws-cdk-lib subclass of NestedStack carries its own type name there.
        """
        top = construct_path.split("/", 1)[0]
        if top not in self.stacks:
            return None
        files = {r.stack_file for p, r in self.resources.items() if p == construct_path or p.startswith(construct_path + "/")}
        from_templates = None
        if len(files) > 1:
            return None
        if files:
            (file,) = files
            if file == f"{top}.template.json":
                from_templates = "top"
            elif file.endswith(".nested.template.json"):
                from_templates = "nested"
            else:
                return None  # the template of another top-level stack
        from_tree = None
        if top in self.tree_stacks and not self.tree_fragmented:
            if any(construct_path.startswith(path + "/") for path in self.tree_stacks if "/" in path):
                return None  # a stack defined inside another stack is its own top-level stack
            if any(construct_path.startswith(path + "/") for path in self.nested_stacks):
                from_tree = "nested"
        if from_templates and from_tree and from_templates != from_tree:
            return None
        return from_templates or from_tree

    @property
    def primary_stack(self) -> StackInfo:
        for name in sorted(self.stacks):
            if "-core-" in name or name.startswith("vams-core"):
                return self.stacks[name]
        return self.stacks[sorted(self.stacks)[0]]


def _load_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InputError(f"{what} not found: {path.name} (is this a cdk.out directory of a VAMS synth?)") from None
    except (OSError, ValueError) as exc:
        raise InputError(f"{what} is not readable JSON: {path.name}: {exc.__class__.__name__}") from None


def _parse_env(environment: str) -> tuple[str, str]:
    match = re.fullmatch(r"aws://(\d{12})/([a-z0-9-]+)", environment or "")
    if not match:
        raise InputError(f"stack environment is not a concrete account and Region: {environment!r}")
    return match.group(1), match.group(2)


def _cdk_lib_version(tree: Any) -> str:
    stack = [tree.get("tree", tree)] if isinstance(tree, dict) else []
    while stack:
        node = stack.pop()
        info = node.get("constructInfo") or {}
        if str(info.get("fqn", "")).startswith("aws-cdk-lib"):
            return str(info.get("version", ""))
        stack.extend(reversed(list((node.get("children") or {}).values())))
    return ""


def _tree_stacks(tree: Any) -> tuple[set, set, bool]:
    """(stack paths, nested stack paths, split into subtree files) of the construct tree, by the aws-cdk-lib type
    of each node. A node that points to a subtree file (`fileName`) means some nodes are not in this file."""
    stacks, nested, fragmented = set(), set(), False
    pending = [tree.get("tree", tree)] if isinstance(tree, dict) else []
    while pending:
        node = pending.pop()
        if not isinstance(node, dict):
            continue
        if "fileName" in node:
            fragmented = True
        fqn = str((node.get("constructInfo") or {}).get("fqn", ""))
        if isinstance(node.get("path"), str) and fqn == "aws-cdk-lib.Stack":
            stacks.add(node["path"])
        elif isinstance(node.get("path"), str) and fqn == "aws-cdk-lib.NestedStack":
            nested.add(node["path"])
        pending.extend((node.get("children") or {}).values())
    return stacks, nested, fragmented


def _classify(role: dict) -> str:
    name = role["roleName"]
    if name == MISSING_ROLE_NAME:
        return ROLE_TO_CREATE
    if name.startswith(SERVICE_LINKED_PREFIX) and not role["assumeRolePolicy"]:
        return ROLE_SERVICE_LINKED
    return ROLE_NAMED


def _read_report(directory: Path) -> list[ReportRole]:
    data = _load_json(directory / REPORT_FILE, "IAM policy report")
    roles = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(roles, list):
        raise InputError("IAM policy report has no roles list: unsupported report format")
    out: list[ReportRole] = []
    for position, role in enumerate(roles):
        if not isinstance(role, dict):
            raise InputError(f"IAM policy report role {position} is not an object: unsupported report format")
        missing = [key for key in REQUIRED_ROLE_KEYS if key not in role]
        if missing:
            raise InputError(f"IAM policy report role {position} lacks key(s) {', '.join(missing)}: unsupported report format")
        if not isinstance(role["roleConstructPath"], str) or not isinstance(role["roleName"], str):
            raise InputError(f"IAM policy report role {position}: roleConstructPath and roleName must be strings")
        for key in ("assumeRolePolicy", "managedPolicyArns", "identityPolicyStatements", "managedPolicyStatements"):
            if not isinstance(role[key], list):
                raise InputError(f"IAM policy report role {position}: {key} must be a list: unsupported report format")
        out.append(
            ReportRole(
                path=role["roleConstructPath"],
                name=role["roleName"],
                kind=_classify(role),
                trust=role["assumeRolePolicy"],
                managed_policy_arns=role["managedPolicyArns"],
                identity_statements=role["identityPolicyStatements"],
                managed_statements=role["managedPolicyStatements"],
            )
        )
    paths = [r.path for r in out]
    if len(set(paths)) != len(paths):
        raise InputError("IAM policy report lists a construct path twice")
    return out


def read_bundle(cdk_out: str | Path) -> Bundle:
    directory = Path(cdk_out)
    if not directory.is_dir():
        raise InputError(f"not a directory: {directory}")
    manifest = _load_json(directory / "manifest.json", "manifest")
    tree = _load_json(directory / "tree.json", "construct tree")
    assembly_version = str(manifest.get("version", ""))
    major = assembly_version.split(".")[0]
    if major not in SUPPORTED_ASSEMBLY:
        raise InputError(
            f"unsupported cloud assembly version {assembly_version!r} (supported majors: {', '.join(sorted(SUPPORTED_ASSEMBLY))}); "
            "use the tool release that matches your VAMS version"
        )
    cdk_lib = _cdk_lib_version(tree)
    if cdk_lib.split(".")[0] != SUPPORTED_CDK_LIB_MAJOR:
        raise InputError(f"unsupported or unknown aws-cdk-lib version {cdk_lib!r} (supported: {SUPPORTED_CDK_LIB_MAJOR}.x)")

    stacks: dict[str, StackInfo] = {}
    for key, artifact in sorted((manifest.get("artifacts") or {}).items()):
        if artifact.get("type") == "aws:cloudformation:stack":
            if not STACK_NAME_RE.fullmatch(key):
                raise InputError(f"manifest stack {key!r} is not a CloudFormation stack name (a letter, then letters, digits and hyphens, at most 128 characters)")
            account, region = _parse_env(artifact.get("environment", ""))
            stacks[key] = StackInfo(key, account, region)
    if not stacks:
        raise InputError("manifest lists no CloudFormation stack")
    if len({s.account for s in stacks.values()}) != 1:
        raise InputError("the stacks of this bundle target more than one account")

    roles = _read_report(directory)
    bundle = Bundle(directory, assembly_version, cdk_lib, stacks, roles)
    bundle.tree_stacks, bundle.nested_stacks, bundle.tree_fragmented = _tree_stacks(tree)
    bundle.token_count = len(re.findall(r"\$\{Token\[[^\]]+\]\}", json.dumps([r.__dict__ for r in roles])))
    for template in sorted(directory.glob("*.template.json")):
        data = _load_json(template, "template")
        described = re.search(r"\(version:(\d+\.\d+\.\d+)\)", str(data.get("Description", "")))
        if described and not bundle.vams_version:
            bundle.vams_version = described.group(1)
        for logical_id, resource in sorted((data.get("Resources") or {}).items()):
            if resource.get("Type") == "AWS::IAM::Role":
                bundle.iam_roles_in_templates += 1
            cdk_path = (resource.get("Metadata") or {}).get("aws:cdk:path")
            if cdk_path:
                bundle.resources[cdk_path] = TemplateResource(
                    logical_id, resource.get("Type", ""), resource.get("Properties") or {}, template.name
                )
    _read_sidecar(directory, bundle)
    return bundle


SIDECAR_FILE = "vams-iam-role-bundle.json"


def _sidecar_role_tags(data: dict) -> dict:
    """`roles[].tags` of the sidecar by construct path. Only the tags VAMS defines for pre-created roles are accepted
    (ROLE_TAG_KEYS); anything else in the field is an input error (exit 2), never dropped."""
    out: dict = {}
    roles = data.get("roles")
    for role in roles if isinstance(roles, list) else []:
        if not isinstance(role, dict) or "tags" not in role:
            continue
        path, tags = role.get("path"), role.get("tags")
        if not isinstance(path, str) or not isinstance(tags, dict) or not tags:
            raise InputError(f"{SIDECAR_FILE}: role tags must be a non-empty object on a role with a path")
        for key, value in tags.items():
            if not is_role_tag_key(key) or not isinstance(value, str) or not ROLE_TAG_VALUE_RE.fullmatch(value):
                raise InputError(f"{SIDECAR_FILE}: {path} carries a tag this tool does not set: {key!r}")
        out[path] = dict(sorted(tags.items()))
    return out


def _read_sidecar(directory: Path, bundle: Bundle) -> None:
    """Read `passedRoles` of the sidecar when it is schema 1, complete, and written by the VAMS version of this synth; else ignore it.
    Its role tags are read when it is schema 1 and of this synth's VAMS version, complete or not; a sidecar that lists
    role tags and cannot be used is an input error, so a pre-created role never silently loses its tags."""
    path = directory / SIDECAR_FILE
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        bundle.sidecar = "ignored: not readable JSON"
        return
    lists_tags = isinstance(data, dict) and isinstance(data.get("roles"), list) and any(isinstance(r, dict) and "tags" in r for r in data["roles"])
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        bundle.sidecar = "ignored: schema version is not 1"
    elif not bundle.vams_version or data.get("vamsVersion") != bundle.vams_version:
        bundle.sidecar = "ignored: vamsVersion differs from the synthesized stacks"
    else:
        bundle.role_tags = _sidecar_role_tags(data)
    if lists_tags and bundle.sidecar.startswith("ignored"):
        raise InputError(f"{SIDECAR_FILE} lists the tags of pre-created roles but cannot be used ({bundle.sidecar[len('ignored: '):]}); synthesize again with this VAMS version")
    if bundle.sidecar.startswith("ignored"):
        return
    if data.get("status") != "complete" or not isinstance(data.get("passedRoles"), list):
        bundle.sidecar = "ignored: not complete"
    else:
        for entry in data["passedRoles"]:
            if isinstance(entry, dict) and isinstance(entry.get("passedBy"), str) and isinstance(entry.get("statementIndex"), int):
                target = entry.get("passedRolePath")
                bundle.passed_roles[(entry["passedBy"], entry["statementIndex"])] = target if isinstance(target, str) else None
        trusted = data.get("trustedRoles", [])
        for entry in trusted if isinstance(trusted, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("trustingRolePath"), str) and isinstance(entry.get("trustedRolePath"), str):
                bundle.trusted_roles[entry["trustingRolePath"]] = entry["trustedRolePath"]
        bundle.sidecar = "used"
