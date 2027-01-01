"""Builds a small golden `cdk.out` bundle from a real synth of tests/fixtures/example-config.json.

A full synth is several hundred megabytes. The golden keeps what the tool reads and nothing else:

- the report, reduced to the roles that together cover every trust document shape, every reference
  kind, every CDK token kind, a `Resource: *` statement, a condition and a service-linked role;
- the manifest reduced to its stack artifacts, a tree reduced to the aws-cdk-lib version and the stack and
  nested stack nodes;
- the templates reduced to the resources the report refers to (type, path, the name properties and
  whether a table has indexes), plus a stub for every selected role;
- the `vams-iam-role-bundle.json` sidecar, when the synth wrote one, reduced to the selected roles (their tags,
  passed roles and trusted roles).

Usage:
  python build_golden.py <real cdk.out> <golden dir> [<golden dir whose features are already covered>]
  python build_golden.py --add <role path regex> <real cdk.out> <golden dir>

`--add` keeps the golden as it is and adds the roles of the synth whose construct path matches the expression, with the
template resources and the stack nodes they need (a golden is a reduced synth of one configuration; this is how a role
of a pipeline the golden did not cover yet is brought in, without choosing the roles again).

The expected plan, mapping and review files are written by running the tool on the golden
(`python -m vams_iam_roles plan <golden dir> --out <golden dir>/expected/plan.json`).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

NAME_PROPERTIES = ("LogGroupName", "StateMachineName", "TableName", "BucketName", "FunctionName", "QueueName", "TopicName", "Name", "Family", "AgentRuntimeName")
REF_RE = re.compile(r"\(([^()\s\"]+)\.([A-Za-z:]+)\)")
TOKEN_RE = re.compile(r"\$\{Token\[[^\]]+\]\}")
MAX_ROLES = 60

# checkov reads every `*.template.json` as a CloudFormation template. The reduced resources here keep only
# the keys the tool reads, so checkov reports the checks below for them. The suppression sits at each
# resource (`Metadata.checkov.skip`) with this reason; no check is disabled for any real template and no
# path is excluded. A new resource type that checkov reports shows up in the next scan: add it here.
CHECKOV_SKIP_REASON = "Reduced test fixture of tools/VamsIamRoles: only the keys the tool reads are kept; this is not a deployable template."
CHECKOV_SKIP = {
    "AWS::CloudFront::Distribution": ["CKV_AWS_174", "CKV_AWS_68", "CKV_AWS_86"],
    "AWS::DynamoDB::Table": ["CKV_AWS_119", "CKV_AWS_28"],
    "AWS::ECR::Repository": ["CKV_AWS_136", "CKV_AWS_163", "CKV_AWS_51"],
    "AWS::KMS::Key": ["CKV_AWS_7"],
    "AWS::Lambda::Function": ["CKV_AWS_115", "CKV_AWS_116", "CKV_AWS_117"],
    "AWS::Logs::LogGroup": ["CKV_AWS_158", "CKV_AWS_66"],
    "AWS::OpenSearchService::Domain": ["CKV_AWS_317", "CKV_AWS_84"],
    "AWS::S3::Bucket": ["CKV_AWS_18", "CKV_AWS_21", "CKV_AWS_53", "CKV_AWS_54", "CKV_AWS_55", "CKV_AWS_56"],
    "AWS::SNS::Topic": ["CKV_AWS_26"],
    "AWS::SQS::Queue": ["CKV_AWS_27"],
    "AWS::SecretsManager::Secret": ["CKV_AWS_149"],
    "AWS::WAFv2::WebACL": ["CKV_AWS_192"],
}


def _all_templates(source: Path) -> dict:
    out = {}
    for file in sorted(source.glob("*.template.json")):
        data = json.loads(file.read_text())
        for logical_id, resource in data.get("Resources", {}).items():
            path = (resource.get("Metadata") or {}).get("aws:cdk:path")
            if path:
                out[path] = (file.name, data.get("Description"), logical_id, resource)
    return out


def _features(role: dict, templates: dict) -> set:
    text = json.dumps(role)
    features = set()
    for path, attribute in REF_RE.findall(text):
        found = templates.get(path + "/Resource") or templates.get(path)
        features.add(("ref", found[3]["Type"] if found else None, attribute))
    if TOKEN_RE.search(text):
        for stmt in role["identityPolicyStatements"] + role["managedPolicyStatements"]:
            action = stmt["Action"] if isinstance(stmt["Action"], str) else stmt["Action"][0]
            if TOKEN_RE.search(json.dumps(stmt.get("Resource"))):
                features.add(("token", action.split(":")[0]))
    features.add(("trust", re.sub(r"[0-9A-Fa-f]{8}", "H", TOKEN_RE.sub("T", json.dumps(role["assumeRolePolicy"], sort_keys=True)))[:300]))
    for stmt in role["identityPolicyStatements"] + role["managedPolicyStatements"]:
        resources = stmt.get("Resource")
        resources = resources if isinstance(resources, list) else [resources]
        if "*" in resources:
            features.add(("star", json.dumps(stmt["Action"], sort_keys=True)))
        if "Condition" in stmt:
            features.add(("condition", json.dumps(sorted(stmt["Condition"]))))
        if "[object Object]" in resources:
            features.add(("object",))
        if any(isinstance(r, str) and re.fullmatch(r"arn:\(PARTITION\):iam::\d+:role", r) for r in resources):
            features.add(("nameless",))
    if role["roleName"] != "missing role":
        features.add(("linked",))
    if not role["identityPolicyStatements"] and not role["managedPolicyStatements"]:
        features.add(("empty",))
    return features


def _task_definitions(role: dict, templates: dict) -> set:
    """The ECS task definitions built next to a role that has an `ecs:RunTask` token: the tool reads the family from them."""
    if "ecs:RunTask" not in json.dumps(role) or not TOKEN_RE.search(json.dumps(role["identityPolicyStatements"])):
        return set()
    mine = role["roleConstructPath"].split("/")
    found = {}
    for path, (_file, _desc, _logical, resource) in templates.items():
        if resource["Type"] != "AWS::ECS::TaskDefinition":
            continue
        shared = 0
        for a, b in zip(mine, path.split("/")):
            if a != b:
                break
            shared += 1
        found.setdefault(shared, set()).add(path)
    return found[max(found)] if found and max(found) >= 3 else set()


def _reduced(resource: dict, path: str) -> dict:
    """A template resource cut down to what the tool reads: type, path, name properties, whether a table has indexes."""
    keep = {"Type": resource["Type"], "Metadata": {"aws:cdk:path": path}}
    if resource["Type"] in CHECKOV_SKIP:
        keep["Metadata"]["checkov"] = {"skip": [{"id": check, "comment": CHECKOV_SKIP_REASON} for check in CHECKOV_SKIP[resource["Type"]]]}
    properties = {}
    for name in NAME_PROPERTIES:
        if isinstance(resource.get("Properties", {}).get(name), str):
            properties[name] = resource["Properties"][name]
    for index_key in ("GlobalSecondaryIndexes", "LocalSecondaryIndexes"):
        if resource.get("Properties", {}).get(index_key):
            properties[index_key] = [{"IndexName": "example"}]
    if properties:
        keep["Properties"] = properties
    return keep


SIDECAR = "vams-iam-role-bundle.json"


def _reduce_sidecar(source: Path, target: Path) -> None:
    """The synth's `vams-iam-role-bundle.json` cut down to the golden's roles, when the synth wrote one.

    The tool reads `roles` (tags), `passedRoles` and `trustedRoles` of it, keyed by role path, and checks
    `schemaVersion`, `vamsVersion` and `status`; every other key is kept as the synth wrote it, and each list keeps
    the entries of the golden's roles only. A `passedRoles` entry is kept by the role that passes (`passedBy`), so
    its passed role may be outside the golden: the plan then sets that statement aside as it does for a statement
    with no passed role. Bring the passed role in with `--add` when a cell needs the statement resolved.
    """
    if not (source / SIDECAR).is_file():
        return
    data = json.loads((source / SIDECAR).read_text())
    held = {role["roleConstructPath"] for role in json.loads((target / "iam-policy-report.json").read_text())["roles"]}
    for key, field in (("roles", "path"), ("statements", "rolePath"), ("passedRoles", "passedBy"), ("trustedRoles", "trustingRolePath")):
        if isinstance(data.get(key), list):
            data[key] = [entry for entry in data[key] if entry.get(field) in held]
    (target / SIDECAR).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def add_roles(source: Path, target: Path, expression: str) -> None:
    """Add the roles of a real synth whose path matches `expression` to an existing golden."""
    pattern = re.compile(expression)
    report = json.loads((source / "iam-policy-report.json").read_text())["roles"]
    templates = _all_templates(source)
    report_file = target / "iam-policy-report.json"
    held = json.loads(report_file.read_text())["roles"]
    held_paths = {role["roleConstructPath"] for role in held}
    added = [role for role in report if pattern.search(role["roleConstructPath"]) and role["roleConstructPath"] not in held_paths]
    if not added:
        raise SystemExit("no role of the synth matches, or the golden holds them all")
    needed = {role["roleConstructPath"] for role in added}
    for role in added:
        for path, _attribute in REF_RE.findall(json.dumps(role)):
            needed.add(path + "/Resource" if (path + "/Resource") in templates else path)
        needed |= _task_definitions(role, templates)
    report_file.write_text(json.dumps({"roles": sorted(held + added, key=lambda r: r["roleConstructPath"])}, indent=2, sort_keys=True) + "\n")

    tree_file = target / "tree.json"
    tree = json.loads(tree_file.read_text())
    if "children" in tree["tree"]:  # a golden whose tree lists the stack nodes gets the ones the new roles live in
        children = tree["tree"]["children"]
        version = tree["tree"]["constructInfo"]["version"]
        stack = [json.loads((source / "tree.json").read_text())["tree"]]
        while stack:
            node = stack.pop()
            fqn = (node.get("constructInfo") or {}).get("fqn")
            if fqn in ("aws-cdk-lib.Stack", "aws-cdk-lib.NestedStack") and any(path == node["path"] or path.startswith(node["path"] + "/") for path in needed):
                children.setdefault(node["path"], {"id": node["id"], "path": node["path"], "constructInfo": {"fqn": fqn, "version": version}})
            stack.extend((node.get("children") or {}).values())
        tree["tree"]["children"] = dict(sorted(children.items()))
        tree_file.write_text(json.dumps(tree, indent=2) + "\n")

    by_file: dict = {}
    for path, (file, _desc, logical_id, resource) in sorted(templates.items()):
        if path in needed:
            by_file.setdefault(file, {})[logical_id] = _reduced(resource, path)
    for file, resources in sorted(by_file.items()):
        out = target / file
        body = json.loads(out.read_text()) if out.exists() else {"Resources": {}}
        body["Resources"].update(resources)
        out.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
    _reduce_sidecar(source, target)
    print(f"{target}: added {len(added)} roles, {len(needed)} template resources")


def build(source: Path, target: Path, known: Path | None = None) -> None:
    report = json.loads((source / "iam-policy-report.json").read_text())["roles"]
    templates = _all_templates(source)
    seen: set = set()
    if known is not None:  # features another golden covers already: this one keeps what is new
        for old in json.loads((known / "iam-policy-report.json").read_text())["roles"]:
            seen |= _features(old, templates)
    chosen = []
    for role in sorted(report, key=lambda r: r["roleConstructPath"]):
        new = _features(role, templates) - seen
        if new and len(chosen) < MAX_ROLES:
            chosen.append(role)
            seen |= new
    needed = {role["roleConstructPath"] for role in chosen}
    for role in chosen:
        for path, _attribute in REF_RE.findall(json.dumps(role)):
            needed.add(path + "/Resource" if (path + "/Resource") in templates else path)
        needed |= _task_definitions(role, templates)
    target.mkdir(parents=True, exist_ok=True)
    (target / "iam-policy-report.json").write_text(json.dumps({"roles": chosen}, indent=2, sort_keys=True) + "\n")

    manifest = json.loads((source / "manifest.json").read_text())
    stacks = {
        key: {"type": value["type"], "environment": value["environment"], "displayName": key}
        for key, value in manifest["artifacts"].items()
        if value.get("type") == "aws:cloudformation:stack"
    }
    (target / "manifest.json").write_text(json.dumps({"version": manifest["version"], "artifacts": stacks}, indent=2, sort_keys=True) + "\n")
    tree = json.loads((source / "tree.json").read_text())
    version = None
    stack = [tree["tree"]]
    while stack and version is None:
        node = stack.pop()
        info = node.get("constructInfo") or {}
        if str(info.get("fqn", "")).startswith("aws-cdk-lib"):
            version = info["version"]
        stack.extend((node.get("children") or {}).values())
    # The stack and nested stack nodes, flattened under the App: the tool reads which stack holds a role from them.
    children = {}
    stack = [tree["tree"]]
    while stack:
        node = stack.pop()
        fqn = (node.get("constructInfo") or {}).get("fqn")
        if fqn in ("aws-cdk-lib.Stack", "aws-cdk-lib.NestedStack"):
            children[node["path"]] = {"id": node["id"], "path": node["path"], "constructInfo": {"fqn": fqn, "version": version}}
        stack.extend((node.get("children") or {}).values())
    app = {"id": "App", "path": "", "constructInfo": {"fqn": "aws-cdk-lib.App", "version": version}, "children": dict(sorted(children.items()))}
    (target / "tree.json").write_text(json.dumps({"version": "tree-0.1", "tree": app}, indent=2) + "\n")

    by_file: dict = {}
    for path, (file, desc, logical_id, resource) in sorted(templates.items()):
        if path not in needed:
            continue
        by_file.setdefault(file, {})[logical_id] = _reduced(resource, path)
    for file in sorted({f"{key}.template.json" for key in stacks} | set(by_file)):
        body = {"Resources": by_file.get(file, {})}
        full = source / file
        if full.name in {f"{key}.template.json" for key in stacks}:
            body["Description"] = json.loads(full.read_text()).get("Description", "")  # the VAMS version is read from it
        (target / file).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
    _reduce_sidecar(source, target)
    print(f"{target}: {len(chosen)} of {len(report)} roles, {len(needed)} template resources")


if __name__ == "__main__":
    if sys.argv[1] == "--add":
        add_roles(Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[2])
        sys.exit(0)
    build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
